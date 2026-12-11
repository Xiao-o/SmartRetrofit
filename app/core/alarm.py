"""声光报警：本地音频 + 网络声光报警器（HTTP 联动）+ 视觉信号。"""
from __future__ import annotations

import math
import queue
import shutil
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests

from ..config import DATA_DIR

TONE_DIR = DATA_DIR / "sounds"
TONE_DIR.mkdir(parents=True, exist_ok=True)


def _pick_player() -> List[str]:
    """挑一个能播 WAV 的命令行播放器（非 Windows 平台用）。

    按"大概率已装且不需要独占声卡"的顺序：paplay → aplay → ffplay。
    一个都没有就返回空表，报警只闪屏不响，不影响其它功能。
    """
    for cmd in (["paplay"], ["aplay", "-q"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
        if shutil.which(cmd[0]):
            return cmd
    return []


def _tone(path: Path, segs, rate: int = 22050, vol: float = 0.55) -> None:
    """segs: [(freq, dur, gap)]，freq=0 表示静音。"""
    frames = bytearray()
    for freq, dur, gap in segs:
        n = int(rate * dur)
        for i in range(n):
            if freq <= 0:
                v = 0.0
            else:
                # 加包络，避免爆音
                env = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.01))
                v = math.sin(2 * math.pi * freq * i / rate) * vol * env
            frames += struct.pack("<h", int(max(-1, min(1, v)) * 32767))
        g = int(rate * gap)
        frames += b"\x00\x00" * g
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def ensure_tones() -> Dict[str, Path]:
    tones = {
        "critical": TONE_DIR / "critical.wav",
        "warning": TONE_DIR / "warning.wav",
        "info": TONE_DIR / "info.wav",
    }
    if not tones["critical"].exists():
        # 急促警笛：高低交替 4 轮
        segs = []
        for _ in range(4):
            segs += [(1180, 0.18, 0.02), (1560, 0.18, 0.02)]
        _tone(tones["critical"], segs, vol=0.7)
    if not tones["warning"].exists():
        _tone(tones["warning"], [(920, 0.30, 0.06), (920, 0.30, 0.06)], vol=0.6)
    if not tones["info"].exists():
        _tone(tones["info"], [(660, 0.14, 0.04)], vol=0.45)
    return tones


class AlarmManager:
    """报警调度：声音 / 网络声光报警器 / 回调（供 UI 闪屏）。"""

    def __init__(self, cfg_getter: Callable[[], dict]):
        self._cfg = cfg_getter
        self.tones = ensure_tones()
        self.q: "queue.Queue[tuple]" = queue.Queue(maxsize=200)
        self._stop = False
        self.on_visual: Optional[Callable[[dict], None]] = None
        try:
            import winsound  # noqa
            self._winsound = winsound
        except Exception:
            self._winsound = None
        # Linux 没有 winsound，改用系统播放器放同一批生成的 WAV。
        # paplay（PulseAudio）→ aplay（ALSA）→ ffplay，按顺序挑第一个存在的。
        self._player = [] if self._winsound else _pick_player()
        self._play_proc = None
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()
        self.muted = False

    def push(self, severity: str, event: dict) -> None:
        try:
            self.q.put_nowait((severity, event))
        except queue.Full:
            pass

    def _loop(self) -> None:
        while not self._stop:
            try:
                severity, ev = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            cfg = self._cfg().get("alarm", {})
            # 视觉
            if cfg.get("visual", True) and self.on_visual and not self.muted:
                try:
                    self.on_visual(ev)
                except Exception:
                    pass
            # 声音
            if cfg.get("sound", True) and not self.muted:
                p = self.tones.get(severity, self.tones["warning"])
                if self._winsound:
                    try:
                        flags = self._winsound.SND_FILENAME | self._winsound.SND_ASYNC
                        self._winsound.PlaySound(str(p), flags)
                    except Exception:
                        pass
                elif self._player:
                    self._play_async(p)
            # 网络声光报警器 / 第三方联动
            url = (cfg.get("webhook") or "").strip()
            if url and not self.muted:
                threading.Thread(target=self._post, args=(url, ev), daemon=True).start()

    def _play_async(self, path: Path) -> None:
        """非阻塞播放：连响会叠起来很难听，所以先收掉上一条。"""
        try:
            if self._play_proc is not None and self._play_proc.poll() is None:
                self._play_proc.kill()
        except Exception:
            pass
        try:
            self._play_proc = subprocess.Popen(
                [*self._player, str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, start_new_session=True)
        except Exception:
            self._play_proc = None

    @staticmethod
    def _post(url: str, ev: dict) -> None:
        try:
            requests.post(url, json=ev, timeout=3)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop = True
        if self._winsound:
            try:
                self._winsound.PlaySound(None, self._winsound.SND_PURGE)
            except Exception:
                pass
        try:
            if self._play_proc is not None and self._play_proc.poll() is None:
                self._play_proc.kill()
        except Exception:
            pass
