"""通行计数：把每帧检测框串成轨迹，同一个目标只记一次。

为什么需要它
------------
事件表记的是"报警过的事"，回答不了"刚才过去几个人、几辆车"。
要回答这类问题，必须有一份**通行台账**：每个点位、每个类别，
在一分钟粒度上到底出现过多少个互不相同的目标。

为什么不用 ByteTrack/SORT
-------------------------
现场只有 5fps、单目标停留几秒到几十秒，IoU 加"中心距离相对目标尺寸"
足够稳定；引入完整跟踪器要多一份依赖和调参，收益不大。
这里还刻意要求"连续命中 2 帧才算数"，把检测抖动（一瞬间误检一个人）
挡在计数外面。
"""
from __future__ import annotations

import math
from typing import Dict, Sequence, Tuple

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
    __slots__ = ("cls", "box", "last", "hits", "done")

    def __init__(self, cls: str, box: Tuple[float, float, float, float], now: float):
        self.cls = cls
        self.box = box
        self.last = now
        self.hits = 0          # 命中帧数：从 0 起算，满 min_hits 才计一次
        self.done = False


class TrackCounter:
    """按点位维护轨迹表；update() 返回"本次新增"的计数。"""

    def __init__(self, min_hits: int = 2, ttl: float = 6.0,
                 iou_min: float = 0.30, max_tracks: int = 150):
        self.min_hits = max(1, int(min_hits))
        self.ttl = float(ttl)
        self.iou_min = float(iou_min)
        self.max_tracks = int(max_tracks)
        self._devs: Dict[int, Dict[int, _T]] = {}
        self._next = 1
        #: 累计计数（进程内，给状态栏/调试看）
        self.total: Dict[str, int] = {}

    # ---------- 主入口 ----------
    def update(self, dev: int, dets, now: float) -> Dict[str, int]:
        """返回 {类别: 新增个数}；没有新目标就返回空字典。"""
        book = self._devs.setdefault(int(dev), {})
        if len(book) > self.max_tracks:      # 异常场景兜底，别让表无限长
            book.clear()
        used = set()
        add: Dict[str, int] = {}
        for d in dets or []:
            cls = str(getattr(d, "cls_name", "") or "")
            if cls not in COUNT_CLASSES:
                continue
            try:
                box = tuple(float(v) for v in d.xyxy)
            except Exception:
                continue
            tid = self._match(book, box, cls, used)
            if tid is None:
                tid = self._next
                self._next += 1
                book[tid] = _T(cls, box, now)
            tr = book[tid]
            used.add(tid)
            tr.box = box
            tr.last = now
            tr.hits += 1
            # 连续命中达标的那一刻记一次，此后这条轨迹不再计数
            if not tr.done and tr.hits >= self.min_hits:
                tr.done = True
                add[cls] = add.get(cls, 0) + 1
                self.total[cls] = self.total.get(cls, 0) + 1
        # 久未命中的轨迹清掉（离开画面 / 跟丢了）
        for tid in [k for k, t in book.items() if now - t.last > self.ttl]:
            book.pop(tid, None)
        return add

    def live(self, dev: int = 0) -> Dict[str, int]:
        """当前还"在场"的目标数（按类别），给"现在有几个人"用。"""
        books = [self._devs.get(int(dev), {})] if dev else list(self._devs.values())
        out: Dict[str, int] = {}
        for book in books:
            for t in book.values():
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
