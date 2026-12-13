"""检测框平滑 + 预测：消除"框拖后 / 跟不住目标"的跳动。

问题
----
检测以 5~8fps 跑，视频画面以更高帧率刷新，框只在"新检测结果"到达时更新，
而且永远是"上一帧的框"画在"当前帧的画面"上——目标一动，框就滞后、发飘。

解法
----
对每个目标做 EMA（指数滑动平均）+ 匀速预测：
1. 用 IoU/中心距离把每轮检测框挂到已存在的轨迹上；
2. 轨迹框 = 平滑框（EMA），并记录中心速度；
3. 输出框 = 平滑框 + 速度 × 预测时长（外推到"下一次检测到达前"的画面时刻），
   让框追上画面里的目标，视觉上"贴得住"。

关键：预测时长不能用 `now - tr.last`（那在赋值后恒为 0），要用
"距离下一次检测还有多久"来外推——即检测间隔。目标在当前帧的位置，
到下一轮检测刷新前，会继续沿速度方向前进约一个 interval 的距离，
把它提前画出来，框就不再拖后。
完全不引入额外依赖，纯 numpy。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np


def _iou(a, b) -> float:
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


class _Box:
    __slots__ = ("cls", "box", "raw", "vel", "last", "hits")

    def __init__(self, cls: str, box, now: float):
        self.cls = cls
        self.box = np.asarray(box, dtype=np.float64)   # 平滑后的 xyxy
        self.raw = np.asarray(box, dtype=np.float64)   # 上一轮原始框（算速度用）
        self.vel = np.zeros(2, dtype=np.float64)       # 中心点速度 (vx, vy) px/s
        self.last = now
        self.hits = 1


class BoxSmoother:
    """按类别做框平滑 + 预测。轻量，只服务于显示，不改变计数/报警逻辑。

    检测以 5~8fps 跑、视频以 12~25fps 刷新，所以框在两次检测之间必须继续
    沿速度方向移动，否则画面里目标一直在走、框却站着不动——就是"框严重滞后"。

    两层补偿：
    1. EMA 位置平滑会带来稳态滞后 ``v·dt·(1-α)/α``，这里用同等位移提前外推补掉；
    2. 平滑后的速度 / 时间戳写回 Detection（``d.vel`` / ``d.ts``），由绘制层
       按"当前显示时刻 − 检测时刻"继续外推，框就能跟着画面一格一格地走。
    """

    def __init__(self, alpha: float = 0.6, iou_min: float = 0.25, ttl: float = 1.5,
                 lead: float = 0.15, lead_max: float = 0.6):
        self.alpha = float(alpha)          # EMA 系数，越大越跟手，越小越稳
        self.iou_min = float(iou_min)
        self.ttl = float(ttl)              # 轨迹多久没命中就丢弃
        self.lead = float(lead)            # 预测外推的基础时长（秒）
        self.lead_max = float(lead_max)    # 外推上限（防飞出画面）
        self._tracks: Dict[int, _Box] = {}
        self._next = 1

    def smooth(self, dets, now: float) -> List:
        """就地给每个 Detection 写回平滑+预测后的 xyxy，返回原列表。"""
        if not dets:
            self._tracks.clear()
            return dets
        used: set = set()
        for d in dets:
            cls = str(getattr(d, "cls_name", "") or "")
            try:
                box = np.asarray([float(v) for v in d.xyxy], dtype=np.float64)
            except Exception:
                continue
            tid = self._match(box, cls, used, now)
            if tid is None:
                tid = self._next
                self._next += 1
                self._tracks[tid] = _Box(cls, box, now)
                # 新目标没有速度历史，先原样画出，下一帧再开始预测
                try:
                    d.vel = (0.0, 0.0)
                    d.ts = float(now)
                except Exception:
                    pass
                continue
            tr = self._tracks[tid]
            used.add(tid)
            dt = max(1e-3, now - tr.last)
            if tr.hits >= 2 and dt > 0:
                # 速度只取中心点位移：框的宽高随目标姿态变化抖动，
                # 若按四角各自外推，两侧会互相挤压、框被压成窄条。
                new_c = (box[:2] + box[2:]) / 2.0
                old_c = (tr.raw[:2] + tr.raw[2:]) / 2.0
                new_vel = (new_c - old_c) / dt
                if tr.hits <= 2:
                    # 首次拿到位移就直接用实测速度：从 0 慢慢爬（EMA）会让
                    # 目标刚出现的前 3~4 个检测周期几乎没有预测，框明显滞后。
                    tr.vel = new_vel
                else:
                    tr.vel = 0.5 * tr.vel + 0.5 * new_vel
            # EMA 平滑（用原始框，避免二次平滑累积）
            tr.box = (1.0 - self.alpha) * tr.box + self.alpha * box
            tr.raw = box
            tr.last = now
            tr.hits += 1
            # 预测：只平移中心点，宽高保持不变，杜绝"框被压扁/偏移到目标一侧"。
            # 外推量 = 速度 × 间隔 × (1-α)/α ——正好抵消 EMA 的稳态滞后；
            # 之后绘制层再按"显示时刻 − 检测时刻"继续外推，框就能跟着画面走。
            itv = min(self.lead_max, max(0.0, self.lead))
            comp = itv * (1.0 - self.alpha) / max(0.15, self.alpha)
            shift = tr.vel * comp
            pred = tr.box.copy()
            pred[0] += shift[0]; pred[2] += shift[0]
            pred[1] += shift[1]; pred[3] += shift[1]
            # 速度写回 Detection，供绘制层做"帧间运动外推"
            vx, vy = float(tr.vel[0]), float(tr.vel[1])
            sp = float(np.hypot(vx, vy))
            if sp > 1200.0:                     # 剔除测错的爆炸速度
                vx, vy = vx * 1200.0 / sp, vy * 1200.0 / sp
            try:
                d.xyxy = tuple(float(v) for v in pred)
                d.vel = (vx, vy)
                d.ts = float(now)
            except Exception:
                pass
        # 清理过期轨迹
        for tid in [k for k, t in self._tracks.items() if now - t.last > self.ttl]:
            self._tracks.pop(tid, None)
        return dets

    def _predict_box(self, t: "_Box", now: float):
        """轨迹框按速度外推到 now 时刻的位置。"""
        gap = max(0.0, min(0.6, float(now) - t.last))
        if gap <= 0 or not (t.vel[0] or t.vel[1]):
            return t.box
        b = t.box.copy()
        b[0] += t.vel[0] * gap; b[2] += t.vel[0] * gap
        b[1] += t.vel[1] * gap; b[3] += t.vel[1] * gap
        return b

    def _match(self, box, cls: str, used: set, now: float = 0.0) -> Optional[int]:
        # 用"预测位置"匹配：走路/开车的目标每轮能移动几十上百像素，
        # 拿上一轮的旧框算 IoU 会直接落到 0，轨迹被打断 -> 速度归零、预测失效，
        # 框就永远慢一拍（视觉上的"严重滞后"）。
        best, best_v = None, self.iou_min
        for tid, t in self._tracks.items():
            if tid in used or t.cls != cls:
                continue
            v = _iou(box, self._predict_box(t, now))
            if v > best_v:
                best, best_v = tid, v
        if best is not None:
            return best
        # 中心距离兜底（同样对齐到预测位置）
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        diag = float(np.hypot(box[2] - box[0], box[3] - box[1]))
        cand, cand_d = None, max(12.0, diag * 0.75)
        for tid, t in self._tracks.items():
            if tid in used or t.cls != cls:
                continue
            pb = self._predict_box(t, now)
            tx, ty = (pb[0] + pb[2]) / 2.0, (pb[1] + pb[3]) / 2.0
            d = float(np.hypot(cx - tx, cy - ty))
            if d < cand_d:
                cand, cand_d = tid, d
        return cand
