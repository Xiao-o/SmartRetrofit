"""实时监控页：可切换 1/4/9/16 分屏的视频墙。

布局状态机
- `_cols`     当前分屏列数（1/2/3/4）
- `_focus`    单画面时锁定的设备；退出单画面后仍然记得
- `_page`     多设备分页页码（设备数 > 格子数时出现翻页）
- `_sig`      当前渲染签名，只有签名变化才重建控件，避免每帧重建导致的"切换不放大/闪烁"
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QMenu, QMessageBox, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from .theme import C
from .widgets import VideoTile

# 分屏规格：列数 -> (下拉框文案, 格子最小宽, 格子最小高)
LAYOUTS = [(1, "单画面", (420, 236)),
           (2, "2×2 四分屏", (240, 150)),
           (3, "3×3 九分屏", (150, 96)),
           (4, "4×4 十六分屏", (108, 70))]
_GRID_MAX = 4  # 预置 stretch 的列/行上限


class MonitorPage(QWidget):
    requestTest = Signal()
    changed = Signal()

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.tiles: Dict[int, VideoTile] = {}
        self._cols = 2
        self._focus = 0
        self._page = 0
        self._prev_cols = 2
        self._sig = None
        self._grid: Optional[QGridLayout] = None
        # 标定线是否常显（默认不显——路口画面里满屏虚线很碍事，标定完自动显示 20 秒）
        ui = (engine.cfg.get("ui") or {}) if getattr(engine, "cfg", None) else {}
        self._show_lines = bool(ui.get("show_speed_lines", False))
        self._lines_until = 0.0
        # 单画面自动轮换通道
        self._rotate = bool(ui.get("rotate", False))
        self._rotate_sec = max(3, int(ui.get("rotate_sec", 12) or 12))
        self._rotate_at = 0.0
        # 防火墙状态由一个后台线程刷（netsh 偶尔要几百毫秒到几秒，
        # 放在界面线程里会把视频墙卡住），这里只读缓存结果
        self._fw_txt = ""
        self._fw_started = False
        self._fw_stop = False          # 换主题会重建页面，旧页要先让后台线程退出
        self._build()
        # 单画面用 ← → 切通道（画面控件拿不到焦点，用应用级快捷键兜住）
        for _key, _d in ((Qt.Key_Left, -1), (Qt.Key_Right, 1)):
            _sc = QShortcut(QKeySequence(_key), self)
            _sc.setContext(Qt.ApplicationShortcut)
            _sc.activated.connect(lambda dd=_d: self._cycle_focus_global(dd))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(60)

    # ---------------------------------------------------------------- UI
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 8)
        root.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        title = QLabel("实时监控")
        title.setObjectName("PageTitle")
        bar.addWidget(title)
        self.lbl_sum = QLabel("")
        self.lbl_sum.setObjectName("PageDesc")
        bar.addWidget(self.lbl_sum)
        bar.addStretch(1)

        # 翻页（设备数超过格子数时才显示）
        self.btn_prev = QPushButton("◀")
        self.btn_prev.setObjectName("Ghost")
        self.btn_prev.setFixedWidth(30)
        self.btn_prev.setToolTip("上一页")
        self.btn_prev.clicked.connect(lambda: self._turn_page(-1))
        self.lbl_page = QLabel("1/1")
        self.lbl_page.setStyleSheet(f"color:{C['sub']}; font-size:12px;")
        self.lbl_page.setAlignment(Qt.AlignCenter)
        self.lbl_page.setFixedWidth(38)
        self.btn_next = QPushButton("▶")
        self.btn_next.setObjectName("Ghost")
        self.btn_next.setFixedWidth(30)
        self.btn_next.setToolTip("下一页")
        self.btn_next.clicked.connect(lambda: self._turn_page(1))
        for w in (self.btn_prev, self.lbl_page, self.btn_next):
            bar.addWidget(w)

        self.cmb_layout = QComboBox()
        for _, text, _ in LAYOUTS:
            self.cmb_layout.addItem(text)
        self.cmb_layout.setCurrentIndex(1)
        self.cmb_layout.setFixedWidth(132)
        self.cmb_layout.currentIndexChanged.connect(self._on_layout_changed)
        bar.addWidget(self.cmb_layout)

        self.btn_full = QPushButton("全屏")
        self.btn_full.setObjectName("Ghost")
        self.btn_full.setToolTip("全屏显示（F11 切换，Esc 退出）")
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        bar.addWidget(self.btn_full)

        btn_test = QPushButton("测试报警")
        btn_test.setObjectName("Alarm")
        btn_test.clicked.connect(self.requestTest.emit)
        bar.addWidget(btn_test)
        root.addLayout(bar)

        self.grid_host = QFrame()
        self.grid_host.setObjectName("Card")
        self.grid_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        gl = QVBoxLayout(self.grid_host)
        gl.setContentsMargins(8, 8, 8, 8)
        gl.setSpacing(0)
        self.grid = QGridLayout()
        self.grid.setSpacing(8)
        self.grid.setContentsMargins(0, 0, 0, 0)
        gl.addLayout(self.grid)
        root.addWidget(self.grid_host, 1)

        foot = QHBoxLayout()
        self.lbl_foot = QLabel("")
        self.lbl_foot.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        foot.addWidget(self.lbl_foot)
        foot.addStretch(1)
        self.lbl_legend = QLabel("双击放大 / 还原　·　右键改名、设置本路报警类别　·　滚轮切换页码")
        self.lbl_legend.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        foot.addWidget(self.lbl_legend)
        root.addLayout(foot)

    # ---------------------------------------------------------------- 布局计算
    def _device_order(self) -> List[int]:
        streams = self.engine.streams
        order = [d["id"] for d in (getattr(self.engine, "devices", None) or [])
                 if d["id"] in streams]
        order += [i for i in sorted(streams.keys()) if i not in order]
        return order

    def _resolve(self):
        """返回 (全部设备顺序, 当前应显示的设备列表)。"""
        order = self._device_order()
        if not order:
            return order, []
        if self._cols == 1:
            if self._focus not in order:
                self._focus = order[0]
            return order, [self._focus]
        slots = self._cols * self._cols
        pages = max(1, (len(order) + slots - 1) // slots)
        self._page = max(0, min(self._page, pages - 1))
        start = self._page * slots
        return order, order[start:start + slots]

    def _pages(self) -> int:
        order = self._device_order()
        if self._cols <= 1 or not order:
            return 1
        slots = self._cols * self._cols
        return max(1, (len(order) + slots - 1) // slots)

    # ---------------------------------------------------------------- 构建
    def rebuild(self, force: bool = False) -> None:
        order, visible = self._resolve()
        sig = (tuple(order), tuple(visible), self._cols)
        if not force and sig == self._sig:
            self._sync_pager()
            return
        self._sig = sig

        # 清空旧控件（同时清掉旧的 stretch，否则从 2×2 回单画面时格子只占半屏）
        for i in reversed(range(self.grid.count())):
            item = self.grid.takeAt(i)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for c in range(_GRID_MAX + 1):
            self.grid.setColumnStretch(c, 0)
            self.grid.setRowStretch(c, 0)
        self.tiles.clear()

        if not order:
            empty = QLabel("尚未添加任何监控设备\n请前往「设备管理」扫描局域网或手动添加")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
            self.grid.addWidget(empty, 0, 0)
            self.grid.setRowStretch(0, 1)
            self.grid.setColumnStretch(0, 1)
            self._sync_pager()
            return

        mw, mh = {c: (w, h) for c, _, (w, h) in LAYOUTS}[self._cols]
        cols = self._cols
        slots = cols * cols
        for idx in range(slots):
            if idx < len(visible):
                did = visible[idx]
                st = self.engine.streams.get(did)
                tile = VideoTile()
                tile.setMinimumSize(mw, mh)
                tile.bind(did, st.name if st else f"通道 {did}")
                tile.doubleClicked.connect(self._zoom)
                tile.wheeled.connect(self._on_tile_wheel)
                tile.setContextMenuPolicy(Qt.CustomContextMenu)
                tile.customContextMenuRequested.connect(
                    lambda _pos, _id=did: self._tile_menu(_id))
                self.tiles[did] = tile
                self.grid.addWidget(tile, idx // cols, idx % cols)
            else:
                ph = QFrame()
                ph.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
                ph.setMinimumSize(mw, mh)
                ph.setStyleSheet(
                    f"background:{C['video_bg']}; border:1px dashed {C['border']}; border-radius:10px;")
                lab = QLabel("空闲通道", ph)
                lab.setAlignment(Qt.AlignCenter)
                lab.setStyleSheet(
                    f"color:{C['dim']}; font-size:12px; background:transparent; border:none;")
                lay = QVBoxLayout(ph)
                lay.setContentsMargins(0, 0, 0, 0)
                lay.addWidget(lab)
                self.grid.addWidget(ph, idx // cols, idx % cols)
        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
            self.grid.setRowStretch(c, 1)
        self._sync_pager()

    def _sync_pager(self) -> None:
        pages = self._pages()
        show = pages > 1 and self._cols > 1
        for w in (self.btn_prev, self.btn_next, self.lbl_page):
            w.setVisible(show)
        self.lbl_page.setText(f"{self._page + 1}/{pages}")
        self.btn_prev.setEnabled(self._page > 0)
        self.btn_next.setEnabled(self._page < pages - 1)
        # 单画面提示怎么换通道（原来只有双击放大，没有切换入口）
        if self._cols == 1:
            self.lbl_legend.setText(
                "滚轮 或 ← → 切换通道　·　双击还原分屏　·　右键改名、设置本路报警类别")
        else:
            self.lbl_legend.setText(
                "双击放大 / 还原　·　右键改名、设置本路报警类别　·　滚轮切换页码")

    # ---------------------------------------------------------------- 交互
    def _on_layout_changed(self, index: int) -> None:
        cols = LAYOUTS[max(0, min(index, len(LAYOUTS) - 1))][0]
        if cols != 1:
            self._prev_cols = cols
        self._cols = cols
        if cols != 1:
            # 切换分屏时把当前单画面设备所在页定位出来，用户视线不跳
            self._page = 0
            order = self._device_order()
            slots = cols * cols
            if self._focus in order and slots:
                self._page = order.index(self._focus) // slots
        self.rebuild(force=True)

    def _turn_page(self, delta: int) -> None:
        pages = self._pages()
        new = max(0, min(self._page + delta, pages - 1))
        if new != self._page:
            self._page = new
            self.rebuild(force=True)

    def _zoom(self, did: int) -> None:
        """双击：分屏 -> 单画面放大；单画面 -> 还原分屏。"""
        if self._cols == 1:
            self._cols = self._prev_cols if self._prev_cols > 1 else 2
            self.cmb_layout.blockSignals(True)
            self.cmb_layout.setCurrentIndex(LAYOUTS.index(
                next(x for x in LAYOUTS if x[0] == self._cols)))
            self.cmb_layout.blockSignals(False)
        else:
            self._focus = did
            self._prev_cols = self._cols
            self._cols = 1
            self.cmb_layout.blockSignals(True)
            self.cmb_layout.setCurrentIndex(0)
            self.cmb_layout.blockSignals(False)
        self.rebuild(force=True)

    def _save_ui_pref(self, key: str, val) -> None:
        try:
            from ..config import save_config
            ui = dict(self.engine.cfg.get("ui") or {})
            ui[key] = val
            self.engine.cfg["ui"] = ui
            save_config(self.engine.cfg)
        except Exception:
            pass

    def _on_tile_wheel(self, delta: int) -> None:
        """画面上的滚轮：单画面＝切上一路/下一路；分屏＝翻页。"""
        if self._cols == 1:
            self._cycle_focus(delta)
        elif self._pages() > 1:
            self._turn_page(delta)

    def _cycle_focus_global(self, delta: int) -> None:
        """应用级 ←/→ 快捷键：只在本页可见且处于单画面时生效。"""
        if self.isVisible() and self._cols == 1:
            self._cycle_focus(delta)

    def _cycle_focus(self, delta: int) -> None:
        """单画面切换通道：只换绑定，不重建控件，画面不会闪。"""
        order = self._device_order()
        if len(order) < 2:
            return
        try:
            i = order.index(self._focus)
        except ValueError:
            i = 0
        new = order[(i + delta) % len(order)]
        if new == self._focus:
            return
        old = self._focus
        self._focus = new
        tile = self.tiles.pop(old, None)
        if tile is not None:
            st = self.engine.streams.get(new)
            tile.bind(new, st.name if st else f"通道 {new}")
            tile.feed(None, [], "connecting", 0.0)
            self.tiles[new] = tile
            self._sig = (tuple(order), (new,), self._cols)
            self._sync_pager()
            return
        self.rebuild(force=True)

    # ---------------------------------------------------------------- 右键菜单
    def _tile_menu(self, did: int) -> None:
        """画面右键：改名 / 编辑配置 / 放大还原。现场改通道名不用再进设备页。"""
        st = self.engine.streams.get(did)
        cur = st.name if st else f"通道 {did}"
        menu = QMenu(self)
        a_zoom = menu.addAction("还原分屏" if self._cols == 1 else "放大此画面")
        menu.addSeparator()
        a_rename = menu.addAction("重命名此通道…")
        a_cls = menu.addAction("设置本路报警类别…")
        a_speed = menu.addAction("测速标定（画两条线）…")
        a_edit = menu.addAction("编辑设备配置…")
        a_copy = menu.addAction("复制通道名称")
        menu.addSeparator()
        a_lines = menu.addAction("显示测速标定线")
        a_lines.setCheckable(True)
        a_lines.setChecked(bool(self._show_lines))
        m_rot = menu.addMenu("单画面自动轮换通道")
        a_rot = m_rot.addAction("启用轮换")
        a_rot.setCheckable(True)
        a_rot.setChecked(bool(self._rotate))
        m_rot.addSeparator()
        rot_acts = []
        for sec in (5, 10, 15, 30, 60):
            aa = m_rot.addAction(f"每 {sec} 秒")
            aa.setCheckable(True)
            aa.setChecked(int(self._rotate_sec) == sec)
            aa.setData(sec)
            rot_acts.append(aa)
        act = menu.exec(QCursor.pos())
        if act is None:
            return
        if act == a_zoom:
            self._zoom(did)
        elif act == a_rename:
            self.rename_device(did)
        elif act == a_cls:
            self.set_alarm_classes(did)
        elif act == a_speed:
            self.calibrate_speed(did)
        elif act == a_edit:
            self.edit_device(did)
        elif act == a_lines:
            self._show_lines = bool(a_lines.isChecked())
            if not self._show_lines:
                self._lines_until = 0.0
            self._save_ui_pref("show_speed_lines", self._show_lines)
            self.rebuild(force=True)
        elif act == a_rot:
            self._rotate = bool(a_rot.isChecked())
            self._rotate_at = time.time()
            self._save_ui_pref("rotate", self._rotate)
        elif act in rot_acts:
            self._rotate_sec = int(act.data())
            self._rotate = True
            self._rotate_at = time.time()
            self._save_ui_pref("rotate_sec", self._rotate_sec)
            self._save_ui_pref("rotate", True)
        elif act == a_copy:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(cur)

    def calibrate_speed(self, did: int) -> None:
        """在实时画面上给这一路标定测速线（改完立即生效）。"""
        from .dlg_speed import SpeedCalibDialog
        dev = next((d for d in (self.engine.devices or []) if d["id"] == did), None)
        if dev is None:
            return
        st = self.engine.streams.get(did)
        frame = st.snapshot() if st is not None else None
        calib = dict(dev.get("speed_calib") or {})
        dlg = SpeedCalibDialog(frame, calib, dev.get("name") or f"通道 {did}", self)
        if dlg.exec() == QDialog.Accepted:
            v = dlg.values()
            v["on"] = 1
            self.engine.store.update_device(did, {"speed_calib": v})
            self.engine.reload_devices()
            self._lines_until = time.time() + 20.0    # 标定完先把线亮 20 秒，方便核对位置
            self.engine._log(f"{dev.get('name')} 测速已标定：{v['meters']:.0f} 米基线"
                             + (f"，限速 {v['limit']} km/h" if v.get("limit") else ""), "ok")
            self.rebuild(force=True)
            self.changed.emit()

    def set_alarm_classes(self, did: int) -> None:
        """在现场画面上直接给这一路指定"哪些类别才报警"。"""
        from .page_devices import edit_alarm_classes
        if edit_alarm_classes(self.engine, did, self):
            self.rebuild(force=True)
            self.changed.emit()

    def rename_device(self, did: int) -> None:
        st = self.engine.streams.get(did)
        cur = st.name if st else f"通道 {did}"
        name, ok = QInputDialog.getText(self, "重命名通道", "监控名称（可中文）：", text=cur)
        if not ok:
            return
        name = (name or "").strip()
        if not name or name == cur:
            return
        self.engine.store.update_device(did, {"name": name})
        self.engine.reload_devices()
        self.rebuild(force=True)
        self.changed.emit()

    def edit_device(self, did: int) -> None:
        dev = self.engine.store.device(did)
        if not dev:
            return
        from .page_devices import DeviceDialog
        dlg = DeviceDialog(dev, engine=self.engine, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.engine.store.update_device(did, dlg.data)
            self.engine.reload_devices()
            self.rebuild(force=True)
            self.changed.emit()

    def toggle_fullscreen(self) -> None:
        w = self.window()
        if w.isFullScreen():
            w.showNormal()
            self.btn_full.setText("全屏")
        else:
            w.showFullScreen()
            self.btn_full.setText("退出全屏")

    def wheelEvent(self, e) -> None:
        if self._cols == 1:
            self._cycle_focus(-1 if e.angleDelta().y() > 0 else 1)
            e.accept()
            return
        if self._pages() > 1 and self._cols > 1:
            self._turn_page(-1 if e.angleDelta().y() > 0 else 1)
            e.accept()
            return
        super().wheelEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape and self.window().isFullScreen():
            self.window().showNormal()
            self.btn_full.setText("全屏")
            e.accept()
            return
        if self._cols == 1 and e.key() in (Qt.Key_Left, Qt.Key_Right):
            self._cycle_focus(-1 if e.key() == Qt.Key_Left else 1)
            e.accept()
            return
        super().keyPressEvent(e)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.rebuild(force=True)
        if not self._timer.isActive():
            self._timer.start(60)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._timer.stop()  # 不在前台时停掉刷新，省 CPU

    # ---------------------------------------------------------------- 刷新
    def refresh(self) -> None:
        streams = self.engine.streams
        self.rebuild()
        for did, tile in list(self.tiles.items()):
            st = streams.get(did)
            if not st:
                continue
            dev = next((d for d in (self.engine.devices or []) if d["id"] == did), None)
            try:
                tile.set_alarm_classes(self.engine.alarm_classes_of(dev))
            except Exception:
                pass
            try:                       # 标定线：常显开关，或标定后 20 秒内自动显示
                import time as _t
                show = self._show_lines or _t.time() < getattr(self, "_lines_until", 0.0)
                cs = [c for c in self.engine.calibs_of(dev) if c.valid]
                if show and cs:
                    tile.set_speed_groups([(c.y1, c.y2, c.axis, c.name) for c in cs])
                else:
                    tile.set_speed_groups([])
            except Exception:
                pass
            arr = st.frame
            if arr is None:
                tile.feed(None, [], st.status, st.fps, st.error)
            else:
                tile.feed(arr, st.get_dets(), st.status, st.fps, st.error)
        # 单画面自动轮换（多路时才需要，一路转也没意义）
        try:
            import time as _t
            if self._rotate and self._cols == 1 and len(self._device_order()) > 1:
                now = _t.time()
                if now - self._rotate_at >= self._rotate_sec:
                    self._rotate_at = now
                    self._cycle_focus(1)
        except Exception:
            pass
        s = self.engine.status()
        self.lbl_sum.setText(f"　在线 {s['online']}/{s['total']} 路　·　"
                             f"AI 推理 {s['infer']} 次　·　CPU {s['cpu']:.0f}%")
        det = getattr(self.engine, "detector", None)
        name = ""
        backend = ""
        if det is not None:
            name = getattr(det, "model_name", "") or ""
            try:
                i = det.info()
                backend = i.get("device_label", "")
                # 用启动时实测的"纯推理"耗时，不用滑动平均——后者会跟帧率混在一起，
                # 8fps 节流时会显示出 80ms，让人误以为显卡很慢。
                ms = i.get("bench_ms") or 0.0
                if ms:
                    backend += f" {ms:.0f}ms/帧"
            except Exception:
                backend = ""
        self.lbl_foot.setText(
            f"模型 {name or '未加载'}" + (f"（{backend}）" if backend else "")
            + f"　|　服务 {s['api']}　|　"
            f"MQTT {'已连接' if s['mqtt'] else '未连接'}　|　已推送 {s['mqtt_pub']} 条"
            + self._fw_tip())

    def _fw_tip(self) -> str:
        """防火墙没放行时，手机端会一直超时，值得在底栏直接点出来。

        实际扫描放在后台线程里，界面只拿上一次的结果，绝不阻塞视频墙。
        """
        if not self._fw_started:
            self._fw_started = True
            import threading
            threading.Thread(target=self._fw_loop, daemon=True).start()
        return self._fw_txt

    def stop_loops(self) -> None:
        """页面被销毁前调用：让防火墙探测线程退出，避免重建后线程叠加。"""
        self._fw_stop = True

    def _fw_loop(self) -> None:
        import time
        while not self._fw_stop:
            txt = ""
            try:
                from ..core.envcheck import firewall_ready
                mq = self.engine.cfg.get("mqtt", {}) or {}
                hp = self.engine.cfg.get("http", {}) or {}
                need = (int(mq.get("port") or 1883), int(hp.get("port") or 8808))
                blocked = firewall_ready(need)
                if blocked:
                    txt = (f"　|　<span style='color:#E0A030'>⚠ 防火墙未放行 "
                           f"{'/'.join(str(p) for p in blocked)}，手机端连不上 → "
                           f"系统设置 → 运行环境自检 → 一键放行</span>")
            except Exception:
                txt = ""
            self._fw_txt = txt
            time.sleep(30)

    def flash_event(self, ev: dict) -> None:
        did = ev.get("device_id")
        if did in self.tiles:
            self.tiles[did].flash(ev.get("severity", "critical"), 4000)
