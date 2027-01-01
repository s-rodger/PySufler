"""Opt-in startup markers for an isolated benchmark. Never logs user settings."""

import os
import time


def mark(phase):
    destination = os.environ.get("PYSUFLER_STARTUP_TIMING")
    if destination:
        try:
            with open(destination, "a", encoding="utf-8") as output:
                output.write(f"{time.perf_counter():.6f} {phase}\n")
        except OSError:
            pass
