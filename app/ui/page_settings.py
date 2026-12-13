"""系统设置：MQTT / HTTP / AI / 报警 / 存储。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QSizePolicy,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QScrollArea,
                               QSpinBox, QTextEdit, QVBoxLayout, QWidget)

from ..config import (APP_VER, CLASS_ZH, COCO_NAMES, DATA_DIR, app_dir, list_models,
                      resolve_model, save_config, set_store_root, storage_root)
from ..core.detector import PROVIDER_LABEL, available_providers, device_choices, gpu_names
from . import theme
from .theme import C

AI_CLASSES = ["person", "car", "truck", "bus", "motorcycle", "bicycle", "dog", "cat",
              "backpack", "handbag", "suitcase", "knife", "cat"]


class SettingsPage(QWidget):
    saved = Signal()
    testAlarm = Signal()
    #: (scheme, accent)；主窗口收到后立即换肤并重建界面
    themeChanged = Signal(str, str)

    def __init__(self, engine, cfg: dict, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.cfg = cfg
        self._build()
        self.load()

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(10)
        top = QHBoxLayout()
        t = QLabel("系统设置")
        t.setObjectName("PageTitle")
        top.addWidget(t)
        top.addStretch(1)
        b_test = QPushButton("测试报警")
        b_test.setObjectName("Ghost")
        b_test.clicked.connect(self.testAlarm.emit)
        b_save = QPushButton("保存并应用")
        b_save.setObjectName("Primary")
        b_save.clicked.connect(self.save)
        top.addWidget(b_test)
        top.addWidget(b_save)
        outer.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(0, 0, 10, 0)
        grid.setSpacing(12)

        # ---------- 外观与主题（v1.7.7）----------
        g0 = QGroupBox("外观与主题")
        h0 = QHBoxLayout(g0)
        h0.setSpacing(12)
        h0.addWidget(QLabel("主题"))
        self.cmb_theme = QComboBox()
        for key in ("system", "light", "dark"):
            self.cmb_theme.addItem(theme.SCHEMES[key], key)
        self.cmb_theme.setMinimumWidth(120)
        self.cmb_theme.currentIndexChanged.connect(self._pick_theme)
        h0.addWidget(self.cmb_theme)

        h0.addSpacing(14)
        h0.addWidget(QLabel("强调色"))
        self._acc_btns = {}
        for key, (c1, _c2) in theme.ACCENTS.items():
            b = QPushButton()
            b.setFixedSize(26, 26)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(theme.ACCENT_LABEL[key])
            b.clicked.connect(lambda _=False, k=key: self._pick_accent(k))
            self._acc_btns[key] = b
            h0.addWidget(b)
        h0.addSpacing(14)
        tip = QLabel("切主题立刻生效；快捷键 Ctrl+Shift+L，Ctrl+1~8 跳页面，F1 打开手册")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        h0.addWidget(tip, 1)
        grid.addWidget(g0, 0, 0, 1, 2)

        # ---------- MQTT ----------
        g1 = QGroupBox("MQTT 消息服务器")
        f1 = QFormLayout(g1)
        f1.setSpacing(8)
        self.chk_mqtt = QCheckBox("启用 MQTT 推送")
        self.ed_host = QLineEdit()
        self.sp_port = QSpinBox(); self.sp_port.setRange(1, 65535)
        self.ed_user = QLineEdit()
        self.ed_pwd = QLineEdit(); self.ed_pwd.setEchoMode(QLineEdit.Password)
        self.ed_prefix = QLineEdit()
        self.ed_site = QLineEdit()
        self.sp_qos = QSpinBox(); self.sp_qos.setRange(0, 2)
        self.chk_tls = QCheckBox("启用 TLS（8883 端口）")
        row = QHBoxLayout()
        row.addWidget(self.ed_host, 2)
        row.addWidget(QLabel(":"))
        row.addWidget(self.sp_port)
        row.addWidget(self.sp_qos)
        row.addWidget(QLabel("QoS"))
        row.addStretch(1)
        f1.addRow("", self.chk_mqtt)
        self.chk_embedded = QCheckBox("使用内置 MQTT 服务（无需另装 mosquitto/EMQX）")
        self.chk_embedded.setToolTip("勾选后平台在本机启动消息服务，手机端直连本机 IP 即可")
        f1.addRow("", self.chk_embedded)
        f1.addRow("服务器", row)
        f1.addRow("账号/密码", self._pair(self.ed_user, self.ed_pwd))
        f1.addRow("主题前缀", self._pair(self.ed_prefix, self.ed_site, "站点"))
        f1.addRow("", self.chk_tls)
        g1.setMinimumWidth(430)
        grid.addWidget(g1, 1, 0)

        # ---------- 接入信息 ----------
        g2 = QGroupBox("手机端接入信息")
        v2 = QVBoxLayout(g2)
        self.lbl_topic = QTextEdit()
        self.lbl_topic.setReadOnly(True)
        self.lbl_topic.setFixedHeight(148)
        self.lbl_topic.setStyleSheet(f"background:{C['panel2']};border:1px solid {C['border']};"
                                     f"border-radius:6px;font-family:Consolas,monospace;font-size:12px;")
        v2.addWidget(self.lbl_topic)
        self.lbl_qr = QLabel("二维码（APK 内可扫码自动配置）")
        self.lbl_qr.setAlignment(Qt.AlignCenter)
        self.lbl_qr.setMinimumHeight(176)
        self.lbl_qr.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        v2.addWidget(self.lbl_qr)
        g2.setMinimumWidth(360)
        grid.addWidget(g2, 1, 1)

        # ---------- AI ----------
        g3 = QGroupBox("AI 识别模型")
        f3 = QFormLayout(g3)
        f3.setSpacing(8)
        self.ed_model = QLineEdit()
        self.ed_model.setReadOnly(True)
        self.ed_model.setStyleSheet(f"color:{C['sub']};")
        self.cmb_model = QComboBox()
        self.cmb_model.setMinimumWidth(190)
        self.cmb_model.activated.connect(self._on_pick_model)
        self._fill_models()
        b_browse = QPushButton("浏览…")
        b_browse.setObjectName("Ghost")
        b_browse.setFixedWidth(64)
        b_browse.clicked.connect(self._browse_model)
        b_load = QPushButton("重新加载")
        b_load.setObjectName("Ghost")
        b_load.setFixedWidth(78)
        b_load.clicked.connect(self._reload_model)
        row_m = QWidget()
        hm = QHBoxLayout(row_m)
        hm.setContentsMargins(0, 0, 0, 0)
        hm.setSpacing(6)
        hm.addWidget(self.cmb_model, 1)
        hm.addWidget(b_browse)
        hm.addWidget(b_load)
        self.lbl_model_state = QLabel("")
        self.lbl_model_state.setWordWrap(True)
        self.lbl_model_state.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        self.cmb_device = QComboBox()
        self.cmb_device.setMinimumWidth(190)
        for val, text in device_choices():
            self.cmb_device.addItem(text, val)
        self.cmb_device.setToolTip("自动 = 有独显就用独显（DirectML），没有则回退 CPU；\n"
                                   "切换后点「重新加载」立即生效，无需重启程序")
        self.lbl_backend = QLabel("")
        self.lbl_backend.setWordWrap(True)
        self.lbl_backend.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        # 多显卡机器（笔记本核显 + 独显）可以指定用哪块，默认自动挑最快的那块
        self.cmb_gpu = QComboBox()
        self.cmb_gpu.setMinimumWidth(190)
        self.cmb_gpu.setToolTip("默认「自动」会自动挑最快的显卡（笔记本上往往是独显）。\n"
                                "选错会明显变慢，一般不用动。")
        self.cmb_gpu.setVisible(False)
        self.sp_conf = QDoubleSpinBox(); self.sp_conf.setRange(0.05, 0.95); self.sp_conf.setSingleStep(0.05)
        self.sp_iou = QDoubleSpinBox(); self.sp_iou.setRange(0.1, 0.9); self.sp_iou.setSingleStep(0.05)
        self.sp_fps = QSpinBox(); self.sp_fps.setRange(1, 30)
        self.sp_threads = QSpinBox(); self.sp_threads.setRange(1, 64)
        self.sp_imgsz = QComboBox()
        self.sp_imgsz.addItems(["416", "512", "640", "800", "960"])
        self.sp_imgsz.setFixedWidth(80)
        self.sp_imgsz.setToolTip("网络输入尺寸。ONNX 模型导出时尺寸已固定（常见 640），\n"
                                 "这里选了别的值也不会生效，以「状态」里显示的输入为准。\n"
                                 "远处小目标漏检时，请用下面的「高分辨率增强」而不是调大这一项。")
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("置信度"))
        r3.addWidget(self.sp_conf)
        r3.addWidget(QLabel("NMS IoU"))
        r3.addWidget(self.sp_iou)
        r3.addStretch(1)
        r4 = QHBoxLayout()
        r4.addWidget(QLabel("推理帧率"))
        r4.addWidget(self.sp_fps)
        r4.addWidget(QLabel("CPU 线程"))
        r4.addWidget(self.sp_threads)
        r4.addWidget(QLabel("输入尺寸"))
        r4.addWidget(self.sp_imgsz)
        r4.addStretch(1)
        self.cmb_tiling = QComboBox()
        self.cmb_tiling.addItem("自动（按分辨率切块）", "auto")
        self.cmb_tiling.addItem("关闭（整帧）", "off")
        self.cmb_tiling.addItem("2×2 块", "2x2")
        self.cmb_tiling.addItem("3×2 块", "3x2")
        self.cmb_tiling.addItem("3×3 块", "3x3")
        self.cmb_tiling.setMinimumWidth(150)
        self.cmb_tiling.setToolTip(
            "高分辨率画面整帧缩到模型输入尺寸后，远处的小车/行人只剩十几像素，会漏检。\n"
            "自动：画面宽≥1280 时把画面切成若干带重叠的小块分别检测再合并，\n"
            "　　　远处小目标少漏一半以上（1920 宽约切 3×2）。\n"
            "只有显卡后端生效；CPU 推理会自动退回整帧，避免画面卡顿。")
        r5 = QHBoxLayout()
        r5.addWidget(QLabel("高分辨率增强"))
        r5.addWidget(self.cmb_tiling)
        r5.addStretch(1)
        self.cmb_pole = QComboBox()
        self.cmb_pole.addItem("标准（推荐）", "normal")
        self.cmb_pole.addItem("严格（含水泥墩）", "strict")
        self.cmb_pole.addItem("关闭", "off")
        self.cmb_pole.setMinimumWidth(150)
        self.cmb_pole.setToolTip(
            "路口红白隔离柱、道闸立柱常被误识别成「人员」（置信度 30%~50%）。\n"
            "标准：抑制 红白/黄黑条纹柱 + 极端细长条 被当成人的误检；\n"
            "严格：再额外抑制水泥/金属单色隔离墩（画面里立柱很多时用）；\n"
            "关闭：保留全部原始结果。\n"
            "判定只在「细且窄」的框上做，正常行人不受影响；\n"
            "画面边缘只露出一半的人不会被误删。")
        r6 = QHBoxLayout()
        r6.addWidget(QLabel("立柱误检抑制"))
        r6.addWidget(self.cmb_pole)
        r6.addStretch(1)
        f3.addRow("模型", row_m)
        f3.addRow("计算设备", self.cmb_device)
        f3.addRow("显卡", self.cmb_gpu)
        f3.addRow("推理后端", self.lbl_backend)
        f3.addRow("状态", self.lbl_model_state)
        f3.addRow("路径", self.ed_model)
        f3.addRow("", r3)
        f3.addRow("性能", r4)
        f3.addRow("", r5)
        f3.addRow("", r6)
        self.chk_all_cls = QCheckBox("模型支持的全部类别（全局不筛选）")
        self.chk_all_cls.setToolTip("这里是全局开关：决定模型输出哪些类别（类别越少越快）。\n"
                                    "具体某一路只对哪些类别报警，请在「设备管理 → 报警类别」里按路设置。")
        self.chk_all_cls.stateChanged.connect(self._sync_cls_enabled)
        f3.addRow("", self.chk_all_cls)
        self.cls_host = QWidget()
        self.cls_lay = QGridLayout(self.cls_host)
        self.cls_lay.setContentsMargins(0, 0, 0, 0)
        self.cls_boxes = {}
        for i, c in enumerate(["person", "car", "truck", "bus", "motorcycle", "bicycle",
                               "dog", "cat", "backpack", "handbag"]):
            cb = QCheckBox(CLASS_ZH.get(c, c))
            self.cls_boxes[c] = cb
            self.cls_lay.addWidget(cb, i // 5, i % 5)
        for c in range(5):
            self.cls_lay.setColumnStretch(c, 1)
        f3.addRow("识别类别", self.cls_host)
        lbl_cls_tip = QLabel("全局：模型只识别勾选的类别（省算力）。"
                             "按路报警类别：设备管理 → 报警类别 / 监控画面右键。")
        lbl_cls_tip.setWordWrap(True)
        lbl_cls_tip.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        f3.addRow("", lbl_cls_tip)
        g3.setMinimumWidth(440)
        grid.addWidget(g3, 2, 0)

        # ---------- 报警 ----------
        g4 = QGroupBox("声光报警")
        f4 = QFormLayout(g4)
        f4.setSpacing(8)
        self.chk_sound = QCheckBox("本地声音报警（紧急=急促警笛）")
        self.chk_vis = QCheckBox("界面全局闪烁 + 视频格高亮")
        self.chk_full = QCheckBox("紧急事件弹出全屏横幅")
        self.ed_hook = QLineEdit()
        self.ed_hook.setPlaceholderText("可选：http://192.168.1.50/api/alarm  网络声光报警器/继电器接口")
        f4.addRow("", self.chk_sound)
        f4.addRow("", self.chk_vis)
        f4.addRow("", self.chk_full)
        f4.addRow("外部联动", self.ed_hook)
        g4.setMinimumWidth(360)
        grid.addWidget(g4, 2, 1)

        # ---------- 服务与存储 ----------
        g5 = QGroupBox("服务与存储")
        f5 = QFormLayout(g5)
        f5.setSpacing(8)
        self.chk_http = QCheckBox("启用内置 HTTP 接口（手机端取抓图/事件）")
        self.sp_http = QSpinBox(); self.sp_http.setRange(1, 65535)
        self.sp_keep = QSpinBox(); self.sp_keep.setRange(1, 3650); self.sp_keep.setSuffix(" 天")
        self.sp_rec = QSpinBox(); self.sp_rec.setRange(2, 60); self.sp_rec.setSuffix(" 秒")
        row5 = QHBoxLayout()
        row5.addWidget(QLabel("端口"))
        row5.addWidget(self.sp_http)
        row5.addWidget(QLabel("事件保留"))
        row5.addWidget(self.sp_keep)
        row5.addWidget(QLabel("告警录像"))
        row5.addWidget(self.sp_rec)
        row5.addStretch(1)
        f5.addRow("", self.chk_http)
        f5.addRow("", row5)
        g5.setMinimumWidth(430)
        grid.addWidget(g5, 3, 0)

        # ---------- 关于 ----------
        g6 = QGroupBox("关于与自检")
        v6 = QVBoxLayout(g6)
        txt = QLabel(
            f"老旧监控智能化改造平台 v{APP_VER}\n"
            "· 兼容存量 RTSP/ONVIF 模拟与网络摄像机，无需更换硬件\n"
            "· 本地 AI 推理（ONNX，可自行更换模型），不上传任何视频到云端\n"
            "· 事件经 MQTT 按级别/角色分发，手机端实时声光提醒")
        txt.setWordWrap(True)
        txt.setStyleSheet(f"color:{C['sub']};font-size:12px;line-height:1.7;")
        v6.addWidget(txt)

        # 存储位置：配置/数据库/抓图/日志/权重全在这一个总文件夹里，可整体搬走
        self.lbl_store = QLabel(f"存储位置　{storage_root()}")
        self.lbl_store.setWordWrap(True)
        self.lbl_store.setStyleSheet(f"color:{C['text']};font-size:12px;")
        v6.addWidget(self.lbl_store)
        b_store = QPushButton("更改存储位置")
        b_store.setObjectName("Ghost")
        b_store.setToolTip("配置、数据库、抓图、日志、AI 权重都放在这个总文件夹里；改完重启生效")
        b_store.clicked.connect(self._change_store)
        b_env = QPushButton("运行环境自检")
        b_env.setObjectName("Ghost")
        b_env.clicked.connect(self._show_env)
        b_wiz = QPushButton("补齐 AI 组件")
        b_wiz.setObjectName("Ghost")
        b_wiz.setToolTip("重新打开首次运行向导，检查并下载缺失的 AI 权重 / 运行库")
        b_wiz.clicked.connect(self._show_wizard)
        hb6 = QHBoxLayout()
        hb6.addWidget(b_store)
        hb6.addWidget(b_env)
        hb6.addWidget(b_wiz)
        hb6.addStretch(1)
        v6.addLayout(hb6)
        g6.setMinimumWidth(360)
        grid.addWidget(g6, 3, 1)

        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(4, 1)
        for i in range(grid.count()):
            w = grid.itemAt(i).widget()
            if w is not None:
                w.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

    @staticmethod
    def _pair(a, b, label="") -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(a, 1)
        if label:
            h.addWidget(QLabel(label))
        h.addWidget(b, 1)
        return w

    # ---------- 模型 ----------
    def _fill_models(self) -> None:
        self.cmb_model.clear()
        for name, rel, size in list_models():
            self.cmb_model.addItem(f"{name}  ·  {size / 1e6:.1f} MB", rel)
        if self.cmb_model.count() == 0:
            self.cmb_model.addItem("（models 目录暂无模型）", "")

    def _select_model(self, rel: str) -> None:
        i = self.cmb_model.findData(rel)
        if i < 0:
            p = resolve_model(rel)
            self.cmb_model.addItem(f"{p.name}  ·  自定义", rel)
            i = self.cmb_model.count() - 1
        self.cmb_model.setCurrentIndex(i)
        self.ed_model.setText(str(resolve_model(rel)))

    def _on_pick_model(self, index: int) -> None:
        rel = self.cmb_model.itemData(index) or ""
        if rel:
            self.ed_model.setText(str(resolve_model(rel)))

    def _browse_model(self) -> None:
        mdir = app_dir() / "models"
        try:
            mdir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        fn, _ = QFileDialog.getOpenFileName(self, "选择 ONNX 检测模型", str(mdir),
                                            "ONNX 模型 (*.onnx)")
        if not fn:
            return
        src = Path(fn)
        dst = mdir / src.name
        try:
            if src.resolve() != dst.resolve():
                shutil.copyfile(src, dst)   # 拷到程序目录，保证换电脑也能带走
        except Exception as e:
            QMessageBox.warning(self, "复制失败", f"无法复制到程序目录，将直接引用原路径。\n{e}")
            dst = src
        self._fill_models()
        rel = f"models/{dst.name}" if dst.parent == mdir else str(dst)
        self._select_model(rel)

    def _reload_model(self) -> None:
        c = self._collect()
        self.cfg["detect"].update(c["detect"])
        save_config(self.cfg)
        self.engine._model_path = ""          # 强制重载（同路径替换了文件也能刷新）
        try:
            self.engine.apply_config(self.cfg)
        except Exception as e:
            QMessageBox.warning(self, "加载失败", str(e))
            return
        self._refresh_model_state()
        i = self.engine.detector.info() if self.engine.detector else {}
        if i.get("mode") == "yolo":
            QMessageBox.information(
                self, "模型已加载",
                f"{i['name']} 加载成功\n类别数 {i['classes']} · 输入 {i['imgsz']}px\n"
                f"推理后端 {i.get('device_label', 'CPU')}")
        else:
            QMessageBox.warning(self, "模型加载失败",
                                f"已降级为运动检测。\n{str(i.get('err', ''))[:400]}")

    def _sync_cls_enabled(self) -> None:
        on = not self.chk_all_cls.isChecked()
        self.cls_host.setEnabled(on)

    def _fill_gpus(self, cur: int = -1) -> None:
        """列出本机显卡供手动指定；只有一块卡时隐藏这个下拉。"""
        gpus = gpu_names()
        self.cmb_gpu.blockSignals(True)
        self.cmb_gpu.clear()
        self.cmb_gpu.addItem("自动（挑最快的）", -1)
        for i, n in enumerate(gpus):
            self.cmb_gpu.addItem(f"{n}（设备 {i}）", i)
        j = self.cmb_gpu.findData(cur if cur is not None else -1)
        self.cmb_gpu.setCurrentIndex(j if j >= 0 else 0)
        self.cmb_gpu.blockSignals(False)
        self.cmb_gpu.setVisible(len(gpus) > 1)

    def _refresh_model_state(self) -> None:
        det = getattr(self.engine, "detector", None)
        avail = available_providers()
        has_gpu_rt = any(p != "CPUExecutionProvider" for p in avail)
        try:
            gpus = gpu_names()
        except Exception:
            gpus = []
        gpu_txt = ("、".join(gpus) if gpus else "未识别到独立显卡")
        prov_txt = "、".join(PROVIDER_LABEL.get(p, p) for p in avail) or "无"
        if det is None:
            self.lbl_model_state.setText("尚未加载模型")
            self.lbl_backend.setText(f"本机显卡：{gpu_txt}\n可用后端：{prov_txt}")
            return
        i = det.info()
        ms = i.get("bench_ms") or i.get("ms") or 0
        if i.get("mode") == "yolo":
            tg = int(i.get("tiles") or 1)
            self.lbl_model_state.setText(
                f"✔ 运行中：{i['name']}　类别 {i['classes']} · 输入 {i['imgsz']}px"
                + (f" · 推理 {ms:.0f} ms/帧" if ms else "")
                + (f" · 切块 {tg} 块（小目标增强）" if tg > 1 else ""))
            note = i.get("provider_note") or ""
            used = i.get("device_label", "CPU 处理器")
            gname = i.get("gpu_name") or ""
            dev_id = i.get("dml_device", -1)
            used_txt = f"{used}（{gname}）" if gname else used
            if "DmlExecutionProvider" in (i.get("providers") or []) and dev_id >= 0:
                used_txt += f" · 设备号 {dev_id}"
            self.lbl_backend.setText(
                f"本机显卡：{gpu_txt}\n可用后端：{prov_txt}\n"
                f"实际使用：{used_txt}" + (f"（{note}）" if note else "")
                + ("" if has_gpu_rt else "\n提示：当前运行库仅 CPU 推理，如需独显加速请安装 DirectML 版本运行库"))
            warn = (not has_gpu_rt and gpus) or bool(note) or (bool(gpus) and "DirectML" not in used_txt
                                                             and "CUDA" not in used_txt)
            self.lbl_backend.setStyleSheet(
                f"color:{C['warn'] if warn else C['dim']};font-size:11px;")
        else:
            self.lbl_model_state.setText(
                f"⚠ 未加载成功，已降级为运动检测：{str(i.get('err', ''))[:90]}")
            self.lbl_backend.setText(f"本机显卡：{gpu_txt}\n可用后端：{prov_txt}")

    # ---------- 环境自检 ----------
    def _change_store(self) -> None:
        """改总文件夹：配置/数据库/抓图/日志/权重都在里面，可整体拷走。"""
        cur = str(storage_root())
        d = QFileDialog.getExistingDirectory(self, "选择存储位置", cur)
        if not d:
            return
        try:
            if Path(d).resolve() == Path(cur).resolve():
                return
        except Exception:
            pass
        if not set_store_root(d):
            QMessageBox.warning(self, "目录不可写",
                                f"无法在这个位置建文件：\n{d}\n\n换一个目录，或以管理员身份运行。")
            return
        QMessageBox.information(
            self, "已记录",
            f"新的存储位置：\n{d}\n\n"
            "已有数据（数据库、抓图、日志、AI 权重）不会自动搬过去；"
            "要保留就手工把旧文件夹里的内容复制到新位置。\n\n"
            "重启程序后生效。")
        self.lbl_store.setText(f"存储位置　{storage_root()}　（重启后生效）")

    def _show_env(self) -> None:
        from ..core.envcheck import run_checks
        from .dlg_startup_check import StartupCheckDialog
        try:
            res = run_checks(self.cfg, self.engine)
        except Exception as e:
            QMessageBox.warning(self, "自检失败", str(e))
            return
        StartupCheckDialog(self.cfg, res, self).exec()

    def _show_wizard(self) -> None:
        """老用户重跑向导：AI 权重被删、换机器、当时跳过了下载都用得上。"""
        from .dlg_wizard import SetupWizard
        try:
            SetupWizard(self.cfg, self.engine, self).exec()
            save_config(self.cfg)
        except Exception as e:
            QMessageBox.warning(self, "向导启动失败", str(e))

    # ---------- 外观 ----------
    def _pick_theme(self, _idx: int = 0) -> None:
        scheme = self.cmb_theme.currentData() or "dark"
        self.themeChanged.emit(str(scheme), theme.accent())

    def _pick_accent(self, key: str) -> None:
        self._sync_accent_btns(key)
        scheme = self.cmb_theme.currentData() or "dark"
        self.themeChanged.emit(str(scheme), key)

    def _sync_accent_btns(self, cur: Optional[str] = None) -> None:
        cur = cur or theme.accent()
        for k, b in self._acc_btns.items():
            c1 = theme.ACCENTS[k][0]
            ring = C["text"] if k == cur else "transparent"
            w = 3 if k == cur else 2
            b.setStyleSheet(
                f"QPushButton{{background:{c1};border:{w}px solid {ring};border-radius:13px;}}"
                f"QPushButton:hover{{border:2px solid {C['accent']};}}")

    # ---------- 数据 ----------
    def showEvent(self, e):
        super().showEvent(e)
        # 页面构造时引擎可能还没启动，切回来时再刷新一次状态
        try:
            self.refresh_topics()
            self._refresh_model_state()
        except Exception:
            pass

    def load(self):
        c = self.cfg
        ui = c.get("ui") or {}
        idx = self.cmb_theme.findData(str(ui.get("theme", "dark")))
        self.cmb_theme.blockSignals(True)
        self.cmb_theme.setCurrentIndex(idx if idx >= 0 else 2)
        self.cmb_theme.blockSignals(False)
        self._sync_accent_btns(str(ui.get("accent", theme.accent())))
        m = c.get("mqtt", {})
        self.chk_mqtt.setChecked(bool(m.get("enabled", True)))
        self.ed_host.setText(str(m.get("host", "")))
        self.sp_port.setValue(int(m.get("port", 1883)))
        self.ed_user.setText(str(m.get("username", "")))
        self.ed_pwd.setText(str(m.get("password", "")))
        self.ed_prefix.setText(str(m.get("topic_prefix", "camsys")))
        self.ed_site.setText(str(m.get("site", "site01")))
        self.sp_qos.setValue(int(m.get("qos", 1)))
        self.chk_tls.setChecked(bool(m.get("tls", False)))
        self.chk_embedded.setChecked(bool(m.get("embedded", True)))

        d = c.get("detect", {})
        cur = str(d.get("model", "models/yolov8s.onnx"))
        self._select_model(f"models/{resolve_model(cur).name}" if not Path(cur).is_absolute() else cur)
        self.ed_model.setText(str(resolve_model(cur)))
        i = self.cmb_device.findData(str(d.get("device", "auto")))
        self.cmb_device.setCurrentIndex(i if i >= 0 else 0)
        self._fill_gpus(int(d.get("gpu_device", -1) if d.get("gpu_device") is not None else -1))
        self.sp_conf.setValue(float(d.get("conf", 0.35)))
        self.sp_iou.setValue(float(d.get("iou", 0.45)))
        self.sp_fps.setValue(int(d.get("max_fps", 8)))
        self.sp_threads.setValue(int(d.get("threads", 4)))
        sz = str(int(d.get("imgsz", 640)))
        if self.sp_imgsz.findText(sz) < 0:
            self.sp_imgsz.addItem(sz)
        self.sp_imgsz.setCurrentText(sz)
        ti = self.cmb_tiling.findData(str(d.get("tiling", "auto")).lower())
        self.cmb_tiling.setCurrentIndex(ti if ti >= 0 else 0)
        pf = self.cmb_pole.findData(str(d.get("pole_filter", "normal")).lower())
        self.cmb_pole.setCurrentIndex(pf if pf >= 0 else 0)
        en = set(d.get("enabled_classes") or [])
        self.chk_all_cls.setChecked(not en)
        for k, cb in self.cls_boxes.items():
            cb.setChecked(k in en)
        self._sync_cls_enabled()
        self._refresh_model_state()

        a = c.get("alarm", {})
        self.chk_sound.setChecked(bool(a.get("sound", True)))
        self.chk_vis.setChecked(bool(a.get("visual", True)))
        self.chk_full.setChecked(bool(a.get("fullscreen_flash", True)))
        self.ed_hook.setText(str(a.get("webhook", "")))

        h = c.get("http", {})
        self.chk_http.setChecked(bool(h.get("enabled", True)))
        self.sp_http.setValue(int(h.get("port", 8808)))
        self.sp_keep.setValue(int(c.get("storage", {}).get("keep_days", 30)))
        self.sp_rec.setValue(int(c.get("video", {}).get("record_seconds", 8)))
        self.refresh_topics()

    def _collect(self) -> dict:
        c = json.loads(json.dumps(self.cfg))
        c["mqtt"].update({
            "enabled": self.chk_mqtt.isChecked(), "host": self.ed_host.text().strip() or "127.0.0.1",
            "port": self.sp_port.value(), "username": self.ed_user.text().strip(),
            "password": self.ed_pwd.text(), "topic_prefix": self.ed_prefix.text().strip() or "camsys",
            "site": self.ed_site.text().strip() or "site01", "qos": self.sp_qos.value(),
            "tls": self.chk_tls.isChecked(),
            "embedded": self.chk_embedded.isChecked(),
        })
        c["detect"].update({
            "model": self.cmb_model.currentData() or f"models/{resolve_model(self.ed_model.text()).name}",
            "device": self.cmb_device.currentData() or "auto",
            "gpu_device": int(self.cmb_gpu.currentData() if self.cmb_gpu.currentData() is not None else -1),
            "conf": round(self.sp_conf.value(), 3),
            "iou": round(self.sp_iou.value(), 3), "max_fps": self.sp_fps.value(),
            "threads": self.sp_threads.value(),
            "imgsz": int(self.sp_imgsz.currentText() or 640),
            "tiling": self.cmb_tiling.currentData() or "auto",
            "pole_filter": self.cmb_pole.currentData() or "normal",
            "enabled_classes": ([] if self.chk_all_cls.isChecked()
                                else [k for k, cb in self.cls_boxes.items() if cb.isChecked()]),
        })
        c["alarm"].update({
            "sound": self.chk_sound.isChecked(), "visual": self.chk_vis.isChecked(),
            "fullscreen_flash": self.chk_full.isChecked(), "webhook": self.ed_hook.text().strip(),
        })
        c["http"].update({"enabled": self.chk_http.isChecked(), "port": self.sp_http.value()})
        c["storage"]["keep_days"] = self.sp_keep.value()
        c["video"]["record_seconds"] = self.sp_rec.value()
        return c

    def refresh_topics(self):
        m = self.cfg.get("mqtt", {})
        p = (m.get("topic_prefix") or "camsys").strip("/")
        s = (m.get("site") or "site01").strip("/")
        ip = self.engine._local_ip
        port = self.cfg.get("http", {}).get("port", 8808)
        host = "本机内置服务" if m.get("embedded", True) else m.get("host", "127.0.0.1")
        txt = (f"MQTT   {host}:{m.get('port',1883)}   （手机填 {ip}）\n"
               f"接口   http://{ip}:{port}\n"
               f"网页   http://{ip}:{port}/      ← 浏览器打开即网页工作台\n"
               f"广播   {p}/{s}/event/critical\n"
               f"角色   {p}/{s}/event/critical/security\n"
               f"轻量   {p}/{s}/alarm/critical\n"
               f"全量   {p}/{s}/event/all")
        self.lbl_topic.setPlainText(txt)
        # 生成二维码：手机 App「设置 → 扫码配置」扫一下就能填好，不用手输 IP。
        # h 必须是局域网 IP（不是 127.0.0.1），否则手机连的是它自己；
        # a 是完整访问地址，手机端优先按它解析 host/httpPort。
        cfg_str = json.dumps({"h": ip, "p": m.get("port", 1883),
                              "hp": port,
                              "u": m.get("username", ""), "w": m.get("password", ""),
                              "t": m.get("topic_prefix", "camsys"), "s": m.get("site", "site01"),
                              "a": f"http://{ip}:{port}"}, ensure_ascii=False)
        try:
            import qrcode  # type: ignore
            img = qrcode.make(cfg_str)
            from io import BytesIO
            buf = BytesIO()
            img.save(buf, format="PNG")
            pm = QPixmap()
            pm.loadFromData(buf.getvalue())
            self.lbl_qr.setPixmap(pm.scaled(168, 168, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        except Exception:
            self.lbl_qr.setText(f"（未安装 qrcode 库，配置串如下）\n{cfg_str}")

    def save(self):
        cfg = self._collect()
        old_port = int(self.cfg.get("http", {}).get("port", 8808))
        self.cfg.clear()
        self.cfg.update(cfg)
        save_config(self.cfg)
        self.engine.apply_config(self.cfg)
        if int(self.cfg["http"]["port"]) != old_port:
            QMessageBox.information(self, "提示", "HTTP 端口已修改，重启程序后生效。")
        self.refresh_topics()
        self._refresh_model_state()
        self.saved.emit()
        QMessageBox.information(self, "完成", "设置已保存并应用。")
