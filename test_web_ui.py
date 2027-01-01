"""Tests of the actual native bridge; no real user config or services touched."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
import config_manager as config
from pysufler.history import HistoryStore
from pysufler.profiles import ProfileStore
from pysufler.web_backend import WebBackend
from pysufler.audio import AudioCapture


class WebBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = config.normalize_settings({"system_audio_enabled": False, "save_history": False})
        self.store = ProfileStore(self.root / "profiles.json").load(self.settings)
        self.history = HistoryStore(self.root / "history")
        self.bridge = WebBackend(settings=self.settings, profiles=self.store, history=self.history)
        self.saves = patch("pysufler.web_backend.save_global_settings")
        self.saves.start()

    def tearDown(self):
        self.bridge.close()
        self.saves.stop()
        self.tmp.cleanup()

    def send(self, action, **data):
        return json.loads(self.bridge.dispatch(action, json.dumps(data)))["ok"]

    def test_credentials_and_url_tokens_never_in_snapshot(self):
        self.store.update(self.store.active_id, {}, api_key="synthetic-secret-not-for-js")
        self.store.record(self.store.active_id)["settings"]["llm_url"] = "https://user:private@example.invalid/v1?token=hidden"
        value = self.bridge.bootstrap()
        for forbidden in ("synthetic-secret", "api_key_dpapi", "private", "hidden"):
            self.assertNotIn(forbidden, value)
        self.assertTrue(json.loads(value)["profiles"][0]["hasKey"])

    def test_nested_secret_and_unknown_actions_rejected(self):
        self.assertFalse(self.send("profile:save", settings={"api_key": "never"}))
        self.assertFalse(self.send("run:anything", command="no"))
        self.assertNotIn("never", self.bridge.bootstrap())

    def test_dictionary_preview_only_emits_the_transient_editor_patch(self):
        events = []
        self.bridge.changed.connect(lambda value: events.append(json.loads(value)))
        self.assertTrue(self.send("stt:dictionaryPreview", request="preview-1",
                                  text="Релиз прод готов.", rules="прод = PROD | релиз"))
        self.assertEqual(events, [{"patch": {"sttDictionary": {
            "request": "preview-1", "raw": "Релиз прод готов.", "corrected": "Релиз PROD готов.", "conflicts": []
        }}}])
        self.assertNotIn("sttDictionary", self.bridge.snapshot())

    def test_voice_modes_reference_existing_profiles_and_respect_scope(self):
        self.assertTrue(self.send("speech:voiceModes", active="brief", voices={"brief": "windows"}))
        self.assertEqual(self.bridge.snapshot()["speech"]["modes"]["active"], "brief")
        self.assertFalse(self.send("speech:voiceModes", active="owner", voices={"owner": "windows"}))
        self.assertFalse(self.send("speech:voiceModes", active="natural", voices={"natural": "missing"}))
        other = self.store.create("Other", "ollama", "work")
        self.store.update(other, {"llm_model": "fixture"})
        self.assertTrue(self.send("profile:activate", id=other))
        self.assertEqual(self.bridge.snapshot()["speech"]["modes"], {"active": "custom", "voices": {}})

    def test_mic_sys_flags_independent_and_no_sources_rejected(self):
        for mic, sys in ((True, False), (False, True), (True, True), (False, False)):
            self.assertTrue(self.send("settings:save", mic_enabled=mic, system_audio_enabled=sys))
            self.assertEqual(self.bridge.settings["mic_enabled"], mic)
            self.assertEqual(self.bridge.settings["system_audio_enabled"], sys)
        with self.assertRaises(RuntimeError):
            AudioCapture(lambda text: None).start(self.bridge.settings, __import__('threading').Event())

    def test_switch_clears_text_and_context(self):
        other = self.store.create("Other", "ollama", "work")
        self.bridge.state.update(question="private question", answer="private answer")
        self.bridge.session.history.add_exchange("private", "reply")
        self.store.update(other, {"llm_model": "fixture"})
        self.assertTrue(self.send("profile:activate", id=other))
        self.assertEqual(self.bridge.state["question"], "")
        self.assertEqual(self.bridge.session.history.get_messages(), [])
        self.assertEqual(self.bridge.snapshot()["history"], [])

    def test_manual_question_not_overwritten_by_stt(self):
        self.send("question:set", text="edited")
        self.bridge._transcript(self.bridge.session.generation, "new transcript", False)
        self.assertEqual(self.bridge.state["question"], "edited")
        self.assertTrue(self.send("question:transcript"))
        self.assertEqual(self.bridge.state["question"], "new transcript")

    def test_long_text_no_elision_and_clipboard(self):
        text = "Long synthetic question " * 1000
        self.send("question:set", text=text)
        self.assertEqual(json.loads(self.bridge.bootstrap())["question"], text)
        with patch("pysufler.web_backend.QApplication.clipboard") as clipboard:
            self.assertTrue(self.send("clipboard:copy", field="question"))
            clipboard.return_value.setText.assert_called_once_with(text)

    def test_stale_transcription_is_ignored(self):
        self.bridge._transcript(self.bridge.session.generation - 1, "stale", False)
        self.assertEqual(self.bridge.state["transcript"], "")

    def test_memory_requires_consent_and_profile_switch_rejects_stale_response(self):
        from pysufler.streaming import CancellationToken
        self.assertTrue(self.send("answer:source",mode="memory"))
        self.assertFalse(self.send("answer:request",question="Учебный вопрос"))
        with patch.object(self.bridge.library,"assistant_memory") as start:
            self.assertTrue(self.send("answer:request",question="Учебный вопрос",confirmed=True))
            start.assert_called_once_with("memory","Учебный вопрос", details=False, local_only=False, lookup="", project="")
        self.bridge.library.job = "assistantMemory"
        token = self.bridge.library.token = CancellationToken()
        ticket = self.bridge.library._ticket
        self.assertTrue(self.send("answer:cancel"))
        self.assertTrue(token.event.is_set())
        other = self.store.create("Другой профиль","openai")
        self.store.update(other, {"llm_model": "fixture"})
        self.assertTrue(self.send("profile:activate",id=other))
        stale = {"assistant":{"text":"Не показывать","sources":[],"status":"ready"}}
        self.bridge.library._receive(ticket,stale)
        self.assertEqual(self.bridge.state["answer"],"")
        self.assertFalse(self.bridge.state["memoryAuto"])

    def test_voice_question_opens_only_microphone_and_does_not_send_answer(self):
        with patch.object(self.bridge,"_require_stt"), patch.object(self.bridge.session,"start_recording") as start, patch.object(
                self.bridge,"_request_answer") as generate:
            self.assertTrue(self.send("record:voiceQuestion"))
            runtime = start.call_args.args[0]
            self.assertTrue(runtime["mic_enabled"])
            self.assertFalse(runtime["system_audio_enabled"])
            self.assertEqual(runtime["stt_processing_mode"],"final")
            self.bridge._transcript(self.bridge.session.generation,"Синтетический вопрос",True)
            self.assertEqual(self.bridge.state["question"],"Синтетический вопрос")
            generate.assert_not_called()

    def test_completed_memory_result_updates_the_assistant_snapshot(self):
        events = []
        self.bridge.changed.connect(lambda value: events.append(json.loads(value)))
        self.bridge.library.job = "assistantMemory"
        ticket = self.bridge.library._ticket
        self.bridge.library._receive(ticket, {"assistant":{"text":"Готово", "sources":[], "status":"ready"}})
        snapshot = events[-1]["state"]
        self.assertEqual(snapshot["answer"], "Готово")
        self.assertEqual(snapshot["memoryAnswer"]["status"],"ready")
        self.assertFalse(snapshot["generating"])

    def test_preferences_validated(self):
        self.assertFalse(self.send("ui:update", theme="external"))
        self.assertTrue(self.send("ui:update", split=500))
        self.assertEqual(self.bridge.ui["split"], 70)
        self.assertFalse(self.send("ui:update", topmost="false"))

    def test_device_and_boolean_settings_validated(self):
        self.assertFalse(self.send("settings:save", system_audio_enabled="false"))
        self.assertFalse(self.send("settings:save", input_device=-1))
        self.assertFalse(self.send("settings:save", live_chunk_seconds=0))

    def test_profile_changes_invalidate_pending_probe(self):
        serial = self.bridge._job
        self.assertTrue(self.send("profile:duplicate", id=self.store.active_id))
        self.assertGreater(self.bridge._job, serial)
        # A stale result must not touch the new draft, even if its profile was deleted.
        self.bridge._task_result(serial, "check", {})

    def test_cancel_resets_busy_connection(self):
        self.bridge.state["connection"]["state"] = "busy"
        self.bridge.session.cancel_answer()
        self.app.processEvents()
        self.assertEqual(self.bridge.state["connection"]["state"], "unknown")

    def test_lightweight_probe_does_not_run_generation(self):
        with patch.object(self.bridge,"_background") as check:
            self.assertTrue(self.send("connection:probe"))
            check.assert_called_once_with("models",None)

    def test_reading_preferences_clamped(self):
        self.assertTrue(self.send("ui:update",answerFont=100,questionFont=1,compactQuestionCollapsed=True))
        self.assertEqual(self.bridge.ui["answerFont"],28)
        self.assertEqual(self.bridge.ui["questionFont"],14)

    def test_history_metadata_and_scoped_single_deletion(self):
        settings={**self.bridge.settings,"save_history":True,"_history_question":"Full question","_generation_seconds":2.5}
        self.history.append(settings,"suggestions.txt","Full answer")
        entry=self.history.list(self.store.active_id)[0]
        self.assertEqual(entry["question"],"Full question")
        self.assertEqual(entry["seconds"],2.5)
        other=self.store.create("Other","openai")
        self.history.delete(other,entry["id"])
        self.assertEqual(len(self.history.list(self.store.active_id)),1)
        self.assertTrue(self.send("history:delete",id=entry["id"]))
        self.assertEqual(self.history.list(self.store.active_id),[])

    def test_code_clipboard_only_from_active_answer(self):
        self.bridge.state["answer"]='```python\nprint(1)\n```'
        with patch("pysufler.web_backend.QApplication.clipboard") as clipboard:
            self.assertTrue(self.send("clipboard:code",text="print(1)\n"))
            clipboard.return_value.setText.assert_called_once_with("print(1)\n")
            self.assertFalse(self.send("clipboard:code",text="foreign content"))

    def test_stt_probe_results_are_separate_from_question(self):
        self.bridge._stt_serial=5
        self.bridge._stt_result(4,{"state":"ready","message":"stale","seconds":1})
        self.assertNotEqual(self.bridge.state["stt"]["message"],"stale")
        self.bridge._stt_result(5,{"state":"ready","message":"Synthetic recognized","seconds":1.2})
        self.assertEqual(self.bridge.state["question"],"")
        self.assertEqual(self.bridge.state["stt"]["seconds"],1.2)

    def test_whisper_timeout_has_actionable_safe_message(self):
        import requests
        from pysufler.transcription import TranscriptionService
        from unittest.mock import Mock
        import numpy as np
        transport=Mock();transport.post.side_effect=requests.Timeout("private server detail")
        with self.assertRaisesRegex(RuntimeError,"таймаут") as result:
            TranscriptionService(transport).transcribe(self.settings,np.zeros((1600,1),dtype=np.int16))
        self.assertNotIn("private",str(result.exception))

    def test_stt_probe_reports_unloaded_model_without_saving_text(self):
        import time
        service=self.bridge.session.transcription
        with patch.object(service,"diagnostic_health",return_value={"reachable":True,"loaded":False}), patch.object(service,"transcribe",side_effect=RuntimeError("Whisper: таймаут")):
            self.assertTrue(self.send("stt:check"))
            deadline=time.monotonic()+2
            while time.monotonic()<deadline and self.bridge.state["stt"]["state"]!="error":
                self.app.processEvents();time.sleep(.01)
            self.assertEqual(self.bridge.state["stt"]["state"],"error")
            self.assertIn("не загружена",self.bridge.state["stt"]["message"])
            self.assertEqual(self.bridge.state["question"],"")
            self.assertFalse(self.history.root.exists())

    def test_diagnostics_never_logs_conversation_content(self):
        from pysufler.diagnostics import diagnostic_event
        with patch.object(config, "LOGS_DIR", self.root / "logs"):
            diagnostic_event(False, "whisper_live_chunk", text="secret conversation")
            self.assertFalse(config.LOGS_DIR.exists())
            diagnostic_event(True, "whisper_live_chunk", text="secret conversation", api_key="secret key", raw_bytes=12)
            text = (config.LOGS_DIR / "web-technical.log").read_text(encoding="utf-8")
            self.assertNotIn("secret", text)
            self.assertIn('"raw_bytes": 12', text)

    def test_only_local_page_navigation(self):
        from PySide6.QtCore import QUrl
        from pysufler.web_view import LocalPage, FRONTEND
        self.assertFalse(LocalPage.acceptNavigationRequest(None, QUrl("https://example.invalid"), None, True))
        self.assertTrue(LocalPage.acceptNavigationRequest(None, QUrl.fromLocalFile(str(FRONTEND / "index.html")), None, True))

    def test_opt_in_history_scoped_and_explicit_clear(self):
        settings = {"active_profile_id": self.store.active_id, "save_history": False}
        self.assertFalse(self.history.append(settings, "transcript.txt", "not stored"))
        self.assertFalse(self.history.root.exists())
        settings["save_history"] = True
        self.history.append(settings, "transcript.txt", "synthetic stored")
        second = self.store.create("Other", "openai")
        self.assertEqual(self.history.list(second), [])
        legacy = self.root / "transcript.txt"
        legacy.write_text("legacy", encoding="utf-8")
        self.history.clear(self.store.active_id)
        self.assertEqual(self.history.list(self.store.active_id), [])
        self.assertTrue(legacy.exists())

    def test_history_path_escape_rejected(self):
        with self.assertRaises(OSError):
            self.history.path("../other")


if __name__ == "__main__":
    unittest.main()
