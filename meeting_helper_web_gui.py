"""React/Qt WebEngine desktop entry point; the classic GUI remains available."""
import sys


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--diarization-worker":
        from pysufler.diarization_worker import run_cli as diarize
        raise SystemExit(diarize(sys.argv[2:]))
    if getattr(sys, "frozen", False):
        import os
        from pathlib import Path

        base = Path(os.environ.get("APPDATA") or Path.home())
        name = "PySufler-2.5-Preview-3"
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
