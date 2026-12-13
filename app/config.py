"""全局配置与路径管理。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional


def app_dir() -> Path:
    """程序根目录（兼容 PyInstaller 打包后的 exe）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def res_dir() -> Path:
    """只读资源目录（打包后位于 _internal）。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", app_dir()))
        return base
    return Path(__file__).resolve().parent.parent


def _writable(p: Path) -> bool:
    """判断目录可写（用于绿色版放到只读目录时自动换位置）。"""
    try:
        p.mkdir(parents=True, exist_ok=True)
        t = p / ".w"
        t.write_text("1", encoding="utf-8")
        t.unlink()
        return True
    except Exception:
        return False


# 用户指定存储位置的指针文件，固定放 exe 同级（不能放进数据目录自己）
STORE_POINTER = "storage.json"
# 默认总文件夹名：exe 同级新建，配置/数据库/抓图/日志/权重全在里面
STORE_DIR_NAME = "SmartRetrofit_Data"


def _fallback_dir() -> Path:
    """程序目录不可写时的兜底位置。

    Windows：%LOCALAPPDATA%\\SmartRetrofit
    Linux  ：$XDG_DATA_HOME/SmartRetrofit（默认 ~/.local/share/SmartRetrofit）
    """
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if not base and not sys.platform.startswith("win"):
        base = (os.environ.get("XDG_DATA_HOME")
                or os.path.join(os.path.expanduser("~"), ".local", "share"))
    alt = (Path(base) if base else Path.home()) / "SmartRetrofit"
    _writable(alt)
    return alt


def store_pointer_path() -> Path:
    return app_dir() / STORE_POINTER


def read_store_pointer() -> Optional[Path]:
    """读用户指定的存储位置；没设置或不可写都返回 None。"""
    p = store_pointer_path()
    try:
        if not p.exists():
            return None
        raw = json.loads(p.read_text(encoding="utf-8")).get("root") or ""
        if not raw:
            return None
        d = Path(raw).expanduser()
        if not d.is_absolute():
            return None
        return d
    except Exception:
        return None


def set_store_root(path: str | Path) -> bool:
    """记住用户选的存储位置（下次启动生效）。写不进指针文件就是失败。"""
    try:
        d = Path(path).expanduser().resolve()
        if not _writable(d):
            return False
        store_pointer_path().write_text(
            json.dumps({"root": str(d)}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        return True
    except Exception:
        return False


def clear_store_root() -> None:
    try:
        store_pointer_path().unlink()
    except Exception:
        pass


def storage_root() -> Path:
    """所有可写内容的根目录（配置、数据库、抓图、录像、日志、AI 权重）。

    取值顺序：
    1. 用户在向导/设置页指定的目录（storage.json）
    2. 老版本痕迹：exe 同级已有 data/ 内容 → 继续用 exe 目录，避免升级后"配置全没了"
    3. 默认：exe 同级新建 SmartRetrofit_Data 总文件夹
    4. 以上都不可写（装在 Program Files、只读盘）→ %LOCALAPPDATA%\\SmartRetrofit
    """
    picked = read_store_pointer()
    if picked and _writable(picked):
        return picked
    legacy = app_dir() / "data"
    if (legacy / "config.json").exists() or (legacy / "camsys.db").exists():
        return app_dir()
    d = app_dir() / STORE_DIR_NAME
    if _writable(d):
        return d
    return _fallback_dir()


def data_root() -> Path:
    return storage_root() / "data"


def models_root() -> Path:
    """可写模型目录（AI 权重下载到这里）。"""
    return storage_root() / "models"


DATA_DIR = data_root()
SNAP_DIR = DATA_DIR / "snapshots"
LOG_DIR = DATA_DIR / "logs"
for _d in (DATA_DIR, SNAP_DIR, LOG_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

DB_PATH = DATA_DIR / "camsys.db"
CFG_PATH = DATA_DIR / "config.json"

APP_NAME = "老旧监控智能化改造平台"
APP_VER = "1.8.9"

VLM_DIR_NAME = "vlm"


def vlm_dir() -> Path:
    """AI 权重目录（GGUF 权重；bin 可能随包在 _internal 里）。

    顺序：存储根目录 → exe 同级 models/vlm → 数据目录。权重和运行时可以分开放，
    VlmServer 会分别按"权重在这、bin 在那"去找。
    """
    cands = [models_root() / VLM_DIR_NAME, app_dir() / "models" / VLM_DIR_NAME,
             DATA_DIR / VLM_DIR_NAME]
    # 先认"真有权重"的目录：这个函数是给权重定位用的，权重才是主角。
    # 曾经先判断 bin，结果数据目录里只被复制了 bin（106 MB 运行时），
    # 权重明明躺在 exe 同级 models/vlm 里，自检却报"缺少模型权重"。
    for cand in cands:
        if cand.is_dir() and any(cand.glob("*.gguf")):
            return cand
    # 没有权重再看谁带运行时（首次运行还没下载权重的场景）
    for cand in cands:
        if (cand / "bin").exists():
            return cand
    return cands[0]


def vlm_bin_dir() -> Path:
    """llama-server 所在目录：随包的在 _internal（只读），也可放数据目录。

    两个平台的可执行名不同（llama-server.exe / llama-server），
    在同一个目录里按平台顺序各试一次即可，不额外开分支。
    """
    names = ("llama-server.exe", "llama-server")
    for cand in (models_root() / VLM_DIR_NAME / "bin",
                 app_dir() / "models" / VLM_DIR_NAME / "bin",
                 res_dir() / "models" / VLM_DIR_NAME / "bin"):
        if any((cand / n).exists() for n in names):
            return cand
    return models_root() / VLM_DIR_NAME / "bin"

ROLES = {
    "admin": "系统管理员",
    "security": "安保值班员",
    "manager": "值班领导",
    "maintainer": "设备维护员",
}

SEVERITY = {
    "critical": ("紧急", "#ff2d55"),
    "warning": ("重要", "#ff9f0a"),
    "info": ("一般", "#32d74b"),
}

DEFAULT_CONFIG = {
    "mqtt": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 1883,
        "username": "",
        "password": "",
        "client_id": "camsys-server",
        "topic_prefix": "camsys",
        "site": "site01",
        "qos": 1,
        "retain": False,
        "tls": False,
        "embedded": True,
    },
    "http": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 8808,
    },
    "detect": {
        "model": "models/yolov8s.onnx",
        "device": "auto",
        "gpu_device": -1,
        "conf": 0.35,
        "iou": 0.45,
        "imgsz": 640,
        "max_fps": 5,
        "threads": 4,
        "enabled_classes": [],
        # v1.8：检测框平滑（消除"框拖后/跟不住"），只影响显示，不改计数
        "smooth": True,
        # v1.9：切片推理。auto=高分辨率画面自动切块补检远处小目标（仅显卡后端启用）
        "tiling": "auto",
        # v1.8.8：立柱误检抑制。normal=抑制红白隔离柱/极端细条被识别成人；
        # strict=额外抑制水泥/金属单色隔离墩；off=关闭
        "pole_filter": "normal",
    },
    "plate": {
        "enabled": True,
        "min_conf": 0.5,
        "interval": 1.5,
        "ttl": 6.0,
    },
    "speed": {
        "enabled": True,
    },
    "alarm": {
        "sound": True,
        "sound_repeat": 2,
        "visual": True,
        "fullscreen_flash": True,
        "webhook": "",
        "deterrent": {"enabled": False, "url": "", "duration_ms": 3000},
    },
    "video": {
        "transport": "tcp",
        "buffer": 1,
        "record_on_alarm": True,
        "record_seconds": 8,
        "pre_seconds": 3,
    },
    "storage": {
        "keep_days": 30,
        "max_snapshots": 20000,
    },
    "startup": {
        "check_env": True,
        "show_dialog": True,
    },
    "log": {
        "auto_refresh": True,
        "keep_rows": 1000,
    },
    "vlm": {
        "enabled": True,
        "auto_start": True,
        "port": 8137,
        "ngl": 99,
        "ctx": 4096,
        "threads": 0,
        "model": "Qwen3VL-4B-Instruct-Q4_K_M.gguf",
        "mmproj": "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
        "interval": 3.0,
        "cooldown": 30,
        "mode": "behavior",
        "on_alarm": True,
        "max_side": 640,
    },
    # 智能问答：统计直答（必开）+ 大模型润色（复用同一个 llama-server）
    "ask": {
        "enabled": True,
        "count": True,
        "llm": True,
        "max_tokens": 200,
        "timeout": 90,
        # v1.8.1：通行方向判定轴 y（上下）/ x（左右）/ auto（取位移较大者）
        "dir_axis": "auto",
    },
    "ui": {
        "theme": "dark",          # light / dark / system
        "accent": "blue",         # blue / teal / purple / green / orange / rose
    },
}

# COCO 80 类
COCO_NAMES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
]

CLASS_ZH = {
    "person": "人员", "bicycle": "自行车", "car": "轿车", "motorcycle": "摩托车",
    "bus": "公交车", "truck": "卡车", "train": "火车", "boat": "船", "cat": "猫",
    "dog": "狗", "backpack": "背包", "handbag": "手提包", "suitcase": "行李箱",
    "knife": "刀具", "scissors": "剪刀", "umbrella": "雨伞", "bird": "鸟",
    "horse": "马", "sheep": "羊", "cow": "牛", "elephant": "大象", "bear": "熊",
    "bench": "长凳", "chair": "椅子", "cell phone": "手机", "laptop": "笔记本",
}

CLASS_COLOR = {
    "person": "#ff3b30", "car": "#0a84ff", "truck": "#0a84ff", "bus": "#0a84ff",
    "motorcycle": "#5e5ce6", "bicycle": "#5e5ce6", "dog": "#ffd60a", "cat": "#ffd60a",
}


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CFG_PATH.exists():
        try:
            user = json.loads(CFG_PATH.read_text(encoding="utf-8"))
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CFG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CFG_PATH)


def icon_path(prefer: str = "ico") -> Path:
    """程序图标：优先 .ico（多尺寸，任务栏/标题栏都清楚），退回 .png。"""
    names = ("app.ico", "app.png") if prefer == "ico" else ("app.png", "app.ico")
    for base in (res_dir(), app_dir()):
        for n in names:
            for sub in ("app/resources", "resources", ""):
                p = (base / sub / n) if sub else (base / n)
                if p.exists():
                    return p
    return res_dir() / "app" / "resources" / "app.ico"


def plate_model_dir() -> Path:
    """车牌 OCR 模型目录（models/plate）。"""
    for base in (res_dir(), app_dir()):
        d = base / "models" / "plate"
        if (d / "ch_PP-OCRv4_det_infer.onnx").exists():
            return d
    return res_dir() / "models" / "plate"


def resolve_model(rel: str) -> Path:
    """定位模型文件。容忍从别的电脑拷过来的绝对路径（只取文件名重新找）。"""
    if not rel:
        rel = "models/yolov8n.onnx"
    p = Path(rel)
    bases = (app_dir(), res_dir())
    if p.is_absolute():
        if p.exists():
            return p
        rel = p.name
        p = Path(rel)
    for base in bases:
        for cand in (base / p, base / "models" / p):
            if cand.exists():
                return cand
    # 最后在 models 目录里按文件名匹配（大小写不敏感）
    for base in bases:
        md = base / "models"
        if md.is_dir():
            for f in md.glob("*.onnx"):
                if f.name.lower() == Path(rel).name.lower():
                    return f
    return app_dir() / p


def list_models() -> list:
    """列出可用的 ONNX 模型（程序目录 + 资源目录），返回 [(显示名, 相对路径, 字节数)]。"""
    seen, out = set(), []
    for base in (app_dir(), res_dir()):
        md = base / "models"
        if not md.is_dir():
            continue
        for f in sorted(md.glob("*.onnx")):
            key = f.name.lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                size = f.stat().st_size
            except Exception:
                size = 0
            out.append((f.name, f"models/{f.name}", size))
    return out


def model_summary(path: str) -> str:
    """给界面用的一行模型描述。"""
    p = resolve_model(path)
    try:
        size = p.stat().st_size / 1e6
    except Exception:
        return f"模型不存在：{p.name}"
    return f"{p.name}（{size:.1f} MB）"
