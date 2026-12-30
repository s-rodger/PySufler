"""STT scope isolation, bounded capture, cancellation and readiness contracts."""

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import requests

import config_manager as config
from pysufler.audio import AudioCapture
from pysufler.session import SessionController
from pysufler.stt_corrections import review
from pysufler.stt_profiles import SttProfileStore, normalize_stt_settings, review_question
from pysufler.streaming import CancellationToken, GenerationCancelled
from pysufler.transcription import STTBusyError, TranscriptionService, merge_segment_text


class TechnicalSpeechTest(unittest.TestCase):
    def test_postgresql_alias_requires_the_configured_context(self):
        rules = "постриск юэль = PostgreSQL | обновите"
        source = "Перезапустите Docker и обновите постриск юэль."
        self.assertEqual(review(source, rules), ("Перезапустите Docker и обновите PostgreSQL.", ()))
        self.assertEqual(review("Слышно постриск юэль.", rules), ("Слышно постриск юэль.", ()))

    def test_conflicting_contexts_leave_original_word_for_review(self):
        rules = "куб = Kubernetes | кластер\nкуб = Docker | контейнер"
        source = "Проверьте куб, кластер и контейнер."
        self.assertEqual(review(source, rules), (source, ("куб",)))
        self.assertEqual(review("Проверьте куб и кластер.", rules), ("Проверьте Kubernetes и кластер.", ()))

    def test_hybrid_dialogue_corrects_live_only(self):
        source = "Как обновить постриск юэль?"
        expected = "Как обновить PostgreSQL?"
        settings = {
            "stt_api_type": "whisper", "stt_live_local": True,
            "stt_corrections": "постриск юэль = PostgreSQL | обновить",
        }
        self.assertEqual(review_question(settings, source), (source, ()))
        self.assertEqual(review_question(settings, source, preview=True), (expected, ()))


def response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    return result


class BusyRetryTest(unittest.TestCase):
    settings = {"whisper_url": "http://localhost/stt"}
    audio = np.zeros((160, 1), dtype=np.int16)

    def setUp(self):
        self.transport = Mock()
        self.service = TranscriptionService(self.transport)
        self.busy = response({}, 503)
        self.busy.headers["Retry-After"] = "0"

    def test_retry_uses_same_wav_and_reports_wait(self):
        retry = Mock()
        self.transport.post.side_effect = [self.busy, response({"text": "готово"})]
        self.assertEqual(self.service.transcribe(self.settings, self.audio, on_retry=retry), "готово")
        retry.assert_called_once_with(0, 1, 2)
        first, second = self.transport.post.call_args_list
        self.assertEqual(first.kwargs["files"], second.kwargs["files"])

    def test_busy_retries_are_bounded(self):
        self.transport.post.return_value = self.busy
        with self.assertRaises(STTBusyError):
            self.service.transcribe(self.settings, self.audio)
        self.assertEqual(self.transport.post.call_count, 3)

    def test_long_retry_after_is_not_replayed_early(self):
        self.busy.headers["Retry-After"] = "60"
        self.transport.post.return_value = self.busy
        with self.assertRaises(STTBusyError):
            self.service.transcribe(self.settings, self.audio)
        self.transport.post.assert_called_once()

    def test_cancel_during_retry_wait(self):
        token = CancellationToken()
        self.busy.headers["Retry-After"] = "15"
        self.transport.post.return_value = self.busy
        with self.assertRaises(GenerationCancelled):
            self.service.transcribe(self.settings, self.audio, token=token,
                                    on_retry=lambda *args: token.cancel())
        self.transport.post.assert_called_once()

    def test_http_date_and_invalid_header(self):
        with patch("pysufler.transcription.time.time", return_value=0):
            self.assertEqual(self.service._retry_delay("Thu, 01 Jan 1970 00:00:05 GMT", 0), 5)
        self.assertEqual(self.service._retry_delay("invalid", 1), 2)


class SttProfileTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.paths = patch.object(config, "DATA_DIR", self.root)
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temporary.cleanup()

    def test_migration_path_preserves_legacy_secrets_and_ai_settings(self):
        legacy = config.normalize_settings({"active_profile_id": "work-ai", "connection_scope": "work",
                                            "openai_api_key": "synthetic", "live_transcription": False})
        before = dict(legacy)
        store = SttProfileStore().load(legacy, persist_migration=True)
        self.assertEqual(store.path, self.root / "stt_profiles.json")
        self.assertEqual(store.active_for_ai("work-ai"), store.active_id)
        self.assertEqual(store.record(store.active_id)["scope"], "work")
        runtime = store.runtime_settings(legacy)
        for key in ("openai_api_key", "llm_url", "llm_model", "connection_scope", "active_profile_id"):
            self.assertEqual(runtime[key], legacy[key])
        self.assertEqual(legacy, before)
        self.assertEqual(runtime["stt_processing_mode"], "final")
        self.assertNotIn("openai_api_key", store.path.read_text())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["stt_profiles.json"])

    def test_unbound_ai_never_falls_back_and_scope_is_enforced(self):
        store = SttProfileStore().load({"active_profile_id": "personal-ai"})
        with self.assertRaises(ValueError):
            store.runtime_settings({"active_profile_id": "work-ai", "connection_scope": "work"})
        with self.assertRaises(ValueError):
            store.bind_ai_profile("work-ai", store.active_id, scope="work")
        work = store.create("Work", {"whisper_url": "http://work.invalid/stt"}, scope="work")
        store.bind_ai_profile("work-ai", work, scope="work")
        self.assertEqual(store.runtime_settings({"active_profile_id": "work-ai", "connection_scope": "work"})["whisper_url"], "http://work.invalid/stt")
        with self.assertRaises(ValueError):
            store.runtime_settings({"active_profile_id": "personal-ai"}, work)
        store.delete(work)
        self.assertIsNone(store.active_for_ai("work-ai"))
        with self.assertRaises(ValueError):
            store.runtime_settings({"active_profile_id": "work-ai", "connection_scope": "work"})

    def test_crud_fork_reload_and_no_implicit_activation(self):
        store = SttProfileStore().load({}, persist_migration=True)
        original = store.path.read_bytes()
        draft = store.fork()
        new = draft.create("New", {"stt_model": "test", "stt_vad": True, "stt_buffer_seconds": 10})
        draft.update(new, {"language": "auto", "live_transcription": False})
        self.assertEqual(draft.active_id, store.active_id)
        self.assertEqual(store.path.read_bytes(), original)
        duplicate = draft.duplicate(new)
        draft.activate(duplicate)
        draft.bind_ai_profile("test-ai", duplicate)
        draft.persist()
        restored = SttProfileStore().load({})
        self.assertEqual(restored.active_id, duplicate)
        self.assertEqual(restored.active_for_ai("test-ai"), duplicate)
        self.assertEqual(restored.record(duplicate)["settings"]["stt_processing_mode"], "final")
        self.assertEqual(restored.list_profiles()[-1]["scope"], "personal")

    def test_invalid_settings_and_corrupt_file_preserved(self):
        for settings in ({"stt_buffer_seconds": 9}, {"stt_timeout": float("inf")},
                         {"stt_processing_mode": "unknown"}, {"stt_vad": "false"}, {"whisper_url": "file:///x"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                normalize_stt_settings(settings)
        path = self.root / "stt_profiles.json"
        path.write_text("invalid")
        with self.assertRaises(OSError):
            SttProfileStore().load({}, persist_migration=True)
        self.assertEqual(path.read_text(), "invalid")


class SttCaptureTest(unittest.TestCase):
    def test_live_bounded_and_final_reads_all_audio_independent_of_live_cursor(self):
        capture = AudioCapture()
        capture.settings = {"chunk_seconds": 1}
        source = np.arange(16000 * 5 + 133, dtype=np.int16).reshape(-1, 1)
        try:
            for start in range(0, len(source), 1000):
                capture.audio_callback(source[start:start + 1000], 0, None, None)
            self.assertEqual(capture.frames, [])
            self.assertEqual(capture.full_frames, [])
            first, _ = capture.take_frames()
            self.assertLessEqual(len(first[0]), 16000)
            chunks = capture.final_chunks(capture.settings)
            self.assertIsNone(capture._mic_buffer)
            recovered = []
            try:
                for index, chunk in enumerate(chunks):
                    self.assertLessEqual(len(chunk), 16000)
                    recovered.append(chunk[0 if index == 0 else chunks.overlap:])
            finally:
                chunks.close()
            expected = AudioCapture.mix_frames(capture.settings, [source], [])
            np.testing.assert_array_equal(np.concatenate(recovered), expected)
        finally:
            capture.discard_audio()

    def test_buffer_caps_recording_loudly_without_files_and_releases_memory(self):
        status = Mock()
        capture = AudioCapture(status)
        capture.settings = {"stt_buffer_seconds": 10}
        with patch("tempfile.TemporaryFile", side_effect=AssertionError("audio must stay in RAM")):
            capture.audio_callback(np.zeros((16000 * 21, 1), dtype=np.int16), 0, None, None)
        self.assertTrue(capture.limit_reached)
        self.assertTrue(capture.stop_event.is_set())
        status.assert_called_once()
        self.assertIn("Продолжение не записано", status.call_args.args[0])
        chunks = capture.final_chunks({"chunk_seconds": 120, "stt_buffer_seconds": 10})
        buffer = chunks.mic
        self.assertEqual(len(next(chunks)), 160000)
        chunks.close()
        self.assertEqual(buffer.data.nbytes, 0)

    def test_session_limit_stops_native_stream_off_callback_and_finalizes(self):
        settings = config.normalize_settings({"live_transcription": False, "stt_buffer_seconds": 10})
        status, transcript, stt = Mock(), Mock(), Mock()
        stt.transcribe.return_value = "synthetic"
        session = SessionController(settings, transcription=stt, answers=Mock(), on_status=status,
                                    on_transcript=transcript, on_answer=Mock(), history_writer=Mock())
        try:
            with patch("pysufler.audio.sd.InputStream") as stream:
                session.start_recording(settings)
                caller = threading.current_thread()
                stopped = []
                stream.return_value.stop.side_effect = lambda: stopped.append(threading.current_thread())
                session.audio.audio_callback(np.zeros((160000, 1), dtype=np.int16), 0, None, None)
                self.assertTrue(session.wait_for_idle(3))
                self.assertFalse(session.audio.running)
                self.assertTrue(stopped)
                self.assertIsNot(stopped[0], caller)
                transcript.assert_called_once_with(session.generation, "synthetic", True)
                self.assertIn("продолжение не записано", status.call_args.args[1])
        finally:
            session.close()

    def test_final_session_processes_every_chunk_and_only_saves_complete_result(self):
        capture = AudioCapture()
        capture.settings = {"chunk_seconds": 1}
        capture.audio_callback(np.zeros((40000, 1), dtype=np.int16), 0, None, None)
        stt = Mock()
        stt.transcribe.side_effect = ["first boundary", "boundary middle tail", "tail last"]
        callback, writer = Mock(), Mock()
        session = SessionController(capture.settings, audio=capture, transcription=stt, answers=Mock(),
                                    on_status=Mock(), on_transcript=callback, on_answer=Mock(), history_writer=writer)
        session.stop_recording()
        self.assertTrue(session.wait_for_idle())
        self.assertEqual(stt.transcribe.call_count, 3)
        callback.assert_called_once_with(0, "first boundary middle tail last", True)
        writer.assert_called_once()
        session.close()

    def test_error_does_not_save_partial_or_report_complete(self):
        status, transcript, writer, stt = Mock(), Mock(), Mock(), Mock()
        stt.transcribe.side_effect = ["first", RuntimeError("failure")]
        session = SessionController({}, audio=Mock(), transcription=stt, answers=Mock(), on_status=status,
                                    on_transcript=transcript, on_answer=Mock(), history_writer=writer)
        session._final_chunks_worker(0, {}, iter((np.zeros((1, 1)), np.zeros((1, 1)))))
        writer.assert_not_called()
        transcript.assert_not_called()
        self.assertIn("Ошибка", status.call_args.args[1])
        session.close()

    def test_segment_merge_keeps_interior_repetition(self):
        self.assertEqual(merge_segment_text("one two three", "one two"), "one two three one two")

    def test_simultaneous_mic_sys_limit_notifies_once(self):
        status, limit = Mock(), Mock()
        capture = AudioCapture(status)
        capture.on_limit = limit
        barrier = threading.Barrier(3)
        def reached():
            barrier.wait()
            capture._buffer_full()
        workers = [threading.Thread(target=reached) for _ in range(2)]
        for worker in workers:
            worker.start()
        barrier.wait()
        for worker in workers:
            worker.join(1)
            self.assertFalse(worker.is_alive())
        status.assert_called_once()
        limit.assert_called_once()

    def test_manual_stop_racing_limit_closes_and_finalizes_once(self):
        entered, release = threading.Event(), threading.Event()
        capture = AudioCapture()
        capture.audio_callback(np.zeros((10, 1), dtype=np.int16), 0, None, None)
        original_close = capture.close
        def close():
            entered.set()
            release.wait(2)
            original_close()
        stt, transcript = Mock(), Mock()
        stt.transcribe.return_value = "synthetic"
        session = SessionController({}, audio=capture, transcription=stt, answers=Mock(), on_status=Mock(),
                                    on_transcript=transcript, on_answer=Mock(), history_writer=Mock())
        try:
            with patch.object(capture, "close", side_effect=close) as closing, patch.object(
                capture, "final_chunks", wraps=capture.final_chunks
            ) as finalizing:
                manual = threading.Thread(target=session.stop_recording)
                manual.start()
                self.assertTrue(entered.wait(1))
                session._stop_at_limit(session.generation)
                release.set()
                manual.join(2)
                self.assertFalse(manual.is_alive())
                self.assertTrue(session.wait_for_idle(2))
                closing.assert_called_once()
                finalizing.assert_called_once()
                transcript.assert_called_once()
        finally:
            release.set()
            session.close()


class SttTransportTest(unittest.TestCase):
    def test_settings_payload_and_health_distinct_from_inference(self):
        transport = Mock()
        transport.get.return_value = response({"loaded": True})
        transport.post.return_value = response({"text": "synthetic"})
        service = TranscriptionService(transport)
        settings = {"whisper_url": "http://localhost/stt", "stt_model": "custom", "language": "auto", "stt_vad": False}
        self.assertEqual(service.diagnostic_health(settings)["state"], "health_ok")
        self.assertIsNone(service.diagnostic_health(settings)["inference_ready"])
        result = service.diagnostic_inference(settings, np.zeros((10, 1), dtype=np.int16))
        self.assertEqual(result["state"], "inference_ready")
        self.assertNotIn("text", result)
        self.assertEqual(transport.post.call_args.kwargs["data"], {"model": "custom", "vad_filter": "false"})
        transport.post.side_effect = requests.ReadTimeout()
        self.assertEqual(service.diagnostic_inference(settings, np.zeros((10, 1), dtype=np.int16))["state"], "inference_error")
        for body, code, expected in (({"loaded": False}, 200, "cold"), ({"ready": False}, 200, "not_ready"), ({}, 503, "not_ready")):
            transport.get.return_value = response(body, code)
            self.assertEqual(service.diagnostic_health(settings)["state"], expected)

    def test_cancel_before_request_sends_nothing(self):
        transport, token = Mock(), CancellationToken()
        token.cancel()
        with self.assertRaises(GenerationCancelled):
            TranscriptionService(transport).transcribe({}, np.zeros((10, 1)), token=token)
        transport.post.assert_not_called()

    def test_cancel_active_http_without_waiting_for_read_timeout(self):
        entered, release = threading.Event(), threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                entered.set()
                release.wait(5)
                self.close_connection = True

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        token, errors = CancellationToken(), []
        settings = {"whisper_url": f"http://127.0.0.1:{server.server_port}/stt", "stt_timeout": 30}
        def request():
            try:
                TranscriptionService().transcribe(settings, np.zeros((10, 1), dtype=np.int16), token=token)
            except Exception as exc:
                errors.append(type(exc))
        worker = threading.Thread(target=request, daemon=True)
        try:
            worker.start()
            self.assertTrue(entered.wait(3))
            started = time.monotonic()
            token.cancel()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(errors, [GenerationCancelled])
        finally:
            token.cancel()
            release.set()
            server.shutdown()
            server.server_close()
            worker.join(2)
            serving.join(2)

    def test_session_cancel_passes_optional_token_and_suppresses_result(self):
        entered = threading.Event()
        class Stt:
            def transcribe(self, settings, audio, token=None):
                entered.set()
                token.event.wait(3)
                token.check()
        callback, writer = Mock(), Mock()
        session = SessionController({}, audio=Mock(), transcription=Stt(), answers=Mock(), on_status=Mock(),
                                    on_transcript=callback, on_answer=Mock(), history_writer=writer)
        session._spawn(session._final_worker, 0, {}, np.zeros((10, 1)))
        self.assertTrue(entered.wait(1))
        session.cancel_transcription()
        self.assertTrue(session.wait_for_idle(1))
        callback.assert_not_called()
        writer.assert_not_called()
        session.close()


if __name__ == "__main__":
    unittest.main()
