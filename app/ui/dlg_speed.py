"""测速标定对话框：在画面上拖两条线，填真实间距。

现场用法：卷尺量出两条线在地面上的实际距离（米），填进来即可。
线画得越开、越垂直于车辆行驶方向，测速越准。
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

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
        self._ghost: list = []          # 其它标定组的线：[(v1, v2, axis)]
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

    def set_ghost(self, items) -> None:
        """淡显其它标定组的线，方便看清全画面布局。"""
        self._ghost = list(items or [])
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
        # 其它组的线：灰色细虚线，只作参考
        for gv1, gv2, gax in self._ghost:
            if gax != self._axis:
                continue
            for v in (gv1, gv2):
                sv = (self._area().x() + float(v) * self._area().width() / max(1, self._img_w())
                      if self._axis == "x"
                      else self._area().y() + float(v) * self._area().height() / max(1, self._img_h()))
                gp = QPen(QColor(140, 155, 175, 150), 1.0)
                gp.setStyle(Qt.DotLine)
                p.setPen(gp)
                if self._axis == "x":
                    p.drawLine(QPoint(int(sv), a.top()), QPoint(int(sv), a.bottom()))
                else:
                    p.drawLine(QPoint(a.left(), int(sv)), QPoint(a.right(), int(sv)))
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
    """测速标定：支持同一画面里配**多组**测速线（多方向、多车道）。

    v1.9.2 之前只能配一组，路口里"上下直行"和"左右横穿"没法同时测；
    现在每组独立方向、独立距离、独立限速，互不干扰。
    """

    MAX_GROUPS = 6

    def __init__(self, frame: Optional[np.ndarray], calib: dict, title: str = "本通道",
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"测速标定 —— {title}")
        self.setMinimumWidth(820)
        self._frame = frame
        self._gi = 0
        self._groups = self._load_groups(calib)
        self._sync = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        tip = QLabel("每组两条线：把 L1、L2 拖到路面上，再用卷尺量出这两条线在地面上的真实距离填进来。\n"
                     "车辆上下行驶 → 选「水平线」；车辆左右横穿 → 选「竖直线」。"
                     "同一画面可以配多组（比如直行一组、横穿一组），各自独立计速。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        lay.addWidget(tip)

        # ---- 组管理 ----
        row_g = QHBoxLayout()
        lb_g = QLabel("标定组")
        lb_g.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        row_g.addWidget(lb_g)
        self.cb_group = QComboBox()
        self.cb_group.setMinimumWidth(120)
        self.cb_group.currentIndexChanged.connect(self._on_group)
        row_g.addWidget(self.cb_group)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("组名，如「由南向北」")
        self.ed_name.setMaximumWidth(180)
        self.ed_name.editingFinished.connect(self._on_name)
        row_g.addWidget(self.ed_name)
        self.btn_add = QPushButton("＋ 加一组")
        self.btn_add.setObjectName("Ghost")
        self.btn_add.clicked.connect(self._add_group)
        row_g.addWidget(self.btn_add)
        self.btn_del = QPushButton("删除本组")
        self.btn_del.setObjectName("Ghost")
        self.btn_del.clicked.connect(self._del_group)
        row_g.addWidget(self.btn_del)
        row_g.addStretch(1)
        lay.addLayout(row_g)

        self.canvas = LineCanvas(frame, 320, 520, axis="y")
        lay.addWidget(self.canvas, 1)

        # ---- 本组参数 ----
        param = QHBoxLayout()
        lb_a = QLabel("线方向")
        lb_a.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        param.addWidget(lb_a)
        self.cb_axis = QComboBox()
        self.cb_axis.addItem("水平线（车辆上下行驶）", "y")
        self.cb_axis.addItem("竖直线（车辆左右横穿）", "x")
        self.cb_axis.currentIndexChanged.connect(self._on_axis)
        param.addWidget(self.cb_axis)
        param.addSpacing(14)
        self.sp_m = QDoubleSpinBox()
        self.sp_m.setRange(0.5, 200.0)
        self.sp_m.setDecimals(1)
        self.sp_m.setSingleStep(0.5)
        self.sp_m.setSuffix(" 米")
        self.sp_m.setFixedWidth(110)
        param.addWidget(QLabel("两线真实距离"))
        param.addWidget(self.sp_m)
        param.addSpacing(10)
        self.sp_lim = QSpinBox()
        self.sp_lim.setRange(0, 200)
        self.sp_lim.setSuffix(" km/h")
        self.sp_lim.setSpecialValueText("不限速")
        self.sp_lim.setFixedWidth(120)
        param.addWidget(QLabel("限速"))
        param.addWidget(self.sp_lim)
        param.addStretch(1)
        lay.addLayout(param)

        self.lbl_px = QLabel("")
        self.lbl_px.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        lay.addWidget(self.lbl_px)

        bt = QHBoxLayout()
        b1 = QPushButton("本组居中")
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
        self._fill_combo()
        self._push(0)

    # ---------- 数据 ----------
    @staticmethod
    def _load_groups(calib) -> list:
        from ..core.speed import calibs_from
        cs = calibs_from(calib)
        if not cs:
            return [{"y1": 320.0, "y2": 520.0, "meters": 10.0, "limit": 0,
                     "axis": "y", "name": ""}]
        return [{"y1": float(c.y1 or 320), "y2": float(c.y2 or 520),
                 "meters": float(c.meters or 10), "limit": float(c.limit or 0),
                 "axis": c.axis, "name": c.name} for c in cs]

    def _fill_combo(self) -> None:
        self._sync = True
        self.cb_group.clear()
        for i, g in enumerate(self._groups):
            nm = g.get("name") or f"第 {i + 1} 组"
            self.cb_group.addItem(f"{i + 1}. {nm}", i)
        self.cb_group.setCurrentIndex(max(0, min(self._gi, len(self._groups) - 1)))
        self._sync = False
        self.btn_del.setEnabled(len(self._groups) > 1)
        self.btn_add.setEnabled(len(self._groups) < self.MAX_GROUPS)

    def _pull(self) -> None:
        """把界面上的值收回当前组。"""
        if not self._groups:
            return
        g = self._groups[self._gi]
        g["y1"], g["y2"] = self.canvas.values()
        g["axis"] = self.canvas.axis
        g["meters"] = float(self.sp_m.value())
        g["limit"] = float(self.sp_lim.value())
        g["name"] = self.ed_name.text().strip()

    def _push(self, gi: int) -> None:
        """把某组的值灌进界面。"""
        gi = max(0, min(gi, len(self._groups) - 1))
        self._gi = gi
        g = self._groups[gi]
        self._sync = True
        self.cb_axis.setCurrentIndex(0 if g.get("axis") != "x" else 1)
        self.canvas.set_axis(g.get("axis", "y"))
        self.canvas.set_defaults(g.get("y1", 320), g.get("y2", 520))
        self.sp_m.setValue(float(g.get("meters", 10) or 10))
        self.sp_lim.setValue(int(g.get("limit", 0) or 0))
        self.ed_name.setText(g.get("name") or "")
        if self.cb_group.currentIndex() != gi:
            self.cb_group.setCurrentIndex(gi)
        self._sync = False
        self._ghosts()
        self._upd()

    def _ghosts(self) -> None:
        """其它组的线淡显，避免"我另一组线画到哪了"看不见。"""
        items = []
        for i, g in enumerate(self._groups):
            if i == self._gi:
                continue
            items.append((g.get("y1", 0), g.get("y2", 0), g.get("axis", "y")))
        self.canvas.set_ghost(items)

    # ---------- 交互 ----------
    def _on_group(self, idx: int) -> None:
        if self._sync or idx < 0:
            return
        self._pull()
        self._fill_combo()
        self._push(int(self.cb_group.currentData() if self.cb_group.currentData() is not None else idx))

    def _on_name(self) -> None:
        if self._sync:
            return
        self._pull()
        self._fill_combo()

    def _add_group(self) -> None:
        if len(self._groups) >= self.MAX_GROUPS:
            return
        self._pull()
        base = dict(self._groups[self._gi]) if self._groups else {}
        span = self.canvas._span()
        # 新组错开一点，别和上一组完全重叠，拖起来才看得出是新的
        off = span * 0.12
        y1 = min(base.get("y2", span * 0.6) + off, span - 20)
        y2 = max(base.get("y1", span * 0.3) + off, 20)
        self._groups.append({"y1": float(y2), "y2": float(y1),
                             "meters": float(base.get("meters", 10) or 10),
                             "limit": float(base.get("limit", 0) or 0),
                             "axis": base.get("axis", "y"), "name": ""})
        self._fill_combo()
        self._push(len(self._groups) - 1)

    def _del_group(self) -> None:
        if len(self._groups) <= 1:
            return
        self._groups.pop(self._gi)
        self._fill_combo()
        self._push(min(self._gi, len(self._groups) - 1))

    def _on_axis(self) -> None:
        if self._sync:
            return
        ax = self.cb_axis.currentData() or "y"
        self.canvas.set_axis(ax)
        self._upd()

    def _upd(self) -> None:
        if self._sync:
            return
        y1, y2 = self.canvas.values()
        span = max(1, self.canvas._span())
        dim = "宽" if self.canvas.axis == "x" else "高"
        pct = abs(y2 - y1) / span * 100
        self.lbl_px.setText(f"本组两线间隔 {abs(y2 - y1):.0f} 像素（占画面{dim} {pct:.0f}%）　·　"
                            f"画面{dim} {span}px　·　共 {len(self._groups)} 组")

    # ---------- 结果 ----------
    def values(self) -> dict:
        self._pull()
        groups = []
        for i, g in enumerate(self._groups):
            groups.append({"on": 1, "y1": round(float(g["y1"]), 1),
                           "y2": round(float(g["y2"]), 1),
                           "meters": round(float(g["meters"]), 1),
                           "limit": int(float(g["limit"])),
                           "axis": g.get("axis") or "y",
                           "name": (g.get("name") or f"第 {i + 1} 组")})
        out = {"groups": groups}
        if groups:                      # 老代码/手机端只认单组时的兜底
            out.update({k: groups[0][k] for k in ("on", "y1", "y2", "meters", "limit", "axis")})
        return out
