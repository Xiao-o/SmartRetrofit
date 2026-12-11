"""规则引擎：目标过滤 / 区域判定 / 越线 / 停留 / 时间表 / 冷却合并。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .detector import Detection


# ---------------------------------------------------------------- 轻量跟踪
@dataclass
class Track:
    tid: int
    cls_name: str
    xyxy: Tuple[float, float, float, float]
    first_seen: float
    last_seen: float
    hits: int = 1
    history: List[Tuple[float, float]] = field(default_factory=list)


def _iou(a, b) -> float:
    x1 = max(a[0], b[0]); y1 = max(a[1], b[1])
    x2 = min(a[2], b[2]); y2 = min(a[3], b[3])
    w = max(0.0, x2 - x1); h = max(0.0, y2 - y1)
    inter = w * h
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    bb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(1e-9, aa + bb - inter)


class Tracker:
    """极简 IoU 跟踪器，用于停留时长与越线方向判定。"""

    def __init__(self, iou_thr: float = 0.25, max_age: float = 3.0):
        self.iou_thr = iou_thr
        self.max_age = max_age
        self.tracks: List[Track] = []
        self._next = 1

    def update(self, dets: Sequence[Detection], now: Optional[float] = None) -> List[Track]:
        now = now or time.time()
        assigned: List[Track] = []
        used = set()
        for d in dets:
            best, best_iou = None, self.iou_thr
            for i, t in enumerate(self.tracks):
                if i in used or t.cls_name != d.cls_name:
                    continue
                v = _iou(t.xyxy, d.xyxy)
                if v > best_iou:
                    best, best_iou = (i, t), v
            if best:
                i, t = best
                used.add(i)
                t.xyxy = d.xyxy
                t.last_seen = now
                t.hits += 1
                t.history.append(d.center)
                if len(t.history) > 30:
                    t.history.pop(0)
                assigned.append(t)
            else:
                t = Track(self._next, d.cls_name, d.xyxy, now, now, history=[d.center])
                self._next += 1
                self.tracks.append(t)
                assigned.append(t)
        self.tracks = [t for t in self.tracks if now - t.last_seen <= self.max_age]
        return assigned


# ---------------------------------------------------------------- 规则
def _in_poly(pt: Tuple[float, float], poly: Sequence[Sequence[float]]) -> bool:
    """poly 为归一化坐标点集。"""
    if not poly or len(poly) < 3:
        return True
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i][0], poly[i][1]
        x2, y2 = poly[(i + 1) % n][0], poly[(i + 1) % n][1]
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1
            if x < xin:
                inside = not inside
    return inside


def _cross_side(pt: Tuple[float, float], seg: Sequence[Sequence[float]]) -> int:
    (x1, y1), (x2, y2) = seg[0], seg[1]
    v = (x2 - x1) * (pt[1] - y1) - (y2 - y1) * (pt[0] - x1)
    return 1 if v > 0 else (-1 if v < 0 else 0)


@dataclass
class Hit:
    rule: dict
    det: Detection
    track: Track
    reason: str
    severity: str


class RuleEngine:
    def __init__(self):
        self._cooldown: Dict[str, float] = {}
        self._trackers: Dict[int, Tracker] = {}

    def tracker(self, device_id: int) -> Tracker:
        if device_id not in self._trackers:
            self._trackers[device_id] = Tracker()
        return self._trackers[device_id]

    # ---------- 时间表 ----------
    @staticmethod
    def _time_ok(rule: dict, now: Optional[datetime] = None) -> bool:
        now = now or datetime.now()
        try:
            wd = [int(x) for x in str(rule.get("weekdays", "1,2,3,4,5,6,7")).split(",") if x.strip()]
            if wd and now.isoweekday() not in wd:
                return False
        except Exception:
            pass
        try:
            s = str(rule.get("time_start") or "00:00")
            e = str(rule.get("time_end") or "23:59")
            hs, ms = [int(x) for x in s.split(":")]
            he, me = [int(x) for x in e.split(":")]
            cur = now.hour * 60 + now.minute
            a, b = hs * 60 + ms, he * 60 + me
            if a <= b:
                return a <= cur <= b
            return cur >= a or cur <= b  # 跨零点
        except Exception:
            return True

    def evaluate(self, device: dict, dets: List[Detection], rules: List[dict],
                 now: Optional[float] = None) -> List[Hit]:
        now = now or time.time()
        if not dets:
            self.tracker(device["id"]).update([], now)
            return []
        tracks = self.tracker(device["id"]).update(dets, now)
        tr_map = {id(t): t for t in tracks}
        # 目标 -> track（按顺序一一对应，update 返回与 dets 同序）
        paired = list(zip(dets, tracks)) if len(tracks) == len(dets) else [(d, None) for d in dets]

        hits: List[Hit] = []
        for rule in rules:
            if not rule.get("enabled", 1):
                continue
            dids = rule.get("device_ids") or []
            if dids and device["id"] not in dids:
                continue
            if not self._time_ok(rule):
                continue
            classes = set(rule.get("classes") or [])
            conf_thr = float(rule.get("conf", 0.45))
            min_area = float(rule.get("min_area") or 0.0)
            poly = _parse_poly(rule.get("zone"))
            seg = _parse_line(rule.get("line"))
            dwell = int(rule.get("dwell") or 0)
            cooldown = int(rule.get("cooldown") or 60)

            for det, tr in paired:
                if classes and det.cls_name not in classes:
                    continue
                if det.conf < conf_thr:
                    continue
                # 面积比（基于 1920x1080 归一化，粗略）
                if min_area > 0:
                    x1, y1, x2, y2 = det.xyxy
                    ratio = ((x2 - x1) * (y2 - y1)) / (1920.0 * 1080.0)
                    if ratio < min_area:
                        continue
                reason = "目标出现"
                if poly and not _in_poly(det.center, poly):
                    continue
                if poly:
                    reason = "进入警戒区"
                if seg and tr is not None:
                    if len(tr.history) >= 2:
                        s1 = _cross_side(tr.history[-2], seg)
                        s2 = _cross_side(tr.history[-1], seg)
                        if s1 * s2 < 0:
                            reason = "越界穿线"
                        else:
                            continue
                    else:
                        continue
                if dwell > 0 and tr is not None:
                    if now - tr.first_seen < dwell:
                        continue
                    reason = f"停留超过{dwell}秒"

                key = f"{rule['id']}:{device['id']}:{det.cls_name}"
                last = self._cooldown.get(key, 0)
                if now - last < cooldown:
                    continue
                self._cooldown[key] = now
                hits.append(Hit(rule, det, tr, reason, rule.get("severity", "warning")))
                break  # 同一规则每帧只报一个目标，避免刷屏
        return hits


def _parse_poly(z) -> List[List[float]]:
    if not z:
        return []
    try:
        pts = z if isinstance(z, list) else __import__("json").loads(z)
        pts = [[float(p[0]), float(p[1])] for p in pts]
        return pts if len(pts) >= 3 else []
    except Exception:
        return []


def _parse_line(z) -> List[List[float]]:
    if not z:
        return []
    try:
        pts = z if isinstance(z, list) else __import__("json").loads(z)
        pts = [[float(p[0]), float(p[1])] for p in pts]
        return pts if len(pts) == 2 else []
    except Exception:
        return []
