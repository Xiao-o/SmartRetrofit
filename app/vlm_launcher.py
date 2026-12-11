# -*- coding: utf-8 -*-
"""AI 后端启动器（独立小工具，打包成 onefile）。

为什么需要它
-----------
主程序（PyInstaller onedir + windowed）直接用 CreateProcess 启动
`llama-server.exe` 时，子进程会在进入 main() 之前以 0xC0000005 退出，
日志里一个字节都没有。已排除：显存不足（-ngl 0 同样崩）、参数组合
（逐项实测）、PATH 冲突、UCRT 版本、目录、cwd、creationflags。

实测由 **onefile 引导的进程**再启动它则一切正常。所以把这一步隔离成一个
独立的小 exe：主程序启动它，它启动后端。多一层进程，换稳定性。

用法：vlm_launcher.exe <llama-server 路径> [参数...]
环境变量 SR_VLM_LOG 指定后端日志文件（可选）。
"""
import os
import subprocess
import sys

NO_WIN = 0x08000000 if sys.platform == "win32" else 0


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    args = sys.argv[1:]
    kw = {"stdin": subprocess.DEVNULL, "creationflags": NO_WIN}
    log = os.environ.get("SR_VLM_LOG") or ""
    fh = None
    try:
        if log:
            fh = open(log, "ab", buffering=0)
            kw["stdout"] = fh
        else:
            kw["stdout"] = subprocess.DEVNULL
        kw["stderr"] = subprocess.STDOUT
        p = subprocess.Popen(args, **kw)
        return p.wait()
    except Exception:
        return 3
    finally:
        try:
            if fh:
                fh.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
