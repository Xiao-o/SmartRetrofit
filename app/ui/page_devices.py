"""设备管理页：扫描 / 手动添加 / 测试 / 批量导入。"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

import cv2
from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
                               QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
                               QTextEdit, QVBoxLayout, QWidget)

from ..config import CLASS_ZH, COCO_NAMES
from ..core import onvif as onvif_mod
from ..core import scanner
from ..core.capture import (KIND_DEMO, KIND_FILE, KIND_NET, KIND_USB, list_cameras,
                            open_capture, parse_source)
from .theme import C
from .tablex import TableX
from .widgets import bgr_to_qimage

RTSP_TEMPLATES = {
    "海康威视": "rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/101",
    "大华": "rtsp://{u}:{p}@{ip}:{port}/cam/realmonitor?channel=1&subtype=0",
    "宇视": "rtsp://{u}:{p}@{ip}:{port}/media/video1",
    "雄迈/通用": "rtsp://{u}:{p}@{ip}:{port}/user={u}_password={p}_channel=1_stream=0.sdp",
    "TP-LINK": "rtsp://{u}:{p}@{ip}:{port}/stream1",
    "通用": "rtsp://{u}:{p}@{ip}:{port}/Streaming/Channels/101",
}

#: 现场最常用、排在前面的类别
COMMON_CLASSES = ["person", "car", "truck", "bus", "motorcycle", "bicycle",
                  "dog", "cat", "backpack", "handbag", "suitcase", "knife"]


def model_class_names(engine=None) -> List[str]:
    """当前模型能识别的类别（拿不到就用 COCO 80 类兜底）。"""
    try:
        det = getattr(engine, "detector", None)
        names = list(getattr(det, "names", []) or []) if det is not None else []
        if names:
            return names
    except Exception:
        pass
    return list(COCO_NAMES)


def _sorted_names(names: List[str]) -> List[str]:
    """常用类别在前，其余保持模型顺序。"""
    seen, out = set(), []
    for c in COMMON_CLASSES:
        if c in names and c not in seen:
            out.append(c)
            seen.add(c)
    for c in names:
        if c not in seen:
            out.append(c)
            seen.add(c)
    return out


class AlarmClassPicker(QWidget):
    """单路视频流的"可触发报警类别"选择器。

    不勾选任何类别（或勾选"不限"）= 该路所有识别到的类别都能触发报警，
    与改造前的行为一致；勾选后只有这些类别会进入规则判定。
    """

    def __init__(self, names: Optional[List[str]] = None, values: Optional[list] = None,
                 parent=None):
        super().__init__(parent)
        self._names = _sorted_names(list(names or COCO_NAMES))
        cur = [str(v) for v in (values or [])]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.chk_all = QCheckBox("不限（本路识别到的任意类别都可触发报警）")
        self.chk_all.setChecked(not cur)
        self.chk_all.stateChanged.connect(self._sync)
        lay.addWidget(self.chk_all)

        self.lst = QListWidget()
        self.lst.setFixedHeight(132)
        for c in self._names:
            it = QListWidgetItem(f"{CLASS_ZH.get(c, c)}  ({c})")
            it.setData(Qt.UserRole, c)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if c in cur else Qt.Unchecked)
            self.lst.addItem(it)
        lay.addWidget(self.lst)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.b_none = QPushButton("全不选")
        self.b_none.setObjectName("Ghost")
        self.b_none.clicked.connect(lambda: self._check_all([]))
        self.b_common = QPushButton("常用目标")
        self.b_common.setObjectName("Ghost")
        self.b_common.setToolTip("人员、车辆、动物、随身物品")
        self.b_common.clicked.connect(lambda: self._check_all(COMMON_CLASSES))
        self.b_all = QPushButton("全选")
        self.b_all.setObjectName("Ghost")
        self.b_all.clicked.connect(lambda: self._check_all(self._names))
        bar.addWidget(self.b_none)
        bar.addWidget(self.b_common)
        bar.addWidget(self.b_all)
        bar.addStretch(1)
        lay.addLayout(bar)
        self._sync()

    def _check_all(self, keys):
        """勾选指定类别；空列表表示回到"不限"。"""
        s = set(keys or [])
        self.chk_all.setChecked(not s)
        for i in range(self.lst.count()):
            it = self.lst.item(i)
            it.setCheckState(Qt.Checked if it.data(Qt.UserRole) in s else Qt.Unchecked)
        self._sync()

    def _sync(self):
        free = self.chk_all.isChecked()
        self.lst.setEnabled(not free)
        for b in (self.b_none, self.b_common, self.b_all):
            b.setEnabled(not free)

    def values(self) -> List[str]:
        if self.chk_all.isChecked():
            return []
        return [self.lst.item(i).data(Qt.UserRole) for i in range(self.lst.count())
                if self.lst.item(i).checkState() == Qt.Checked]


def alarm_classes_text(classes: Optional[list]) -> str:
    """表格/提示里的一行文字。"""
    if not classes:
        return "全部类别"
    return "、".join(CLASS_ZH.get(c, c) for c in classes)


class AlarmClassDialog(QDialog):
    """从监控画面右键快速设置本通道报警类别。"""

    def __init__(self, names=None, values=None, channel_name: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置报警触发类别")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)
        t = QLabel(f"通道：{channel_name}" if channel_name else "报警触发类别")
        t.setStyleSheet(f"color:{C['text']};font-size:13px;font-weight:600;")
        lay.addWidget(t)
        tip = QLabel("该通道只有被勾选的类别才会进入规则判定并报警；"
                     "画面上的识别框仍会显示全部类别。")
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{C['sub']};font-size:11px;")
        lay.addWidget(tip)
        self.picker = AlarmClassPicker(names, values, self)
        lay.addWidget(self.picker)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存")
        bb.button(QDialogButtonBox.Ok).setObjectName("Primary")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> List[str]:
        return self.picker.values()


def edit_alarm_classes(engine, did: int, parent=None) -> bool:
    """弹出类别选择框并保存；返回是否保存成功。"""
    dev = engine.store.device(did)
    if not dev:
        return False
    dlg = AlarmClassDialog(model_class_names(engine), dev.get("alarm_classes") or [],
                           dev.get("name") or "", parent)
    if dlg.exec() != QDialog.Accepted:
        return False
    engine.set_alarm_classes(did, dlg.values())
    return True



class StreamTest(QThread):
    """测试连接。和实际播放共用 open_capture，避免"测得通、进不了画面"。"""

    done = Signal(bool, str, object)

    def __init__(self, url: str, parent=None, protocol: str = ""):
        super().__init__(parent)
        self.url = url
        self.protocol = protocol

    def run(self):
        try:
            kind, _ = parse_source(self.url, self.protocol)
            cap = open_capture(self.url, self.protocol)
            if cap is None:
                if kind == KIND_FILE:
                    msg = "本地视频文件不存在或编码不受支持"
                elif kind == KIND_USB:
                    msg = "摄像头打不开：未连接，或被其他程序占用"
                else:
                    msg = "无法打开视频源"
                self.done.emit(False, msg, None)
                return
            ok, img = cap.read()
            cap.release()
            if ok and img is not None:
                self.done.emit(True, f"连接成功 {img.shape[1]}×{img.shape[0]}", img)
            else:
                self.done.emit(False, "打开成功但无图像，请检查路径/账号/编码", None)
        except Exception as e:
            self.done.emit(False, str(e), None)


class CamScan(QThread):
    """枚举 USB 摄像头。

    每个索引都要真打开一次（约 0.3–1 秒），6 个索引就能卡住界面好几秒，
    所以必须放到线程里跑，主线程只留一个"正在检测…"。
    """

    done = Signal(list)

    def __init__(self, max_index: int = 6, parent=None):
        super().__init__(parent)
        self.max_index = max_index

    def run(self):
        try:
            items = list_cameras(self.max_index)
        except Exception:
            items = []
        self.done.emit(items)


def _calibs_of(c) -> list:
    """把设备里的 speed_calib 解析成多组 Calib（兼容老的单组 dict）。"""
    try:
        from ..core.speed import calibs_from
        return calibs_from(c or {})
    except Exception:
        return []


def speed_calib_text(c: dict) -> str:
    cs = _calibs_of(c)
    on = [x for x in cs if int(getattr(x, "on", 0) or 0)]
    if not on:
        return "未标定"
    if len(on) == 1:
        m = float(on[0].meters or 0)
        lim = int(on[0].limit or 0)
        return f"{m:.0f} 米基线" + (f" · 限速 {lim}" if lim else " · 不限速")
    lims = sorted({int(x.limit) for x in on if int(x.limit or 0)})
    txt = f"{len(on)} 组测速线"
    if lims:
        txt += " · 限速 " + "/".join(str(v) for v in lims)
    return txt


def plate_speed_text(d: dict) -> str:
    tags = []
    if int(d.get("plate_on", 1) or 0):
        tags.append("车牌")
    on = [x for x in _calibs_of(d.get("speed_calib")) if int(getattr(x, "on", 0) or 0)]
    if on:
        if len(on) == 1:
            tags.append(f"测速{int(on[0].meters or 0)}m")
            if int(on[0].limit or 0):
                tags.append(f"限速{int(on[0].limit)}")
        else:
            tags.append(f"测速{len(on)}组")
            lims = sorted({int(x.limit) for x in on if int(x.limit or 0)})
            if lims:
                tags.append("限速" + "/".join(str(v) for v in lims))
    return "·".join(tags) if tags else "—"


class DeviceDialog(QDialog):
    def __init__(self, data: Optional[dict] = None, engine=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("编辑设备" if data else "添加设备")
        self.setMinimumWidth(600)
        self.data = dict(data or {})
        self.engine = engine
        self._test: Optional[StreamTest] = None
        self._cam_th: Optional[CamScan] = None
        self.usb_index = 0
        self._calib = dict(self.data.get("speed_calib") or {})
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(9)
        form.setLabelAlignment(Qt.AlignRight)
        self.ed_name = QLineEdit(self.data.get("name", ""))
        self.ed_name.setPlaceholderText("如：北门入口-球机 / 正门 USB 摄像头")
        self.ed_ip = QLineEdit(self.data.get("ip", ""))
        self.ed_ip.setPlaceholderText("192.168.1.64")
        self.sp_port = QLineEdit(str(self.data.get("port") or 554))
        self.sp_port.setFixedWidth(90)
        self.cmb_proto = QComboBox()
        self.cmb_proto.addItems(["rtsp", "onvif", "http-mjpeg"])
        self.cmb_proto.setCurrentText(self.data.get("protocol") or "rtsp")
        self.cmb_brand = QComboBox()
        self.cmb_brand.addItems(list(RTSP_TEMPLATES.keys()))
        self.ed_user = QLineEdit(self.data.get("username", "admin"))
        self.ed_pwd = QLineEdit(self.data.get("password", ""))
        self.ed_pwd.setEchoMode(QLineEdit.Password)
        self.ed_url = QLineEdit()
        self.ed_group = QLineEdit(self.data.get("group_name") or "默认分组")
        self.ed_model = QLineEdit(self.data.get("model", ""))
        self.chk_enabled = QCheckBox("启用该设备")
        self.chk_enabled.setChecked(bool(self.data.get("enabled", 1)))
        self.chk_detect = QCheckBox("启用 AI 检测")
        self.chk_detect.setChecked(bool(self.data.get("detect", 1)))

        # ---- 视频源类型：网络 / 本地视频 / USB 摄像头 / 演示源 ----
        self.cmb_kind = QComboBox()
        self.cmb_kind.addItem("网络摄像机（RTSP / ONVIF）", KIND_NET)
        self.cmb_kind.addItem("本地视频文件（循环播放）", KIND_FILE)
        self.cmb_kind.addItem("USB / 内置摄像头", KIND_USB)
        self.cmb_kind.addItem("内置演示源", KIND_DEMO)

        # ---- 本地视频：路径 + 浏览按钮 ----
        self.btn_browse = QPushButton("浏览…")
        self.btn_browse.setObjectName("Ghost")
        self.btn_browse.setFixedWidth(76)
        self.btn_browse.setToolTip("选择一个本地视频文件（mp4 / avi / mkv / flv…）")
        self.btn_browse.clicked.connect(self._browse_file)

        # ---- USB 摄像头：编号下拉 + 刷新 ----
        self.cmb_cam = QComboBox()
        self.cmb_cam.setMinimumWidth(240)
        self.btn_cam_re = QPushButton("刷新")
        self.btn_cam_re.setObjectName("Ghost")
        self.btn_cam_re.setFixedWidth(64)
        self.btn_cam_re.setToolTip("重新枚举已连接的摄像头（插入后可点这里）")
        self.btn_cam_re.clicked.connect(lambda: self._load_cams(force=True))

        iprow = QHBoxLayout()
        iprow.setContentsMargins(0, 0, 0, 0)
        iprow.addWidget(self.ed_ip, 2)
        iprow.addWidget(QLabel("端口"))
        iprow.addWidget(self.sp_port)
        iprow.addWidget(self.cmb_proto)
        self.w_ip = QWidget()
        self.w_ip.setLayout(iprow)

        urlrow = QHBoxLayout()
        urlrow.setContentsMargins(0, 0, 0, 0)
        urlrow.setSpacing(6)
        urlrow.addWidget(self.ed_url, 1)
        urlrow.addWidget(self.btn_browse)
        self.w_url = QWidget()
        self.w_url.setLayout(urlrow)

        camrow = QHBoxLayout()
        camrow.setContentsMargins(0, 0, 0, 0)
        camrow.setSpacing(6)
        camrow.addWidget(self.cmb_cam, 1)
        camrow.addWidget(self.btn_cam_re)
        self.w_cam = QWidget()
        self.w_cam.setLayout(camrow)

        form.addRow("视频源", self.cmb_kind)
        form.addRow("设备名称", self.ed_name)
        form.addRow("IP / 端口", self.w_ip)
        form.addRow("品牌模板", self.cmb_brand)
        form.addRow("账号", self.ed_user)
        form.addRow("密码", self.ed_pwd)
        form.addRow("视频地址", self.w_url)
        form.addRow("USB 摄像头", self.w_cam)
        form.addRow("型号", self.ed_model)
        form.addRow("分组", self.ed_group)
        self.alarm_classes: List[str] = [str(x) for x in (self.data.get("alarm_classes") or [])]
        self.lbl_cls = QLabel(alarm_classes_text(self.alarm_classes))
        self.lbl_cls.setWordWrap(True)
        self.lbl_cls.setStyleSheet(f"color:{C['text']};font-size:12px;")
        self.lbl_cls.setToolTip("本通道只有这些类别会触发报警；显示「全部类别」表示不限")
        b_pick_cls = QPushButton("选择…")
        b_pick_cls.setObjectName("Ghost")
        b_pick_cls.setFixedWidth(72)
        b_pick_cls.setToolTip("单独指定这一路视频流里哪些类别触发报警")
        b_pick_cls.clicked.connect(self._pick_classes)
        cls_row = QHBoxLayout()
        cls_row.addWidget(self.lbl_cls, 1)
        cls_row.addWidget(b_pick_cls)
        form.addRow("报警触发类别", cls_row)
        row = QHBoxLayout()
        row.addWidget(self.chk_enabled)
        row.addWidget(self.chk_detect)
        row.addStretch(1)
        form.addRow("", row)

        # 车牌识别 / 测速（每路单独设置，压在表单里，避免对话框变太高）
        c0 = self.data.get("speed_calib") or {}
        self.chk_plate = QCheckBox("识别车牌（报警文字里带车牌号）")
        self.chk_plate.setChecked(bool(int(self.data.get("plate_on", 1) or 0)))
        self.chk_plate.setToolTip("对车辆框下部做离线 OCR，约 40ms/次，只对最大的那台车算，不影响识别帧率")
        self.chk_speed = QCheckBox("测算车速")
        self.chk_speed.setChecked(bool(_calibs_of(c0)))
        self.lbl_speed = QLabel(speed_calib_text(c0))
        self.lbl_speed.setStyleSheet(f"color:{C['dim']};font-size:11px;")
        b_cal = QPushButton("标定…")
        b_cal.setToolTip("在画面上拖两条线并填入两线真实间距；标定一次长期有效")
        b_cal.setFixedWidth(72)
        b_cal.clicked.connect(self._calib_speed)
        form.addRow("车牌识别", self.chk_plate)
        r_ps2 = QHBoxLayout()
        r_ps2.addWidget(self.chk_speed)
        r_ps2.addWidget(self.lbl_speed, 1)
        r_ps2.addWidget(b_cal)
        form.addRow("测速", r_ps2)
        self._form = form
        lay.addLayout(form)

        bt = QHBoxLayout()
        self.btn_gen = QPushButton("按模板生成地址")
        self.btn_gen.setObjectName("Ghost")
        self.btn_gen.clicked.connect(self._gen_url)
        self.btn_onvif = QPushButton("ONVIF 自动获取")
        self.btn_onvif.setObjectName("Ghost")
        self.btn_onvif.clicked.connect(self._onvif_fetch)
        self.btn_test = QPushButton("测试连接")
        self.btn_test.clicked.connect(self._test_stream)
        bt.addWidget(self.btn_gen)
        bt.addWidget(self.btn_onvif)
        bt.addWidget(self.btn_test)
        bt.addStretch(1)
        lay.addLayout(bt)

        # ---- 按已有数据初始化源类型 ----
        kind0, addr0 = parse_source(self.data.get("rtsp_url", ""),
                                    self.data.get("protocol", ""))
        self.cmb_kind.setCurrentIndex(max(0, self.cmb_kind.findData(kind0)))
        self.usb_index = 0
        if kind0 == KIND_USB:
            self.usb_index = int((addr0.split("//")[-1] or "0").strip() or 0)
        if kind0 in (KIND_NET, KIND_FILE):
            self.ed_url.setText(self.data.get("rtsp_url", ""))
        self.cmb_kind.currentIndexChanged.connect(self._sync_kind)

        self.lbl_msg = QLabel("")
        self.lbl_msg.setStyleSheet(f"color:{C['sub']}; font-size:12px;")
        lay.addWidget(self.lbl_msg)
        self._sync_kind()
        self.preview = QLabel()
        self.preview.setFixedHeight(112)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet(f"background:{C['video_bg']}; border:1px solid {C['border']}; border-radius:6px;")
        lay.addWidget(self.preview)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存")
        bb.button(QDialogButtonBox.Ok).setObjectName("Primary")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # ---------- 动作 ----------
    def _set_row(self, w: QWidget, on: bool) -> None:
        """整行显隐（含左侧标签）。Qt < 6.4 没有 setRowVisible，退化为只藏控件。"""
        try:
            self._form.setRowVisible(w, on)
        except Exception:
            w.setVisible(on)

    def _sync_kind(self) -> None:
        """按源类型切换表单：网络要 IP 账号，本地视频要路径，USB 要编号。"""
        k = self.cmb_kind.currentData()
        is_net = k == KIND_NET
        is_file = k == KIND_FILE
        is_usb = k == KIND_USB

        for w in (self.w_ip, self.cmb_brand, self.ed_user, self.ed_pwd, self.ed_model):
            self._set_row(w, is_net)
        self._set_row(self.w_url, is_net or is_file)
        self._set_row(self.w_cam, is_usb)

        self.btn_gen.setVisible(is_net)
        self.btn_onvif.setVisible(is_net)
        self.btn_browse.setVisible(is_file)

        # 切换类型时清掉不属于新类型的地址：从网络切到本地视频，
        # 框里还留着 rtsp:// 就会被当成文件路径去打开，保存时才报错。
        if getattr(self, "_last_kind", None) != k:
            v = self.ed_url.text().strip()
            if is_file and v.lower().startswith(("rtsp://", "http://", "https://")):
                self.ed_url.clear()
            elif is_net and v and not v.lower().startswith(
                    ("rtsp://", "http://", "https://", "onvif")):
                self.ed_url.clear()
            self._last_kind = k

        if is_file:
            self.ed_url.setPlaceholderText("D:\\素材\\路口监控.mp4　（选中后自动循环播放）")
        elif is_net:
            self.ed_url.setPlaceholderText(
                "rtsp://admin:密码@192.168.1.64:554/Streaming/Channels/101")
        if is_usb and self.cmb_cam.count() == 0:
            self._load_cams()

        msg = getattr(self, "lbl_msg", None)
        if msg is None:
            return
        if k == KIND_DEMO:
            msg.setText("演示源用内置素材循环播放，不占摄像头，适合无设备时跑通流程。")
        elif is_usb:
            msg.setText("插上摄像头后点「刷新」重新枚举；同一摄像头不能被两个程序同时打开。")
        elif is_file:
            msg.setText("本地视频会按片源帧率播放，读完自动从头循环，AI 检测照常运行。")
        else:
            msg.setText("")

    def _browse_file(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "选择本地视频", "",
            "视频文件 (*.mp4 *.avi *.mkv *.flv *.mov *.wmv *.m4v *.ts);;所有文件 (*.*)")
        if p:
            self.ed_url.setText(os.path.normpath(p))
            if not self.ed_name.text().strip():
                self.ed_name.setText(os.path.splitext(os.path.basename(p))[0])

    def _load_cams(self, force: bool = False) -> None:
        if self._cam_th is not None and self._cam_th.isRunning():
            return
        self.btn_cam_re.setEnabled(False)
        self.cmb_cam.clear()
        self.cmb_cam.addItem("正在检测…", -1)
        self._cam_th = CamScan(6, self)
        self._cam_th.done.connect(self._on_cams)
        self._cam_th.start()

    def _on_cams(self, items: list) -> None:
        self.btn_cam_re.setEnabled(True)
        self.cmb_cam.clear()
        if not items:
            self.cmb_cam.addItem("未检测到摄像头（插好后点刷新）", -1)
            self.cmb_cam.setCurrentIndex(0)
            return
        for idx, name, w, h in items:
            self.cmb_cam.addItem(f"{name}　{w}×{h}", idx)
        for i in range(self.cmb_cam.count()):
            if self.cmb_cam.itemData(i) == self.usb_index:
                self.cmb_cam.setCurrentIndex(i)
                break

    def _pick_classes(self):
        dlg = AlarmClassDialog(model_class_names(self.engine), self.alarm_classes,
                               self.ed_name.text().strip() or "本通道", self)
        if dlg.exec() == QDialog.Accepted:
            self.alarm_classes = dlg.values()
            self.lbl_cls.setText(alarm_classes_text(self.alarm_classes))

    def _frame_for_calib(self):
        """取一张当前画面给标定用（优先该通道实时帧）。"""
        did = int(self.data.get("id") or 0)
        try:
            st = (self.engine.streams or {}).get(did) if self.engine else None
            if st is not None:
                f = st.snapshot()
                if f is not None:
                    return f
        except Exception:
            pass
        try:
            from ..config import app_dir, res_dir
            import cv2
            import numpy as np
            for base in (res_dir(), app_dir()):
                p = base / "models" / "_test.jpg"
                if p.exists():
                    # 同 DemoSource：cv2.imread 读不了中文路径，改用 fromfile+imdecode
                    buf = np.fromfile(str(p), dtype=np.uint8)
                    if buf.size:
                        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
                    return cv2.imread(str(p))
        except Exception:
            pass
        return None

    def _calib_speed(self):
        from .dlg_speed import SpeedCalibDialog
        dlg = SpeedCalibDialog(self._frame_for_calib(), self._calib,
                               self.ed_name.text().strip() or "本通道", self)
        if dlg.exec() == QDialog.Accepted:
            self._calib = dlg.values()
            self._calib["on"] = 1
            self.chk_speed.setChecked(True)
            self.lbl_speed.setText(speed_calib_text(self._calib))

    def _gen_url(self):
        brand = self.cmb_brand.currentText()
        tpl = RTSP_TEMPLATES.get(brand, RTSP_TEMPLATES["通用"])
        ip = self.ed_ip.text().strip() or "192.168.1.64"
        port = self.sp_port.text().strip() or "554"
        u = self.ed_user.text().strip() or "admin"
        p = self.ed_pwd.text()
        self.ed_url.setText(tpl.format(u=u, p=p, ip=ip, port=port))

    def _onvif_fetch(self):
        ip = self.ed_ip.text().strip()
        if not ip:
            self.lbl_msg.setText("请先填写 IP")
            return
        self.lbl_msg.setText("正在通过 ONVIF 获取码流地址…")
        self.repaint()
        try:
            found = [d for d in onvif_mod.ws_discover(timeout=1.5) if d["ip"] == ip]
            if not found:
                xaddr = f"http://{ip}/onvif/device_service"
            else:
                xaddr = found[0]["xaddr"]
            cli = onvif_mod.ONVIFClient(xaddr, self.ed_user.text().strip(), self.ed_pwd.text(), timeout=4)
            uri = cli.resolve_rtsp(self.ed_user.text().strip(), self.ed_pwd.text())
            if uri:
                self.ed_url.setText(uri)
                self.lbl_msg.setText("已通过 ONVIF 获取到 RTSP 地址")
            else:
                info = cli.device_info()
                if info:
                    self.ed_model.setText(f"{info.get('manufacturer','')} {info.get('model','')}".strip())
                self.lbl_msg.setText("ONVIF 已响应但未取到地址：请检查账号密码，或手动填写地址")
        except Exception as e:
            self.lbl_msg.setText(f"ONVIF 失败：{e}")

    def _current_url(self) -> tuple:
        """按当前源类型给出 (地址, 协议)。USB 未选到设备时返回空地址。"""
        k = self.cmb_kind.currentData()
        if k == KIND_FILE:
            return self.ed_url.text().strip(), KIND_FILE
        if k == KIND_USB:
            idx = self.cmb_cam.currentData()
            if isinstance(idx, int) and idx >= 0:
                return f"usb://{idx}", KIND_USB
            return "", KIND_USB
        if k == KIND_DEMO:
            return "demo://0", KIND_DEMO
        url = self.ed_url.text().strip()
        if not url:
            self._gen_url()
            url = self.ed_url.text().strip()
        return url, self.cmb_proto.currentText()

    def _test_stream(self):
        url, proto = self._current_url()
        if not url:
            self.lbl_msg.setText("请先选择视频源")
            return
        self.btn_test.setEnabled(False)
        self.lbl_msg.setText("正在连接…")
        self._test = StreamTest(url, self, proto)
        self._test.done.connect(self._on_test)
        self._test.start()

    def _on_test(self, ok: bool, msg: str, img) -> None:
        self.btn_test.setEnabled(True)
        self.lbl_msg.setText(("✅ " if ok else "❌ ") + msg)
        if img is not None:
            qi = bgr_to_qimage(img)
            self.preview.setPixmap(QPixmap.fromImage(qi).scaled(
                self.preview.width(), self.preview.height(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _accept(self):
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "提示", "请填写设备名称")
            return
        url, proto = self._current_url()
        if not url:
            k = self.cmb_kind.currentData()
            tip = {KIND_FILE: "请选择本地视频文件",
                   KIND_USB: "请选择一个摄像头（没检测到就点刷新）",
                   }.get(k, "请填写视频地址")
            QMessageBox.warning(self, "提示", tip)
            return
        if proto == KIND_FILE and not os.path.isfile(url):
            QMessageBox.warning(self, "提示", f"文件不存在：\n{url}")
            return
        self.data.update({
            "name": self.ed_name.text().strip(),
            "ip": self.ed_ip.text().strip(),
            "port": int(self.sp_port.text() or 554),
            "protocol": proto,
            "rtsp_url": url,
            "username": self.ed_user.text().strip(),
            "password": self.ed_pwd.text(),
            "brand": self.cmb_brand.currentText() if proto == KIND_NET else "",
            "model": self.ed_model.text().strip(),
            "group_name": self.ed_group.text().strip() or "默认分组",
            "enabled": 1 if self.chk_enabled.isChecked() else 0,
            "detect": 1 if self.chk_detect.isChecked() else 0,
            "alarm_classes": list(self.alarm_classes),
            "plate_on": 1 if self.chk_plate.isChecked() else 0,
            "speed_calib": self._calib_for_save(),
        })
        self.accept()

    def _calib_for_save(self) -> dict:
        """保存用标定：取消勾选「测算车速」就把各组 on 置 0（线位保留，下次勾回来还在）。"""
        import copy
        c = copy.deepcopy(self._calib or {})
        if self.chk_speed.isChecked():
            return c
        if isinstance(c.get("groups"), list):
            for g in c["groups"]:
                if isinstance(g, dict):
                    g["on"] = 0
        else:
            c["on"] = 0
        return c


class ScanDialog(QDialog):
    """局域网扫描对话框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("局域网设备扫描")
        self.resize(940, 620)
        self.results: List[dict] = []
        self.job: Optional[scanner.ScanJob] = None
        self._stop = False
        self._th: Optional[QThread] = None
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(9)

        top = QHBoxLayout()
        self.cmb_net = QComboBox()
        for n in scanner.local_subnets():
            self.cmb_net.addItem(n)
        self.cmb_net.setEditable(True)
        self.cmb_net.setMinimumWidth(180)
        self.chk_onvif = QCheckBox("ONVIF 组播探测")
        self.chk_onvif.setChecked(True)
        self.chk_deep = QCheckBox("深度扫描（更多端口）")
        self.btn_start = QPushButton("开始扫描")
        self.btn_start.setObjectName("Primary")
        self.btn_start.clicked.connect(self.start_scan)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("Ghost")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_scan)
        top.addWidget(QLabel("网段"))
        top.addWidget(self.cmb_net)
        top.addWidget(self.chk_onvif)
        top.addWidget(self.chk_deep)
        top.addStretch(1)
        top.addWidget(self.btn_start)
        top.addWidget(self.btn_stop)
        lay.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        lay.addWidget(self.bar)
        self.lbl = QLabel("点击「开始扫描」探测局域网内的监控设备（约 20-60 秒）")
        self.lbl.setStyleSheet(f"color:{C['sub']}; font-size:12px;")
        lay.addWidget(self.lbl)

        self.tbl = TableX(0, 7)
        self.tbl.setHorizontalHeaderLabels(["", "IP", "品牌/厂商", "型号", "RTSP 端口", "视频地址", "ONVIF"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.set_absorb(5)
        self.tbl.set_widths({0: 40, 1: 130, 2: 168, 3: 150, 4: 78, 5: 290, 6: 70})
        self.tbl.verticalHeader().setDefaultSectionSize(34)
        lay.addWidget(self.tbl, 1)

        bt = QHBoxLayout()
        self.btn_all = QPushButton("全选")
        self.btn_all.setObjectName("Ghost")
        self.btn_all.clicked.connect(lambda: self._check_all(True))
        self.btn_none = QPushButton("全不选")
        self.btn_none.setObjectName("Ghost")
        self.btn_none.clicked.connect(lambda: self._check_all(False))
        bt.addWidget(self.btn_all)
        bt.addWidget(self.btn_none)
        bt.addStretch(1)
        self.btn_import = QPushButton("导入所选设备")
        self.btn_import.setObjectName("Primary")
        self.btn_import.clicked.connect(self._import)
        bt.addWidget(self.btn_import)
        lay.addLayout(bt)

    # ---------- 扫描 ----------
    def start_scan(self):
        self.tbl.setRowCount(0)
        self.results.clear()
        self._stop = False
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.bar.setRange(0, 0)
        self.lbl.setText("正在扫描…")
        nets = [self.cmb_net.currentText().strip()]
        job = scanner.ScanJob(subnets=nets, do_onvif=self.chk_onvif.isChecked(),
                              aggressive=self.chk_deep.isChecked())
        self.job = job
        dlg = self

        class T(QThread):
            def run(_self):
                try:
                    job.run(progress=lambda d, t, m: dlg._progress(d, t, m),
                            found=lambda r: dlg._found(r))
                except Exception as e:
                    dlg._progress(0, 0, f"扫描异常：{e}")
                finally:
                    dlg._finish()

        self._th = T(self)
        self._th.start()

    def stop_scan(self):
        self._stop = True
        if self.job:
            self.job.cancel()
        self.lbl.setText("已停止")

    def _progress(self, done: int, total: int, msg: str) -> None:
        try:
            if total > 0:
                self.bar.setRange(0, total)
                self.bar.setValue(min(done, total))
            self.lbl.setText(msg)
        except Exception:
            pass

    def _found(self, r: dict) -> None:
        try:
            self.results.append(r)
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked if r.get("rtsp_url") else Qt.Unchecked)
            self.tbl.setItem(row, 0, chk)
            vals = [r.get("ip", ""), r.get("brand", "") or "未知", r.get("model", ""),
                    str(r.get("rtsp_port") or ""), r.get("rtsp_url", ""),
                    "是" if r.get("onvif") else "否"]
            for i, v in enumerate(vals, start=1):
                it = QTableWidgetItem(str(v))
                it.setFlags(Qt.ItemIsEnabled)
                self.tbl.setItem(row, i, it)
            self.lbl.setText(f"已发现 {len(self.results)} 台设备…")
        except Exception:
            pass

    def _finish(self) -> None:
        try:
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
            self.lbl.setText(f"扫描完成，共发现 {len(self.results)} 台疑似监控设备")
        except Exception:
            pass

    def _check_all(self, on: bool):
        for i in range(self.tbl.rowCount()):
            it = self.tbl.item(i, 0)
            if it:
                it.setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _import(self) -> List[dict]:
        picked = []
        for i in range(self.tbl.rowCount()):
            it = self.tbl.item(i, 0)
            if it and it.checkState() == Qt.Checked and i < len(self.results):
                picked.append(self.results[i])
        self.picked = picked
        if picked:
            self.accept()
        else:
            QMessageBox.information(self, "提示", "请先勾选要导入的设备")


class DevicesPage(QWidget):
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
        t = QLabel("设备管理")
        t.setObjectName("PageTitle")
        d = QLabel("支持局域网自动扫描 / 手动添加 / ONVIF 自动取流 / 每路单独指定报警类别")
        d.setObjectName("PageDesc")
        top.addWidget(t)
        top.addSpacing(10)
        top.addWidget(d)
        top.addStretch(1)
        b_scan = QPushButton("局域网扫描")
        b_scan.setObjectName("Primary")
        b_scan.clicked.connect(self.do_scan)
        b_add = QPushButton("手动添加")
        b_add.clicked.connect(self.do_add)
        b_edit = QPushButton("编辑")
        b_edit.clicked.connect(self.do_edit)
        b_rename = QPushButton("重命名")
        b_rename.setToolTip("给通道起个现场好认的名字（也可在监控画面右键重命名，F2 快捷键）")
        b_rename.clicked.connect(self.do_rename)
        b_cls = QPushButton("报警类别")
        b_cls.setToolTip("单独指定这一路视频流里哪些类别触发报警（也可在监控画面右键设置）")
        b_cls.clicked.connect(self.do_classes)
        b_del = QPushButton("删除")
        b_del.setObjectName("Danger")
        b_del.clicked.connect(self.do_del)
        for b in (b_scan, b_add, b_edit, b_rename, b_cls, b_del):
            top.addWidget(b)
        lay.addLayout(top)

        self.tbl = TableX(0, 10)
        self.tbl.setHorizontalHeaderLabels(
            ["状态", "设备名称", "IP", "品牌/型号", "视频地址", "分组", "报警类别",
             "车牌/测速", "AI检测", "启用"])
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.set_absorb(4)
        self.tbl.set_widths({0: 76, 1: 158, 2: 110, 3: 138, 4: 190, 5: 82, 6: 118,
                             7: 94, 8: 64, 9: 50})
        self.tbl.verticalHeader().setDefaultSectionSize(38)
        self.tbl.doubleClicked.connect(lambda *_: self.do_edit())
        lay.addWidget(self.tbl, 1)

        self.lbl = QLabel("")
        self.lbl.setStyleSheet(f"color:{C['dim']}; font-size:11px;")
        lay.addWidget(self.lbl)

    # ---------- 数据 ----------
    def reload(self):
        devs = self.engine.store.devices()
        self.tbl.setRowCount(0)
        for d in devs:
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)
            st = self.engine.streams.get(d["id"])
            status = st.status if st else "stopped"
            stxt = {"online": "● 在线", "offline": "● 离线", "connecting": "● 连接中",
                    "stopped": "● 未启动", "idle": "● 待机"}.get(status, status)
            color = {"online": C["ok"], "offline": C["crit"],
                     "connecting": C["warn"]}.get(status, C["dim"])
            it0 = QTableWidgetItem(stxt)
            it0.setForeground(QColor(color))
            it0.setData(Qt.UserRole, d["id"])
            self.tbl.setItem(row, 0, it0)

            # 本地视频 / USB / 演示源没有 IP，地址也可能很长，表格里只放短标识
            kind, _addr = parse_source(d.get("rtsp_url", ""), d.get("protocol", ""))
            if kind == KIND_FILE:
                ip_txt = "本地文件"
                url_txt = os.path.basename(d.get("rtsp_url", "") or "")
            elif kind == KIND_USB:
                ip_txt = "USB"
                url_txt = (d.get("rtsp_url") or "").replace("usb://", "摄像头 ")
            elif kind == KIND_DEMO:
                ip_txt, url_txt = "演示", "内置素材"
            else:
                ip_txt, url_txt = d.get("ip", ""), d.get("rtsp_url", "")

            vals = [d["name"], ip_txt, f"{d.get('brand','')} {d.get('model','')}".strip(),
                    url_txt, d.get("group_name", ""),
                    alarm_classes_text(d.get("alarm_classes")),
                    plate_speed_text(d),
                    "开" if d.get("detect") else "关", "是" if d.get("enabled") else "否"]
            for i, v in enumerate(vals, start=1):
                it = QTableWidgetItem(str(v))
                if i == 3 and kind == KIND_FILE:
                    it.setToolTip(d.get("rtsp_url", ""))
                if i == 6 and d.get("alarm_classes"):
                    it.setForeground(QColor(C["warn"]))
                if i == 7 and any(int(getattr(x, "on", 0) or 0) for x in _calibs_of(d.get("speed_calib"))):
                    it.setForeground(QColor(C["ok"]))
                self.tbl.setItem(row, i, it)
        self.lbl.setText(f"共 {len(devs)} 台设备，其中启用 {sum(1 for d in devs if d.get('enabled'))} 台")

    def _cur_id(self) -> int:
        r = self.tbl.currentRow()
        if r < 0:
            return 0
        it = self.tbl.item(r, 0)
        return int(it.data(Qt.UserRole)) if it else 0

    # ---------- 动作 ----------
    def do_add(self):
        dlg = DeviceDialog(engine=self.engine, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.engine.store.add_device(dlg.data)
            self.engine.reload_devices()
            self.reload()
            self.changed.emit()

    def do_edit(self):
        did = self._cur_id()
        if not did:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        d = self.engine.store.device(did)
        if not d:
            return
        dlg = DeviceDialog(d, engine=self.engine, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.engine.store.update_device(did, dlg.data)
            self.engine.reload_devices()
            self.reload()
            self.changed.emit()

    def do_classes(self):
        """只改这一路的报警触发类别，不动流地址。"""
        did = self._cur_id()
        if not did:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        if edit_alarm_classes(self.engine, did, self):
            self.reload()

    def do_rename(self):
        """只改名字，不动其它配置。"""
        did = self._cur_id()
        if not did:
            QMessageBox.information(self, "提示", "请先选择一行")
            return
        d = self.engine.store.device(did)
        if not d:
            return
        name, ok = QInputDialog.getText(self, "重命名通道", "监控名称（可中文）：",
                                        text=d.get("name", ""))
        name = (name or "").strip()
        if not ok or not name or name == d.get("name"):
            return
        self.engine.store.update_device(did, {"name": name})
        self.engine.reload_devices()
        self.reload()
        self.changed.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F2:
            self.do_rename()
            e.accept()
            return
        super().keyPressEvent(e)

    def do_del(self):
        did = self._cur_id()
        if not did:
            return
        d = self.engine.store.device(did)
        if QMessageBox.question(self, "确认", f"确定删除设备「{d['name']}」？") == QMessageBox.Yes:
            self.engine.store.delete_device(did)
            self.engine.reload_devices()
            self.reload()
            self.changed.emit()

    def do_scan(self):
        dlg = ScanDialog(self)
        if dlg.exec() == QDialog.Accepted:
            picked = getattr(dlg, "picked", [])
            for r in picked:
                self.engine.store.add_device({
                    "name": r.get("name") or f"设备-{r['ip']}",
                    "ip": r["ip"],
                    "port": r.get("rtsp_port") or 554,
                    "protocol": "rtsp",
                    "rtsp_url": r.get("rtsp_url") or "",
                    "username": "",
                    "password": "",
                    "brand": r.get("brand", ""),
                    "model": r.get("model", ""),
                    "group_name": "扫描导入",
                    "enabled": 1,
                    "detect": 1,
                })
            self.engine.reload_devices()
            self.reload()
            self.changed.emit()
            QMessageBox.information(self, "完成", f"已导入 {len(picked)} 台设备。\n"
                                                  "若提示需要认证，请逐个编辑并填写账号密码，"
                                                  "或用「ONVIF 自动获取」取流。")
