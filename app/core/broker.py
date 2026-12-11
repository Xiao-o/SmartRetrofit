"""内置极简 MQTT 3.1.1 Broker。

目的：交付即可用——现场不需要额外部署 mosquitto/EMQX，平台自带消息服务，
手机端 APK 直连本机 IP:1883 即可收到分级告警。

支持：CONNECT/CONNACK、SUBSCRIBE/SUBACK、UNSUBSCRIBE、PUBLISH(QoS 0/1)、
PUBACK、PINGREQ/PINGRESP、DISCONNECT、通配符 (+ / #)、保留消息。
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

CONNECT, CONNACK, PUBLISH, PUBACK, PUBREC, PUBREL, PUBCOMP = 1, 2, 3, 4, 5, 6, 7
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PINGREQ, PINGRESP, DISCONNECT = 8, 9, 10, 11, 12, 13, 14


def _enc_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        if n > 0:
            b |= 0x80
        out.append(b)
        if n == 0:
            break
    return bytes(out)


def _read_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except Exception:
            return None
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _read_utf8(sock: socket.socket) -> Optional[str]:
    h = _read_exact(sock, 2)
    if not h:
        return None
    ln = struct.unpack("!H", h)[0]
    if ln == 0:
        return ""
    d = _read_exact(sock, ln)
    return None if d is None else d.decode("utf-8", "ignore")


def topic_match(filt: str, topic: str) -> bool:
    if filt == topic:
        return True
    f = filt.split("/")
    t = topic.split("/")
    i = 0
    while i < len(f):
        if f[i] == "#":
            return True
        if i >= len(t):
            return False
        if f[i] != "+" and f[i] != t[i]:
            return False
        i += 1
    return i == len(t)


class _Client:
    def __init__(self, broker: "MiniBroker", sock: socket.socket, addr):
        self.broker = broker
        self.sock = sock
        self.addr = addr
        self.cid = ""
        self.subs: List[str] = []
        self.alive = True
        self.pid = 1
        self.lock = threading.Lock()

    def send(self, data: bytes) -> None:
        with self.lock:
            try:
                self.sock.sendall(data)
            except Exception:
                self.alive = False

    def publish(self, topic: str, payload: bytes, retain: bool = False, qos: int = 0) -> None:
        body = struct.pack("!H", len(topic)) + topic.encode("utf-8") + payload
        flags = 0x30 | (qos << 1)
        if retain:
            flags |= 0x01
        if qos > 0:
            body = struct.pack("!H", self._next_pid()) + body
        self.send(bytes([flags]) + _enc_len(len(body)) + body)

    def _next_pid(self) -> int:
        self.pid = self.pid % 65535 + 1
        return self.pid


class MiniBroker:
    def __init__(self, host: str = "0.0.0.0", port: int = 1883,
                 on_log: Optional[Callable[[str], None]] = None):
        self.host = host
        self.port = int(port)
        self.on_log = on_log or (lambda m: None)
        self.clients: List[_Client] = []
        self.retained: Dict[str, bytes] = {}
        self.running = False
        self._srv: Optional[socket.socket] = None
        self._th: Optional[threading.Thread] = None
        self.msg_count = 0

    # ---------- 生命周期 ----------
    def start(self) -> bool:
        if self.running:
            return True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen(64)
            s.settimeout(1.0)
            self._srv = s
            self.running = True
            self._th = threading.Thread(target=self._accept, daemon=True, name="mqtt-broker")
            self._th.start()
            self.on_log(f"内置 MQTT Broker 已启动 {self.host}:{self.port}")
            return True
        except Exception as e:
            self.on_log(f"内置 MQTT Broker 启动失败：{e}")
            self.running = False
            return False

    def stop(self) -> None:
        self.running = False
        try:
            if self._srv:
                self._srv.close()
        except Exception:
            pass
        for c in list(self.clients):
            c.alive = False
            try:
                c.sock.close()
            except Exception:
                pass
        self.clients.clear()

    def _accept(self) -> None:
        while self.running:
            try:
                conn, addr = self._srv.accept()
            except socket.timeout:
                continue
            except Exception:
                break
            conn.settimeout(None)
            c = _Client(self, conn, addr)
            self.clients.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    # ---------- 客户端服务 ----------
    def _serve(self, c: _Client) -> None:
        try:
            t = _read_exact(c.sock, 1)
            if not t:
                return
            ptype, flags = t[0] >> 4, t[0] & 0x0F
            ln = self._read_varint(c.sock)
            if ln is None:
                return
            body = _read_exact(c.sock, ln) if ln else b""
            if ptype != CONNECT or body is None:
                return
            # CONNECT: protocol name, level, flags, keepalive, client id
            pos = 0
            pl = struct.unpack("!H", body[pos:pos + 2])[0]; pos += 2 + pl
            level = body[pos]; pos += 1
            cflags = body[pos]; pos += 1
            pos += 2  # keepalive
            cid_len = struct.unpack("!H", body[pos:pos + 2])[0]; pos += 2
            c.cid = body[pos:pos + cid_len].decode("utf-8", "ignore") or f"c{id(c)}"
            c.send(bytes([CONNACK << 4, 2, 0, 0]))
            self.on_log(f"MQTT 客户端接入：{c.cid} @ {c.addr[0]}")
            while c.alive and self.running:
                h = _read_exact(c.sock, 1)
                if not h:
                    break
                ptype, flags = h[0] >> 4, h[0] & 0x0F
                ln = self._read_varint(c.sock)
                if ln is None:
                    break
                body = _read_exact(c.sock, ln) if ln else b""
                if body is None:
                    break
                self._dispatch(c, ptype, flags, body)
        except Exception:
            pass
        finally:
            c.alive = False
            try:
                c.sock.close()
            except Exception:
                pass
            if c in self.clients:
                self.clients.remove(c)
            if c.cid:
                self.on_log(f"MQTT 客户端离线：{c.cid}")

    @staticmethod
    def _read_varint(sock) -> Optional[int]:
        mult, val = 1, 0
        for _ in range(4):
            b = _read_exact(sock, 1)
            if not b:
                return None
            val += (b[0] & 127) * mult
            if not b[0] & 128:
                return val
            mult *= 128
        return val

    def _dispatch(self, c: _Client, ptype: int, flags: int, body: bytes) -> None:
        if ptype == PUBLISH:
            qos = (flags >> 1) & 0x03
            retain = bool(flags & 0x01)
            tl = struct.unpack("!H", body[0:2])[0]
            topic = body[2:2 + tl].decode("utf-8", "ignore")
            pos = 2 + tl
            pid = None
            if qos > 0:
                pid = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2
            payload = body[pos:]
            if retain:
                if payload:
                    self.retained[topic] = payload
                else:
                    self.retained.pop(topic, None)
            self.msg_count += 1
            self.route(topic, payload, retain=False)
            if qos == 1 and pid:
                c.send(bytes([PUBACK << 4, 2]) + struct.pack("!H", pid))
        elif ptype == SUBSCRIBE:
            pid = struct.unpack("!H", body[0:2])[0]
            pos, codes = 2, []
            while pos < len(body):
                ln = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2
                filt = body[pos:pos + ln].decode("utf-8", "ignore")
                pos += ln
                qos = body[pos] if pos < len(body) else 0
                pos += 1
                if filt not in c.subs:
                    c.subs.append(filt)
                codes.append(min(qos, 1))
                self.on_log(f"{c.cid} 订阅 {filt}")
                # 补发保留消息
                for t, p in list(self.retained.items()):
                    if topic_match(filt, t):
                        c.publish(t, p, retain=True)
            c.send(bytes([SUBACK << 4]) + _enc_len(2 + len(codes)) +
                   struct.pack("!H", pid) + bytes(codes))
        elif ptype == UNSUBSCRIBE:
            pid = struct.unpack("!H", body[0:2])[0]
            pos = 2
            while pos < len(body):
                ln = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2
                filt = body[pos:pos + ln].decode("utf-8", "ignore")
                pos += ln
                if filt in c.subs:
                    c.subs.remove(filt)
            c.send(bytes([UNSUBACK << 4, 2]) + struct.pack("!H", pid))
        elif ptype == PINGREQ:
            c.send(bytes([PINGRESP << 4, 0]))
        elif ptype == DISCONNECT:
            c.alive = False

    def route(self, topic: str, payload: bytes, retain: bool = False) -> int:
        n = 0
        for c in list(self.clients):
            if not c.alive:
                continue
            if any(topic_match(f, topic) for f in c.subs):
                c.publish(topic, payload, retain=retain)
                n += 1
        return n

    def publish(self, topic: str, payload: bytes, retain: bool = False) -> int:
        if retain:
            self.retained[topic] = payload
        return self.route(topic, payload, retain)

    def stats(self) -> dict:
        return {"clients": len(self.clients), "msgs": self.msg_count,
                "port": self.port, "running": self.running}
