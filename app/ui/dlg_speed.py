"""测速标定对话框：在画面上拖两条线，填真实间距。

现场用法：卷尺量出两条线在地面上的实际距离（米），填进来即可。
线画得越开、越垂直于车辆行驶方向，测速越准。
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout,
                               QWidget)

from .theme import C
from .widgets import bgr_to_qimage


class LineCanvas(QWidget):
    """显示一帧画面 + 两条可拖动线（水平 or 竖直，取决于 axis）。"""

    changed = Signal()

    def __init__(self, frame: Optional[np.ndarray], y1: float, y2: float,
                 axis: str = "y", parent=None):
        super().__init__(parent)
        self.setMinimumSize(640, 360)
        self._img: Optional[QImage] = bgr_to_qimage(frame) if frame is not None else None
        self._y = [float(y1), float(y2)]
        self._drag = -1
        self.set_axis(axis)

    def set_axis(self, axis: str) -> None:
        self._axis = "x" if axis == "x" else "y"
        self.update()

    @property
    def axis(self) -> str:
        return self._axis

    # ---------- 坐标换算 ----------
    def _img_h(self) -> int:
        return self._img.height() if self._img else 720

    def _img_w(self) -> int:
        return self._img.width() if self._img else 1280

    def _area(self) -> QRect:
        r = self.rect().adjusted(4, 4, -4, -4)
        if self._img is None:
            return r
        iw, ih = self._img.width(), self._img.height()
        s = min(r.width() / max(1, iw), r.height() / max(1, ih))
        w, h = int(iw * s), int(ih * s)
        return QRect(r.x() + (r.width() - w) // 2, r.y() + (r.height() - h) // 2, w, h)

    def _span(self) -> int:
        return self._img_w() if self._axis == "x" else self._img_h()

    def _to_screen(self, v: float) -> float:
        a = self._area()
        if self._axis == "x":
            return a.x() + v * a.width() / max(1, self._img_w())
        return a.y() + v * a.height() / max(1, self._img_h())

    def _to_image(self, sv: float) -> float:
        a = self._area()
        if self._axis == "x":
            v = (sv - a.x()) * max(1, self._img_w()) / max(1.0, a.width())
        else:
            v = (sv - a.y()) * max(1, self._img_h()) / max(1.0, a.height())
        return float(max(0, min(self._span() - 1, v)))

    # ---------- 数据 ----------
    def values(self):
        return self._y[0], self._y[1]

    def set_defaults(self, v1: float, v2: float) -> None:
        self._y = [float(v1), float(v2)]
        self.update()

    def reset(self) -> None:
        if self._axis == "x":
            w = self._img_w()
            self.set_defaults(w * 0.4, w * 0.7)
        else:
            h = self._img_h()
            self.set_defaults(h * 0.45, h * 0.7)

    # ---------- 交互 ----------
    def mousePressEvent(self, e):
        sp = e.position().x() if self._axis == "x" else e.position().y()
        d = [abs(sp - self._to_screen(y)) for y in self._y]
        self._drag = 0 if d[0] <= d[1] else 1
        if min(d) > 18:                      # 点空白处 = 把线挪过来
            self._y[self._drag] = self._to_image(sp)
            self.update()
            self.changed.emit()
        self.setCursor(Qt.SizeHorCursor if self._axis == "x" else Qt.SizeVerCursor)

    def mouseMoveEvent(self, e):
        if self._drag < 0:
            return
        sp = e.position().x() if self._axis == "x" else e.position().y()
        self._y[self._drag] = self._to_image(sp)
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, e):
        self._drag = -1
        self.unsetCursor()

    def wheelEvent(self, e):
        # 滚轮微调最近的那条线（1px 级别），现场对线好使
        if self._drag < 0:
            return
        self._y[self._drag] += -1.0 if e.angleDelta().y() > 0 else 1.0
        self._y[self._drag] = max(0.0, min(self._span() - 1, self._y[self._drag]))
        self.update()
        self.changed.emit()

    # ---------- 绘制 ----------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#05070b"))
        a = self._area()
        if self._img is not None:
            p.drawImage(a, self._img)
        else:
            p.setPen(QColor("#3a4557"))
            p.setFont(QFont(self.font().family(), 12))
            p.drawText(a, Qt.AlignCenter, "该通道暂无画面，可先保存再回来标定")
        for i, v in enumerate(self._y):
            sv = self._to_screen(v)
            col = QColor("#ffd60a" if i == 0 else "#4da3ff")
            pen = QPen(col, 2.0)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            if self._axis == "x":
                p.drawLine(QPoint(int(sv), a.top()), QPoint(int(sv), a.bottom()))
            else:
                p.drawLine(QPoint(a.left(), int(sv)), QPoint(a.right(), int(sv)))
            # 标签加底衬，压在虚线上也看得清
            p.setFont(QFont(self.font().family(), 10, QFont.Bold))
            if self._axis == "x":
                tag = QRect(int(sv) - 14, a.top() + 6, 26, 18)
            else:
                tag = QRect(a.left() + 6, int(sv) - 20, 26, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(6, 8, 12, 205))
            p.drawRoundedRect(tag, 3, 3)
            p.setPen(col)
            p.drawText(tag, Qt.AlignCenter, f"L{i + 1}")
        # 两条线之间填充
        if len(self._y) == 2:
            s1, s2 = sorted(self._to_screen(v) for v in self._y)
            if self._axis == "x":
                p.fillRect(QRect(int(s1), a.top(), max(1, int(s2 - s1)), a.height()),
                           QColor(255, 214, 10, 22))
            else:
                p.fillRect(QRect(a.left(), int(s1), a.width(), max(1, int(s2 - s1))),
                           QColor(255, 214, 10, 22))
        p.setPen(QColor("#2a3648"))
        p.setBrush(Qt.NoBrush)
        p.drawRect(a)


class SpeedCalibDialog(QDialog):
    def __init__(self, frame: Optional[np.ndarray], calib: dict, title: str = "本通道",
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"测速标定 —— {title}")
        self.setMinimumWidth(760)
        c = calib or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        tip = QLabel("在画面上把 L1、L2 两条线拖到路面上（建议垂直于车辆行驶方向、相距 5～20 米），"
                     "再用卷尺量出这两条线在地面上的真实距离填在下面。\n"
                     "车辆上下行驶 → 选「水平线」；车辆左右横穿 → 选「竖直线」。"
                     "车辆从一条线驶到另一条线的时间差 + 真实距离 = 速度。实测只需对一次，之后不用管。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        lay.addWidget(tip)

        self._axis = str(c.get("axis") or "y")
        self.canvas = LineCanvas(frame, float(c.get("y1") or 0) or 320,
                                 float(c.get("y2") or 0) or 520, axis=self._axis)
        lay.addWidget(self.canvas, 1)

        # 线方向：水平线（车辆上下行驶）/ 竖直线（车辆左右横穿）
        row_axis = QHBoxLayout()
        lbl_axis = QLabel("线方向")
        lbl_axis.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        row_axis.addWidget(lbl_axis)
        self.cb_axis = QComboBox()
        self.cb_axis.addItem("水平线（车辆上下行驶）", "y")
        self.cb_axis.addItem("竖直线（车辆左右横穿）", "x")
        self.cb_axis.setCurrentIndex(0 if self._axis != "x" else 1)
        self.cb_axis.currentIndexChanged.connect(self._on_axis)
        row_axis.addWidget(self.cb_axis)
        row_axis.addStretch(1)
        lay.addLayout(row_axis)

        form = QFormLayout()
        form.setSpacing(8)
        form.setContentsMargins(10, 2, 10, 2)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.sp_m = QDoubleSpinBox()
        self.sp_m.setRange(0.5, 200.0)
        self.sp_m.setDecimals(1)
        self.sp_m.setSingleStep(0.5)
        self.sp_m.setValue(float(c.get("meters") or 10.0))
        self.sp_m.setSuffix(" 米")
        self.sp_lim = QSpinBox()
        self.sp_lim.setRange(0, 200)
        self.sp_lim.setValue(int(c.get("limit") or 0))
        self.sp_lim.setSuffix(" km/h")
        self.sp_lim.setSpecialValueText("不限速（只显示速度）")
        self.lbl_px = QLabel("")
        self.lbl_px.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        r1 = QHBoxLayout()
        r1.addWidget(self.sp_m)
        r1.addWidget(QLabel("　限速"))
        r1.addWidget(self.sp_lim)
        r1.addStretch(1)
        form.addRow("两线真实距离", r1)
        form.addRow("", self.lbl_px)
        lay.addLayout(form)

        bt = QHBoxLayout()
        b1 = QPushButton("居中放两条线")
        b1.setObjectName("Ghost")
        b1.clicked.connect(self.canvas.reset)
        b2 = QPushButton("两端各留 10%")
        b2.setObjectName("Ghost")
        b2.clicked.connect(lambda: self.canvas.set_defaults(self.canvas._span() * 0.1,
                                                            self.canvas._span() * 0.9))
        bt.addWidget(b1)
        bt.addWidget(b2)
        bt.addStretch(1)
        lay.addLayout(bt)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存标定")
        bb.button(QDialogButtonBox.Ok).setObjectName("Primary")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.canvas.changed.connect(self._upd)
        self._upd()

    def _on_axis(self) -> None:
        ax = self.cb_axis.currentData() or "y"
        self._axis = ax
        self.canvas.set_axis(ax)
        self._upd()

    def _upd(self):
        y1, y2 = self.canvas.values()
        span = max(1, self.canvas._span())
        dim = "宽" if self._axis == "x" else "高"
        pct = abs(y2 - y1) / span * 100
        self.lbl_px.setText(f"两线间隔 {abs(y2 - y1):.0f} 像素（占画面{dim} {pct:.0f}%）　·　"
                            f"画面{dim} {span}px")

    def values(self) -> dict:
        y1, y2 = self.canvas.values()
        return {"on": 1, "y1": round(y1, 1), "y2": round(y2, 1),
                "meters": round(self.sp_m.value(), 1), "limit": self.sp_lim.value(),
                "axis": self._axis}
