#!/usr/bin/env bash
# 把构建失败日志提交回仓库的 ci-logs/，公开可读（无需登录、无需 token）。
# 用法：bash .build/scripts/ci_dump_log.sh <日志文件> <x64|arm64>
set +e
LOG="${1:-/tmp/build_out.txt}"
TAG="${2:-unknown}"
[ -f "$LOG" ] || exit 0
mkdir -p ci-logs
tail -400 "$LOG" > "ci-logs/last-fail-${TAG}.txt"
git config user.name "ci-bot"
git config user.email "ci-bot@users.noreply.github.com"
git add -f "ci-logs/last-fail-${TAG}.txt"
git commit -m "ci: ${TAG} 打包失败日志（自动提交，便于排查）[skip ci]" >/dev/null 2>&1 || exit 0
git push origin HEAD:"${GITHUB_REF_NAME:-main}" >/dev/null 2>&1 \
  || git push origin "HEAD:${GITHUB_REF_NAME:-main}"
exit 0
