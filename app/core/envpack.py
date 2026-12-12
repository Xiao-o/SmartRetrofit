# -*- coding: utf-8 -*-
"""首次运行可自动补齐的环境组件清单。

只有"能靠网络解决"的东西才放进来。程序本体、llama.cpp 运行时随包发布，
清单里只出现用户可能缺、且下载后能立刻生效的项：

- 视觉大模型权重（Q4_K_M，约 2.3 GB）
- 视觉投影模块（Q8_0，约 0.4 GB）
- VC++ 2015-2022 运行库（约 25 MB，llama-server 依赖 vcruntime140.dll）

校验值取自 ModelScope 仓库的 LFS sha256，与本机已发布的权重逐字节一致，
所以下完能真正判断"是不是同一个文件"，而不是只看大小。
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..config import app_dir, vlm_dir
from ..sysenv import IS_WIN, SERVER_EXE

REPO = "Qwen/Qwen3-VL-4B-Instruct-GGUF"

# 两个源都支持 HTTP Range（实测 206）。国内默认走 ModelScope，连不上再退镜像。
SOURCES = {
    "modelscope": "https://modelscope.cn/models/{repo}/resolve/master/{file}",
    "hfmirror": "https://hf-mirror.com/{repo}/resolve/main/{file}",
}
SOURCE_LABEL = {
    "modelscope": "ModelScope（魔搭，国内推荐）",
    "hfmirror": "HuggingFace 镜像（备用）",
}

VC_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"


@dataclass
class Pack:
    id: str
    name: str
    desc: str
    size: int                    # 期望字节数，0 表示未知
    file: str = ""               # 仓库内文件名
    sha256: str = ""
    fix: str = "download"        # download | none
    urls: List[str] = field(default_factory=list)
    path: Optional[Path] = None
    present: bool = False

    @property
    def size_txt(self) -> str:
        n = float(self.size or 0)
        for u in ("B", "KB", "MB", "GB"):
            if n < 1024 or u == "GB":
                return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
            n /= 1024
        return f"{n:.1f} GB"


def target_dir() -> Path:
    """权重落地目录：存储根目录下的 models\\vlm（可在向导里改根目录）。"""
    from ..config import models_root, VLM_DIR_NAME
    return models_root() / VLM_DIR_NAME


def ensure_runtime() -> bool:
    """把随包的 llama.cpp 运行时释放到数据目录（单文件版必需）。

    单文件版里运行库在 %TEMP%\\_MEIxxxx，两个问题：
      1) 每次启动都重新解包，后端从临时目录跑容易被安全软件拦；
      2) 引用计数一乱，退出后临时目录删不掉，反复占几百 MB。
    复制到数据目录后只做一次（约 106 MB），之后和绿色版完全一样。

    Linux 的 llama-server 依赖同目录的 libggml*.so，同样必须整目录搬出来，
    否则 _MEIPASS 被清理后后端就再也起不来。
    """
    from ..config import VLM_DIR_NAME, models_root, res_dir
    dst = models_root() / VLM_DIR_NAME / "bin"
    if (dst / SERVER_EXE).exists():
        return True
    src = res_dir() / "models" / VLM_DIR_NAME / "bin"
    if not (src / SERVER_EXE).exists():
        return False          # 本来就没打包进来（onedir 版由安装目录提供）
    tmp = dst.with_name("bin.part")
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp)
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        os.replace(tmp, dst)
        if not IS_WIN:
            # Linux 一定要有可执行位，否则 Popen 报 Permission denied
            os.chmod(dst / SERVER_EXE, 0o755)
        return True
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        return False


def writable(d: Path) -> bool:
    """程序放在 Program Files 时这里会是只读，需要提前告诉用户换位置。"""
    try:
        d.mkdir(parents=True, exist_ok=True)
        t = d / ".wtest"
        t.write_text("1", encoding="utf-8")
        t.unlink()
        return True
    except Exception:
        return False


def _urls(file: str, src: str = "") -> List[str]:
    order = [src] if src in SOURCES else []
    for k in ("modelscope", "hfmirror"):
        if k not in order:
            order.append(k)
    return [SOURCES[k].format(repo=REPO, file=file) for k in order]


def _size_of(p: Optional[Path]) -> int:
    try:
        return p.stat().st_size if p and p.exists() else 0
    except Exception:
        return 0


def vc_present() -> bool:
    """llama-server / onnxruntime 都靠 vcruntime140+msvcp140，缺一个都起不来。

    Linux 无此概念（用系统 libstdc++/libgomp），恒为 True，向导里也就不会
    出现"VC++ 运行库"这一项。
    """
    if not IS_WIN:
        return True
    sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
    d = Path(sysroot) / "System32"
    return all((d / n).exists() for n in ("vcruntime140.dll", "msvcp140.dll"))


def _find_weight(fname: str) -> Optional[Path]:
    """在"可能放权重"的几个目录里找，顺序与 config.vlm_dir() 保持一致。

    下载落地点永远是 target_dir()，但手工拷进去的权重通常在 exe 同级的
    models/vlm（绿色版习惯）。只认 target_dir 会让首次运行向导把已经放好的
    2.9 GB 权重当成"未安装"，逼用户再下一次。
    """
    if not fname:
        return None
    from ..config import DATA_DIR, VLM_DIR_NAME, app_dir, models_root
    for d in (models_root() / VLM_DIR_NAME,          # = target_dir()，下载落地点
              app_dir() / "models" / VLM_DIR_NAME,   # 绿色版：程序目录
              DATA_DIR / VLM_DIR_NAME):              # 老版本数据目录
        q = d / fname
        if _size_of(q) > 0:
            return q
    return None


def scan(src: str = "") -> Dict:
    """返回 {'items': [...], 'need': [...], 'total': 字节, 'free': 字节, 'dir': Path}"""
    items: List[Pack] = []
    vd = target_dir()

    items.append(Pack(
        id="vlm_model", name="视觉大模型权重 Qwen3-VL-4B（Q4_K_M）",
        desc="AI 值班员看懂画面内容的核心权重，缺它则只能做规则识别",
        size=2497281664, file="Qwen3VL-4B-Instruct-Q4_K_M.gguf",
        sha256="66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a",
        urls=_urls("Qwen3VL-4B-Instruct-Q4_K_M.gguf", src),
        path=vd / "Qwen3VL-4B-Instruct-Q4_K_M.gguf",
    ))
    items.append(Pack(
        id="vlm_mmproj", name="视觉投影模块（Q8_0）",
        desc="把画面特征接进大模型，必须与权重配套，同缺同补",
        size=453974304, file="mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
        sha256="30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d",
        urls=_urls("mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf", src),
        path=vd / "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
    ))
    if IS_WIN:
        items.append(Pack(
            id="vcredist", name="VC++ 2015–2022 运行库（x64）",
            desc="AI 后端启动前必需；缺它的典型表现是后端秒退、日志空白",
            size=26_000_000, fix="download", urls=[VC_URL],
            path=Path(os.environ.get("SystemRoot") or r"C:\Windows")
            / "System32" / "vcruntime140.dll",
        ))
    # llama.cpp 运行时：随程序目录发布，丢了只能重新拷贝，不提供下载
    bin_ok = (vd / "bin" / SERVER_EXE).exists()
    if not bin_ok:
        try:
            from ..config import res_dir
            bin_ok = (res_dir() / "models" / "vlm" / "bin" / SERVER_EXE).exists()
        except Exception:
            pass
    items.append(Pack(
        id="vlm_bin", name="AI 推理运行时 llama.cpp", fix="none",
        desc="随程序目录一起发布（models/vlm/bin），缺失需重新拷贝安装包",
        size=0, path=vd / "bin" / SERVER_EXE,
    ))
    items[-1].present = bin_ok

    need: List[Pack] = []
    for p in items:
        if p.id == "vcredist":
            p.present = vc_present()
        elif p.id == "vlm_bin":
            pass                       # 已按"程序目录 / _internal"两处判断过
        else:
            # 先按"到处找权重"判定，再退回下载目标目录
            p.present = bool(_find_weight(p.file)) if p.file else bool(_size_of(p.path))
        if not p.present and p.fix == "download":
            need.append(p)

    total = sum(p.size for p in need)
    free = 0
    try:
        free = shutil.disk_usage(str(vd)).free
    except Exception:
        pass
    return {"items": items, "need": need, "total": total, "free": free,
            "dir": vd, "writable": writable(vd)}


def download_to(pack: Pack, src: str = "") -> Path:
    """VC 运行库落到临时目录，模型落到 vlm 目录。"""
    if pack.id == "vcredist":
        from ..sysenv import temp_dir
        d = temp_dir() / "SmartRetrofitSetup"
        d.mkdir(parents=True, exist_ok=True)
        return d / "VC_redist.x64.exe"
    return pack.path


def install_vcredist(exe: Path) -> bool:
    """静默安装，需要 UAC 授权。返回是否成功拉起（安装结果以 vc_present 为准）。"""
    if not IS_WIN:
        return True                     # Linux 无此步骤
    try:
        from ..sysenv import run_elevated
        return run_elevated([str(exe), "/install", "/quiet", "/norestart"])
    except Exception:
        return False


def pretty_bytes(n: float) -> str:
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} GB"
