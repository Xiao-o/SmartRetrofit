"""AI 目标检测：ONNX 推理 + 运动检测兜底。

支持任意"YOLO 系列"ONNX 检测模型（v5 / v8 / v9 / v10 / v11 导出），可随时在设置页更换：
- 输出 (1, 4+nc, N) 或 (1, N, 4+nc)；带 objectness 的 (1, N, 5+nc) 也兼容；
- 类别名顺序：优先读模型同名 `.names.txt`（每行一个），其次 `models/classes.txt`，
  最后回落到 COCO 80 类；
- 单 Session 常驻，letterbox 预处理，手写 NMS，不依赖 ultralytics/torch；
- 模型缺失或加载失败时自动降级为帧差运动检测，仍能产出"移动目标"事件。
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

# OpenMP 默认空转等待会把核心顶到 100%，CPU 占用看起来"莫名很高"。
# 必须在 onnxruntime 载入前设置，所以放在模块顶部。
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
os.environ.setdefault("KMP_BLOCKTIME", "0")

import cv2
import numpy as np

from ..config import CLASS_ZH, COCO_NAMES, DATA_DIR
from ..sysenv import IS_ARM64 as _ARM64, IS_WIN as _WIN
from .shapefilter import suppress

#: DirectML 只在 Windows x86/x64 上存在（ARM64 Windows 也没有对应驱动）
_HAS_DML = _WIN and not _ARM64


@dataclass
class Detection:
    cls_id: int
    cls_name: str
    conf: float
    xyxy: Tuple[float, float, float, float]
    #: 车牌号（识别到才有，如 苏A12345）
    plate: str = ""
    #: 车速 km/h（通道标定并通过测速线才有）
    speed: float = 0.0

    @property
    def center(self) -> Tuple[float, float]:
        x1, y1, x2, y2 = self.xyxy
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)

    @property
    def label(self) -> str:
        return CLASS_ZH.get(self.cls_name, self.cls_name)

    @property
    def area_ratio(self) -> float:
        x1, y1, x2, y2 = self.xyxy
        return max(0.0, (x2 - x1)) * max(0.0, (y2 - y1))

    def to_dict(self) -> dict:
        d = {
            "cls": self.cls_name,
            "label": self.label,
            "conf": round(float(self.conf), 4),
            "box": [round(float(v), 1) for v in self.xyxy],
        }
        if self.plate:
            d["plate"] = self.plate
        if self.speed:
            d["speed"] = round(float(self.speed), 1)
        return d


def _letterbox(img: np.ndarray, new: int = 640) -> Tuple[np.ndarray, float, int, int]:
    h, w = img.shape[:2]
    r = min(new / h, new / w)
    nw, nh = int(round(w * r)), int(round(h * r))
    if (nw, nh) != (w, h):
        img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    dw, dh = (new - nw) / 2, (new - nh) / 2
    top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
    left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
    img = cv2.copyMakeBorder(img, top, bottom, left, right, cv2.BORDER_CONSTANT,
                             value=(114, 114, 114))
    return img, r, left, top


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> List[int]:
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0, x2 - x1) * np.maximum(0, y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        iou = inter / np.maximum(1e-9, areas[i] + areas[order[1:]] - inter)
        order = order[1:][iou <= iou_thr]
    return keep


def _merge_det(base: List["Detection"], extra: List["Detection"],
               iou_thr: float = 0.45) -> List["Detection"]:
    """把切片补检结果并入整帧结果。

    整帧结果框最完整（目标不会被切边），所以作为基准优先保留；
    切片只补充"整帧没检出"的目标。与基准框重合（IoU 达标，或同类且中心
    几乎重合）的切片框直接丢弃，避免同一辆车出现两个框。
    """
    if not extra:
        return base
    out = list(base)
    for d in extra:
        if not _is_dup_det(d, out, iou_thr):
            out.append(d)
    return out


def _is_dup_det(d: "Detection", pool: List["Detection"], iou_thr: float) -> bool:
    x1, y1, x2, y2 = d.xyxy
    area = max(1.0, x2 - x1) * max(1.0, y2 - y1)
    diag = math.hypot(x2 - x1, y2 - y1)
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    for o in pool:
        if o.cls_id != d.cls_id:
            continue
        a1, b1, a2, b2 = o.xyxy
        iw = min(x2, a2) - max(x1, a1)
        ih = min(y2, b2) - max(y1, b1)
        if iw > 0 and ih > 0:
            inter = iw * ih
            uni = area + max(1.0, a2 - a1) * max(1.0, b2 - b1) - inter
            if inter / max(1e-9, uni) >= iou_thr:
                return True
        odiag = math.hypot(a2 - a1, b2 - b1)
        if math.hypot(cx - (a1 + a2) / 2.0, cy - (b1 + b2) / 2.0) < min(diag, odiag) * 0.45:
            return True
    return False


# ---------------------------------------------------------------- 推理后端
PROVIDER_LABEL = {
    "DmlExecutionProvider": "独立显卡 DirectML",
    "CUDAExecutionProvider": "NVIDIA CUDA",
    "TensorrtExecutionProvider": "NVIDIA TensorRT",
    "OpenVINOExecutionProvider": "Intel OpenVINO",
    "CPUExecutionProvider": "CPU 处理器",
}
#: 界面下拉用：(配置值, 显示文案)
DEVICE_CHOICES = [
    ("auto", "自动（优先独立显卡）"),
    ("dml", "独立显卡 DirectML"),
    ("cuda", "NVIDIA CUDA"),
    ("cpu", "CPU（兼容性最好）"),
]


def device_choices() -> List[tuple]:
    """按当前平台裁剪设备下拉项。

    DirectML 是 Windows 专属，Linux/ARM64 上留这一项只会让人选了没反应；
    Jetson 上"自动"实际就是 CUDA→CPU，文案也别再提独显。
    """
    from ..sysenv import IS_ARM64
    out = []
    for val, text in DEVICE_CHOICES:
        if val == "dml" and not _HAS_DML:
            continue
        if val == "auto" and IS_ARM64:
            text = "自动（优先 CUDA，无则 CPU）"
        out.append((val, text))
    return out


def available_providers() -> List[str]:
    """当前 onnxruntime 支持的执行后端。

    打包成 onedir exe 后，onnxruntime 的 provider DLL（DirectML.dll 等）在
    ``_internal/onnxruntime/capi`` 下，靠 ``os.add_dll_directory`` 加载。
    偶发情况下（首次加载、杀软扫描、驱动忙）DirectML 会静默加载失败，导致
    ``get_available_providers()`` 只返回 CPU。这里做一次快速重试，避免把
    偶发失败固化成本会话永久回退 CPU。
    """
    try:
        import onnxruntime as ort
        for _ in range(3):
            provs = [str(p) for p in ort.get_available_providers()]
            if any(p != "CPUExecutionProvider" for p in provs):
                return provs
            # 只返回 CPU：可能是 DML DLL 还没加载好，主动 import 一次再试
            try:
                from onnxruntime.capi import _pybind_state  # noqa: F401
            except Exception:
                pass
        return provs
    except Exception:
        return []


def resolve_providers(device: str) -> List[str]:
    """把界面上的设备选项翻译成 provider 优先级列表。

    只返回本机真实存在的后端；列表末尾一定带 CPU 兜底，保证任何一种
    显卡环境异常时都还能跑（不会因为换电脑直接不可用）。
    """
    avail = available_providers()
    from ..sysenv import IS_WIN, IS_ARM64
    want: List[str] = []
    d = (device or "auto").lower()
    if d == "cpu":
        want = []
    elif d == "dml":
        want = ["DmlExecutionProvider"]
    elif d == "cuda":
        want = ["CUDAExecutionProvider", "TensorrtExecutionProvider"]
    elif d == "auto":
        # 独显优先，其次 CUDA，最后 CPU。DirectML 只有 Windows 有，
        # Linux 上它本来就不在 avail 里，留着不影响（会被过滤掉）。
        want = ["DmlExecutionProvider", "CUDAExecutionProvider",
                "TensorrtExecutionProvider"]
        if not IS_WIN and not IS_ARM64:
            # OpenVINO 是 Intel 的 x86 后端，ARM64（Jetson/鲲鹏）上没有意义；
            # ARM64 上唯一能用的加速后端是 NVIDIA 自己的 onnxruntime-gpu。
            want.append("OpenVINOExecutionProvider")
    out = [p for p in want if p in avail]
    out.append("CPUExecutionProvider")
    return out


def device_label(providers: List[str]) -> str:
    for p in providers:
        if p != "CPUExecutionProvider":
            return PROVIDER_LABEL.get(p, p)
    return "CPU 处理器"


def explain_session_error(e: Exception) -> str:
    """把 onnxruntime 的英文异常翻成能直接照着做的中文。

    这些错误在 Jetson 上特别容易遇到，且原文全是 C++ 库名，现场人员根本
    看不懂"libcudnn.so.9: cannot open shared object file"是什么意思。
    """
    msg = str(e)
    low = msg.lower()
    if "libcudnn" in low:
        ver = "9" if "libcudnn.so.9" in msg else ("8" if "libcudnn.so.8" in msg else "")
        return (f"缺少 cuDNN 运行库（{msg.splitlines()[0][:80]}）。"
                f"Jetson 上执行：sudo apt install libcudnn{ver + '-cuda-12' if ver else ''}；"
                f"或按 JetPack 版本装 nvidia-cudnn。")
    if "no kernel image is available" in low or "no kernel image" in low:
        return ("显卡算力与 onnxruntime 不匹配：PyPI 上的通用 aarch64 CUDA 包不含 "
                "Jetson Orin（sm_87）的内核，需改装 NVIDIA 的 Jetson 专用 wheel。")
    if "cuda" in low and "device" in low and ("not found" in low or "no cuda" in low):
        return (f"未找到可用的 CUDA 设备（{msg[:80]}）。"
                "Jetson 上先跑 nvidia-smi 确认驱动正常，再确认装的是 NVIDIA 专用 "
                "onnxruntime-gpu；都正常就用「CPU」模式。")
    if "out of memory" in low or "bad_alloc" in low:
        return ("显存/内存不足（Jetson 为统一内存，与系统共用）。"
                "把检测帧率、路数或切片档位调低后再试。")
    if ".so" in msg and ("cannot open shared object" in low or "no such file" in low):
        return (f"缺少运行库：{msg.splitlines()[0][:100]}。"
                "在 ARM64 上请按报错里的库名 apt install 对应包。")
    return msg


# ---------------------------------------------------------------- 显卡探测
#: 独显名字特征（用于挑"应该优先用哪块卡"）
_DISCRETE_HINT = ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla",
                  "radeon rx", "radeon pro", "arc a", "arc b")
_VIRTUAL_HINT = ("virtual", "remote", "mirror", "basic", "indirect",
                 "mobile monitor", "idd")

_gpu_cache: dict = {"ts": 0.0, "names": []}


def _gpu_from_registry() -> List[str]:
    """从注册表读显卡型号：不启动子进程，打包后最稳，几十毫秒返回。"""
    try:
        import winreg
    except Exception:
        return []
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    out = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            n = winreg.QueryInfoKey(k)[0]
            for i in range(n):
                sub = winreg.EnumKey(k, i)
                if not (len(sub) == 4 and sub.isdigit()):
                    continue
                try:
                    with winreg.OpenKey(k, sub) as sk:
                        desc = str(winreg.QueryValueEx(sk, "DriverDesc")[0])
                except Exception:
                    continue
                if desc and not any(w in desc.lower() for w in _VIRTUAL_HINT):
                    out.append(desc)
    except Exception:
        return []
    return out


def _gpu_from_nvidia_smi() -> List[str]:
    import shutil
    import subprocess
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "--query-gpu=name", "--format=csv,noheader"],
                             capture_output=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             stdin=subprocess.DEVNULL)
        txt = (out.stdout or b"").decode("utf-8", "ignore")
        return [ln.strip() for ln in txt.splitlines() if ln.strip()]
    except Exception:
        return []


def _gpu_from_wmi() -> List[str]:
    import subprocess
    import sys
    if not sys.platform.startswith("win"):
        return []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            capture_output=True, timeout=8, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw = out.stdout or b""
        txt = ""
        for enc in ("utf-8", "gbk", "utf-16-le"):
            try:
                txt = raw.decode(enc)
                break
            except Exception:
                continue
        names = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        return [n for n in names if not any(w in n.lower() for w in _VIRTUAL_HINT)]
    except Exception:
        return []


def gpu_names(refresh: bool = False) -> List[str]:
    """读取本机显卡型号。

    Windows 顺序：注册表 → nvidia-smi → WMI。注册表法不依赖子进程，打包成
    EXE（无控制台、受限权限、杀软拦 PowerShell）时也能读到，这里放第一位。
    Linux 顺序：lspci → nvidia-smi（lspci 在 pciutils 里，几乎所有桌面版都有）。
    结果缓存 60 秒，避免每次刷界面都读注册表。
    """
    import time as _t
    if not refresh and _gpu_cache["names"] and _t.time() - _gpu_cache["ts"] < 60:
        return list(_gpu_cache["names"])
    names: List[str] = []
    from ..sysenv import IS_WIN, gpu_names_lspci
    probes = ((_gpu_from_registry, _gpu_from_nvidia_smi, _gpu_from_wmi)
              if IS_WIN else (gpu_names_lspci, _gpu_from_nvidia_smi))
    for fn in probes:
        try:
            names = fn()
        except Exception:
            names = []
        if names:
            break
    # 去重保序
    seen, out = set(), []
    for n in names:
        k = n.lower()
        if k not in seen:
            seen.add(k)
            out.append(n)
    _gpu_cache["ts"] = _t.time()
    _gpu_cache["names"] = out
    return list(out)


def discrete_gpu(names: Optional[List[str]] = None) -> str:
    """从显卡列表里挑一块独立显卡的名字（挑不到返回空）。"""
    for n in (names if names is not None else gpu_names()):
        if any(w in n.lower() for w in _DISCRETE_HINT):
            return n
    return ""


# ---------------------------------------------------------------- DirectML 设备号
def _dev_cache_path() -> Path:
    return DATA_DIR / "gpu_dev.json"


def _load_dev_cache() -> dict:
    try:
        import json
        return json.loads(_dev_cache_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_dev_cache(d: dict) -> None:
    try:
        import json
        _dev_cache_path().write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _bench_dml(model_path: str, device_id: int, reps: int = 3) -> float:
    """在指定 DirectML 设备上跑几帧，返回平均毫秒（失败返回 inf）。"""
    import time as _t
    try:
        import onnxruntime as ort
    except Exception:
        return float("inf")
    so = ort.SessionOptions()
    so.intra_op_num_threads = 1
    so.inter_op_num_threads = 1
    so.enable_mem_pattern = False
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    so.log_severity_level = 4
    try:
        s = ort.InferenceSession(
            model_path, sess_options=so,
            providers=[("DmlExecutionProvider", {"device_id": int(device_id)})])
        if "DmlExecutionProvider" not in s.get_providers():
            return float("inf")
        inp = s.get_inputs()[0]
        shape = [d if isinstance(d, int) and d > 0 else 640 for d in inp.shape[1:]]
        blob = np.zeros((1, *shape), dtype=np.float32)
        s.run(None, {inp.name: blob})            # 预热（首次含显存分配）
        ts = []
        for _ in range(max(1, reps)):
            t0 = _t.perf_counter()
            s.run(None, {inp.name: blob})
            ts.append(_t.perf_counter() - t0)
        del s
        return sum(ts) / len(ts) * 1000.0
    except Exception:
        return float("inf")


def pick_dml_device(model_path: str, override: int = -1, probe: int = 4) -> Tuple[int, float]:
    """挑 DirectML 设备号。

    笔记本上常常是"核显 + 独显"，DirectML 默认用 0 号设备，正好落在核显上，
    于是明明有 RTX 却在用 Intel 跑推理（实测 41ms vs 9ms，差 4 倍）。
    Windows 里 DirectML 的设备序和注册表/WMI 的设备序并不一致，靠名字猜不可靠，
    所以这里直接各跑几帧取最快的那块，并把结果缓存下来（下次启动不再试）。
    """
    key = ""
    try:
        st = os.stat(model_path)
        key = f"{Path(model_path).name}:{st.st_size}:{int(st.st_mtime)}"
    except Exception:
        pass
    cache = _load_dev_cache()
    n_gpu = len(gpu_names())
    ids = list(range(max(1, min(probe, max(2, n_gpu)))))
    # 只有一块卡（或读不到）就没必要试了
    if override is not None and override >= 0:
        return int(override), 0.0
    if n_gpu <= 1:
        return 0, 0.0
    if key and cache.get("key") == key and isinstance(cache.get("device_id"), int):
        return int(cache["device_id"]), float(cache.get("ms") or 0)
    best_id, best_ms = 0, float("inf")
    for i in ids:
        ms = _bench_dml(model_path, i)
        if ms < best_ms:
            best_id, best_ms = i, ms
    if best_ms == float("inf"):
        return 0, 0.0
    if key:
        cache.update({"key": key, "device_id": best_id, "ms": round(best_ms, 2)})
        _save_dev_cache(cache)
    return best_id, best_ms


def gpu_count() -> int:
    return len(gpu_names())


def load_class_names(model_path: str) -> Optional[List[str]]:
    """读取与模型配套的类别名表（可选）。"""
    p = Path(model_path)
    cands = [p.with_suffix(".names.txt"),
             p.parent / f"{p.stem}.names.txt",
             p.parent / "classes.txt",
             p.parent / "classes.names"]
    for c in cands:
        try:
            if c.exists() and c.stat().st_size > 0:
                lines = [ln.strip() for ln in c.read_text(encoding="utf-8").splitlines()]
                lines = [ln for ln in lines if ln and not ln.startswith("#")]
                if 1 <= len(lines) <= 2000:
                    return lines
        except Exception:
            continue
    return None


class Detector:
    """通用 ONNX 目标检测器。"""

    def __init__(self, model_path: str, conf: float = 0.35, iou: float = 0.45,
                 imgsz: int = 640, threads: int = 4, classes: Optional[List[str]] = None,
                 device: str = "auto", gpu_device: int = -1, tiling: str = "auto",
                 pole_filter: str = "normal"):
        self.model_path = model_path
        self.model_name = Path(model_path).name
        self.conf = float(conf)
        self.iou = float(iou)
        self.imgsz = int(imgsz)
        self.threads = int(threads)
        self.classes = set(classes or [])
        # 切片推理：高分辨率画面（1080P/4K）整帧缩到 imgsz 后小目标只剩十几像素，
        # 远处车辆/行人就会漏检。按分辨率把画面切成带重叠的小块分别推理再合并，
        # 等效于把远处目标"放大"到网络看得清的尺寸。auto=按分辨率与后端自动决定。
        self.tiling = str(tiling or "auto").lower()
        self.tiles = 1                                          # 上一次实际用的切片块数
        self.tile_grid = (1, 1)
        # 立柱误检抑制：红白隔离柱/水泥墩常被识别成人（置信度 0.3~0.5）。
        # off=关闭；normal=只抑制红白条纹柱与极端长宽的细条；
        # strict=额外抑制单色隔离墩（误杀风险略高，画面里有大量水泥柱时再开）。
        self.pole_filter = str(pole_filter or "normal").lower()
        self.pole_dropped = 0                                   # 累计抑制的立柱误检数
        self.pole_note = ""                                     # 最近一次抑制原因
        self.names: List[str] = list(COCO_NAMES)
        self.device = (device or "auto").lower()
        self.gpu_device = int(gpu_device if gpu_device is not None else -1)
        self.mode = "yolo"
        self.err = ""
        self.objectness = False
        self.providers: List[str] = ["CPUExecutionProvider"]   # 实际生效的后端
        self.provider_note = ""
        self.gpu_name = ""                                       # 实际使用的显卡
        self.dml_device = -1
        self.ms = 0.0                                            # 单帧推理耗时（毫秒）
        self._sess = None
        self._input = ""
        self._bg: Optional[np.ndarray] = None
        self._load()

    # ---------- 初始化 ----------
    def _load(self) -> None:
        try:
            import onnxruntime as ort
        except Exception as e:
            self.err = f"{e}"
            self.mode = "motion"
            self._bg = None
            return

        chain = resolve_providers(self.device)
        self._gpus = gpu_names()

        # DirectML 必须单独使用（官方要求它不能和 CPU EP 混在同一会话里），
        # 并且要显式指定 device_id，否则笔记本上会默认落在核显上。
        attempts: List[list] = []
        if "DmlExecutionProvider" in chain:
            devid, probe_ms = pick_dml_device(self.model_path, self.gpu_device)
            self.dml_device = devid
            attempts.append([("DmlExecutionProvider", {"device_id": devid})])
        if "CUDAExecutionProvider" in chain:
            # Jetson（ARM64）上 onnxruntime-gpu 是 NVIDIA 单独编的包，
            # 会话必须显式指定 device_id=0，否则偶发报 "no CUDA device"。
            attempts.append([("CUDAExecutionProvider", {"device_id": 0})])
        attempts.append(["CPUExecutionProvider"])

        last_err = ""
        for provs in attempts:
            sopt = ort.SessionOptions()
            is_dml = "DmlExecutionProvider" in str(provs)
            if is_dml:
                # DirectML 走 GPU 队列，多线程反而互相抢；空转等待还会白烧 CPU
                sopt.intra_op_num_threads = 1
            elif provs == ["CPUExecutionProvider"]:
                sopt.intra_op_num_threads = max(1, self.threads)
            else:
                sopt.intra_op_num_threads = max(1, self.threads)
            sopt.inter_op_num_threads = 1
            sopt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            sopt.log_severity_level = 3
            try:
                sopt.add_session_config_entry("session.intra_op.allow_spinning", "0")
                sopt.add_session_config_entry("session.inter_op.allow_spinning", "0")
            except Exception:
                pass
            if is_dml:
                sopt.enable_mem_pattern = False
                sopt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            try:
                sess = ort.InferenceSession(self.model_path, sess_options=sopt, providers=provs)
                self._sess = sess
                self.providers = list(sess.get_providers())
                real = self.providers[0] if self.providers else "CPUExecutionProvider"
                if is_dml and real != "DmlExecutionProvider":
                    self.provider_note = "显卡后端被驱动拒绝，已回退 CPU"
                elif is_dml:
                    self.gpu_name = self._gpu_of_dml(devid)
                self.err = ""
                break
            except Exception as e:
                last_err = explain_session_error(e)
                # device_id 可能是缓存里过期的，换 0 号再试一次
                if is_dml and self.gpu_device < 0:
                    try:
                        p0 = [("DmlExecutionProvider", {"device_id": 0})]
                        sess = ort.InferenceSession(self.model_path, sess_options=sopt, providers=p0)
                        self._sess = sess
                        self.providers = list(sess.get_providers())
                        self.dml_device = 0
                        self.gpu_name = self._gpu_of_dml(0)
                        self.err = ""
                        break
                    except Exception:
                        pass
                continue

        if self._sess is None:
            self.err = last_err or "无法创建推理会话"
            self.mode = "motion"
            self._bg = None
            return

        try:
            inp = self._sess.get_inputs()[0]
            self._input = inp.name
            shape = inp.shape
            if len(shape) == 4 and isinstance(shape[-1], int) and shape[-1] > 0:
                self.imgsz = int(shape[-1])
            self.names = load_class_names(self.model_path) or list(COCO_NAMES)
            self.mode = "yolo"
        except Exception as e:
            self.err = f"{e}"
            self.mode = "motion"
            self._bg = None

    # ---------- 元信息 ----------
    def _gpu_of_dml(self, devid: int) -> str:
        """DirectML 设备号 → 显卡名（尽量给个人能看懂的显示）。"""
        gpus = getattr(self, "_gpus", None) or gpu_names()
        disc = discrete_gpu(gpus)
        if disc and len(gpus) > 1:
            # 探测时挑的是"最快的那块"，多卡机器上就是独显
            return disc
        if 0 <= devid < len(gpus):
            return gpus[devid]
        return disc or ""

    def info(self) -> dict:
        return {
            "mode": self.mode,
            "name": self.model_name,
            "path": self.model_path,
            "imgsz": self.imgsz,
            "threads": self.threads,
            "classes": len(self.names),
            "conf": self.conf,
            "iou": self.iou,
            "tiling": self.tiling,
            "tiles": self.tiles,
            "err": self.err,
            "device": self.device,
            "device_label": device_label(self.providers),
            "gpu_name": self.gpu_name,
            "dml_device": self.dml_device,
            "gpus": list(getattr(self, "_gpus", None) or []),
            "providers": list(self.providers),
            "providers_available": available_providers(),
            "provider_note": self.provider_note,
            "ms": round(self.ms, 1),
            "bench_ms": round(getattr(self, "bench_ms", 0.0), 1),
            "pole_filter": self.pole_filter,
            "pole_dropped": self.pole_dropped,
            "pole_note": self.pole_note,
        }

    def benchmark(self, n: int = 8) -> float:
        """跑几帧空图量一下"纯推理"耗时（毫秒，取中位数）。

        界面上的 ms 是滑动平均、会受帧率影响，这个数字才是这块卡真实的速度，
        写进日志和 /api/status，现场排查"为什么这么慢"时一眼就能看出来。
        """
        import time as _t
        self.bench_ms = 0.0
        if self.mode != "yolo" or self._sess is None:
            return 0.0
        try:
            blob = np.zeros((1, 3, self.imgsz, self.imgsz), dtype=np.float32)
            for _ in range(2):
                self._sess.run(None, {self._input: blob})
            ts = []
            for _ in range(max(3, n)):
                t0 = _t.perf_counter()
                self._sess.run(None, {self._input: blob})
                ts.append((_t.perf_counter() - t0) * 1000.0)
            ts.sort()
            self.bench_ms = ts[len(ts) // 2]
        except Exception as e:
            self.err = f"bench: {e}"
        return self.bench_ms

    # ---------- 推理 ----------
    def infer(self, frame: np.ndarray) -> List[Detection]:
        if self.mode == "yolo" and self._sess is not None:
            try:
                dets = self._infer_yolo(frame)
                return self._drop_poles(frame, dets)
            except Exception as e:
                self.err = f"infer: {e}"
                return []
        return self._infer_motion(frame)

    def _drop_poles(self, frame: np.ndarray, dets: List[Detection]) -> List[Detection]:
        """剔除"红白隔离柱 / 水泥墩"被识别成人的误检（形似竖条的静止物）。"""
        if not dets or self.pole_filter in ("", "off", "none", "0", "false"):
            return dets

        def _on_drop(d: Detection, why: str) -> None:
            self.pole_dropped += 1
            self.pole_note = f"{d.cls_name} {d.conf:.0%} {why}"

        try:
            return suppress(frame, dets, self.pole_filter, on_drop=_on_drop)
        except Exception as e:
            self.err = f"pole: {e}"
            return dets

    def _infer_yolo(self, frame: np.ndarray) -> List[Detection]:
        """对外入口：整帧推理 + （高分辨率时）切片补检小目标。"""
        import time as _t
        t0 = _t.perf_counter()
        dets = self._infer_yolo_frame(frame)
        nx, ny = self._tile_grid(frame.shape[1], frame.shape[0])
        self.tile_grid = (nx, ny)
        self.tiles = nx * ny
        if nx > 1 or ny > 1:
            try:
                dets = self._merge_tiles(frame, dets, nx, ny)
            except Exception as e:
                self.err = f"tile: {e}"
        dt = (_t.perf_counter() - t0) * 1000.0
        self.ms = dt if self.ms <= 0 else (self.ms * 0.8 + dt * 0.2)
        return dets

    def _tile_grid(self, w: int, h: int) -> Tuple[int, int]:
        """按画面尺寸与后端决定切片网格；返回 (1,1) 表示不切片。"""
        if self.mode != "yolo":
            return 1, 1
        t = self.tiling
        if t in ("", "off", "none", "0", "false"):
            return 1, 1
        if t in ("auto", "on", "true", "1"):
            # CPU 上每块都是一次完整前向（数百毫秒），切片会让画面严重卡顿
            if not self._is_gpu():
                return 1, 1
            if max(w, h) < 1280:
                return 1, 1
            # 目标：每块缩到 imgsz 时比例接近 1（每块边长约 1.2×imgsz），
            # 这样远处的小车/行人在网络眼里被"放大"回可辨认的尺寸。
            step = max(320.0, self.imgsz * 1.2)
            nx = min(3, max(1, int(math.ceil(w / step))))
            ny = min(3, max(1, int(math.ceil(h / step))))
            if nx * ny > 6:
                ny = max(1, 6 // nx)
            return nx, ny
        try:
            a, b = str(t).replace("×", "x").split("x")
            return (max(1, min(4, int(a))), max(1, min(4, int(b))))
        except Exception:
            return 1, 1

    def _is_gpu(self) -> bool:
        return bool(self.providers) and self.providers[0] != "CPUExecutionProvider"

    def _merge_tiles(self, frame: np.ndarray, base: List[Detection],
                     nx: int, ny: int, overlap: float = 0.2) -> List[Detection]:
        """切片推理并把结果合并进整帧结果。

        整帧结果作为基准保留（框完整、无缝），切片只补充"整帧没检出"的小目标。
        与基准框明显重叠的切片框直接丢弃，避免同一目标出现两个框。
        """
        H, W = frame.shape[:2]
        tw, th = W / float(nx), H / float(ny)
        ox, oy = tw * overlap, th * overlap
        extra: List[Detection] = []
        for iy in range(ny):
            for ix in range(nx):
                x0 = max(0, int(round(ix * tw - ox)))
                y0 = max(0, int(round(iy * th - oy)))
                x1 = min(W, int(round((ix + 1) * tw + ox)))
                y1 = min(H, int(round((iy + 1) * th + oy)))
                sub = frame[y0:y1, x0:x1]
                if sub.shape[0] < 48 or sub.shape[1] < 48:
                    continue
                for d in self._infer_yolo_frame(sub):
                    a, b, c, e = d.xyxy
                    extra.append(Detection(d.cls_id, d.cls_name, d.conf,
                                           (a + x0, b + y0, c + x0, e + y0)))
        if not extra:
            return base
        return _merge_det(base, extra, iou_thr=0.45)

    def _infer_yolo_frame(self, frame: np.ndarray) -> List[Detection]:
        """单次推理：letterbox → 网络 → NMS → 坐标反算回本帧尺寸。"""
        img, r, dx, dy = _letterbox(frame, self.imgsz)
        blob = img[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        out = self._sess.run(None, {self._input: np.ascontiguousarray(blob)})[0]
        if out.ndim == 3:
            pred = out[0]
        else:
            pred = out
        if pred.ndim != 2:
            return []
        if pred.shape[0] < pred.shape[1]:
            pred = pred.T                      # -> (N, cols)
        ncol = pred.shape[1]
        nc = len(self.names)
        if ncol == nc + 5:
            self.objectness = True
            cls_part = pred[:, 5:]
            obj = pred[:, 4]
        elif ncol == nc + 4:
            self.objectness = False
            cls_part = pred[:, 4:]
            obj = None
        else:
            # 类别数与侧车文件不匹配（如段模型 4+nc+32）：按剩余列视为类别
            self.objectness = False
            cls_part = pred[:, 4:]
            nc = cls_part.shape[1]
            if nc not in (len(self.names),):
                self.names = [f"class{i}" for i in range(nc)]
        if cls_part.size == 0:
            return []
        cls_ids = cls_part.argmax(1)
        scores = cls_part[np.arange(cls_part.shape[0]), cls_ids]
        if obj is not None:
            scores = scores * obj
        m = scores >= self.conf
        if not m.any():
            return []
        pred, cls_ids, scores = pred[m], cls_ids[m], scores[m]
        cx, cy, w, h = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], 1)
        keep_all: List[int] = []
        for c in np.unique(cls_ids):
            idx = np.where(cls_ids == c)[0]
            keep_all.extend(idx[_nms(boxes[idx], scores[idx], self.iou)].copy())
        keep_all = sorted(set(keep_all), key=lambda i: -scores[i])
        H, W = frame.shape[:2]
        dets: List[Detection] = []
        for i in keep_all[:100]:
            x1 = (boxes[i, 0] - dx) / r
            y1 = (boxes[i, 1] - dy) / r
            x2 = (boxes[i, 2] - dx) / r
            y2 = (boxes[i, 3] - dy) / r
            x1, x2 = max(0, min(W - 1, x1)), max(0, min(W - 1, x2))
            y1, y2 = max(0, min(H - 1, y1)), max(0, min(H - 1, y2))
            if x2 - x1 < 4 or y2 - y1 < 4:
                continue
            cid = int(cls_ids[i])
            name = self.names[cid] if cid < len(self.names) else str(cid)
            if self.classes and name not in self.classes:
                continue
            dets.append(Detection(cid, name, float(scores[i]), (x1, y1, x2, y2)))
        return dets

    def _infer_motion(self, frame: np.ndarray) -> List[Detection]:
        """无模型兜底：帧差 + 轮廓，输出"移动目标"。"""
        g = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
        g = cv2.GaussianBlur(g, (5, 5), 0)
        if self._bg is None:
            self._bg = g.astype(np.float32)
            return []
        cv2.accumulateWeighted(g, self._bg, 0.06)
        diff = cv2.absdiff(g, cv2.convertScaleAbs(self._bg))
        _, th = cv2.threshold(diff, 26, 255, cv2.THRESH_BINARY)
        th = cv2.dilate(th, np.ones((5, 5), np.uint8), iterations=2)
        cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        H, W = frame.shape[:2]
        sx, sy = W / 320.0, H / 180.0
        out: List[Detection] = []
        for c in cnts:
            a = cv2.contourArea(c)
            if a < 260:
                continue
            x, y, w, h = cv2.boundingRect(c)
            if w * h < 900:
                continue
            out.append(Detection(0, "person", min(0.99, 0.4 + a / 6000.0),
                                 (x * sx, y * sy, (x + w) * sx, (y + h) * sy)))
        out.sort(key=lambda d: -d.area_ratio)
        return out[:12]

    # ---------- 可视化 ----------
    @staticmethod
    def draw(frame: np.ndarray, dets: List[Detection], colors: Optional[dict] = None,
             thickness: int = 2) -> np.ndarray:
        colors = colors or {}
        for d in dets:
            x1, y1, x2, y2 = [int(v) for v in d.xyxy]
            col = colors.get(d.cls_name, "#00e5ff")
            b, g, r = _hex2bgr(col)
            cv2.rectangle(frame, (x1, y1), (x2 + 1, y2 + 1), (b, g, r), thickness)
            txt = f"{d.label} {d.conf:.0%}"
            (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(frame, (x1, max(0, y1 - th - 8)), (x1 + tw + 8, y1), (b, g, r), -1)
            cv2.putText(frame, txt, (x1 + 4, y1 - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (255, 255, 255), 1, cv2.LINE_AA)
            # 车牌 / 车速：画在框下方（cv2 画不了中文，车牌用省份缩写）
            tags = []
            if d.plate:
                from .plate import plate_ascii
                tags.append(plate_ascii(d.plate))
            if d.speed:
                tags.append(f"{d.speed:.0f}km/h")
            if tags:
                t2 = "  ".join(tags)
                (tw2, th2), _ = cv2.getTextSize(t2, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
                yy = min(frame.shape[0] - 2, y2 + th2 + 6)
                cv2.rectangle(frame, (x1, yy - th2 - 4), (x1 + tw2 + 8, yy + 2), (0, 0, 0), -1)
                cv2.putText(frame, t2, (x1 + 4, yy - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                            (60, 240, 255), 1, cv2.LINE_AA)
            cv2.circle(frame, (int(d.center[0]), int(d.center[1])), 3, (b, g, r), -1)
        return frame


def _hex2bgr(h: str) -> Tuple[int, int, int]:
    h = h.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return b, g, r


class DetectorPool:
    """简单的单例包装，按需懒加载。"""

    _inst: Optional[Detector] = None

    @classmethod
    def get(cls) -> Optional[Detector]:
        return cls._inst

    @classmethod
    def init(cls, **kw) -> Detector:
        cls._inst = Detector(**kw)
        return cls._inst
