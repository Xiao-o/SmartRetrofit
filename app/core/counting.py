"""通行计数：把每帧检测框串成轨迹，同一个目标只记一次，并区分行进方向。

为什么需要它
------------
事件表记的是"报警过的事"，回答不了"刚才过去几个人、几辆车"。
要回答这类问题，必须有一份**通行台账**：每个点位、每个类别，
在一分钟粒度上到底出现过多少个互不相同的目标。

为什么不用 ByteTrack/SORT
-------------------------
现场只有 5fps、单目标停留几秒到几十秒，IoU 加"中心距离相对目标尺寸"
足够稳定；引入完整跟踪器要多一份依赖和调参，收益不大。

目标锁定（v1.8 增强）
---------------------
误报的根因是"一次误检就开新轨迹 + 连续命中 2 帧就计一次"太宽松：
同一个人被 NMS 漏掉、遮挡、反光、镜头抖动时，同一目标会开出 2~3 条轨迹，
于是"4 个人"变成"6 个"。这里把确认改成两条硬规则：
1. 新轨迹先进入"候选"状态，必须**连续命中 confirm_hits 帧**才升级为"锁定"，
   未锁定的轨迹既不参与 live 计数、也绝不写台账；
2. 锁定后还要 hit 满 min_hits 才计一次（记完后只记一次，不会重复）。
3. 引入置信度门限：低于 conf_min 的检测直接不进轨迹（抖动误检多为低分框）。
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

#: 参与计数的类别（COCO 里现场真正有意义的）
COUNT_CLASSES = ("person", "car", "truck", "bus", "motorcycle", "bicycle",
                 "dog", "cat")


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = min(ax2, bx2) - max(ax1, bx1)
    ih = min(ay2, by2) - max(ay1, by1)
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    ua = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    ub = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    return inter / max(1e-9, ua + ub - inter)


class _T:
    __slots__ = ("cls", "box", "last", "hits", "done", "locked", "dir",
                 "hist", "histx", "conf")

    def __init__(self, cls: str, box: Tuple[float, float, float, float],
                 now: float, conf: float = 0.0):
        self.cls = cls
        self.box = box
        self.last = now
        self.hits = 0          # 命中帧数：从 0 起算，满 min_hits 才计一次
        self.done = False
        self.locked = False    # 是否已"锁定"（连续 confirm_hits 帧确认）
        self.dir = 0           # 行进方向：+1 向下/向右，-1 向上/向左，0 未定
        self.hist: List[Tuple[float, float]] = []    # (now, 中心 y 值)
        self.histx: List[Tuple[float, float]] = []   # (now, 中心 x 值)
        self.conf = conf


class TrackCounter:
    """按点位维护轨迹表；update() 返回"本次新增"的计数（带方向）。"""

    def __init__(self, min_hits: int = 3, confirm_hits: int = 3,
                 ttl: float = 6.0, iou_min: float = 0.30, max_tracks: int = 150,
                 conf_min: float = 0.25, dir_axis: str = "y"):
        self.min_hits = max(1, int(min_hits))
        self.confirm_hits = max(2, int(confirm_hits))
        self.ttl = float(ttl)
        self.iou_min = float(iou_min)
        self.max_tracks = int(max_tracks)
        self.conf_min = float(conf_min)
        #: 方向判定用哪个轴：'y'（上下，监控常见）或 'x'（左右）或 'auto'
        self.dir_axis = dir_axis if dir_axis in ("x", "y", "auto") else "auto"
        self._devs: Dict[int, Dict[int, _T]] = {}
        self._next = 1
        #: 累计计数（进程内，给状态栏/调试看）：{cls: {in: n, out: n}}
        self.total: Dict[str, Dict[str, int]] = {}

    # ---------- 主入口 ----------
    def update(self, dev: int, dets, now: float) -> Dict[str, Dict[str, int]]:
        """返回 {类别: {'in': n, 'out': n, 'n': 总量}}；没有新目标返回空字典。"""
        book = self._devs.setdefault(int(dev), {})
        if len(book) > self.max_tracks:      # 异常场景兜底，别让表无限长
            book.clear()
        used = set()
        add: Dict[str, Dict[str, int]] = {}
        for d in dets or []:
            cls = str(getattr(d, "cls_name", "") or "")
            if cls not in COUNT_CLASSES:
                continue
            try:
                conf = float(getattr(d, "conf", 0.0) or 0.0)
            except Exception:
                conf = 0.0
            # 低分框不进轨迹：抖动/误检多为低置信度，直接挡在门外
            if conf < self.conf_min:
                continue
            try:
                box = tuple(float(v) for v in d.xyxy)
            except Exception:
                continue
            tid = self._match(book, box, cls, used)
            if tid is None:
                tid = self._next
                self._next += 1
                book[tid] = _T(cls, box, now, conf)
            tr = book[tid]
            used.add(tid)
            tr.box = box
            tr.last = now
            tr.conf = max(tr.conf, conf)
            tr.hits += 1
            # 记录中心轨迹，用于方向判定
            cx = (box[0] + box[2]) / 2.0
            cy = (box[1] + box[3]) / 2.0
            tr.hist.append((now, cy))
            tr.histx.append((now, cx))
            if len(tr.hist) > 12:
                del tr.hist[:-12]
            if len(tr.histx) > 12:
                del tr.histx[:-12]
            self._lock_dir(tr)
            # 目标锁定：连续命中 confirm_hits 帧才从"候选"升级为"锁定"
            if not tr.locked and tr.hits >= self.confirm_hits:
                tr.locked = True
            # 锁定后，再命中满 min_hits 的那一刻计一次，此后这条轨迹不再计数
            if tr.locked and not tr.done and tr.hits >= self.min_hits:
                tr.done = True
                dk = self._dir_key(tr)
                slot = add.setdefault(cls, {"in": 0, "out": 0, "n": 0})
                slot["n"] += 1
                slot[dk] = slot.get(dk, 0) + 1
                t = self.total.setdefault(cls, {"in": 0, "out": 0})
                t[dk] = t.get(dk, 0) + 1
        # 久未命中的轨迹清掉（离开画面 / 跟丢了）
        for tid in [k for k, t in book.items() if now - t.last > self.ttl]:
            book.pop(tid, None)
        return add

    # ---------- 方向 ----------
    def set_dir_axis(self, axis: str) -> None:
        """运行时切换方向判定轴：'x' / 'y' / 'auto'（auto 取两轴位移较大者）。"""
        self.dir_axis = axis if axis in ("x", "y", "auto") else "auto"

    def _lock_dir(self, tr: _T) -> None:
        """累计中心位移，位移超过阈值才定方向，避免抖动来回翻转。

        'auto' 模式取 x/y 两轴中位移较大的一轴作为判定轴（兼顾横穿/纵向机位）。
        """
        if self.dir_axis == "x":
            hist = tr.histx
        elif self.dir_axis == "y":
            hist = tr.hist
        else:  # auto：取位移较大的一轴
            dy = self._span(tr.hist)
            dx = self._span(tr.histx)
            hist = tr.hist if abs(dy) >= abs(dx) else tr.histx
        if len(hist) < 2:
            return
        (_, p0), (_, p1) = hist[0], hist[-1]
        delta = p1 - p0
        thr = 18.0   # 像素级位移阈值，小于它视为"原地"，不翻转方向
        if abs(delta) < thr:
            return
        tr.dir = 1 if delta > 0 else -1

    @staticmethod
    def _span(hist: List[Tuple[float, float]]) -> float:
        if len(hist) < 2:
            return 0.0
        return hist[-1][1] - hist[0][1]

    @staticmethod
    def _dir_key(tr: _T) -> str:
        return "in" if tr.dir > 0 else ("out" if tr.dir < 0 else "in")

    def live(self, dev: int = 0) -> Dict[str, int]:
        """当前还"在场"且**已锁定**的目标数（按类别），给"现在有几个人"用。

        只统计锁定轨迹：未锁定的候选（可能是一次性误检）不计入，
        从根本上消除"4 个人显示成 6 个"。
        """
        books = [self._devs.get(int(dev), {})] if dev else list(self._devs.values())
        out: Dict[str, int] = {}
        for book in books:
            for t in book.values():
                if not t.locked:
                    continue
                out[t.cls] = out.get(t.cls, 0) + 1
        return out

    def reset(self) -> None:
        self._devs.clear()
        self.total.clear()

    # ---------- 匹配 ----------
    def _match(self, book: Dict[int, _T], box, cls: str, used: set):
        best, best_iou = None, self.iou_min
        for tid, t in book.items():
            if tid in used or t.cls != cls:
                continue
            v = _iou(box, t.box)
            if v > best_iou:
                best, best_iou = tid, v
        if best is not None:
            return best
        # NMS 漏检/镜头抖动会让"同一个人"同时出现两个高重叠框：
        # 若与某个已占用的轨迹 IoU 极高（近乎同一个框），视为重复，合并进去，
        # 而不是另开一条轨迹（这正是"4 人显示成 6 人"的元凶之一）。
        for tid, t in book.items():
            if t.cls != cls:
                continue
            v = _iou(box, t.box)
            if v >= 0.55:
                return tid
        # 快速目标相邻帧位移大，IoU 可能掉到 0：退而按"中心距离相对目标尺寸"匹配
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        diag = math.hypot(box[2] - box[0], box[3] - box[1])
        cand, cand_d = None, max(8.0, diag * 0.8)
        for tid, t in book.items():
            if tid in used or t.cls != cls:
                continue
            tx = (t.box[0] + t.box[2]) / 2.0
            ty = (t.box[1] + t.box[3]) / 2.0
            d = math.hypot(cx - tx, cy - ty)
            if d < cand_d:
                cand, cand_d = tid, d
        return cand
