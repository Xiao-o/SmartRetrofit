"""通用界面组件：视频格、报警横幅、通知卡片、统计卡。"""
from __future__ import annotations

import time
from typing import List, Optional

import numpy as np
from PySide6.QtCore import (QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF,
                            QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QSizePolicy, QVBoxLayout, QWidget)

from ..config import CLASS_COLOR, CLASS_ZH, SEVERITY
from .theme import C
from .theme import C, sev_color


def bgr_to_qimage(arr: np.ndarray) -> QImage:
    h, w = arr.shape[:2]
    if arr.ndim == 3 and arr.shape[2] == 3:
        return QImage(arr.tobytes(), w, h, w * 3, QImage.Format_BGR888).copy()
    if arr.ndim == 3 and arr.shape[2] == 4:
        return QImage(arr.tobytes(), w, h, w * 4, QImage.Format_ARGB32).copy()
    return QImage(arr.tobytes(), w, h, w, QImage.Format_Grayscale8).copy()


class VideoTile(QFrame):
    """单个视频格：画面 + 检测框 + OSD。"""

    doubleClicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumSize(240, 150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.dev_id = 0
        self.title = ""
        self._img: Optional[QImage] = None
        self._dets: List = []
        self._status = "idle"
        self._fps = 0.0
        self._error = ""
        self._alarm_set: set = set()
        self._speed_lines: tuple = ()
        self._flash_until = 0.0
        self._flash_sev = "critical"
        self._hover = False
        self.setMouseTracking(True)

    # ---------- 数据 ----------
    def bind(self, dev_id: int, title: str) -> None:
        self.dev_id, self.title = dev_id, title
        self.update()

    def feed(self, arr: Optional[np.ndarray], dets: list, status: str, fps: float, error: str = "") -> None:
        if arr is not None:
            self._img = bgr_to_qimage(arr)
        self._dets = dets or []
        self._status = status
        self._fps = fps
        self._error = error
        self.update()

    def set_speed_lines(self, y1=None, y2=None) -> None:
        """显示测速标定线（现场调线时能直接看到位置）。"""
        self._speed_lines = (float(y1), float(y2)) if (y1 and y2) else ()

    def set_alarm_classes(self, classes) -> None:
        """本通道允许报警的类别：不在其中的目标框画成灰色，避免现场误会"为什么不报警"。"""
        self._alarm_set = {str(c) for c in (classes or [])}

    def flash(self, severity: str = "critical", ms: int = 3000) -> None:
        self._flash_sev = severity
        self._flash_until = time.time() + ms / 1000.0
        self.update()

    # ---------- 绘制 ----------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        r = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 10, 10)
        p.setClipPath(path)
        p.fillRect(r, QColor(C['video_bg']))

        img_rect = QRectF(r)
        if self._img is not None and not self._img.isNull():
            iw, ih = self._img.width(), self._img.height()
            s = min(r.width() / iw, r.height() / ih)
            w, h = iw * s, ih * s
            img_rect = QRectF(r.x() + (r.width() - w) / 2, r.y() + (r.height() - h) / 2, w, h)
            p.drawImage(img_rect, self._img)
            self._draw_boxes(p, img_rect)
        else:
            self._draw_nosignal(p, r)

        self._draw_osd(p, r)
        self._draw_border(p, r)
        p.end()

    def _draw_boxes(self, p: QPainter, ir: QRectF) -> None:
        if not self._dets or self._img is None:
            return
        iw, ih = self._img.width(), self._img.height()
        sx, sy = ir.width() / iw, ir.height() / ih
        if self._speed_lines:
            pen = QPen(QColor("#ffd60a"), 1.2)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            f0 = QFont(self.font()); f0.setPixelSize(11)
            p.setFont(f0)
            for i, yy in enumerate(self._speed_lines):
                ly = ir.y() + float(yy) * sy
                if ir.top() <= ly <= ir.bottom():
                    p.drawLine(QPoint(int(ir.left()), int(ly)), QPoint(int(ir.right()), int(ly)))
                    p.setPen(QColor("#ffd60a"))
                    p.drawText(QPoint(int(ir.left()) + 6, int(ly) - 4), f"L{i + 1}")
                    pen2 = QPen(QColor("#ffd60a"), 1.2)
                    pen2.setStyle(Qt.DashLine)
                    p.setPen(pen2)
        for d in self._dets:
            x1, y1, x2, y2 = d.xyxy
            # 该类别在本通道不参与报警 -> 灰色细框，便于操作员区分
            muted = bool(self._alarm_set) and d.cls_name not in self._alarm_set
            col = QColor("#7c8899" if muted else CLASS_COLOR.get(d.cls_name, "#00d4ff"))
            rect = QRectF(ir.x() + x1 * sx, ir.y() + y1 * sy,
                          max(6.0, (x2 - x1) * sx), max(6.0, (y2 - y1) * sy))
            pen = QPen(col, 1.4 if muted else 2.0)
            if muted:
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(rect)
            # 四角加粗
            p.setPen(QPen(col, 3.4))
            L = min(14.0, rect.width() / 3, rect.height() / 3)
            for cx, cy, dx, dy in ((rect.left(), rect.top(), 1, 1), (rect.right(), rect.top(), -1, 1),
                                   (rect.left(), rect.bottom(), 1, -1), (rect.right(), rect.bottom(), -1, -1)):
                p.drawLine(QPoint(int(cx), int(cy)), QPoint(int(cx + L * dx), int(cy)))
                p.drawLine(QPoint(int(cx), int(cy)), QPoint(int(cx), int(cy + L * dy)))
            txt = f"{CLASS_ZH.get(d.cls_name, d.cls_name)} {d.conf:.0%}"
            f = QFont(self.font())
            f.setPixelSize(12)
            f.setBold(True)
            p.setFont(f)
            tw = p.fontMetrics().horizontalAdvance(txt) + 12
            tag = QRectF(rect.left(), max(ir.top(), rect.top() - 20), tw, 19)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(tag, 3, 3)
            p.setPen(QColor("#0a0d12"))
            p.drawText(tag, Qt.AlignCenter, txt)
            # 车牌 / 车速：画在框下方（Qt 能画中文，这里直接用真实车牌）
            extra = []
            if getattr(d, "plate", ""):
                extra.append(f"车牌 {d.plate}")
            if getattr(d, "speed", 0):
                extra.append(f"{d.speed:.0f} km/h")
            if extra:
                t2 = "　".join(extra)
                f2 = QFont(self.font())
                f2.setPixelSize(12)
                f2.setBold(True)
                p.setFont(f2)
                tw2 = p.fontMetrics().horizontalAdvance(t2) + 12
                top2 = min(ir.bottom() - 19, rect.bottom() + 2)
                tag2 = QRectF(rect.left(), top2, tw2, 19)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(8, 10, 14, 215))
                p.drawRoundedRect(tag2, 3, 3)
                p.setPen(QColor("#ffd60a"))
                p.drawText(tag2, Qt.AlignCenter, t2)

    def _draw_nosignal(self, p: QPainter, r: QRect) -> None:
        g = QRadialGradient(r.center().x(), r.center().y(), r.width() * 0.7)
        g.setColorAt(0, QColor("#111823"))
        g.setColorAt(1, QColor("#05070b"))
        p.fillRect(r, QBrush(g))
        p.setPen(QColor("#2a3648"))
        f = QFont(self.font()); f.setPixelSize(13)
        p.setFont(f)
        txt = "无信号" if self._status != "connecting" else "连接中…"
        p.drawText(r, Qt.AlignCenter, txt)
        if self._error:
            p.setPen(QColor("#6b4a52"))
            f.setPixelSize(11)
            p.setFont(f)
            p.drawText(r.adjusted(12, 40, -12, -12), Qt.AlignHCenter | Qt.AlignVCenter, self._error[:60])

    def _draw_osd(self, p: QPainter, r: QRect) -> None:
        # 顶部渐变条
        g = QLinearGradient(r.x(), r.y(), r.x(), r.y() + 46)
        g.setColorAt(0, QColor(0, 0, 0, 175))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(QRect(r.x(), r.y(), r.width(), 46), QBrush(g))
        # 状态点
        col = {"online": C["ok"], "offline": C["crit"], "connecting": C["warn"]}.get(self._status, C["dim"])
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(col))
        p.drawEllipse(QPoint(r.x() + 15, r.y() + 16), 4, 4)
        p.setPen(QColor("#e8eef7"))
        f = QFont(self.font()); f.setPixelSize(12); f.setBold(True)
        p.setFont(f)
        p.drawText(QRect(r.x() + 26, r.y() + 6, r.width() - 90, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   self.title or "未命名")
        f.setBold(False); f.setPixelSize(11)
        p.setFont(f)
        p.setPen(QColor("#93a3b8"))
        extra = f"{self._fps:.0f} fps" if self._status == "online" else (self._status or "")
        p.drawText(QRect(r.right() - 78, r.y() + 6, 64, 20), Qt.AlignRight | Qt.AlignVCenter, extra)

    def _draw_border(self, p: QPainter, r: QRect) -> None:
        if time.time() < self._flash_until:
            col = QColor(SEVERITY.get(self._flash_sev, ("", "#ff2d55"))[1])
            a = 150 + int(90 * abs(np.sin(time.time() * 7)))
            col.setAlpha(min(255, a))
            p.setPen(QPen(col, 3))
        elif self._hover:
            p.setPen(QPen(QColor(C["accent"]), 1.6))
        else:
            p.setPen(QPen(QColor(C["border"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)

    # ---------- 交互 ----------
    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit(self.dev_id)
        super().mouseDoubleClickEvent(e)

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()


class AlarmBanner(QWidget):
    """顶部全局报警横幅：闪烁 + 事件摘要，可点击查看。"""

    clicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(0)
        self.setCursor(Qt.PointingHandCursor)
        self._ev: Optional[dict] = None
        self._on = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def show_event(self, ev: dict, ms: int = 6000) -> None:
        self._ev = ev
        self._on = True
        self.show()
        self._timer.start(50)
        QTimer.singleShot(ms, self.dismiss)

    def dismiss(self) -> None:
        self._on = False
        self._timer.stop()
        self.hide()

    def _tick(self):
        self._phase += 0.22
        self.update()

    def paintEvent(self, e):
        if not self._ev:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        sev = self._ev.get("severity", "critical")
        base = QColor(SEVERITY.get(sev, ("", "#ff2d55"))[1])
        pulse = 0.55 + 0.45 * abs(np.sin(self._phase))
        g = QLinearGradient(0, 0, self.width(), 0)
        c1 = QColor(base); c1.setAlpha(int(200 * pulse))
        c2 = QColor(base); c2.setAlpha(60)
        g.setColorAt(0, c1)
        g.setColorAt(1, c2)
        p.fillRect(self.rect(), QBrush(g))
        p.setPen(QColor(255, 255, 255, 235))
        f = QFont(self.font()); f.setPixelSize(14); f.setBold(True)
        p.setFont(f)
        txt = f"⚠  {SEVERITY.get(sev, ('', ''))[0]}告警  |  {self._ev.get('device_name','')}  |  {self._ev.get('detail','')}"
        p.drawText(self.rect().adjusted(18, 0, -140, 0), Qt.AlignVCenter | Qt.AlignLeft, txt)
        p.setPen(QColor(255, 255, 255, 170))
        f.setPixelSize(11); f.setBold(False)
        p.setFont(f)
        p.drawText(self.rect().adjusted(0, 0, -18, 0), Qt.AlignVCenter | Qt.AlignRight,
                   f"{self._ev.get('ts_text','')}   点击查看 ›")
        p.end()

    def mousePressEvent(self, e):
        if self._ev:
            self.clicked.emit(int(self._ev.get("id") or 0))
        self.dismiss()


class Toast(QFrame):
    """右下角浮动通知卡片。"""

    clicked = Signal(int)

    def __init__(self, ev: dict, parent=None):
        super().__init__(parent)
        self.ev = ev
        self.setObjectName("Card")
        self.setFixedSize(330, 88)
        self.setCursor(Qt.PointingHandCursor)
        sev = ev.get("severity", "info")
        color = sev_color(SEVERITY.get(sev, ("", "#32d74b"))[1])
        self.setStyleSheet(f"""
            #Card {{ background: {C['panel']}; border: 1px solid {color}77;
                      border-left: 4px solid {color}; border-radius: 8px; }}
            QLabel {{ background: transparent; }}
        """)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)
        thumb = QLabel()
        thumb.setFixedSize(104, 60)
        thumb.setStyleSheet("background:#0a0e15; border-radius:4px;")
        snap = ev.get("snapshot")
        if snap:
            try:
                pm = QPixmap(snap)
                if not pm.isNull():
                    thumb.setPixmap(pm.scaled(104, 60, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
            except Exception:
                pass
        lay.addWidget(thumb)
        col = QVBoxLayout()
        col.setSpacing(2)
        t1 = QLabel(f"<b style='color:{color}'>{SEVERITY.get(sev,('',''))[0]}</b> · {ev.get('device_name','')}")
        t1.setStyleSheet("font-size:12px;")
        t2 = QLabel(str(ev.get("detail", ""))[:46])
        t2.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        t3 = QLabel(str(ev.get("ts_text", "")))
        t3.setStyleSheet(f"color:{C['dim']}; font-size:10px;")
        col.addWidget(t1)
        col.addWidget(t2)
        col.addWidget(t3)
        lay.addLayout(col, 1)

    def mousePressEvent(self, e):
        self.clicked.emit(int(self.ev.get("id") or 0))


class StatCard(QFrame):
    def __init__(self, title: str, value: str = "0", color: str = C["accent"], parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFixedHeight(74)
        self.setMinimumWidth(140)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(0)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.lbl_value = QLabel(value)
        self.lbl_value.setStyleSheet(f"color:{color}; font-size:24px; font-weight:800;")
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_value)

    def set_value(self, v) -> None:
        self.lbl_value.setText(str(v))


class StatusDot(QWidget):
    def __init__(self, color: str = C["dim"], parent=None):
        super().__init__(parent)
        self.setFixedSize(9, 9)
        self._c = QColor(color)

    def set_color(self, color: str) -> None:
        self._c = QColor(color)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        gl = QRadialGradient(4.5, 4.5, 6)
        c = QColor(self._c); c.setAlpha(70)
        gl.setColorAt(0, c)
        gl.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(QBrush(gl))
        p.drawEllipse(0, 0, 9, 9)
        p.setBrush(self._c)
        p.drawEllipse(2, 2, 5, 5)
        p.end()
