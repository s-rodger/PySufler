"""React/Qt WebEngine desktop entry point; the classic GUI remains available."""
import sys


def main():
    if "--classic" in sys.argv:
        sys.argv.remove("--classic")
        from meeting_helper_modern_gui import main as launch
    else:
        from pysufler.web_window import main as launch
    launch()

if __name__ == "__main__":
    main()
