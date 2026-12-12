"""触发日志页：每一次规则触发都留痕，便于回溯"到底什么时候报了、推没推出去"。

与「事件中心」的分工：
- 事件中心面向处置：看抓图、确认、导出，偏管理动作；
- 触发日志面向排查：连 MQTT 主题、推送成功与否、声光动作一起记下来，
  现场调规则、查 "手机为什么没响" 时看这一页。
"""
from __future__ import annotations

import csv
import json
import re
import time
from pathlib import Path
from typing import List

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
                               QTextEdit, QVBoxLayout, QWidget)

from ..config import DATA_DIR, SEVERITY
from .theme import C
from .theme import C, sev_color
from .evdesc import short_desc
from .tablex import TableX


class LogDetail(QDialog):
    """单条触发明细：抓图 + 完整 JSON + 主题清单。"""

    def __init__(self, ev: dict, parent=None):
        super().__init__(parent)
        self.ev = ev
        self.setWindowTitle(f"触发明细 #{ev.get('id')}")
        self.resize(820, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(9)
        sev = ev.get("severity", "info")
        color = sev_color(SEVERITY.get(sev, ("", "#fff"))[1])
        hd = QLabel(f"<span style='color:{color};font-size:17px;font-weight:800'>"
                    f"【{SEVERITY.get(sev, ('', ''))[0]}】</span> "
                    f"<span style='font-size:15px;font-weight:700'>{ev.get('device_name', '')}</span>"
                    f"　<span style='color:{C['dim']};font-size:12px'>{ev.get('ts_text', '')}</span>")
        lay.addWidget(hd)

        img = QLabel()
        img.setMinimumHeight(260)
        img.setAlignment(Qt.AlignCenter)
        img.setStyleSheet(f"background:{C['video_bg']};border:1px solid {C['border']};border-radius:8px;")
        snap = ev.get("snapshot") or ""
        if snap and Path(snap).exists():
            pm = QPixmap(snap)
            img.setPixmap(pm.scaled(760, 340, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            img.setText("无抓图")
        lay.addWidget(img, 1)

        te = QTextEdit()
        te.setReadOnly(True)
        te.setStyleSheet("font-family:Consolas,'Microsoft YaHei',monospace;font-size:12px;")
        te.setPlainText(self._json())
        lay.addWidget(te, 1)

        bt = QHBoxLayout()
        b_copy = QPushButton("复制 JSON")
        b_copy.setObjectName("Ghost")
        b_copy.clicked.connect(self._copy)
        bt.addWidget(b_copy)
        bt.addStretch(1)
        b = QPushButton("关闭")
        b.setObjectName("Primary")
        b.clicked.connect(self.accept)
        bt.addWidget(b)
        lay.addLayout(bt)

    def _topics(self) -> List[str]:
        raw = self.ev.get("topics") or ""
        try:
            v = json.loads(raw) if raw else []
            return [str(x) for x in v] if isinstance(v, list) else []
        except Exception:
            return []

    def _json(self) -> str:
        ev = self.ev
        payload = {
            "id": ev.get("id"), "ts": ev.get("ts_text"),
            "severity": ev.get("severity"), "title": f"{ev.get('device_name')} · {ev.get('rule_name')}",
            "device": ev.get("device_name"), "rule": ev.get("rule_name"),
            "obj": ev.get("obj_label"), "obj_class": ev.get("obj_class"),
            "conf": ev.get("conf"), "detail": ev.get("detail"),
            "snapshot": ev.get("snapshot_url") or "",
            "alarm": ev.get("alarm") or "",
            "topics": self._topics(),
            "push_ok": bool(ev.get("push_ok")),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _copy(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._json())


class TriggerLogPage(QWidget):
    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._items: List[dict] = []
        self._build()
        self.reload()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._auto_tick)
        self._timer.start(2000)

    # ---------------------------------------------------------------- UI
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(9)

        top = QHBoxLayout()
        t = QLabel("触发日志")
        t.setObjectName("PageTitle")
        d = QLabel("每次规则触发都会留痕：级别、通道、规则、置信度、声光动作、MQTT 主题与推送结果")
        d.setObjectName("PageDesc")
        top.addWidget(t)
        top.addSpacing(10)
        top.addWidget(d)
        top.addStretch(1)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setObjectName("Ghost")
        self.btn_refresh.clicked.connect(self.reload)
        self.btn_export = QPushButton("导出 CSV")
        self.btn_export.setObjectName("Ghost")
        self.btn_export.clicked.connect(self.export)
        self.btn_clear = QPushButton("清空日志")
        self.btn_clear.setObjectName("Danger")
        self.btn_clear.clicked.connect(self.clear)
        for b in (self.btn_refresh, self.btn_export, self.btn_clear):
            top.addWidget(b)
        lay.addLayout(top)

        f = QHBoxLayout()
        self.cmb_sev = QComboBox()
        self.cmb_sev.addItems(["全部级别", "紧急", "重要", "一般"])
        self.cmb_sev.currentIndexChanged.connect(self.reload)
        self.cmb_dev = QComboBox()
        self.cmb_dev.setMinimumWidth(160)
        self.cmb_dev.currentIndexChanged.connect(self.reload)
        self.ed_kw = QLineEdit()
        self.ed_kw.setPlaceholderText("搜索通道 / 规则 / 目标…")
        self.ed_kw.setFixedWidth(200)
        self.ed_kw.returnPressed.connect(self.reload)
        self.chk_pushed = QCheckBox("只看推送成功")
        self.chk_pushed.stateChanged.connect(self.reload)
        self.chk_today = QCheckBox("只看今天")
        self.chk_today.stateChanged.connect(self.reload)
        self.chk_auto = QCheckBox("自动刷新")
        self.chk_auto.setChecked(True)
        self.cmb_limit = QComboBox()
        for n in ("200", "500", "1000", "2000"):
            self.cmb_limit.addItem(f"最近 {n} 条", int(n))
        self.cmb_limit.setCurrentIndex(1)
        self.cmb_limit.currentIndexChanged.connect(self.reload)
        for w in (self.cmb_sev, self.cmb_dev, self.ed_kw, self.chk_pushed,
                  self.chk_today, self.chk_auto, self.cmb_limit):
            f.addWidget(w)
        f.addStretch(1)
        lay.addLayout(f)

        self.tbl = TableX(0, 9)
        self.tbl.setHorizontalHeaderLabels(
            ["时间", "级别", "通道", "规则", "画面描述 / AI 行为", "目标", "置信度",
             "声光/录像", "MQTT 主题"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        # 通道列只放设备名，留够就行，宽度让给描述；所有列都能拖，行号边界可拖行高
        self.tbl.set_absorb(4)   # 多余宽度给描述列，别浪费在 MQTT 主题上
        self.tbl.set_widths({0: 152, 1: 50, 2: 134, 3: 158, 4: 240, 5: 58, 6: 50,
                             7: 122, 8: 130})
        # 描述列允许换行：默认两行高，用户可自行拖高
        self.tbl.verticalHeader().setDefaultSectionSize(46)
        self.tbl.doubleClicked.connect(self.show_detail)
        lay.addWidget(self.tbl, 1)

        self.lbl = QLabel("")
        self.lbl.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        lay.addWidget(self.lbl)

    # ---------------------------------------------------------------- 数据
    def _sev_filter(self) -> str:
        return {0: "", 1: "critical", 2: "warning", 3: "info"}[self.cmb_sev.currentIndex()]

    def _fill_devices(self) -> None:
        cur = self.cmb_dev.currentData()
        self.cmb_dev.blockSignals(True)
        self.cmb_dev.clear()
        self.cmb_dev.addItem("全部通道", 0)
        try:
            for d in self.engine.store.devices():
                self.cmb_dev.addItem(d["name"], d["id"])
        except Exception:
            pass
        i = self.cmb_dev.findData(cur)
        self.cmb_dev.setCurrentIndex(i if i >= 0 else 0)
        self.cmb_dev.blockSignals(False)

    def reload(self) -> None:
        if self.cmb_dev.count() <= 1:
            self._fill_devices()
        since = 0.0
        if self.chk_today.isChecked():
            since = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        try:
            items = self.engine.store.events(
                limit=int(self.cmb_limit.currentData() or 500),
                severity=self._sev_filter(),
                keyword=self.ed_kw.text().strip(),
                device_id=int(self.cmb_dev.currentData() or 0),
                since=since,
                only_pushed=self.chk_pushed.isChecked())
        except TypeError:      # 老版本 store 兼容
            items = self.engine.store.events(limit=500, severity=self._sev_filter(),
                                             keyword=self.ed_kw.text().strip())
        self._items = items
        self.tbl.setRowCount(0)
        push_ok = 0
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
            self.tbl.setItem(row, 3, QTableWidgetItem(ev.get("rule_name", "")))
            it4 = QTableWidgetItem(self._desc(ev))
            it4.setToolTip(self._detail_full(ev))
            if ev.get("ai_desc"):
                it4.setForeground(QColor(C["accent2"]))
            self.tbl.setItem(row, 4, it4)
            self.tbl.setItem(row, 5, QTableWidgetItem(ev.get("obj_label", "")))
            self.tbl.setItem(row, 6, QTableWidgetItem(f"{float(ev.get('conf') or 0):.0%}"))
            self.tbl.setItem(row, 7, QTableWidgetItem(ev.get("alarm") or "—"))
            raw = ev.get("topics") or ""
            try:
                tps = json.loads(raw) if raw else []
            except Exception:
                tps = []
            ok = bool(ev.get("push_ok"))
            if ok:
                push_ok += 1
            def _short(t: str) -> str:      # camsys/site01/event/critical → critical
                seg = [x for x in str(t).split("/") if x]
                return seg[-1] if len(seg) > 2 else str(t)

            txt = "、".join(_short(x) for x in tps[:2]) if tps else "未推送"
            if len(tps) > 2:
                txt += f" 等 {len(tps)} 条"
            it8 = QTableWidgetItem(txt)
            it8.setForeground(QColor(C["ok"] if ok else C["dim"]))
            it8.setToolTip("\n".join(str(x) for x in tps) if tps else "本次未推送")
            self.tbl.setItem(row, 8, it8)
        st = self.engine.store.stats_today()
        self.lbl.setText(
            f"当前显示 {len(items)} 条　|　推送成功 {push_ok} 条　|　"
            f"今日：紧急 {st.get('critical', 0)}　重要 {st.get('warning', 0)}　"
            f"一般 {st.get('info', 0)}　待确认 {st.get('unack', 0)}")

    #: AI 补充描述的拼接标记
    _AI_TAG = "【AI 理解】"

    @classmethod
    def _desc(cls, ev: dict) -> str:
        return short_desc(ev)

    @classmethod
    def _detail_full(cls, ev: dict) -> str:
        bits = [f"规则：{ev.get('rule_name') or ''}"]
        if ev.get("obj_label"):
            bits.append(f"目标：{ev['obj_label']}")
        if ev.get("conf"):
            bits.append(f"置信度：{float(ev['conf']):.0%}")
        if ev.get("alarm"):
            bits.append(f"声光/录像：{ev['alarm']}")
        d = str(ev.get("detail") or "")
        if cls._AI_TAG in d:
            head, tail = d.split(cls._AI_TAG, 1)
            bits.append("规则判定：" + head.strip().rstrip("；"))
            bits.append("AI 理解：" + tail.strip())
        elif d:
            bits.append("详情：" + d)
        bits.append("双击看抓图与完整 JSON")
        return "\n".join(bits)

    def _auto_tick(self) -> None:
        if not self.chk_auto.isChecked() or not self.isVisible():
            return
        self.reload()

    # ---------------------------------------------------------------- 动作
    def show_detail(self, *_):
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._items):
            return
        LogDetail(self._items[r], self).exec()

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出触发日志",
            str(DATA_DIR / f"trigger_log_{time.strftime('%Y%m%d_%H%M')}.csv"), "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["时间", "级别", "通道", "规则", "画面描述", "目标", "类别",
                            "置信度", "声光/录像", "推送条数", "MQTT主题", "详情"])
                for ev in self._items:
                    try:
                        tps = json.loads(ev.get("topics") or "[]")
                    except Exception:
                        tps = []
                    w.writerow([
                        ev.get("ts_text"), SEVERITY.get(ev.get("severity"), ("", ""))[0],
                        ev.get("device_name"), ev.get("rule_name"), self._desc(ev),
                        ev.get("obj_label"),
                        ev.get("obj_class"), ev.get("conf"), ev.get("alarm") or "",
                        ev.get("pushed") or 0, " | ".join(str(x) for x in tps),
                        ev.get("detail")])
            QMessageBox.information(self, "完成", f"已导出 {len(self._items)} 条到\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "失败", str(e))

    def clear(self) -> None:
        scope = "全部触发日志"
        before = 0.0
        if self.chk_today.isChecked():
            scope = "今天之前的触发日志"
            before = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        if QMessageBox.question(
                self, "确认清空",
                f"将删除{scope}及其抓图，且不可恢复。\n"
                "建议先「导出 CSV」留档。是否继续？") != QMessageBox.Yes:
            return
        try:
            n = self.engine.store.clear_events(before)
        except Exception as e:
            QMessageBox.warning(self, "失败", str(e))
            return
        self.reload()
        QMessageBox.information(self, "完成", f"已删除 {n} 条记录")

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._fill_devices()
        self.reload()
