"""启动环境自检：每次打开程序时快速体检一遍，把问题提前暴露出来。

为什么不放在设置页里就够了：现场部署时用户往往双击就开跑，等到"识别不出
来""手机收不到"才发现是模型丢了或者端口被占。所以这里做成启动即检查，
结果同时写进 data/logs/startup.log，便于事后追溯。

检查项分三级：
- err  功能不可用（缺依赖、模型文件丢失）
- warn 能用但达不到预期（没装显卡运行库、端口被占、路数偏多）
- ok   正常
"""
from __future__ import annotations

import os
import platform
import socket
import sys
import time
from pathlib import Path
from typing import List, Optional

from ..config import APP_VER, DATA_DIR, LOG_DIR, resolve_model
from ..sysenv import IS_WIN

LEVEL_ORDER = {"ok": 0, "warn": 1, "err": 2}
LEVEL_TEXT = {"ok": "正常", "warn": "注意", "err": "异常"}


def _item(level: str, name: str, detail: str, hint: str = "") -> dict:
    return {"level": level, "name": name, "detail": detail, "hint": hint}


def _port_state(port: int) -> str:
    """返回 'free' / 'self' / 'used'。"""
    s = socket.socket()
    s.settimeout(0.35)
    try:
        listening = s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        listening = False
    finally:
        s.close()
    return "used" if listening else "free"


def _netsh(*args: str, timeout: float = 8.0) -> str:
    """执行 netsh 并返回解码后的文本（中文系统是 GBK 输出）。

    打包成 exe 后 PATH 可能不含 System32，所以先用绝对路径调一次，
    不成功再退回按名字调——否则会出现"读不到防火墙规则"的假警报。
    """
    import os
    import subprocess
    exe = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows",
                       "System32", "netsh.exe")
    cmds = []
    if os.path.exists(exe):
        cmds.append([exe, *args])
    cmds.append(["netsh", *args])
    raw = b""
    err = ""
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            raw = (r.stdout or b"") + (r.stderr or b"")
            if raw.strip():
                break
            err = f"返回空（code {r.returncode}）"
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            continue
    if not raw.strip():
        _FW_CACHE["err"] = err or "netsh 无输出"
        return ""
    for enc in ("gbk", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("gbk", "ignore")


# MQTT 1883 + 视频服务 8808（桌面端端口被占时会顺延到 8817，所以整段放行）
FW_PORTS = (1883,) + tuple(range(8808, 8818))

_FW_CACHE: dict = {"ts": 0.0, "ports": set()}


def firewall_ports() -> set:
    """扫描防火墙入站放行规则，返回已放行的 TCP 端口集合。

    只看 TCP，且只关心 1883/8808 这类监听端口；Any 记为 -1（表示全放行）。
    结果缓存 20 秒，避免界面刷新时反复调用 netsh。

    Linux 上不用逐条端口判断：ufw/firewalld 没启用就等于"全放行"，
    启用了且查不到明细也按"未知"处理，宁可放过也不要在底栏常亮假警告。
    """
    if time.time() - _FW_CACHE["ts"] < 20:
        return set(_FW_CACHE["ports"])
    if not IS_WIN:
        from ..sysenv import firewalld_active
        active = firewalld_active()
        _FW_CACHE["ts"] = time.time()
        if not active:
            _FW_CACHE["err"] = ""
            _FW_CACHE["ports"] = {-1}
        else:
            _FW_CACHE["err"] = "已启用防火墙，请在系统里放行 1883 与本程序 HTTP 端口"
            _FW_CACHE["ports"] = {-1}
        return set(_FW_CACHE["ports"])
    ports: set = set()
    txt = _netsh("advfirewall", "firewall", "show", "rule", "name=all", "dir=in")
    if not txt:
        # 读不到（netsh 被拦、超时、系统语言不认识…）就当作"未知"，
        # 不能当成"一个端口都没放行"，否则底栏会一直红着报假警。
        _FW_CACHE["err"] = "netsh 无输出"
        _FW_CACHE["ts"] = time.time() - 10      # 10 秒后再试
        _FW_CACHE["ports"] = {-1}
        return {-1}
    field = None
    for raw in txt.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("规则名称") or line.startswith("Rule Name"):
            field = "name"
            continue
        if line.startswith("本地端口") or line.startswith("LocalPort"):
            val = line.split(":", 1)[-1].strip()
            if val.lower() in ("any", "任意"):
                ports.add(-1)
            else:
                for p in val.replace(",", " ").split():
                    if p.isdigit():
                        ports.add(int(p))
            field = None
    _FW_CACHE["ts"] = time.time()
    _FW_CACHE["ports"] = set(ports)
    _FW_CACHE["err"] = "" if ports else "未读到放行规则"
    return ports


def firewall_ready(ports=FW_PORTS) -> List[int]:
    """返回尚未放行的端口列表。"""
    opened = firewall_ports()
    if -1 in opened:
        return []
    return [p for p in ports if p not in opened]


def is_admin() -> bool:
    from ..sysenv import is_admin as _adm
    return _adm()


def open_firewall(ports=FW_PORTS) -> bool:
    """放行指定 TCP 入站端口。已提权则直接执行，否则提权执行。

    Windows：一条 netsh 规则覆盖全部端口，没权限就弹 UAC。
    Linux  ：ufw 启用中则 `ufw allow <port>/tcp`（逐条）；没启用就无需处理。
    """
    import subprocess

    ports = sorted({int(p) for p in ports})
    if not IS_WIN:
        from ..sysenv import firewalld_active, run_elevated
        if not firewalld_active():
            return True                     # 没开防火墙，本来就通
        ok = True
        for p in ports:
            if not run_elevated(["ufw", "allow", f"{p}/tcp"]):
                ok = False
        _FW_CACHE["ts"] = 0.0
        return ok

    # netsh 支持区间写法 8808-8817，比逐个列更干净
    segs, i = [], 0
    while i < len(ports):
        j = i
        while j + 1 < len(ports) and ports[j + 1] == ports[j] + 1:
            j += 1
        segs.append(str(ports[i]) if j == i else f"{ports[i]}-{ports[j]}")
        i = j + 1
    plist = ",".join(segs)
    dele = ["netsh", "advfirewall", "firewall", "delete", "rule", "name=SmartRetrofit"]
    add = ["netsh", "advfirewall", "firewall", "add", "rule", "name=SmartRetrofit",
           "dir=in", "action=allow", "protocol=TCP", f"localport={plist}", "profile=any"]

    if is_admin():
        try:
            subprocess.run(dele, capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            r = subprocess.run(add, capture_output=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _FW_CACHE["ts"] = 0.0
            return r.returncode == 0
        except Exception:
            return False
    try:
        import ctypes
        params = ("/c netsh advfirewall firewall delete rule name=SmartRetrofit "
                  ">nul 2>&1 & netsh advfirewall firewall add rule name=SmartRetrofit "
                  f"dir=in action=allow protocol=TCP localport={plist} profile=any")
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", params, None, 1)
        _FW_CACHE["ts"] = 0.0
        return int(r) > 32
    except Exception:
        return False


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _suggest_lanes(model_mb: float, has_gpu: bool) -> str:
    if has_gpu:
        if model_mb < 30:
            return "16–24 路"
        if model_mb < 60:
            return "10–16 路"
        return "6–10 路"
    if model_mb < 30:
        return "8–16 路"
    if model_mb < 60:
        return "4–8 路"
    return "1–4 路"


def _short_path(p) -> str:
    """路径太长会把表格撑乱，只留后两段。"""
    try:
        parts = Path(p).parts
        sep = "\\" if IS_WIN else "/"
        return ("…" + sep + sep.join(parts[-2:])) if len(parts) > 3 else str(p)
    except Exception:
        return str(p)


def run_checks(cfg: dict, engine=None) -> dict:
    """执行全部检查，返回 {'items': [...], 'summary': {...}}。"""
    items: List[dict] = []
    cfg = cfg or {}
    dcfg = cfg.get("detect", {}) or {}

    # ---------- 1. 系统 ----------
    bits = 64 if sys.maxsize > 2 ** 32 else 32
    sys_tip = "" if bits == 64 else (
        "32 位系统无法运行 AI 推理，请安装 64 位 Windows"
        if IS_WIN else "32 位系统无法运行 AI 推理，请安装 64 位 Ubuntu")
    items.append(_item("ok" if bits == 64 else "err", "操作系统",
                       f"{platform.system()} {platform.release()}　{platform.machine()}　{bits} 位",
                       sys_tip))

    # ---------- 1b. ARM64 加速器（Jetson 专属信息，x86 上不显示）----------
    try:
        from . import archinfo
        if archinfo.IS_ARM64:
            if archinfo.is_jetson():
                parts = [archinfo.model_name() or "NVIDIA Jetson"]
                l4 = archinfo.l4t_version()
                if l4:
                    parts.append(f"L4T {l4}")
                cu = archinfo.cuda_version()
                parts.append(f"CUDA {cu or '未检测到'}")
                parts.append("cuDNN 已装" if archinfo.has_cudnn() else "cuDNN 缺失")
                items.append(_item("warn" if not archinfo.has_cudnn() else "ok",
                                   "Jetson 平台", "　".join(parts),
                                   "" if archinfo.has_cudnn() else
                                   "缺 cuDNN 只能用 CPU 推理；sudo apt install libcudnn9-cuda-12"))
            else:
                items.append(_item("ok", "运行架构", archinfo.summary(),
                                   "ARM64：无 DirectML，显卡加速仅支持 NVIDIA CUDA"))
            for w in archinfo.warnings():
                items.append(_item("warn", "架构提示", w))
    except Exception:
        pass

    # ---------- 2. 内存 / CPU ----------
    try:
        import psutil
        vm = psutil.virtual_memory()
        gb = vm.total / 1e9
        lvl = "ok" if gb >= 7.5 else ("warn" if gb >= 3.5 else "err")
        items.append(_item(lvl, "CPU / 内存",
                           f"{psutil.cpu_count(logical=True)} 线程 / {gb:.1f} GB"
                           f"（可用 {vm.available / 1e9:.1f} GB）",
                           "建议 8 GB 以上；路数多时内存不足会频繁丢帧" if lvl != "ok" else ""))
    except Exception as e:
        items.append(_item("warn", "CPU / 内存", f"读取失败：{e}"))

    # ---------- 3. 数据目录与磁盘 ----------
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        t = DATA_DIR / ".wtest"
        t.write_text("1", encoding="utf-8")
        t.unlink()
        writable = True
    except Exception:
        writable = False
    du = None
    try:
        import shutil as _sh
        du = _sh.disk_usage(str(DATA_DIR))
    except Exception:
        pass
    disk_txt = f"{_short_path(DATA_DIR)}" + (f"（剩余 {du.free / 1e9:.1f} GB）" if du else "")
    lvl = "ok" if writable and (not du or du.free > 1e9) else ("warn" if writable else "err")
    items.append(_item(lvl, "数据目录 / 磁盘", disk_txt,
                       "" if writable else f"目录不可写，抓图与数据库将无法保存：{DATA_DIR}"))

    # ---------- 4. onnxruntime 与推理后端 ----------
    avail: List[str] = []
    ort_ver = "未安装"
    try:
        import onnxruntime as ort
        ort_ver = ort.__version__
        avail = [str(p) for p in ort.get_available_providers()]
    except Exception as e:
        ort_ver = f"不可用：{e}"
    try:
        from .detector import PROVIDER_LABEL as _PL
    except Exception:
        _PL = {}
    gpu_provs = [p for p in avail if p != "CPUExecutionProvider"]
    prov_txt = "、".join(_PL.get(p, p) for p in avail) if avail else "无"
    items.append(_item("ok" if avail else "err", "AI 推理库",
                       f"onnxruntime {ort_ver}　后端：{prov_txt}",
                       "" if avail else "无法推理，将降级为运动检测"))

    # ---------- 5. 显卡 ----------
    try:
        from .detector import gpu_names, resolve_providers, PROVIDER_LABEL
        gpus = gpu_names()
    except Exception:
        gpus = []
        resolve_providers = None  # type: ignore
        PROVIDER_LABEL = {}       # type: ignore
    gpu_txt = "、".join(gpus) if gpus else "未识别到独立显卡"
    try:
        from .detector import discrete_gpu
        disc = discrete_gpu(gpus)
    except Exception:
        disc = ""
    want_dev = str(dcfg.get("device", "auto"))
    chain = resolve_providers(want_dev) if resolve_providers else ["CPUExecutionProvider"]
    use_gpu = any(p != "CPUExecutionProvider" for p in chain)
    if use_gpu:
        eff = next(p for p in chain if p != "CPUExecutionProvider")
        extra = "（多显卡会自动挑最快的那块，可在系统设置里手动指定）" if len(gpus) > 1 else ""
        items.append(_item("ok", "显卡加速",
                           f"{gpu_txt}　→ 使用 {PROVIDER_LABEL.get(eff, eff)}"
                           + (f"，独显 {disc}" if disc else "") + extra))
    elif gpus:
        items.append(_item("warn", "显卡加速",
                           f"{gpu_txt}　→ 当前使用 CPU",
                           "已检测到显卡，但运行库不含显卡后端。安装 onnxruntime-directml "
                           "版运行库后可自动启用独显加速（速度约提升 5–10 倍）"
                           if IS_WIN else
                           "已检测到显卡，但当前 onnxruntime 包不含 CUDA 后端。"
                           "安装 onnxruntime-gpu 后自动启用 NVIDIA 加速（约提升 5–10 倍）"))
    else:
        items.append(_item("warn", "显卡加速", "未识别到独立显卡　→ 使用 CPU",
                           "集成显卡或远程桌面环境属正常情况，功能不受影响，仅速度较慢"))

    # ---------- 6. 模型 ----------
    rel = dcfg.get("model", "models/yolov8s.onnx")
    mp = resolve_model(rel)
    if mp.exists():
        mb = mp.stat().st_size / 1e6
        side = mp.with_suffix(".names.txt")
        extra = f"，类别表 {side.name}" if side.exists() else ""
        items.append(_item("ok", "AI 模型",
                           f"{mp.name}（{mb:.1f} MB{extra}）　建议 {_suggest_lanes(mb, use_gpu)}"))
    else:
        items.append(_item("err", "AI 模型", f"文件缺失：{mp}",
                           "请把 models 目录一起拷贝过来，或在「系统设置 → AI 识别模型」重新选择"))

    # ---------- 6b. 车牌模型 ----------
    try:
        from .plate import PlateOCR                    # noqa: F401
        from ..config import plate_model_dir
        pdir = plate_model_dir()
        det_p = pdir / "ch_PP-OCRv4_det_infer.onnx"
        rec_p = pdir / "ch_PP-OCRv4_rec_infer.onnx"
        if det_p.exists() and rec_p.exists():
            mb = (det_p.stat().st_size + rec_p.stat().st_size) / 1e6
            items.append(_item("ok", "车牌识别",
                               f"离线模型就绪（{mb:.0f} MB）　约 40ms/次，只对车辆框下部识别"))
        else:
            items.append(_item("warn", "车牌识别", "车牌模型缺失",
                               "models/plate 目录没找到，车牌与超速功能会跳过（其它功能正常）"))
    except Exception as e:
        items.append(_item("warn", "车牌识别", f"不可用：{e}", ""))

    # ---------- 6c. AI 值班员（本地多模态大模型） ----------
    try:
        from ..config import vlm_dir
        from .vlm import VlmServer
        vc = cfg.get("vlm") or {}
        vd = vlm_dir()
        srv = VlmServer(vd, model=str(vc.get("model") or ""),
                        mmproj=str(vc.get("mmproj") or ""))
        info = srv.probe()
        if info.get("ready"):
            items.append(_item("ok", "AI 值班员",
                               f"llama.cpp + Qwen3-VL-4B（权重 {info['size_gb']} GB）"
                               f"　离线视频理解可用，需 6 GB 以上显存"))
        else:
            items.append(_item("warn", "AI 值班员",
                               "缺少 " + "、".join(info.get("missing") or []),
                               "补齐 models/vlm 目录即可启用；不影响识别、报警与推送"))
    except Exception as e:
        items.append(_item("warn", "AI 值班员", f"不可用：{e}",
                           "不影响识别、报警与推送"))

    # ---------- 7. OpenCV / 界面库 ----------
    for name, mod in (("OpenCV 视频库", "cv2"), ("界面库 PySide6", "PySide6")):
        try:
            m = __import__(mod)
            items.append(_item("ok", name, getattr(m, "__version__", "已安装")))
        except Exception:
            items.append(_item("err", name, "未安装或损坏", "请重新拷贝完整程序目录"))

    # ---------- 8. 端口 ----------
    mq = cfg.get("mqtt", {}) or {}
    self_running = bool(getattr(engine, "running", False))
    if mq.get("enabled", True):
        port = int(mq.get("port") or 1883)
        used = _port_state(port) == "used"
        emb = bool(mq.get("embedded", True))
        if used and self_running and emb:
            items.append(_item("ok", f"MQTT 端口 {port}", "由本程序内置服务占用（运行中）"))
        elif used:
            items.append(_item("warn", f"MQTT 端口 {port}",
                               "已被占用（可能已有 MQTT 服务或本程序已在运行）",
                               "程序会直接复用现有服务；若手机收不到消息，请先关掉占用该端口的程序"))
        else:
            items.append(_item("ok", f"MQTT 端口 {port}",
                               "空闲，启动后由内置服务占用" if emb else "空闲"))
    hp = int((cfg.get("http", {}) or {}).get("port") or 8808)
    if _port_state(hp) == "used" and self_running:
        items.append(_item("ok", f"HTTP 端口 {hp}", "由本程序占用（运行中）"))
    elif _port_state(hp) == "used":
        items.append(_item("warn", f"HTTP 端口 {hp}", "已被其它程序占用",
                           "手机端取抓图会失败，请在设置里换一个端口"))
    else:
        items.append(_item("ok", f"HTTP 端口 {hp}", "空闲"))

    # ---------- 8b. 防火墙：手机端能不能连进来，八成卡在这 ----------
    # 只有 1883（MQTT）和当前 HTTP 端口是"必须能用"的；8809~8817 只是
    # 主端口被别的程序占用时的备用口，没放行不算故障，否则每次启动都报红。
    mq_port = int(mq.get("port") or 1883)
    blocked = firewall_ready([mq_port, hp])
    if blocked:
        items.append(_item(
            "err", "防火墙放行",
            f"入站端口 {'、'.join(str(p) for p in blocked)} 未放行",
            "手机端会一直显示「连接失败 … after 8000ms」。点下方「一键放行端口」并在 "
            "UAC 弹窗点“是”，然后手机重新点「保存并连接」"
            if IS_WIN else
            "手机端会一直显示「连接失败 … after 8000ms」。点下方「一键放行端口」"
            "（需要 sudo 或弹窗输密码），或在终端执行 sudo ufw allow 1883/tcp"))
    else:
        spare = firewall_ready(list(range(hp + 1, hp + 10)))
        tail = "（备用端口 8809～8817 未全放行，仅主端口被占用时才用得到，不影响使用）" if spare else ""
        items.append(_item("ok", "防火墙放行",
                           f"入站端口 {mq_port}、{hp} 已放行，手机可直接连接{tail}"))

    # ---------- 9. 网络与设备 ----------
    ip = _lan_ip()
    items.append(_item("ok" if not ip.startswith("127.") else "warn", "本机局域网地址",
                       ip, "" if not ip.startswith("127.") else "未连入局域网，手机端可能无法连接"))
    try:
        devs = list(getattr(engine, "devices", None) or []) if engine is not None else []
        n_all = len(devs)
        n_on = (sum(1 for d in devs if d.get("enabled"))
                if devs else len(getattr(engine, "streams", {}) or {}))
        items.append(_item("ok" if n_on else "warn", "监控通道",
                           f"共 {n_all} 台，启用 {n_on} 路",
                           "" if n_on else "还没有启用任何通道，请到「设备管理」扫描或手动添加"))
    except Exception:
        pass

    # ---------- 汇总 ----------
    worst = "ok"
    for it in items:
        if LEVEL_ORDER[it["level"]] > LEVEL_ORDER[worst]:
            worst = it["level"]
    summary = {
        "worst": worst,
        "ok": sum(1 for i in items if i["level"] == "ok"),
        "warn": sum(1 for i in items if i["level"] == "warn"),
        "err": sum(1 for i in items if i["level"] == "err"),
        "gpu": gpu_txt,
        "gpu_used": use_gpu,
        "fw_blocked": blocked,
        "fw_need": [mq_port, hp],
        "lan_ip": ip,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ver": APP_VER,
    }
    return {"items": items, "summary": summary}


def report_text(res: dict) -> str:
    s = res.get("summary", {})
    lines = [
        f"老旧监控智能化改造平台 v{s.get('ver', APP_VER)}　环境自检报告",
        f"时间 {s.get('ts', '')}　结论：{LEVEL_TEXT.get(s.get('worst', 'ok'), '正常')}"
        f"（正常 {s.get('ok', 0)} / 注意 {s.get('warn', 0)} / 异常 {s.get('err', 0)}）",
        "-" * 56,
    ]
    for it in res.get("items", []):
        mark = {"ok": "[OK]  ", "warn": "[注意]", "err": "[异常]"}[it["level"]]
        lines.append(f"{mark} {it['name']}：{it['detail']}")
        if it.get("hint"):
            lines.append(f"        → {it['hint']}")
    return "\n".join(lines)


def write_log(res: dict) -> Optional[Path]:
    """把自检结果追加到 data/logs/startup.log。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        p = LOG_DIR / "startup.log"
        with p.open("a", encoding="utf-8") as f:
            f.write(report_text(res) + "\n\n")
        return p
    except Exception:
        return None
