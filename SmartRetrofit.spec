# -*- mode: python ; coding: utf-8 -*-
import os

# DirectML 运行库（显卡加速）不一定被默认 hook 收集，显式带上，
# 否则到了现场只能跑 CPU。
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


# 模型资源：YOLO/车牌等随包发布。
# models/vlm（llama.cpp 运行时 + 3.5GB 权重）**不进 _internal**：
#   一是每次重打包都要重拷 3.5GB，二是它需要能被用户单独替换，
#   所以放在 exe 同级的 models/vlm 下，由 app.config.vlm_dir() 定位。
_datas = []
for _root, _dirs, _files in os.walk('models'):
    if 'vlm' in _root.split(os.sep):
        continue
    _dirs[:] = [d for d in _dirs if d != 'vlm']
    for _f in _files:
        _p = os.path.join(_root, _f)
        _datas.append((_p, os.path.dirname(_p)))

# llama.cpp 运行时（106 MB）打进 _internal：换机器部署时不必再拷 models\vlm\bin，
# 首次运行向导只负责下载两个 gguf 权重。程序目录里自带的 bin 仍然优先。
_bin_src = os.path.join('models', 'vlm', 'bin')
if os.path.isdir(_bin_src):
    for _f in os.listdir(_bin_src):
        _datas.append((os.path.join(_bin_src, _f), 'models/vlm/bin'))

# 首次运行向导要联网下载权重，requests 是纯 Python 包（会进 PYZ），
# 用 collect_submodules 确保 urllib3 / charset_normalizer 等子模块不漏。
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
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas', 'PySide6.QtWebEngineCore', 'PySide6.Qt3DCore', 'PySide6.QtQuick', 'PySide6.QtMultimedia'],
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
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app/resources/app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='SmartRetrofit',
)

# ---------------------------------------------------------------------------
# AI 后端启动器（onefile 单文件）。
# 主程序自己 CreateProcess 启动 llama-server 在打包环境里会 0xC0000005，
# 由这个 onefile 引导的进程去启动则正常，所以单独产出一个小 exe，
# 输出到与 SmartRetrofit.exe 同级的目录。
# ---------------------------------------------------------------------------
lch = Analysis(
    ['app/vlm_launcher.py'],
    pathex=['.'],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'numpy', 'cv2', 'onnxruntime', 'PySide6', 'PIL',
              'matplotlib', 'scipy', 'pandas'],
    noarchive=False,
    optimize=0,
)
lpyz = PYZ(lch.pure)
lexe = EXE(
    lpyz,
    lch.scripts,
    lch.binaries,
    lch.datas,
    [],
    name='vlm_launcher',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
