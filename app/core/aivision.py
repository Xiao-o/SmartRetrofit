"""AI 值班员：把 VLM 接到视频流上，做连续的"边看边说"。

与 VlmBrain 的分工：VlmBrain 是"问一句答一句"的纯推理，本模块负责调度——
什么时候抽帧、抽哪一路、结果怎么去重冷却、报警怎么落表。

调度策略（6GB 显存能跑起来的关键）
-------------------------------
1. 单飞：同一时刻只允许一个 VLM 请求在跑，显存不叠罗汉。
2. 丢旧：某路上一帧还没排上队就别再往里塞，永远只处理最新画面。
3. 轮转：多路时按"最久未看"排序，谁最久没看就看谁，避免第一路吃满。
4. 冷却：同一路同类风险 30 秒内只报一次，否则一条字幕能刷出十个报警。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Dict, List, Optional

from .vlm import LEVEL_RANK, LEVEL_SEV, VlmBrain, VlmServer, build_extra


def _plain(text: str) -> str:
    """模型没吐 JSON 时把纯文本当描述；半截 JSON 片段一律丢掉，别在字幕上露出来。"""
    t = (text or "").strip()
    if not t or t.startswith("{") or '"risk"' in t or '"behavior"' in t:
        return ""
    return t[:120]


class AiDuty:
    """AI 值班员。挂在 Engine 上，跟着引擎一起起停。"""

    def __init__(self, brain: VlmBrain, cfg: dict,
                 get_stream=None, get_dev=None,
                 on_record: Optional[Callable[[dict], None]] = None,
                 on_alert: Optional[Callable[[dict], None]] = None,
                 on_log: Optional[Callable[[str, str], None]] = None):
        self.brain = brain
        self.cfg = cfg
        self.get_stream = get_stream          # (did) -> DeviceStream | None
        self.get_dev = get_dev                # (did) -> dict | None
        self.on_record = on_record
        self.on_alert = on_alert
        self.on_log = on_log or (lambda m, lv="info": None)

        self.running = False
        self._thread: Optional[threading.Thread] = None
        self.targets: List[int] = []          # 值守的设备 id
        self.mode = "behavior"                # scene | behavior | night
        self.history: deque = deque(maxlen=200)
        self.stats = {"calls": 0, "alerts": 0, "fails": 0, "last_ms": 0, "skip": 0}

        self._last_seen: Dict[int, float] = {}
        self._last_fire: Dict[str, float] = {}
        self._busy = False
        self._stop = threading.Event()

    # ---------------------------------------------------------------- 配置
    def _p(self, key: str, default):
        return (self.cfg.get("vlm") or {}).get(key, default)

    def apply(self, cfg: dict) -> None:
        self.cfg = cfg

    def set_targets(self, ids: List[int]) -> None:
        self.targets = [int(i) for i in ids]
        for i in self.targets:
            self._last_seen.setdefault(i, 0.0)

    # ---------------------------------------------------------------- 起停
    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ai-duty", daemon=True)
        self._thread.start()
        self.on_log("AI 值班员已上岗", "ok")

    def stop(self) -> None:
        self.running = False
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        self._thread = None

    @property
    def busy(self) -> bool:
        return self._busy

    def status(self) -> dict:
        return {
            "running": self.running,
            "busy": self._busy,
            "targets": len(self.targets),
            "mode": self.mode,
            "server": self.brain.server.state,
            "port": self.brain.server.port,
            **self.stats,
        }

    # ---------------------------------------------------------------- 主循环
    def _loop(self) -> None:
        gap = max(1.0, float(self._p("interval", 3.0) or 3.0))
        while self.running and not self._stop.is_set():
            try:
                if not self.targets:
                    self._stop.wait(0.5)
                    continue
                if self.brain.server.state != "ready":
                    self._stop.wait(1.5)
                    continue
                now = time.time()
                # 轮转：挑最久没看的那一路
                cands = []
                for did in self.targets:
                    st = self.get_stream(did) if self.get_stream else None
                    if not st or getattr(st, "status", "") != "online":
                        continue
                    if st.frame is None:
                        continue
                    cands.append((self._last_seen.get(did, 0.0), did))
                if not cands:
                    self._stop.wait(0.4)
                    continue
                cands.sort()
                seen, did = cands[0]
                if now - seen < gap:
                    self._stop.wait(0.15)
                    continue
                st = self.get_stream(did)
                frame = st.snapshot() if st else None
                if frame is None:
                    self._stop.wait(0.2)
                    continue
                self._last_seen[did] = now
                self._busy = True
                try:
                    self._infer(did, frame)
                finally:
                    self._busy = False
            except Exception as e:
                self.on_log(f"AI 值班员异常：{e}", "warn")
                self._stop.wait(1.0)

    # ---------------------------------------------------------------- 单次推理
    def _infer(self, did: int, frame) -> None:
        dev = self.get_dev(did) if self.get_dev else None
        dets = None
        try:
            st = self.get_stream(did) if self.get_stream else None
            dets = st.get_dets() if st else None
        except Exception:
            pass
        extra = build_extra(dev, dets, time_text=time.strftime("%H:%M:%S"))
        r = self.brain.ask(frame, mode=self.mode, extra=extra)
        self.stats["calls"] += 1
        if not r.get("ok"):
            self.stats["fails"] += 1
            return
        self.stats["last_ms"] = int(r.get("ms") or 0)
        risk = r.get("risk") or "normal"
        rec = {
            "ts": time.time(),
            "ts_text": time.strftime("%H:%M:%S"),
            "device_id": did,
            "device_name": (dev or {}).get("name", f"通道{did}"),
            "behavior": r.get("behavior") or _plain(r.get("text", "")),
            "detail": r.get("detail", "") or "",
            "risk": risk,
            "reason": r.get("reason", ""),
            "people": int(r.get("people") or 0),
            "ms": int(r.get("ms") or 0),
            "frame": frame,
        }
        if not rec["behavior"]:
            # 模型这次没给出可用描述（只吐了半截 JSON），不留空行在字幕里
            return
        self.history.appendleft(rec)
        if self.on_record:
            try:
                self.on_record(rec)
            except Exception:
                pass
        # 风险升级才报警，且同类 30 秒内只报一次
        if LEVEL_RANK.get(risk, 0) >= LEVEL_RANK["attention"]:
            key = f"{did}:{risk}"
            cooldown = float(self._p("cooldown", 30) or 30)
            if time.time() - self._last_fire.get(key, 0) >= cooldown:
                self._last_fire[key] = time.time()
                self.stats["alerts"] += 1
                if self.on_alert:
                    try:
                        self.on_alert(rec)
                    except Exception:
                        pass

    # ---------------------------------------------------------------- 单帧问答
    def look_now(self, did: int, mode: str = "") -> dict:
        """界面点"看一眼"：同步跑一次，返回结果给调用方直接显示。"""
        st = self.get_stream(did) if self.get_stream else None
        frame = st.snapshot() if st else None
        if frame is None:
            return {"ok": False, "err": "该通道暂时没有画面", "behavior": "",
                    "detail": "", "risk": "normal", "reason": "", "people": 0, "ms": 0}
        dev = self.get_dev(did) if self.get_dev else None
        extra = build_extra(dev, None, time_text=time.strftime("%H:%M:%S"))
        return self.brain.ask(frame, mode=mode or self.mode, extra=extra)
