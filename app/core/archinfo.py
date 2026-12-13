"""CPU 架构与加速器探测：x86_64 / aarch64，以及 NVIDIA Jetson 的专属信息。

为什么要单独一个模块：ARM64 机器（Jetson、鲲鹏、树莓派）和 x86_64 的差别不只是
"能不能装某个 wheel"，还牵动几处运行期决策：

1. **推理后端**：x86_64 有 DirectML（Windows），ARM64 没有；Jetson 的 GPU 只能走
   NVIDIA 自己编译的 onnxruntime-gpu（PyPI 上那个通用 aarch64 CUDA 包不含 sm_87）。
2. **llama.cpp 后端**：Jetson 上 JetPack 6 是 CUDA 12.x，官方预编译的
   `ubuntu-cuda-13.5-arm64` 包不能用（cudart 版本对不上），实际能用的只有
   CPU 版和 Vulkan 版，或者自己在板子上编译 CUDA 版。
3. **默认线程数**：Jetson Orin NX 是 6~8 核 A78AE，x86 上默认 4 线程偏保守。
4. **内存**：Jetson 是 CPU/GPU 统一内存（16 GB 里显存也在这里），切片推理、
   VLM 权重、ORT 会话三者抢同一块内存，必须比 x86 更克制。

本模块只做**探测与建议**，不直接改配置——配置以用户设置为准，
建议值由 envcheck / 日志展示，避免"程序偷偷改了我设的参数"。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from ..sysenv import IS_LINUX, IS_WIN

#: platform.machine() 的原始值（x86_64 / AMD64 / aarch64 / arm64）
MACHINE = (platform.machine() or "").lower()
#: 是否 64 位 ARM
IS_ARM64 = MACHINE in ("aarch64", "arm64", "armv8l", "armv8b")
#: 是否 32 位 ARM（树莓派旧版、某些盒子）——本程序不支持，只用于给出明确报错
IS_ARM32 = MACHINE.startswith("armv") and not IS_ARM64
#: 是否 x86_64
IS_X64 = MACHINE in ("x86_64", "amd64", "x64")


# --------------------------------------------------------------- Jetson
def _read(path: str, limit: int = 4096) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(limit)
    except Exception:
        return ""


def is_jetson() -> bool:
    """是否 NVIDIA Jetson 系列（Tegra SoC）。

    三重判据，任一命中即为真：JetPack 的 /etc/nv_tegra_release、
    device-tree 的 compatible 里有 tegra、/etc/nv_boot_control.conf。
    别只看 platform.machine()——鲲鹏、树莓派、苹果也都是 aarch64。
    """
    if not IS_LINUX:
        return False
    if os.path.exists("/etc/nv_tegra_release") or os.path.exists("/etc/nv_boot_control.conf"):
        return True
    dt = _read("/proc/device-tree/compatible", 512) or _read("/sys/firmware/devicetree/base/compatible", 512)
    return "tegra" in dt.lower() or "nvidia" in dt.lower()


def model_name() -> str:
    """读设备树里的机型名，例如 "NVIDIA Orin NX 16GB"。

    仅用于界面/日志显示，读不到就返回空串，不做任何推断。
    """
    if not IS_LINUX:
        return ""
    raw = _read("/proc/device-tree/model", 256) or _read("/sys/firmware/devicetree/base/model", 256)
    return raw.replace("\x00", "").strip()


def l4t_version() -> str:
    """JetPack 底层版本（L4T），例如 "36.4.0"。JetPack 6.x 对应 L4T 36.x。"""
    txt = _read("/etc/nv_tegra_release", 512)
    m = re.search(r"R(\d+)\s*\(release\),\s*REVISION:\s*([\d.]+)", txt)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return ""


def cuda_home() -> str:
    """CUDA 安装目录。Jetson 上 JetPack 自带 /usr/local/cuda 软链。"""
    p = os.environ.get("CUDA_HOME") or os.environ.get("CUDA_PATH")
    if p and os.path.isdir(p):
        return p
    for d in ("/usr/local/cuda", "/usr/local/cuda-12.6", "/usr/local/cuda-12.2"):
        if os.path.isdir(d):
            return d
    return ""


def cuda_version() -> str:
    """CUDA 版本号（"12.6"），读 version.json 或 nvcc，取不到返回空串。"""
    home = cuda_home()
    if home:
        js = _read(os.path.join(home, "version.json"), 2048)
        m = re.search(r'"version"\s*:\s*"([\d.]+)"', js)
        if m:
            return m.group(1)
    try:
        nvcc = shutil.which("nvcc")
        if nvcc:
            r = subprocess.run([nvcc, "--version"], capture_output=True, timeout=5,
                               text=True)
            m = re.search(r"release\s+([\d.]+)", (r.stdout or "") + (r.stderr or ""))
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


def has_cudnn() -> bool:
    """是否存在 cuDNN 运行库。

    onnxruntime-gpu 在 Jetson 上最容易踩的坑：装了 wheel 但没装 cuDNN，
    会话创建时直接报 "libcudnn.so.9: cannot open shared object file"。
    """
    for p in ("/usr/lib/aarch64-linux-gnu", "/usr/lib", "/usr/local/cuda/lib64"):
        try:
            for f in os.listdir(p):
                if f.startswith("libcudnn.so") or f.startswith("libcudnn_engines"):
                    return True
        except Exception:
            continue
    return False


def has_vulkan() -> bool:
    """是否有 Vulkan 运行库（llama.cpp 的 Vulkan 后端与 Qt 的 Vulkan 后端都需要）。"""
    if not IS_LINUX:
        return False
    try:
        r = subprocess.run(["ldconfig", "-p"], capture_output=True, timeout=6, text=True)
        return "libvulkan.so" in (r.stdout or "")
    except Exception:
        return os.path.exists("/usr/lib/aarch64-linux-gnu/libvulkan.so.1")


def mem_total_gb() -> float:
    try:
        import psutil
        return psutil.virtual_memory().total / 1e9
    except Exception:
        return 0.0


def cpu_count() -> int:
    try:
        import psutil
        return psutil.cpu_count(logical=True) or os.cpu_count() or 4
    except Exception:
        return os.cpu_count() or 4


# ---------------------------------------------------------- llama 后端
def vlm_backend(bin_dir: Path) -> Dict[str, object]:
    """看 models/vlm/bin 里那一套 llama.cpp 是哪种后端。

    llama.cpp 的预编译包不再把后端编进一个可执行文件，而是拆成
    libggml-cpu / libggml-vulkan / libggml-cuda 数个动态库，
    llama-server 启动时按 --device 或自动枚举选择。看 .so 就知道能力边界。
    """
    out: Dict[str, object] = {"cpu": False, "vulkan": False, "cuda": False,
                              "kind": "none"}
    try:
        names = [p.name for p in Path(bin_dir).iterdir()]
    except Exception:
        return out
    low = [n.lower() for n in names]
    out["cpu"] = any(n.startswith("libggml-cpu") or n.startswith("libggml-base") for n in low)
    out["vulkan"] = any(n.startswith("libggml-vulkan") for n in low)
    out["cuda"] = any(n.startswith("libggml-cuda") for n in low)
    if out["cuda"]:
        out["kind"] = "cuda"
    elif out["vulkan"]:
        out["kind"] = "vulkan"
    elif out["cpu"]:
        out["kind"] = "cpu"
    return out


# ------------------------------------------------------------ 建议值
def recommend(detect_cfg: Optional[dict] = None) -> Dict[str, object]:
    """按当前机器给出建议的线程数 / 切片策略 / 说明文字。

    返回的 note 是给人看的一句话，界面直接显示；不要用它去做判断逻辑。
    """
    n = cpu_count()
    gb = mem_total_gb()
    d = detect_cfg or {}
    rec: Dict[str, object] = {"threads": 4, "tiling": "auto", "note": ""}

    if IS_ARM64:
        # Jetson 上 ORT CPU 推理吃满 A78AE 收益明显，但要给录像/推流留 1~2 核
        rec["threads"] = max(2, min(8, n - 2 if n >= 6 else max(2, n - 1)))
        if is_jetson():
            rec["note"] = (f"Jetson {model_name() or 'Tegra'} / {gb:.1f} GB 统一内存"
                           f"（CPU 与 GPU 共用），建议线程 {rec['threads']}")
        else:
            rec["note"] = f"ARM64 {n} 核 / {gb:.1f} GB，建议线程 {rec['threads']}"
    else:
        rec["threads"] = max(2, min(8, n // 2))
        rec["note"] = f"x86_64 {n} 核 / {gb:.1f} GB，建议线程 {rec['threads']}"
    return rec


def summary() -> str:
    """一行架构摘要，写进启动日志，用户一看就知道跑在哪台机器上。"""
    bits = 64 if sys.maxsize > 2 ** 32 else 32
    s = f"{platform.system()} {platform.release()} {MACHINE} {bits} 位"
    if is_jetson():
        parts = ["Jetson"]
        nm = model_name()
        if nm:
            parts.append(nm.replace("NVIDIA ", ""))
        l4 = l4t_version()
        if l4:
            parts.append(f"L4T {l4}")
        cu = cuda_version()
        if cu:
            parts.append(f"CUDA {cu}")
        s += "　" + " / ".join(parts)
    return s


def warnings(bin_dir: Optional[Path] = None) -> List[str]:
    """架构相关的风险提示（启动时打印，也进环境自检）。空列表表示没问题。"""
    out: List[str] = []
    if IS_ARM32:
        out.append("32 位 ARM 系统无法运行本程序，请使用 64 位系统（aarch64）")
    if not IS_ARM64:
        return out

    if is_jetson():
        if not has_cudnn():
            out.append("未检测到 cuDNN：onnxruntime-gpu 无法启用 Jetson 显卡，"
                       "请 sudo apt install libcudnn9-cuda-12（或 nvidia-cudnn-* 对应 JetPack 版本）")
        l4 = l4t_version()
        if l4 and not l4.startswith("36"):
            out.append(f"当前 L4T {l4}，本程序在 Jetson JetPack 6（L4T 36.x）上验证；"
                       "JetPack 5 的 Python 为 3.8，PySide6 6.8 需要 3.9+")
        if mem_total_gb() < 12:
            out.append(f"统一内存仅 {mem_total_gb():.1f} GB：建议 VLM 只挂 Qwen3-VL-2B，"
                       "并把路数与检测帧率压下来")
    if bin_dir is not None:
        be = vlm_backend(bin_dir)
        if be["kind"] == "none":
            out.append("未找到 llama.cpp 运行时（models/vlm/bin），AI 值班员不可用；"
                       "在 ARM64 上执行 bash .build/fetch_llama_linux.sh cpu")
    return out
