#!/usr/bin/env bash
# 从源码直接运行（开发调试用，不打包）。
# 生产环境请用 .build/build_linux.sh 打出的目录。
set -euo pipefail
cd "$(dirname "$0")" || exit 1

PY="${PYTHON:-python3}"
if ! "$PY" -c 'import PySide6, cv2, onnxruntime' >/dev/null 2>&1; then
  echo "依赖不全，先执行： $PY -m pip install -r requirements-linux.txt"
  exit 1
fi

# AI 后端：没有 Linux 版 llama-server 时自动拉一份（CPU 版，约 12 MB）
if [ ! -x "models/vlm/bin/llama-server" ]; then
  echo "未发现 models/vlm/bin/llama-server，AI 值班员将不可用。"
  echo "需要的话执行： bash .build/fetch_llama_linux.sh cpu"
fi

exec "$PY" app/main.py "$@"
