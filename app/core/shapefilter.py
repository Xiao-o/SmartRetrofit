"""立柱 / 隔离墩等"竖条状静止物"误检抑制。

YOLO 在真实监控画面里最常见的误检之一，是把路口的红白隔离柱、道闸立柱、
水泥隔离墩识别成 person（置信度常在 0.3~0.5）。人眼一看就知道不对，但模型
只看局部纹理，柱体的红白条纹很像"鲜艳衣服 + 竖向轮廓"。

这些物体有稳定的图像特征，且都是**与"人"区别明显**的：

1. **红白/黄黑条纹**：隔离柱是红白相间的分节柱，沿高度方向颜色反复交替
   （红→白→红→白），且红色占比很高。真人身上出现这种"高频交替 + 高红占比"
   的概率极低（红色雨衣是一整块，不交替）。实测：柱子红占比 0.33~0.48、
   交替 5~9 次；真人红占比 ≤0.09、交替 ≤2 次。
2. **单色柱体**：水泥/金属隔离墩、白柱颜色高度均匀，沿高度几乎不变，
   逐行宽度变化率低，横向梯度大于纵向（竖条）。真人会有头肩轮廓、衣物褶皱、
   肤色，行宽起伏大、纵向梯度也大。
3. **只在"细且窄"的框上做判定**：宽高比 <1.6 或框宽 >9% 画面宽的框直接放过，
   所以画面边缘只露出半个身子的人、骑车载人的宽框都不会被误删。

因此本模块对正常行人（宽肩、纵向纹理、行宽起伏）一律不干预。

调用方式（Detector.infer 内部调用）：

    from .shapefilter import suppress
    dets = suppress(frame, dets, mode="normal")

mode：off 关闭 / normal 标准（默认，条纹柱 + 严口径单色柱）
      strict 严格（额外放宽单色柱判定，适合画面里立柱很多的场景）。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import cv2
import numpy as np

#: 参与判定的类别（只有这些类别会被当成"柱子"来检查；其它类别原样保留）
POLE_CLASSES = ("person",)

#: 判定阈值。调参就改这里，注释里是实测值。
TH = {
    # 候选门槛：先粗筛"细长且窄"，不合格的直接放过，省得对每个框都做像素分析
    "cand_aspect": 1.6,      # h/w 下限
    "cand_w_ratio": 0.09,    # 框宽 / 画面宽 上限
    # 规则 A：红白 / 黄黑条纹柱（隔离柱、警示柱）——与长宽比无关，特征极特异
    "stripe_red": 0.22,      # 红（或黄）像素在中央竖带内的占比
    "stripe_trans": 3,       # 沿高度"红→非红"交替次数
    # 规则 B：单色亮柱（水泥墩、白柱、银灰栏杆柱）——标准档的紧口径
    "solid_fill": 0.60,      # 低饱和高亮像素占比
    "solid_cvw": 0.30,       # 逐行宽度变异系数上限
    "solid_aniso": 0.90,     # 横向/纵向梯度能量比上限
    # 规则 C：严格档再放宽一点（宁可多删几根柱子）
    "loose_fill": 0.55,
    "loose_cvw": 0.35,
    "loose_aniso": 0.95,
    "solid_aspect": 2.0,     # 单色柱判定的 h/w 下限
    "solid_w_ratio": 0.05,   # 单色柱判定的框宽占比上限
}


def _roi(frame: np.ndarray, box: Tuple[float, float, float, float],
         inset: int = 1) -> Optional[np.ndarray]:
    """取框内区域（内缩 inset 像素，避开框线本身）。"""
    h_f, w_f = frame.shape[:2]
    x1, y1, x2, y2 = [int(round(v)) for v in box]
    x1 += inset
    y1 += inset
    x2 -= inset
    y2 -= inset
    x1 = max(0, min(w_f - 1, x1))
    y1 = max(0, min(h_f - 1, y1))
    x2 = max(x1 + 4, min(w_f, x2))
    y2 = max(y1 + 8, min(h_f, y2))
    if x2 - x1 < 5 or y2 - y1 < 9:
        return None
    return frame[y1:y2, x1:x2]


def _features(roi: np.ndarray) -> dict:
    """把 ROI 归一到高 128 后统计柱体特征（与原分辨率无关，可跨摄像头比较）。"""
    h, w = roi.shape[:2]
    scale = 128.0 / max(1, h)
    tw = max(12, int(round(w * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    rz = cv2.resize(roi, (tw, 128), interpolation=interp)
    H, W = rz.shape[:2]
    # 只看中央竖带：两侧往往混入地面/背景，中央才是目标本体
    c0, c1 = int(W * 0.22), max(int(W * 0.22) + 2, int(W * 0.78))
    band = slice(c0, c1)

    hsv = cv2.cvtColor(rz, cv2.COLOR_BGR2HSV)
    hh = hsv[:, :, 0].astype(int)
    ss = hsv[:, :, 1].astype(int)
    vv = hsv[:, :, 2].astype(int)
    red = ((hh < 12) | (hh > 168)) & (ss > 100) & (vv > 70)
    yellow = (hh >= 12) & (hh <= 38) & (ss > 110) & (vv > 110)
    white = (ss < 40) & (vv > 160)
    hot = red | yellow
    redf = float(max(red[:, band].mean(), yellow[:, band].mean()))
    fill = float((hot | white)[:, band].mean())

    # 沿高度方向的"红→非红"交替：条纹柱 5~9 次，真人 0~2 次
    row_hot = hot[:, band].mean(1)
    lab = (row_hot > 0.30).astype(np.int8)
    trans = int(np.abs(np.diff(lab)).sum())

    # 逐行宽度一致性（白/红掩膜在每行占据的列数）——列求和，避免逐行 Python 循环
    mask = (hot | white)[:, band]
    row_w = mask.sum(1)
    row_w = row_w[row_w > 1]
    if row_w.size > 6:
        cvw = float(row_w.std() / max(1e-6, row_w.mean()))
    else:
        cvw = 9.0

    g = cv2.cvtColor(rz, cv2.COLOR_BGR2GRAY).astype(np.float32)
    g = cv2.GaussianBlur(g, (3, 3), 0)
    ax = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))[:, band].mean()
    ay = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))[:, band].mean()
    return {"redf": redf, "fill": fill, "trans": trans, "cvw": cvw,
            "aniso": float(ax / max(1e-6, ay))}


def looks_like_pole(frame: np.ndarray, det, mode: str = "normal",
                    frame_wh: Optional[Tuple[int, int]] = None) -> Optional[str]:
    """判断某个检测框是不是立柱/隔离墩误检。

    返回命中原因字符串（便于日志排查）；不是柱子则返回 None。
    """
    mode = (mode or "normal").lower()
    if mode in ("", "off", "none", "0", "false"):
        return None
    try:
        if det.cls_name not in POLE_CLASSES:
            return None
        if frame_wh is None:
            frame_wh = (frame.shape[1], frame.shape[0])
        W, H = frame_wh
        x1, y1, x2, y2 = det.xyxy
        bw, bh = x2 - x1, y2 - y1
        if bw < 4 or bh < 12:
            return None
        aspect = bh / max(1.0, bw)
        wr = bw / float(max(1, W))
        if aspect < TH["cand_aspect"] or wr > TH["cand_w_ratio"]:
            return None

        roi = _roi(frame, det.xyxy)
        if roi is None:
            return None
        f = _features(roi)

        # 规则 A：红白/黄黑条纹柱（隔离柱、警示柱）。
        # 实测：柱子 红占比 0.33~0.48、交替 5~9 次；真人 红占比 ≤0.09、交替 ≤2 次。
        if f["redf"] >= TH["stripe_red"] and f["trans"] >= TH["stripe_trans"]:
            return f"条纹柱 红{f['redf']:.2f}/交替{f['trans']}"

        # 规则 B/C：单色柱（水泥墩、白柱、栏杆立杆）。
        # 柱子"填充高 + 行宽平稳 + 竖向纹理"；真人因头肩轮廓与衣物褶皱，
        # 行宽起伏大、纵向梯度也大，三条同时满足的概率很低。
        if aspect >= TH["solid_aspect"] and wr <= TH["solid_w_ratio"]:
            tight = (f["fill"] >= TH["solid_fill"] and f["cvw"] <= TH["solid_cvw"]
                     and f["aniso"] <= TH["solid_aniso"])
            if tight:
                return f"单色柱 填充{f['fill']:.2f}/行宽{f['cvw']:.2f}"
            if mode == "strict":
                loose = (f["fill"] >= TH["loose_fill"] and f["cvw"] <= TH["loose_cvw"]
                         and f["aniso"] <= TH["loose_aniso"])
                if loose:
                    return f"单色柱(严格) 填充{f['fill']:.2f}/行宽{f['cvw']:.2f}"
        return None
    except Exception:
        return None


def suppress(frame: np.ndarray, dets: List, mode: str = "normal",
             on_drop=None) -> List:
    """过滤掉被判为立柱的 person 误检；其余检测原样返回（保持顺序）。"""
    if not dets:
        return dets
    mode = (mode or "normal").lower()
    if mode in ("", "off", "none", "0", "false"):
        return dets
    H, W = frame.shape[:2]
    keep = []
    for d in dets:
        why = looks_like_pole(frame, d, mode, (W, H))
        if why is None:
            keep.append(d)
        elif on_drop is not None:
            try:
                on_drop(d, why)
            except Exception:
                pass
    return keep
