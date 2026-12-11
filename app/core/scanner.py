"""局域网设备发现：网段枚举 + 端口扫描 + RTSP/ONVIF/HTTP 指纹识别。"""
from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, Iterable, List, Optional

import psutil

from . import onvif as onvif_mod

# 视频类设备常见端口
PROBE_PORTS = [554, 80, 8000, 8080, 37777, 34567, 8554, 8899, 443, 81, 8001, 10554]
RTSP_PORTS = [554, 8554, 10554, 1554]


def local_subnets() -> List[str]:
    """返回本机所在 /24 网段，如 192.168.1.0/24。"""
    nets: List[str] = []
    try:
        for name, addrs in psutil.net_if_addrs().items():
            if name.lower().startswith(("lo", "loopback", "蓝牙")):
                continue
            for a in addrs:
                if a.family != socket.AF_INET or not a.address:
                    continue
                ip = a.address
                if ip.startswith(("127.", "169.254.")):
                    continue
                mask = a.netmask or "255.255.255.0"
                try:
                    net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
                except Exception:
                    continue
                if net.prefixlen < 22:
                    net = ipaddress.IPv4Network(f"{ip}/24", strict=False)
                s = str(net)
                if s not in nets:
                    nets.append(s)
    except Exception:
        pass
    if not nets:
        nets = ["192.168.1.0/24"]
    return nets


def _tcp_open(ip: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except Exception:
        return False


def _arp_table() -> Dict[str, str]:
    """ip -> mac（Windows arp -a）。"""
    out: Dict[str, str] = {}
    try:
        txt = subprocess.run(["arp", "-a"], capture_output=True, timeout=6,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                             ).stdout.decode("gbk", "ignore")
        for line in txt.splitlines():
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F\-]{17})", line)
            if m:
                out[m.group(1)] = m.group(2).replace("-", ":").upper()
    except Exception:
        pass
    return out


def oui_vendor(mac: str) -> str:
    """常见安防 OUI 厂商识别。"""
    if not mac:
        return ""
    table = {
        "44:19:B6": "海康威视", "BC:AD:28": "海康威视", "C0:56:E3": "海康威视",
        "4C:BD:8F": "海康威视", "18:68:CB": "海康威视", "A4:14:37": "海康威视",
        "3C:EF:8C": "大华", "90:02:A9": "大华", "E0:50:8B": "大华", "14:A7:8B": "大华",
        "00:12:12": "雄迈", "00:0F:FF": "宇视", "48:EA:63": "宇视",
        "00:1A:2B": "TP-LINK", "3C:84:6A": "TP-LINK", "F4:F2:6D": "TP-LINK",
    }
    return table.get(mac[:8].upper(), "")


class ScanJob:
    """一次扫描任务，支持进度回调与取消。"""

    def __init__(self, subnets: Optional[List[str]] = None,
                 ports: Optional[List[int]] = None,
                 do_onvif: bool = True, aggressive: bool = False):
        self.subnets = subnets or local_subnets()
        self.ports = ports or (PROBE_PORTS if aggressive else [554, 80, 8000, 37777, 34567, 8554])
        self.do_onvif = do_onvif
        self.cancelled = False
        self.results: List[Dict] = []
        self.total = 0
        self.done = 0

    def cancel(self) -> None:
        self.cancelled = True

    def run(self, progress: Optional[Callable[[int, int, str], None]] = None,
            found: Optional[Callable[[Dict], None]] = None) -> List[Dict]:
        hosts: List[str] = []
        for s in self.subnets:
            try:
                net = ipaddress.ip_network(s, strict=False)
            except Exception:
                continue
            for h in net.hosts():
                hosts.append(str(h))
        self.total = len(hosts)
        macs = _arp_table()
        alive: Dict[str, List[int]] = {}

        def probe_host(ip: str):
            open_ports = [p for p in self.ports if _tcp_open(ip, p)]
            return ip, open_ports

        workers = min(128, max(24, len(hosts) // 2))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(probe_host, ip): ip for ip in hosts}
            for f in as_completed(futs):
                if self.cancelled:
                    break
                ip, ports = f.result()
                self.done += 1
                if progress and self.done % 8 == 0:
                    progress(self.done, self.total, ip)
                if ports:
                    alive[ip] = ports

        # ONVIF 组播发现（不依赖端口扫描，速度最快）
        discovered: Dict[str, Dict] = {}
        if self.do_onvif and not self.cancelled:
            if progress:
                progress(self.total, self.total, "ONVIF 组播探测…")
            for d in onvif_mod.ws_discover(timeout=3.0):
                discovered[d["ip"]] = d
                alive.setdefault(d["ip"], [])
                if 80 not in alive[d["ip"]]:
                    alive[d["ip"]].append(80)

        # 逐个指纹识别
        cand = sorted(alive.items(), key=lambda kv: ipaddress.ip_address(kv[0]))
        for idx, (ip, ports) in enumerate(cand):
            if self.cancelled:
                break
            if progress:
                progress(self.total, self.total, f"识别 {ip} ({idx + 1}/{len(cand)})")
            r = self._identify(ip, ports, macs.get(ip, ""), discovered.get(ip))
            if r:
                self.results.append(r)
                if found:
                    found(r)
        return self.results

    def _identify(self, ip: str, ports: List[int], mac: str,
                  d: Optional[Dict]) -> Optional[Dict]:
        rtsp_port = next((p for p in RTSP_PORTS if p in ports), 0)
        http_ports = [p for p in (80, 8080, 8000, 81, 8001, 443) if p in ports]
        banner: Dict[str, str] = {}
        if http_ports:
            banner = onvif_mod.http_banner(ip, http_ports[0])
        brand = onvif_mod.guess_brand(
            banner.get("Server", ""), banner.get("title", ""), banner.get("WWW-Authenticate", ""),
            (d or {}).get("scopes", ""), oui_vendor(mac))

        info = {
            "ip": ip,
            "name": f"{brand or '监控设备'}-{ip.split('.')[-1]}",
            "ports": ports,
            "rtsp_port": rtsp_port,
            "http_port": http_ports[0] if http_ports else 0,
            "mac": mac,
            "brand": brand or oui_vendor(mac),
            "model": "",
            "onvif": bool(d),
            "xaddr": (d or {}).get("xaddr", ""),
            "rtsp_url": "",
            "need_auth": False,
            "banner": banner,
        }
        # ONVIF 优先
        if d and d.get("xaddr"):
            cli = onvif_mod.ONVIFClient(d["xaddr"], timeout=3.5)
            dev = cli.device_info()  # 未授权时返回 None
            if dev:
                info["brand"] = info["brand"] or (_dev_brand(dev.get("manufacturer", "")))
                info["model"] = dev.get("model", "")
                uri = cli.stream_uri("")
                if uri:
                    info["rtsp_url"] = uri
        # RTSP 探测
        if not info["rtsp_url"] and rtsp_port:
            code = onvif_mod.rtsp_probe(ip, rtsp_port, "/")
            if code == 200:
                info["rtsp_url"] = f"rtsp://{ip}:{rtsp_port}/"
            elif code == 401:
                info["need_auth"] = True
                uri = onvif_mod.guess_stream(ip, rtsp_port, max_try=5)
                info["rtsp_url"] = uri or f"rtsp://{ip}:{rtsp_port}/Streaming/Channels/101"
        if not info["rtsp_url"] and not (rtsp_port or info["onvif"]):
            if not http_ports:
                return None  # 只是普通 Web 主机，过滤掉
        return info


def _dev_brand(m: str) -> str:
    m = (m or "").lower()
    if "hik" in m:
        return "海康威视"
    if "dahua" in m or "general" in m:
        return "大华"
    if "uniview" in m or "unv" in m:
        return "宇视"
    return m.upper()


def quick_test(subnets=None) -> str:
    j = ScanJob(subnets=subnets, ports=[554, 80], do_onvif=False)
    t = time.time()
    r = j.run()
    return f"扫描 {j.total} 个地址，发现 {len(r)} 台，用时 {time.time() - t:.1f}s"
