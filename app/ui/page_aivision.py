"""AI 值班员页：本地多模态大模型"边看边说"，把画面翻译成人话。

与前面几页的分工
---------------
实时监控页看"有没有东西"（YOLO 框），事件中心看"报了什么"（规则命中）。
这一页看"到底发生了什么"——由本地 Qwen3-VL 把画面读成一句人话，
并给出正常 / 关注 / 报警三档判断。全部离线，不联网。
"""
from __future__ import annotations

import time
from collections import deque
from typing import Dict, List

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QSplitter, QTextBrowser, QVBoxLayout,
                               QWidget)

from .theme import C
from .widgets import StatCard, StatusDot, VideoTile

RISK_STYLE = {
    "normal": ("正常", C["ok"]),
    "attention": ("关注", C["warn"]),
    "alert": ("报警", C["crit"]),
}


class LookOnce(QThread):
    """点「看一眼」时跑一次，避免界面卡住 1~3 秒。"""
    done = Signal(dict)

    def __init__(self, ai, did: int, mode: str = "", parent=None):
        super().__init__(parent)
        self.ai, self.did, self.mode = ai, did, mode

    def run(self):
        try:
            r = self.ai.look_now(self.did, self.mode)
        except Exception as e:
            r = {"ok": False, "err": str(e), "behavior": "", "risk": "normal",
                 "reason": "", "people": 0, "ms": 0}
        self.done.emit(r)


class AiVisionPage(QWidget):
    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._look: LookOnce | None = None
        self._lines = 0
        self._recs: deque = deque(maxlen=200)
        self._last_rec: Dict = {}
        self._probe_cache = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)

        # ---------------- 顶部状态条 ----------------
        bar = QFrame()
        bar.setObjectName("CardT")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(12, 8, 12, 8)
        bh.setSpacing(14)

        self.dot = StatusDot(C["dim"])
        bh.addWidget(self.dot)
        self.lbl_state = QLabel("AI 大脑：未启动")
        self.lbl_state.setStyleSheet(f"color:{C['text']};font-size:13px;font-weight:700;")
        bh.addWidget(self.lbl_state)

        self.lbl_info = QLabel("")
        self.lbl_info.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        bh.addWidget(self.lbl_info)
        bh.addStretch(1)

        self.lbl_mode = QLabel("模式")
        self.lbl_mode.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        bh.addWidget(self.lbl_mode)
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("行为判定", "behavior")
        self.cb_mode.addItem("场景描述", "scene")
        self.cb_mode.addItem("夜间看护", "night")
        self.cb_mode.setFixedWidth(110)
        self.cb_mode.currentIndexChanged.connect(self._on_mode)
        bh.addWidget(self.cb_mode)

        lb2 = QLabel("间隔")
        lb2.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        bh.addWidget(lb2)
        self.cb_gap = QComboBox()
        for text, val in (("2 秒", 2.0), ("3 秒", 3.0), ("5 秒", 5.0), ("8 秒", 8.0)):
            self.cb_gap.addItem(text, val)
        self.cb_gap.setFixedWidth(76)
        self.cb_gap.currentIndexChanged.connect(self._on_gap)
        bh.addWidget(self.cb_gap)

        self.btn_ai = QPushButton("启动 AI")
        self.btn_ai.setObjectName("Ghost")
        self.btn_ai.clicked.connect(self._toggle_ai)
        bh.addWidget(self.btn_ai)
        lay.addWidget(bar)

        # ---------------- 三张指标卡 ----------------
        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.c_seen = StatCard("已看画面", "0", C["accent2"])
        self.c_ms = StatCard("平均耗时", "—", C["ok"])
        self.c_risk = StatCard("重点关注", "0", C["warn"])
        for c in (self.c_seen, self.c_ms, self.c_risk):
            c.setMaximumWidth(210)
            cards.addWidget(c)
        cards.addStretch(1)
        lay.addLayout(cards)

        # ---------------- 主体：左画面 右字幕 ----------------
        sp = QSplitter(Qt.Horizontal)
        sp.setChildrenCollapsible(False)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        lb = QLabel("通道")
        lb.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        row.addWidget(lb)
        self.cb_dev = QComboBox()
        self.cb_dev.setMinimumWidth(180)
        self.cb_dev.currentIndexChanged.connect(self._on_dev)
        row.addWidget(self.cb_dev)
        row.addStretch(1)
        self.btn_look = QPushButton("立即看一眼")
        self.btn_look.clicked.connect(self._look_once)
        row.addWidget(self.btn_look)
        lv.addLayout(row)

        self.tile = VideoTile()
        self.tile.setMinimumHeight(260)
        lv.addWidget(self.tile, 1)

        # 判定结果卡
        self.verdict = QFrame()
        self.verdict.setObjectName("Card")
        self.verdict.setFixedHeight(86)
        vv = QVBoxLayout(self.verdict)
        vv.setContentsMargins(14, 10, 14, 10)
        vv.setSpacing(3)
        h1 = QHBoxLayout()
        h1.setSpacing(8)
        self.v_dot = StatusDot(C["dim"])
        h1.addWidget(self.v_dot)
        self.v_title = QLabel("等待 AI 判定")
        self.v_title.setStyleSheet(f"color:{C['text']};font-size:15px;font-weight:800;")
        h1.addWidget(self.v_title)
        h1.addStretch(1)
        self.v_meta = QLabel("")
        self.v_meta.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        h1.addWidget(self.v_meta)
        vv.addLayout(h1)
        self.v_sub = QLabel("点「立即看一眼」，让本地大模型把这一帧读成人话。")
        self.v_sub.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        self.v_sub.setWordWrap(True)
        vv.addWidget(self.v_sub)
        lv.addWidget(self.verdict)
        sp.addWidget(left)

        # 右：字幕流
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)
        rt = QLabel("值守字幕流")
        rt.setStyleSheet(f"color:{C['sub']};font-size:12px;font-weight:700;")
        rv.addWidget(rt)
        self.log = QTextBrowser()
        self.log.setObjectName("Card")
        self.log.setStyleSheet(
            f"background:{C['panel']};border:1px solid {C['border']};border-radius:8px;"
            f"font-size:12px;padding:6px;")
        self.log.setOpenExternalLinks(False)
        rv.addWidget(self.log, 1)
        rb = QHBoxLayout()
        rb.addStretch(1)
        b_clr = QPushButton("清空")
        b_clr.setObjectName("Ghost")
        b_clr.clicked.connect(self._clear_log)
        rb.addWidget(b_clr)
        rv.addLayout(rb)
        sp.addWidget(right)
        sp.setStretchFactor(0, 3)
        sp.setStretchFactor(1, 2)
        sp.setSizes([560, 380])
        lay.addWidget(sp, 1)

        # 刷新定时器：画面用高频（60ms，与监控页一致，视频才不卡），
        # 状态/字幕用低频（500ms），避免每帧都跑探针和 ai.status()。
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick_status)
        self.timer.start(500)
        self._vid_timer = QTimer(self)
        self._vid_timer.timeout.connect(self._tick_video)
        self._vid_timer.start(60)
        self._reload_dev()
        self._sync_mode_box()
        self._tick_status()

    # ---------------------------------------------------------------- 设备
    def _reload_dev(self) -> None:
        cur = self.cb_dev.currentData()
        self.cb_dev.blockSignals(True)
        self.cb_dev.clear()
        try:
            devs = self.engine.store.devices(only_enabled=True)
        except Exception:
            devs = []
        for d in devs:
            self.cb_dev.addItem(d.get("name") or f"通道{d['id']}", d["id"])
        self.cb_dev.blockSignals(False)
        if cur is not None:
            i = self.cb_dev.findData(cur)
            if i >= 0:
                self.cb_dev.setCurrentIndex(i)
        if self.cb_dev.count() == 0:
            self.cb_dev.addItem("（没有启用的通道）", 0)

    def _cur_dev(self) -> int:
        d = self.cb_dev.currentData()
        return int(d) if d else 0

    def _on_dev(self) -> None:
        self._last_rec = {}
        self.v_title.setText("等待 AI 判定")
        self.v_sub.setText("点「立即看一眼」，让本地大模型把这一帧读成人话。")
        self.v_meta.setText("")
        self.v_dot.set_color(C["dim"])

    def _sync_mode_box(self) -> None:
        ai = getattr(self.engine, "ai", None)
        mode = (ai.mode if ai else "behavior") or "behavior"
        i = self.cb_mode.findData(mode)
        if i >= 0:
            self.cb_mode.blockSignals(True)
            self.cb_mode.setCurrentIndex(i)
            self.cb_mode.blockSignals(False)
        gap = float((self.engine.cfg.get("vlm") or {}).get("interval", 3.0) or 3.0)
        j = self.cb_gap.findData(gap)
        if j < 0:
            j = 1
        self.cb_gap.blockSignals(True)
        self.cb_gap.setCurrentIndex(j)
        self.cb_gap.blockSignals(False)

    def _on_mode(self) -> None:
        ai = getattr(self.engine, "ai", None)
        if ai:
            ai.mode = self.cb_mode.currentData() or "behavior"

    def _on_gap(self) -> None:
        """间隔直接写进配置，下次启动仍然生效。"""
        v = self.cb_gap.currentData() or 3.0
        vc = self.engine.cfg.setdefault("vlm", {})
        vc["interval"] = float(v)
        ai = getattr(self.engine, "ai", None)
        if ai:
            ai.cfg = self.engine.cfg
        try:
            from ..config import save_config
            save_config(self.engine.cfg)
        except Exception:
            pass

    # ---------------------------------------------------------------- 起停
    def _toggle_ai(self) -> None:
        eng = self.engine
        srv = getattr(eng, "vlm_server", None)
        # 后端已经判死（4 条路都试过）时，按钮要能直接把整条链路重启，
        # 而不是先去"停止"一个其实早就没在跑的大脑。
        dead = srv is not None and srv.state == "failed"
        if getattr(eng, "ai", None) and eng.ai.running and not dead:
            eng.stop_ai()
            self.btn_ai.setText("启动 AI")
            return
        if eng.start_ai():
            self.btn_ai.setText("停止 AI")
        else:
            self.btn_ai.setText("启动 AI")
            self._probe_cache = None
            info = self._probe(eng)
            miss = "、".join(info.get("missing") or []) or "未知"
            self.v_sub.setText(f"AI 大脑未就绪，缺少：{miss}。把文件放进 models/vlm 后重试。")
        self._tick()

    def _look_once(self) -> None:
        ai = getattr(self.engine, "ai", None)
        did = self._cur_dev()
        if not ai or not did:
            self.v_title.setText("AI 未上岗或没有通道")
            return
        if ai.brain.server.state != "ready":
            self.v_title.setText("AI 大脑正在加载…")
            self.v_sub.setText("首次启动要读 3GB 权重，通常 20~60 秒。加载完再点。")
            return
        if self._look and self._look.isRunning():
            return
        self.btn_look.setEnabled(False)
        self.v_title.setText("正在看这一帧…")
        self.v_sub.setText("本地推理中，4B 模型单帧约 1~3 秒。")
        self.v_dot.set_color(C["accent"])
        self._look = LookOnce(ai, did, self.cb_mode.currentData() or "", self)
        self._look.done.connect(self._on_look)
        self._look.start()

    def _on_look(self, r: dict) -> None:
        self.btn_look.setEnabled(True)
        if not r.get("ok"):
            self.v_title.setText("这一次没看成")
            self.v_sub.setText(str(r.get("err") or "未知错误"))
            self.v_dot.set_color(C["crit"])
            return
        risk = r.get("risk") or "normal"
        name, color = RISK_STYLE.get(risk, RISK_STYLE["normal"])
        self.v_dot.set_color(color)
        beh = r.get("behavior") or r.get("text") or "（没读出内容）"
        self.v_title.setText(beh)
        self.v_title.setStyleSheet(f"color:{color};font-size:15px;font-weight:800;")
        bits = [f"判定：{name}"]
        if r.get("reason"):
            bits.append(f"依据：{r['reason']}")
        if r.get("people"):
            bits.append(f"画面人数：{r['people']}")
        bits.append(f"耗时 {r.get('ms', 0)} ms")
        self.v_meta.setText("　·　".join(bits))
        sub = str(r.get("detail") or "").strip()
        if not sub:
            raw = str(r.get("text") or "").strip()
            if raw.startswith("{") or raw.startswith("```"):
                raw = ""
            sub = raw[:200] or f"画面内人数 {r.get('people', 0)}"
        self.v_sub.setText(f"{sub}　·　本地推理 {r.get('ms', 0)} ms")
        self._append_log({
            "ts_text": time.strftime("%H:%M:%S"),
            "device_name": self.cb_dev.currentText(),
            "behavior": beh, "risk": risk,
            "reason": r.get("reason", ""), "detail": r.get("detail", ""),
            "people": r.get("people", 0), "ms": r.get("ms", 0),
        })

    # ---------------------------------------------------------------- 刷新
    def _probe(self, eng) -> dict:
        """权重是否齐全：查一次缓存住，别每 280ms 去摸硬盘。"""
        if self._probe_cache is None:
            try:
                self._probe_cache = eng.ai_probe()
            except Exception as e:
                self._probe_cache = {"ready": False, "missing": [str(e)], "size_gb": 0}
        return self._probe_cache

    def _tick(self) -> None:
        """兼容旧调用：状态 + 画面一起刷一次。"""
        self._tick_status()
        self._tick_video()

    def _tick_status(self) -> None:
        eng = self.engine
        ai = getattr(eng, "ai", None)
        srv = getattr(eng, "vlm_server", None)
        st = (srv.state if srv else "stopped")

        if st == "ready":
            self.dot.set_color(C["ok"])
            self.lbl_state.setText("AI 大脑：运行中")
            self.lbl_state.setStyleSheet(f"color:{C['ok']};font-size:13px;font-weight:700;")
        elif st == "starting":
            self.dot.set_color(C["warn"])
            self.lbl_state.setText("AI 大脑：加载中…")
            self.lbl_state.setStyleSheet(f"color:{C['warn']};font-size:13px;font-weight:700;")
        elif st == "failed":
            self.dot.set_color(C["crit"])
            self.lbl_state.setText("AI 大脑：启动失败")
            self.lbl_state.setStyleSheet(f"color:{C['crit']};font-size:13px;font-weight:700;")
        else:
            self.dot.set_color(C["dim"])
            self.lbl_state.setText("AI 大脑：未启动")
            self.lbl_state.setStyleSheet(f"color:{C['sub']};font-size:13px;font-weight:700;")

        info = self._probe(eng)
        if srv is not None:
            if st == "failed" and srv.err:
                self.lbl_info.setText(srv.err[:100])
                self.lbl_info.setStyleSheet(f"color:{C['crit']};font-size:11px;")
            else:
                self.lbl_info.setStyleSheet(f"color:{C['dim']};font-size:11px;")
                self.lbl_info.setText(
                    f"llama.cpp · 127.0.0.1:{srv.port} · {srv.model_path.name}"
                    + (f" · 缺 {len(info.get('missing') or [])} 项" if info.get("missing") else ""))
        if ai:
            s = ai.status()
            self.c_seen.set_value(s.get("calls", 0))
            ms = s.get("last_ms") or 0
            self.c_ms.set_value(f"{ms} ms" if ms else "—")
            self.c_risk.set_value(s.get("alerts", 0))
            if st == "failed":
                self.btn_ai.setText("重试 AI")
            else:
                self.btn_ai.setText("停止 AI" if ai.running else "启动 AI")

    def _tick_video(self) -> None:
        """只刷新视频画面（60ms），状态/字幕交给 _tick_status（500ms）。"""
        did = self._cur_dev()
        if not did:
            return
        stm = self.engine.streams.get(did)
        if stm is not None:
            self.tile.bind(did, stm.name or self.cb_dev.currentText())
            self.tile.feed(stm.frame, stm.get_dets(), stm.status,
                           getattr(stm, "fps", 0) or 0,
                           getattr(stm, "error", "") or "")
        else:
            self.tile.feed(None, [], "idle", 0.0, "该通道未在拉流")

    # ---------------------------------------------------------------- 字幕
    def _fmt(self, rec: dict) -> str:
        risk = rec.get("risk") or "normal"
        name, color = RISK_STYLE.get(risk, RISK_STYLE["normal"])
        beh = (rec.get("behavior") or "").replace("<", "&lt;").replace(">", "&gt;")
        sub = (rec.get("reason") or "").replace("<", "&lt;").replace(">", "&gt;")
        det = (rec.get("detail") or "").replace("<", "&lt;").replace(">", "&gt;")
        head = (f"<span style='color:{C['dim']}'>{rec.get('ts_text', '')}</span> "
                f"<span style='color:{C['sub']}'>{rec.get('device_name', '')}</span> "
                f"<span style='color:{color};font-weight:700'>［{name}］</span> ")
        body = f"<span style='color:{C['text']}'>{beh}</span>"
        tail = ""
        if det:
            tail += f"<br/><span style='color:{C['sub']};font-size:11px'>细节：{det}</span>"
        if sub:
            tail += f"<br/><span style='color:{C['dim']};font-size:11px'>依据：{sub}</span>"
        if rec.get("people"):
            tail += (f"<span style='color:{C['dim']};font-size:11px'>"
                     f"　画面 {rec.get('people')} 人</span>")
        if rec.get("ms"):
            tail += (f"<span style='color:{C['dim']};font-size:11px'>"
                     f"　{rec.get('ms')} ms</span>")
        return (f'<div style="margin-bottom:10px;line-height:165%">'
                f'{head}{body}{tail}</div>')

    def _append_log(self, rec: dict) -> None:
        """最新的排最上面：整表按倒序重排，最多留 200 条。"""
        self._recs.append(rec)
        self._lines += 1
        sb = self.log.verticalScrollBar()
        at_top = sb.value() <= 4          # 用户正在顶部跟读时才自动跟到最新
        html = "".join(self._fmt(r) for r in reversed(self._recs))
        self.log.setHtml(html)
        if at_top:
            sb.setValue(0)
        else:
            sb.setValue(max(0, sb.value() + 40))

    def _clear_log(self) -> None:
        self._recs.clear()
        self.log.clear()
        self._lines = 0

    # ---------------------------------------------------------------- 外部接口
    def on_ai_record(self, rec: dict) -> None:
        """引擎推过来的值守字幕。"""
        if not self.isVisible():
            return
        self._append_log(rec)
        risk = rec.get("risk") or "normal"
        if risk in ("attention", "alert"):
            name, color = RISK_STYLE[risk]
            self.v_dot.set_color(color)
            self.v_title.setText(rec.get("behavior") or "")
            self.v_title.setStyleSheet(f"color:{color};font-size:15px;font-weight:800;")
            self.v_meta.setText(f"判定：{name}　·　{rec.get('device_name', '')}")
            bits = []
            if rec.get("detail"):
                bits.append(str(rec["detail"]))
            if rec.get("reason"):
                bits.append(f"依据：{rec['reason']}")
            bits.append(f"耗时 {rec.get('ms', 0)} ms")
            self.v_sub.setText("　·　".join(bits))

    def reload(self) -> None:
        self._reload_dev()
        self._sync_mode_box()
