"""多路视频抓取：RTSP / 本地视频 / USB 摄像头 / 模拟源，含自动重连与帧率统计。"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import cv2
import numpy as np

from .imgio import move_into, temp_clip_path

# OpenCV 的 FFmpeg 后端通过环境变量控制；TCP 传输 + 超时，避免断流时线程卡死
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|stimeout;4000000|max_delay;500000|fflags;nobuffer|flags;low_delay",
)

cv2.setNumThreads(2)

# ---------------------------------------------------------------- 视频源类型
KIND_DEMO = "demo"     # 内置演示素材
KIND_NET = "net"       # RTSP / ONVIF / HTTP-MJPEG
KIND_FILE = "file"     # 本地视频文件（循环播放）
KIND_USB = "usb"       # USB / 内置摄像头

#: 视频源类型 -> 中文名，UI 与日志共用一份，避免两处写死不一致
KIND_ZH = {
    KIND_NET: "网络摄像机",
    KIND_FILE: "本地视频",
    KIND_USB: "USB 摄像头",
    KIND_DEMO: "演示源",
}

#: 本地文件找不到路时按这些目录兜底找
_FILE_SEARCH_HINT = ("videos", "data", "dist")


def _cam_backend() -> int:
    """USB 摄像头的后端：Windows 用 DirectShow，Linux 用 V4L2。

    不指定后端时 OpenCV 在 Linux 上也能挑到 V4L2，但多路同时打开时
    枚举顺序不固定，显式指定更稳。常量不存在就退回 CAP_ANY。
    """
    try:
        if sys.platform.startswith("win"):
            return cv2.CAP_DSHOW
        if sys.platform.startswith("linux"):
            return getattr(cv2, "CAP_V4L2", cv2.CAP_ANY)
    except Exception:
        pass
    return getattr(cv2, "CAP_ANY", 0)


def _open_cam(idx: int):
    """按平台后端打开摄像头；该后端不支持时退回默认后端。"""
    be = _cam_backend()
    try:
        cap = cv2.VideoCapture(int(idx), be)
        if cap is not None and cap.isOpened():
            return cap
        try:
            cap.release()
        except Exception:
            pass
    except Exception:
        pass
    return cv2.VideoCapture(int(idx))


def list_cameras(max_index: int = 6) -> List[Tuple[int, str, int, int]]:
    """枚举可用的 USB / 内置摄像头。

    打开一次、读一帧再释放——只看 isOpened() 不够：某些虚拟摄像头
    （OBS、EpocCam）能打开却永远不吐帧，列进去只会让人选到一个黑屏。
    返回 [(索引, 名称, 宽, 高)]，按索引升序。
    """
    out: List[Tuple[int, str, int, int]] = []
    for i in range(max(1, int(max_index))):
        cap = None
        try:
            cap = _open_cam(i)
            if not cap or not cap.isOpened():
                continue
            ok, img = cap.read()
            if ok and img is not None:
                out.append((i, f"摄像头 {i}", int(img.shape[1]), int(img.shape[0])))
        except Exception:
            pass
        finally:
            try:
                if cap is not None:
                    cap.release()
            except Exception:
                pass
    return out


def parse_source(url: str, protocol: str = "") -> Tuple[str, str]:
    """把数据库里的 (地址, 协议) 解析成 (类型, 规范化地址)。

    历史数据只有 rtsp_url 一列、没有类型，所以这里既认协议字段，
    也认地址前缀：`usb://0`、`file:///D:/a.mp4`、纯数字 `0` 都要能认出来。
    """
    raw = (url or "").strip()
    proto = (protocol or "").strip().lower()
    low = raw.lower()

    if proto == KIND_DEMO or low.startswith("demo://"):
        return KIND_DEMO, "demo://0"

    if proto in (KIND_FILE, "video", "video-file", "local") or low.startswith("file://"):
        if low.startswith("file://"):
            try:
                path = unquote(urlparse(raw).path)
            except Exception:
                path = raw[7:]
            # Windows 下 urlparse 会给出 /D:/x.mp4，去掉前导斜杠
            if re.match(r"^/[A-Za-z]:", path):
                path = path[1:]
            path = os.path.normpath(path)
        else:
            path = raw
        return KIND_FILE, _resolve_file(path)

    idx_src = ""
    if proto == KIND_USB:
        idx_src = raw.replace("usb://", "")
    elif low.startswith("usb://"):
        idx_src = raw[6:]
    elif raw.isdigit() and proto in ("",):
        # 纯数字只有协议为空时才当摄像头索引，避免把 rtsp 地址里的 "1" 误判
        idx_src = raw
    if idx_src != "" or low.startswith("usb"):
        digits = re.sub(r"\D", "", idx_src) or "0"
        return KIND_USB, f"usb://{int(digits)}"

    return KIND_NET, raw


def _resolve_file(path: str) -> str:
    """把本地视频路径规范化成绝对路径；相对路径按当前目录与常见目录试探。"""
    if not path:
        return ""
    path = os.path.expanduser(path)
    if os.path.isabs(path):
        return os.path.normpath(path)
    cand = os.path.abspath(path)
    if os.path.isfile(cand):
        return cand
    for base in _FILE_SEARCH_HINT:
        p = os.path.abspath(os.path.join(base, path))
        if os.path.isfile(p):
            return p
    return cand


def _short_path(p: str) -> str:
    """取 Windows 8.3 短路径。cv2 读中文路径会失败，短路径里没有非 ASCII 字符。"""
    if sys.platform != "win32":
        return str(p)
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(600)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, 600)
        return buf.value if n else str(p)
    except Exception:
        return str(p)


def open_capture(url: str, protocol: str = "") -> Optional[cv2.VideoCapture]:
    """按源类型打开 VideoCapture。测试连接与实际播放共用同一套判定。"""
    kind, addr = parse_source(url, protocol)
    try:
        if kind == KIND_USB:
            idx = int(re.sub(r"\D", "", addr) or 0)
            cap = _open_cam(idx)
        elif kind == KIND_FILE:
            if not addr or not os.path.isfile(addr):
                return None
            cap = cv2.VideoCapture(addr)
        elif addr.lower().startswith(("http://", "https://")) and "mjpg" in addr.lower():
            cap = cv2.VideoCapture(addr, cv2.CAP_FFMPEG)
        else:
            cap = cv2.VideoCapture(addr, cv2.CAP_FFMPEG)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        if not cap or not cap.isOpened():
            try:
                cap.release()
            except Exception:
                pass
            return None
        return cap
    except Exception:
        return None


def put_osd_text(img: np.ndarray, text: str, org: Tuple[int, int],
                 scale: float = 0.7, fg: Tuple[int, int, int] = (238, 244, 252),
                 edge: Tuple[int, int, int] = (10, 12, 16), thick: int = 1) -> None:
    """在帧上写一行字，带真正的描边（不是把同一串字画两遍）。

    为什么不能连画两遍：OpenCV 的 putText 只要加粗，每个字的宽度就会变大，
    19 个字符叠下来末尾能错开十几像素，看上去就像“时间重复显示了两行”。
    这里改成先画一层蒙版、膨胀一圈当描边，再把字贴回原图，字只有一份。
    """
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    pad = 2
    w, h = tw + pad * 2, th + base + pad * 2
    mask = np.zeros((h, w), np.uint8)
    cv2.putText(mask, text, (pad, pad + th), font, scale, 255, thick, cv2.LINE_AA)
    border = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    x, y = max(0, int(org[0])), max(0, int(org[1]))
    if y + h > img.shape[0] or x + w > img.shape[1]:
        return
    sub = img[y:y + h, x:x + w].astype(np.float32)
    a = (mask.astype(np.float32) / 255.0)[..., None]
    b = (border.astype(np.float32) / 255.0)[..., None]
    out = sub * (1 - b) + np.array(edge, np.float32) * b
    out = out * (1 - a) + np.array(fg, np.float32) * a
    img[y:y + h, x:x + w] = out.astype(np.uint8)


class DemoSource:
    """无真实设备时的演示源：用静态大图做缓慢推拉，输出接近真实监控的画面。"""

    def __init__(self, image_path: str, size: Tuple[int, int] = (1280, 720)):
        # cv2.imread 走 ANSI 代码页，碰到中文路径（很多人把程序解压到"桌面\新文件夹"）
        # 直接返回 None，界面就变成"演示素材缺失"。用 np.fromfile + imdecode 绕过。
        self.img = None
        try:
            buf = np.fromfile(str(image_path), dtype=np.uint8)
            if buf.size:
                self.img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:
            self.img = None
        if self.img is None:
            try:
                self.img = cv2.imread(str(image_path))
            except Exception:
                self.img = None
        self.size = size
        self._t0 = time.time()
        self._tick = 0

    def ok(self) -> bool:
        return self.img is not None

    def read(self) -> Optional[np.ndarray]:
        if self.img is None:
            return None
        self._tick += 1
        W, H = self.size
        h, w = self.img.shape[:2]
        t = (time.time() - self._t0) * 0.12
        scale = 1.05 + 0.05 * np.sin(t * 0.7)
        cw, ch = w / scale, h / scale
        cx = (w - cw) / 2 + np.sin(t) * cw * 0.06
        cy = (h - ch) / 2 + np.cos(t * 0.8) * ch * 0.04
        x1, y1 = int(max(0, cx)), int(max(0, cy))
        crop = self.img[y1:int(min(h, cy + ch)), x1:int(min(w, cx + cw))]
        if crop.size == 0:
            crop = self.img
        frame = cv2.resize(crop, (W, H), interpolation=cv2.INTER_LINEAR)
        # 模拟真实监控的 OSD 时间：只画一遍（描边单独做），放在左下角，
        # 免得和视频墙每格左上角的通道名、帧率挤在一起。
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        put_osd_text(frame, ts, (16, H - 34))
        # 轻微噪声，避免看起来完全静止
        if self._tick % 2 == 0:
            n = np.random.randint(0, 6, frame.shape[:2] + (1,), dtype=np.uint8)
            frame = cv2.add(frame, np.repeat(n, 3, axis=2))
        return frame


class DeviceStream:
    """单路视频流工作线程。"""

    def __init__(self, device: dict, demo_image: str = ""):
        self.dev = device
        self.id = int(device["id"])
        self.name = device.get("name") or f"设备{self.id}"

        # 源类型：net / file / usb / demo，解析结果同时把地址规范化
        self.kind, self.addr = parse_source(device.get("rtsp_url") or "",
                                            device.get("protocol") or "")
        self.url = self.addr
        self.demo = self.kind == KIND_DEMO
        self.protocol = (device.get("protocol") or "").strip().lower()

        # 本地文件：循环播放 + 按片源帧率节流，否则会以几百帧每秒空转 CPU
        self.loop = bool(int(device.get("loop", 1) if device.get("loop") is not None else 1))
        self.file_path = self.addr if self.kind == KIND_FILE else ""
        self.usb_index = 0
        if self.kind == KIND_USB:
            self.usb_index = int(re.sub(r"\D", "", self.addr) or 0)
        self.loops = 0
        self.src_fps = 0.0

        self._demo_img = demo_image
        self._demo: Optional[DemoSource] = None

        self.lock = threading.Lock()
        self.frame: Optional[np.ndarray] = None
        self.frame_ts: float = 0.0
        self.seq: int = 0
        self.dets: List = []
        self.dets_ts: float = 0.0
        self.raw_dets: List = []   # 未经平滑的原始检测框（供计数/静场复用，避免二次平滑）
        self.status = "idle"       # idle / connecting / online / offline / stopped
        self.error = ""
        self.fps = 0.0
        self.width = 0
        self.height = 0
        self.frames = 0
        self.online_since = 0.0
        self.record_until = 0.0
        self._writer = None
        self._clip_path = ""
        self._clip_tmp = ""

        self._stop = False
        self._th: Optional[threading.Thread] = None
        self._cap: Optional[cv2.VideoCapture] = None

    # ---------- 生命周期 ----------
    def set_name(self, name: str) -> None:
        """改名不必重建流，视频墙标题会跟着刷新。"""
        if name:
            self.name = str(name)

    def start(self) -> None:
        self._stop = False
        self._th = threading.Thread(target=self._run, name=f"stream-{self.id}", daemon=True)
        self._th.start()

    def stop(self) -> None:
        self._stop = True
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
        if self._th:
            self._th.join(timeout=3)
        self._close_writer()
        self.status = "stopped"

    # ---------- 主循环 ----------
    def _run(self) -> None:
        if self.kind == KIND_DEMO:
            self._run_demo()
            return
        if self.kind == KIND_FILE:
            self._run_file()
            return
        if self.kind == KIND_USB:
            self._run_usb()
            return

        backoff = 1.0
        while not self._stop:
            if not self.url:
                self.status, self.error = "offline", "未配置视频地址"
                time.sleep(2)
                continue
            self.status = "connecting"
            cap = self._open()
            if cap is None:
                self.status = "offline"
                self.error = self.error or "连接失败"
                time.sleep(backoff)
                backoff = min(30.0, backoff * 1.6)
                continue
            backoff = 1.0
            self._cap = cap
            self.status = "online"
            self.error = ""
            self.online_since = time.time()
            fails = 0
            t_last = time.time()
            cnt = 0
            while not self._stop:
                ok, img = cap.read()
                if not ok or img is None:
                    fails += 1
                    if fails >= 3:
                        break
                    time.sleep(0.05)
                    continue
                fails = 0
                self._publish(img)
                cnt += 1
                now = time.time()
                if now - t_last >= 1.0:
                    self.fps = cnt / (now - t_last)
                    cnt, t_last = 0, now
            try:
                cap.release()
            except Exception:
                pass
            self._cap = None
            self._close_writer()
            if not self._stop:
                self.status = "offline"
                self.error = "视频流中断，正在重连"
                time.sleep(2.0)

    def _run_file(self) -> None:
        """本地视频：按片源帧率播放，读完自动从头循环。

        不能用主循环那套「读失败就重连」——文件读完必然读到空帧，
        那样每放一遍就会闪一次 offline，视频墙上会看到状态灯反复跳。
        """
        if not self.file_path or not os.path.isfile(self.file_path):
            self.status, self.error = "offline", "本地视频文件不存在"
            return

        while not self._stop:
            cap = cv2.VideoCapture(self.file_path)
            if not cap or not cap.isOpened():
                # 中文路径同样会被 ANSI 转换吃掉，退回 8.3 短路径再试一次
                alt = _short_path(self.file_path)
                if alt != self.file_path:
                    try:
                        cap.release()
                    except Exception:
                        pass
                    cap = cv2.VideoCapture(alt)
                self.status = "offline"
                self.error = "无法打开本地视频（编码不受支持？）"
                try:
                    cap.release()
                except Exception:
                    pass
                time.sleep(3.0)
                continue

            fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            # 有些文件（尤其是手机录的）FPS 报 0 或离谱值，兜底按 25 帧播
            frame_fps = fps if 5.0 <= fps <= 120.0 else 25.0
            self.src_fps = round(fps, 2) if fps else 0.0
            interval = 1.0 / frame_fps
            self.status, self.error = "online", ""
            self.online_since = time.time()
            self.fps = frame_fps

            t_next = time.time()
            t_last = time.time()
            cnt = 0
            while not self._stop:
                ok, img = cap.read()
                if not ok or img is None:
                    if self.loop:
                        # 用 seek 回开头，比重新 new 一个 VideoCapture 快得多
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        self.loops += 1
                        t_next = time.time()
                        ok2, img2 = cap.read()
                        if not ok2 or img2 is None:
                            break          # seek 也读不到 -> 文件坏了，走重建
                        img = img2
                    else:
                        break
                self._publish(img)
                cnt += 1
                now = time.time()
                if now - t_last >= 1.0:
                    # 显示实际播出去的帧率：解码跟不上片源时这里会低于标称值
                    self.fps = cnt / (now - t_last)
                    cnt, t_last = 0, now
                t_next += interval
                delay = t_next - now
                if delay > 0:
                    time.sleep(delay)
                else:
                    t_next = time.time()   # 解码跟不上就放弃补偿，别越积越多

            try:
                cap.release()
            except Exception:
                pass
            self._close_writer()
            if self._stop:
                break
            if not self.loop:
                self.status = "offline"
                self.error = "播放完毕"
                break
            time.sleep(0.3)

    def _run_usb(self) -> None:
        """USB / 内置摄像头：独占设备，断了按短退避重连（插拔后能自己接回来）。"""
        backoff = 1.0
        while not self._stop:
            cap = _open_cam(self.usb_index)
            if cap and cap.isOpened():
                # 先要 1280×720，设备不支持时驱动会自动退回最接近的模式
                try:
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                except Exception:
                    pass
            if not cap or not cap.isOpened():
                try:
                    cap.release()
                except Exception:
                    pass
                self.status = "offline"
                self.error = f"摄像头 {self.usb_index} 打不开（未连接或被其他程序占用）"
                time.sleep(backoff)
                backoff = min(10.0, backoff * 1.5)
                continue

            backoff = 1.0
            self._cap = cap
            self.status, self.error = "online", ""
            self.online_since = time.time()
            fails = 0
            t_last = time.time()
            cnt = 0
            got = 0
            while not self._stop:
                ok, img = cap.read()
                if not ok or img is None:
                    fails += 1
                    # 摄像头偶发丢帧比网络流常见，容忍 20 帧再判死
                    if fails >= 20:
                        break
                    time.sleep(0.03)
                    continue
                fails = 0
                got += 1
                self._publish(img)
                cnt += 1
                now = time.time()
                if now - t_last >= 1.0:
                    self.fps = cnt / (now - t_last)
                    cnt, t_last = 0, now
            try:
                cap.release()
            except Exception:
                pass
            self._cap = None
            self._close_writer()
            if not self._stop:
                self.status = "offline"
                self.error = "摄像头断开，正在重连"
                time.sleep(1.0)

    def _run_demo(self) -> None:
        if self._demo is None:
            self._demo = DemoSource(self._demo_img, (1280, 720))
        if not self._demo.ok():
            self.status, self.error = "offline", "演示素材缺失"
            return
        self.status = "online"
        self.online_since = time.time()
        self.fps = 12.0
        interval = 1 / 12.0
        while not self._stop:
            img = self._demo.read()
            if img is not None:
                self._publish(img)
            time.sleep(interval)

    def _open(self) -> Optional[cv2.VideoCapture]:
        cap = open_capture(self.url, self.protocol)
        if cap is None:
            if self.kind == KIND_FILE and not os.path.isfile(self.url):
                self.error = "本地视频文件不存在"
            elif self.kind == KIND_USB:
                self.error = f"摄像头 {self.usb_index} 打不开"
            elif self.url.lower().startswith(("http://", "https://")):
                self.error = "无法打开视频源（网络/编码不匹配）"
            else:
                self.error = "无法打开视频源（网络/账号/编码不匹配）"
            return None
        try:
            ok, img = cap.read()
            if not ok or img is None:
                cap.release()
                self.error = "打开成功但无数据（检查 RTSP 路径或认证）"
                return None
            self._publish(img)
            return cap
        except Exception as e:
            self.error = str(e)
            return None

    def _publish(self, img: np.ndarray) -> None:
        with self.lock:
            self.frame = img
            self.frame_ts = time.time()
            self.seq += 1
            self.frames += 1
            self.height, self.width = img.shape[:2]
        if self.record_until > time.time():
            self._write_clip(img)

    # ---------- 取值 ----------
    def snapshot(self) -> Optional[np.ndarray]:
        with self.lock:
            return None if self.frame is None else self.frame.copy()

    def set_dets(self, dets: List) -> None:
        with self.lock:
            self.dets = dets
            self.dets_ts = time.time()

    def set_raw_dets(self, dets: List) -> None:
        with self.lock:
            self.raw_dets = list(dets)

    def get_raw_dets(self) -> List:
        with self.lock:
            if time.time() - self.dets_ts > 3.0:
                return []
            return list(self.raw_dets)

    def get_dets(self) -> List:
        with self.lock:
            if time.time() - self.dets_ts > 3.0:
                return []
            return self.dets

    def info(self) -> dict:
        return {
            "id": self.id, "name": self.name, "status": self.status,
            "fps": round(self.fps, 1), "error": self.error,
            "w": self.width, "h": self.height, "seq": self.seq,
            "kind": self.kind, "loops": self.loops, "src_fps": self.src_fps,
        }

    # ---------- 事件录制 ----------
    def start_record(self, path: str, seconds: int = 8, fps: float = 15.0) -> str:
        try:
            self._close_writer()
            self._clip_path = path
            w = max(320, self.width or 1280)
            h = max(240, self.height or 720)
            # 4K 源直接录 4K 太吃 CPU，等比缩到 1080p 以内（仍是原比例，不变形）
            sc = min(1.0, 1920.0 / w, 1080.0 / h)
            if sc < 1.0:
                w, h = int(w * sc), int(h * sc)
            w -= w % 2
            h -= h % 2
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            # 安装目录可能含中文，cv2.VideoWriter 打不开中文路径（只留几十字节空文件），
            # 先写 %TEMP% 下的 ASCII 临时文件，关闭时再移到目标路径。
            self._clip_tmp = temp_clip_path(path)
            self._writer = cv2.VideoWriter(self._clip_tmp, fourcc, fps, (w, h))
            if not self._writer.isOpened():
                self._writer = None
                self._clip_tmp = ""
                self.error = "录像器打开失败（mp4v 编码不可用）"
                return ""
            self.record_until = time.time() + max(2, seconds)
            return path
        except Exception as e:
            self.error = f"录像失败: {e}"
            return ""

    def _write_clip(self, img: np.ndarray) -> None:
        try:
            if self._writer is not None and self._writer.isOpened():
                h, w = img.shape[:2]
                if (w, h) != (int(self._writer.get(3)), int(self._writer.get(4))):
                    img = cv2.resize(img, (int(self._writer.get(3)), int(self._writer.get(4))))
                self._writer.write(img)
        except Exception:
            pass

    def _close_writer(self) -> None:
        self.record_until = 0
        tmp, dst = self._clip_tmp, self._clip_path
        self._clip_tmp = ""
        if self._writer is not None:
            try:
                self._writer.release()
            except Exception:
                pass
            self._writer = None
        # 录像写完：把 ASCII 临时文件移到最终（可能含中文的）路径
        if tmp and dst:
            move_into(tmp, dst)
