import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import config_manager as config
from pysufler.profiles import ProfileStore, save_global_settings
from pysufler.providers import ProviderRegistry, completion_url
from pysufler.session import SessionController
from pysufler.answers import AnswerService
from pysufler.capabilities import CapabilityChecker
from pysufler.streaming import CancellationToken, GenerationCancelled, GenerationEvent


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.paths = patch.multiple(config, APP_DIR=self.root, DATA_DIR=self.root / "data",
                                    LOGS_DIR=self.root / "logs", CONFIG_PATH=self.root / "config.json",
                                    SECRET_PATH=self.root / "secrets.json")
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary.cleanup()

    def test_migration_preserves_legacy_files_and_dpapi_key(self):
        legacy = config.save_config({"openai_api_key": "synthetic-old-key", "llm_model": "test-model"})
        before = {p: p.read_bytes() for p in (config.CONFIG_PATH, config.SECRET_PATH)}
        store = ProfileStore().load(legacy, persist_migration=True)
        self.assertEqual(store.runtime_settings(legacy)["openai_api_key"], "synthetic-old-key")
        self.assertNotIn("synthetic-old-key", store.path.read_text(encoding="utf-8"))
        self.assertEqual(store.runtime_settings(legacy)["llm_model"], "test-model")
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
        again = ProfileStore().load({**legacy, "openai_api_key": "do-not-reimport"})
        self.assertEqual(len(again.list_profiles()), 1)
        self.assertEqual(again.runtime_settings(legacy)["openai_api_key"], "synthetic-old-key")

    def test_independent_credentials_crud_reload_and_active_profile(self):
        store = ProfileStore().load(config.normalize_settings({}))
        original = store.active_id
        work = store.create("Work", "corporate", "work")
        store.update(work, {"llm_url": "https://example.invalid/v1", "llm_model": "work-model"}, api_key="work-synthetic")
        store.record(work)["model_ids"] = ["work-model", "other-model"]
        store.update(work, {"llm_model": "other-model"})
        self.assertEqual(store.record(work)["model_ids"], ["work-model", "other-model"])
        duplicate = store.duplicate(work)
        store.update(duplicate, {}, name="Local experiment", scope="personal", api_key="other-synthetic")
        self.assertNotIn("model_ids", store.record(duplicate))
        store.activate(duplicate)
        store.persist()
        restored = ProfileStore().load({})
        self.assertEqual(restored.active_id, duplicate)
        self.assertEqual(restored.runtime_settings({}, work)["openai_api_key"], "work-synthetic")
        self.assertEqual(restored.runtime_settings({}, duplicate)["openai_api_key"], "other-synthetic")
        self.assertEqual(restored.runtime_settings({}, original)["openai_api_key"], "")
        restored.delete(duplicate)
        self.assertNotEqual(restored.active_id, duplicate)
        restored.persist()
        self.assertNotIn("work-synthetic", restored.path.read_text(encoding="utf-8"))

    def test_dpapi_failure_does_not_change_existing_profile(self):
        store = ProfileStore().load(config.normalize_settings({}), persist_migration=True)
        before = store.path.read_bytes()
        with patch.object(config, "_dpapi_protect", side_effect=OSError("test")):
            with self.assertRaises(OSError):
                store.update(store.active_id, {}, api_key="synthetic-secret")
        self.assertEqual(store.path.read_bytes(), before)
        self.assertEqual(store.runtime_settings({})["openai_api_key"], "")

    def test_draft_cancel_and_explicit_key_removal(self):
        store = ProfileStore().load(config.normalize_settings({}), persist_migration=True)
        original = store.path.read_bytes()
        draft = store.fork()
        draft.update(draft.active_id, {}, api_key="synthetic-key")
        draft.create("New", "ollama")
        self.assertEqual(store.path.read_bytes(), original)
        self.assertEqual(len(store.list_profiles()), 1)
        draft.update(draft.active_id, {}, api_key=None)
        self.assertEqual(draft.runtime_settings({})["openai_api_key"], "synthetic-key")
        draft.update(draft.active_id, {}, api_key="")
        self.assertEqual(draft.runtime_settings({})["openai_api_key"], "")

    def test_global_save_keeps_old_exe_connection_and_key(self):
        config.save_config({"openai_api_key": "legacy-key", "llm_url": "http://127.0.0.1:3000/api/chat/completions"})
        save_global_settings({"openai_api_key": "profile-key", "llm_url": "https://example.invalid/v1",
                              "save_history": False, "temperature": 1.0})
        loaded = config.load_config()
        self.assertEqual(loaded["openai_api_key"], "legacy-key")
        self.assertEqual(loaded["llm_url"], "http://127.0.0.1:3000/api/chat/completions")

    def test_corrupt_profile_file_is_not_overwritten(self):
        path = self.root / "profiles.json"
        path.write_text("invalid", encoding="utf-8")
        with self.assertRaises(OSError):
            ProfileStore().load({})
        self.assertEqual(path.read_text(encoding="utf-8"), "invalid")


class StreamingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entered = threading.Event()
        cls.release = threading.Event()
        cls.disconnected = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({"data": [{"id": "qwen3.5:9b"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.startswith("/wait"):
                    cls.entered.set()
                    cls.release.wait(5)
                native = self.path.startswith("/native")
                streamed = payload.get("stream")
                if not streamed:
                    message = {"content": "ordinary"}
                    if payload.get("tools"):
                        message = {"content": "", "tool_calls": [{"id": "test-call", "function": {
                            "name": "pysufler_echo", "arguments": '{"value":"ok"}'}}]}
                    body = json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        cls.disconnected.set()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson" if native else "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if self.path.startswith("/stall"):
                    cls.entered.set()
                    cls.release.wait(5)
                if native:
                    messages = [{"message": {"content": "Hello "}, "done": False},
                                {"message": {"content": "world"}, "done": True}]
                    if "tools" in self.path:
                        messages = [{"message": {"content": "", "tool_calls": [{"function": {
                            "name": "echo", "arguments": {"value": "ok"}}}]}, "done": True}]
                    body = "".join(json.dumps(p) + "\n" for p in messages)
                elif self.path.startswith("/tools"):
                    messages = [
                        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call1", "function": {"name": "echo"}}]}}]},
                        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '{"value":'}}]}}]},
                        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"ok"}'}}]}, "finish_reason": "tool_calls"}]},
                    ]
                    body = "".join("data: " + json.dumps(p) + "\n\n" for p in messages) + "data: [DONE]\n\n"
                elif self.path.startswith("/truncated"):
                    body = 'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                elif self.path.startswith("/malformed"):
                    body = "data: not-json-private-body\n\n"
                else:
                    messages = [{"choices": [{"delta": {"content": "Hello "}}]},
                                {"choices": [{"delta": {"content": "world"}, "finish_reason": "stop"}]}]
                    body = ": heartbeat\n\n" + "".join("data: " + json.dumps(p) + "\n\n" for p in messages) + "data: [DONE]\n\n"
                try:
                    # Split across TCP writes to exercise incremental decoding.
                    data = body.encode("utf-8")
                    for i in range(0, len(data), 7):
                        self.wfile.write(data[i:i+7])
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    cls.disconnected.set()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.release.set()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(1)

    def provider(self, prefix="/sse", native=False):
        settings = config.normalize_settings({"llm_api_type": "ollama" if native else "openai",
                                              "llm_url": self.base + prefix + ("" if native else "/v1"),
                                              "llm_model": "qwen3.5:9b", "stream_answers": True, "llm_timeout": 5})
        return ProviderRegistry().create(settings)

    def test_sse_and_ndjson_and_nonstream(self):
        for native in (False, True):
            with self.subTest(native=native):
                events = list(self.provider("/native" if native else "/sse", native).generate("synthetic"))
                self.assertEqual("".join(e.text for e in events), "Hello world")
                self.assertEqual(events[-1].kind, "completed")
        events = list(self.provider().generate("synthetic", stream=False))
        self.assertEqual(events[0].text, "ordinary")
        for kind in ("corporate", "rustingstrata"):
            settings = {**self.provider().settings, "llm_api_type": kind}
            events = list(ProviderRegistry().create(settings).generate("synthetic"))
            self.assertEqual("".join(e.text for e in events), "Hello world")

    def test_fragmented_tool_call_is_normalized_not_executed(self):
        events = list(self.provider("/tools").generate("synthetic", tools=[{"type": "function"}]))
        call = events[-1].tools[0]
        self.assertEqual((call.id, call.name, call.arguments), ("call1", "echo", {"value": "ok"}))
        native_events = list(self.provider("/native-tools", native=True).generate("synthetic"))
        self.assertEqual(native_events[-1].tools[0].arguments, {"value": "ok"})

    def test_truncated_or_malformed_stream_is_an_error(self):
        for route in ("/truncated", "/malformed"):
            with self.subTest(route=route), self.assertRaises(RuntimeError) as caught:
                list(self.provider(route).generate("synthetic"))
            self.assertNotIn("private-body", str(caught.exception))

    def test_cancellation_during_headers_and_body_closes_worker(self):
        for route in ("/wait", "/stall"):
            with self.subTest(route=route):
                self.entered.clear()
                self.release.clear()
                token = CancellationToken()
                outcome = []
                def work():
                    try:
                        list(self.provider(route).generate("synthetic", token=token))
                    except GenerationCancelled:
                        outcome.append("cancelled")
                worker = threading.Thread(target=work)
                worker.start()
                self.assertTrue(self.entered.wait(3))
                started = time.monotonic()
                token.cancel()
                worker.join(2)
                self.release.set()
                self.assertFalse(worker.is_alive())
                self.assertEqual(outcome, ["cancelled"])
                self.assertLess(time.monotonic() - started, 2)

    def test_base_urls_and_invalid_urls(self):
        self.assertEqual(completion_url("corporate", "https://example.invalid/proxy/v1"),
                         "https://example.invalid/proxy/v1/chat/completions")
        self.assertEqual(completion_url("rustingstrata", self.base), self.base + "/v1/chat/completions")
        self.assertEqual(completion_url("ollama", self.base + "/proxy/api"), self.base + "/proxy/api/chat")
        self.assertEqual(completion_url("openwebui", self.base + "/api"), self.base + "/api/chat/completions")
        for url in ("file:///tmp/test", "http://user:secret@example.invalid", "https://example.invalid?key=secret"):
            with self.assertRaises(RuntimeError):
                completion_url("openai", url)

    def test_capability_probe_checks_chat_stream_and_real_tool_shape(self):
        report = CapabilityChecker().check(self.provider().settings)
        for field in ("server", "authorization", "models", "generation", "streaming", "tools"):
            self.assertEqual(report[field], "PASS", field)

    def test_protocol_error_is_visible_and_not_misclassified_as_cancellation(self):
        events = Mock()
        settings = self.provider("/malformed").settings
        session = SessionController(settings, on_status=Mock(), on_transcript=Mock(), on_answer=Mock(),
                                    on_generation=events, answers=AnswerService())
        try:
            session.request_answer("synthetic")
            self.assertTrue(session.wait_for_idle(3))
            self.assertTrue(any(call.args[2] == "error" for call in events.call_args_list))
            self.assertFalse(session.is_generating)
            self.assertEqual(len(session.history), 0)
        finally:
            session.close()


class StreamingSessionTest(unittest.TestCase):
    def test_profile_switch_cancels_stream_and_discards_context(self):
        first_chunk, cancelled = threading.Event(), threading.Event()
        class Answers:
            def reset(self):
                pass
            def generate(self, settings, question, history, *, token):
                yield GenerationEvent("text", "partial")
                first_chunk.set()
                token.event.wait(3)
                cancelled.set()
                token.check()
        events, completed = Mock(), Mock()
        session = SessionController(config.normalize_settings({}), on_status=Mock(), on_transcript=Mock(),
                                    on_answer=completed, on_generation=events, answers=Answers())
        session.history.add_exchange("old question", "old answer")
        with patch("pysufler.session.save_history_entry") as save:
            session.request_answer("synthetic")
            self.assertTrue(first_chunk.wait(1))
            old_generation, old_serial = session.generation, session.answer_serial
            session.configure({**session.settings, "active_profile_id": "new-profile"})
            self.assertTrue(session.wait_for_idle())
            self.assertTrue(cancelled.is_set())
            self.assertFalse(session.answer_is_current(old_generation, old_serial))
            self.assertEqual(len(session.history), 0)
            completed.assert_not_called()
            save.assert_not_called()
        session.close()


if __name__ == "__main__":
    unittest.main()
