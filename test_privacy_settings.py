import json
import os
import tempfile
import unittest
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import config_manager
import meeting_helper
import meeting_helper_modern_gui
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import QCoreApplication, QEvent


class _FakeMicStream:
    def __init__(self, *args, **kwargs):
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        pass


class _FakeSystemStream:
    def stop_stream(self):
        pass

    def close(self):
        pass


class _FakePyAudio:
    def terminate(self):
        pass


class PrivacySettingsTest(unittest.TestCase):
    def test_profile_editor_save_and_cancel_keep_legacy_credentials(self):
        from pysufler.profiles import ProfileStore
        legacy = config_manager.save_config({"openai_api_key": "legacy-synthetic"})
        store = ProfileStore().load(legacy, persist_migration=True)
        with patch.object(meeting_helper_modern_gui.SettingsDialog, "_fill_audio_devices"):
            dialog = meeting_helper_modern_gui.SettingsDialog(legacy, profile_store=store)
        dialog.new_profile()
        dialog.profile_name.setText("Synthetic profile")
        dialog.api_key.setText("profile-synthetic")
        dialog.llm_url.setText("http://127.0.0.1:8000/v1")
        dialog.llm_model.clear()
        dialog.llm_model.addItem("profile-specific-model")
        self.assertEqual(dialog.target_model_badge.toolTip(), "profile-specific-model")
        dialog.accept()
        restored = ProfileStore().load(legacy)
        self.assertEqual(len(restored.list_profiles()), 2)
        self.assertEqual(restored.runtime_settings(legacy)["openai_api_key"], "profile-synthetic")
        self.assertEqual(config_manager.load_config()["openai_api_key"], "legacy-synthetic")
        before = restored.path.read_bytes()
        with patch.object(meeting_helper_modern_gui.SettingsDialog, "_fill_audio_devices"):
            cancelled = meeting_helper_modern_gui.SettingsDialog(restored.runtime_settings(legacy), profile_store=restored)
        cancelled.copy_profile()
        cancelled.reject()
        self.assertEqual(restored.path.read_bytes(), before)

    def test_real_ui_profile_switch_cancels_generation(self):
        from pysufler.streaming import GenerationEvent
        started = threading.Event()
        class Answers:
            def reset(self):
                pass
            def generate(self, settings, question, history, *, token):
                yield GenerationEvent("text", "synthetic partial")
                started.set()
                token.event.wait(3)
                token.check()
        config_manager.save_config({"live_transcription": False})
        window = meeting_helper_modern_gui.ModernMeetingHelperGui()
        window.session.answers = Answers()
        other = window.profile_store.create("Other", "ollama")
        window.profile_store.persist()
        window._refresh_profile_bar()
        window.question_box.setPlainText("synthetic question")
        window.request_answer()
        self.assertTrue(started.wait(1))
        self.app.processEvents()
        self.assertIn("synthetic partial", window.answer_box.toPlainText())
        window.profile_combo.setCurrentIndex(window.profile_combo.findData(other))
        self.assertTrue(window.session.wait_for_idle())
        self.app.processEvents()
        self.assertEqual(window.settings["active_profile_id"], other)
        self.assertEqual(window.answer_box.toPlainText(), "")
        self.assertEqual(window.question_box.toPlainText(), "")
        self.assertFalse(window.session.is_generating)
        self.assertFalse(window.stop_ai_btn.isEnabled())
        window.close()

    def test_connection_check_does_not_block_settings_ui(self):
        import pysufler.profile_ui as profile_ui
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(3)
            return {"generation": "PASS", "streaming": "PASS", "tools": "UNSUPPORTED"}
        settings = config_manager.normalize_settings({})
        with patch.object(meeting_helper_modern_gui.SettingsDialog, "_fill_audio_devices"):
            dialog = meeting_helper_modern_gui.SettingsDialog(settings)
        with patch.object(profile_ui.CapabilityChecker, "check", side_effect=delayed):
            before = time.monotonic()
            dialog.check_connection()
            self.assertLess(time.monotonic() - before, 0.3)
            self.assertTrue(entered.wait(1))
            self.assertTrue(dialog.isEnabled())
            self.assertTrue(dialog.connection_summary.text())
            release.set()
        dialog.reject()

    def test_connection_change_clears_displayed_context(self):
        from unittest.mock import Mock
        config_manager.save_config({"live_transcription": False})
        window = meeting_helper_modern_gui.ModernMeetingHelperGui()
        window.question_box.setPlainText("previous connection question")
        window.answer_box.setPlainText("previous connection answer")
        window.session.history.add_exchange("previous q", "previous a")
        dialog = Mock()
        dialog.exec.return_value = meeting_helper_modern_gui.QDialog.Accepted
        dialog.settings_result = {**window.settings, "connection_scope": "work"}
        with patch.object(meeting_helper_modern_gui, "SettingsDialog", return_value=dialog):
            window.open_settings()
        self.assertEqual(window.question_box.toPlainText(), "")
        self.assertEqual(window.answer_box.toPlainText(), "")
        self.assertEqual(len(window.session.history), 0)
        window.close()

    def test_ui_events_are_window_scoped_and_stale_results_are_ignored(self):
        config_manager.save_config({"live_transcription": False})
        first = meeting_helper_modern_gui.ModernMeetingHelperGui()
        second = meeting_helper_modern_gui.ModernMeetingHelperGui()
        try:
            generation = first.session.generation
            first.bridge.transcript_event.emit(generation, "synthetic preview", False)
            self.app.processEvents()
            self.assertEqual(first.question_box.toPlainText(), "synthetic preview")
            self.assertEqual(second.question_box.toPlainText(), "")
            first.clear_fields()
            first.bridge.transcript_event.emit(generation, "stale result", True)
            first.bridge.answer_event.emit(generation, "stale answer")
            self.app.processEvents()
            self.assertEqual(first.question_box.toPlainText(), "")
            self.assertEqual(first.answer_box.toPlainText(), "")
        finally:
            first.close()
            second.close()

    def test_settings_keep_connection_scope_and_extension_settings(self):
        settings = config_manager.normalize_settings({
            "connection_scope": "work", "extension_setting": {"enabled": True},
        })
        with patch.object(meeting_helper_modern_gui.SettingsDialog, "_fill_audio_devices"):
            dialog = meeting_helper_modern_gui.SettingsDialog(settings)
        try:
            collected = dialog._collect()
            self.assertEqual(collected["connection_scope"], "work")
            self.assertEqual(collected["extension_setting"], {"enabled": True})
        finally:
            dialog.close()

    def test_wasapi_reader_finishes_before_stream_close(self):
        config_manager.save_config({"live_transcription": False})
        window = meeting_helper_modern_gui.ModernMeetingHelperGui()
        entered = threading.Event()
        stopped = threading.Event()

        class Stream:
            def get_read_available(self):
                return 1024

            def read(self, count, exception_on_overflow=False):
                entered.set()
                time.sleep(0.05)
                return np.zeros(count, dtype=np.int16).tobytes()

            def stop_stream(self):
                if window.audio._system_reader_thread is not None:
                    raise AssertionError("reader must be joined first")
                stopped.set()

            def close(self):
                if not stopped.is_set():
                    raise AssertionError("stop must precede close")

        window.audio.system_stream = Stream()
        window.audio.system_pa = _FakePyAudio()
        window.audio.stop_event = threading.Event()
        reader = threading.Thread(target=window.audio._system_audio_reader, args=(
            1, 16000, window.audio.system_stream, window.audio.stop_event
        ))
        window.audio._system_reader_thread = reader
        reader.start()
        self.assertTrue(entered.wait(1))
        window._close_audio_streams()
        self.assertFalse(reader.is_alive())
        self.assertTrue(stopped.is_set())
        self.assertIsNone(window.audio.system_stream)
        self.assertIsNone(window.audio.system_pa)
        window.close()

    def test_openwebui_standalone_chat_id(self):
        settings = config_manager.normalize_settings({"llm_api_type": "openwebui"})
        for chat_id in ("", "meeting-helper"):
            settings["openwebui_chat_id"] = chat_id
            self.assertNotIn("chat_id", meeting_helper.build_llm_request(settings, "test"))
        settings["openwebui_chat_id"] = "existing-chat-id"
        self.assertEqual(meeting_helper.build_llm_request(settings, "test")["chat_id"], "existing-chat-id")

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.path_patches = (
            patch.object(config_manager, "APP_DIR", root),
            patch.object(config_manager, "DATA_DIR", root / "data"),
            patch.object(config_manager, "LOGS_DIR", root / "logs"),
            patch.object(config_manager, "CONFIG_PATH", root / "config.json"),
            patch.object(config_manager, "SECRET_PATH", root / "secrets.json"),
        )
        for item in self.path_patches:
            item.start()

    def tearDown(self):
        # close() only hides QWidget; dispose native objects on Qt's UI thread,
        # before Python cyclic GC or the temporary config is torn down.
        for widget in self.app.topLevelWidgets():
            if isinstance(widget, QWidget):
                widget.close()
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        for item in reversed(self.path_patches):
            item.stop()
        self.temp_dir.cleanup()

    def test_saved_audio_settings_have_priority(self):
        config_manager.save_config({
            "system_audio_enabled": False,
            "mix_mic_and_system_audio": False,
        })
        loaded = config_manager.load_config()
        self.assertFalse(loaded["system_audio_enabled"])
        self.assertFalse(loaded["mix_mic_and_system_audio"])

    def test_audio_source_combinations(self):
        mic = np.full((20, 1), 1000, dtype=np.int16)
        system = np.full((20, 1), 3000, dtype=np.int16)

        mic_only = SimpleNamespace(settings={
            "system_audio_enabled": False,
            "mix_mic_and_system_audio": False,
        })
        result = meeting_helper_modern_gui.ModernMeetingHelperGui._mix_frames(
            mic_only, [mic], [system]
        )
        self.assertAlmostEqual(float(result.mean()), 1000, delta=2)

        system_only = SimpleNamespace(settings={
            "system_audio_enabled": True,
            "mix_mic_and_system_audio": False,
        })
        result = meeting_helper_modern_gui.ModernMeetingHelperGui._mix_frames(
            system_only, [mic], [system]
        )
        self.assertAlmostEqual(float(result.mean()), 3000, delta=2)

        mixed = SimpleNamespace(settings={
            "system_audio_enabled": True,
            "mix_mic_and_system_audio": True,
        })
        result = meeting_helper_modern_gui.ModernMeetingHelperGui._mix_frames(
            mixed, [mic], [system]
        )
        self.assertAlmostEqual(float(result.mean()), 2000, delta=2)

    def test_recording_respects_system_audio_toggle(self):
        for system_enabled in (False, True):
            with self.subTest(system_enabled=system_enabled):
                config_manager.save_config({
                    "system_audio_enabled": system_enabled,
                    "mix_mic_and_system_audio": True,
                    "live_transcription": False,
                })
                window = meeting_helper_modern_gui.ModernMeetingHelperGui()

                def start_fake_system():
                    window.audio.system_stream = _FakeSystemStream()
                    window.audio.system_pa = _FakePyAudio()

                with patch.object(meeting_helper_modern_gui.sd, "InputStream", _FakeMicStream), patch.object(
                    window.audio, "start_system_audio", side_effect=start_fake_system
                ) as system_start:
                    window._generation_controls(True)
                    window.start_recording()
                    self.assertFalse(window.stop_ai_btn.isEnabled())
                    self.assertTrue(window.answer_btn.isEnabled())
                    self.assertTrue(window.is_recording)
                    self.assertEqual(system_start.called, system_enabled)
                    window.stop_recording()
                    self.assertFalse(window.is_recording)
                window.close()

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI test")
    def test_api_key_is_migrated_to_dpapi_storage(self):
        key = "synthetic-test-key"
        config_manager.ensure_app_dirs()
        config_manager.CONFIG_PATH.write_text(
            json.dumps({**config_manager.DEFAULT_SETTINGS, "openai_api_key": key}),
            encoding="utf-8",
        )

        loaded = config_manager.load_config()

        public_config = json.loads(config_manager.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(loaded["openai_api_key"], key)
        self.assertEqual(public_config["openai_api_key"], "")
        self.assertTrue(config_manager.SECRET_PATH.exists())
        self.assertNotIn(key, config_manager.SECRET_PATH.read_text(encoding="utf-8"))

    def test_dpapi_failure_never_writes_plaintext_key(self):
        original = '{"llm_model": "existing"}'
        config_manager.CONFIG_PATH.write_text(original, encoding="utf-8")

        with patch.object(config_manager.os, "name", "nt"), patch.object(
            config_manager, "_save_protected_api_key", return_value=False
        ):
            with self.assertRaises(OSError):
                config_manager.save_config({"openai_api_key": "secret-value"})

        self.assertEqual(config_manager.CONFIG_PATH.read_text(encoding="utf-8"), original)

    def test_saved_api_key_is_not_rendered_in_settings(self):
        settings = config_manager.normalize_settings({"openai_api_key": "synthetic-test-key"})
        with patch.object(meeting_helper_modern_gui.SettingsDialog, "_fill_audio_devices"):
            dialog = meeting_helper_modern_gui.SettingsDialog(settings)
        self.assertEqual(dialog.api_key.text(), "")
        self.assertIn("Защищённый ключ сохранён", dialog.api_key.placeholderText())
        dialog.close()

    def test_history_is_opt_in(self):
        target = Path(self.temp_dir.name) / "history.txt"
        with patch.object(meeting_helper, "data_path", return_value=target):
            self.assertFalse(meeting_helper.save_history_entry({}, "history.txt", "private text"))
            self.assertFalse(target.exists())
            self.assertTrue(meeting_helper.save_history_entry(
                {"save_history": True}, "history.txt", "private text"
            ))
            self.assertIn("private text", target.read_text(encoding="utf-8"))

    def test_diagnostic_log_never_contains_conversation_content(self):
        target = Path(self.temp_dir.name) / "diagnostics.log"
        with patch.object(meeting_helper_modern_gui, "DIAGNOSTIC_LOG", target):
            meeting_helper_modern_gui.log_whisper_diagnostic(
                False, "disabled", transcript="secret conversation"
            )
            self.assertFalse(target.exists())
            meeting_helper_modern_gui.log_whisper_diagnostic(
                True,
                "whisper_live_chunk",
                transcript="secret conversation",
                raw_bytes=42,
                extracted_chars=12,
            )
        content = target.read_text(encoding="utf-8")
        self.assertIn("raw_bytes=42", content)
        self.assertNotIn("secret conversation", content)

    def test_local_history_is_deleted_only_by_explicit_action(self):
        config_manager.ensure_app_dirs()
        for path in config_manager.local_history_paths():
            path.write_text("synthetic data", encoding="utf-8")
        self.assertEqual(config_manager.delete_local_history(), 3)
        self.assertTrue(all(not path.exists() for path in config_manager.local_history_paths()))


if __name__ == "__main__":
    unittest.main()
