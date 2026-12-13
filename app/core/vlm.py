"""离线多模态行为理解：本地 llama.cpp（llama-server）+ Qwen3-VL-4B。

分工原则
--------
YOLO 负责"画面里有没有东西"——每路每 0.2 秒一次，快、省、只看框；
VLM 负责"到底发生了什么"——只在有事时被唤醒，慢、贵、但能读懂语义。

这样 6GB 显存才够用：YOLO 常驻显存，VLM 只在触发时占几秒。

全部本地推理，不联网：权重在 models/vlm 下，进程间只走 127.0.0.1。
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..sysenv import (IS_WIN, LAUNCHER_EXE, NO_WINDOW, SERVER_EXE,
                      image_alive, kill_image, library_env, spawn_kwargs)

# Windows 下藏掉子进程黑框（Linux 恒为 0，留着只是少写一处分支）
_CREATE_NO_WINDOW = NO_WINDOW

# 行为分级（与 SEVERITY 对齐，便于直接写进事件表）
LEVELS = {"normal": "正常", "attention": "关注", "alert": "报警"}
LEVEL_SEV = {"alert": "critical", "attention": "warning", "normal": "info"}
LEVEL_RANK = {"normal": 0, "attention": 1, "alert": 2}


# ------------------------------------------------------------------ 提示词

PROMPT_SCENE = (
    "你是一个监控值守员，正在看一路实时画面。用一句话说出你看到了什么，"
    "不超过 30 个字，只描述画面里真实存在的人和物，不要推测画面外的信息。"
    "如果画面里没有人，就直接说场景（例如“空走廊，无人”）。"
)

PROMPT_BEHAVIOR = """你是安防监控的值班员，正在看一路监控画面。请判断画面中人员的行为是否需要干预。

严格只输出一个 JSON 对象，不要输出任何其它文字、不要用 markdown 代码块：
{"behavior":"谁在做什么，30字以内，写清人数、衣着颜色、位置","detail":"关键细节，35字以内：朝向、动作、与车/围栏/门口的关系","risk":"normal 或 attention 或 alert","reason":"判断依据，15字以内，说清靠什么看出来的","people":人数整数}

写作要求：
- 有几个人就分别写清各自在做什么，不要笼统写"行人"。
- 位置要落地：在画面左/中/右、路边/马路中间/门口/车旁。
- 只写你确实看到的东西，看不清就说看不清，不要编造车牌、时间、身份。

risk 的判定标准：
- normal：正常通行、等车、上下车、排队、路边行走、驻留作业，都算正常。街上有多人各自走路**不是**聚集
- attention：同一个目标原地徘徊反复折返、长时间滞留不动、翻越围栏、进入禁区边缘、攀爬、多人围拢成一圈
- alert：倒地、打斗、拖拽、持械、明火、翻越入侵后快速移动、有人被遮盖口鼻

判断原则：**先看有没有"人跟环境不相称"的动作**（钻、翻、爬、躺、蹲在车道上），
再看人数。人多的正常街道、公交站、候车队伍一律给 normal。
实在说不清哪里不对，就给 normal；只有看到明确的危险动作才给 alert。
画面里没人就输出 risk=normal、people=0。"""

PROMPT_NIGHT = """这是一张夜间红外/低照度监控画面。判断是否有需要人工处置的情况。

严格只输出一个 JSON 对象，不要输出其它文字：
{"behavior":"谁在做什么，30字以内，写清人数、位置、睡姿","detail":"关键细节，35字以内：在床的位置、朝向、四肢姿态、被子覆盖","risk":"normal 或 attention 或 alert","reason":"判断依据，15字以内","people":人数整数}

关注：有人靠近床边/婴儿床、口鼻被被褥遮盖、长时间无动作、异常体位。没有异常就给 normal。"""

PROMPTS = {"scene": PROMPT_SCENE, "behavior": PROMPT_BEHAVIOR, "night": PROMPT_NIGHT}


# ------------------------------------------------------------------ 进程管理

class VlmServer:
    """llama-server 子进程的生命周期。一个实例只服务一个模型。"""

    def __init__(self, vlm_dir: Path, port: int = 8137,
                 model: str = "", mmproj: str = "", ngl: int = 99,
                 ctx: int = 4096, threads: int = 0,
                 on_log: Optional[Callable[[str, str], None]] = None):
        # 必须是绝对路径：Popen 会先把 cwd 切到 self.dir，
        # 若可执行文件路径是相对的，切换后就会按新 cwd 解析而找不到文件。
        self.dir = Path(vlm_dir).resolve()
        self.port = int(port)
        self.model = model or ""
        self.mmproj = mmproj or ""
        self.ngl = int(ngl)
        self.ctx = int(ctx)
        self.threads = int(threads) or max(2, (os.cpu_count() or 4) - 2)
        self.on_log = on_log or (lambda m, lv="info": None)
        self.proc: Optional[subprocess.Popen] = None
        self.log_file: Optional[Path] = None
        self._logfh = None
        self._lock = threading.Lock()
        self.state = "stopped"          # stopped | starting | ready | failed
        self.err = ""
        self._last_line = ""
        # 启动失败时的自动换路重试（见 _plan）：记下最后一次的退出码与日志尾巴，
        # 全部失败后写进 err，界面和日志里都能看到到底死在哪一步。
        self.attempt = 0
        self._last_code = None
        self._last_tail = ""
        self._stopped = threading.Event()
        self._detached = False
        self._booting = False

    # -- 路径 ----------------------------------------------------------
    @property
    def bin_path(self) -> Path:
        """优先进程目录下的 bin；没有就用打包进 _internal 的那份。

        这样"只拷 exe 目录、不拷 models/vlm/bin"的机器也能跑 AI——
        权重由首次运行向导下载，后端随包自带，少一道人工拷贝。
        """
        dirs = [self.dir / "bin"]
        try:
            from ..config import res_dir
            r = res_dir() / "models" / "vlm" / "bin"
            if r.resolve() not in [d.resolve() for d in dirs]:
                dirs.append(r)
        except Exception:
            pass
        for d in dirs:
            for name in ("llama-server.exe", "llama-server"):
                p = d / name
                if p.exists():
                    return p
        return self.dir / "bin" / SERVER_EXE

    @property
    def model_path(self) -> Path:
        p = Path(self.model)
        if p.is_absolute():
            return p
        return (self.dir / self.model).resolve()

    @property
    def mmproj_path(self) -> Path:
        p = Path(self.mmproj)
        if p.is_absolute():
            return p
        return (self.dir / self.mmproj).resolve()

    @property
    def launcher(self) -> Optional[Path]:
        """后端启动器。单文件版里先从解包目录复制到数据目录再用。

        为什么不直接用 _MEIPASS 里那份：启动器本身也是 onefile，套一层
        onefile 解包在单文件版里会多一次 11 MB 解包，还容易被安全软件拦。
        复制到数据目录只做一次，之后就是普通文件。
        """
        try:
            import shutil
            from ..config import app_dir, res_dir, storage_root
            if not IS_WIN:
                # Linux 直接 Popen 也能拿到 PID 与进程组，不需要中间层启动器
                return None
            src = res_dir() / LAUNCHER_EXE
            dst = storage_root() / LAUNCHER_EXE
            try:
                if src.exists() and not dst.exists():
                    tmp = dst.with_name(LAUNCHER_EXE + ".part")
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dst)
            except Exception:
                pass
            for p in (app_dir() / LAUNCHER_EXE, dst, src):
                if p.exists():
                    return p
            return None
        except Exception:
            return None

    def available(self) -> bool:
        return self.bin_path.exists() and self.model_path.exists()

    def probe(self) -> dict:
        """不启动进程，先看文件齐不齐，给界面一个明确说法。"""
        bin_ok = self.bin_path.exists()
        m_ok = self.model_path.exists()
        p_ok = self.mmproj_path.exists()
        size_gb = (self.model_path.stat().st_size / 1e9) if m_ok else 0.0
        miss: List[str] = []
        if not bin_ok:
            miss.append(f"推理后端 {self.bin_path.name}")
        if not m_ok:
            miss.append(f"模型权重 {self.model_path.name}")
        if not p_ok:
            miss.append(f"视觉投影 {self.mmproj_path.name}")
        return {"bin": bin_ok, "model": m_ok, "mmproj": p_ok,
                "size_gb": round(size_gb, 2), "missing": miss,
                "ready": bin_ok and m_ok and p_ok}

    # -- HTTP ----------------------------------------------------------
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def health(self, timeout: float = 2.0) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base}/health", timeout=timeout) as r:
                return r.status == 200 and b"ok" in r.read(200)
        except Exception:
            return False

    def _port_busy(self) -> bool:
        import socket
        s = socket.socket()
        s.settimeout(0.4)
        try:
            return s.connect_ex(("127.0.0.1", self.port)) == 0
        except Exception:
            return False
        finally:
            try:
                s.close()
            except Exception:
                pass

    def _pick_port(self) -> int:
        """端口被别的程序占了就往后挪，不要抢。"""
        base = self.port
        for i in range(20):
            p = base + i
            try:
                import socket
                s = socket.socket()
                s.setsockopt(__import__("socket").SOL_SOCKET,
                             __import__("socket").SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", p))
                s.close()
                self.port = p
                return p
            except Exception:
                continue
        return base

    def _kill_stale(self) -> None:
        """清掉上次没退干净的 llama-server。

        不清理的后果很实际：遗留进程抱着 2.5 GB 模型和显存不放，新进程再起一个
        就在初始化阶段被秒杀——现场表现正是"点了启动立刻失败、日志一个字都没有"。
        只按进程名杀 llama-server，不碰用户的其它程序。
        """
        try:
            if kill_image(SERVER_EXE):
                self.on_log("已清理上次残留的后端进程（释放显存）", "warn")
                time.sleep(0.8)
        except Exception:
            pass

    # -- 启动失败的自动换路 ---------------------------------------------
    def _plan(self) -> List[dict]:
        """一条路走不通就换下一条。

        实测：打包环境里后端偶发在 Vulkan 初始化阶段被直接杀掉
        （exit=5 / 0xC0000005，连日志都没有）。这类失败是"这一次"的问题，
        换端口、绕开启动器、或退回 CPU 往往立刻就好，模型本身没坏。
        比赛现场不能让人守着反复点按钮，所以这里全自动。

        Linux 没有 Job 对象与 process mitigation 那套问题，也不需要脱壳启动器，
        三条路（显卡 / 换端口 / 纯 CPU）足够；多出来那一步只会拖慢失败判定。
        """
        if not IS_WIN:
            # ARM64（Jetson）上官方预编译的 ubuntu-arm64 包是纯 CPU 后端，
            # 传 -ngl 99 它只会回一句 "not compiled with GPU offload" 然后照旧跑 CPU，
            # 但会白枚举一次 Vulkan 设备。按 bin 里实际的 libggml-* 判断能力，
            # 纯 CPU 后端直接把 ngl 设 0。
            try:
                from .archinfo import vlm_backend
                _be = vlm_backend(self.bin_path.parent)
                _gpu = _be.get("kind") in ("vulkan", "cuda")
            except Exception:
                _gpu = True
            _ngl = self.ngl if _gpu else 0
            return [
                {"note": "显卡加速" if _gpu else "CPU 推理", "ngl": _ngl,
                 "port": self.port, "wrap": False},
                {"note": "换端口", "ngl": _ngl, "port": self.port + 3,
                 "wrap": False},
                {"note": "纯 CPU 兜底", "ngl": 0, "port": self.port + 6,
                 "wrap": False, "cpu": True},
            ]
        return [
            {"note": "显卡加速", "ngl": self.ngl, "port": self.port, "wrap": True,
             "shell": True},
            {"note": "换端口", "ngl": self.ngl, "port": self.port + 3, "wrap": True,
             "shell": True},
            {"note": "绕开启动器", "ngl": self.ngl, "port": self.port + 6, "wrap": False,
             "shell": True},
            {"note": "纯 CPU 兜底", "ngl": 0, "port": self.port + 9, "wrap": True,
             "cpu": True},
        ]

    def _free_port(self, base: int) -> int:
        import socket
        for p in range(base, base + 20):
            try:
                s = socket.socket()
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", p))
                s.close()
                return p
            except Exception:
                continue
        return base

    def _log_tail(self, n: int = 4) -> str:
        """取日志最后几行，跳过我们自己写的 # 横幅，好分辨"是没输出还是没启动"。"""
        try:
            if not (self.log_file and self.log_file.exists()):
                return ""
            txt = self.log_file.read_text(encoding="utf-8", errors="ignore")
            rows = [r.strip() for r in txt.splitlines()
                    if r.strip() and not r.lstrip().startswith("#")]
            return " / ".join(rows[-n:])
        except Exception:
            return ""

    def _spawn(self, sp: dict) -> bool:
        """按一条启动方案拉起后端，成功返回 True（只负责拉起，不负责等就绪）。"""
        args = [
            str(self.bin_path),
            "-m", str(self.model_path),
            "--mmproj", str(self.mmproj_path),
            "-ngl", str(sp["ngl"]),
            "-c", str(self.ctx),
            "-t", str(self.threads),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-np", "1",
            "--no-webui",
        ]
        # 只加 CREATE_NO_WINDOW。带上 CREATE_NEW_PROCESS_GROUP 时后端
        # 在无控制台父进程下更容易异常退出，这一组合已在打包环境复现过。
        flags = _CREATE_NO_WINDOW

        # PATH / LD_LIBRARY_PATH 交给 sysenv.library_env 统一处理：
        # Windows 必须只给系统目录 + 自己的 bin（_internal 里 UPX 过的
        # ucrtbase.dll 被按名命中会让后端在 main() 之前 0xC0000005 退出）；
        # Linux 则要把 bin 目录放进 LD_LIBRARY_PATH 才找得到 libggml*.so。
        env = library_env(self.bin_path.parent)

        # 日志改成追加打开：每次重试都在同一份文件后面接一段，前几次的死因留得住。
        # 管道不行——崩溃时管道里的内容来不及读，"无输出"就失去了排查价值。
        try:
            from ..config import LOG_DIR
            self.log_file = LOG_DIR / "vlm-server.log"
            if self._logfh is None:
                self._logfh = open(self.log_file, "ab", buffering=0)
            self._logfh.write(
                ("\n##### 第 %d 次启动 %s 端口 %d -ngl %d %s #####\n" % (
                    self.attempt, sp["note"], self.port, sp["ngl"],
                    time.strftime("%H:%M:%S"))).encode("utf-8"))
            env["SR_VLM_LOG"] = str(self.log_file)
        except Exception:
            self._logfh = None

        if sp.get("cpu"):
            # 光给 -ngl 0 不够：Vulkan 后端照样会枚举设备，枚举那一步挂了照样秒退。
            # 把可见设备置空，才是真正不碰显卡。
            env["GGML_VK_VISIBLE_DEVICES"] = ""

        lch = self.launcher if sp.get("wrap") else None
        cmd = ([str(lch)] + args) if lch else args
        try:
            try:
                from ..config import LOG_DIR
                (LOG_DIR / "vlm-spawn.log").open("a", encoding="utf-8").write(
                    "%s try=%d cmd=%s exists=%s cwd_ok=%s shell=%s\n" % (
                        time.strftime("%H:%M:%S"), self.attempt, cmd[0][:120],
                        Path(cmd[0]).exists(), self.dir.exists(), bool(sp.get("shell"))))
            except Exception:
                pass
            if sp.get("shell") and IS_WIN:
                # 交给 shell（explorer）去起进程：这样后端的父进程不是本程序，
                # 也就不会继承本进程的 process mitigation（加载了 DirectML /
                # ONNX Runtime 之后，某些策略会让未签名的 llama-server 直接
                # 以 exit=5 退出，连一行日志都留不下）。代价是拿不到 PID，
                # 就绪与停止都改走 health / taskkill。
                if self._spawn_shell(cmd):
                    self._detached = True
                    return True
                return False
            # 单文件版（onefile）的引导进程把自己的子进程都关进一个 Job 对象里，
            # 后端在这种受限作业中会直接 exit=5（Access Denied）且一行日志都不写。
            # 先请求脱离该作业；Job 不允许脱离时退回普通方式。
            # Linux 没有 Job 对象，只要自成进程组即可（便于整组收掉）。
            kw = spawn_kwargs(detach_session=True) if not IS_WIN else {}
            try:
                self.proc = subprocess.Popen(
                    cmd, cwd=str(self.dir),
                    stdout=(self._logfh or subprocess.DEVNULL),
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=flags | 0x01000000,   # CREATE_BREAKAWAY_FROM_JOB
                    env=env, **kw,
                )
            except OSError:
                self.proc = subprocess.Popen(
                    cmd, cwd=str(self.dir),
                    stdout=(self._logfh or subprocess.DEVNULL),
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=flags, env=env, **kw,
                )
            self._detached = False
            return True
        except Exception as e:
            self.err = f"后端启动失败：{e}"
            self._last_code = -1
            self._last_tail = str(e)
            self.on_log(self.err, "err")
            return False

    def _spawn_shell(self, cmd: list) -> bool:
        """由 shell 代为启动后端（父进程变成 explorer.exe，不继承本进程策略）。

        拿不到 PID，所以调用方必须把"是否成功"交给 health 轮询判断。
        不套 cmd /c（套一层在无控制台的窗口进程里会让它立刻退出），
        日志改由后端自己的 --log-file 参数写。
        """
        import ctypes
        try:
            args = list(cmd[1:])
            if self.log_file:
                args += ["--log-file", str(self.log_file)]
            r = ctypes.windll.shell32.ShellExecuteW(
                None, "open", str(cmd[0]), subprocess.list2cmdline(args),
                str(self.dir), 0)
            return int(r) > 32
        except Exception as e:
            self._last_tail = f"shell 启动失败：{e}"
            return False

    def _try_one(self, sp: dict, wait: float) -> bool:
        """走一条路并等到就绪；进程秒退就立刻交给下一条，不干等 240 秒。"""
        with self._lock:
            self.port = self._free_port(int(sp["port"]))
        if not self._spawn(sp):
            return False
        t0 = time.time()
        budget = wait if self.attempt == 1 else min(wait, 60.0)
        while time.time() - t0 < budget:
            if self._stopped.is_set():
                return False
            if self.health(1.0):
                return True
            if self._detached:
                # shell 起的进程没有 PID 可查：前 3 秒没起色就再等，之后看
                # 进程表里还在不在，避免它秒退了我们却干等 60 秒。
                time.sleep(0.5)
                if time.time() - t0 > 3.0 and not self._proc_alive():
                    self._last_code = None
                    self._last_tail = self._log_tail()
                    return False
                continue
            p = self.proc
            if p is None or p.poll() is not None:
                time.sleep(0.4)
                self._last_code = p.returncode if p else None
                self._last_tail = self._log_tail()
                return False
            time.sleep(0.5)
        self._last_code = None
        self._last_tail = f"{int(budget)} 秒内未就绪"
        return False

    def _proc_alive(self) -> bool:
        """进程表里还有没有 llama-server（shell 启动时只能这么查）。"""
        if not IS_WIN:
            return True
        return image_alive(SERVER_EXE)

    def _boot(self, wait: float) -> None:
        """线程里跑：清残留 → 逐条换路重试 → 成功或给出可排查的失败原因。"""
        try:
            # 日志改成追加写入，前几次的死因才留得住；但别让它无限长
            try:
                from ..config import LOG_DIR
                old = LOG_DIR / "vlm-server.log"
                if old.exists() and old.stat().st_size > 4 * 1024 * 1024:
                    os.replace(str(old), str(LOG_DIR / "vlm-server.old.log"))
            except Exception:
                pass
            self._kill_stale()
            notes: List[str] = []
            total = 0
            # 两轮：第一轮四条路各试一次；全挂就歇 6 秒，整轮再来一遍。
            # 实测这类失败是"显卡这一会儿被别的程序占着"，几十秒后自己就好，
            # 所以在原地死磕不如等一下再敲一次门。
            for rnd in (1, 2):
                if rnd == 2:
                    self.on_log("后端没起来，6 秒后整轮再来一遍…", "warn")
                    for _ in range(12):
                        if self._stopped.is_set():
                            return
                        time.sleep(0.5)
                    self._kill_stale()
                for sp in self._plan():
                    if self._stopped.is_set():
                        return
                    total += 1
                    self.attempt = total
                    if total > 1:
                        self.on_log(f"AI 大脑第 {total} 次启动（{sp['note']}）…", "warn")
                        self.stop_proc()
                    if self._try_one(sp, wait):
                        self.state = "ready"
                        if total == 1:
                            self.on_log(f"AI 大脑已就绪（端口 {self.port}）", "ok")
                        else:
                            self.on_log(f"AI 大脑已就绪（第 {total} 次尝试·{sp['note']}，"
                                        f"端口 {self.port}，前一次已自动绕过）", "ok")
                        return
                    code = self._last_code
                    notes.append(f"{sp['note']} exit={code}")
                    self.on_log(f"第 {total} 次启动失败（{sp['note']}，exit={code}）："
                                f"{self._last_tail or '无输出'}", "warn")
            self.state = "failed"
            codes = sorted({str(n.rsplit("exit=", 1)[-1]) for n in notes})
            hint = ""
            if len(codes) == 1:
                hint = {"5": "，多为显卡驱动或安全软件拦截",
                        "None": "，加载超时",
                        "-1073741819": "，显存不足"}.get(codes[0], "")
            self.err = (f"后端 {len(notes)} 次启动全失败（exit={'/'.join(codes)}{hint}）"
                        f"，日志 data\\logs\\vlm-server.log，可点「重试 AI」")
            self.on_log(self.err, "err")
        finally:
            self._booting = False

    def start(self, wait: float = 240.0, async_: bool = True) -> bool:
        """启动并等就绪。async_=True 时立刻返回，由后台线程继续等。"""
        with self._lock:
            if self.state == "ready" and self.health():
                return True
            if self._booting:
                return True
            info = self.probe()
            if not info["ready"]:
                self.state = "failed"
                self.err = "缺少 " + "、".join(info["missing"])
                self.on_log(f"AI 大脑未就绪：{self.err}", "warn")
                return False
            self._stopped.clear()
            self.attempt = 0
            self._last_code = None
            self._last_tail = ""
            # 参数保持最小集。实测在打包环境里，--jinja / -fa 这类附加开关
            # 会让后端在 Vulkan 初始化阶段偶发 0xC0000005 直接退出（连日志都没有），
            # 去掉后同一台机器连续 6 组参数测试全部稳定。
            self.state = "starting"
            self.err = ""
            self._booting = True
        threading.Thread(target=self._boot, args=(wait,), daemon=True).start()
        if async_:
            return True
        return self.wait_ready(wait)

    def _terminate(self, p, grace: float = 6.0) -> None:
        """结束一个后端进程（含它拉起的子线程）。

        Linux 用进程组信号：后端是 start_new_session 起的，SIGTERM 给进程组
        才能连它 fork 出的计算线程一起收干净；不走 pkill 是怕误伤同名的别家进程。
        """
        if p is None:
            return
        try:
            if p.poll() is not None:
                return
        except Exception:
            return
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           capture_output=True, creationflags=_CREATE_NO_WINDOW)
        else:
            try:
                import os as _os
                import signal as _sig
                _os.killpg(_os.getpgid(p.pid), _sig.SIGTERM)
            except Exception:
                try:
                    p.terminate()
                except Exception:
                    pass
        try:
            p.wait(timeout=grace)
        except Exception:
            try:
                if IS_WIN:
                    p.kill()
                else:
                    import os as _os
                    import signal as _sig
                    _os.killpg(_os.getpgid(p.pid), _sig.SIGKILL)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def stop_proc(self) -> None:
        """只结束当前子进程（整棵树），不改变 state——重试时用。"""
        p = self.proc
        if self._detached and not p:
            # shell 起的后端没有 PID 句柄，只能按进程名收
            kill_image(SERVER_EXE)
            self._detached = False
            return
        if not p:
            return
        self._terminate(p, grace=5.0)
        self.proc = None

    def wait_ready(self, timeout: float = 240.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.state in ("ready", "failed"):
                return self.state == "ready"
            time.sleep(0.5)
        return False

    def stop(self) -> None:
        # 先立旗：正在换路重试的线程看到它就收手，不然后台又拉起一个新进程
        self._stopped.set()
        with self._lock:
            p, self.proc = self.proc, None
            fh, self._logfh = self._logfh, None
            self.state = "stopped"
        if self._detached:
            # shell 起的后端没有 PID，按名字收
            kill_image(SERVER_EXE)
            self._detached = False
            if not p:
                return
        if not p:
            return
        # 经启动器时后端是孙子进程，要整棵树一起结束，否则会残留占显存
        self._terminate(p, grace=6.0)
        try:
            if fh:
                fh.close()
        except Exception:
            pass


# ------------------------------------------------------------------ 推理

class VlmBrain:
    """把帧交给 llama-server，拿回结构化行为判断。全同步，调用方自己开线程。"""

    def __init__(self, server: VlmServer, max_side: int = 640, quality: int = 72,
                 on_log: Optional[Callable[[str, str], None]] = None):
        self.server = server
        self.max_side = int(max_side)
        self.quality = int(quality)
        self.on_log = on_log or (lambda m, lv="info": None)
        self._lock = threading.Lock()
        self.last_ms = 0
        self.calls = 0
        self.fails = 0

    # -- 帧 -> base64 ---------------------------------------------------
    def encode(self, frame) -> str:
        import cv2
        h, w = frame.shape[:2]
        m = max(h, w)
        if m > self.max_side:
            s = self.max_side / float(m)
            frame = cv2.resize(frame, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.quality])
        if not ok:
            return ""
        return base64.b64encode(buf.tobytes()).decode("ascii")

    # -- 主入口 ---------------------------------------------------------
    def ask(self, frame, mode: str = "behavior", extra: str = "",
            max_tokens: int = 260, timeout: float = 90.0) -> dict:
        """返回 {ok, text, behavior, risk, reason, people, ms, err}"""
        t0 = time.time()
        if self.server.state != "ready":
            return {"ok": False, "err": "AI 大脑未就绪", "text": "",
                    "behavior": "", "detail": "", "risk": "normal", "reason": "", "people": 0, "ms": 0}
        b64 = self.encode(frame)
        if not b64:
            return {"ok": False, "err": "抽帧编码失败", "text": "",
                    "behavior": "", "detail": "", "risk": "normal", "reason": "", "people": 0, "ms": 0}
        prompt = PROMPTS.get(mode, PROMPT_BEHAVIOR)
        if extra:
            prompt = prompt + "\n\n补充信息：" + extra
        body = {
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + b64}},
                ],
            }],
            "temperature": 0.15,
            "top_p": 0.9,
            "max_tokens": int(max_tokens),
            "stream": False,
            "cache_prompt": False,
        }
        req = urllib.request.Request(
            self.server.base + "/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        # 本机 127.0.0.1，不要走系统代理（有些机器配了 http_proxy 会绕出去）
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            text = ""
            try:
                text = data["choices"][0]["message"]["content"] or ""
            except Exception:
                text = json.dumps(data, ensure_ascii=False)[:300]
            ms = int((time.time() - t0) * 1000)
            with self._lock:
                self.calls += 1
                self.last_ms = ms
            rec = parse_behavior(text)
            rec.update({"ok": True, "text": text.strip(), "ms": ms})
            return rec
        except urllib.error.URLError as e:
            self.fails += 1
            return {"ok": False, "err": f"连不上后端：{getattr(e, 'reason', e)}", "text": "",
                    "behavior": "", "detail": "", "risk": "normal", "reason": "", "people": 0,
                    "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            self.fails += 1
            return {"ok": False, "err": str(e), "text": "",
                    "behavior": "", "detail": "", "risk": "normal", "reason": "", "people": 0,
                    "ms": int((time.time() - t0) * 1000)}


    # -- 纯文本问答 -----------------------------------------------------
    def chat_text(self, system: str, user: str, max_tokens: int = 240,
                  timeout: float = 90.0, temperature: float = 0.2) -> dict:
        """不带图片的对话：同一个 llama-server 直接问，不额外占显存。

        Qwen3-VL 的多模态投影只在带图时才会用到，纯文本请求走的是同一套
        权重与 KV 缓存，所以"问答助手"无需再加载第二个模型。
        """
        t0 = time.time()
        if self.server.state != "ready":
            return {"ok": False, "err": "AI 大脑未就绪", "text": "", "ms": 0}
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.append({"role": "user", "content": user})
        body = {
            "messages": msgs,
            "temperature": float(temperature),
            "top_p": 0.9,
            "max_tokens": int(max_tokens),
            "stream": False,
            "cache_prompt": False,
        }
        req = urllib.request.Request(
            self.server.base + "/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            text = ""
            try:
                text = data["choices"][0]["message"]["content"] or ""
            except Exception:
                text = ""
            # 有些模型会把推理过程包在  thinking 里，界面上不要露出来
            text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text,
                          flags=re.S | re.I).strip()
            return {"ok": bool(text), "text": text,
                    "ms": int((time.time() - t0) * 1000),
                    "err": "" if text else "模型没有返回内容"}
        except Exception as e:
            return {"ok": False, "err": str(e), "text": "",
                    "ms": int((time.time() - t0) * 1000)}


# ------------------------------------------------------------------ 解析

_RE_JSON = re.compile(r"\{[^{}]*\}", re.S)


def parse_behavior(text: str) -> dict:
    """从模型输出里抠 JSON。模型偶尔会加解释、加代码块，这里做兜底。"""
    out = {"behavior": "", "detail": "", "risk": "normal", "reason": "", "people": 0, "raw": text}
    s = (text or "").strip()
    if not s:
        return out
    # 去掉 ```json ``` 包裹
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I).strip()
    # 模型偶尔漏掉开头的 "{"，只输出键值对片段，补上再解析
    if '"behavior"' in s and not s.lstrip().startswith("{"):
        s = "{" + s[s.find('"behavior"'):]
    obj = None
    try:
        obj = json.loads(s)
    except Exception:
        m = _RE_JSON.search(s)
        if m:
            try:
                obj = json.loads(m.group(0))
            except Exception:
                obj = None
    if not isinstance(obj, dict):
        # 完全不是 JSON：整段当描述；但半截 JSON 片段不能当描述用
        if '"risk"' in s or '"behavior"' in s:
            out["behavior"] = ""
            return out
        out["behavior"] = s[:120]
        out["risk"] = _guess_risk(s)
        return out
    beh = str(obj.get("behavior") or obj.get("desc") or obj.get("action") or "").strip()
    det = str(obj.get("detail") or obj.get("details") or obj.get("desc_detail") or "").strip()
    risk = str(obj.get("risk") or obj.get("level") or "").strip().lower()
    if risk not in LEVELS:
        risk = _guess_risk(beh + " " + str(obj.get("reason") or ""))
    try:
        people = int(obj.get("people") or obj.get("person") or 0)
    except Exception:
        people = 0
    out.update({"behavior": beh[:120], "detail": det[:240], "risk": risk,
                "reason": str(obj.get("reason") or "")[:60], "people": max(0, people)})
    return out


_ALERT_WORDS = ("倒地", "倒在", "摔倒", "跌坐", "打斗", "殴打", "拖拽", "持刀", "持械",
                "明火", "起火", "翻越", "入侵", "攀爬", "遮盖", "窒息", "挣扎", "呼救",
                "无反应", "不省人事", "失去意识")
_ATT_WORDS = ("徘徊", "张望", "滞留", "逗留", "聚集", "蹲", "爬", "靠近", "翻", "越界",
              "遮挡", "异常", "无人看护", "哭", "躺")


def _guess_risk(s: str) -> str:
    if any(w in s for w in _ALERT_WORDS):
        return "alert"
    if any(w in s for w in _ATT_WORDS):
        return "attention"
    return "normal"


def build_extra(dev: Optional[dict], dets: Optional[list] = None,
                rule: str = "", time_text: str = "") -> str:
    """把 YOLO 已经知道的信息塞进提示词，VLM 就不用重新数人头。"""
    bits: List[str] = []
    if dev:
        bits.append(f"点位：{dev.get('name') or '未命名'}")
    if time_text:
        bits.append(f"时间：{time_text}")
    if dets:
        from collections import Counter
        c = Counter(getattr(d, "cls_name", "") for d in dets
                    if getattr(d, "cls_name", "") in ("person", "car", "truck", "bus",
                                                      "motorcycle", "bicycle", "dog", "cat"))
        if c:
            zh = {"person": "人", "car": "轿车", "truck": "卡车", "bus": "公交",
                  "motorcycle": "摩托车", "bicycle": "自行车", "dog": "狗", "cat": "猫"}
            bits.append("检测器已框出：" + "、".join(f"{zh.get(k, k)}{v}个" for k, v in c.items()))
    if rule:
        bits.append(f"本次报警原因：{rule}（请优先判断画面是否与这个原因吻合）")
    return "；".join(bits)
