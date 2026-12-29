"""React/Qt WebEngine desktop entry point; the classic GUI remains available."""
import sys


def main():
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
    if len(sys.argv) > 1 and sys.argv[1] == "--diarization-worker":
        from pysufler.diarization_worker import run_cli as diarize
        raise SystemExit(diarize(sys.argv[2:]))
    if getattr(sys, "frozen", False):
        import os
        from pathlib import Path
        from pysufler.app_info import build_info

        base = Path(os.environ.get("APPDATA") or Path.home())
        name = "PySufler-2.6" if build_info()["version"].startswith("2.6.") else "PySufler-2.5-RC1"
        if base.name != name:
            os.environ["APPDATA"] = str(base / name)
    if "--classic" in sys.argv:
        sys.argv.remove("--classic")
        from meeting_helper_modern_gui import main as launch
    else:
        from pysufler.web_window import main as launch
    launch()

if __name__ == "__main__":
    main()
