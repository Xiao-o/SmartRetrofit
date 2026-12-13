#!/usr/bin/env bash
# 在 Linux 上把本程序打包成可直接分发的目录 + tar.gz。
# 支持 x86_64 与 aarch64（含 NVIDIA Jetson Orin 系列），架构由 uname -m 自动判定。
#
# 用法（在项目根目录）：
#   bash .build/build_linux.sh            # 完整：缺 llama 运行时就自动拉一份
#   bash .build/build_linux.sh --no-ai    # 不带 AI 后端（只做识别与推送）
#   bash .build/build_linux.sh --no-fetch # 不联网，只打已有文件
#
# 产物：
#   dist_linux/SmartRetrofit/            运行目录（SmartRetrofit + _internal + models）
#   dist/SmartRetrofit_x.y.z_ubuntu_x64.tar.gz（x86_64）
#   dist/SmartRetrofit_x.y.z_ubuntu_arm64.tar.gz（aarch64 服务器/鲲鹏/Jetson）
#   dist/SmartRetrofit_x.y.z_raspi_arm64.tar.gz（树莓派：自动改用 requirements-linux-pi.txt）
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

# ---------------------------------------------------------------- 架构
case "$(uname -m)" in
  x86_64|amd64)          SUF="x64";   PYARCH="x86_64" ;;
  aarch64|arm64|armv8*)  SUF="arm64"; PYARCH="aarch64" ;;
  *) echo "✗ 不支持的架构：$(uname -m)（仅支持 x86_64 / aarch64）"; exit 1 ;;
esac
IS_JETSON=0
if [ -f /etc/nv_tegra_release ] || [ -f /etc/nv_boot_control.conf ]; then IS_JETSON=1; fi

APP_VER="$(python3 - <<'PY'
import re, pathlib
s = pathlib.Path('app/config.py').read_text(encoding='utf-8')
m = re.search(r'APP_VER\s*=\s*"([^"]+)"', s)
print(m.group(1) if m else "unknown")
PY
)"

WITH_AI=1
FETCH=1
for a in "$@"; do
  case "$a" in
    --no-ai)    WITH_AI=0 ;;
    --no-fetch) FETCH=0 ;;
    -h|--help)  sed -n '2,14p' "$0"; exit 0 ;;
  esac
done

echo "=============================================="
echo " SmartRetrofit $APP_VER  Linux $SUF 打包"
[ "$IS_JETSON" = "1" ] && echo " 平台：NVIDIA Jetson（$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo Tegra)）"
echo "=============================================="

# ---------------------------------------------------------------- 1. 环境
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "✗ 没找到 python3，先 sudo apt install python3 python3-venv python3-pip"; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || { echo "✗ 需要 Python 3.9 以上，当前 $($PY -V)"; exit 1; }

# ARM64 与 x86_64 的版本约束不同：PySide6 的 aarch64 wheel 到 6.8.0.2 还是
# manylinux_2_31，6.9 起跳到 manylinux_2_39（= Ubuntu 24.04），
# Jetson（Ubuntu 22.04，glibc 2.35）只能用 6.8.x。所以两套依赖分开维护。
# 树莓派再单独一份：没有 CUDA、opencv 用 headless（避免和 PySide6 的 Qt 插件打架）。
REQ="requirements-linux.txt"
IS_PI=0
if [ -f /proc/device-tree/model ] && grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; then
  IS_PI=1
fi
if [ "$SUF" = "arm64" ] && [ "$IS_PI" = "1" ] && [ -f "requirements-linux-pi.txt" ]; then
  REQ="requirements-linux-pi.txt"
elif [ "$SUF" = "arm64" ] && [ -f "requirements-linux-arm64.txt" ]; then
  REQ="requirements-linux-arm64.txt"
fi

if ! "$PY" -c 'import PyInstaller' >/dev/null 2>&1; then
  echo "→ 安装 PyInstaller 与依赖（$REQ）"
  "$PY" -m pip install --upgrade pip
  "$PY" -m pip install -r "$REQ"
fi

# 关键库自检：aarch64 上 PySide6 / onnxruntime 的 wheel 版本与 glibc 强绑定，
# 装错版本在这里就报清楚，别等 PyInstaller 打了 20 分钟才失败。
if ! "$PY" - <<'PYCHK'
import platform, subprocess, sys
ok = True
try:
    import PySide6
    print(f"   PySide6 {PySide6.__version__}")
except Exception as e:
    ok = False
    print(f"   ✗ PySide6 不可用：{e}")
    if platform.machine() in ("aarch64", "arm64"):
        print("     ARM64 请用 6.8.0.2（Ubuntu 22.04/Jetson）或 6.9+（Ubuntu 24.04）")
try:
    import onnxruntime as ort
    print(f"   onnxruntime {ort.__version__}  providers={ort.get_available_providers()}")
except Exception as e:
    ok = False
    print(f"   ✗ onnxruntime 不可用：{e}")
try:
    gl = subprocess.run(["ldd", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    print(f"   {gl.strip()}")
except Exception:
    pass
sys.exit(0 if ok else 1)
PYCHK
then
  echo "✗ 依赖不完整，先 pip install -r $REQ"
  exit 1
fi

# Qt 在 Linux 上跑起来还依赖一批系统库，缺了会报 "could not load the Qt platform plugin xcb"
echo "→ 检查 Qt 运行依赖（缺就提示，不自动 sudo）"
MISS=""
for lib in libxcb-cursor.so.0 libxkbcommon-x11.so.0 libxcb-icccm.so.4 libxcb-image.so.0 \
           libxcb-keysyms.so.1 libxcb-randr.so.0 libxcb-render-util.so.0 libxcb-shape.so.0 \
           libxcb-xinerama.so.0 libxcb-xkb.so.1 libGL.so.1 libEGL.so.1; do
  if ! ldconfig -p 2>/dev/null | grep -q "$lib"; then MISS="$MISS $lib"; fi
done
if [ -n "$MISS" ]; then
  echo "   ⚠ 缺少：$MISS"
  echo "   安装： sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 \\"
  echo "          libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 \\"
  echo "          libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libgl1 libegl1"
  echo "   （打包本身不受影响，但目标机器必须有这些包才能启动）"
fi

# ---------------------------------------------------------------- 2. AI 运行时
if [ "$WITH_AI" = "1" ]; then
  if [ -x "models/vlm/bin/llama-server" ]; then
    echo "→ 已有 Linux 版 llama-server，跳过下载"
  elif [ "$FETCH" = "1" ]; then
    bash .build/fetch_llama_linux.sh "${SR_LLAMA_VARIANT:-cpu}" || {
      echo "⚠ 拉取 llama.cpp 失败：本次产物不含 AI 值班员后端（识别/推送不受影响）"
      WITH_AI=0
    }
  else
    echo "⚠ 没有 models/vlm/bin/llama-server，且指定了 --no-fetch，产物不含 AI 后端"
    WITH_AI=0
  fi
fi

# ---------------------------------------------------------------- 3. 打包
echo "→ PyInstaller 打包"
rm -rf build_linux dist_linux
"$PY" -m PyInstaller SmartRetrofitLinux.spec --noconfirm \
      --distpath dist_linux --workpath build_linux

OUT="dist_linux/SmartRetrofit"
[ -d "$OUT" ] || { echo "✗ 打包失败，没有产物目录"; exit 1; }

# ---------------------------------------------------------------- 4. 补资源
echo "→ 拷贝资源与脚本"
mkdir -p "$OUT/models"
# 模型目录（YOLO / 车牌）已在 spec 里打进 _internal，这里补上可独立替换的一份，
# 与 Windows 版"models 放程序目录"的习惯保持一致。
if [ -d "models" ]; then
  cp -r models/. "$OUT/models/" 2>/dev/null || true
  rm -rf "$OUT/models/vlm"
fi
# VLM 权重体积 3.5 GB，不进 tar，现场由向导下载或人工拷贝
mkdir -p "$OUT/models/vlm"

for f in 使用手册.md 启动说明.txt 模型说明.md 监控告警客户端.apk \
         SmartRetrofit_Ubuntu部署手册.md SmartRetrofit_Jetson部署手册.md; do
  [ -f "$f" ] && cp -f "$f" "$OUT/" || true
done
[ -f ".build/linux/开放防火墙端口.sh" ] && cp -f ".build/linux/开放防火墙端口.sh" "$OUT/" && chmod 755 "$OUT/开放防火墙端口.sh"
[ -f ".build/linux/SmartRetrofit.desktop" ] && cp -f ".build/linux/SmartRetrofit.desktop" "$OUT/"

# 启动脚本：双击可运行、终端里也能跑
cat > "$OUT/SmartRetrofit.sh" <<'SH'
#!/usr/bin/env bash
# 启动本程序。参数会原样透传给主程序（例如 --reset-wizard）。
cd "$(dirname "$0")" || exit 1
export QT_AUTO_SCREEN_SCALE_FACTOR=1
exec ./SmartRetrofit "$@"
SH
chmod 755 "$OUT/SmartRetrofit.sh" "$OUT/SmartRetrofit" 2>/dev/null || true

# 权限：llama-server 与 .so 必须有可执行/可读位
[ -f "$OUT/models/vlm/bin/llama-server" ] && chmod 755 "$OUT/models/vlm/bin/llama-server"
find "$OUT/_internal/models/vlm/bin" -maxdepth 1 -name 'llama-server' -exec chmod 755 {} \; 2>/dev/null || true
find "$OUT/_internal/models/vlm/bin" -maxdepth 1 -name 'lib*.so*' -exec chmod 644 {} \; 2>/dev/null || true

# ---------------------------------------------------------------- 5. 打 tar
echo "→ 打压缩包"
mkdir -p dist
TAR="dist/SmartRetrofit_${APP_VER}_ubuntu_${SUF}"
# 树莓派单独命名，免得和 Jetson/鲲鹏那份 ubuntu_arm64 混在一起（glibc 基线不同）
# 注意：不能写成 `[ cond ] && var=...`，set -e 下条件为假会让整个脚本退出
if [ "$IS_PI" = "1" ]; then
  TAR="dist/SmartRetrofit_${APP_VER}_raspi_${SUF}"
fi
if [ "$WITH_AI" = "1" ]; then TAR="${TAR}_ai"; fi
tar -C dist_linux -czf "${TAR}.tar.gz" SmartRetrofit 2>/dev/null || \
  tar -C dist_linux --exclude='models/vlm/*.gguf' -czf "${TAR}.tar.gz" SmartRetrofit

# ---------------------------------------------------------------- 6. 自检
# 无头跑 8 秒：能活下来说明 Qt 平台插件、onnxruntime、模型文件都加载成功；
# 秒退就是依赖没装齐，直接在这里暴露，不要等用户双击才发现。
echo "→ 冒烟自检（offscreen，8 秒）"
SMOKE_LOG="$(mktemp)"
QT_QPA_PLATFORM=offscreen "$OUT/SmartRetrofit" >"$SMOKE_LOG" 2>&1 &
SPID=$!
sleep 8
if kill -0 "$SPID" 2>/dev/null; then
  kill "$SPID" 2>/dev/null || true
  wait "$SPID" 2>/dev/null || true
  echo "   ✓ 主程序启动正常"
  SMOKE_OK=1
else
  echo "   ✗ 主程序启动即退出，日志："
  sed -n '1,20p' "$SMOKE_LOG" | sed 's/^/     /'
  SMOKE_OK=0
fi
rm -f "$SMOKE_LOG"

SIZE="$(du -sh "$OUT" | cut -f1)"
TARSIZE="$(du -h "${TAR}.tar.gz" | cut -f1)"
echo ""
echo "=============================================="
echo " ✓ 完成（Linux $SUF）"
echo "   运行目录  $OUT  ($SIZE)"
echo "   压缩包    ${TAR}.tar.gz  ($TARSIZE)"
echo "   AI 后端   $([ -x "$OUT/models/vlm/bin/llama-server" ] && echo 已包含 || echo 未包含)"
echo "   冒烟结果  $([ "${SMOKE_OK:-0}" = "1" ] && echo 通过 || echo 失败，见上方日志)"
if [ "$IS_JETSON" = "1" ]; then
  echo "   Jetson    llama-server 后端：$( (cd "$OUT/models/vlm/bin" 2>/dev/null && ls libggml-*.so* 2>/dev/null | tr '\n' ' ') || echo 无)"
fi
echo ""
echo " 目标机器首次运行："
echo "   tar -xzf $(basename "${TAR}").tar.gz && cd SmartRetrofit && ./SmartRetrofit.sh"
echo "=============================================="
[ "${SMOKE_OK:-0}" = "1" ] || exit 2
