import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from pysufler.app_info import appdata_base, appdata_namespace
from pysufler.update_bridge import UpdateBridge
from pysufler.updates import MANIFEST, SIGNATURE


class Host(QObject):
    def __init__(self, base):
        super().__init__()
        self._closed = False
        self.profiles = SimpleNamespace(path=base / "profiles.json")
        self.state = {}
        self.library = SimpleNamespace(writer=None, token=None)
        self.sample_recorder = SimpleNamespace(active=False)
        self.speech = SimpleNamespace(busy=lambda: False)
        self.session = SimpleNamespace(is_generating=False, audio=SimpleNamespace(running=False))
        store = SimpleNamespace(snapshot=lambda *_: {"connections":[]})
        self.agent = SimpleNamespace(pending=None, store=store, identity=lambda: ("test", "personal"))

    def _emit(self, *_):
        pass


class UpdateCandidate(unittest.TestCase):
    def setUp(self):
        baseline = patch("pysufler.update_bridge.build_info", return_value={"version": "2.6.1"})
        baseline.start()
        self.addCleanup(baseline.stop)
        self.app = QApplication.instance() or QApplication([])
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.folder = self.base / "feed"
        self.folder.mkdir()
        self.key = Ed25519PrivateKey.generate()
        self.host = Host(self.base / "state")
        config = self.host.profiles.path.parent / "updates/feed.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"localFolder": str(self.folder), "key": self.key.public_key().public_bytes_raw().hex(),
                                      "channel": "preview"}))
        self.release("2.6.2-rc.1")
        self.bridge = UpdateBridge(self.host)

    def tearDown(self):
        self.bridge.close()
        self.temp.cleanup()

    def release(self, release):
        raw = json.dumps({"app":"PySufler","version":release,"notes":"QA: проверка списка изменений",
                          "package":f"PySufler-{release}-portable.zip",
                          "sha256":hashlib.sha256(b"test").hexdigest()}).encode("utf-8")
        (self.folder / MANIFEST).write_bytes(raw)
        (self.folder / SIGNATURE).write_bytes(base64.b64encode(self.key.sign(raw)))

    def await_check(self):
        until = time.monotonic() + 4
        while self.bridge.busy and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(.01)
        self.assertFalse(self.bridge.busy)

    def test_auto_check_during_recording_and_dismissal_survive_restart(self):
        self.assertTrue(self.bridge.timer.isActive())
        self.host.library.writer = object()
        self.bridge._automatic_check()
        self.await_check()
        self.assertTrue(self.bridge.public()["notify"])
        self.assertGreater(self.bridge.timer.remainingTime(), 1_700_000)
        with self.assertRaises(RuntimeError):
            self.bridge.dispatch("update:stage", {})
        self.bridge.dispatch("update:dismiss", {"version":"2.6.2-rc.1"})
        self.assertFalse(self.bridge.public()["notify"])
        self.assertEqual(self.bridge.public()["available"], "2.6.2-rc.1")
        self.bridge.close()
        self.bridge = UpdateBridge(self.host)
        self.bridge._automatic_check()
        self.await_check()
        self.assertFalse(self.bridge.public()["notify"])
        self.release("2.6.3-rc.1")
        self.bridge._automatic_check()
        self.await_check()
        self.assertTrue(self.bridge.public()["notify"])

    def test_manual_check_after_disabling_timer_and_invalid_interval(self):
        self.bridge.dispatch("update:save", {"key":self.bridge.feed["key"],"automatic":False,"interval":17})
        self.assertFalse(self.bridge.timer.isActive())
        with self.assertRaises(ValueError):
            self.bridge.dispatch("update:save", {"automatic":True,"interval":False})
        self.bridge.dispatch("update:check", {})
        self.await_check()
        self.assertEqual(self.bridge.public()["interval"], 17)
        self.assertFalse(self.bridge.timer.isActive())
        self.assertEqual(self.bridge.public()["available"], "2.6.2-rc.1")

    def test_isolated_rc_data_and_rollback_appdata(self):
        self.assertEqual(appdata_namespace("2.6.0-preview.3"), "PySufler-2.6")
        self.assertEqual(appdata_namespace("2.6.0-rc.1"), "PySufler-2.6-RC1")
        with patch.dict("os.environ", {"APPDATA":str(self.base / "PySufler-2.6-RC1")}):
            self.assertEqual(appdata_base(), self.base)
