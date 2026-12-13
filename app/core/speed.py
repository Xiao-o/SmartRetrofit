"""车辆测速：两线标定 + 轨迹跟踪。

思路（不需要相机内参，现场用一根卷尺就能标定）：

1. 在画面上画两条水平线 L1、L2，量出这两条线在**地面上**的真实间距（米）；
2. 跟踪每台车，记录它的车底中心 y 随时间的变化；
3. 车底从 L1 跨到 L2 的时间差 dt → 速度 = 距离 / dt。

为什么用"车底中心"而不是检测框中心：车顶会随车型高度跳动，车底接触地面，
在透视投影下更接近地面真实位置，误差小得多。

跨线时刻用相邻两次检测的 y 做**线性插值**，所以即使只有 5fps 也能算出
比较准的时间（不是简单地用帧时间戳）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

VEHICLE_CLASSES = ("car", "truck", "bus", "motorcycle", "bicycle", "train")


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    ua = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    ub = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    return inter / max(1e-9, ua + ub - inter)


@dataclass
class Calib:
    """一条通道的测速标定。y1/y2（或 x1/x2）是画面像素坐标。

    ``axis`` 决定线是水平还是竖直：
    - 'y'（默认）：两条水平线，车从 L1 驶向 L2（上下方向），用 y1/y2；
    - 'x'：两条竖直线，车横穿（左右方向），用 x1/x2。
    """
    on: int = 0
    y1: float = 0.0
    y2: float = 0.0
    meters: float = 10.0        # 两条线之间的真实距离
    limit: float = 0.0          # 限速 km/h，0 = 不判超速
    axis: str = "y"             # 'y' 上下（水平线）/'x' 左右（竖直线）

    @property
    def valid(self) -> bool:
        if not self.on or self.meters <= 0:
            return False
        if self.axis == "x":
            return abs(self.y2 - self.y1) >= 8   # x1/x2 复用到 y1/y2 存储
        return abs(self.y2 - self.y1) >= 8

    @property
    def y_top(self) -> float:
        return min(self.y1, self.y2)

    @property
    def y_bottom(self) -> float:
        return max(self.y1, self.y2)

    def to_dict(self) -> dict:
        return {"on": int(self.on), "y1": round(float(self.y1), 1),
                "y2": round(float(self.y2), 1), "meters": float(self.meters),
                "limit": float(self.limit), "axis": self.axis}

    @classmethod
    def from_any(cls, v) -> "Calib":
        if isinstance(v, str):
            import json
            try:
                v = json.loads(v) if v.strip() else {}
            except Exception:
                v = {}
        if not isinstance(v, dict):
            v = {}
        return cls(on=int(v.get("on", 0) or 0), y1=float(v.get("y1", 0) or 0),
                   y2=float(v.get("y2", 0) or 0), meters=float(v.get("meters", 10) or 10),
                   limit=float(v.get("limit", 0) or 0),
                   axis=str(v.get("axis") or "y"))


@dataclass
class _Track:
    box: Tuple[float, float, float, float]
    last: float
    hist: List[Tuple[float, float]] = field(default_factory=list)   # (t, 车底 y)
    t1: Optional[float] = None
    t2: Optional[float] = None
    speed: float = 0.0
    plate: str = ""
    plate_ts: float = 0.0
    plate_box: Tuple[float, float, float, float] = (0, 0, 0, 0)


class SpeedTracker:
    """把检测结果变成"这台车现在多少 km/h"。"""

    def __init__(self, calib: Calib):
        self.calib = calib
        self.tracks: Dict[int, _Track] = {}
        self._next_id = 1
        #: 最近一次测到的速度（给界面/接口用）
        self.last_speed = 0.0

    # ---------- 主逻辑 ----------
    def update(self, dets: list, now: float) -> None:
        """就地写入 det.speed（km/h）。不满足标定条件时什么都不做。"""
        if not self.calib.valid:
            for d in dets:
                d.speed = 0.0
            return
        L1, L2 = self.calib.y1, self.calib.y2
        horizontal = (self.calib.axis != "x")   # axis='y' 用水平线 + 车底 y；'x' 用竖直线 + 中心 x
        vehs = [d for d in dets if d.cls_name in VEHICLE_CLASSES]
        used = set()
        results: List[Tuple[int, float]] = []
        for d in dets:
            d.speed = 0.0
        for d in vehs:
            box = tuple(float(v) for v in d.xyxy)
            tid = self._match(box)
            if tid is None:
                tid = self._next_id
                self._next_id += 1
                self.tracks[tid] = _Track(box=box, last=now)
            tr = self.tracks[tid]
            used.add(tid)
            tr.box = box
            tr.last = now
            if horizontal:
                # 车底 = 框底边 y（接触地面，透视下最接近真实位置）
                cy = box[3]
            else:
                # 竖直线（横穿）：用车中心 x 跨线
                cy = (box[0] + box[2]) / 2.0
            # 记录轨迹（只保留最近 40 个点，够算跨线）
            tr.hist.append((now, cy))
            if len(tr.hist) > 40:
                del tr.hist[:-40]
            # 检测两条线的跨越时刻：用跨线前后多个采样点做最小二乘直线拟合，
            # 求过线时刻，比单用相邻两点线性插值更抗噪、更准。
            if len(tr.hist) >= 4:
                for line, attr in ((L1, "t1"), (L2, "t2")):
                    if getattr(tr, attr) is not None:
                        continue
                    # 找跨线点对：上一帧在线一侧、这一帧在另一侧
                    crossed = None
                    for k in range(1, len(tr.hist)):
                        (t0, y0), (t1, y1) = tr.hist[k - 1], tr.hist[k]
                        if (y0 - line) * (y1 - line) <= 0 and y1 != y0:
                            crossed = k
                            break
                    if crossed is None:
                        continue
                    # 取跨线点前后各 2 个采样点，最小二乘拟合 y = a*t + b
                    lo = max(0, crossed - 2)
                    hi = min(len(tr.hist), crossed + 3)
                    pts = tr.hist[lo:hi]
                    ts = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    n = len(pts)
                    st_ = sum(ts); sy = sum(ys)
                    stt = sum(t * t for t in ts)
                    sty = sum(t * y for t, y in pts)
                    den = n * stt - st_ * st_
                    if abs(den) < 1e-9:
                        continue
                    a = (n * sty - st_ * sy) / den      # 斜率 dy/dt
                    b = (sy - a * st_) / n              # 截距
                    if abs(a) < 1e-9:
                        continue
                    tc = (line - b) / a                 # 过线时刻
                    setattr(tr, attr, tc)
            if tr.t1 is not None and tr.t2 is not None and tr.speed <= 0:
                dt = abs(tr.t2 - tr.t1)
                if 0.05 <= dt <= 8.0:
                    v = self.calib.meters / dt * 3.6
                    if 2.0 <= v <= 260.0:
                        tr.speed = v
                        results.append((tid, v))
            if tr.speed > 0:
                d.speed = tr.speed
                self.last_speed = tr.speed
        # 清理久未出现的轨迹
        for tid in [k for k, t in self.tracks.items() if now - t.last > 4.0]:
            self.tracks.pop(tid, None)
        # 一台车跨完两条线后，把它从"已测速"名单里挪出去，等它下次再来
        for tid, _ in results:
            tr = self.tracks.get(tid)
            if tr:
                tr.hist = [h for h in tr.hist if h[0] >= (tr.t2 or 0)][:2]

    def _match(self, box: Sequence[float]) -> Optional[int]:
        """找同一个目标：优先 IoU，退而用"中心距离相对车长"。

        快速车在 5fps 下相邻两帧能挪 80px，IoU 会掉到 0.2 以下，
        只按 IoU 匹配会把同一台车当成新车，测速永远算不出来。
        """
        best, best_iou = None, 0.25
        for tid, tr in self.tracks.items():
            v = _iou(box, tr.box)
            if v > best_iou:
                best, best_iou = tid, v
        if best is not None:
            return best
        cx = (box[0] + box[2]) / 2.0
        cy = (box[1] + box[3]) / 2.0
        diag = max(1.0, ((box[2] - box[0]) ** 2 + (box[3] - box[1]) ** 2) ** 0.5)
        cand, cand_d = None, diag * 0.9
        for tid, tr in self.tracks.items():
            tx = (tr.box[0] + tr.box[2]) / 2.0
            ty = (tr.box[1] + tr.box[3]) / 2.0
            d = ((cx - tx) ** 2 + (cy - ty) ** 2) ** 0.5
            if d < cand_d:
                cand, cand_d = tid, d
        return cand

    # ---------- 车牌缓存 ----------
    def plate_slot(self, box: Sequence[float], now: float, ttl: float = 6.0):
        """返回该车是否需要重新识别车牌（同一台车 6 秒内不重复识别，省 CPU）。"""
        tid = self._match(box)
        if tid is None:
            return True
        tr = self.tracks[tid]
        if tr.plate and now - tr.plate_ts < ttl:
            return False
        return True

    def set_plate(self, box: Sequence[float], plate: str, now: float) -> None:
        tid = self._match(box)
        if tid is not None:
            tr = self.tracks[tid]
            if plate:
                tr.plate = plate
                tr.plate_ts = now

    def plate_of(self, box: Sequence[float], now: float, ttl: float = 6.0) -> str:
        tid = self._match(box)
        if tid is None:
            return ""
        tr = self.tracks[tid]
        return tr.plate if now - tr.plate_ts < ttl else ""

    def show_speed(self, box: Sequence[float]) -> float:
        tid = self._match(box)
        if tid is None:
            return 0.0
        return self.tracks[tid].speed
