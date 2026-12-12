"""程序入口。"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

# 允许以脚本方式运行（python app/main.py）
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import (APP_NAME, APP_VER, LOG_DIR, app_dir, icon_path, load_config,
                       save_config)
from app.core.envcheck import run_checks, write_log
from app.core.singleinstance import SingleInstance
from app.core.store import Store
from app.sysenv import IS_WIN, ui_font_family, ui_font_size
from app.ui import theme
from app.ui.dlg_startup_check import StartupCheckDialog
from app.ui.main_window import MainWindow


def _set_app_id() -> None:
    """让任务栏使用本程序自己的图标，而不是 python.exe 的通用图标。

    Windows 会把同一路径的进程归到一组，默认用 exe 的图标；显式声明
    AppUserModelID 后，任务栏/开始菜单才会认这个程序自己的图标。
    Linux 由 .desktop 文件与 StartupWMClass 负责，这里不做事。
    """
    if not IS_WIN:
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "CamSys.SmartRetrofit.Desktop.1")
    except Exception:
        pass


def apply_icon(app: QApplication) -> None:
    """标题栏、任务栏、Alt+Tab 统一使用 app.ico。

    PyInstaller 的 icon= 只把图标写进了 exe 资源，Qt 窗口自己不设图标,
    标题栏就会显示系统的"空白程序"图标——这也是"图标没显示出来"的原因。
    """
    ico = icon_path("ico")
    if not ico.exists():
        ico = icon_path("png")
    if ico.exists():
        icon = QIcon(str(ico))
        if not icon.isNull():
            app.setWindowIcon(icon)


def bootstrap(store: Store) -> None:
    """首次运行预置演示设备与内置规则，保证开箱即可验证效果。"""
    if not store.devices():
        demo_img = app_dir() / "models" / "_test.jpg"
        store.add_device({
            "name": "演示通道-园区大门", "ip": "127.0.0.1", "port": 554,
            "protocol": "demo", "rtsp_url": "demo://0",
            "username": "", "password": "", "brand": "演示", "model": "DEMO-1080P",
            "group_name": "演示", "enabled": 1, "detect": 1,
        })
        store.add_device({
            "name": "示例通道-需填写地址", "ip": "192.168.1.64", "port": 554,
            "protocol": "rtsp", "rtsp_url": "",
            "username": "admin", "password": "", "brand": "海康威视", "model": "",
            "group_name": "待配置", "enabled": 0, "detect": 1,
        })
    if not store.rules():
        store.add_rule({
            "name": "人员闯入（紧急）", "enabled": 1, "device_ids": [],
            "classes": ["person"], "severity": "critical", "conf": 0.45,
            "min_area": 0.0008, "zone": "", "dwell": 0, "cooldown": 45,
            "weekdays": "1,2,3,4,5,6,7", "time_start": "00:00", "time_end": "23:59",
            "actions": {"sound": True, "visual": True, "mqtt": True, "record": True},
            "roles": ["admin", "security", "manager"], "remark": "人员进入监控区域立即告警",
        })
        store.add_rule({
            "name": "车辆滞留 / 违停（重要）", "enabled": 1, "device_ids": [],
            "classes": ["car", "truck", "bus"], "severity": "warning", "conf": 0.5,
            "min_area": 0.004, "zone": "", "dwell": 25, "cooldown": 120,
            "weekdays": "1,2,3,4,5,6,7", "time_start": "00:00", "time_end": "23:59",
            "actions": {"sound": True, "visual": True, "mqtt": True, "record": True},
            "roles": ["admin", "security"], "remark": "车辆停留超 25 秒告警",
        })
        store.add_rule({
            "name": "夜间移动侦测（一般）", "enabled": 1, "device_ids": [],
            "classes": ["person", "car", "motorcycle", "bicycle"], "severity": "info",
            "conf": 0.4, "min_area": 0.0005, "zone": "", "dwell": 0, "cooldown": 180,
            "weekdays": "1,2,3,4,5,6,7", "time_start": "19:00", "time_end": "06:59",
            "actions": {"sound": False, "visual": True, "mqtt": True, "record": False},
            "roles": ["security"], "remark": "夜间低优先级提示",
        })


def _relaunch() -> bool:
    """换个进程重新启动自己（改存储位置后需要）。

    不能 os.execv：新进程会继承同一个 PID 与单实例锁，自己把自己挡住。
    先起一个脱离的副本，本进程立刻退出，锁由系统回收，副本就能正常拿到。
    """
    import subprocess
    try:
        if IS_WIN:
            flags = 0x00000008                       # DETACHED_PROCESS
            subprocess.Popen([sys.executable, *sys.argv[1:]], close_fds=True,
                             creationflags=flags)
        else:
            # Linux 用新会话脱离，父进程退出后子进程不会被终端一起带走
            subprocess.Popen([sys.executable, *sys.argv[1:]], close_fds=True,
                             start_new_session=True)
        return True
    except Exception:
        return False


def startup_check(cfg: dict, store: Store) -> bool:
    """首次运行走向导，之后每次启动做快速体检。返回 True 表示需要重启自身。"""
    st = cfg.get("startup", {}) or {}
    first = not st.get("wizard_done", False)
    if not first and not st.get("check_env", True):
        return False
    try:
        shim = type("S", (), {})()
        shim.devices = store.devices()
        shim.streams = {}
        if first:
            # 首次运行：把"缺什么、要不要下、下多少"一次讲清楚，
            # 由使用者勾选同意后再下载；跳过也能进主程序。
            from app.ui.dlg_wizard import SetupWizard
            wiz = SetupWizard(cfg, store)
            wiz.exec()
            save_config(cfg)
            write_log(run_checks(cfg, shim))
            if getattr(wiz, "restart", False):
                return _relaunch()
            return False
        res = run_checks(cfg, shim)
        write_log(res)
        if st.get("show_dialog", True):
            dlg = StartupCheckDialog(cfg, res)
            dlg.exec()
            save_config(cfg)
    except Exception:
        # 自检本身不允许影响启动，但异常要留痕，否则查不出问题
        try:
            (LOG_DIR / "crash.log").open("a", encoding="utf-8").write(
                "startup_check failed:\n" + traceback.format_exc() + "\n")
        except Exception:
            pass
    return False


def _raise_window(win) -> None:
    """把主窗口从托盘/最小化状态捞回前台。

    Qt 的 showNormal()+activateWindow() 已经够用，但现场常出现"点了图标
    窗口只在任务栏闪一下"——那是 Windows 的前台锁：只有当前在前台的进程
    才有资格抢焦点。用 AttachThreadInput 把本线程挂到前台线程上再调用
    SetForegroundWindow，才能稳定顶上来。
    """
    try:
        if win.isMinimized() or not win.isVisible():
            win.showNormal()
        else:
            win.showNormal()
        win.raise_()
        win.activateWindow()
    except Exception:
        pass
    try:
        if not IS_WIN:
            return                       # Linux 的窗口管理器一般允许直接抢焦点
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                 ctypes.POINTER(wintypes.DWORD)]
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetActiveWindow.argtypes = [wintypes.HWND]
        u32.SetActiveWindow.restype = wintypes.HWND
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]

        hwnd = wintypes.HWND(int(win.winId()))
        u32.ShowWindow(hwnd, 9)                       # SW_RESTORE
        fg = u32.GetForegroundWindow()
        tid_fg = u32.GetWindowThreadProcessId(fg, None)
        tid_me = k32.GetCurrentThreadId()
        attached = False
        if tid_fg and tid_fg != tid_me:
            attached = bool(u32.AttachThreadInput(tid_me, tid_fg, True))
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        u32.SetActiveWindow(hwnd)
        if attached:
            u32.AttachThreadInput(tid_me, tid_fg, False)
    except Exception:
        pass


def main() -> int:
    _set_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VER)
    app.setStyle("Fusion")
    f = QFont(ui_font_family(), ui_font_size())
    app.setFont(f)
    apply_icon(app)

    # 只允许一个实例：已有进程在跑就把它的窗口叫到前台，本次启动直接退出。
    # 必须放在读配置、开数据库之前——否则两个进程会同时写同一个库。
    inst = SingleInstance()
    if not inst.start():
        return 0

    def hook(t, v, tb):
        txt = "".join(traceback.format_exception(t, v, tb))
        try:
            (LOG_DIR / "crash.log").open("a", encoding="utf-8").write(txt + "\n")
        except Exception:
            pass
        QMessageBox.critical(None, "程序异常", txt[-1500:])

    sys.excepthook = hook

    cfg = load_config()
    # 主题要在任何窗口出现前定下来：向导对话框、启动体检都继承这份 QSS
    _ui = cfg.get("ui") or {}
    theme.apply(_ui.get("theme", "dark"), _ui.get("accent", "blue"))
    app.setStyleSheet(theme.qss())
    store = Store()
    bootstrap(store)
    # 单文件版：把 llama.cpp 运行时从解包目录搬到数据目录，之后就不依赖临时目录
    try:
        from app.core.envpack import ensure_runtime
        ensure_runtime()
    except Exception:
        pass
    if startup_check(cfg, store):
        return 0                       # 已换存储位置，交给新启动的副本继续
    win = MainWindow(cfg, store)
    win.show()

    # 再点一次图标时，由已运行的实例自己把窗口捞回前台
    inst.activated.connect(lambda: _raise_window(win))
    if inst.take_pending():          # 启动过程中就有人点了一次
        _raise_window(win)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
