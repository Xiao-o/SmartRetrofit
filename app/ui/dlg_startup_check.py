"""启动环境自检对话框。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog,
                               QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ..core.envcheck import (LEVEL_TEXT, firewall_ready, open_firewall,
                             report_text, run_checks)
from .theme import C
from .tablex import TableX

_COLOR = {"ok": C["ok"], "warn": C["warn"], "err": C["crit"]}


class StartupCheckDialog(QDialog):
    """每次启动弹出的体检报告。"""

    def __init__(self, cfg: dict, result: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.result = result
        self.setWindowTitle("启动环境自检")
        self.resize(880, 560)
        self.setModal(True)
        self._build()
        self._fill()

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        self.lbl_head = QLabel("")
        self.lbl_head.setWordWrap(True)
        self.lbl_head.setStyleSheet("font-size:14px;font-weight:700;")
        lay.addWidget(self.lbl_head)

        self.lbl_gpu = QLabel("")
        self.lbl_gpu.setWordWrap(True)
        self.lbl_gpu.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        lay.addWidget(self.lbl_gpu)

        self.tbl = TableX(0, 4)
        self.tbl.setHorizontalHeaderLabels(["结果", "检查项", "详情", "建议"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.set_absorb(2)
        self.tbl.set_widths({0: 62, 1: 168, 2: 330, 3: 210})
        self.tbl.set_auto_row_height(True)   # 详情会折行，行高跟着内容走
        lay.addWidget(self.tbl, 1)

        self.chk_skip = QCheckBox("以后启动不再自动检查（结果仍写入日志）")
        lay.addWidget(self.chk_skip)

        bt = QHBoxLayout()
        self.btn_fw = QPushButton("一键放行端口")
        self.btn_fw.setObjectName("Primary")
        self.btn_fw.setVisible(False)
        self.btn_fw.clicked.connect(self._open_fw)
        bt.addWidget(self.btn_fw)
        self.btn_copy = QPushButton("复制报告")
        self.btn_copy.setObjectName("Ghost")
        self.btn_copy.clicked.connect(self._copy)
        self.btn_again = QPushButton("重新检查")
        self.btn_again.setObjectName("Ghost")
        self.btn_again.clicked.connect(self._recheck)
        bt.addWidget(self.btn_copy)
        bt.addWidget(self.btn_again)
        bt.addStretch(1)
        b = QPushButton("开始使用")
        b.setObjectName("Primary")
        b.clicked.connect(self._ok)
        bt.addWidget(b)
        lay.addLayout(bt)

    def _fill(self) -> None:
        res = self.result
        s = res.get("summary", {})
        worst = s.get("worst", "ok")
        title = {"ok": "环境检查全部通过，可以正常使用",
                 "warn": "环境基本可用，但有需要留意的事项",
                 "err": "存在影响使用的问题，请先处理"}[worst]
        self.lbl_head.setText(f"<span style='color:{_COLOR[worst]}'>{title}</span>"
                              f"　<span style='color:{C['dim']};font-size:12px'>"
                              f"正常 {s.get('ok', 0)} · 注意 {s.get('warn', 0)} · "
                              f"异常 {s.get('err', 0)}</span>")
        gpu_used = "独立显卡加速" if s.get("gpu_used") else "CPU 推理"
        self.lbl_gpu.setText(f"显卡：{s.get('gpu', '未识别')}　→　当前使用 {gpu_used}"
                             f"　|　本机地址 {s.get('lan_ip', '')}"
                             f"　|　版本 v{s.get('ver', '')}")

        items = res.get("items", [])
        # 异常项提到最前，用户打开就能看到要处理什么，不用往下翻
        rows = ([i for i in items if i["level"] == "err"]
                + [i for i in items if i["level"] != "err"])
        self.tbl.setRowCount(0)
        for it in rows:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            it0 = QTableWidgetItem(LEVEL_TEXT.get(it["level"], ""))
            it0.setForeground(QColor(_COLOR.get(it["level"], C["sub"])))
            it0.setTextAlignment(Qt.AlignCenter)
            self.tbl.setItem(r, 0, it0)
            self.tbl.setItem(r, 1, QTableWidgetItem(it["name"]))
            self.tbl.setItem(r, 2, QTableWidgetItem(it["detail"]))
            h = QTableWidgetItem(it.get("hint", ""))
            if it.get("hint"):
                h.setForeground(QColor(C["warn"] if it["level"] != "err" else C["crit"]))
            self.tbl.setItem(r, 3, h)
        # 全都正常时没有一条建议，把空列收起来，详情能宽出一大截
        has_hint = any(i.get("hint") for i in rows)
        self.tbl.setColumnHidden(3, not has_hint)
        self.tbl.resizeRowsToContents()

        blocked = list(s.get("fw_blocked") or [])
        self.btn_fw.setVisible(bool(blocked))
        if blocked:
            if len(blocked) > 3:
                txt = f"{blocked[0]}、{blocked[1]}～{blocked[-1]}"
            else:
                txt = "、".join(str(p) for p in blocked)
            self.btn_fw.setText(f"一键放行端口 {txt}")
            self.btn_fw.setToolTip("放行 MQTT 1883 与视频服务 8808～8817（后者被占用时会自动顺延）")

    # ---------- 动作 ----------
    def _open_fw(self) -> None:
        need = tuple(self.result.get("summary", {}).get("fw_need") or (1883, 8808))
        if not open_firewall(need):
            from ..sysenv import IS_WIN
            tip = ("可能是 UAC 弹窗被取消了。请以管理员身份重新运行本程序，"
                   "或在交付目录里右键「开放防火墙端口.bat」→ 以管理员身份运行。"
                   if IS_WIN else
                   "需要在终端执行 sudo 授权。可运行交付目录里的 "
                   "「开放防火墙端口.sh」，或在终端执行 sudo ufw allow 1883/tcp。")
            QMessageBox.warning(self, "没有放行成功", tip)
            return
        QTimer.singleShot(1500, self._recheck)
    def _copy(self) -> None:
        QApplication.clipboard().setText(report_text(self.result))

    def _recheck(self) -> None:
        self.result = run_checks(self.cfg)
        self._fill()

    def _ok(self) -> None:
        try:
            st = self.cfg.setdefault("startup", {})
            st["check_env"] = True
            st["show_dialog"] = not self.chk_skip.isChecked()
        except Exception:
            pass
        self.accept()
