# -*- mode: python ; coding: utf-8 -*-
"""单文件版（onefile）：一个 SmartRetrofit.exe 就是全部程序，不含 AI 权重。

和 SmartRetrofit.spec 的区别只有一处：把运行库、界面、模型（YOLO/车牌）、
llama.cpp 运行时全部塞进 exe 自己，运行时解包到 %TEMP%\\_MEIxxxx。

AI 权重（2.8 GB）**不进去**：那会让 exe 变成 3.5 GB，每次启动解包十几秒，
还可能被安全软件当大体积自解压样本拦下。权重由首次运行向导下载到
exe 同级的 SmartRetrofit_Data\\models\\vlm（可改位置）。

构建前先保证 dist\\vlm_launcher.exe 存在（由 SmartRetrofit.spec 产出）。
"""
import os

_extra_binaries = []
try:
    import onnxruntime as _ort
    _capi = os.path.join(os.path.dirname(_ort.__file__), 'capi')
    for _dll in ('DirectML.dll', 'onnxruntime_providers_shared.dll'):
        _p = os.path.join(_capi, _dll)
        if os.path.exists(_p):
            _extra_binaries.append((_p, 'onnxruntime/capi'))
except Exception:
    pass

_datas = []
for _root, _dirs, _files in os.walk('models'):
    if 'vlm' in _root.split(os.sep):
        continue
    _dirs[:] = [d for d in _dirs if d != 'vlm']
    for _f in _files:
        _p = os.path.join(_root, _f)
        _datas.append((_p, os.path.dirname(_p)))

_bin_src = os.path.join('models', 'vlm', 'bin')
if os.path.isdir(_bin_src):
    for _f in os.listdir(_bin_src):
        _datas.append((os.path.join(_bin_src, _f), 'models/vlm/bin'))

# 启动器：单文件版没有"exe 同级"可放，只能一起解包到 _MEIPASS。
# 它是先由 SmartRetrofit.spec 产出的独立 onefile 引导程序。
_lch = os.path.join('dist', 'vlm_launcher.exe')
if not os.path.exists(_lch):
    _lch = os.path.join('vlm_launcher.exe')
if os.path.exists(_lch):
    _datas.append((_lch, '.'))

from PyInstaller.utils.hooks import collect_submodules as _subs
_req = _subs('requests') + _subs('urllib3') + ['certifi', 'idna',
                                               'charset_normalizer']

a = Analysis(
    ['app/main.py'],
    pathex=['.'],
    binaries=_extra_binaries,
    datas=_datas + [('app/resources', 'app/resources'),
                ('app/web', 'app/web')],
    hiddenimports=_req,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas', 'PySide6.QtWebEngineCore',
              'PySide6.Qt3DCore', 'PySide6.QtQuick', 'PySide6.QtMultimedia'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='SmartRetrofit',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=['vcruntime140.dll', 'msvcp140.dll'],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app/resources/app.ico'],
)
