#!/usr/bin/env bash
# Jetson Orin（JetPack 6.x / Ubuntu 22.04 / aarch64）一键准备脚本。
#
#   sudo bash .build/linux/jetson_setup.sh          # 装系统依赖 + Python 依赖
#   sudo bash .build/linux/jetson_setup.sh --perf   # 额外切到 MAXN + 锁频（会明显发热）
#   bash .build/linux/jetson_setup.sh --check       # 只体检，不动系统
#
# 做四件事：
#   1. 装 Qt / OpenCV / llama.cpp 需要的系统库
#   2. 用 requirements-linux-arm64.txt 装 Python 依赖（版本按 JetPack 6 的 glibc 2.35 固定）
#   3. 拉 llama.cpp 的 arm64 CPU 版（Vulkan 版可选，见 fetch_llama_linux.sh）
#   4. 打印体检结果：架构、glibc、CUDA、cuDNN、onnxruntime 的 provider、显存/内存
#
# 不做什么：不装 CUDA 驱动、不刷 JetPack、不改 apt 源（这些属于板级初始化）。
set -euo pipefail

cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
MODE="install"
for a in "$@"; do
  case "$a" in
    --perf)  MODE="perf" ;;
    --check) MODE="check" ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
  esac
done

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# ------------------------------------------------------------ 0. 平台检查
ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ]; then
  echo "✗ 本脚本只用于 aarch64（Jetson）。当前 $ARCH —— x86_64 请用 requirements-linux.txt。"
  exit 1
fi
JETSON=0
if [ -f /etc/nv_tegra_release ] || [ -f /etc/nv_boot_control.conf ]; then JETSON=1; fi
GLIBC="$(ldd --version | head -1 | grep -oE '[0-9]+\.[0-9]+$')"

say "平台"
[ "$JETSON" = "1" ] && echo "  Jetson：$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo Tegra)"
echo "  架构 $ARCH　glibc $GLIBC　$(python3 -V 2>&1)"
if python3 - <<'PY'
import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)
PY
then :; else
  echo "✗ Python 3.9+ 必需（PySide6 6.8 的 aarch64 轮子要求 3.9+）"
  exit 1
fi

# ------------------------------------------------------------ 1. 系统依赖
if [ "$MODE" != "check" ]; then
  say "安装系统依赖"
  sudo apt-get update
  # Qt 6 的 xcb 平台插件依赖；ffmpeg 用于录像；libgomp1 给 llama.cpp 的 OpenMP
  sudo apt-get install -y --no-install-recommends \
    libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libxcb-xkb1 libgl1 libegl1 libglib2.0-0 libdbus-1-3 \
    libfontconfig1 libgomp1 libvulkan1 ffmpeg python3-pip python3-venv \
    fonts-noto-cjk || {
      echo "  ⚠ 部分包安装失败，继续（多数只影响字体或录像）"
    }

  say "安装 Python 依赖（ARM64 版本集）"
  # 国内网络可加镜像：-i https://mirrors.aliyun.com/pypi/simple/
  PIP_INDEX="${PIP_INDEX:-}"
  python3 -m pip install --upgrade pip
  if [ -n "$PIP_INDEX" ]; then
    python3 -m pip install -r requirements-linux-arm64.txt -i "$PIP_INDEX"
  else
    python3 -m pip install -r requirements-linux-arm64.txt
  fi

  say "拉取 llama.cpp（ARM64 CPU 版）"
  if [ -x models/vlm/bin/llama-server ]; then
    echo "  已存在，跳过"
  else
    bash .build/fetch_llama_linux.sh cpu || \
      echo "  ⚠ 拉取失败：AI 值班员不可用，识别/报警/推送不受影响"
  fi
fi

# ------------------------------------------------------------ 2. 性能模式
if [ "$MODE" = "perf" ]; then
  say "切到 MAXN（全部核心/最高频）"
  # Orin NX 16GB：mode 0 = MAXN。散热不足时别开，会降频甚至掉电重启。
  sudo nvpmodel -m 0 || echo "  ⚠ nvpmodel 失败（JetPack 5 的编号不同，用 nvpmodel -q 查）"
  sudo jetson_clocks || echo "  ⚠ jetson_clocks 失败"
  nvpmodel -q 2>/dev/null | head -3 || true
fi

# ------------------------------------------------------------ 3. 体检
say "体检"
python3 - <<'PY'
import platform, os, subprocess
print("  架构      ", platform.machine())
try:
    g = subprocess.run(["ldd", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    print("  glibc     ", g.strip())
except Exception:
    pass
try:
    import psutil
    vm = psutil.virtual_memory()
    print(f"  内存      {vm.total/1e9:.1f} GB（可用 {vm.available/1e9:.1f} GB）　"
          f"CPU {psutil.cpu_count(logical=True)} 线程")
except Exception:
    pass
for name in ("PySide6", "onnxruntime", "cv2", "numpy", "PyInstaller"):
    try:
        m = __import__(name)
        print(f"  {name:12s} {getattr(m, '__version__', '?')}")
    except Exception as e:
        print(f"  {name:12s} ✗ {e}")
try:
    import onnxruntime as ort
    p = ort.get_available_providers()
    print("  providers ", p)
    if "CUDAExecutionProvider" not in p:
        print("               （仅 CPU。Jetson 上要 GPU：")
        print("                pip install onnxruntime-gpu --index-url https://pypi.jetson-ai-lab.io/jp6/cu126）")
except Exception:
    pass
cudnn = any(f.startswith("libcudnn.so") for d in ("/usr/lib/aarch64-linux-gnu",)
            for f in (os.listdir(d) if os.path.isdir(d) else []))
print("  cuDNN     ", "已装" if cudnn else "缺失（GPU 推理会失败：sudo apt install libcudnn9-cuda-12）")
PY

[ -x models/vlm/bin/llama-server ] && \
  echo "  llama.cpp  $(models/vlm/bin/llama-server --version 2>&1 | head -1)" || \
  echo "  llama.cpp  缺失（models/vlm/bin/llama-server）"

say "下一步"
echo "  打包：  bash .build/build_linux.sh"
echo "  跑源码：./SmartRetrofit.sh"
echo "  说明：  Jetson 部署手册见 交付/04_文档/SmartRetrofit_Jetson部署手册.md"
