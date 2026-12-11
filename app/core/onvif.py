"""极简 ONVIF 客户端：WS-Discovery + Device/Media 服务（WS-Security UsernameToken）。

只依赖 requests + hashlib，不引入 zeep/suds，便于打包。
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

import requests

SOAP_ENV = "http://www.w3.org/2003/05/soap-envelope"
DISCOVERY_NS = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
DEVICE_NS = "http://www.onvif.org/ver10/device/wsdl"
MEDIA_NS = "http://www.onvif.org/ver10/media/wsdl"
WSSE_NS = ("http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
           "wssecurity-secext-1.0.xsd")
WSU_NS = ("http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
          "wssecurity-utility-1.0.xsd")

PROBE = f"""<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="{SOAP_ENV}"
 xmlns:w="{DISCOVERY_NS}" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
 xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
 <e:Header>
  <w:MessageID>uuid:{os.urandom(8).hex()}-0000-0000-0000-000000000000</w:MessageID>
  <w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
  <w:Action e:mustUnderstand="true">{DISCOVERY_NS}/Probe</w:Action>
 </e:Header>
 <e:Body><w:Probe><w:Types>dn:NetworkVideoTransmitter</w:Types></w:Probe></e:Body>
</e:Envelope>"""


def _headers(action: str) -> Dict[str, str]:
    return {
        "Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"',
        "User-Agent": "CamSys/1.0",
    }


def _security(user: str, pwd: str) -> str:
    """生成 WS-Security UsernameToken(Digest) 头。"""
    if not user:
        return ""
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + pwd.encode()).digest()).decode()
    n64 = base64.b64encode(nonce).decode()
    return f"""<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
<UsernameToken><Username>{user}</Username>
<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{n64}</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>
</UsernameToken></Security></s:Header>"""


class ONVIFClient:
    def __init__(self, xaddr: str, user: str = "", pwd: str = "", timeout: float = 4.0):
        self.xaddr = xaddr
        self.user = user
        self.pwd = pwd
        self.timeout = timeout
        self.media_xaddr = ""

    def _call(self, ns: str, service: str, body: str, action: str, xaddr: Optional[str] = None) -> str:
        env = f"""<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="{SOAP_ENV}" xmlns:tds="{DEVICE_NS}" xmlns:trt="{MEDIA_NS}">
{_security(self.user, self.pwd)}
<s:Body>{body}</s:Body></s:Envelope>"""
        r = requests.post(xaddr or self.xaddr, data=env.encode("utf-8"),
                          headers=_headers(action), timeout=self.timeout)
        r.raise_for_status()
        return r.text

    # ---------- 设备信息 ----------
    def device_info(self) -> Optional[Dict[str, str]]:
        body = '<tds:GetDeviceInformation xmlns:tds="%s"/>' % DEVICE_NS
        try:
            t = self._call(DEVICE_NS, "device", body, f"{DEVICE_NS}/GetDeviceInformation")
        except Exception:
            return None
        out = {}
        for k in ("Manufacturer", "Model", "FirmwareVersion", "SerialNumber", "HardwareId"):
            m = re.search(rf"<[^>]*{k}>(.*?)</[^>]*{k}>", t, re.S)
            if m:
                out[k.lower()] = m.group(1).strip()
        # Media 服务地址
        m = re.search(r"<[^>]*XAddr>(http[^<]*ver10/media[^<]*)</[^>]*XAddr>", t)
        if m:
            self.media_xaddr = m.group(1)
        return out or None

    def media_xaddr_guess(self) -> str:
        if self.media_xaddr:
            return self.media_xaddr
        try:
            t = self._call(DEVICE_NS, "device", '<tds:GetCapabilities xmlns:tds="%s"><tds:Category>Media</tds:Category></tds:GetCapabilities>' % DEVICE_NS,
                           f"{DEVICE_NS}/GetCapabilities")
            m = re.search(r"<[^>]*XAddr>(http[^<]*ver10/media[^<]*)</[^>]*XAddr>", t)
            if m:
                self.media_xaddr = m.group(1)
        except Exception:
            pass
        if not self.media_xaddr:
            m = re.match(r"(https?://[^/]+)", self.xaddr)
            if m:
                self.media_xaddr = m.group(1) + "/onvif/media_service"
        return self.media_xaddr

    def profiles(self) -> List[str]:
        body = '<trt:GetProfiles xmlns:trt="%s"/>' % MEDIA_NS
        try:
            t = self._call(MEDIA_NS, "media", body, f"{MEDIA_NS}/GetProfiles", self.media_xaddr_guess())
        except Exception:
            return []
        return re.findall(r'<[^>]*Profiles[^>]*token="([^"]+)"', t) or \
            re.findall(r'token="([^"]+)"', t)

    def stream_uri(self, profile_token: str = "") -> str:
        prof = profile_token
        if not prof:
            ps = self.profiles()
            if not ps:
                return ""
            prof = ps[0]
        body = (f'<trt:GetStreamUri xmlns:trt="{MEDIA_NS}"><trt:StreamSetup>'
                f'<tt:Stream xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream>'
                f'<tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema"><tt:Protocol>RTSP</tt:Protocol>'
                f'</tt:Transport></trt:StreamSetup><trt:ProfileToken>{prof}</trt:ProfileToken></trt:GetStreamUri>')
        try:
            t = self._call(MEDIA_NS, "media", body, f"{MEDIA_NS}/GetStreamUri", self.media_xaddr_guess())
        except Exception:
            return ""
        m = re.search(r"<[^>]*Uri>(rtsp://[^<]+)</[^>]*Uri>", t)
        return m.group(1).strip() if m else ""

    def snapshot_uri(self, profile_token: str = "") -> str:
        prof = profile_token
        if not prof:
            ps = self.profiles()
            if not ps:
                return ""
            prof = ps[0]
        body = (f'<trt:GetSnapshotUri xmlns:trt="{MEDIA_NS}">'
                f'<trt:ProfileToken>{prof}</trt:ProfileToken></trt:GetSnapshotUri>')
        try:
            t = self._call(MEDIA_NS, "media", body, f"{MEDIA_NS}/GetSnapshotUri", self.media_xaddr_guess())
        except Exception:
            return ""
        m = re.search(r"<[^>]*Uri>(http[^<]+)</[^>]*Uri>", t)
        return m.group(1).strip() if m else ""

    def resolve_rtsp(self, user: str = "", pwd: str = "") -> str:
        if user:
            self.user, self.pwd = user, pwd
        return self.stream_uri()


# ---------------------------------------------------------------- 发现
def ws_discover(timeout: float = 3.0) -> List[Dict[str, str]]:
    """WS-Discovery 组播探测，返回 [{xaddr, endpoint, types, scopes}]。"""
    found: Dict[str, Dict[str, str]] = {}
    msg = PROBE.encode()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
        s.settimeout(0.4)
        s.sendto(msg, ("239.255.255.250", 3702))
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                data, addr = s.recvfrom(65535)
            except socket.timeout:
                continue
            txt = data.decode("utf-8", "ignore")
            xaddrs = re.findall(r"<[^>]*XAddrs>(.*?)</[^>]*XAddrs>", txt, re.S)
            ep = re.search(r"<[^>]*Address>(urn:uuid:[^<]+)</", txt)
            scopes = re.findall(r"<[^>]*Scopes>(.*?)</[^>]*Scopes>", txt, re.S)
            for xa in xaddrs:
                for url in xa.split():
                    url = url.strip()
                    if url and url not in found:
                        found[url] = {
                            "xaddr": url,
                            "ip": addr[0],
                            "endpoint": ep.group(1) if ep else "",
                            "scopes": (scopes[0] if scopes else "").replace("\n", " ")[:300],
                        }
        s.close()
    except Exception:
        pass
    return list(found.values())


# ---------------------------------------------------------------- RTSP 探测
RTSP_PATHS = [
    "/Streaming/Channels/101",
    "/Streaming/Channels/1",
    "/Streaming/Channels/102",
    "/cam/realmonitor?channel=1&subtype=0",
    "/cam/realmonitor?channel=1&subtype=1",
    "/h264/ch1/main/av_stream",
    "/h264/ch1/sub/av_stream",
    "/live/ch00_0",
    "/live/ch0_0",
    "/onvif1",
    "/onvif2",
    "/profile1",
    "/stream1",
    "/videoMain",
    "/11",
    "/1",
    "/av0_0",
    "/user=admin_password=_channel=1_stream=0.sdp",
]


def rtsp_probe(ip: str, port: int = 554, path: str = "/", timeout: float = 1.5) -> int:
    """返回 RTSP 状态码：200 可播放；401 需要认证（也算 RTSP 服务）；0 失败。"""
    try:
        s = socket.create_connection((ip, port), timeout=timeout)
        req = (f"DESCRIBE rtsp://{ip}:{port}{path} RTSP/1.0\r\n"
               f"CSeq: 1\r\nUser-Agent: CamSys/1.0\r\nAccept: application/sdp\r\n\r\n")
        s.sendall(req.encode())
        s.settimeout(timeout)
        data = s.recv(2048)
        s.close()
        m = re.match(rb"RTSP/1\.0\s+(\d{3})", data)
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def guess_stream(ip: str, port: int = 554, user: str = "", pwd: str = "",
                 max_try: int = 6) -> str:
    """对常见路径做 DESCRIBE 探测，命中返回可用 RTSP URL。"""
    for p in RTSP_PATHS[:max_try]:
        code = rtsp_probe(ip, port, p)
        if code == 200:
            auth = f"{user}:{pwd}@" if user else ""
            return f"rtsp://{auth}{ip}:{port}{p}"
    return ""


def http_banner(ip: str, port: int = 80, timeout: float = 1.2) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        r = requests.get(f"http://{ip}:{port}/", timeout=timeout, allow_redirects=False)
        for h in ("Server", "WWW-Authenticate", "X-Frame-Options"):
            if h in r.headers:
                out[h] = r.headers[h]
        if "<title>" in r.text.lower():
            m = re.search(r"<title>(.*?)</title>", r.text, re.S | re.I)
            if m:
                out["title"] = m.group(1).strip()[:60]
    except Exception:
        pass
    return out


BRAND_HINTS = [
    (("hikvision", "dvrdvs", "webs"), "海康威视"),
    (("dahua", "dh-", "webs"), "大华"),
    (("xm", "hi3518", "netsurveillance"), "雄迈/通用"),
    (("uniview", "unv"), "宇视"),
    (("tvt", "tvthd"), "天视通"),
    (("jovision", "jvs"), "中维世纪"),
    (("tp-link", "tapo"), "TP-LINK"),
]


def guess_brand(*texts: str) -> str:
    s = " ".join(t for t in texts if t).lower()
    for keys, name in BRAND_HINTS:
        for k in keys:
            if k in s:
                return name
    return ""
