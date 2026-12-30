"""Profile, wire protocol and native bridge regressions. All fixtures are local."""

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import config_manager as config
from pysufler.agent_answers import AgentAnswerService
from pysufler.capabilities import CapabilityChecker
from pysufler.history import HistoryStore
from pysufler.hub_contract import CHAT_PATH
from pysufler.integrations import IntegrationService
from pysufler.model_catalog import catalog, chat_ids, safe_models
from pysufler.profiles import ProfileStore
from pysufler.provider_errors import ProviderError
from pysufler.providers import ChatProvider, completion_url
from pysufler.streaming import CancellationToken, GenerationCancelled, GenerationEvent
from pysufler.web_backend import WebBackend


class CatalogTests(unittest.TestCase):
    def test_metadata_wins_and_multimodal_chat_is_retained(self):
        rows = [
            {"id": "language", "mode": "embedding"}, {"id": "embed-chat", "task": "chat"},
            {"name": "local", "capabilities": ["completion", "tools", "vision"]},
            {"id": "rerank-api", "openai": {"mode": "rerank"}},
            {"id": "vector", "ollama": {"capabilities": ["embedding"]}},
            {"id": "special", "mode": "moderation"},
            {"id": "multimodal", "info": {"meta": {"capabilities": {"image_generation": True}}}},
            {"id": "voice", "type": "speech"}, {"id": "pictures", "task": "text-to-image"},
            {"id": "x", "capabilities": {"chat": False}}, {"id": "c", "capabilities": {"chat": True}},
        ]
        entries = catalog(safe_models(rows))
        self.assertEqual(chat_ids(entries), ["embed-chat", "local", "multimodal", "c"])
        self.assertEqual([r["kind"] for r in entries],
                         ["embedding", "chat", "chat", "rerank", "embedding", "other",
                          "unknown", "speech", "image", "other", "chat"])

    def test_legacy_flat_ids_use_task_markers_only(self):
        rows = [{"id": name} for name in ("nomic-embed-text:latest", "x/reranker-2", "my-whisper",
                                          "custom-chat", "coder-vision", "member", "agent/tool-2025")]
        self.assertEqual(chat_ids(catalog(rows)), ["custom-chat", "coder-vision", "member", "agent/tool-2025"])

    def test_untrusted_fields_duplicates_and_reflected_credentials(self):
        rows = [None, {"id": 4}, {"model": "   "}, {"id": "a\nb"}, {"id": "a" * 257},
                {"id": "https://example.invalid"}, {"id": "id-secret"},
                {"id": "m", "description": "secret", "mode": "secret"},
                {"id": "m", "mode": "rerank", "origin": "secret"}]
        self.assertEqual(safe_models(rows, "secret"), [{"id": "m", "mode": "rerank"}])

    def test_specialized_direct_generation_and_full_probe_do_not_send(self):
        settings = config.normalize_settings({"llm_model": "local-embed-text"})
        provider = ChatProvider(settings)
        with patch("pysufler.providers.http_events") as post:
            with self.assertRaisesRegex(RuntimeError, "не поддерживает чат"):
                list(provider.generate("synthetic"))
            post.assert_not_called()
        provider = Mock(settings={"llm_model": "opaque"})
        provider.list_models.return_value = [{"id": "opaque", "mode": "embedding"}]
        result = CapabilityChecker(Mock(create=Mock(return_value=provider))).check({**settings, "llm_model": "opaque"})
        self.assertEqual(result["models"], "FAIL")
        self.assertEqual(result["server"], "PASS")
        provider.generate.assert_not_called()

    def test_empty_final_at_budget_has_actionable_error_and_no_reasoning(self):
        content = {"choices": [{"delta": {"reasoning_content": "private"}, "finish_reason": "length"}]}
        with patch("pysufler.providers.http_events", return_value=[content, {"_done": True}]):
            with self.assertRaisesRegex(ProviderError, "Лимит исчерпан до появления текста") as caught:
                list(ChatProvider(config.normalize_settings({})).generate("question", stream=True))
        self.assertNotIn("private", str(caught.exception))

    def test_unreachable_optional_hub_tools_preserve_direct_chat_and_notice(self):
        store = Mock()
        store.snapshot.return_value = {"connections": [
            {"id": "h", "enabled": True, "kind": "hub", "tools": [{"enabled": True}]}
        ]}
        tools = IntegrationService(store)
        tools.discover = Mock(side_effect=RuntimeError("private address"))
        provider = Mock()
        provider.generate.return_value = [GenerationEvent("text", "direct reply"), GenerationEvent("completed")]
        service = AgentAnswerService(tools, Mock(), Mock(), registry=Mock(create=Mock(return_value=provider)))
        settings = dict(active_profile_id="a", _agent_enabled=True, _agent_tools_verified=True,
                        llm_api_type="corporate", connection_scope="work", llm_url="https://invalid.example")
        reply = "".join(e.text for e in service.generate(settings, "question", token=CancellationToken()))
        self.assertIn("Hub недоступны", reply)
        self.assertIn("direct reply", reply)
        self.assertNotIn("private address", reply)
        provider.generate.assert_called_once()
        token = CancellationToken()
        token.cancel()
        with self.assertRaises(GenerationCancelled):
            list(service.generate(settings, "question", token=token))
        provider.generate.assert_called_once()

    def test_hub_is_explicit_and_never_uses_an_external_http_origin(self):
        base = "http://127.0.0.1:38323"
        self.assertEqual(completion_url("hub", base), base + CHAT_PATH)
        self.assertEqual(completion_url("openai", base + CHAT_PATH), base + CHAT_PATH)
        for url in ("http://untrusted.invalid", base + "/v1", base + "/hub/v1/other/catalog"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                completion_url("hub", url)
        for kind in ("hub", "openai"):
            settings = {**config.normalize_settings({}), "llm_url": base + CHAT_PATH, "llm_api_type": kind}
            p = ChatProvider(settings)
            self.assertTrue(p.is_hub)
            self.assertIn("X-Hub-Client-Version", p.headers())
            self.assertEqual(p.wire_settings()["llm_api_type"], "openai")

    def test_empty_hub_assignment_does_not_fall_back_to_direct(self):
        settings = {**config.normalize_settings({}), "llm_api_type": "hub", "llm_url": "https://hub.invalid"}
        with patch("pysufler.providers.list_hub_models", return_value=[]) as hub, \
                patch("pysufler.providers.http_events") as send:
            report = CapabilityChecker().check(settings)
            self.assertEqual(report["models"], "FAIL")
            self.assertEqual(report["model_ids"], [])
            hub.assert_called_once()
            send.assert_not_called()

    def test_explicit_hub_profile_keeps_catalog_stream_constraint_after_selection(self):
        store = ProfileStore()
        identifier = store.create("Optional", "hub")
        store.update(identifier, {"llm_url": "https://hub.invalid"})
        store.record(identifier)["model_catalog"] = [{"id": "assigned", "kind": "chat", "stream": False}]
        store.update(identifier, {"llm_model": "assigned"})
        provider = ChatProvider(store.runtime_settings(config.DEFAULT_SETTINGS))
        with patch("pysufler.providers.http_events", return_value=[
            {"choices": [{"message": {"content": "OK"}}]}]) as post:
            list(provider.generate("synthetic", stream=True))
            self.assertFalse(post.call_args.args[2]["stream"])
            self.assertEqual(post.call_args.args[0], "https://hub.invalid" + CHAT_PATH)


class BridgeHttpTests(unittest.TestCase):
    """Drive the same QWebChannel actions that switch live models in the desktop app."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body, status=200, mime="application/json"):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                cls.requests.append((self.path, self.headers.get("Authorization"), None))
                if cls.catalog_code != 200:
                    self.reply({"detail": "private user text"}, cls.catalog_code)
                    return
                self.reply({"data": [{"id": "a"}, {"id": "b"}, {"id": "vec", "mode": "embedding"},
                                     {"id": "rank", "mode": "rerank"}, {"id": "answer", "mode": "chat"}]})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                name = payload["model"]
                cls.requests.append((self.path, self.headers.get("Authorization"), name))
                if name == "a":
                    self.reply({"detail": "Server Connection Error private user text"}, 500)
                elif name in ("401", "403", "400", "503"):
                    self.reply({"detail": "invalid model out of memory private user text"}, int(name))
                else:
                    self.reply(b'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
                               mime="text/event-stream")

        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.http.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join(2)

    def setUp(self):
        type(self).requests = []
        type(self).catalog_code = 200
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        legacy = config.normalize_settings({"llm_api_type": "openwebui", "llm_url": self.base, "llm_model": "a",
                                            "save_history": False, "system_audio_enabled": False})
        store = ProfileStore(self.root / "profiles.json").load(legacy)
        store.update(store.active_id, {"stream_answers": True}, api_key="fixture-value")
        self.bridge = WebBackend(settings=legacy, profiles=store, history=HistoryStore(self.root / "history"))
        self.addCleanup(self.bridge.close)
        for target in ("pysufler.providers.list_hub_models", "pysufler.providers.hub_headers"):
            guard = patch(target, side_effect=AssertionError("Direct profile used Hub"))
            self.addCleanup(guard.stop)
            self.addCleanup(guard.start().assert_not_called)

    def send(self, action, **data):
        return json.loads(self.bridge.dispatch(action, json.dumps(data)))["ok"]

    def wait(self, finished):
        deadline = time.monotonic() + 6
        while not finished() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.app.processEvents()
        self.assertTrue(finished(), self.bridge.state["status"])

    def ask(self, model):
        self.assertTrue(self.send("model:select", model=model))
        self.assertTrue(self.send("answer:request", question="synthetic"))
        self.wait(lambda: self.bridge.state["ai"]["state"] in ("completed", "error"))

    def refresh(self, check=False):
        self.assertTrue(self.send("connection:check" if check else "models:refresh"))
        self.wait(lambda: not self.bridge._checking)

    def test_direct_single_token_and_recovery_from_http_500(self):
        self.refresh()
        result = self.bridge.public_profiles()[0]
        self.assertEqual(result["models"], ["a", "b", "answer"])
        self.assertEqual(result["route"], "direct")
        self.assertEqual(len(result["catalog"]), 5)
        for model in ("vec", "rank"):
            self.assertFalse(self.send("model:select", model=model))
        self.assertEqual(len(self.requests), 1)
        self.ask("a")
        self.assertEqual(self.bridge.state["connection"]["state"], "online")
        self.assertIn("сервису выбранной модели", self.bridge.state["error"]["message"])
        self.assertEqual(self.bridge.public_profiles()[0]["modelError"], 500)
        self.assertNotIn("private user text", self.bridge.bootstrap())
        self.refresh()
        self.assertEqual(self.bridge.public_profiles()[0]["modelError"], 500)
        self.assertTrue(self.send("model:select", model="b"))
        self.assertEqual(self.bridge.state["question"], "synthetic")
        self.assertEqual([m for _, _, m in self.requests if m], ["a"])
        self.ask("b")
        self.assertEqual(self.bridge.state["answer"], "OK")
        self.assertIsNone(self.bridge.public_profiles()[0]["modelError"])
        self.assertEqual(self.bridge.public_profiles()[0]["catalog"][1]["kind"], "chat")
        self.assertTrue(all(auth == "Bearer fixture-value" for _, auth, _ in self.requests))
        self.assertEqual([m for _, _, m in self.requests if m], ["a", "b"])
        self.assertNotIn("fixture-value", self.bridge.bootstrap())
        saved = self.bridge.profiles.path.read_text("utf-8")
        self.assertNotIn("fixture-value", saved)
        self.assertNotIn("private user text", saved)
        restored = ProfileStore(self.bridge.profiles.path).load({})
        self.assertEqual(restored.runtime_settings({})["llm_model"], "b")
        self.assertEqual(restored.runtime_settings({})["openai_api_key"], "fixture-value")
        self.assertEqual(len(restored.record(restored.active_id)["model_catalog"]), 5)

    def test_catalog_failure_and_key_rejection_are_not_model_failures(self):
        for status, expected in ((500, "reachable"), (401, "auth"), (403, "auth")):
            with self.subTest(status=status):
                type(self).catalog_code = status
                self.refresh()
                self.assertEqual(self.bridge.state["connection"]["state"], expected)
                self.assertIn(str(status), self.bridge.state["error"]["message"])
                self.assertNotIn("private user text", self.bridge.bootstrap())
        type(self).catalog_code = 200
        self.refresh()
        self.assertEqual(self.bridge.state["connection"]["state"], "online")
        self.assertIsNone(self.bridge.state["error"])

    def test_unauthorized_and_model_forbidden_are_distinct(self):
        self.refresh()
        for model, message in (("403", "Нет прав"), ("400", "отклонил ID"), ("503", "не хватило памяти")):
            self.ask(model)
            self.assertEqual(self.bridge.state["connection"]["state"], "online")
            self.assertIn(message, self.bridge.state["error"]["message"])
            self.assertEqual(self.bridge.public_profiles()[0]["modelError"], int(model))
        self.ask("401")
        self.assertEqual(self.bridge.state["connection"]["state"], "auth")
        self.assertEqual(self.bridge.public_profiles()[0]["models"], [])
        self.assertIn("Авторизация", self.bridge.state["error"]["message"])

    def test_generation_failure_does_not_trigger_extra_tool_probes(self):
        self.refresh(check=True)
        profile = self.bridge.public_profiles()[0]
        self.assertEqual(profile["availability"], "online")
        self.assertEqual(profile["checks"]["generation"], "FAIL")
        self.assertEqual(profile["checks"]["tools"], "BLOCKED")
        self.assertEqual(profile["modelError"], 500)
        self.assertEqual([m for _, _, m in self.requests if m], ["a"])

    def test_connection_refused_does_not_appear_as_an_http_error(self):
        import requests
        with patch("pysufler.providers.requests.get", side_effect=requests.ConnectionError("private")):
            self.refresh()
        self.assertEqual(self.bridge.state["connection"]["state"], "offline")
        self.assertNotIn("private", self.bridge.state["error"]["message"])

    def test_local_warning_is_not_a_successful_provider_probe(self):
        active = self.bridge.profiles.active_id
        self.bridge.agent.preferences[active] = True
        self.bridge.profiles.record(active)["checks"] = {"tools": "PASS"}
        with patch.object(self.bridge.agent.service, "catalog", side_effect=RuntimeError("MCP offline")):
            self.assertTrue(self.send("answer:request", question="synthetic"))
            self.wait(lambda: self.bridge.state["ai"]["state"] == "completed")
        self.assertIn("не удалось подтвердить", self.bridge.state["answer"])
        self.assertEqual(self.bridge.state["connection"]["state"], "unknown")
        self.assertNotIn("generation", self.bridge.public_profiles()[0]["checks"])
        self.assertEqual(self.requests, [])

    def test_hub_unavailable_as_optional_tool_with_direct_provider(self):
        b = self.bridge
        b.agent.preferences[b.profiles.active_id] = True
        b.profiles.record(b.profiles.active_id)["checks"] = {"tools": "PASS"}
        b.profiles.record(b.profiles.active_id)["settings"]["llm_model"] = "b"
        b.session.settings["llm_model"] = b.settings["llm_model"] = "b"
        hub = {"kind": "hub", "enabled": True, "id": "optional", "tools": [{"enabled": True}]}
        store = Mock()
        store.snapshot.return_value = {"connections": [hub]}
        with patch.object(b.agent.service, "store", store), \
                patch.object(b.agent.service, "discover", side_effect=RuntimeError("private")):
            self.assertTrue(self.send("answer:request", question="synthetic"))
            self.wait(lambda: b.state["ai"]["state"] == "completed")
        self.assertIn("Hub недоступны", b.state["answer"])
        self.assertTrue(b.state["answer"].endswith("OK"))
        self.assertEqual(b.state["connection"]["state"], "online")
        self.assertEqual(self.requests, [("/api/chat/completions", "Bearer fixture-value", "b")])

    def test_initial_generation_error_without_prior_probe_marks_server_reachable(self):
        self.ask("a")
        self.assertEqual(self.bridge.state["connection"]["state"], "reachable")
        self.assertEqual(self.bridge.public_profiles()[0]["modelError"], 500)
        self.assertEqual(len(self.requests), 1)

    def test_replacing_credentials_invalidates_catalog_changing_model_does_not(self):
        self.refresh()
        store = self.bridge.profiles
        store.update(store.active_id, {"llm_model": "b"})
        self.assertIn("model_catalog", store.record(store.active_id))
        store.update(store.active_id, {}, api_key="new-fixture")
        record = store.record(store.active_id)
        for key in ("model_catalog", "model_ids", "availability", "checks", "model_error"):
            self.assertNotIn(key, record)

    def test_new_profile_can_be_saved_before_model_or_token(self):
        current = self.bridge.profiles.active_id
        self.assertTrue(self.send("profile:save", name="New", scope="personal",
                                  settings={"llm_api_type": "openai", "llm_url": self.base, "llm_model": ""}))
        row = self.bridge.public_profiles()[1]
        self.assertEqual(self.bridge.profiles.active_id, current)
        self.assertFalse(row["hasKey"])
        self.assertFalse(self.send("profile:activate", id=row["id"]))
        self.assertEqual(self.requests, [])
