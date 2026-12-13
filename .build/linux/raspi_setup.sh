#!/usr/bin/env bash
# 树莓派 4B（Raspberry Pi OS 64 位 Bookworm）一键准备脚本。
#
#   sudo bash .build/linux/raspi_setup.sh            # 装系统依赖 + Python 依赖
#   bash .build/linux/raspi_setup.sh --check         # 只体检，不动系统
#   sudo bash .build/linux/raspi_setup.sh --tune     # 体检 + 给出识别参数建议
#
# 做三件事：
#   1. 装 Qt / OpenCV / ffmpeg 需要的系统库（Bookworm 的 xcb 与 XWayland）
#   2. 用 requirements-linux-pi.txt 装 Python 依赖（headless 版 OpenCV）
#   3. 体检：架构、glibc、Python、内存、散热、onnxruntime provider、模型档位建议
#
# 不做：不装 CUDA（树莓派没有）、不拉 llama.cpp 的 Vulkan 版（V3D 跑不动）、
#       不改 apt 源、不自动改识别参数（只打印建议，参数在「设置」页里点）。
set -euo pipefail

cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
MODE="install"
for a in "$@"; do
  case "$a" in
    --check) MODE="check" ;;
    --tune)  MODE="tune" ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
  esac
done

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# ------------------------------------------------------------ 0. 平台检查
ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ]; then
  echo "✗ 本脚本只用于 aarch64 的树莓派系统。当前 $ARCH"
  echo "  32 位系统（armv7l）不支持：PySide6 与 onnxruntime 都没有 armhf 轮子。"
  echo "  请刷 64 位系统：Raspberry Pi OS (64-bit) 或 Ubuntu 22.04/24.04 arm64。"
  exit 1
fi

MODEL_NAME="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo '未知板卡')"
GLIBC="$(ldd --version | head -1 | grep -oE '[0-9]+\.[0-9]+$' || echo '?')"
PYV="$(python3 -V 2>&1 | awk '{print $2}')"

say "平台"
echo "  板卡   $MODEL_NAME"
echo "  架构   $ARCH　glibc $GLIBC　Python $PYV"
echo "  系统   $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME" || echo '未知')"

python3 - <<'PY' || { echo "✗ 需要 Python 3.9+（Bookworm 自带 3.11）"; exit 1; }
import sys
sys.exit(0 if sys.version_info >= (3, 9) else 1)
PY

# 树莓派 5 比 4B 快 2~3 倍，提示一下档位
if echo "$MODEL_NAME" | grep -qi "raspberry pi 5"; then
  echo "  提示：Pi 5 可以用 yolov8n@640 跑到 3~5 fps。"
elif echo "$MODEL_NAME" | grep -qi "raspberry pi 4"; then
  echo "  提示：Pi 4B 建议 yolov8n@320~416、单路、2~3 fps。"
fi

# ------------------------------------------------------------ 1. 系统依赖
if [ "$MODE" = "install" ]; then
  say "安装系统依赖"
  sudo apt-get update
  # Qt6 的 xcb 平台插件 + XWayland（Bookworm 桌面是 labwc/Wayland，Qt 走 XWayland）
  sudo apt-get install -y --no-install-recommends \
    libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libxcb-xkb1 libgl1 libegl1 libglib2.0-0 libdbus-1-3 \
    libfontconfig1 libgomp1 ffmpeg python3-pip python3-venv git \
    fonts-noto-cjk xvfb || {
      echo "  ⚠ 部分包安装失败，继续（多数只影响字体、录像或无头模式）"
    }

  say "安装 Python 依赖（树莓派版本集）"
  PIP_INDEX="${PIP_INDEX:-}"
  python3 -m pip install --upgrade pip
  if [ -n "$PIP_INDEX" ]; then
    python3 -m pip install -r requirements-linux-pi.txt -i "$PIP_INDEX"
  else
    python3 -m pip install -r requirements-linux-pi.txt
  fi

  say "AI 值班员（可选）"
  echo "  树莓派 4B 上不建议开：3.5 GB 的 GGUF 权重 + llama.cpp 只能跑到"
  echo "  每秒几个 token，一条事件描述要等半分钟以上，而且会挤占识别用的内存。"
  echo "  需要的话仍可执行： bash .build/fetch_llama_linux.sh cpu"
  echo "  （fetch 脚本会挑 CPU 版；Vulkan 版在 Pi 4 的 VideoCore VI 上不可用）"
fi

# ------------------------------------------------------------ 2. 体检
if [ "$MODE" != "install" ] || [ "$MODE" = "install" ]; then
  say "体检"
  python3 - <<'PY'
import os, platform, subprocess, shutil
print("  架构      ", platform.machine(), platform.release())
try:
    import psutil
    vm = psutil.virtual_memory()
    print(f"  内存      {vm.total/1e9:.1f} GB（可用 {vm.available/1e9:.1f} GB）")
    print(f"  CPU       {psutil.cpu_count(logical=True)} 线程")
    la = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    print("  负载      %.2f %.2f %.2f" % la)
except Exception as e:
    print("  psutil    ✗", e)

# 温度 / 是否降频（散热不足是 Pi 跑识别最常见的坑）
for p, label in (("/sys/class/thermal/thermal_zone0/temp", "CPU 温度"),
                 ("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "CPU 频率")):
    try:
        v = int(open(p).read().strip())
        if "temp" in p:
            t = v / 1000.0
            flag = "  ⚠ 超过 80℃ 会降频，加风扇/散热片" if t >= 80 else ""
            print(f"  {label}  {t:.1f} ℃{flag}")
        else:
            print(f"  {label}  {v/1000:.0f} MHz（Pi4 满频 1500 / Pi5 2400）")
    except Exception:
        pass

for name in ("PySide6", "onnxruntime", "cv2", "numpy"):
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
        print("               （纯 CPU，树莓派无 CUDA/NPU，属正常）")
    # 线程数：Pi 4 四核，给 3 线程左右最稳（留一核给解码与界面）
    print("  建议线程   ", max(1, min(3, (os.cpu_count() or 4) - 1)))
except Exception:
    pass

# cv2 是否被装成带 GUI 的版本（会和 PySide6 的 Qt 插件冲突）
try:
    import cv2, glob, site
    qt_in_cv2 = glob.glob(os.path.join(os.path.dirname(cv2.__file__), "qt", "plugins", "*"))
    if qt_in_cv2:
        print("  ⚠ cv2     自带 Qt 插件，可能与 PySide6 冲突（应改用 opencv-python-headless）")
except Exception:
    pass

# 模型档位建议
mdir = "models"
if os.path.isdir(mdir):
    got = [f for f in os.listdir(mdir) if f.endswith(".onnx")]
    print("  模型      ", ", ".join(sorted(got)) or "缺失")
print("  显示器    ", os.environ.get("DISPLAY", "（无，建议无头模式）"))
PY

# ------------------------------------------------------------ 3. 参数建议
say "识别参数建议（在「设置 → 识别」里改）"
echo "  Pi 4B（4 核 A72）：模型 yolov8n.onnx / 输入 320 或 416 / 帧率 2~3 / 关闭分块 tiling"
echo "  Pi 5：             yolov8n.onnx / 640 / 3~5 fps"
echo "  单路视频就够了；两路以上会把 CPU 占满，规则判定会滞后。"
echo
echo "  测速说明：跨线时刻靠相邻帧线性插值，2~3 fps 仍可用（实测 3 fps 误差 <3%），"
echo "  但两条标定线要拉开到「车通过耗时 1.5~3 秒」的距离，太近会落在同一帧里。"

say "下一步"
echo "  源码直接跑：  ./SmartRetrofit.sh"
echo "  无显示器跑：  QT_QPA_PLATFORM=offscreen ./SmartRetrofit.sh   （然后用浏览器开网页工作台）"
echo "  本地打包：    bash .build/build_linux.sh    → dist/SmartRetrofit_x.y.z_raspi_arm64.tar.gz"
echo "  部署手册：    交付/04_文档/树莓派4B部署指南.md"
