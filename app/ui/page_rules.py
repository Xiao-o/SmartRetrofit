"""规则策略页：事件规则编辑（区域/越线/停留/时间表/级别/推送角色）。"""
from __future__ import annotations

import json
from typing import Dict, List, Optional

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..config import CLASS_ZH, COCO_NAMES, ROLES, SEVERITY
from .theme import C
from .theme import C, sev_color
from .tablex import TableX
from .widgets import bgr_to_qimage

PICK_CLASSES = ["person", "car", "truck", "bus", "motorcycle", "bicycle", "dog", "cat", "backpack"]


class ZoneEditor(QWidget):
    """在设备快照上点选多边形警戒区域（归一化坐标）。"""

    changed = Signal()

    def __init__(self, image: Optional[QImage] = None, poly: Optional[list] = None, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(250)
        self.setCursor(Qt.CrossCursor)
        self._img = image
        self.poly: List[List[float]] = [[float(p[0]), float(p[1])] for p in (poly or [])]
        self._hover: Optional[QPoint] = None

    def set_image(self, img: Optional[QImage]):
        self._img = img
        self.update()

    def clear(self):
        self.poly = []
        self.update()
        self.changed.emit()

    def _img_rect(self) -> QRectF:
        r = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        if self._img is None or self._img.isNull():
            return r
        iw, ih = self._img.width(), self._img.height()
        s = min(r.width() / iw, r.height() / ih)
        w, h = iw * s, ih * s
        return QRectF(r.x() + (r.width() - w) / 2, r.y() + (r.height() - h) / 2, w, h)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.fillRect(r, QColor("#05070b"))
        ir = self._img_rect()
        if self._img is not None and not self._img.isNull():
            p.drawImage(ir, self._img)
        else:
            p.setPen(QColor("#1b2330"))
            for x in range(0, int(r.width()), 40):
                p.drawLine(x, 0, x, int(r.height()))
            for y in range(0, int(r.height()), 40):
                p.drawLine(0, y, int(r.width()), y)
            p.setPen(QColor("#4a5666"))
            p.drawText(r, Qt.AlignCenter, "暂无画面（设备未在线）\n仍可点击绘制区域")
        # 多边形
        if len(self.poly) >= 1:
            pts = [QPoint(int(ir.x() + nx * ir.width()), int(ir.y() + ny * ir.height()))
                   for nx, ny in self.poly]
            if len(pts) >= 3:
                qp = QPolygonF([QPoint(*[(pt.x()), (pt.y())]) for pt in pts])
                p.setBrush(QColor(255, 45, 85, 50))
                p.setPen(QPen(QColor("#ff2d55"), 2, Qt.DashLine))
                p.drawPolygon(qp)
            p.setPen(QPen(QColor("#ff2d55"), 2))
            for pt in pts:
                p.setBrush(QColor("#ff2d55"))
                p.drawEllipse(pt, 4, 4)
            if self._hover:
                p.setPen(QPen(QColor("#ffd60a"), 1, Qt.DotLine))
                p.drawLine(pts[-1], self._hover)
        p.setPen(QColor("#7c8899"))
        f = QFont(self.font()); f.setPixelSize(11)
        p.setFont(f)
        p.drawText(self.rect().adjusted(10, 8, -10, 0), Qt.AlignLeft | Qt.AlignTop,
                   "左键点击添加顶点 · 双击结束 · 右键清空" if not self.poly else
                   f"已选 {len(self.poly)} 个顶点" + ("（≥3 点生效）" if len(self.poly) < 3 else ""))
        p.end()

    def _to_norm(self, pos: QPoint):
        ir = self._img_rect()
        nx = (pos.x() - ir.x()) / max(1.0, ir.width())
        ny = (pos.y() - ir.y()) / max(1.0, ir.height())
        return [min(1.0, max(0.0, nx)), min(1.0, max(0.0, ny))]

    def mouseMoveEvent(self, e):
        self._hover = e.position().toPoint()
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.poly.append(self._to_norm(e.position().toPoint()))
            self.update()
            self.changed.emit()
        elif e.button() == Qt.RightButton:
            self.clear()

    def mouseDoubleClickEvent(self, e):
        self.update()


class RuleDialog(QDialog):
    def __init__(self, engine, data: Optional[dict] = None, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle("编辑规则" if data else "新建规则")
        self.resize(880, 720)
        self.data = dict(data or {})
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(12)

        # 基本信息
        g1 = QGroupBox("基本信息")
        f1 = QFormLayout(g1)
        f1.setSpacing(9)
        self.ed_name = QLineEdit(self.data.get("name", ""))
        self.ed_name.setPlaceholderText("如：夜间周界人员入侵")
        self.cmb_sev = QComboBox()
        for k, (n, _) in SEVERITY.items():
            self.cmb_sev.addItem(f"{n}", k)
        self.cmb_sev.setCurrentIndex(max(0, list(SEVERITY).index(self.data.get("severity", "warning"))
                                         if self.data.get("severity") in SEVERITY else 1))
        self.sp_conf = QDoubleSpinBox()
        self.sp_conf.setRange(0.05, 0.99)
        self.sp_conf.setSingleStep(0.05)
        self.sp_conf.setValue(float(self.data.get("conf", 0.45)))
        self.sp_area = QDoubleSpinBox()
        self.sp_area.setRange(0, 100000)
        self.sp_area.setValue(float(self.data.get("min_area", 0)) * 1920 * 1080)
        self.sp_area.setSuffix(" px²")
        self.sp_area.setToolTip("目标框面积下限，用于过滤远处小目标；0 表示不限制")
        self.sp_dwell = QSpinBox()
        self.sp_dwell.setRange(0, 600)
        self.sp_dwell.setValue(int(self.data.get("dwell") or 0))
        self.sp_dwell.setSuffix(" 秒")
        self.sp_cool = QSpinBox()
        self.sp_cool.setRange(0, 3600)
        self.sp_cool.setValue(int(self.data.get("cooldown") or 60))
        self.sp_cool.setSuffix(" 秒")
        f1.addRow("规则名称", self.ed_name)
        row = QHBoxLayout()
        row.addWidget(self.cmb_sev)
        row.addWidget(QLabel("置信度 ≥"))
        row.addWidget(self.sp_conf)
        row.addWidget(QLabel("目标面积 ≥"))
        row.addWidget(self.sp_area)
        row.addStretch(1)
        f1.addRow("级别 / 阈值", row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("停留超时"))
        row2.addWidget(self.sp_dwell)
        row2.addWidget(QLabel("同类告警冷却"))
        row2.addWidget(self.sp_cool)
        row2.addStretch(1)
        f1.addRow("去抖", row2)
        lay.addWidget(g1)

        # 目标与设备
        g2 = QGroupBox("检测目标 / 适用设备")
        h2 = QHBoxLayout(g2)
        h2.setSpacing(14)
        left = QVBoxLayout()
        left.addWidget(QLabel("目标类型"))
        self.lst_cls = QListWidget()
        self.lst_cls.setFixedHeight(180)
        cur = set(self.data.get("classes") or ["person"])
        for c in PICK_CLASSES:
            it = QListWidgetItem(f"{CLASS_ZH.get(c, c)}  ({c})")
            it.setData(Qt.UserRole, c)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if c in cur else Qt.Unchecked)
            self.lst_cls.addItem(it)
        left.addWidget(self.lst_cls)
        h2.addLayout(left, 1)
        right = QVBoxLayout()
        right.addWidget(QLabel("适用设备（不选=全部设备）"))
        self.lst_dev = QListWidget()
        self.lst_dev.setFixedHeight(180)
        curd = set(self.data.get("device_ids") or [])
        for d in self.engine.store.devices():
            it = QListWidgetItem(f"{d['name']}  [{d['ip']}]")
            it.setData(Qt.UserRole, d["id"])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if d["id"] in curd else Qt.Unchecked)
            self.lst_dev.addItem(it)
        right.addWidget(self.lst_dev)
        h2.addLayout(right, 1)
        lay.addWidget(g2)

        # 区域
        g3 = QGroupBox("警戒区域（可选）")
        v3 = QVBoxLayout(g3)
        self.zone = ZoneEditor(poly=self.data.get("zone") and json.loads(self.data["zone"])
                               if isinstance(self.data.get("zone"), str) and self.data.get("zone")
                               else self.data.get("zone") or [])
        v3.addWidget(self.zone, 1)
        hb = QHBoxLayout()
        self.cmb_zone_dev = QComboBox()
        self.cmb_zone_dev.addItem("（不加载底图）", 0)
        for d in self.engine.store.devices():
            self.cmb_zone_dev.addItem(d["name"], d["id"])
        self.cmb_zone_dev.currentIndexChanged.connect(self._load_bg)
        b_clr = QPushButton("清空区域")
        b_clr.setObjectName("Ghost")
        b_clr.clicked.connect(self.zone.clear)
        hb.addWidget(QLabel("底图来源"))
        hb.addWidget(self.cmb_zone_dev, 1)
        hb.addWidget(b_clr)
        v3.addLayout(hb)
        v3.addWidget(QLabel("提示：在画面上依次点击围出警戒多边形；不画则整幅画面均生效。"))
        lay.addWidget(g3)

        # 时间表
        g4 = QGroupBox("生效时间")
        h4 = QHBoxLayout(g4)
        self.wd: List[QCheckBox] = []
        wd_set = [int(x) for x in str(self.data.get("weekdays", "1,2,3,4,5,6,7")).split(",") if x.strip()]
        for i, n in enumerate(["一", "二", "三", "四", "五", "六", "日"], start=1):
            c = QCheckBox(n)
            c.setChecked(i in wd_set)
            self.wd.append(c)
            h4.addWidget(c)
        h4.addSpacing(16)
        self.ed_ts = QLineEdit(self.data.get("time_start", "00:00"))
        self.ed_te = QLineEdit(self.data.get("time_end", "23:59"))
        for e in (self.ed_ts, self.ed_te):
            e.setFixedWidth(64)
            e.setAlignment(Qt.AlignCenter)
        h4.addWidget(QLabel("时段"))
        h4.addWidget(self.ed_ts)
        h4.addWidget(QLabel("→"))
        h4.addWidget(self.ed_te)
        h4.addStretch(1)
        lay.addWidget(g4)

        # 动作与推送
        g5 = QGroupBox("联动动作 / 推送角色")
        h5 = QHBoxLayout(g5)
        acts = self.data.get("actions") or {"sound": True, "visual": True, "mqtt": True, "record": True}
        self.chk_sound = QCheckBox("现场声音")
        self.chk_sound.setChecked(acts.get("sound", True))
        self.chk_vis = QCheckBox("界面闪烁")
        self.chk_vis.setChecked(acts.get("visual", True))
        self.chk_mqtt = QCheckBox("MQTT 推送")
        self.chk_mqtt.setChecked(acts.get("mqtt", True))
        self.chk_rec = QCheckBox("抓拍录像")
        self.chk_rec.setChecked(acts.get("record", True))
        for c in (self.chk_sound, self.chk_vis, self.chk_mqtt, self.chk_rec):
            h5.addWidget(c)
        h5.addSpacing(18)
        h5.addWidget(QLabel("推送角色"))
        self.role_cb: Dict[str, QCheckBox] = {}
        cur_roles = set(self.data.get("roles") or ["admin", "security", "manager"])
        for k, n in ROLES.items():
            c = QCheckBox(n)
            c.setChecked(k in cur_roles)
            self.role_cb[k] = c
            h5.addWidget(c)
        h5.addStretch(1)
        lay.addWidget(g5)
        lay.addStretch(1)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存")
        bb.button(QDialogButtonBox.Ok).setObjectName("Primary")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def _load_bg(self):
        did = self.cmb_zone_dev.currentData()
        st = self.engine.streams.get(did) if did else None
        if st and st.frame is not None:
            self.zone.set_image(bgr_to_qimage(st.frame))
        else:
            self.zone.set_image(None)

    def _save(self):
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "提示", "请填写规则名称")
            return
        classes = [self.lst_cls.item(i).data(Qt.UserRole) for i in range(self.lst_cls.count())
                   if self.lst_cls.item(i).checkState() == Qt.Checked]
        if not classes:
            QMessageBox.warning(self, "提示", "至少选择一种目标类型")
            return
        devices = [self.lst_dev.item(i).data(Qt.UserRole) for i in range(self.lst_dev.count())
                   if self.lst_dev.item(i).checkState() == Qt.Checked]
        roles = [k for k, c in self.role_cb.items() if c.isChecked()] or ["admin", "security"]
        self.data.update({
            "name": self.ed_name.text().strip(),
            "enabled": 1,
            "severity": self.cmb_sev.currentData(),
            "conf": round(self.sp_conf.value(), 3),
            "min_area": round(self.sp_area.value() / (1920 * 1080), 6),
            "dwell": self.sp_dwell.value(),
            "cooldown": self.sp_cool.value(),
            "classes": classes,
            "device_ids": devices,
            "zone": json.dumps(self.zone.poly) if len(self.zone.poly) >= 3 else "",
            "weekdays": ",".join(str(i) for i, c in enumerate(self.wd, start=1) if c.isChecked()) or "1,2,3,4,5,6,7",
            "time_start": self.ed_ts.text().strip() or "00:00",
            "time_end": self.ed_te.text().strip() or "23:59",
            "actions": {
                "sound": self.chk_sound.isChecked(), "visual": self.chk_vis.isChecked(),
                "mqtt": self.chk_mqtt.isChecked(), "record": self.chk_rec.isChecked(),
            },
            "roles": roles,
        })
        self.accept()


class RulesPage(QWidget):
    changed = Signal()

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._build()
        self.reload()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        top = QHBoxLayout()
        t = QLabel("规则策略")
        t.setObjectName("PageTitle")
        d = QLabel("按目标类型、区域、时段与严重级别配置告警策略，并决定推送给哪些角色")
        d.setObjectName("PageDesc")
        top.addWidget(t)
        top.addSpacing(10)
        top.addWidget(d)
        top.addStretch(1)
        b_add = QPushButton("新建规则")
        b_add.setObjectName("Primary")
        b_add.clicked.connect(self.do_add)
        b_edit = QPushButton("编辑")
        b_edit.clicked.connect(self.do_edit)
        b_del = QPushButton("删除")
        b_del.setObjectName("Danger")
        b_del.clicked.connect(self.do_del)
        for b in (b_add, b_edit, b_del):
            top.addWidget(b)
        lay.addLayout(top)

        self.tbl = TableX(0, 8)
        self.tbl.setHorizontalHeaderLabels(
            ["启用", "规则名称", "级别", "目标类型", "适用设备", "时段", "角色", "状态"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.set_absorb(6)   # 角色列最长，多余宽度给它
        self.tbl.set_widths({0: 58, 1: 168, 2: 72, 3: 148, 4: 190, 5: 126, 6: 210, 7: 88})
        self.tbl.verticalHeader().setDefaultSectionSize(36)
        self.tbl.doubleClicked.connect(lambda *_: self.do_edit())
        lay.addWidget(self.tbl, 1)

        tip = QLabel("内置策略说明：越界/入侵 → 紧急；人员聚集/车辆滞留 → 重要；一般移动侦测 → 一般。"
                     "可在“级别”列按需调整。\n"
                     "通道级报警类别在「设备管理 → 报警类别」按路单独设置，与规则里的目标类型取交集："
                     "某路只勾了「人员」，那么它的车辆规则就不会触发。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        lay.addWidget(tip)

    def reload(self):
        rules = self.engine.store.rules()
        devs = {d["id"]: d["name"] for d in self.engine.store.devices()}
        self.tbl.setRowCount(0)
        for r in rules:
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)
            it0 = QTableWidgetItem("启用" if r.get("enabled") else "停用")
            it0.setForeground(QColor(C["ok"] if r.get("enabled") else C["dim"]))
            it0.setData(Qt.UserRole, r["id"])
            self.tbl.setItem(row, 0, it0)
            sev = r.get("severity", "warning")
            it1 = QTableWidgetItem(r["name"])
            self.tbl.setItem(row, 1, it1)
            it2 = QTableWidgetItem(SEVERITY.get(sev, ("", ""))[0])
            it2.setForeground(QColor(sev_color(SEVERITY.get(sev, ("", "#fff"))[1])))
            self.tbl.setItem(row, 2, it2)
            cl = "、".join(CLASS_ZH.get(c, c) for c in r.get("classes") or [])
            self.tbl.setItem(row, 3, QTableWidgetItem(cl))
            dv = "全部" if not r.get("device_ids") else "、".join(
                devs.get(i, str(i)) for i in r["device_ids"])
            self.tbl.setItem(row, 4, QTableWidgetItem(dv))
            self.tbl.setItem(row, 5, QTableWidgetItem(f"{r.get('time_start')}-{r.get('time_end')}"))
            self.tbl.setItem(row, 6, QTableWidgetItem(
                "、".join(ROLES.get(x, x) for x in r.get("roles") or [])))
            z = "有区域" if r.get("zone") else "全画面"
            self.tbl.setItem(row, 7, QTableWidgetItem(z))

    def _cur(self) -> int:
        r = self.tbl.currentRow()
        if r < 0:
            return 0
        it = self.tbl.item(r, 0)
        return int(it.data(Qt.UserRole)) if it else 0

    def do_add(self):
        dlg = RuleDialog(self.engine, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.engine.store.add_rule(dlg.data)
            self.engine.reload_rules()
            self.reload()
            self.changed.emit()

    def do_edit(self):
        rid = self._cur()
        if not rid:
            return
        r = next((x for x in self.engine.store.rules() if x["id"] == rid), None)
        if not r:
            return
        dlg = RuleDialog(self.engine, r, self)
        if dlg.exec() == QDialog.Accepted:
            self.engine.store.update_rule(rid, dlg.data)
            self.engine.reload_rules()
            self.reload()
            self.changed.emit()

    def do_del(self):
        rid = self._cur()
        if not rid:
            return
        if QMessageBox.question(self, "确认", "确定删除该规则？") == QMessageBox.Yes:
            self.engine.store.delete_rule(rid)
            self.engine.reload_rules()
            self.reload()
            self.changed.emit()
