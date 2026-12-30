import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from PySide6.QtCore import QCoreApplication

from pysufler.instance_guard import InstanceGuard


def owner(profile):
    app = QCoreApplication([])
    guard = InstanceGuard(profile)
    if not guard.acquire():
        return 2
    ready = profile / "ready"
    guard.activated.connect(lambda: (profile / "activated").touch())
    ready.touch()
    try:
        return app.exec()
    finally:
        guard.close()


class InstanceGuardTests(unittest.TestCase):
    def test_activation_isolation_and_crash_recovery(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        self.addCleanup(lambda: app)
        with TemporaryDirectory() as temporary:
            profile = Path(temporary, "Profile")
            profile.mkdir()
            process = subprocess.Popen([sys.executable, __file__, "--owner", str(profile)])
            try:
                deadline = time.monotonic() + 10
                while not (profile / "ready").exists() and time.monotonic() < deadline:
                    self.assertIsNone(process.poll())
                    time.sleep(.025)
                self.assertTrue((profile / "ready").exists())
                alias = Path(temporary, "PROFILE" if os.name == "nt" else "Profile")
                secondary = InstanceGuard(alias)
                try:
                    self.assertFalse(secondary.acquire())
                    self.assertTrue((profile / "activated").is_file())
                finally:
                    secondary.close()
                isolated = InstanceGuard(Path(temporary, "Isolated"))
                try:
                    self.assertTrue(isolated.acquire())
                finally:
                    isolated.close()
            finally:
                process.kill()
                process.wait(timeout=5)
            replacement = InstanceGuard(profile)
            try:
                self.assertTrue(replacement.acquire())
            finally:
                replacement.close()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--owner":
        sys.exit(owner(Path(sys.argv[2])))
    unittest.main()
