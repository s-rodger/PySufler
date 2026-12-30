"""Service boundaries, transport compatibility and stale-result isolation."""

import io
import json
import threading
import unittest
import wave
from unittest.mock import Mock, patch

import numpy as np
import requests

from config_manager import normalize_settings
from pysufler.answers import AnswerService
from pysufler.audio import AudioCapture
from pysufler.providers import ProviderRegistry
from pysufler.session import SessionController
from pysufler.transcription import TranscriptionService


def response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode("utf-8")
    return result


class ProviderTest(unittest.TestCase):
    def test_existing_protocols_keep_payload_and_parser(self):
        for kind, path, result in (
            ("openai", "/v1/chat/completions", {"choices": [{"message": {"content": "ok"}}]}),
            ("openwebui", "/api/chat/completions", {"choices": [{"message": {"content": "ok"}}]}),
            ("ollama", "/api/chat", {"message": {"content": "ok"}}),
            ("ollama_generate", "/api/generate", {"response": "ok"}),
        ):
            with self.subTest(kind=kind):
                settings = normalize_settings({"llm_api_type": kind, "llm_url": "http://127.0.0.1" + path,
                                               "llm_model": "qwen3.5:9b"})
                transport = Mock()
                transport.post.return_value = response(result)
                provider = ProviderRegistry(transport).create(settings)
                self.assertEqual(provider.complete("new", [{"role": "user", "content": "old"}]), "ok")
                payload = transport.post.call_args.kwargs["json"]
                self.assertEqual(payload["model"], "qwen3.5:9b")
                if kind == "ollama_generate":
                    self.assertIn("old", payload["prompt"])
                else:
                    self.assertEqual(payload["messages"][-2]["content"], "old")
                    self.assertEqual(payload["messages"][-1]["content"], "new")
                if kind == "openwebui":
                    self.assertNotIn("chat_id", payload)
                self.assertFalse(provider.capabilities.streaming)
                self.assertFalse(provider.capabilities.tools)

    def test_models_routes_with_reverse_proxy_prefix(self):
        for kind, path, expected, models in (
            ("openai", "/proxy/v1/chat/completions", "/proxy/v1/models", {"data": [{"id": "qwen3.5:9b"}]}),
            ("openwebui", "/proxy/api/chat/completions", "/proxy/api/models", {"data": [{"id": "qwen3.5:9b"}]}),
            ("ollama", "/proxy/api/chat", "/proxy/api/tags", {"models": [{"name": "qwen3.5:9b"}]}),
            ("ollama_generate", "/api/generate", "/api/tags", {"models": [{"name": "qwen3.5:9b"}]}),
        ):
            with self.subTest(kind=kind):
                settings = normalize_settings({"llm_api_type": kind, "llm_url": "http://127.0.0.1" + path,
                                               "llm_model": "qwen3.5:9b"})
                transport = Mock()
                transport.get.return_value = response(models)
                provider = ProviderRegistry(transport).create(settings)
                self.assertEqual(provider.models_url(), "http://127.0.0.1" + expected)
                self.assertTrue(provider.check_ready())

    def test_unknown_provider_has_no_fallback(self):
        transport = Mock()
        with self.assertRaises(RuntimeError):
            ProviderRegistry(transport).create({"llm_api_type": "unknown"})
        transport.get.assert_not_called()
        transport.post.assert_not_called()

    def test_registry_accepts_explicit_adapter(self):
        registry = ProviderRegistry()
        factory = Mock(return_value="adapter")
        registry.register("experimental", factory)
        self.assertEqual(registry.create({"llm_api_type": "experimental"}), "adapter")

    def test_errors_do_not_expose_server_body_key_or_url(self):
        settings = normalize_settings({"openai_api_key": "synthetic-private-key"})
        for status in (401, 403, 404, 500):
            transport = Mock()
            transport.post.return_value = response({"error": "private conversation"}, status)
            with self.assertRaises(RuntimeError) as caught:
                ProviderRegistry(transport).create(settings).complete("private conversation")
            self.assertIn(str(status), str(caught.exception))
            self.assertNotIn("private conversation", str(caught.exception))
            self.assertNotIn("synthetic-private-key", str(caught.exception))

    def test_answer_service_revalidates_changed_connection(self):
        registry = Mock()
        first, second = Mock(), Mock()
        first.complete.return_value, second.complete.return_value = "a", "b"
        registry.create.side_effect = [first, second]
        service = AnswerService(registry)
        settings = normalize_settings({})
        self.assertEqual(service.answer(settings, "q"), "a")
        self.assertEqual(service.answer(settings, "q"), "a")
        self.assertEqual(service.answer({**settings, "connection_scope": "work"}, "q"), "b")
        first.check_ready.assert_called_once()
        second.check_ready.assert_called_once()


class TranscriptionTest(unittest.TestCase):
    def test_multipart_wav_and_complete_text(self):
        transport = Mock()
        text = "long synthetic question " * 100
        transport.post.return_value = response({"text": text})
        service = TranscriptionService(transport)
        settings = normalize_settings({})
        raw, extracted = service.transcribe_with_raw(settings, np.zeros((1600, 1), dtype=np.int16))
        self.assertEqual(extracted, text.strip())
        self.assertEqual(json.loads(raw)["text"], text)
        args = transport.post.call_args.kwargs
        self.assertEqual(args["data"]["language"], "ru")
        wav = args["files"]["file"][1]
        with wave.open(io.BytesIO(wav.getvalue()), "rb") as reader:
            self.assertEqual(reader.getframerate(), 16000)
            self.assertEqual(reader.getnframes(), 1600)

    def test_error_does_not_repeat_transcript(self):
        transport = Mock()
        transport.post.return_value = response({"error": "private speech"}, 500)
        with self.assertRaises(RuntimeError) as caught:
            TranscriptionService(transport).transcribe(normalize_settings({}), np.zeros((10, 1), dtype=np.int16))
        self.assertNotIn("private speech", str(caught.exception))


class AudioCaptureTest(unittest.TestCase):
    def test_only_selected_sources_are_opened_and_closed(self):
        for system, mix, expected_mic in ((False, False, True), (True, False, False), (True, True, True)):
            with self.subTest(system=system, mix=mix):
                audio = AudioCapture()
                settings = normalize_settings({"system_audio_enabled": system, "mix_mic_and_system_audio": mix})
                def system_start():
                    audio.system_stream = Mock()
                    audio.system_pa = Mock()
                with patch("pysufler.audio.sd.InputStream") as mic, patch.object(
                    audio, "start_system_audio", side_effect=system_start
                ) as sys_start:
                    audio.start(settings, threading.Event())
                    self.assertEqual(mic.called, expected_mic)
                    self.assertEqual(sys_start.called, system)
                    self.assertTrue(audio.running)
                    audio.close()
                    self.assertFalse(audio.running)
                    self.assertIsNone(audio.stream)
                    self.assertIsNone(audio.system_stream)
                    self.assertIsNone(audio.system_pa)

    def test_system_only_failure_never_enables_mic(self):
        audio = AudioCapture()
        settings = normalize_settings({"system_audio_enabled": True, "mix_mic_and_system_audio": False})
        with patch("pysufler.audio.sd.InputStream") as mic, patch.object(
            audio, "start_system_audio", side_effect=RuntimeError("unavailable")
        ):
            with self.assertRaises(RuntimeError):
                audio.start(settings, threading.Event())
            mic.assert_not_called()
            self.assertFalse(audio.running)

    def test_running_reader_prevents_native_resource_destruction(self):
        audio = AudioCapture()
        audio._system_reader_thread = Mock()
        audio._system_reader_thread.is_alive.return_value = True
        audio.system_stream, audio.system_pa = Mock(), Mock()
        with self.assertRaises(RuntimeError):
            audio.close()
        audio.system_stream.close.assert_not_called()
        audio.system_pa.terminate.assert_not_called()


class FakeAudio:
    mix_frames = staticmethod(AudioCapture.mix_frames)

    def __init__(self):
        self.running = False
        self.frames = []

    def start(self, settings, stop_event):
        self.running = True
        self.stop_event = stop_event
        self.frames = [np.zeros((16, 1), dtype=np.int16)]
        return "listening"

    def close(self):
        self.running = False

    def take_frames(self, final=False):
        frames, self.frames = self.frames, []
        return frames, []


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.audio, self.stt, self.answers = FakeAudio(), Mock(), Mock()
        self.status, self.transcripts, self.results = Mock(), Mock(), Mock()
        self.settings = normalize_settings({"live_transcription": False})
        self.session = SessionController(
            self.settings, audio=self.audio, transcription=self.stt, answers=self.answers,
            on_status=self.status, on_transcript=self.transcripts, on_answer=self.results,
        )
        self.saves = patch("pysufler.session.save_history_entry").start()

    def tearDown(self):
        self.session.close()
        self.session.wait_for_idle()
        patch.stopall()

    def test_final_stt_replaces_preview_without_llm_call(self):
        self.stt.transcribe.return_value = "full final question"
        self.session.start_recording(self.settings)
        self.session.stop_recording()
        self.assertTrue(self.session.wait_for_idle())
        self.transcripts.assert_called_once_with(self.session.generation, "full final question", True)
        self.saves.assert_called_once_with(self.settings, "transcript.txt", "full final question")
        self.answers.answer.assert_not_called()

    def test_stt_failure_allows_another_recording(self):
        self.stt.transcribe.side_effect = RuntimeError("synthetic failure")
        for _ in range(3):
            self.session.start_recording(self.settings)
            self.session.stop_recording()
            self.assertTrue(self.session.wait_for_idle())
            self.assertFalse(self.audio.running)
        self.assertEqual(self.stt.transcribe.call_count, 3)
        self.transcripts.assert_not_called()
        self.saves.assert_not_called()

    def test_old_stt_result_cannot_overwrite_new_recording(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(3)
            return "stale private result"
        self.stt.transcribe.side_effect = delayed
        self.session.start_recording(self.settings)
        self.session.stop_recording()
        self.assertTrue(entered.wait(1))
        self.session.start_recording(self.settings)
        release.set()
        self.assertTrue(self.session.wait_for_idle())
        self.transcripts.assert_not_called()
        self.saves.assert_not_called()

    def test_connection_switch_discards_old_answer_and_history(self):
        entered, release = threading.Event(), threading.Event()
        self.session.history.add_exchange("personal q", "personal a")
        def delayed(*args):
            entered.set()
            release.wait(3)
            return "old answer"
        self.answers.answer.side_effect = delayed
        self.session.request_answer("old question")
        self.assertTrue(entered.wait(1))
        self.session.configure({**self.settings, "connection_scope": "work"})
        release.set()
        self.assertTrue(self.session.wait_for_idle())
        self.results.assert_not_called()
        self.saves.assert_not_called()
        self.assertEqual(len(self.session.history), 0)
        self.assertEqual(self.session.settings["connection_scope"], "work")

    def test_answer_only_on_request_and_duplicate_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(3)
            return "synthetic answer"
        self.answers.answer.side_effect = delayed
        self.assertTrue(self.session.request_answer("question"))
        self.assertTrue(entered.wait(1))
        self.assertFalse(self.session.request_answer("duplicate"))
        release.set()
        self.assertTrue(self.session.wait_for_idle())
        self.results.assert_called_once_with(self.session.generation, "synthetic answer")
        self.assertEqual(len(self.session.history), 1)

    def test_clear_does_not_stop_audio(self):
        self.session.start_recording(self.settings)
        event = self.audio.stop_event
        self.session.clear()
        self.assertTrue(self.audio.running)
        self.assertFalse(event.is_set())

    def test_live_and_final_use_complete_audio_but_only_final_is_saved(self):
        self.settings["live_transcription"] = True
        self.stt.transcribe.return_value = "final text"
        self.session.start_recording(self.settings)
        self.session.stop_recording()
        self.assertTrue(self.session.wait_for_idle())
        self.saves.assert_called_once_with(self.settings, "transcript.txt", "final text")

    def test_live_preview_then_final_replacement(self):
        preview = threading.Event()
        original_callback = self.session.on_transcript
        def received(generation, text, final):
            original_callback(generation, text, final)
            if not final:
                preview.set()
        self.session.on_transcript = received
        self.stt.transcribe_with_raw.return_value = ('{"text":"live words"}', "live words")
        self.stt.transcribe.return_value = "complete final words"
        settings = {**self.settings, "live_transcription": True, "live_chunk_seconds": 1}
        self.session.start_recording(settings)
        self.assertTrue(preview.wait(3))
        self.audio.frames = [np.zeros((16, 1), dtype=np.int16)]
        self.session.stop_recording()
        self.assertTrue(self.session.wait_for_idle())
        self.assertEqual(self.transcripts.call_args_list[0].args[1:], ("live words", False))
        self.assertEqual(self.transcripts.call_args_list[-1].args[1:], ("complete final words", True))
        self.saves.assert_called_once_with(settings, "transcript.txt", "complete final words")


if __name__ == "__main__":
    unittest.main()
