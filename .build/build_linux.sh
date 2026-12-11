#!/usr/bin/env bash
# 在 Ubuntu 64 位上把本程序打包成可直接分发的目录 + tar.gz。
#
# 用法（在项目根目录）：
#   bash .build/build_linux.sh            # 完整：缺 llama 运行时就自动拉一份
#   bash .build/build_linux.sh --no-ai    # 不带 AI 后端（只做识别与推送）
#   bash .build/build_linux.sh --no-fetch # 不联网，只打已有文件
#
# 产物：
#   dist_linux/SmartRetrofit/            运行目录（SmartRetrofit + _internal + models）
#   dist/SmartRetrofit_v1.7.5_ubuntu_x64.tar.gz
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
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
echo " SmartRetrofit $APP_VER  Ubuntu x64 打包"
echo "=============================================="

# ---------------------------------------------------------------- 1. 环境
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "✗ 没找到 python3，先 sudo apt install python3 python3-venv python3-pip"; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || { echo "✗ 需要 Python 3.9 以上，当前 $($PY -V)"; exit 1; }

if ! "$PY" -c 'import PyInstaller' >/dev/null 2>&1; then
  echo "→ 安装 PyInstaller 与依赖"
  "$PY" -m pip install --upgrade pip
  "$PY" -m pip install -r requirements-linux.txt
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
    bash .build/fetch_llama_linux.sh cpu || {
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

for f in 使用手册.md 启动说明.txt 模型说明.md 监控告警客户端.apk SmartRetrofit_Ubuntu部署手册.md; do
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
TAR="dist/SmartRetrofit_${APP_VER}_ubuntu_x64"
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
echo " ✓ 完成"
echo "   运行目录  $OUT  ($SIZE)"
echo "   压缩包    ${TAR}.tar.gz  ($TARSIZE)"
echo "   AI 后端   $([ -x "$OUT/models/vlm/bin/llama-server" ] && echo 已包含 || echo 未包含)"
echo "   冒烟结果  $([ "${SMOKE_OK:-0}" = "1" ] && echo 通过 || echo 失败，见上方日志)"
echo ""
echo " 目标机器首次运行："
echo "   tar -xzf $(basename "${TAR}").tar.gz && cd SmartRetrofit && ./SmartRetrofit.sh"
echo "=============================================="
[ "${SMOKE_OK:-0}" = "1" ] || exit 2
