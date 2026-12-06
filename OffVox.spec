# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('vsr_worker.py','.'),('packaging/licenses/Spleeter-LICENSE.txt','licenses'),('assets/spleeter','assets/spleeter'),('web','web'),('build/melo-zh-en','melo-zh-en'),('shenghua_studio_redesign.html','.'),('assets/app.ico','assets')]
binaries = []
hiddenimports = ['webview.platforms.winforms', 'webview.platforms.edgechromium']
for package in ('imageio_ffmpeg','edge_tts','opencc','pythonnet','clr_loader','sherpa_onnx'):
    data, libs, modules = collect_all(package)
    datas += data
    binaries += libs
    hiddenimports += modules

a = Analysis(
    ['desktop_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['IPython', 'jedi', 'onnxruntime','tkinter','tkinterdnd2','PyQt5','PyQt6','PySide6','PySide2','gi','cefpython3','wx'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='OffVox',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='packaging\\windows\\version_info.txt',
    icon=['assets\\app.ico'],
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='OffVox')
