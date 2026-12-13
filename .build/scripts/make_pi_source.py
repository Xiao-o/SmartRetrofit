# -*- coding: utf-8 -*-
"""打一个树莓派专用的源码部署包（小、可直接跑、可现场改）。

产物：交付/02_Linux服务端/SmartRetrofit_<ver>_raspi_source.tar.gz

不含：models/vlm（2.9 GB 大模型，Pi 上跑不动）、data/（运行期生成）、
      build/dist（打包中间产物）、交付/（其它平台的包）。
"""
import os, sys, tarfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import re, pathlib
src = pathlib.Path(ROOT, "app/config.py").read_text(encoding="utf-8")
VER = re.search(r'APP_VER\s*=\s*"([^"]+)"', src).group(1)

NAME = "SmartRetrofit"
OUT = pathlib.Path(ROOT, "交付/02_Linux服务端",
                   f"SmartRetrofit_{VER}_raspi_source.tar.gz")
OUT.parent.mkdir(parents=True, exist_ok=True)

INCLUDE_DIRS = ["app", "models/plate", "app/resources", "app/web"]
INCLUDE_FILES = [
    "models/yolov8n.onnx",
    "models/yolov8n320.onnx",
    "models/_test.jpg",
    "models/模型说明.md",
    "SmartRetrofit.sh",
    "SmartRetrofitLinux.spec",
    "requirements-linux-pi.txt",
    "requirements-linux-arm64.txt",
    "requirements-linux.txt",
    ".build/build_linux.sh",
    ".build/fetch_llama_linux.sh",
    ".build/linux/raspi_setup.sh",
    ".build/scripts/make_onnx_320.py",
    "交付/04_文档/树莓派4B部署指南.md",
    "交付/04_文档/树莓派4B部署记录_192.168.3.44.md",
    "交付/04_文档/使用手册.md",
]

README = """SmartRetrofit v{ver} —— 树莓派源码部署包
==================================================

三步跑起来（假设解压到 ~/SmartRetrofit）：

  1) tar -xzf SmartRetrofit_{ver}_raspi_source.tar.gz
     cd SmartRetrofit

  2) sudo bash .build/linux/raspi_setup.sh
     （装系统库 + Python 依赖 + 体检；只体检不动系统用 --check）

  3) ./SmartRetrofit.sh

没接显示器？用无头模式，然后用浏览器访问网页工作台：

     # 先启动一次，在「设置 → 接口」里把 HTTP 接口打开（默认端口 8808）
     QT_QPA_PLATFORM=offscreen ./SmartRetrofit.sh
     # 浏览器打开： http://<树莓派IP>:8808/

本包内已带：
  models/yolov8n.onnx      检测模型（640 输入，全精度）
  models/yolov8n320.onnx   ★ Pi 4B 用这个：输入固定 320，单帧 260ms / 1.9fps
                           （默认那个是 640 固定输入，设置页填 320 会被忽略）
  models/plate/            车牌 OCR 模型
  app/web/                 网页工作台（离线，无外网请求）

包内没有（按需自己放）：
  models/yolov8s.onnx / yolov8m.onnx   更准但更慢，Pi 4B 不建议
  models/vlm/                           AI 值班员权重（2.9 GB，Pi 上跑不动）

参数建议（「设置 → 识别」）：
  Pi 4B：模型选 models/yolov8n320.onnx / 输入 320 / 帧率 2 / 关掉分块 / 线程 3
  Pi 5 ：yolov8n / 640 / 3~5 fps

详细说明见：树莓派4B部署指南.md
"""
README_NAME = "README_树莓派.txt"


def add(tf, path: pathlib.Path, arc: str, mode=None):
    if mode is None:
        mode = 0o755 if path.suffix == ".sh" or os.access(path, os.X_OK) else 0o644
        if path.suffix in (".sh",):
            mode = 0o755
        else:
            mode = 0o644
    ti = tf.gettarinfo(str(path), arcname=arc)
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    ti.mode = mode
    ti.mtime = int(time.time())
    with open(path, "rb") as f:
        tf.addfile(ti, f)


n = 0
with tarfile.open(OUT, "w:gz", compresslevel=6) as tf:
    for d in INCLUDE_DIRS:
        base = pathlib.Path(ROOT, d)
        if not base.exists():
            print("跳过（不存在）", d)
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for fn in files:
                if fn.endswith((".pyc", ".pyo")):
                    continue
                p = pathlib.Path(root, fn)
                arc = f"{NAME}/" + os.path.relpath(p, ROOT).replace(os.sep, "/")
                add(tf, p, arc)
                n += 1

    for f in INCLUDE_FILES:
        p = pathlib.Path(ROOT, f)
        if not p.exists():
            print("跳过（不存在）", f)
            continue
        arc = f"{NAME}/" + f.replace(os.sep, "/")
        if f.startswith("交付/"):
            arc = f"{NAME}/" + os.path.basename(f)
        add(tf, p, arc)
        n += 1

    data = README.format(ver=VER).encode("utf-8")
    ti = tarfile.TarInfo(f"{NAME}/{README_NAME}")
    ti.size = len(data)
    ti.mode = 0o644
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    ti.mtime = int(time.time())
    import io
    tf.addfile(ti, io.BytesIO(data))
    n += 1

size = OUT.stat().st_size
print(f"✓ {OUT}")
print(f"  {n} 个文件　{size/1e6:.1f} MB")
