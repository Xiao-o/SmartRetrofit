"""事件中心：检索、查看、确认、导出。"""
from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import List

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from ..config import DATA_DIR, SEVERITY
from .theme import C
from .theme import C, sev_color
from .tablex import TableX
from .evdesc import short_desc


class EventDetail(QDialog):
    def __init__(self, ev: dict, engine, parent=None):
        super().__init__(parent)
        self.ev = ev
        self.setWindowTitle(f"事件详情 #{ev.get('id')}")
        self.resize(780, 620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        sev = ev.get("severity", "info")
        color = sev_color(SEVERITY.get(sev, ("", "#fff"))[1])
        hd = QLabel(f"<span style='color:{color};font-size:17px;font-weight:800'>"
                    f"【{SEVERITY.get(sev,('',''))[0]}】</span> "
                    f"<span style='font-size:15px;font-weight:700'>{ev.get('device_name','')}</span>")
        lay.addWidget(hd)
        img = QLabel()
        img.setMinimumHeight(300)
        img.setAlignment(Qt.AlignCenter)
        img.setStyleSheet(f"background:{C['video_bg']};border:1px solid {C['border']};border-radius:8px;")
        snap = ev.get("snapshot")
        if snap and Path(snap).exists():
            pm = QPixmap(snap)
            img.setPixmap(pm.scaled(720, 420, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            img.setText("无抓图")
        lay.addWidget(img, 1)

        info = QTextEdit()
        info.setReadOnly(True)
        info.setFixedHeight(120)
        info.setStyleSheet(f"background:{C['panel2']};border:1px solid {C['border']};border-radius:6px;")
        rows = [
            ("时间", ev.get("ts_text")), ("设备", ev.get("device_name")),
            ("规则", ev.get("rule_name")), ("目标", f"{ev.get('obj_label')} / {ev.get('obj_class')}"),
            ("置信度", f"{float(ev.get('conf') or 0):.1%}"),
            ("详情", ev.get("detail")),
            ("确认", f"{'已确认 by ' + str(ev.get('ack_by')) if ev.get('ack') else '未确认'}")
        ]
        info.setHtml("<br>".join(f"<span style='color:{C['sub']}'>{k}：</span>{v}" for k, v in rows))
        lay.addWidget(info)

        bt = QHBoxLayout()
        bt.addStretch(1)
        if not ev.get("ack"):
            b = QPushButton("确认该事件")
            b.setObjectName("Primary")
            b.clicked.connect(self._ack)
            bt.addWidget(b)
        b2 = QPushButton("关闭")
        b2.clicked.connect(self.accept)
        bt.addWidget(b2)
        lay.addLayout(bt)

    def _ack(self):
        self.engine.store.ack_event(int(self.ev["id"]), "operator")
        self.accept()


class EventsPage(QWidget):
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
        t = QLabel("事件中心")
        t.setObjectName("PageTitle")
        top.addWidget(t)
        top.addSpacing(12)
        self.cmb_sev = QComboBox()
        self.cmb_sev.addItems(["全部级别", "紧急", "重要", "一般"])
        self.cmb_sev.currentIndexChanged.connect(self.reload)
        self.ed_kw = QLineEdit()
        self.ed_kw.setPlaceholderText("搜索设备 / 规则 / 目标…")
        self.ed_kw.setFixedWidth(200)
        self.ed_kw.returnPressed.connect(self.reload)
        self.chk_unack = QCheckBox("只看未确认")
        self.chk_unack.stateChanged.connect(self.reload)
        top.addWidget(self.cmb_sev)
        top.addWidget(self.ed_kw)
        top.addWidget(self.chk_unack)
        top.addStretch(1)
        b_ref = QPushButton("刷新")
        b_ref.setObjectName("Ghost")
        b_ref.clicked.connect(self.reload)
        b_exp = QPushButton("导出 CSV")
        b_exp.setObjectName("Ghost")
        b_exp.clicked.connect(self.export)
        b_ack = QPushButton("确认选中")
        b_ack.clicked.connect(self.ack_selected)
        for b in (b_ref, b_exp, b_ack):
            top.addWidget(b)
        lay.addLayout(top)

        self.tbl = TableX(0, 7)
        self.tbl.setHorizontalHeaderLabels(["时间", "级别", "设备", "目标", "规则", "详情", "确认"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.set_absorb(5)
        self.tbl.set_widths({0: 138, 1: 52, 2: 150, 3: 76, 4: 186, 5: 300, 6: 72})
        self.tbl.verticalHeader().setDefaultSectionSize(38)
        self.tbl.doubleClicked.connect(self.show_detail)
        lay.addWidget(self.tbl, 1)

        self.lbl = QLabel("")
        self.lbl.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        lay.addWidget(self.lbl)

    def _sev_filter(self) -> str:
        return {0: "", 1: "critical", 2: "warning", 3: "info"}[self.cmb_sev.currentIndex()]

    def reload(self):
        items = self.engine.store.events(
            limit=500, severity=self._sev_filter(), keyword=self.ed_kw.text().strip(),
            only_unack=self.chk_unack.isChecked())
        self._items = items
        self.tbl.setRowCount(0)
        for ev in items:
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)
            it0 = QTableWidgetItem(ev.get("ts_text", ""))
            it0.setData(Qt.UserRole, ev.get("id"))
            self.tbl.setItem(row, 0, it0)
            sev = ev.get("severity", "info")
            it1 = QTableWidgetItem(SEVERITY.get(sev, ("", ""))[0])
            it1.setForeground(QColor(sev_color(SEVERITY.get(sev, ("", "#fff"))[1])))
            self.tbl.setItem(row, 1, it1)
            self.tbl.setItem(row, 2, QTableWidgetItem(ev.get("device_name", "")))
            self.tbl.setItem(row, 3, QTableWidgetItem(ev.get("obj_label", "")))
            self.tbl.setItem(row, 4, QTableWidgetItem(ev.get("rule_name", "")))
            it5 = QTableWidgetItem(short_desc(ev))
            it5.setToolTip(str(ev.get("detail") or ""))     # 原文留在悬停里
            self.tbl.setItem(row, 5, it5)
            ack = QTableWidgetItem("已确认" if ev.get("ack") else "待确认")
            ack.setForeground(QColor(C["ok"] if ev.get("ack") else C["warn"]))
            self.tbl.setItem(row, 6, ack)
        st = self.engine.store.stats_today()
        self.lbl.setText(f"当前显示 {len(items)} 条　|　今日：紧急 {st['critical']}　重要 {st['warning']}　"
                         f"一般 {st['info']}　待确认 {st['unack']}")

    def _cur_ev(self):
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._items):
            return None
        return self._items[r]

    def show_detail(self, *_):
        ev = self._cur_ev()
        if ev:
            EventDetail(ev, self.engine, self).exec()
            self.reload()

    def ack_selected(self):
        ev = self._cur_ev()
        if not ev:
            return
        self.engine.store.ack_event(int(ev["id"]), "operator")
        self.reload()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出事件", str(DATA_DIR / "events.csv"),
                                              "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["时间", "级别", "设备", "目标", "置信度", "规则", "详情", "确认"])
                for ev in self._items:
                    w.writerow([ev.get("ts_text"), SEVERITY.get(ev.get("severity"), ("", ""))[0],
                                ev.get("device_name"), ev.get("obj_label"), ev.get("conf"),
                                ev.get("rule_name"), ev.get("detail"),
                                "是" if ev.get("ack") else "否"])
            QMessageBox.information(self, "完成", f"已导出到\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "失败", str(e))
