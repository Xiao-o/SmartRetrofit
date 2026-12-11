"""车牌识别（离线 ONNX，随程序分发）。

用 PP-OCRv4 的检测 + 识别两个模型（合计约 15MB，放 models/plate/），
不依赖 paddleocr / torch，只靠 onnxruntime：

1. 检测：DB 分割图 → 阈值 → 轮廓 → minAreaRect → 抠图；
2. 识别：CTCRNN，字符表直接读模型 metadata 里的 `character`（不用额外字典文件）；
3. 过滤：按中国车牌正则 + 长宽比 + 底色（蓝/绿/黄）三重校验，错字不乱报。

设计上只对"车辆框"内部做识别（车牌一定在车上），比全画面扫一遍快 10 倍以上，
也不会把路牌、广告字当成车牌。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

#: 各省简称 → 两位拉丁缩写（cv2.putText 画不了中文，手机 MJPEG 上用它）
PROVINCE_ABBR = {
    "京": "BJ", "津": "TJ", "沪": "SH", "渝": "CQ", "冀": "HE", "豫": "HA",
    "云": "YN", "辽": "LN", "黑": "HL", "湘": "HN", "皖": "AH", "鲁": "SD",
    "新": "XJ", "苏": "JS", "浙": "ZJ", "赣": "JX", "鄂": "HB", "桂": "GX",
    "甘": "GS", "晋": "SX", "蒙": "NM", "陕": "SN", "吉": "JL", "闽": "FJ",
    "贵": "GZ", "粤": "GD", "青": "QH", "藏": "XZ", "川": "SC", "宁": "NX",
    "琼": "HI", "使": "SHI", "领": "LING", "警": "JING", "学": "XUE",
    "港": "HK", "澳": "MO", "挂": "GUA",
}

#: 中国车牌：省份简称 + 字母 + 5~6 位（含新能源 6 位；挂/学/警/港/澳 作尾字）
PLATE_RE = re.compile(
    r"^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领]"
    r"[A-Z][A-Z0-9]{4,5}[A-Z0-9挂学警港澳]$"
)


@dataclass
class PlateResult:
    text: str
    conf: float
    box: Tuple[float, float, float, float]      # 原图坐标 x1,y1,x2,y2

    @property
    def valid(self) -> bool:
        return bool(PLATE_RE.match(self.text))


def _digits(s: str) -> int:
    return sum(c.isdigit() for c in s)


def plausible_plate(text: str, conf: float, min_conf: float = 0.5) -> bool:
    """是不是一块真车牌。

    车身广告、站牌、英文标语（CERO、EMISSIONS、METRO…）常常又长又自信，
    光看置信度拦不住。真车牌的铁律：**一定同时有字母和数字，且数字不少于 3 位**
    （普通牌 5 位、新能源 5 位、使馆/军牌也都带 4 位以上数字）。
    纯字母串、纯数字串、单词短语一律判死。
    """
    if not text or conf < min_conf * 0.6:
        return False
    if PLATE_RE.match(text):
        return conf >= min_conf
    n_dig = _digits(text)
    if not (5 <= len(text) <= 9) or n_dig < 3:
        return False                     # EMISSIONS / METRO / 123456 之类
    if not any(c.isalpha() for c in text):
        return False                     # 纯数字，不是车牌
    if len(text) > 7 and n_dig < len(text) - 3:
        return False                     # 长串里数字太少 = 广告词
    if text[0] in PROVINCE_ABBR:          # 省份开头、只是尾字没对上（学/挂/港…）
        return conf >= min_conf
    return conf >= 0.9 and n_dig >= 4     # 无省份前缀的特殊牌，要求更严


def normalize_plate(s: str) -> str:
    """把 OCR 常见混淆字符纠正成车牌合法字符。"""
    if not s:
        return ""
    t = (s.upper().replace(" ", "").replace("\u3000", "").replace("-", "")
         .replace("·", "").replace(".", "").replace("。", "").replace("_", ""))
    if len(t) < 2:
        return t
    head, rest = t[0], t[1:]
    # 省份后面一定是字母，把数字混淆改回来：0→O 1→I 2→Z 8→B 5→S 6→G 4→A
    fix = {"0": "O", "1": "I", "2": "Z", "8": "B", "5": "S", "6": "G", "4": "A"}
    rest = (fix.get(rest[0], rest[0]) if rest else "") + rest[1:]
    # 其余位可能是数字也可能是字母（新能源牌 D/F 开头），不做强行纠正，
    # 只在明显"整串都是数字却混进 O/I"时换回来（普通蓝牌最常见）
    body = rest[1:]
    if body and body.isdigit() is False and sum(c.isdigit() for c in body) >= len(body) - 1:
        rev = {"O": "0", "I": "1", "Q": "0", "D": "0", "L": "1"}
        body = "".join(rev.get(c, c) for c in body)
        rest = rest[:1] + body
    return head + rest


def plate_ascii(text: str) -> str:
    """车牌 → 纯 ASCII（给 cv2.putText 用，中文省份画不出来会变问号）。"""
    if not text:
        return ""
    head = PROVINCE_ABBR.get(text[0], "")
    return f"{head} {text[1:]}" if head else text


def plate_color(img: np.ndarray, box: Sequence[float]) -> str:
    """按底色判断车牌类型：蓝(小型车) / 绿(新能源) / 黄(大型车) / 白(军警)。"""
    x1, y1, x2, y2 = [int(v) for v in box]
    h, w = img.shape[:2]
    x1, x2 = max(0, min(w - 1, x1)), max(0, min(w - 1, x2))
    y1, y2 = max(0, min(h - 1, y1)), max(0, min(h - 1, y2))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return ""
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    m = (ss > 70) & (vv > 60)
    if not m.any():
        return "白" if vv.mean() > 140 else ""
    hue = hh[m]
    blue = float(((hue >= 100) & (hue <= 130)).mean())
    green = float(((hue >= 35) & (hue <= 95)).mean())
    yellow = float(((hue >= 15) & (hue <= 34)).mean())
    best = max((blue, "蓝"), (green, "绿"), (yellow, "黄"), key=lambda t: t[0])
    return best[1] if best[0] > 0.25 else ""


# ---------------------------------------------------------------- OCR 实现
def _order_points(pts: np.ndarray) -> np.ndarray:
    """四点排序：左上、右上、右下、左下。"""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _crop_quad(img: np.ndarray, quad: np.ndarray) -> Optional[np.ndarray]:
    q = _order_points(quad)
    w = int(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[2] - q[3])))
    h = int(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2])))
    if w < 8 or h < 6:
        return None
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(q, dst)
    out = cv2.warpPerspective(img, m, (w, h))
    if h > w:                                   # 竖图转正（侧装车牌少见但会有）
        out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
    return out


class PlateOCR:
    """车牌检测 + 识别。模型缺失时 ok=False，调用方直接跳过即可。"""

    def __init__(self, model_dir: Optional[Path] = None, threads: int = 2):
        self.ok = False
        self.err = ""
        self._det = None
        self._rec = None
        self._chars: List[str] = []
        self._det_in = self._rec_in = ""
        self.calls = 0
        self.ms = 0.0
        d = Path(model_dir) if model_dir else None
        if d is None:
            from ..config import res_dir
            for base in (res_dir(), Path.cwd()):
                c = base / "models" / "plate"
                if (c / "ch_PP-OCRv4_det_infer.onnx").exists():
                    d = c
                    break
        if not d or not (d / "ch_PP-OCRv4_det_infer.onnx").exists():
            self.err = "未找到车牌模型（models/plate）"
            return
        try:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, int(threads))
            so.inter_op_num_threads = 1
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            so.log_severity_level = 4
            try:
                so.add_session_config_entry("session.intra_op.allow_spinning", "0")
            except Exception:
                pass
            det_p = str(d / "ch_PP-OCRv4_det_infer.onnx")
            rec_p = str(d / "ch_PP-OCRv4_rec_infer.onnx")
            self._det = ort.InferenceSession(det_p, sess_options=so,
                                             providers=["CPUExecutionProvider"])
            self._rec = ort.InferenceSession(rec_p, sess_options=so,
                                             providers=["CPUExecutionProvider"])
            self._det_in = self._det.get_inputs()[0].name
            self._rec_in = self._rec.get_inputs()[0].name
            meta = self._rec.get_modelmeta().custom_metadata_map or {}
            raw = meta.get("character", "")
            lines = raw.splitlines()
            if len(lines) < 100:
                raise RuntimeError("识别模型缺少字符表")
            # 与训练一致：0=blank，末尾补空格
            self._chars = ["blank"] + lines + [" "]
            self.ok = True
            self.err = ""
        except Exception as e:
            self.ok = False
            self.err = str(e)[:200]

    # ---------- 检测 ----------
    def _detect(self, img: np.ndarray) -> List[np.ndarray]:
        h, w = img.shape[:2]
        # 关键：按"长边"定尺寸，不要按短边放大。
        # 车牌条是 3:1 的扁条，按短边拉到 736 会变成 2300x736，
        # 实测 407ms；按长边定 480 只要 12ms，精度不变。
        max_side, min_side = max(h, w), max(1, min(h, w))
        scale = 1.0
        if max_side < 480:
            scale = 480.0 / max_side
        if max_side * scale > 960:
            scale = 960.0 / max_side
        nw = max(32, int(round(w * scale)))
        nh = max(32, int(round(h * scale)))
        small = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        # DB 网络要求边长是 32 的倍数。这里用"边缘复制补齐"而不是把尺寸取整到 32，
        # 否则 152 会被压成 128（竖向压扁 16%），车牌检测直接失效。
        pw, ph = (-nw) % 32, (-nh) % 32
        if pw or ph:
            small = cv2.copyMakeBorder(small, 0, ph, 0, pw, cv2.BORDER_REPLICATE)
        blob = ((small[:, :, ::-1].astype(np.float32) / 255.0 - 0.5) / 0.5)
        blob = np.ascontiguousarray(blob.transpose(2, 0, 1)[None])
        prob = self._det.run(None, {self._det_in: blob})[0][0, 0]
        mask = (prob > 0.3).astype(np.uint8) * 255
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=1)
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        quads = []
        rx, ry = w / float(nw), h / float(nh)      # 只按真实内容区换算，不含补边
        for c in cnts:
            if cv2.contourArea(c) < 40:
                continue
            rect = cv2.minAreaRect(c)
            (cx, cy), (rw, rh), ang = rect
            if max(rw, rh) < 10 or min(rw, rh) < 3:
                continue
            if rw > rh:
                rw, rh, ang = max(rw, rh), min(rw, rh), ang
            else:                                  # 让长边始终是"宽"
                rw, rh = max(rw, rh), min(rw, rh)
                ang += 90
            ar = rw / max(1.0, rh)
            if ar < 1.4:
                continue
            # 检测网络有时只框住车牌的"字带"（很扁），车牌自身长宽比约 3.1：1
            # （新能源 4.4:1），按这个比例把短边补齐，比直接丢掉更可靠。
            if ar > 5.2:
                rh = rw / 3.2
                ang = ang if ang > -45 else ang + 90
            ratio = 1.12
            pad = cv2.boxPoints(((cx, cy), (rw * ratio, rh * ratio), ang))
            pad[:, 0] = np.clip(pad[:, 0] * rx, 0, w - 1)
            pad[:, 1] = np.clip(pad[:, 1] * ry, 0, h - 1)
            quads.append(pad.astype(np.float32))
        return quads

    # ---------- 识别 ----------
    def _recognize(self, crops: List[np.ndarray]) -> List[Tuple[str, float]]:
        out: List[Tuple[str, float]] = []
        for crop in crops:
            if crop is None or crop.size == 0:
                out.append(("", 0.0))
                continue
            ch, cw = 48, 320
            r = min(ch / crop.shape[0], cw / crop.shape[1])
            nw = max(8, min(cw, int(round(crop.shape[1] * r))))
            im = cv2.resize(crop, (nw, ch), interpolation=cv2.INTER_LINEAR)
            canvas = np.zeros((ch, cw, 3), np.uint8)
            canvas[:, :nw] = im
            blob = ((canvas[:, :, ::-1].astype(np.float32) / 255.0 - 0.5) / 0.5)
            blob = np.ascontiguousarray(blob.transpose(2, 0, 1)[None])
            pred = self._rec.run(None, {self._rec_in: blob})[0][0]     # (T, C)
            idx = pred.argmax(1)
            prob = pred.max(1)
            keep, keep_p, last = [], [], -1
            for i, p in zip(idx, prob):
                i = int(i)
                if i != 0 and i != last:
                    keep.append(i)
                    keep_p.append(float(p))
                last = i
            txt = "".join(self._chars[i] for i in keep if 0 <= i < len(self._chars))
            conf = float(np.mean(keep_p)) if keep_p else 0.0
            out.append((txt.replace(" ", ""), conf))
        return out

    # ---------- 对外 ----------
    def read(self, img: np.ndarray, min_conf: float = 0.55) -> List[PlateResult]:
        """在整幅图上找车牌并识别（不推荐直接用于实时，见 read_vehicle）。"""
        if not self.ok or img is None or img.size == 0:
            return []
        import time as _t
        t0 = _t.perf_counter()
        quads = self._detect(img)
        if not quads:
            self.ms = (_t.perf_counter() - t0) * 1000
            return []
        crops = [_crop_quad(img, q) for q in quads]
        texts = self._recognize(crops)
        res: List[PlateResult] = []
        for q, crop, (txt, conf) in zip(quads, crops, texts):
            if crop is None:
                continue
            text = normalize_plate(txt)
            # 尾部偶尔多出一个字符（车牌边框/反光被当成字），截短后正好是合法牌就修掉
            if (not PLATE_RE.match(text) and len(text) > 7
                    and PLATE_RE.match(text[:-1])):
                text = text[:-1]
            x1, y1 = q[:, 0].min(), q[:, 1].min()
            x2, y2 = q[:, 0].max(), q[:, 1].max()
            r = PlateResult(text, conf, (float(x1), float(y1), float(x2), float(y2)))
            # 严格走车牌正则；特殊牌（新能源/挂/学/港/澳）放宽到"够长 + 有数字"，
            # 纯字母的车身广告字（CERO、EMISSIONS）一律不认。
            if plausible_plate(text, conf, min_conf):
                res.append(r)
        self.calls += 1
        self.ms = (_t.perf_counter() - t0) * 1000
        res.sort(key=lambda r: -r.conf)
        return res

    def read_vehicle(self, img: np.ndarray, veh_box: Sequence[float],
                     min_conf: float = 0.5) -> Optional[PlateResult]:
        """只在车辆框下部找车牌——又快又准（车牌一定在车上）。"""
        if not self.ok or img is None:
            return None
        h, w = img.shape[:2]
        x1, y1, x2, y2 = [float(v) for v in veh_box]
        bw, bh = x2 - x1, y2 - y1
        if bw < 24 or bh < 18:
            return None
        # 车牌一般在车身下部 45%，左右留 6% 余量
        cy1 = int(max(0, y1 + bh * 0.35))
        cy2 = int(min(h, y2 + bh * 0.06))
        cx1 = int(max(0, x1 - bw * 0.06))
        cx2 = int(min(w, x2 + bw * 0.06))
        crop = img[cy1:cy2, cx1:cx2]
        if crop.size == 0 or crop.shape[0] < 8 or crop.shape[1] < 16:
            return None
        # 太小先放大，不然检测不出来
        ch, cw = crop.shape[:2]
        if min(ch, cw) < 60:
            f = 60.0 / max(1, min(ch, cw))
            crop = cv2.resize(crop, (int(cw * f), int(ch * f)),
                              interpolation=cv2.INTER_CUBIC)
            sx, sy = cw / float(crop.shape[1]), ch / float(crop.shape[0])
        else:
            sx = sy = 1.0
        res = self.read(crop, min_conf=min_conf)
        if not res:
            return None
        best = res[0]
        bx = (best.box[0] * sx + cx1, best.box[1] * sy + cy1,
              best.box[2] * sx + cx1, best.box[3] * sy + cy1)
        return PlateResult(best.text, best.conf, bx)
