"""Native boundary integration against a real synthetic MCP HTTP server."""
import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
import config_manager as config
from pysufler.profiles import ProfileStore
from pysufler.history import HistoryStore
from pysufler.web_backend import WebBackend
from pysufler.streaming import CancellationToken
from test_mcp_stage3 import HTTPFixture


class AgentBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        settings = config.normalize_settings({"system_audio_enabled": False, "save_history": False})
        store = ProfileStore(self.root / "profiles.json").load(settings)
        self.backend = WebBackend(settings=settings, profiles=store, history=HistoryStore(self.root / "history"))

    def tearDown(self): self.backend.close(); self.tmp.cleanup()

    def send(self, action, **data):
        return json.loads(self.backend.dispatch(action, json.dumps(data)))["ok"]

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition(): return True
            time.sleep(.01)
        return False

    def create(self, url="http://127.0.0.1:9/mcp"):
        self.assertTrue(self.send("mcp:save", name="Synthetic", kind="http", url=url,
                                  command="", args=[], workspace="", enabled=True, scope="personal"))
        return self.backend.agent.public()["connections"][-1]["id"]

    def test_isolation_and_ordinary_ai_without_stt_binding(self):
        self.create()
        other = self.backend.profiles.create("Рабочий", "openai", scope="work")
        self.backend.profiles.update(other, {"llm_model": "fixture"})
        self.assertTrue(self.send("profile:activate", id=other))
        snapshot = self.backend.snapshot()
        self.assertEqual(snapshot["integrations"]["connections"], [])
        self.assertFalse(snapshot["integrations"]["agentEnabled"])
        self.assertIsNone(snapshot["sttProfiles"]["activeId"])
        self.assertFalse(self.send("record:toggle"))

    def test_real_discovery_manual_context_and_cancel(self):
        with closing(HTTPFixture()) as server:
            identifier = self.create(server.url)
            self.assertTrue(self.send("mcp:check", id=identifier))
            self.assertTrue(self.wait(lambda: self.backend.agent.public()["connections"][0]["state"] == "ready"))
            tools = self.backend.agent.public()["connections"][0]["tools"]
            self.assertTrue(tools)
            self.assertFalse(any(t["enabled"] for t in tools))
            name = tools[0]["name"]
            self.assertTrue(self.send("mcp:select-tools", id=identifier, tools=[{"name": name, "enabled": True}]))
            self.assertTrue(self.send("agent:toggle", enabled=True))
            self.assertTrue(self.send("agent:search", connectionId=identifier, tool=name, arguments={"text": "synthetic"}))
            self.assertTrue(self.wait(lambda: bool(self.backend.agent.contexts)))
            self.assertEqual(self.backend.agent.public()["connections"][0]["state"], "ready")
            self.assertEqual(self.backend.state["question"], "")
            self.backend.agent.prepare()
            self.assertTrue(self.backend.session.settings["_agent_context"])
            self.assertTrue(self.send("session:clear"))
            self.assertEqual(self.backend.agent.contexts, [])

    def test_no_secret_crosses_snapshot(self):
        identifier = self.create()
        profile, scope = self.backend.agent.identity()
        self.backend.agent.store.update(profile, scope, identifier, {}, api_key="synthetic-test-secret")
        self.assertNotIn("synthetic-test-secret", self.backend.bootstrap())
        self.assertNotIn("key_dpapi", self.backend.bootstrap())

    def test_remote_plain_http_rejected_before_io(self):
        self.assertFalse(self.send("mcp:save", name="Unsafe", kind="http", url="http://example.invalid/mcp",
                                   enabled=True, scope="personal"))
        self.assertIn("HTTPS", self.backend.state["error"]["message"])

    def test_stt_model_change_cancels_probe_on_same_endpoint(self):
        token = self.backend._probe_token = CancellationToken()
        serial = self.backend._stt_serial
        endpoint = self.backend.settings["whisper_url"]
        identifier = self.backend.snapshot()["sttProfiles"]["activeId"]
        self.assertTrue(self.send("stt:save", id=identifier, name="Synthetic", settings={"stt_model": "another-model"}))
        self.assertEqual(self.backend.settings["whisper_url"], endpoint)
        self.assertTrue(token.event.is_set())
        self.assertGreater(self.backend._stt_serial, serial)
        self.assertEqual(self.backend.state["stt"]["state"], "idle")

    def test_confirmation_only_from_matching_ui_request(self):
        self.backend.agent.prepare()
        settings = dict(self.backend.session.settings)
        result = []
        worker = threading.Thread(target=lambda: result.append(self.backend.agent.confirm(
            settings, {"name": "write", "connection": "Synthetic"}, {"text": "test"}, CancellationToken())))
        worker.start()
        self.assertTrue(self.wait(lambda: self.backend.agent.pending is not None))
        self.assertFalse(self.send("agent:confirm", requestId="obsolete", approved=True))
        request = self.backend.agent.pending["requestId"]
        digest = self.backend.agent.pending["digest"]
        self.assertFalse(self.send("agent:confirm", requestId=request, digest="wrong", approved=False))
        self.assertTrue(self.send("agent:confirm", requestId=request, digest=digest, approved=False))
        worker.join(1)
        self.assertEqual(result, [False])

    def test_stale_results_ignored_and_foreign_tools_rejected(self):
        self.backend.agent._receive(-1, "result", {"tool": "foreign", "result": "private"})
        self.assertEqual(self.backend.agent.events, [])
        identifier = self.create()
        self.assertFalse(self.send("mcp:select-tools", id=identifier, tools=[{"name": "unknown", "enabled": True}]))

    def test_cancel_resets_checking_connection(self):
        identifier = self.create()
        self.backend.agent.store.set_state(*self.backend.agent.identity(), identifier, "checking")
        self.backend.agent.cancel()
        self.assertEqual(self.backend.agent.public()["connections"][0]["state"], "disconnected")

    def test_stt_edit_bind_and_restart(self):
        self.assertTrue(self.send("stt:save", name="Synthetic STT", scope="personal", settings={"whisper_url": "http://127.0.0.1:9999/transcribe"}))
        identifier = self.backend.snapshot()["sttProfiles"]["profiles"][-1]["id"]
        self.assertTrue(self.send("stt:select", id=identifier))
        self.assertEqual(self.backend.settings["whisper_url"], "http://127.0.0.1:9999/transcribe")
        self.backend.profiles.persist()
        self.backend.close()
        settings = config.normalize_settings({"system_audio_enabled": False})
        store = ProfileStore(self.root / "profiles.json").load(settings)
        self.backend = WebBackend(settings=settings, profiles=store, history=HistoryStore(self.root / "history"))
        self.assertEqual(self.backend.snapshot()["sttProfiles"]["activeId"], identifier)


if __name__ == "__main__": unittest.main()
