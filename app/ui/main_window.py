"""主窗口：导航 + 页面栈 + 全局报警层。"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QPushButton, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from ..config import (APP_NAME, APP_VER, SEVERITY, app_dir, icon_path, res_dir,
                      save_config)
from ..core.engine import Engine
from ..core.httpapi import ApiServer
from ..core.store import Store
from .page_aivision import AiVisionPage
from .page_ask import AskPage
from .page_devices import DevicesPage
from .page_events import EventsPage
from .page_monitor import MonitorPage
from .page_rules import RulesPage
from .page_settings import SettingsPage
from .page_triggerlog import TriggerLogPage
from . import theme
from .theme import C
from .widgets import AlarmBanner, StatusDot, Toast


#: 侧栏导航（顺序即页面顺序，goto 依赖它定位）；第二项是分组小标题
NAV = [("monitor", "实时监控"), ("aivision", "AI 值班员"), ("ask", "智能问答"),
       ("devices", "设备管理"),
       ("rules", "规则策略"), ("events", "事件中心"), ("triggerlog", "触发日志"),
       ("settings", "系统设置")]

#: 分组：在第几个导航项之前插入小标题（"监控" 从第一项开始，不插标题）
NAV_GROUPS = {3: "管理", 7: "系统"}


class MainWindow(QMainWindow):
    sig_event = Signal(dict)
    sig_alert = Signal(dict)
    sig_log = Signal(str, str)
    sig_streams = Signal()
    sig_ai = Signal(dict)

    def __init__(self, cfg: dict, store: Store):
        super().__init__()
        self.cfg = cfg
        self.store = store
        self.setWindowTitle(f"{APP_NAME}  v{APP_VER}")
        try:
            _ico = icon_path("ico")
            if _ico.exists():
                self.setWindowIcon(QIcon(str(_ico)))
        except Exception:
            pass
        scr = QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else None
        if avail:
            w = min(1560, int(avail.width() * 0.94))
            h = min(960, int(avail.height() * 0.92))
        else:
            w, h = 1520, 940
        # 记住上次的窗口大小/位置（换电脑后若超出屏幕则自动回落默认值）
        ui = cfg.get("ui") or {}
        try:
            uw, uh = int(ui.get("w", 0)), int(ui.get("h", 0))
            if avail and 900 <= uw <= avail.width() and 600 <= uh <= avail.height():
                w, h = uw, uh
        except Exception:
            pass
        self.resize(w, h)
        self.setMinimumSize(1120, 700)
        try:
            self.move(max(0, (avail.width() - w) // 2), max(0, (avail.height() - h) // 2))
        except Exception:
            pass
        self.toasts: List[Toast] = []
        self._log_lines: List[str] = []
        self._quitting = False

        self.engine = Engine(cfg, store,
                             on_event=lambda ev: self.sig_event.emit(ev),
                             on_alert=lambda ev: self.sig_alert.emit(ev),
                             on_log=lambda m, lv="info": self.sig_log.emit(m, lv),
                             on_ai=lambda rec: self.sig_ai.emit(rec))
        self.api = ApiServer(self.engine, port=int(cfg.get("http", {}).get("port", 8808)))

        self._build()
        self._wire()
        self.engine.start()
        if cfg.get("http", {}).get("enabled", True):
            self.api.start()
        QTimer.singleShot(600, self.engine.reload_devices)
        self._init_tray()
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)

    # ---------------------------------------------------------------- 托盘
    def _init_tray(self) -> None:
        ico = icon_path("ico")
        if not ico.exists():
            ico = res_dir() / "app" / "resources" / "app.png"
        if not ico.exists():
            ico = app_dir() / "app" / "resources" / "app.png"
        self.tray = QSystemTrayIcon(QIcon(str(ico)), self)
        m = QMenu()
        a_show = m.addAction("显示主界面")
        a_show.triggered.connect(self._show_win)
        a_test = m.addAction("测试报警")
        a_test.triggered.connect(lambda: self.engine.test_alarm())
        a_mute = m.addAction("静音 / 取消静音")
        a_mute.triggered.connect(self._toggle_mute)
        m.addSeparator()
        a_quit = m.addAction("退出程序")
        a_quit.triggered.connect(self._real_quit)
        self.tray.setContextMenu(m)
        self.tray.setToolTip(f"{APP_NAME} v{APP_VER}")
        self.tray.activated.connect(
            lambda r: self._show_win() if r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.show()

    def _show_win(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _toggle_mute(self) -> None:
        self.engine.alarm.muted = not self.engine.alarm.muted
        self.tray.showMessage(APP_NAME, "报警已静音" if self.engine.alarm.muted else "报警已恢复",
                              QSystemTrayIcon.Information, 2000)

    def _real_quit(self) -> None:
        self._quitting = True
        self.close()
    # ---------------------------------------------------------------- UI
    def _build(self):
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # 侧栏
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(202)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(12, 16, 12, 12)
        sv.setSpacing(6)
        brand = QLabel("监控智能化改造")
        brand.setObjectName("Brand")
        brand2 = QLabel(f"Smart Retrofit  v{APP_VER}")
        brand2.setObjectName("BrandSub")
        sv.addWidget(brand)
        sv.addWidget(brand2)
        sv.addSpacing(16)

        self.nav_group = QButtonGroup(self)
        self.pages: Dict[str, QWidget] = {}
        items = NAV
        for i, (key, text) in enumerate(items):
            if i in NAV_GROUPS:
                gl = QLabel(NAV_GROUPS[i])
                gl.setObjectName("NavGroup")
                sv.addWidget(gl)
            b = QPushButton(text)
            b.setObjectName("NavBtn")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(38)
            b.setToolTip(f"{text}　Ctrl+{i + 1}")
            self.nav_group.addButton(b, i)
            sv.addWidget(b)
            if i == 0:
                b.setChecked(True)
            b.clicked.connect(lambda _=False, k=key: self.goto(k))
        sv.addStretch(1)

        # 主题一键切换（Win11 那套"深/浅色"开关，Ctrl+Shift+L 同效）
        self.btn_theme = QPushButton(self._theme_btn_text())
        self.btn_theme.setObjectName("Ghost")
        self.btn_theme.setCursor(Qt.PointingHandCursor)
        self.btn_theme.setToolTip("在浅色 / 深色之间切换（Ctrl+Shift+L）")
        self.btn_theme.clicked.connect(self.toggle_theme)
        sv.addWidget(self.btn_theme)
        sv.addSpacing(6)

        # 侧栏底部状态
        box = QFrame()
        box.setObjectName("CardT")
        bv = QVBoxLayout(box)
        bv.setContentsMargins(10, 8, 10, 8)
        bv.setSpacing(4)
        self.dot_mqtt = StatusDot(C["dim"])
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.dot_mqtt)
        self.lbl_mqtt = QLabel("MQTT 未连接")
        self.lbl_mqtt.setStyleSheet(f"color:{C['sub']};font-size:11px;")
        row.addWidget(self.lbl_mqtt)
        row.addStretch(1)
        bv.addLayout(row)
        self.lbl_api = QLabel("")
        self.lbl_api.setStyleSheet(f"color:{C['dim']};font-size:10px;")
        self.lbl_api.setWordWrap(True)
        bv.addWidget(self.lbl_api)
        sv.addWidget(box)
        lay.addWidget(side)

        # 主区
        main = QWidget()
        mv = QVBoxLayout(main)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(0)

        # 顶栏
        topbar = QFrame()
        topbar.setFixedHeight(44)
        topbar.setStyleSheet(f"background:{C['panel']};border-bottom:1px solid {C['border']};")
        th = QHBoxLayout(topbar)
        th.setContentsMargins(16, 0, 16, 0)
        th.setSpacing(16)
        self.lbl_stat = QLabel("")
        self.lbl_stat.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        th.addWidget(self.lbl_stat)
        th.addStretch(1)
        self.lbl_clock = QLabel("")
        self.lbl_clock.setStyleSheet(f"color:{C['sub']};font-size:12px;")
        th.addWidget(self.lbl_clock)
        mv.addWidget(topbar)

        # 报警横幅
        self.banner = AlarmBanner()
        self.banner.clicked.connect(self._on_banner_click)
        mv.addWidget(self.banner)

        self.stack = QStackedWidget()
        self.pages["monitor"] = MonitorPage(self.engine)
        self.pages["aivision"] = AiVisionPage(self.engine)
        self.pages["ask"] = AskPage(self.engine)
        self.pages["devices"] = DevicesPage(self.engine)
        self.pages["rules"] = RulesPage(self.engine)
        self.pages["events"] = EventsPage(self.engine)
        self.pages["triggerlog"] = TriggerLogPage(self.engine)
        self.pages["settings"] = SettingsPage(self.engine, self.cfg)
        for k, _ in NAV:
            self.stack.addWidget(self.pages[k])
        mv.addWidget(self.stack, 1)
        lay.addWidget(main, 1)

        self.pages["monitor"].requestTest.connect(lambda: self.engine.test_alarm())
        self.pages["monitor"].changed.connect(lambda: self.pages["devices"].reload())
        self.pages["settings"].testAlarm.connect(lambda: self.engine.test_alarm())
        self.pages["devices"].changed.connect(self.sig_streams.emit)
        self.pages["rules"].changed.connect(self.sig_streams.emit)
        self.pages["settings"].saved.connect(self._on_settings_saved)
        self.pages["settings"].themeChanged.connect(self._on_theme_changed)

    def _wire(self):
        self.sig_event.connect(self._on_event)
        self.sig_alert.connect(self._on_alert)
        self.sig_log.connect(self._on_log)
        self.sig_streams.connect(self._on_streams_changed)
        self.sig_ai.connect(self._on_ai)

    def goto(self, key: str) -> None:
        self.stack.setCurrentWidget(self.pages[key])
        idx = [k for k, _ in NAV].index(key)
        self.nav_group.button(idx).setChecked(True)
        page = self.pages[key]
        if hasattr(page, "reload"):
            page.reload()

    # ---------------------------------------------------------------- 主题
    def _theme_btn_text(self) -> str:
        return "☾  切换到深色" if theme.is_dark() else "☀  切换到浅色"

    def toggle_theme(self) -> None:
        self.set_theme("light" if theme.is_dark() else "dark")

    def set_theme(self, scheme: str, accent: Optional[str] = None,
                  save: bool = True) -> None:
        """切换主题并重建界面（内联样式是构造时拼死的，只能重建）。"""
        keep = self._current_key()
        theme.apply(scheme, accent or theme.accent())
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.qss())
        if save:
            ui = dict(self.cfg.get("ui") or {})
            ui["theme"] = scheme
            ui["accent"] = theme.accent()
            self.cfg["ui"] = ui
            try:
                save_config(self.cfg)
            except Exception:
                pass
        self.rebuild_ui(keep)

    def _current_key(self) -> str:
        w = self.stack.currentWidget() if hasattr(self, "stack") else None
        for k, _ in NAV:
            if self.pages.get(k) is w:
                return k
        return "monitor"

    def rebuild_ui(self, keep: str = "monitor") -> None:
        """销毁并重建整个中央区（保留当前页、窗口尺寸与业务对象）。"""
        for t in list(getattr(self, "toasts", []) or []):
            try:
                t.deleteLater()
            except Exception:
                pass
        self.toasts = []
        try:
            self.nav_group.deleteLater()
        except Exception:
            pass
        for pg in (self.pages or {}).values():
            try:
                if hasattr(pg, "stop_loops"):
                    pg.stop_loops()
            except Exception:
                pass
        old = self.takeCentralWidget()
        if old is not None:
            old.setParent(None)
            old.deleteLater()
        self._build()
        self.goto(keep if keep in self.pages else "monitor")
        try:
            self._tick()          # 顶栏是新控件，立刻填一次，别留空
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    # ---------------------------------------------------------------- 事件
    def _on_event(self, ev: dict) -> None:
        self.pages["monitor"].flash_event(ev)
        self._add_toast(ev)
        if self.cfg.get("alarm", {}).get("fullscreen_flash", True) and \
                ev.get("severity") == "critical":
            self.banner.show_event(ev, 8000)
        if self.stack.currentWidget() is self.pages["events"]:
            self.pages["events"].reload()
        if self.stack.currentWidget() is self.pages["triggerlog"]:
            self.pages["triggerlog"].reload()

    def _on_ai(self, rec: dict) -> None:
        """AI 值守字幕：只往 AI 值班员页推，不打扰其它页面。"""
        page = self.pages.get("aivision")
        if page is not None:
            try:
                page.on_ai_record(rec)
            except Exception:
                pass

    def _on_alert(self, ev: dict) -> None:
        self.pages["monitor"].flash_event(ev)

    def _on_banner_click(self, eid: int) -> None:
        self.goto("events")

    def _add_toast(self, ev: dict) -> None:
        t = Toast(ev, self)
        t.clicked.connect(lambda _id: self.goto("events"))
        self.toasts.append(t)
        if len(self.toasts) > 4:
            old = self.toasts.pop(0)
            old.deleteLater()
        self._layout_toasts()
        QTimer.singleShot(9000, lambda: self._drop_toast(t))

    def _drop_toast(self, t: Toast) -> None:
        if t in self.toasts:
            self.toasts.remove(t)
            t.deleteLater()
            self._layout_toasts()

    def _layout_toasts(self) -> None:
        y = self.height() - 24
        for t in reversed(self.toasts):
            t.hide()
            t.setParent(self)
            y -= t.height() + 8
            t.move(self.width() - t.width() - 24, y)
            t.show()
            t.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_toasts()

    def keyPressEvent(self, e):
        # Ctrl+1~8 直跳页面，Ctrl+Shift+L 切深浅色，F1 打开使用手册
        if e.modifiers() & Qt.ControlModifier and Qt.Key_1 <= e.key() <= Qt.Key_8:
            idx = e.key() - Qt.Key_1
            if idx < len(NAV):
                self.goto(NAV[idx][0])
            e.accept()
            return
        if (e.modifiers() & Qt.ControlModifier and e.modifiers() & Qt.ShiftModifier
                and e.key() == Qt.Key_L):
            self.toggle_theme()
            e.accept()
            return
        if e.key() == Qt.Key_F1:
            self._open_manual()
            e.accept()
            return
        if e.key() == Qt.Key_F11:
            self.pages["monitor"].toggle_fullscreen()
            e.accept()
            return
        if e.key() == Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
            self.pages["monitor"].btn_full.setText("全屏")
            e.accept()
            return
        super().keyPressEvent(e)

    def _open_manual(self) -> None:
        """F1：就近找一份使用手册用系统默认程序打开。"""
        for p in (app_dir() / "使用手册.md", app_dir() / "docs" / "使用手册.md",
                  res_dir() / "使用手册.md"):
            try:
                if p.exists():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
                    return
            except Exception:
                pass

    # ---------------------------------------------------------------- 日志
    def _on_log(self, msg: str, level: str = "info") -> None:
        ts = time.strftime("%H:%M:%S")
        self._log_lines.append(f"[{ts}] {msg}")
        if len(self._log_lines) > 500:
            self._log_lines.pop(0)
        self.lbl_stat.setText(msg[:80])

    def _on_streams_changed(self) -> None:
        self.engine.reload_devices()
        self.pages["monitor"].rebuild()

    def _on_settings_saved(self) -> None:
        self.pages["monitor"].rebuild()

    def _on_theme_changed(self, scheme: str, accent: str) -> None:
        """设置页改了主题：延后一拍换肤，避免在信号回调里销毁发信号的控件。"""
        QTimer.singleShot(0, lambda: self.set_theme(scheme, accent, save=True))

    # ---------------------------------------------------------------- 时钟
    def _tick(self) -> None:
        s = self.engine.status()
        self.lbl_clock.setText(time.strftime("%Y-%m-%d %H:%M:%S"))
        self.dot_mqtt.set_color(C["ok"] if s["mqtt"] else (C["warn"] if s["mqtt_error"] else C["dim"]))
        self.lbl_mqtt.setText("MQTT 已连接" if s["mqtt"] else "MQTT 未连接")
        self.lbl_api.setText(f"{s['api']}\n在线 {s['online']}/{s['total']} 路  ·  推送 {s['mqtt_pub']}")
        st = self.store.stats_today()
        self.lbl_stat.setText(
            f"在线设备 {s['online']}/{s['total']}　·　今日事件 {st['total']}"
            f"（紧急 {st['critical']}）　·　待确认 {st['unack']}　·　CPU {s['cpu']:.0f}%")

    # ---------------------------------------------------------------- 收尾
    def closeEvent(self, e):
        if not self._quitting:
            e.ignore()
            self.hide()
            try:
                self.tray.showMessage(APP_NAME, "已最小化到托盘，监控仍在后台运行。\n右键托盘图标可退出。",
                                      QSystemTrayIcon.Information, 3000)
            except Exception:
                pass
            return
        try:
            self.api.stop()
            self.engine.stop()
        except Exception:
            pass
        try:
            ui = dict(self.cfg.get("ui") or {})
            ui.update({"w": self.width(), "h": self.height(),
                       "theme": theme.pref(), "accent": theme.accent()})
            self.cfg["ui"] = ui
            save_config(self.cfg)
        except Exception:
            pass
        try:
            self.tray.hide()
        except Exception:
            pass
        super().closeEvent(e)
