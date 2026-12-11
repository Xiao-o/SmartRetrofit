"""MQTT 发布/订阅：按事件级别与角色分发主题。"""
from __future__ import annotations

import json
import threading
import time
from typing import Callable, Dict, List, Optional

import paho.mqtt.client as mqtt

from ..config import APP_VER


class MqttBus:
    """主题规划

    事件  : {p}/{site}/event/{severity}            （广播，按级别）
            {p}/{site}/event/{severity}/{role}     （按角色细分）
            {p}/{site}/event/all                   （全量，便于归档）
    告警台: {p}/{site}/alarm/{severity}            （手机端优先订阅，轻量载荷）
    设备  : {p}/{site}/device/{id}/status
    心跳  : {p}/{site}/server/status               （retain）
    下行  : {p}/{site}/cmd/{role}                  （ack / mute / query）
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.connected = False
        self.last_error = ""
        self.counter = 0
        self._cli: Optional[mqtt.Client] = None
        self.on_command: Optional[Callable[[str, dict], None]] = None
        self.on_state: Optional[Callable[[bool, str], None]] = None
        self._lock = threading.Lock()
        #: 最近一次事件发布成功写入的主题，供触发日志记录
        self._last_topics: List[str] = []

    def last_topics(self) -> List[str]:
        return list(self._last_topics)

    # ---------- 生命周期 ----------
    def start(self) -> None:
        m = self.cfg
        if not m.get("enabled"):
            return
        try:
            cid = f"{m.get('client_id') or 'camsys'}-{int(time.time())%100000}"
            self._cli = mqtt.Client(client_id=cid, protocol=mqtt.MQTTv311,
                                    callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
            if m.get("username"):
                self._cli.username_pw_set(m["username"], m.get("password") or "")
            if m.get("tls"):
                self._cli.tls_set()
            self._cli.on_connect = self._on_connect
            self._cli.on_disconnect = self._on_disconnect
            self._cli.on_message = self._on_message
            self._cli.reconnect_delay_set(2, 30)
            self._cli.connect_async(m.get("host") or "127.0.0.1", int(m.get("port") or 1883), 30)
            self._cli.loop_start()
        except Exception as e:
            self.last_error = str(e)

    def stop(self) -> None:
        try:
            if self._cli:
                self._cli.loop_stop()
                self._cli.disconnect()
        except Exception:
            pass
        self.connected = False

    def restart(self, cfg: dict) -> None:
        self.stop()
        self.cfg = cfg
        time.sleep(0.2)
        self.start()

    def _on_connect(self, cli, u, flags, rc, props=None):
        ok = (rc == 0 or str(rc) == "Success")
        self.connected = ok
        if ok:
            cli.subscribe(f"{self._base()}/cmd/#", qos=1)
            self.last_error = ""
        else:
            self.last_error = f"连接失败 rc={rc}"
        if self.on_state:
            self.on_state(self.connected, self.last_error)

    def _on_disconnect(self, cli, u, *a):
        self.connected = False
        if self.on_state:
            self.on_state(False, "连接断开，正在重连")

    def _on_message(self, cli, u, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8", "ignore") or "{}")
        except Exception:
            data = {"raw": msg.payload.decode("utf-8", "ignore")}
        if self.on_command:
            self.on_command(msg.topic, data)

    # ---------- 发布 ----------
    def _base(self) -> str:
        p = (self.cfg.get("topic_prefix") or "camsys").strip("/")
        s = (self.cfg.get("site") or "site01").strip("/")
        return f"{p}/{s}"

    def publish(self, topic: str, payload: dict, retain: bool = False) -> bool:
        if not (self._cli and self.connected):
            return False
        qos = int(self.cfg.get("qos") or 1)
        try:
            self._cli.publish(topic, json.dumps(payload, ensure_ascii=False),
                              qos=qos, retain=retain)
            self.counter += 1
            self._last_topics.append(topic)
            return True
        except Exception as e:
            self.last_error = str(e)
            return False

    def _light(self, ev: dict) -> dict:
        """手机锁屏通知用的轻量载荷：一行标题 + 一段人话描述。"""
        return {
            "id": ev.get("id"), "ts": ev.get("ts_text"),
            "severity": ev.get("severity") or "info",
            "title": ev.get("title"), "device": ev.get("device_name"),
            "obj": ev.get("obj_label"), "conf": ev.get("conf"),
            "rule": ev.get("rule_name"), "detail": ev.get("detail"),
            # AI 读出来的行为，手机端优先显示这一行
            "behavior": ev.get("behavior") or ev.get("ai_desc") or "",
            "reason": ev.get("reason") or "",
            "ai": ev.get("ai_detail") or "",
            "people": ev.get("people") or 0,
            "where": ev.get("where") or "",
            "snapshot": ev.get("snapshot_url"),
            "plate": ev.get("plate") or "",
            "speed": ev.get("speed") or 0,
        }

    def publish_event(self, ev: dict) -> int:
        """把事件推送到级别主题 + 各角色主题，返回成功条数。"""
        self._last_topics = []
        sev = ev.get("severity") or "info"
        roles = ev.get("roles") or ["admin", "security", "manager"]
        base = self._base()
        n = 0
        if self.publish(f"{base}/event/{sev}", ev):
            n += 1
        if self.publish(f"{base}/event/all", ev):
            n += 1
        light = self._light(ev)
        if self.publish(f"{base}/alarm/{sev}", light):
            n += 1
        for r in roles:
            if self.publish(f"{base}/event/{sev}/{r}", ev):
                n += 1
            if self.publish(f"{base}/alarm/{sev}/{r}", light):
                n += 1
        return n

    def publish_update(self, ev: dict) -> int:
        """AI 后补描述：同 id 再推一条，手机端按 id 覆盖原通知，不刷屏。"""
        self._last_topics = []
        sev = ev.get("severity") or "info"
        base = self._base()
        light = self._light(ev)
        light["update"] = True
        light["title"] = f"{ev.get('device_name') or ''} · {light['behavior']}".strip(" ·")
        n = 0
        if self.publish(f"{base}/alarm/{sev}", light):
            n += 1
        if self.publish(f"{base}/event/all", light):
            n += 1
        return n

    def publish_status(self, info: dict) -> None:
        info = dict(info)
        info["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        info["ver"] = APP_VER
        self.publish(f"{self._base()}/server/status", info, retain=True)

    def publish_device(self, did: int, info: dict) -> None:
        self.publish(f"{self._base()}/device/{did}/status", info)
