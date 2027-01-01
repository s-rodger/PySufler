# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from importlib.util import find_spec
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs


bundle = Path(SPECPATH) / 'dist' / 'native-tinyasr'
native_files = ('tinyasr.dll', 'en-ru-uk.tzf.gz', 'silero_vad.onnx.gz', 'Silero-VAD-MIT.txt',
                'TinyASR-APACHE-2.0.txt', 'TinyASR-weights-APACHE-2.0.txt',
                'Rust-COPYRIGHT.txt', 'Rust-LICENSE-APACHE.txt', 'Rust-LICENSE-MIT.txt')
if any(not (bundle / name).is_file() for name in native_files):
    raise SystemExit('Build the pinned TinyASR bundle before freezing PySufler.')

a = Analysis(
    ['meeting_helper_web_gui.py'],
    pathex=[],
    binaries=collect_dynamic_libs('sherpa_onnx') if find_spec('sherpa_onnx') else [],
    datas=[('meeting_helper.ico', '.'), ('frontend/dist', 'frontend/dist'), ('assets/stt-probe.wav', 'assets'),
           ('assets/stt-probe-ru.wav', 'assets'), ('assets/stt-probe-uk.wav', 'assets'),
           ('LICENSE', 'licenses'), ('docs/third-party-distribution.md', 'licenses'),
           ('docs/frontend-licenses.txt', 'licenses'),
           ('dist/build-info.json', '.'), ('pysufler/pyannote_worker.py', 'pysufler')]
          + [(str(bundle / name), 'tinyasr') for name in native_files]
          + [('docs/THIRD-PARTY-NOTICES.md', 'tinyasr')] + collect_data_files('tzdata'),
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# The desktop is Qt Widgets + WebEngine, with no QML screens or optional
# Qt add-on widgets. Do not ship unrelated plugins pulled by PyInstaller.
QT_UNUSED = ('qt6charts', 'qt6datavisualization', 'qt6graphs', 'qt6grpc', 'qt6httpserver',
             'qt6lottie', 'qt6mqtt', 'qt6networkauth', 'qt6quick3d', 'qt6quicktimeline',
             'qt6virtualkeyboard', 'qt6waylandcompositor', 'qt6coap', 'qt6canvaspainter')

def desktop_runtime(entry):
    dest = entry[0].replace('\\', '/').lower()
    if '/qml/' in dest or '/virtualkeyboard/' in dest or '/plugins/sceneparsers/' in dest:
        return False
    name = dest.rsplit('/', 1)[-1]
    return not name.startswith(QT_UNUSED) and 'qtvirtualkeyboard' not in name

a.binaries = [entry for entry in a.binaries if desktop_runtime(entry)]
a.datas = [entry for entry in a.datas if desktop_runtime(entry)]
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
    version='version_info_30.txt',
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
