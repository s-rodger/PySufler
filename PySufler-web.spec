# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from importlib.util import find_spec
from PyInstaller.utils.hooks import collect_dynamic_libs


a = Analysis(
    ['meeting_helper_web_gui.py'],
    pathex=[],
    binaries=collect_dynamic_libs('sherpa_onnx') if find_spec('sherpa_onnx') else [],
    datas=[('meeting_helper.ico', '.'), ('frontend/dist', 'frontend/dist'), ('assets/stt-probe.wav', 'assets'),
           ('dist/build-info.json', '.'), ('pysufler/pyannote_worker.py', 'pysufler')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='PySufler',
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
    icon=['meeting_helper.ico'],
    version='version_info_preview.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='PySufler',
)

target_dir = Path(DISTPATH) / 'PySufler' / '_internal'
# PyInstaller can collect an unrelated ICU 78 from the build machine. PySide6
# uses the Windows system ICU; the unrelated DLL breaks QtCore at startup.
for incompatible_icu in ('icuuc.dll', 'icudt78.dll'):
    (target_dir / incompatible_icu).unlink(missing_ok=True)
