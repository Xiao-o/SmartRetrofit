# -*- coding: utf-8 -*-
"""CI 失败时把日志尾巴发成 commit comment（公开可读，无需 token 下载 artifact/logs）。

用法：python3 .build/scripts/ci_report.py <日志文件> <返回码> [标题]
"""
import json
import os
import sys
import urllib.request


def main() -> int:
    log_path = sys.argv[1] if len(sys.argv) > 1 else ""
    rc = sys.argv[2] if len(sys.argv) > 2 else "?"
    title = sys.argv[3] if len(sys.argv) > 3 else "构建失败"
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    sha = os.environ.get("GITHUB_SHA", "")
    tok = os.environ.get("GITHUB_TOKEN", "")
    body = ""
    if log_path and os.path.exists(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as f:
            body = f.read()[-4000:]
    if not (repo and sha and tok):
        print("缺少 GITHUB_* 环境变量，跳过上报")
        print(body)
        return 0
    text = f"### {title}（rc={rc}）\n\n```\n{body}\n```\n"
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/commits/{sha}/comments",
        data=json.dumps({"body": text[:6000]}).encode("utf-8"),
        headers={
            "Authorization": "token " + tok,
            "Accept": "application/vnd.github+json",
            "User-Agent": "smartretrofit-ci",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print("commit comment:", r.status)
    except Exception as e:
        print("上报失败：", e)
        print(text[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
