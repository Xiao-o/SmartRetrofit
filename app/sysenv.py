"""平台差异的唯一集中处：Windows 与 Linux（Ubuntu 64 位）只在这里分叉。

调用方一律拿中性 API（kill_image / image_alive / spawn_kwargs …），
不要在业务代码里再写 `if sys.platform == ...`，否则两套分支迟早走歪。

Windows 侧维持原有行为不变：taskkill / tasklist、CREATE_NO_WINDOW、
ShellExecuteW 提权、微软雅黑字体。Linux 侧用 pkill / pgrep、
进程组信号、sudo -n 或 pkexec 提权、Noto Sans CJK。
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

#: CPU 架构。ARM64（Jetson / 鲲鹏 / 树莓派 64 位）与 x86_64 的差别比
#: Windows 和 Linux 的差别还大：没有 DirectML、GPU 只能走 NVIDIA 自己的
#: onnxruntime-gpu 包、llama.cpp 的后端也要换一套安装包。
MACHINE = (platform.machine() or "").lower()
IS_ARM64 = MACHINE in ("aarch64", "arm64", "armv8l", "armv8b")
IS_X64 = MACHINE in ("x86_64", "amd64", "x64")

#: 创建子进程时不弹控制台窗口（Linux 无此概念，恒为 0）
NO_WINDOW = 0x08000000 if IS_WIN else 0
#: 脱离父进程的控制台/会话
DETACHED = 0x00000008 if IS_WIN else 0
#: 允许脱离 Windows Job 对象（onefile 引导进程会把子进程关进 Job）
BREAKAWAY = 0x01000000

#: AI 推理后端的可执行文件名
SERVER_EXE = "llama-server.exe" if IS_WIN else "llama-server"

#: 后端启动器的文件名（仅 Windows 有，Linux 直接 Popen）
LAUNCHER_EXE = "vlm_launcher.exe"


# ------------------------------------------------------------------ 进程
def spawn_kwargs(detach_session: bool = False) -> dict:
    """Popen 通用参数：Windows 藏黑框，Linux 自成进程组（便于整组收掉）。"""
    kw: dict = {}
    if IS_WIN:
        kw["creationflags"] = NO_WINDOW
    elif detach_session:
        # 自成会话后 os.killpg 才能一次收干净 llama-server 及其子线程
        kw["start_new_session"] = True
    return kw


def kill_image(name: str, timeout: float = 8.0) -> bool:
    """按可执行文件名结束进程。返回是否真的下手了（不代表一定有进程被杀）。

    name 用平台真实文件名（llama-server.exe / llama-server）。
    Linux 用 pkill -x（全名精确匹配），避免误伤 `grep llama-server` 之类。
    """
    try:
        if IS_WIN:
            r = subprocess.run(["taskkill", "/F", "/IM", name],
                               capture_output=True, timeout=timeout,
                               creationflags=NO_WINDOW)
            txt = (r.stdout + r.stderr).decode("gbk", "ignore")
            return "SUCCESS" in txt.upper() or "成功" in txt
        stem = name[:-4] if name.endswith(".exe") else name
        r = subprocess.run(["pkill", "-x", stem], capture_output=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        return False


def image_alive(name: str, timeout: float = 8.0) -> bool:
    """进程表里还有没有这个可执行名的进程。查不到就当作"还在"，交给上层超时。"""
    try:
        if IS_WIN:
            r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"],
                               capture_output=True, timeout=timeout,
                               creationflags=NO_WINDOW)
            return name.lower() in r.stdout.decode("gbk", "ignore").lower()
        stem = name[:-4] if name.endswith(".exe") else name
        r = subprocess.run(["pgrep", "-x", stem], capture_output=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        return True


def kill_tree(pid: int, timeout: float = 8.0) -> bool:
    """结束整棵进程树。Windows 用 taskkill /T，Linux 用进程组信号。"""
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
            return True
        return False          # Linux 侧由调用方对 Popen 句柄发 SIGTERM/term/kill
    except Exception:
        return False


# ------------------------------------------------------------------ 权限
def is_admin() -> bool:
    """是否具备提权（Windows 管理员 / Linux root 或免密 sudo）。

    Linux 上普通用户装了 ufw 也能查询状态，只有改规则才需要 root，
    所以这里只用于"能不能直接下手改防火墙"的判断。
    """
    if IS_WIN:
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    try:
        if os.geteuid() == 0:
            return True
    except Exception:
        pass
    # 非 root 但有免密 sudo → 视作可提权
    exe = shutil.which("sudo") or ""
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "-n", "true"], capture_output=True, timeout=4,
                           stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:
        return False


def run_elevated(argv: Sequence[str]) -> bool:
    """以提权方式执行一条命令（不等待结果）。返回是否成功拉起。

    Windows: ShellExecuteW runas → 弹 UAC。
    Linux  : sudo -n（免密）→ pkexec（图形弹密码框）→ 都不行则失败。
    """
    argv = [str(a) for a in argv]
    if not argv:
        return False
    if IS_WIN:
        try:
            import ctypes
            r = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", argv[0],
                subprocess.list2cmdline(argv[1:]), None, 1)
            return int(r) > 32
        except Exception:
            return False
    sudo = shutil.which("sudo")
    if sudo:
        try:
            r = subprocess.run([sudo, "-n", *argv], capture_output=True,
                               timeout=20, stdin=subprocess.DEVNULL)
            if r.returncode == 0:
                return True
        except Exception:
            pass
    pkexec = shutil.which("pkexec")
    if pkexec:
        try:
            r = subprocess.run([pkexec, *argv], capture_output=True, timeout=120,
                               stdin=subprocess.DEVNULL)
            return r.returncode == 0
        except Exception:
            return False
    return False


# ------------------------------------------------------------------ 环境
def library_env(bin_dir: Path) -> dict:
    """子进程动态库搜索路径。

    Windows 用 PATH + 精简系统目录（_internal 里有 UPX 过的 ucrtbase，
    放进 PATH 会让 llama-server 在 main() 之前就崩）；
    Linux 用 LD_LIBRARY_PATH 指向后端自己的目录（libggml*.so 在那儿）。
    """
    env = {**os.environ, "LLAMA_LOG_COLORS": "0"}
    if IS_WIN:
        sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
        env["PATH"] = os.pathsep.join([
            str(bin_dir),
            os.path.join(sysroot, "System32"),
            sysroot,
        ])
    else:
        old = os.environ.get("LD_LIBRARY_PATH") or ""
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            [str(bin_dir)] + ([old] if old else []))
    return env


def ui_font_family() -> str:
    """界面主字体：Windows 微软雅黑，Linux 依次找常见中文字体。"""
    if IS_WIN:
        return "Microsoft YaHei UI"
    cands = ["Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei",
             "WenQuanYi Zen Hei", "Droid Sans Fallback", "DejaVu Sans"]
    try:
        from PySide6.QtGui import QFontDatabase
        families = set(QFontDatabase.families())
        for c in cands:
            if c in families:
                return c
    except Exception:
        pass
    return cands[0]


def ui_font_size() -> int:
    """Linux 上中文 9pt 偏小，按平台给小一点/大一点的基准。"""
    return 9 if IS_WIN else 10


def has_vcredist() -> bool:
    """VC++ 运行库是否就位。非 Windows 平台无此概念，恒为 True。"""
    if not IS_WIN:
        return True
    sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
    d = Path(sysroot) / "System32"
    return all((d / n).exists() for n in ("vcruntime140.dll", "msvcp140.dll"))


def temp_dir() -> Path:
    import tempfile
    return Path(tempfile.gettempdir())


def firewalld_active() -> Optional[bool]:
    """Linux：是否启用了 ufw / firewalld。None 表示无法判断（无防火墙或查不到）。"""
    if IS_WIN:
        return None
    ufw = shutil.which("ufw")
    if ufw:
        try:
            r = subprocess.run([ufw, "status"], capture_output=True, timeout=6,
                               stdin=subprocess.DEVNULL)
            txt = (r.stdout + r.stderr).decode("utf-8", "ignore").lower()
            if "inactive" in txt:
                return False
            if "status: active" in txt:
                return True
        except Exception:
            pass
    fw = shutil.which("firewall-cmd")
    if fw:
        try:
            r = subprocess.run([fw, "--state"], capture_output=True, timeout=6,
                               stdin=subprocess.DEVNULL)
            return r.returncode == 0
        except Exception:
            pass
    return None


def gpu_names_lspci() -> List[str]:
    """Linux：从 lspci 读显卡型号（无需 root，包在 pciutils 里）。"""
    if not IS_LINUX:
        return []
    exe = shutil.which("lspci")
    if not exe:
        return []
    try:
        r = subprocess.run([exe], capture_output=True, timeout=6,
                           stdin=subprocess.DEVNULL)
        txt = (r.stdout or b"").decode("utf-8", "ignore")
    except Exception:
        return []
    out = []
    for ln in txt.splitlines():
        low = ln.lower()
        if "vga compatible controller" not in low and "3d controller" not in low \
                and "display controller" not in low:
            continue
        name = ln.split(":", 2)[-1].strip()
        # "NVIDIA Corporation GA106 [GeForce RTX 3060] (rev a1)" → 去掉厂商前缀尾巴
        name = name.split("(rev")[0].strip()
        if name:
            out.append(name)
    return out


def open_path(path: Path) -> bool:
    """用系统文件管理器打开目录（设置页"打开数据目录"用）。"""
    try:
        if IS_WIN:
            os.startfile(str(path))          # type: ignore[attr-defined]
            return True
        r = subprocess.run(["xdg-open", str(path)], capture_output=True, timeout=8)
        return r.returncode == 0
    except Exception:
        return False
