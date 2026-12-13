"""车辆测速：多组两线标定 + 轨迹跟踪。

思路（不需要相机内参，现场用一根卷尺就能标定）：

1. 在画面上画两条线 L1、L2，量出这两条线在**地面上**的真实间距（米）；
2. 跟踪每台车，记录它的车底中心 y 随时间的变化；
3. 车底从 L1 跨到 L2 的时间差 dt → 速度 = 距离 / dt。

为什么用"车底中心"而不是检测框中心：车顶会随车型高度跳动，车底接触地面，
在透视投影下更接近地面真实位置，误差小得多。

v1.9.2 起支持**多组测速线**（同一画面里给不同方向、不同车道各配一组线）。
同时把目标关联改成"一对一分配"——旧版允许一条轨迹被多台车同时命中，
路口密集车流会把不同车的时间戳混进同一条轨迹，两条线的过线时刻永远凑不齐，
现场表现就是"标定完了却一直不出速度"。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

VEHICLE_CLASSES = ("car", "truck", "bus", "motorcycle", "bicycle", "train")

#: 一条轨迹保留多长时间的采样点（秒）。慢车跨 5~20 米要十几秒，
#: 太短会丢掉 L1 的过线时刻，于是永远算不出速度。
HIST_SEC = 14.0
#: 过线时刻最多保留多久，超时视为陈旧并清掉重算。
CROSS_TTL = 16.0
#: 相邻两点位移小于该像素数就不算"在动"，避免停车抖动被当成过线。
MIN_STEP_PX = 0.8
#: 合法时间差（秒）：太小会算出离谱速度，太大说明跟错车了。
DT_MIN, DT_MAX = 0.05, 12.0
#: 合法速度（km/h）。
V_MIN, V_MAX = 2.0, 260.0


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
    """一条通道的一组测速标定。y1/y2（或 x1/x2）是画面像素坐标。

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
    name: str = ""              # 分组名，如"由南向北"

    @property
    def valid(self) -> bool:
        if not self.on or self.meters <= 0:
            return False
        return abs(self.y2 - self.y1) >= 8    # axis='x' 时 x1/x2 复用到 y1/y2 存储

    @property
    def y_top(self) -> float:
        return min(self.y1, self.y2)

    @property
    def y_bottom(self) -> float:
        return max(self.y1, self.y2)

    def to_dict(self) -> dict:
        return {"on": int(self.on), "y1": round(float(self.y1), 1),
                "y2": round(float(self.y2), 1), "meters": float(self.meters),
                "limit": float(self.limit), "axis": self.axis, "name": self.name}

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
                   axis=str(v.get("axis") or "y"), name=str(v.get("name") or ""))


def calibs_from(v) -> List[Calib]:
    """把设备里的 ``speed_calib`` 解析成**多组**标定。

    兼容三种存法：
    - 老格式（单组）：``{"on":1,"y1":..,"y2":..,"meters":..}``
    - 新格式（多组）：``{"groups":[{"y1":..,"name":"由南向北"}, ...]}``
    - 直接给 list
    """
    import json
    if isinstance(v, str):
        try:
            v = json.loads(v) if v.strip() else {}
        except Exception:
            v = {}
    if isinstance(v, (list, tuple)):
        groups = list(v)
    elif isinstance(v, dict) and isinstance(v.get("groups"), (list, tuple)):
        groups = list(v["groups"])
    elif isinstance(v, dict) and v:
        groups = [v]
    else:
        groups = []
    out: List[Calib] = []
    for g in groups:
        c = Calib.from_any(g)
        if c.on or c.meters:
            out.append(c)
    return out


def calibs_to_groups(cs: Sequence[Calib]) -> dict:
    """多组标定 -> 存库用的 dict（新格式）。"""
    return {"groups": [c.to_dict() for c in cs]}


@dataclass
class _Track:
    box: Tuple[float, float, float, float]
    last: float
    #: 组下标 -> [(t, 车底坐标)]；axis 不同的组坐标轴不同，所以按组分开存
    hist: Dict[int, List[Tuple[float, float]]] = field(default_factory=dict)
    #: 组下标 -> [t1, t2]
    cross: Dict[int, List[Optional[float]]] = field(default_factory=dict)
    speed: float = 0.0
    group: int = -1
    vx: float = 0.0          # 中心速度（像素/秒），用于关联时预测位置
    vy: float = 0.0
    plate: str = ""
    plate_ts: float = 0.0
    plate_box: Tuple[float, float, float, float] = (0, 0, 0, 0)

    def predict(self, now: float) -> Tuple[float, float]:
        """按上一次的位移速度外推中心点，用于关联（最多外推 1.5 秒）。"""
        cx = (self.box[0] + self.box[2]) / 2.0
        cy = (self.box[1] + self.box[3]) / 2.0
        dt = max(0.0, min(1.5, now - self.last))
        return cx + self.vx * dt, cy + self.vy * dt


class SpeedTracker:
    """把检测结果变成"这台车现在多少 km/h"，支持多组测速线。"""

    def __init__(self, calib):
        cs = list(calib) if isinstance(calib, (list, tuple)) else [calib]
        self.calibs: List[Calib] = [c for c in cs if isinstance(c, Calib)]
        self.tracks: Dict[int, _Track] = {}
        self._next_id = 1
        #: 最近一次测到的速度（给界面/接口用）
        self.last_speed = 0.0

    # 兼容旧代码：把第一组当作"那条标定"
    @property
    def calib(self) -> Calib:
        return self.calibs[0] if self.calibs else Calib()

    @property
    def valid(self) -> bool:
        return any(c.valid for c in self.calibs)

    def sig(self) -> tuple:
        """标定指纹：引擎据此判断"标定改过没有"，变了就重建跟踪器。"""
        return tuple((int(c.on), round(c.y1, 1), round(c.y2, 1), round(c.meters, 2),
                      c.axis, round(c.limit, 1)) for c in self.calibs)

    # ---------- 主逻辑 ----------
    def update(self, dets: list, now: float) -> None:
        """就地写入 det.speed（km/h）。不满足标定条件时什么都不做。"""
        for d in dets:
            d.speed = 0.0
        groups = [(gi, c) for gi, c in enumerate(self.calibs) if c.valid]
        if not groups:
            return
        vehs = [d for d in dets if d.cls_name in VEHICLE_CLASSES]
        if not vehs:
            self._gc(now)
            return

        # ---- 1. 一对一关联 ----
        # 只用 IoU + 中心距不够：远处小车只有几十像素，两次检测之间挪 40px
        # IoU 就归零、中心距也超出阈值，同一条轨迹会被切成好几段，
        # 跨线时刻就永远凑不齐（现场表现就是"标定完不出速度"）。
        # 这里额外用轨迹自身的速度做位置预测，按"预测点距离"匹配。
        cand = []
        for i, d in enumerate(vehs):
            box = tuple(float(v) for v in d.xyxy)
            bw, bh = max(1.0, box[2] - box[0]), max(1.0, box[3] - box[1])
            diag = max(1.0, (bw * bw + bh * bh) ** 0.5)
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            for tid, tr in self.tracks.items():
                tb = tr.box
                iou = _iou(box, tb)
                tw = max(1.0, tb[2] - tb[0])
                ratio = bw / tw
                if not (0.4 <= ratio <= 2.5):
                    continue
                px, py = tr.predict(now)             # 按历史速度外推的中心
                dc = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
                gate = max(1.4 * diag, 90.0)
                if iou >= 0.12:
                    score = 2.0 + iou                # IoU 命中永远最高
                elif dc <= gate:
                    score = 1.0 - dc / gate          # ≤1，按接近预测点排序
                else:
                    continue
                cand.append((score, i, tid))
        cand.sort(reverse=True)
        used_det, used_tr, assign = set(), set(), {}
        for score, i, tid in cand:
            if i in used_det or tid in used_tr:
                continue
            assign[i] = tid
            used_det.add(i)
            used_tr.add(tid)

        # ---- 2. 更新命中轨迹 / 新建轨迹，并逐组判跨线 ----
        for i, d in enumerate(vehs):
            box = tuple(float(v) for v in d.xyxy)
            tid = assign.get(i)
            if tid is None:
                tid = self._next_id
                self._next_id += 1
                self.tracks[tid] = _Track(box=box, last=now)
            tr = self.tracks[tid]
            dtm = now - tr.last
            if 0.05 < dtm < 2.0:
                ocx = (tr.box[0] + tr.box[2]) / 2.0
                ocy = (tr.box[1] + tr.box[3]) / 2.0
                ncx = (box[0] + box[2]) / 2.0
                ncy = (box[1] + box[3]) / 2.0
                tr.vx = 0.6 * tr.vx + 0.4 * (ncx - ocx) / dtm
                tr.vy = 0.6 * tr.vy + 0.4 * (ncy - ocy) / dtm
            tr.box = box
            tr.last = now
            for gi, c in groups:
                pos = (box[0] + box[2]) / 2.0 if c.axis == "x" else box[3]
                h = tr.hist.setdefault(gi, [])
                h.append((now, pos))
                while h and h[0][0] < now - HIST_SEC:
                    h.pop(0)
                if len(h) > 90:
                    del h[:-90]
                if tr.speed <= 0:
                    self._check_group(tr, gi, c, h, now)
            if tr.speed > 0:
                d.speed = tr.speed
                try:
                    d.speed_group = tr.group
                except Exception:
                    pass
                self.last_speed = tr.speed
        self._gc(now)

    def _check_group(self, tr: _Track, gi: int, c: Calib, h, now: float) -> None:
        pair = tr.cross.setdefault(gi, [None, None])
        for k in (0, 1):                       # 陈旧时间戳先清掉
            if pair[k] is not None and now - pair[k] > CROSS_TTL:
                pair[k] = None
        if len(h) < 4:
            return
        for k, line in enumerate((c.y1, c.y2)):
            if pair[k] is not None:
                continue
            crossed = None
            for j in range(1, len(h)):
                (t0, y0), (t1, y1) = h[j - 1], h[j]
                if abs(y1 - y0) < MIN_STEP_PX:
                    continue                    # 停着不动，抖动不算过线
                if (y0 - line) * (y1 - line) <= 0:
                    crossed = j
                    break
            if crossed is None:
                continue
            lo, hi = max(0, crossed - 2), min(len(h), crossed + 3)
            pts = h[lo:hi]
            n = len(pts)
            # 关键：时间先减去基准。引擎传进来的是 time.time()（约 1.8e9 秒），
            # 直接算 n*Σt² − (Σt)² 会灾难性抵消，拟合出的过线时刻能偏上千秒，
            # 之后又被当成"陈旧时间戳"清掉，于是永远算不出速度。
            t0 = pts[0][0]
            ts = [p[0] - t0 for p in pts]
            ys = [p[1] for p in pts]
            st_ = sum(ts)
            sy = sum(ys)
            stt = sum(t * t for t in ts)
            sty = sum(t * y for t, y in zip(ts, ys))   # 必须也用相对时间，混算会算错过线时刻
            den = n * stt - st_ * st_
            if abs(den) < 1e-9:
                continue
            a = (n * sty - st_ * sy) / den       # 斜率 dy/dt
            b = (sy - a * st_) / n
            if abs(a) < 1e-9:
                continue
            pair[k] = t0 + (line - b) / a        # 过线时刻（还原成绝对时间）
        if pair[0] is None or pair[1] is None or tr.speed > 0:
            return
        dt = abs(pair[1] - pair[0])
        if DT_MIN <= dt <= DT_MAX:
            v = c.meters / dt * 3.6
            if V_MIN <= v <= V_MAX:
                tr.speed = v
                tr.group = gi
                last = h[-1]                  # 跨完两线，留最后一个点等它下次再来
                h.clear()
                h.append(last)
                tr.cross[gi] = [None, None]
                return
        # 时间差荒谬（多半是跟错车）：清掉重算，别把这条轨迹永久卡死
        tr.cross[gi] = [None, None]

    def _gc(self, now: float) -> None:
        for tid in [k for k, t in self.tracks.items() if now - t.last > 4.0]:
            self.tracks.pop(tid, None)

    def _match(self, box: Sequence[float]) -> Optional[int]:
        """找同一个目标（车牌回填用）：IoU 优先，退而用中心距离。

        快速车在 5fps 下相邻两帧能挪 80px，IoU 会掉到 0.2 以下，
        只按 IoU 匹配会把同一台车当成新车，车牌就一直回填不上。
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
    def plate_slot(self, box: Sequence[float], now: float, ttl: float = 6.0) -> bool:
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
