"""文件读写小工具：解决 OpenCV 在 Windows 中文（非 ASCII）路径下的静默失败。

cv2.imwrite / cv2.VideoWriter 内部用 ANSI fopen 打开文件，路径里若含中文
（例如安装目录 `交付\\01_Windows电脑端\\...`）会直接失败：
  - imwrite 返回 False，且不抛异常；
  - VideoWriter 只生成几十~几百字节的空容器文件。
开发目录是纯英文路径，所以一直正常，装机到中文目录后才暴露。

这里统一用两种方式绕过：
  1) 图片：先 cv2.imencode 编码到内存，再用 Python open(..., 'wb') 写字节；
  2) 视频：先写 %TEMP% 下的 ASCII 临时文件，release 后再移动到目标路径。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

import cv2

_CLIP_TMP_DIR = ""


def clip_tmp_dir() -> str:
    """录像临时目录（%TEMP% 下的纯 ASCII 路径）。"""
    global _CLIP_TMP_DIR
    if _CLIP_TMP_DIR:
        return _CLIP_TMP_DIR
    base = tempfile.gettempdir()
    d = Path(base) / "SmartRetrofit_clips"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = Path(base)
    _CLIP_TMP_DIR = str(d)
    return _CLIP_TMP_DIR


def temp_clip_path(final_path: str) -> str:
    """为最终（可能含中文）的路径分配一个 ASCII 临时文件，后缀保持一致。"""
    name = os.path.basename(str(final_path)) or "clip.mp4"
    stem, ext = os.path.splitext(name)
    ext = ext or ".mp4"
    return os.path.join(clip_tmp_dir(), f"{stem}_{uuid.uuid4().hex[:6]}{ext}")


def move_into(tmp_path: str, final_path: str) -> bool:
    """把临时文件移动到目标路径（shutil 支持 Unicode 路径）。"""
    try:
        if not tmp_path or not os.path.isfile(tmp_path):
            return False
        dst = Path(str(final_path))
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        if dst.exists():
            try:
                dst.unlink()
            except Exception:
                pass
        shutil.move(tmp_path, str(dst))
        return dst.exists() and dst.stat().st_size > 0
    except Exception:
        return False


def imwrite(path, img, quality: int = 82) -> bool:
    """cv2.imwrite 的 Unicode 安全替代：编码到内存后用 Python 写字节。"""
    p = str(path)
    try:
        ext = os.path.splitext(p)[1].lower()
        if ext in (".jpg", ".jpeg", ""):
            enc = ".jpg"
            params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
            if not ext:
                p += ".jpg"
        elif ext == ".png":
            enc, params = ".png", []
        else:
            enc, params = ext, []
        ok, buf = cv2.imencode(enc, img, params)
        if not ok or buf is None:
            return False
        parent = os.path.dirname(p)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(p, "wb") as f:
            f.write(buf.tobytes())
        return os.path.getsize(p) > 0
    except Exception:
        return False
