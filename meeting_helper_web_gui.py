"""React/Qt WebEngine desktop entry point; the classic GUI remains available."""
import sys


def main():
    if sys.argv[1:] == ["--tinyasr-worker"]:
        from pysufler.tinyasr_worker import main as recognize
        raise SystemExit(recognize())
    handoff = False
    if len(sys.argv) > 2 and sys.argv[1] == "--document-worker":
        from pysufler.documents import main as extract
        extract(sys.argv[2:])
        return
    if len(sys.argv) > 2 and sys.argv[1] == "--wait-for-pysufler":
        import ctypes

        pid = int(sys.argv[2])
        del sys.argv[1:3]
        if not 0 < pid < 2**31:
            raise SystemExit(2)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if handle:
            try:
                if kernel.WaitForSingleObject(handle, 20000) != 0:
                    raise SystemExit(2)
            finally:
                kernel.CloseHandle(handle)
        elif ctypes.get_last_error() != 87:  # Parent already exited.
            raise SystemExit(2)
        handoff = True
    if len(sys.argv) > 1 and sys.argv[1] == "--diarization-worker":
        from pysufler.diarization_worker import run_cli as diarize
        raise SystemExit(diarize(sys.argv[2:]))
    import os
    from pysufler.app_info import PROFILE_SCHEMA, STABLE_NAMESPACE, appdata_base, appdata_namespace, build_info
    from pysufler.startup_timing import mark

    mark("python-entry")

    base = appdata_base()
    release = build_info()["version"]
    namespace = appdata_namespace(release)
    os.environ["APPDATA"] = str(base / namespace)
    if namespace == STABLE_NAMESPACE:
        from pathlib import Path
        from pysufler.updates import UpdateStore
        profile = Path(os.environ["APPDATA"]) / "PySufler"
        store = UpdateStore(profile / "updates", profile)
        if not store.profile_compatible(PROFILE_SCHEMA):
            from PySide6.QtWidgets import QApplication, QMessageBox
            app = QApplication.instance() or QApplication(sys.argv)
            QMessageBox.warning(None, "PySufler", "Эта версия не поддерживает схему рабочего профиля. Откройте совместимую версию PySufler.")
            return 2
        if getattr(sys, "frozen", False) and not handoff and "--classic" not in sys.argv:
            target = store.active_runtime(release, Path(sys.executable), PROFILE_SCHEMA)
            if target:
                import subprocess
                subprocess.Popen([str(target), *sys.argv[1:]], cwd=target.parent)
                return 0
    migration_option = next((arg for arg in ("--migrate-2.6.1", "--migrate-2.7.0", "--migrate-2.8.0",
                                            "--migrate-2.9.0", "--migrate-3.0.1") if arg in sys.argv), "")
    if migration_option:
        sys.argv.remove(migration_option)
    if "--classic" in sys.argv:
        sys.argv.remove("--classic")
        from meeting_helper_modern_gui import main as launch
        return launch()
    mark("native-qt-import-start")
    from pysufler.web_window import main as launch
    mark("native-qt-imported")

    previous = ""
    if release.startswith("2.7.") and (migration_option == "--migrate-2.6.1" or handoff):
        previous = "2.6.1"
    elif release.startswith("2.8.") and (migration_option == "--migrate-2.7.0" or handoff):
        previous = "2.7.0"
    elif release.startswith("2.9.") and (migration_option == "--migrate-2.8.0" or handoff):
        previous = "2.8.0"
    elif release.startswith("3.0.") and (migration_option == "--migrate-2.9.0" or handoff):
        previous = "2.9.0"
    elif namespace == STABLE_NAMESPACE and (migration_option == "--migrate-3.0.1" or handoff):
        previous = "3.0.1"
    legacy = base / appdata_namespace(previous) / "PySufler" if previous else None
    return launch(migration=legacy, migration_version=previous)

if __name__ == "__main__":
    raise SystemExit(main())
