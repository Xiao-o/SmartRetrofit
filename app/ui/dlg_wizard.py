# -*- coding: utf-8 -*-
"""首次运行向导：体检 → 选择要补的组件 → 同意条款 → 自动下载 → 完成。

设计取舍
-------
1) 不自动下载。2.8 GB 的流量在某些现场是硬成本，且未必允许外联，所以下载
   必须由使用者勾选同意后才开始；不同意也能进主程序（只是 AI 值班员不可用）。
2) 断点续传。向导关掉、断网、蓝屏都不影响已下好的块，重开自动只补缺的。
3) 状态外置。下载器不开线程刷 UI，由 QTimer 轮询，避免打包环境下跨线程
   信号偶发丢失导致进度条卡死。
"""
from __future__ import annotations

import time
from typing import List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QStackedWidget, QTableWidgetItem, QTextBrowser,
                               QVBoxLayout, QWidget)

from ..core import envpack
from ..core.downloader import Downloader, eta, human
from ..core.envcheck import run_checks
from ..config import (DATA_DIR, app_dir, read_store_pointer, set_store_root,
                      storage_root)
from ..sysenv import IS_WIN
from . import theme
from .theme import C
from .tablex import TableX

_LV = {"ok": C["ok"], "warn": C["warn"], "err": C["crit"],
       "info": C["info"], "dim": C["dim"]}


def _card(name: str = "Card") -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    return f


class SetupWizard(QDialog):
    """五步向导。exec() 返回后由调用方保存 cfg。"""

    def __init__(self, cfg: dict, store=None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.store = store
        self.res = {}
        self.plan = {}
        self.queue: List[envpack.Pack] = []
        self.idx = 0
        self.dl: Optional[Downloader] = None
        self.base_done = 0
        self.base_total = 0
        self.down_failed: List[envpack.Pack] = []
        self.installing = False
        self.restart = False

        self.setWindowTitle("首次运行向导")
        # 1920×1080 屏 + 125% 缩放下，可用高度只有约 860 逻辑像素，
        # 窗口高过 680 就会顶出屏幕底部、挡住按钮。
        self.setMinimumSize(940, 580)
        self.resize(1020, 660)
        self.setStyleSheet(theme.qss())

        self.kick = QTimer(self)
        self.kick.setInterval(300)
        self.kick.timeout.connect(self._tick)

        self._build()
        self._go(0)

    # ================= 骨架 =================
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.lbl_step = QLabel("1 / 5")
        self.lbl_step.setStyleSheet(
            f"color:#ffffff;background:{C['accent']};border-radius:9px;"
            f"padding:2px 10px;font-size:12px;font-weight:700;")
        head.addWidget(self.lbl_step, 0, Qt.AlignTop)
        box = QVBoxLayout()
        box.setSpacing(2)
        self.lbl_title = QLabel("")
        self.lbl_title.setObjectName("PageTitle")
        self.lbl_desc = QLabel("")
        self.lbl_desc.setObjectName("PageDesc")
        self.lbl_desc.setWordWrap(True)
        box.addWidget(self.lbl_title)
        box.addWidget(self.lbl_desc)
        head.addLayout(box, 1)
        lay.addLayout(head)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.stack.addWidget(self._page_welcome())
        self.stack.addWidget(self._page_check())
        self.stack.addWidget(self._page_choose())
        self.stack.addWidget(self._page_download())
        self.stack.addWidget(self._page_done())

        bt = QHBoxLayout()
        bt.setSpacing(9)
        self.btn_prev = QPushButton("上一步")
        self.btn_prev.setObjectName("Ghost")
        self.btn_prev.clicked.connect(self._prev)
        bt.addWidget(self.btn_prev)

        self.lbl_tip = QLabel("")
        self.lbl_tip.setStyleSheet(f"color:{C['dim']};font-size:12px;")
        bt.addWidget(self.lbl_tip, 1)

        self.chk_again = QCheckBox("以后每次启动都做一次快速体检")
        self.chk_again.setChecked(True)
        bt.addWidget(self.chk_again)

        self.btn_skip = QPushButton("跳过，直接使用")
        self.btn_skip.setObjectName("Ghost")
        self.btn_skip.clicked.connect(self._skip)
        bt.addWidget(self.btn_skip)

        self.btn_next = QPushButton("下一步")
        self.btn_next.setObjectName("Primary")
        self.btn_next.setMinimumWidth(120)
        self.btn_next.clicked.connect(self._next)
        bt.addWidget(self.btn_next)
        lay.addLayout(bt)

    def _mk_page(self) -> tuple:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        return w, v

    # ================= 第 0 步 =================
    def _page_welcome(self) -> QWidget:
        w, v = self._mk_page()
        c = _card()
        cl = QVBoxLayout(c)
        cl.setContentsMargins(26, 24, 26, 24)
        cl.setSpacing(14)
        t = QLabel("先花 20 秒检查这台电脑能不能跑起来")
        t.setStyleSheet(f"font-size:17px;font-weight:700;color:{C['title']};")
        cl.addWidget(t)
        body = QLabel(
            "检查内容包括：系统位数、内存、磁盘空间、显卡与推理库、"
            "监控识别模型、AI 大模型权重、防火墙端口。<br><br>"
            "检查<b>不会修改</b>任何系统设置。如果发现缺少可以联网补齐的组件"
            "（例如 AI 大模型权重），会<b>先列出体积和来源，等你勾选同意后</b>才下载；"
            "不下载也能正常使用识别、报警、推送等功能，只是「AI 值班员」不可用。")
        body.setWordWrap(True)
        body.setStyleSheet(f"color:{C['sub']};font-size:13px;line-height:160%;")
        cl.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(10)
        for icon, txt, col in (("1", "体检", C["accent"]),
                               ("2", "你决定补什么", C["warn"]),
                               ("3", "自动下载并校验", C["ok"])):
            b = _card("CardT")
            bl = QVBoxLayout(b)
            bl.setContentsMargins(14, 12, 14, 12)
            n = QLabel(icon)
            n.setStyleSheet(f"color:{col};font-size:20px;font-weight:800;")
            s = QLabel(txt)
            s.setStyleSheet(f"font-size:13px;color:{C['title']};")
            bl.addWidget(n)
            bl.addWidget(s)
            row.addWidget(b, 1)
        cl.addLayout(row)
        v.addStretch(1)
        v.addWidget(c, 0)
        v.addStretch(2)
        return w

    # ================= 第 1 步 =================
    def _page_check(self) -> QWidget:
        w, v = self._mk_page()
        self.tbl = TableX(0, 4)
        self.tbl.setHorizontalHeaderLabels(["结果", "检查项", "详情", "建议"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.set_absorb(2)
        self.tbl.set_widths({0: 62, 1: 180, 2: 380, 3: 300})
        self.tbl.set_auto_row_height(True)
        v.addWidget(self.tbl, 1)

        self.lbl_need = QLabel("")
        self.lbl_need.setWordWrap(True)
        self.lbl_need.setStyleSheet(
            f"color:{C['warn']};background:rgba(255,159,10,0.10);"
            f"border:1px solid rgba(255,159,10,0.35);border-radius:8px;"
            f"padding:9px 12px;font-size:12px;")
        self.lbl_need.setVisible(False)
        v.addWidget(self.lbl_need)
        return w

    # ================= 第 2 步 =================
    def _page_choose(self) -> QWidget:
        w, v = self._mk_page()
        c = _card()
        cl = QVBoxLayout(c)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        h = QLabel("需要补齐的组件")
        h.setStyleSheet(f"font-size:14px;font-weight:700;color:{C['title']};")
        cl.addWidget(h)
        self.choose_box = QVBoxLayout()
        self.choose_box.setSpacing(6)
        cl.addLayout(self.choose_box)

        src = QHBoxLayout()
        src.setSpacing(8)
        lb = QLabel("下载源")
        lb.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        lb.setFixedWidth(52)
        src.addWidget(lb)
        self.cmb_src = QComboBox()
        for k in ("modelscope", "hfmirror"):
            self.cmb_src.addItem(envpack.SOURCE_LABEL[k], k)
        self.cmb_src.setFixedWidth(240)
        src.addWidget(self.cmb_src)
        self.lbl_where = QLabel("")
        self.lbl_where.setStyleSheet(f"color:{C['dim']};font-size:12px;")
        self.lbl_where.setWordWrap(True)
        src.addWidget(self.lbl_where, 1)
        cl.addLayout(src)

        # 存储位置：默认 exe 同级 SmartRetrofit_Data，可改。
        # 改这里同时决定主程序的 data（配置/数据库/抓图/日志）放哪，重启后生效。
        rw = QHBoxLayout()
        rw.setSpacing(8)
        lb2 = QLabel("保存位置")
        lb2.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        lb2.setFixedWidth(52)
        rw.addWidget(lb2)
        self.ed_root = QLineEdit(str(storage_root()))
        self.ed_root.setPlaceholderText("例如 D:\\SmartRetrofit_Data")
        self.ed_root.setMinimumWidth(380)
        self.ed_root.editingFinished.connect(self._apply_root)
        rw.addWidget(self.ed_root, 1)
        self.btn_root = QPushButton("更改…")
        self.btn_root.setObjectName("Ghost")
        self.btn_root.setFixedWidth(78)
        self.btn_root.clicked.connect(self._pick_root)
        rw.addWidget(self.btn_root)
        cl.addLayout(rw)
        hint = QLabel("配置、数据库、截图、日志、AI 权重都放在这个总文件夹里，整个目录拷走即可换机")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{C['dim']};font-size:11px;padding-left:60px;")
        cl.addWidget(hint)
        v.addWidget(c, 0)

        ac = _card()
        al = QVBoxLayout(ac)
        al.setContentsMargins(16, 12, 16, 12)
        al.setSpacing(8)
        h2 = QLabel("下载说明与条款")
        h2.setStyleSheet(f"font-size:14px;font-weight:700;color:{C['title']};")
        al.addWidget(h2)
        self.txt_terms = QTextBrowser()
        self.txt_terms.setMinimumHeight(140)
        self.txt_terms.setStyleSheet(
            f"background:{C['panel2']};border:1px solid {C['border']};"
            f"border-radius:8px;padding:8px;color:{C['sub']};font-size:12px;")
        al.addWidget(self.txt_terms, 1)
        self.chk_agree = QCheckBox("我已阅读并同意上述说明，开始下载所勾选的组件")
        self.chk_agree.setStyleSheet(f"color:{C['text']};font-size:13px;")
        self.chk_agree.stateChanged.connect(self._refresh_next)
        al.addWidget(self.chk_agree)
        v.addWidget(ac, 1)
        return w

    # ================= 第 3 步 =================
    def _page_download(self) -> QWidget:
        w, v = self._mk_page()
        c = _card()
        cl = QVBoxLayout(c)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(10)
        self.lbl_cur = QLabel("准备中…")
        self.lbl_cur.setStyleSheet(f"font-size:14px;font-weight:700;color:{C['title']};")
        cl.addWidget(self.lbl_cur)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        cl.addWidget(self.bar)
        self.lbl_stat = QLabel("")
        self.lbl_stat.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        cl.addWidget(self.lbl_stat)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet(
            f"background:{C['panel2']};border:1px solid {C['border']};"
            f"border-radius:8px;font-family:Consolas,monospace;font-size:12px;")
        cl.addWidget(self.log, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setObjectName("Ghost")
        self.btn_pause.clicked.connect(self._pause)
        self.btn_retry = QPushButton("继续下载")
        self.btn_retry.setObjectName("Primary")
        self.btn_retry.clicked.connect(self._resume)
        self.btn_retry.setVisible(False)
        self.btn_cancel = QPushButton("取消下载")
        self.btn_cancel.setObjectName("Ghost")
        self.btn_cancel.clicked.connect(self._cancel_dl)
        self.btn_cancel.setVisible(False)
        row.addWidget(self.btn_pause)
        row.addWidget(self.btn_retry)
        row.addWidget(self.btn_cancel)
        row.addStretch(1)
        cl.addLayout(row)
        v.addWidget(c, 1)
        return w

    # ================= 第 4 步 =================
    def _page_done(self) -> QWidget:
        w, v = self._mk_page()
        c = _card()
        cl = QVBoxLayout(c)
        cl.setContentsMargins(24, 22, 24, 22)
        cl.setSpacing(12)
        self.lbl_done_t = QLabel("可以开始使用了")
        self.lbl_done_t.setStyleSheet(f"font-size:18px;font-weight:700;color:{C['title']};")
        cl.addWidget(self.lbl_done_t)
        self.lbl_done = QLabel("")
        self.lbl_done.setWordWrap(True)
        self.lbl_done.setTextFormat(Qt.RichText)
        self.lbl_done.setStyleSheet(f"color:{C['sub']};font-size:13px;")
        cl.addWidget(self.lbl_done)
        v.addStretch(1)
        v.addWidget(c, 0)
        v.addStretch(2)
        return w

    # ================= 导航 =================
    _TITLES = [
        ("欢迎", "首次运行会做一次环境检查，发现问题由你决定怎么处理"),
        ("环境检查", "正在检查这台电脑的软硬件与依赖"),
        ("选择要补齐的组件", "只下载你勾选的项目，随时可以取消"),
        ("正在下载", "支持断点续传，中途关掉下次会接着下"),
        ("检查完成", ""),
    ]

    def _go(self, i: int) -> None:
        self.stack.setCurrentIndex(i)
        self.lbl_step.setText(f"{i + 1} / 5")
        t, d = self._TITLES[i]
        self.lbl_title.setText(t)
        self.lbl_desc.setText(d)
        self.btn_prev.setVisible(i not in (0, 3) and not self._last())
        self.lbl_tip.setText("")
        if i == 4:
            self.btn_next.setText("进入主程序")
            self.btn_skip.setVisible(False)
            self.chk_again.setVisible(True)
        elif i == 3:
            self.btn_next.setVisible(False)
            self.btn_skip.setVisible(False)
            self.chk_again.setVisible(False)
            self.btn_prev.setVisible(False)
        else:
            self.btn_next.setVisible(True)
            self.btn_next.setText({0: "开始检查", 1: "下一步",
                                   2: "开始下载"}.get(i, "下一步"))
            self.btn_skip.setVisible(i in (0, 1, 2))
            self.chk_again.setVisible(False)
        self.btn_cancel.setVisible(i == 3)
        self._refresh_next()

    def _last(self) -> bool:
        return self.stack.currentIndex() == 4

    def _refresh_next(self) -> None:
        i = self.stack.currentIndex()
        ok = True
        if i == 2:
            picked = [p for p in self.plan.get("need", []) if self._checked(p.id)]
            has = bool(picked)
            if not has and self.plan.get("need"):
                self.lbl_tip.setText("没有勾选任何组件；也可以「跳过，直接使用」")
            elif has and not self.chk_agree.isChecked():
                self.lbl_tip.setText("勾选下方同意项后才能开始下载")
            elif has:
                self.lbl_tip.setText(
                    f"将下载约 {envpack.pretty_bytes(sum(p.size for p in picked))}")
            ok = has and self.chk_agree.isChecked()
            self.btn_next.setEnabled(ok)
        else:
            self.btn_next.setEnabled(True)

    def _prev(self) -> None:
        i = self.stack.currentIndex()
        if i == 4:
            self.accept()
            return
        self._go(max(0, i - 1))

    def _next(self) -> None:
        # 按钮离手就翻页，但自检要跑 1~2 秒（netsh 查防火墙）。这段阻塞里
        # 攒下的第二次点击会让用户"一下跳两页"，检查结果根本没机会看。
        now = time.time()
        if now < getattr(self, "_guard", 0.0):
            return
        self._guard = now + 0.6
        i = self.stack.currentIndex()
        if i == 0:
            self._go(1)
            self.btn_next.setEnabled(False)
            self.btn_next.setText("检查中…")
            self.lbl_tip.setText("正在检查，约需 1～2 秒…")
            QTimer.singleShot(80, self._check_async)
            return
        if i == 1:
            if self.plan.get("need"):
                self._build_choose()
                self._go(2)
            else:
                self._fill_done()
                self._go(4)
            return
        if i == 2:
            self._begin_download()
            return
        if i == 4:
            self.accept()

    def _check_async(self) -> None:
        self._do_check()
        self.lbl_tip.setText("")
        self.btn_next.setText("下一步")
        self.btn_next.setEnabled(True)
        self._guard = time.time() + 0.4

    def _skip(self) -> None:
        self._save(False)
        self.reject()

    def _save(self, checked: bool = True) -> None:
        st = self.cfg.setdefault("startup", {})
        st["wizard_done"] = True
        st["show_dialog"] = bool(self.chk_again.isChecked())
        st["check_env"] = bool(self.chk_again.isChecked())
        self.cfg.setdefault("vlm", {})
        self.cfg["vlm"]["model"] = "Qwen3VL-4B-Instruct-Q4_K_M.gguf"
        self.cfg["vlm"]["mmproj"] = "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"

    # ================= 检查 =================
    def _do_check(self) -> None:
        try:
            self.res = run_checks(self.cfg, self._shim())
        except Exception as e:
            self.res = {"items": [{"level": "err", "name": "自检异常",
                                   "detail": str(e), "hint": "可跳过继续使用"}],
                        "summary": {"worst": "err", "ok": 0, "warn": 0, "err": 1}}
        self.plan = envpack.scan()
        self._fill_check()

    def _shim(self):
        s = type("S", (), {})()
        s.devices = []
        s.streams = {}
        try:
            if self.store is not None:
                dv = getattr(self.store, "devices", None)
                s.devices = dv() if callable(dv) else (dv or [])
        except Exception:
            pass
        return s

    def _fill_check(self) -> None:
        # 环境自检里那条"AI 值班员"是笼统结论，下面 envpack 会把权重/模块
        # 拆成两项列出来，两处都留会重复，这里只保留 envpack 的细分项。
        items = [i for i in ((self.res or {}).get("items") or [])
                 if i.get("name") != "AI 值班员"]
        # 把"可直接联网补齐"的缺失项并进同一张表，用户看到的是完整画面
        for p in self.plan.get("need", []):
            items.insert(0, {"level": "err", "name": p.name,
                             "detail": f"未安装（需下载 {p.size_txt}）",
                             "hint": "勾选后将自动下载并校验"})
        rows = ([i for i in items if i["level"] == "err"]
                + [i for i in items if i["level"] != "err"])
        self.tbl.setRowCount(0)
        txt = {"ok": "正常", "warn": "注意", "err": "异常"}
        for it in rows:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            c0 = QTableWidgetItem(txt.get(it["level"], ""))
            c0.setForeground(QColor(_LV.get(it["level"], C["sub"])))
            c0.setTextAlignment(Qt.AlignCenter)
            self.tbl.setItem(r, 0, c0)
            self.tbl.setItem(r, 1, QTableWidgetItem(it["name"]))
            self.tbl.setItem(r, 2, QTableWidgetItem(it.get("detail", "")))
            h = QTableWidgetItem(it.get("hint", ""))
            if it.get("hint"):
                h.setForeground(QColor(_LV.get(it["level"], C["sub"])))
            self.tbl.setItem(r, 3, h)
        has_hint = any(i.get("hint") for i in rows)
        self.tbl.setColumnHidden(3, not has_hint)
        self.tbl.resizeRowsToContents()

        need = self.plan.get("need", [])
        if need:
            total = self.plan.get("total", 0)
            free = self.plan.get("free", 0)
            warn = f"，所在磁盘剩余 {envpack.pretty_bytes(free)}" if free else ""
            room = ""
            if free and total * 1.05 > free:
                room = "　⚠ 空间可能不足，请先清理磁盘"
            self.lbl_need.setText(
                f"发现 {len(need)} 项可联网补齐，合计约 "
                f"{envpack.pretty_bytes(total)}{warn}{room}。点「下一步」选择要下载的项。")
            self.lbl_need.setVisible(True)
        else:
            self.lbl_need.setVisible(False)

    # ================= 存储位置 =================
    def _pick_root(self) -> None:
        cur = self.ed_root.text().strip() or str(storage_root())
        d = QFileDialog.getExistingDirectory(self, "选择存储位置（配置、日志、截图、AI 权重都在这里）", cur)
        if d:
            self.ed_root.setText(d)
            self._apply_root()

    def _apply_root(self) -> None:
        """把输入框里的目录设为存储根目录，并立即重算权重落点。"""
        raw = self.ed_root.text().strip().strip('"')
        if not raw:
            self.ed_root.setText(str(storage_root()))
            return
        from pathlib import Path
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = app_dir() / p
        if not set_store_root(p):
            QMessageBox.warning(
                self, "目录不可写",
                f"无法在下面这个位置写文件：\n{p}\n\n"
                "换一个目录（例如 D:\\SmartRetrofit_Data），或以管理员身份运行。")
            self.ed_root.setText(str(storage_root()))
            return
        self.ed_root.setText(str(p))
        # 落点变了，清单里的目标路径要跟着重算，否则会下到旧目录
        self.plan = envpack.scan(self._src())
        self._build_choose()
        self._refresh_next()

    # ================= 选择 =================
    def _build_choose(self) -> None:
        while self.choose_box.count():
            it = self.choose_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        self._boxes = {}
        for p in self.plan.get("need", []):
            row = _card("CardT")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 8, 12, 8)
            rl.setSpacing(10)
            cb = QCheckBox()
            cb.setChecked(True)
            cb.stateChanged.connect(self._refresh_next)
            rl.addWidget(cb, 0, Qt.AlignTop)
            box = QVBoxLayout()
            box.setSpacing(2)
            n = QLabel(f"{p.name}　<span style='color:{C['accent']};'>"
                       f"{p.size_txt}</span>")
            n.setStyleSheet(f"font-size:13px;color:{C['title']};font-weight:600;")
            d = QLabel(p.desc)
            d.setWordWrap(True)
            d.setStyleSheet(f"color:{C['sub']};font-size:12px;")
            box.addWidget(n)
            box.addWidget(d)
            rl.addLayout(box, 1)
            self.choose_box.addWidget(row)
            self._boxes[p.id] = cb
        d = self.plan.get("dir")
        free = self.plan.get("free") or 0
        need_sz = self.plan.get("total") or 0
        room = ""
        if free:
            room = f"，该盘剩余 {envpack.pretty_bytes(free)}"
            if free and need_sz and free < need_sz:
                room += "（不够，请换盘）"
        if d and not self.plan.get("writable", True):
            self.lbl_where.setText(f"⚠ {d} 不可写，请换位置")
            self.lbl_where.setStyleSheet(f"color:{C['warn']};font-size:12px;")
        else:
            self.lbl_where.setStyleSheet(f"color:{C['sub']};font-size:12px;")
            self.lbl_where.setText(f"共需 {envpack.pretty_bytes(need_sz)}{room}" if d else "")

        total = self.plan.get("total", 0)
        self.txt_terms.setHtml(f"""
        <div style='color:{C['sub']};line-height:165%'>
        1. 下载内容：Qwen3-VL-4B-Instruct 的 GGUF 量化权重与视觉投影模块
           （合计约 <b>{envpack.pretty_bytes(total)}</b>），来自 ModelScope / HuggingFace
           公开仓库，权重按 <b>Apache-2.0</b> 许可发布，可自由用于本系统的离线推理。<br>
        2. 需要联网，建议 10 Mbps 以上带宽：4 线程分块下载，约 20–40 分钟；
           中途可暂停、可关闭程序，已下载的块会保留，下次自动续传。<br>
        3. 下载完成后自动做 <b>SHA-256 校验</b>，与官方发布值不一致会重新下载，
           不会把损坏的权重装进系统。<br>
        4. {self._vc_terms()}<br>
        5. 不下载不影响监控接入、目标识别、报警与手机推送，只是「AI 值班员」不可用；
           之后可在「系统设置 → AI 大脑」重新运行本向导补齐。
        </div>""")
        self.chk_agree.setChecked(False)
        self._refresh_next()

    @staticmethod
    def _vc_terms() -> str:
        """第 4 条说明按平台措辞：Windows 要装 VC++ 运行库，Linux 不需要。"""
        if not IS_WIN:
            return ("Linux 不需要额外安装运行库（llama.cpp 依赖系统自带的 "
                    "libstdc++ / libgomp / libgcc，Ubuntu 桌面版默认已具备）。")
        return ("VC++ 运行库由微软官方地址下载，安装时会弹出 <b>UAC 授权窗口</b>，"
                "需要你点「是」才能完成。")

    def _checked(self, pid: str) -> bool:
        cb = getattr(self, "_boxes", {}).get(pid)
        return bool(cb and cb.isChecked())

    # ================= 下载 =================
    def _begin_download(self) -> None:
        if not self.plan.get("writable", True):
            from PySide6.QtWidgets import QMessageBox
            d = self.plan.get("dir")
            tail = ("Program Files 下）。请把整个程序目录移动到 D 盘等可写位置，"
                    "或右键 SmartRetrofit.exe →「以管理员身份运行」后再试。"
                    if IS_WIN else
                    "系统目录，如 /opt、/usr 下）。请把程序目录移到自己的主目录，"
                    "或用「更改保存位置」换到有写权限的目录后再试。")
            QMessageBox.warning(
                self, "目录不可写",
                f"权重需要写入：\n{d}\n\n这个目录当前没有写权限（常见于装在 " + tail)
            return
        self.queue = [p for p in self.plan.get("need", []) if self._checked(p.id)]
        self.down_failed = []
        self.idx = 0
        self.base_done = 0
        self.base_total = sum(p.size for p in self.queue) or 1
        self.bar.setValue(0)
        self.log.clear()
        self._log("开始下载，共 %d 项，约 %s"
                  % (len(self.queue), envpack.pretty_bytes(self.base_total)))
        self.btn_pause.setVisible(True)
        self.btn_pause.setText("暂停")
        self.btn_retry.setVisible(False)
        self._go(3)
        QTimer.singleShot(120, self._start_one)

    def _src(self) -> str:
        return self.cmb_src.currentData() or "modelscope"

    def _start_one(self) -> None:
        if self.idx >= len(self.queue):
            self._all_done()
            return
        p = self.queue[self.idx]
        dest = envpack.download_to(p, self._src())
        self.lbl_cur.setText(f"[{self.idx + 1}/{len(self.queue)}] {p.name}")
        self._log(f"→ {p.name}　{p.size_txt}　来自 {envpack.SOURCE_LABEL[self._src()]}")
        self.dl = Downloader(p.urls, dest, size=p.size, sha256=p.sha256, label=p.name)
        self.dl.start()
        self.kick.start()

    def _tick(self) -> None:
        d = self.dl
        if not d:
            return
        if d.state == "running":
            got = self.base_done + d.done_bytes
            tot = max(self.base_total, got)
            self.bar.setValue(int(got * 1000 / tot))
            self.lbl_stat.setText(
                f"{human(got)} / {human(tot)}　·　"
                f"{human(d.speed)}/s　·　"
                f"剩余约 {eta(d.remain, d.speed)}　·　"
                f"总进度 {got * 100 / tot:.1f}%")
            return
        if d.state == "verifying":
            self.lbl_stat.setText("下载完成，正在校验 SHA-256…")
            return
        if d.state == "done":
            self.kick.stop()
            p = self.queue[self.idx]
            self.base_done += d.total
            self._log(f"✓ {p.name} 完成（{human(d.total)}，校验通过）")
            if p.id == "vcredist":
                self._install_vc(p)
                return
            self.idx += 1
            QTimer.singleShot(80, self._start_one)
            return
        if d.state in ("failed", "canceled"):
            self.kick.stop()
            p = self.queue[self.idx]
            self._log(f"✗ {p.name} 失败：{d.err}")
            self.down_failed.append(p)
            self.lbl_cur.setText("下载中断")
            self.lbl_stat.setText(d.err)
            self.btn_pause.setVisible(False)
            self.btn_retry.setVisible(True)
            self.btn_retry.setText("重试这一项")
            self.btn_next.setVisible(True)
            self.btn_next.setText("跳过这一项")
            self.btn_next.setEnabled(True)

    def _install_vc(self, p: envpack.Pack) -> None:
        self.installing = True
        exe = envpack.download_to(p)
        self.lbl_cur.setText("正在安装 VC++ 运行库…")
        self.lbl_stat.setText("如弹出「用户账户控制」，请点「是」")
        self._log("→ 打开安装程序（需要你确认 UAC 授权）")
        if not envpack.install_vcredist(exe):
            self._log("✗ 未能启动安装程序（可能取消了 UAC 授权）")
            QTimer.singleShot(1200, self._after_vc)
            return
        QTimer.singleShot(9000, self._after_vc)

    def _after_vc(self) -> None:
        ok = envpack.vc_present()
        self.installing = False
        self._log("✓ VC++ 运行库已安装" if ok else
                  "！运行库仍未检测到，可稍后手动运行 "
                  + str(envpack.download_to(self.queue[self.idx])))
        self.idx += 1
        self._start_one()

    def _pause(self) -> None:
        if not self.dl:
            return
        if self.dl.state == "running":
            self.dl.pause()
            self.kick.stop()
            self.btn_pause.setText("继续")
            self.lbl_stat.setText(f"已暂停，已保存 {human(self.dl.done_bytes)}，可随时继续")
        elif self.dl.state == "paused":
            self.dl.start()
            self.kick.start()
            self.btn_pause.setText("暂停")

    def _resume(self) -> None:
        if not self.dl:
            return
        self.btn_retry.setVisible(False)
        self.btn_pause.setVisible(True)
        self.btn_next.setVisible(False)
        self.dl.start()
        self.kick.start()

    def _cancel_dl(self) -> None:
        """使用者中止下载：保留已下的块，回到完成页说明怎么补。"""
        if self.dl:
            self.dl.cancel()
        self.kick.stop()
        rest = self.queue[self.idx:]
        for p in rest:
            if p not in self.down_failed:
                self.down_failed.append(p)
        self._log("已取消下载，已完成的块会保留（下次续传）")
        self.res = run_checks(self.cfg, self._shim())
        self.plan = envpack.scan()
        self._fill_done()
        self._go(4)

    def _all_done(self) -> None:
        self.kick.stop()
        self.btn_pause.setVisible(False)
        self.btn_next.setVisible(True)
        self.bar.setValue(1000)
        self._do_check()
        self._fill_done()
        self._go(4)

    def _log(self, s: str) -> None:
        import time as _t
        self.log.appendPlainText(f"{_t.strftime('%H:%M:%S')}  {s}")

    # ================= 完成 =================
    def _fill_done(self) -> None:
        need = self.plan.get("need", [])
        s = (self.res or {}).get("summary", {}) or {}
        vlm_ok = all(p.present for p in self.plan.get("items", [])
                     if p.id.startswith("vlm_"))
        gpu = s.get("gpu") or "未识别到独立显卡"
        used = "独立显卡加速" if s.get("gpu_used") else "CPU 推理"
        ip = s.get("lan_ip") or "127.0.0.1"
        rows = [
            ("显卡", f"{gpu}　→　{used}"),
            ("AI 权重", "Qwen3-VL-4B（2.3 GB）+ 视觉投影（0.4 GB），已校验" if vlm_ok
             else "未就绪，AI 值班员暂不可用（其它功能正常）"),
            ("AI 运行库", "llama.cpp，随程序目录发布"),
            ("存储位置", str(storage_root())),
            ("手机端地址", f"http://{ip}:8808"),
        ]
        tbl = "".join(
            f"<tr><td style='color:{C['dim']};padding:4px 18px 4px 0'>{k}</td>"
            f"<td style='color:{C['text']};padding:4px 0'>{v}</td></tr>"
            for k, v in rows)
        tail = (f"<div style='color:{C['sub']};padding-top:10px'>"
                "接下来：①「设备管理」扫描或添加通道　②「AI 值班员」点「启动 AI」"
                f"　③ 手机 App 填 http://{ip}:8808</div>")
        if self.down_failed:
            self.lbl_done_t.setText("部分组件没有装完")
            names = "、".join(p.name for p in self.down_failed)
            body = (f"<div style='color:{C['warn']};padding-bottom:8px'>"
                    f"以下组件没下载成功：{names}</div>"
                    "可以先点「进入主程序」用识别、报警、推送等功能；之后在"
                    "「系统设置 → 补齐 AI 组件」再跑一次，已下载的内容会保留。")
            self.lbl_done.setText(body)
            self.btn_next.setVisible(True)
            return
        if need:
            # 只勾了其中一项的情况：别说"已补齐"，否则用户以为万事俱备
            self.lbl_done_t.setText("还有组件没装，可随时补齐")
            self.btn_next.setVisible(True)
            self.lbl_done.setText(f"<table cellspacing='0'>{tbl}</table>{tail}")
            return
        self.lbl_done_t.setText("环境完整，可以开始使用了")
        self.lbl_done.setText(f"<table cellspacing='0'>{tbl}</table>{tail}")
        self.btn_next.setVisible(True)

    def _ok_after(self, p: envpack.Pack) -> bool:
        if p.id == "vcredist":
            return envpack.vc_present()
        try:
            return bool(p.path and p.path.exists()
                        and (not p.size or p.path.stat().st_size == p.size))
        except Exception:
            return False

    # ================= 关闭保护 =================
    def closeEvent(self, e) -> None:
        if self.dl and self.dl.state in ("running", "paused", "verifying"):
            self.dl.pause()
        self._save(False)
        super().closeEvent(e)

    def accept(self) -> None:
        self._save(False)
        # 存储位置改了就得重启：配置/数据库在 import 时已经按旧路径建好了
        try:
            from pathlib import Path
            if Path(DATA_DIR).parent.resolve() != storage_root().resolve():
                r = QMessageBox.question(
                    self, "存储位置已更改",
                    f"新的存储位置：\n{storage_root()}\n\n"
                    "配置、数据库、抓图、日志会在下次启动时改放到这里。"
                    "现在重启程序让它生效吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                self.restart = (r == QMessageBox.Yes)
        except Exception:
            self.restart = False
        super().accept()
