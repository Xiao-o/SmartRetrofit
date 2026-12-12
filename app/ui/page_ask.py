"""智能问答页：问一句话，直接拿到"刚才发生了什么、几个人、几辆车"。

设计要点
--------
- 数字来自通行台账（counting.py 落库）+ 报警事件表，**先算后说**；
- 大模型只负责把统计结果说成人话，连不上/没启动也照样能答（顶部会标明）；
- 每条回答下面可以展开"数据依据"，方便值班员核对模型有没有编数字。
"""
from __future__ import annotations

import html
import time
from typing import Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QTextBrowser, QVBoxLayout, QWidget)

from ..core.ask import cls_zh, facts_text
from .theme import C
from .widgets import StatusDot

QUICK = ("刚才发生了什么？", "过去一小时过了几个人？", "过去一小时过了几辆车？",
         "今天报警了几次？", "现在画面里有几个人？", "昨天有哪些报警？")


class AskWorker(QThread):
    """一次问答放后台：模型润色可能要几秒，不能卡界面。"""
    done = Signal(dict)

    def __init__(self, engine, q: str, use_llm: bool, parent=None):
        super().__init__(parent)
        self.engine, self.q, self.use_llm = engine, q, use_llm

    def run(self):
        try:
            r = self.engine.ask(self.q, use_llm=self.use_llm)
        except Exception as e:
            r = {"ok": False, "q": self.q, "answer": f"问答出错：{e}",
                 "facts": {}, "used_llm": False, "err": str(e), "ms": 0}
        self.done.emit(r)


class AskPage(QWidget):
    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._worker: Optional[AskWorker] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)

        # ---------------- 顶部状态 ----------------
        bar = QFrame()
        bar.setObjectName("CardT")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(12, 8, 12, 8)
        bh.setSpacing(12)
        self.dot = StatusDot(C["dim"])
        bh.addWidget(self.dot)
        self.lbl_state = QLabel("问答助手")
        self.lbl_state.setStyleSheet(f"color:{C['text']};font-size:13px;font-weight:700;")
        bh.addWidget(self.lbl_state)
        self.lbl_info = QLabel("")
        self.lbl_info.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        bh.addWidget(self.lbl_info)
        bh.addStretch(1)
        self.chk_llm = QCheckBox("大模型润色")
        self.chk_llm.setChecked(True)
        self.chk_llm.setToolTip("复用「AI 值班员」的本地模型做纯文本回答；\n"
                                "不勾选则只给统计直答（零延迟、零显存）")
        bh.addWidget(self.chk_llm)
        self.chk_facts = QCheckBox("显示数据依据")
        self.chk_facts.setChecked(True)
        bh.addWidget(self.chk_facts)
        self.btn_ai = QPushButton("启动 AI 大脑")
        self.btn_ai.setFixedWidth(104)
        self.btn_ai.setToolTip("启动本地模型后，回答会由大模型组织语言（仍只用统计里的数字）")
        self.btn_ai.clicked.connect(self._start_ai)
        bh.addWidget(self.btn_ai)
        btn_clear = QPushButton("清空")
        btn_clear.setFixedWidth(64)
        btn_clear.clicked.connect(self._clear)
        bh.addWidget(btn_clear)
        lay.addWidget(bar)

        # ---------------- 快捷问题 ----------------
        row = QHBoxLayout()
        row.setSpacing(6)
        for q in QUICK:
            b = QPushButton(q)
            b.setObjectName("Ghost")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip("点一下直接问，也可以自己在下面输入")
            b.clicked.connect(lambda _=False, t=q: self.ask(t))
            b.setStyleSheet(f"QPushButton{{background:{C['panel2']};border:1px solid "
                            f"{C['border']};border-radius:12px;color:{C['sub']};"
                            f"padding:5px 10px;font-size:12px;}}"
                            f"QPushButton:hover{{color:{C['accent2']};"
                            f"border-color:{C['accent2']};}}")
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        # ---------------- 对话区 ----------------
        box = QFrame()
        box.setObjectName("Card")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(10, 10, 10, 10)
        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(False)
        self.chat.setStyleSheet(
            "QTextBrowser{background:transparent;border:0;"
            f"color:{C['text']};font-size:13px;}}")
        bv.addWidget(self.chat, 1)
        lay.addWidget(box, 1)

        # ---------------- 输入 ----------------
        ir = QHBoxLayout()
        ir.setSpacing(8)
        self.input = QLineEdit()
        self.input.setPlaceholderText("例如：刚才门口过了几个人？今天有几次紧急报警？")
        self.input.setMinimumHeight(36)
        self.input.returnPressed.connect(lambda: self.ask(self.input.text()))
        ir.addWidget(self.input, 1)
        self.btn = QPushButton("提问")
        self.btn.setMinimumHeight(36)
        self.btn.setFixedWidth(88)
        self.btn.clicked.connect(lambda: self.ask(self.input.text()))
        ir.addWidget(self.btn)
        lay.addLayout(ir)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(4000)

        self._hello()
        self._refresh()

    # ---------------- 状态 ----------------
    def _refresh(self) -> None:
        try:
            srv = getattr(self.engine, "vlm_server", None)
            st = getattr(srv, "state", "") if srv is not None else ""
            ready = st == "ready"
            self.dot.set_color(C["ok"] if ready else C["dim"])
            # 没就绪时把「启动 AI 大脑」露出来；启动中显示进度文字即可
            self.btn_ai.setVisible(not ready and st != "starting")
            lbl = {"ready": "AI 大脑已就绪（问答共用同一模型，不额外占显存）",
                   "starting": "AI 大脑启动中…（先看下方统计直答）",
                   "failed": "AI 大脑启动失败，问答走统计直答",
                   }.get(st, "AI 大脑未启动，问答走统计直答")
            today = self.engine.store.traffic_total(self._midnight(), time.time())
            cnt = "、".join(f"{cls_zh(k)} {v}" for k, v in today.items()) or "0"
            self.lbl_info.setText(f"{lbl}　|　今日累计通行：{cnt}")
        except Exception:
            pass

    @staticmethod
    def _midnight() -> float:
        lt = time.localtime()
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))

    def reload(self) -> None:
        self._refresh()

    def _start_ai(self) -> None:
        """手动拉起本地模型；起不来也不影响统计直答。"""
        ok, msg = False, ""
        try:
            ok = bool(self.engine.start_ai())
        except Exception as e:
            msg = str(e)
        self._refresh()
        if msg:
            self.lbl_info.setText(f"启动失败：{msg}")
        elif not ok:
            self.lbl_info.setText("AI 大脑无法启动（权重或后端缺失），请看「AI 值班员」页提示")
        elif getattr(getattr(self.engine, "vlm_server", None), "state", "") != "ready":
            self.lbl_info.setText("正在启动 AI 大脑（首次约 20–60 秒），期间用统计直答")

    # ---------------- 对话 ----------------
    def _hello(self) -> None:
        self._append(
            f"<div style='color:{C['sub']};line-height:150%'>"
            "直接问就行，例如「刚才发生了什么」「过去一小时过了几辆车」。"
            "<br>数字来自本地通行计数与报警记录，不联网；"
            "大模型只负责把数据说成一句话，不会自己编数字。</div>")

    def _append(self, body: str) -> None:
        self.chat.append(body)
        try:
            self.chat.verticalScrollBar().setValue(
                self.chat.verticalScrollBar().maximum())
        except Exception:
            pass

    def _clear(self) -> None:
        self.chat.clear()
        self._hello()

    def ask(self, text: str) -> None:
        q = (text or "").strip()
        if not q or (self._worker is not None and self._worker.isRunning()):
            return
        self.input.clear()
        self._append(
            f"<div style='margin:10px 0 2px 0'>"
            f"<span style='color:{C['accent2']};font-weight:700'>你</span> "
            f"<span style='color:{C['dim']};font-size:11px'>"
            f"{time.strftime('%H:%M:%S')}</span><br>"
            f"<span style='color:{C['text']}'>{html.escape(q)}</span></div>")
        self.btn.setEnabled(False)
        self.btn.setText("思考…")
        self._worker = AskWorker(self.engine, q, self.chk_llm.isChecked(), self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, r: dict) -> None:
        self.btn.setEnabled(True)
        self.btn.setText("提问")
        ans = html.escape(str(r.get("answer") or "")).replace("\n", "<br>")
        tag = ("AI 润色" if r.get("used_llm") else "统计直答")
        color = C["ok"] if r.get("used_llm") else C["warn"]
        block = [f"<div style='margin:6px 0 12px 0'>"
                 f"<span style='color:{C['accent']};font-weight:700'>助手</span> "
                 f"<span style='color:{color};font-size:11px'>{tag}"
                 f" · {int(r.get('ms') or 0)} ms</span>"
                 f"<div style='color:{C['text']};line-height:160%;"
                 f"border-left:3px solid {C['accent']};padding-left:8px;margin-top:3px'>"
                 f"{ans}</div>"]
        err = str(r.get("err") or "")
        if err:
            block.append(f"<div style='color:{C['dim']};font-size:11px;"
                         f"padding-left:8px'>{html.escape(err)}</div>")
        if self.chk_facts.isChecked() and r.get("facts"):
            ft = html.escape(facts_text(r["facts"])).replace("\n", "<br>")
            block.append(f"<div style='color:{C['sub']};font-size:11px;"
                         f"background:{C['panel2']};border:1px solid {C['border']};"
                         f"border-radius:6px;padding:6px 8px;margin-top:6px'>"
                         f"<b style='color:{C['text']}'>数据依据</b><br>{ft}</div>")
        block.append("</div>")
        self._append("".join(block))
