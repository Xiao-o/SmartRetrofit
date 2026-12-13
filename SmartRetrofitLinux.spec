# -*- mode: python ; coding: utf-8 -*-
"""Ubuntu 64 位（Linux）打包脚本。

与 Windows 版 SmartRetrofit.spec 的差别：
  1. 不收集 DirectML.dll（Linux 用 onnxruntime-gpu 的 CUDA EP）；
  2. 不产出 vlm_launcher（Linux 不需要那层脱壳启动器，直接 Popen）；
  3. 图标用 PNG（Qt 在 Linux 上不读 .ico）；
  4. 不打 UPX（Linux 上 UPX 压过的 Qt 库反而更容易出问题，且没有收益）。

产物：dist_linux/SmartRetrofit/ 目录（SmartRetrofit + _internal/），
配合 .build/build_linux.sh 拷贝资源、补可执行位、打 tar.gz。
"""
import os

_datas = []

# 模型资源：YOLO / 车牌随包发布；models/vlm 的 3.5 GB 权重不进包里，
# 由向导下载或现场拷贝（与 Windows 版一致）。
for _root, _dirs, _files in os.walk('models'):
    if 'vlm' in _root.split(os.sep):
        continue
    _dirs[:] = [d for d in _dirs if d != 'vlm']
    for _f in _files:
        _p = os.path.join(_root, _f)
        _datas.append((_p, os.path.dirname(_p)))

# llama.cpp 的 Linux 运行时打进 _internal：
# .build/fetch_llama_linux.sh 会把它放到 models/vlm/bin（llama-server + libggml*.so）。
# 单文件/精简使用者不拷 models 目录也能跑 AI。
_bin_src = os.path.join('models', 'vlm', 'bin')
if os.path.isdir(_bin_src):
    for _f in os.listdir(_bin_src):
        _p = os.path.join(_bin_src, _f)
        if os.path.isfile(_p) and not _f.lower().endswith(('.dll', '.exe')):
            _datas.append((_p, 'models/vlm/bin'))

# 向导要联网下载权重：requests / urllib3 是纯 Python 包，把子模块收齐。
from PyInstaller.utils.hooks import collect_submodules as _subs
_req = _subs('requests') + _subs('urllib3') + ['certifi', 'idna',
                                               'charset_normalizer']

a = Analysis(
    ['app/main.py'],
    pathex=['.'],
    binaries=[],
    datas=_datas + [('app/resources', 'app/resources'),
                ('app/web', 'app/web')],
    hiddenimports=_req,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas',
              'PySide6.QtWebEngineCore', 'PySide6.Qt3DCore', 'PySide6.QtQuick',
              'PySide6.QtMultimedia'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SmartRetrofit',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app/resources/app.png'] if os.path.exists('app/resources/app.png') else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='SmartRetrofit',
)
