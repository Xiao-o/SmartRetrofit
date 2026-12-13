#!/usr/bin/env bash
# 拉取 llama.cpp 的 Linux 运行时（llama-server + libggml*.so）
# 放到 models/vlm/bin，供 spec 打进 _internal、也供现网直接使用。
#
# 用法：
#   .build/fetch_llama_linux.sh              # 自动取最新发布的 Vulkan 版（有独显时更快）
#   .build/fetch_llama_linux.sh cpu          # 只要 CPU 版（体积小一半，兼容性最好）
#   .build/fetch_llama_linux.sh b7123 vulkan # 指定版本
#
# 版本必须够新：Qwen3-VL 的多模态投影要到 b6xxx 之后才支持，
# 太老的 llama-server 会报 "unknown model architecture"。
#
# 架构：按 uname -m 自动选 x64 / arm64 包。Jetson（aarch64）上注意两点：
#   1) 官方 CUDA 预编译包是 CUDA 13.x，JetPack 6 自带的 CUDA 是 12.6，
#      直接下 cuda 包会报 cudart 版本不匹配 → Jetson 请用 cpu 或 vulkan；
#   2) 想用 CUDA 加速就在板子上自编译（见 Jetson 部署手册第 6 节），
#      产物同样放进 models/vlm/bin 即可，打包脚本只看这个目录。
set -euo pipefail

# ---------------------------------------------------------------- 架构
case "$(uname -m)" in
  x86_64|amd64)          SUF="x64" ;;
  aarch64|arm64|armv8*)  SUF="arm64" ;;
  *) echo "✗ 不支持的架构：$(uname -m)（仅支持 x86_64 / aarch64）" >&2; exit 1 ;;
esac

IS_JETSON=0
if [ -f /etc/nv_tegra_release ] || [ -f /etc/nv_boot_control.conf ]; then IS_JETSON=1; fi

VARIANT="${1:-auto}"
TAG="${2:-}"

# 兼容老写法：第一个参数直接给 bNNNN 时视为版本号
case "$VARIANT" in
  b[0-9]*) TAG="$VARIANT"; VARIANT="auto" ;;
esac

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
DEST="$ROOT/models/vlm/bin"
mkdir -p "$DEST"

need() { command -v "$1" >/dev/null 2>&1 || { echo "缺少命令：$1（apt install $2）" >&2; exit 1; }; }
need curl curl

if [ -z "$TAG" ]; then
  echo "→ 查询 llama.cpp 最新带二进制的版本…"
  # 不能读 /releases/latest：那个接口返回的是语义化版本（v1.1.x），
  # 里面只挂一个 nightly-tag.txt，根本没有编译产物。
  # 真正的预编译包在 bNNNN 这种 nightly release 上，所以往下翻列表，
  # 取第一个 b 开头的 tag（列表按发布时间倒序）。
  TAG="$(curl -fsSL "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=20" \
        | grep -oE '"tag_name"[[:space:]]*:[[:space:]]*"b[0-9]+"' \
        | head -1 | sed -E 's/.*"(b[0-9]+)".*/\1/')" || true
  if [ -z "$TAG" ]; then
    echo "✗ 查不到带二进制的版本（GitHub API 被限流或断网）。请显式指定，例如：" >&2
    echo "   $0 b7123 vulkan" >&2
    exit 1
  fi
fi
echo "   版本：$TAG"
echo "   架构：$SUF$( [ "$IS_JETSON" = "1" ] && echo "（NVIDIA Jetson）")"

if [ "$IS_JETSON" = "1" ]; then
  if [ "$VARIANT" = "cuda" ]; then
    echo "   ⚠ 官方 CUDA 预编译包基于 CUDA 13.x，而 JetPack 6 是 CUDA 12.6，"
    echo "     直接下载会报 cudart 版本不匹配。Jetson 请改用：$0 cpu 或 $0 vulkan"
    exit 1
  fi
  echo "   提示：Jetson 上 Vulkan 走核显（Orin 的 GPU），CPU 版最稳；"
  echo "         CUDA 版需在板子上自编译，见 Jetson 部署手册。"
fi

# 选包：auto 优先 Vulkan（独显加速），没有就退 CPU 版
# 注意扩展名是 .tar.gz，不是 .zip（旧版本曾用 zip，现已统一为 tar.gz）
EXT="tar.gz"
pick_asset() {
  if [ "$VARIANT" = "cpu" ]; then
    echo "llama-${TAG}-bin-ubuntu-${SUF}.${EXT}"
  elif [ "$VARIANT" = "vulkan" ]; then
    echo "llama-${TAG}-bin-ubuntu-vulkan-${SUF}.${EXT}"
  else
    echo "llama-${TAG}-bin-ubuntu-vulkan-${SUF}.${EXT}"
  fi
}

ASSET="$(pick_asset)"
URL="https://github.com/ggml-org/llama.cpp/releases/download/${TAG}/${ASSET}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "→ 下载 $ASSET"
if ! curl -fL --retry 3 --connect-timeout 15 -o "$TMP/pack.tgz" "$URL"; then
  if [ "$VARIANT" = "auto" ]; then
    echo "   Vulkan 包下载失败，退回 CPU 版"
    ASSET="llama-${TAG}-bin-ubuntu-${SUF}.${EXT}"
    URL="https://github.com/ggml-org/llama.cpp/releases/download/${TAG}/${ASSET}"
    curl -fL --retry 3 --connect-timeout 15 -o "$TMP/pack.tgz" "$URL"
  else
    echo "✗ 下载失败：$URL" >&2
    exit 1
  fi
fi

echo "→ 解包"
mkdir -p "$TMP/x"
tar -xzf "$TMP/pack.tgz" -C "$TMP/x"

# 压缩包里可能是一层 build/bin 目录，也可能直接平铺，两种都兼容
BIN="$(find "$TMP/x" -type f -name 'llama-server' | head -1)"
if [ -z "$BIN" ]; then
  echo "✗ 包里没找到 llama-server" >&2
  exit 1
fi
SRC_DIR="$(dirname "$BIN")"

# 只搬 llama-server 与它自己的 .so，不碰 Windows 时代的 dll/exe
# 用 cp -a：上游 tar 包里 libllama.so.1 是指向 libllama.so.1.1.1 的软链，
# 若只按 -type f 匹配，真文件会被拷走而软链丢失，llama-server 一启动就
# 报 "error while loading shared libraries: libllama.so.1"。
find "$SRC_DIR" -maxdepth 1 \( -name 'llama-server' -o -name 'lib*.so*' \) \
  -exec cp -af {} "$DEST/" \;
chmod 755 "$DEST/llama-server" 2>/dev/null || true

# 软链完整性自检：必须能顺着 .so.1 找到真文件
for l in "$DEST"/lib*.so.*; do
  [ -L "$l" ] || continue
  [ -e "$l" ] || { echo "✗ 软链断了：$l → $(readlink "$l")" >&2; exit 1; }
done

# 依赖检查：缺什么直接说清 apt 包名，别等到现场黑屏
echo "→ 检查运行依赖"
MISSING=0
for so in $(LD_LIBRARY_PATH="$DEST" ldd "$DEST/llama-server" 2>/dev/null | awk '/not found/{print $1}'); do
  MISSING=1
  case "$so" in
    libgomp*)   echo "   缺 $so → sudo apt install libgomp1" ;;
    libvulkan*) echo "   缺 $so → sudo apt install libvulkan1（Vulkan 版需要，显卡驱动也要装好）" ;;
    libstdc++*) echo "   缺 $so → sudo apt install libstdc++6" ;;
    *)          echo "   缺 $so → 用 apt-file search $so 查对应包" ;;
  esac
done
[ "$MISSING" = "0" ] && echo "   依赖齐全"

# ABI 自检：官方包在新版 Ubuntu 上构建，glibc 要求可能高于本机。
# Jetson（Ubuntu 22.04 / glibc 2.35）如果拿到用 glibc 2.39 构建的包，
# 会直接报 "version `GLIBC_2.38' not found"，此时只能自编译。
if ! LD_LIBRARY_PATH="$DEST" timeout 15 "$DEST/llama-server" --version \
       >"$TMP/ver.txt" 2>&1; then
  if grep -q "GLIBC_" "$TMP/ver.txt"; then
    echo ""
    echo "✗ 这个预编译包要求的 glibc 比本机新，跑不起来："
    grep -m2 "GLIBC_" "$TMP/ver.txt" | sed 's/^/   /'
    echo "   本机 glibc：$(ldd --version | head -1 | grep -oE '[0-9]+\.[0-9]+$')"
    echo ""
    echo "   Jetson 上用 CPU/Vulkan 版通常没问题；若仍报错，请在板子上自编译："
    echo "     git clone --depth 1 https://github.com/ggml-org/llama.cpp && cd llama.cpp"
    echo "     cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=87"
    echo "     cmake --build build -j\$(nproc) --target llama-server"
    echo "     cp build/bin/llama-server build/bin/lib*.so* ../models/vlm/bin/"
    exit 1
  fi
  if grep -qi "illegal instruction" "$TMP/ver.txt"; then
    echo "✗ 该二进制与当前 CPU 不兼容（illegal instruction）" >&2
    exit 1
  fi
  # --version 不被支持时也会非零退出，此时只打警告，不阻断流程
  echo "   ⚠ 版本自检未通过（可能只是该版本不支持 --version），继续"
fi

echo ""
echo "✓ 已就位：$DEST"
ls -la "$DEST" | sed -n '1,12p'
echo ""
echo "下一步："
echo "  本机直接跑源码   ./SmartRetrofit.sh"
echo "  打包成目录     bash .build/build_linux.sh"
