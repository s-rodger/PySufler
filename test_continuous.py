"""Synthetic PCM only. No sound device, network, history or user profile needed."""

import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from pysufler.audio import _AudioBuffer, _FinalChunks, _window, SAMPLE_RATE as RATE, AudioWindow
from pysufler.continuous import ContinuousTranscript
from pysufler.session import SessionController
from pysufler.transcription import STTBusyError


def pcm(length, value=2000):
    return np.full((length, 1), value, dtype=np.int16)


class RingTest(unittest.TestCase):
    def test_dialogue_speech_boundary_preserves_repeated_first_word(self):
        progress = ContinuousTranscript()
        window = AudioWindow(1600, True, False, {"mic": pcm(1600)}, {"mic": (0., .1)}, pause=True)
        progress.update(window, {"mic": "Какой срок?"})
        self.assertTrue(progress.ended_at_pause)
        frames = np.arange(2400, dtype=np.int16).reshape(-1, 1)
        following = AudioWindow(3200, True, False, {"mic": frames}, {"mic": (.05, .2)}, start=800)
        following.skip_committed_overlap(progress.committed)
        np.testing.assert_array_equal(following.tracks["mic"], frames[800:])
        np.testing.assert_allclose(following.spans["mic"], (.1, .2))
        text, sources, _ = progress.update(following, {"mic": "Срок переносится."}, speech_boundary=True)
        self.assertEqual(text, "Какой срок? Срок переносится.")
        self.assertEqual(sources["mic"], text)

    def test_early_probe_does_not_cut_a_word_and_keeps_preroll(self):
        buf = _AudioBuffer(10, rolling=True, origin=time.monotonic())
        settings = {"_stt_early_pause": True}
        buf.append(pcm(RATE * 4 // 5))
        window = _window(buf, None, settings, 0, 0)
        self.assertTrue(window.probe)
        window.settle(0)
        self.assertFalse(window.pause)
        buf.append(pcm(RATE // 2, 0))
        window = _window(buf, None, settings, 0, 0)
        window.settle(0)
        self.assertTrue(window.probe and window.pause and window.complete)
        np.testing.assert_array_equal(window.tracks["mic"][:RATE * 4 // 5], pcm(RATE * 4 // 5))
        self.assertGreater(window.end, RATE)

    def test_many_wraps_preserve_absolute_time_and_stable_storage(self):
        buf = _AudioBuffer(1, rolling=True, origin=1.5)
        data = np.arange(73 * RATE + 203, dtype=np.int16).reshape(-1, 1)
        storage = buf.data
        for start in range(0, len(data), 1477):
            self.assertFalse(buf.append(data[start:start+1477]))
            self.assertIs(buf.data, storage)
            self.assertEqual(buf.first, max(0, buf.samples - RATE))
            np.testing.assert_array_equal(buf.read(buf.first, RATE), data[buf.first:buf.samples])
        self.assertEqual(buf.span(RATE * 72, RATE * 73), (73.5, 74.5))
        self.assertEqual(buf.read(0, 100).size, 0)
        self.assertEqual(buf.lost_before, buf.first)

    def test_oversized_callback_retains_last_samples(self):
        buf = _AudioBuffer(1, rolling=True)
        data = np.arange(RATE * 5 + 327).reshape(-1, 1).astype(np.int16)
        buf.append(data)
        np.testing.assert_array_equal(buf.read(0, len(data)), data[-RATE:])
        self.assertEqual(buf.lost_before, len(data) - RATE)
        buf.close()
        self.assertEqual(buf.data.nbytes, 0)

    def test_silent_wasapi_gap_does_not_count_as_overrun(self):
        buf = _AudioBuffer(10, rolling=True, origin=0)
        buf.append(pcm(RATE), end_time=1)
        buf.append(pcm(RATE, 1010), end_time=36001)
        self.assertEqual(buf.samples, 36001 * RATE)
        self.assertEqual(buf.lost_before, RATE)
        self.assertEqual(buf.data.nbytes, RATE * 20)
        self.assertFalse(buf.read(buf.samples - 2*RATE, RATE).any())
        self.assertTrue((buf.read(buf.samples - RATE, RATE) == 1010).all())

    def test_catch_up_after_wrap_including_final_tail(self):
        buf = _AudioBuffer(10, rolling=True, origin=time.monotonic())
        data = np.arange(RATE * 62 + 151, dtype=np.int16).reshape(-1, 1)
        seen = 0
        pieces = []
        for pos in range(0, len(data), RATE * 3):
            buf.append(data[pos:pos + 3*RATE])
            while (window := _window(buf, None, {}, seen, seen)) and window.complete:
                self.assertFalse(window.lost)
                pieces.append(window.tracks['mic'][seen-window.end:])
                seen = window.end
        while window := _window(buf, None, {}, seen, seen, final=True):
            pieces.append(window.tracks['mic'][seen-window.end:])
            seen = window.end
        np.testing.assert_array_equal(np.concatenate(pieces), data)

    def test_direct_iteration_skips_evicted_windows_and_timestamps_retained_audio(self):
        sys = _AudioBuffer(10, rolling=True, origin=1)
        sys.append(pcm(RATE), end_time=36002)
        chunks = _FinalChunks(None, sys, {"system_audio_enabled": True, "chunk_seconds": 6})
        self.addCleanup(chunks.close)
        first = next(chunks)
        self.assertEqual(chunks.spans, {"sys": (35992, 35998)})
        self.assertEqual(len(first), 6 * RATE)
        self.assertTrue(next(chunks)[-RATE:].any())
        self.assertEqual(chunks.spans, {"sys": (35997.5, 36002)})
        self.assertEqual(list(chunks), [])

    def test_live_corrections_and_duplicate_sources(self):
        progress = ContinuousTranscript()
        spans = {"mic": (1, 3), "sys": (1.1, 3.1)}
        a = AudioWindow(3, False, False, {}, spans)
        b = AudioWindow(4, True, False, {}, spans)
        self.assertEqual(progress.update(a, {"mic": "Какова погода?"})[0], "Какова погода?")
        self.assertEqual(progress.text, "")
        progress.update(b, {"mic": "Какая погода?", "sys": "Какая погода?"})
        self.assertEqual(progress.sources, {"sys": "Какая погода?"})
        self.assertEqual(progress.text, "Какая погода?")
        progress.update(b, {"mic": "У меня 12 файлов.", "sys": "У меня 14 файлов."})
        self.assertIn("12", progress.text)
        self.assertIn("14", progress.text)

    def test_text_kept_but_timing_index_bounded(self):
        progress = ContinuousTranscript()
        for i in range(1300):
            w = AudioWindow(i, True, False, {}, {"mic": (i, i+1)})
            progress.update(w, {"mic": f"Фраза номер {i}."})
        self.assertTrue(progress.text.startswith("Фраза номер 0."))
        self.assertTrue(progress.text.endswith("Фраза номер 1299."))
        self.assertLess(len(progress.ranges['mic']), 900)


class LiveSessionTest(unittest.TestCase):
    def setUp(self):
        self.settings = {"input_device": None, "mic_enabled": True, "system_audio_enabled": False,
                         "live_transcription": True, "chunk_seconds": 4, "live_chunk_seconds": 2,
                         "stt_buffer_seconds": 10, "_meeting_split_sources": True}
        self.stt, self.status, self.transcripts, self.writer = Mock(), Mock(), Mock(), Mock()
        self.session = SessionController(self.settings, transcription=self.stt, on_status=self.status,
                                         on_transcript=self.transcripts, on_answer=Mock(), history_writer=self.writer)
        self.addCleanup(self.session.close)
        with patch("pysufler.audio.sd.InputStream"):
            self.session.start_recording(self.settings)

    def feed(self, n):
        self.session.audio.audio_callback(pcm(n), n, None, None)

    def wait(self, condition, seconds=3):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("Live reader did not advance")
            time.sleep(.015)

    def finish(self):
        self.session.stop_recording()
        self.assertTrue(self.session.wait_for_idle(3))

    def test_hybrid_preview_keeps_audio_and_playback_references_for_final_pass(self):
        config = {**self.settings, "connection_scope": "personal",
                  "stt_live_tiny_url": "http://127.0.0.1:8000/asr", "stt_api_type": "whisper"}
        echo, sources = Mock(), Mock()
        echo.audio_references.return_value = ()
        echo.exclude.side_effect = lambda text, span: text
        session = SessionController(config, transcription=self.stt, echo=echo, on_status=self.status,
                                    on_transcript=self.transcripts, on_answer=Mock(),
                                    on_source_transcript=sources)
        self.addCleanup(session.close)
        self.stt.transcribe.side_effect = lambda settings, audio: settings["stt_api_type"]
        with patch("pysufler.audio.sd.InputStream"):
            session.start_recording(config)
        self.assertFalse(session.audio.continuous)
        signal = np.concatenate((pcm(RATE * 4 // 5), pcm(RATE // 2, 0)))
        session.audio.audio_callback(signal, len(signal), None, None)
        self.wait(lambda: self.transcripts.call_count > 0)
        self.assertEqual(self.transcripts.call_args.args[1:], ("tinyasr", False))
        echo.retire_before.assert_not_called()
        sources.assert_not_called()
        session.stop_recording()
        self.assertTrue(session.wait_for_idle(3))
        self.assertEqual(self.transcripts.call_args.args[1:], ("whisper", True))
        self.assertEqual(len(self.stt.transcribe.call_args.args[1]), len(signal))

    def test_live_session_rolls_and_saves_exactly_once_on_stop(self):
        self.stt.transcribe.side_effect = [f"реплика {i}" for i in range(9)]
        for i in range(8):
            self.feed(4*RATE if not i else int(3.5*RATE))
            self.wait(lambda: self.session._continuous.committed == (4+i*3.5)*RATE)
            self.assertTrue(self.session.audio.running)
            self.assertFalse(self.session.stop_event.is_set())
            self.assertFalse(self.session.audio.limit_reached)
            self.assertEqual(self.session.audio._mic_buffer.data.nbytes, 20*RATE)
        self.writer.assert_not_called()
        self.feed(RATE//4)
        self.finish()
        expected = " ".join(f"реплика {i}" for i in range(9))
        self.assertEqual(self.transcripts.call_args.args[1:], (expected, True))
        self.writer.assert_called_once()
        self.assertEqual(self.writer.call_args.args[-1], expected)
        self.assertEqual(len(self.stt.transcribe.call_args.args[1]), 3*RATE//4)

    def test_stop_cancels_busy_live_and_reprocesses_uncommitted_audio(self):
        started = threading.Event()
        def stt(settings, audio, token=None):
            if not started.is_set():
                started.set()
                token.event.wait(3)
                token.check()
            return "окончательный текст"
        self.session.transcription.transcribe = stt
        self.feed(4*RATE)
        self.assertTrue(started.wait(2))
        self.finish()
        self.assertEqual(self.transcripts.call_args.args[1:], ("окончательный текст", True))
        self.writer.assert_called_once()

    def test_clear_while_recording_forgets_checkpoint(self):
        self.stt.transcribe.side_effect = ["до очистки", "после очистки"]
        self.feed(4*RATE)
        self.wait(lambda: self.session._continuous.committed > 0)
        self.session.clear()
        self.feed(RATE)
        self.finish()
        self.assertEqual(self.transcripts.call_args.args[1:], ("после очистки", True))

    def test_failed_live_call_retries_buffer_then_commits(self):
        self.stt.transcribe.side_effect = [RuntimeError("secret"), "связь восстановлена"]
        self.feed(4*RATE)
        self.wait(lambda: self.session._continuous.committed == 4*RATE)
        self.finish()
        self.assertEqual(self.stt.transcribe.call_count, 2)
        self.assertNotIn("secret", str(self.status.call_args_list))
        self.writer.assert_called_once()

    def test_long_retry_after_cancelled_by_stop_without_early_second_post(self):
        self.stt.transcribe.side_effect = STTBusyError("Занят", retry_after=60)
        self.feed(4*RATE)
        self.wait(lambda: self.session._continuous.retry_at > time.monotonic())
        self.finish()
        self.stt.transcribe.assert_called_once()
        self.writer.assert_not_called()
        self.assertIn("занят", self.status.call_args.args[1])

    def test_stop_honours_remaining_short_retry_after_then_recovers_tail(self):
        self.stt.transcribe.return_value = "конец фразы"
        self.feed(RATE // 2)
        deadline = time.monotonic() + .15
        self.session._continuous.retry_at = deadline
        self.finish()
        self.assertGreaterEqual(time.monotonic(), deadline)
        self.stt.transcribe.assert_called_once()
        self.assertEqual(self.writer.call_args.args[-1], "конец фразы")

    def test_provisional_words_do_not_start_automatic_search(self):
        sources = self.session.on_timed_source = Mock()
        self.stt.transcribe.side_effect = ["Какие мы те", "Какие материалы нужны?"]
        self.feed(2*RATE)
        self.wait(lambda: self.transcripts.called)
        sources.assert_not_called()
        self.feed(2*RATE)
        self.wait(lambda: sources.called)
        self.finish()
        self.assertTrue(all(call.args[2] == "Какие материалы нужны?" for call in sources.call_args_list))

    def test_overrun_signalled_recording_continues_and_no_false_complete(self):
        self.stt.transcribe.return_value = "только хвост"
        self.feed(21*RATE)
        self.wait(lambda: self.session._continuous.lost)
        self.assertTrue(self.session.audio.running)
        self.finish()
        self.assertIn("неполный", self.status.call_args.args[1])
        self.writer.assert_not_called()

    def test_final_failure_keeps_checkpoint_without_persisting_partial_result(self):
        self.stt.transcribe.side_effect = ["сохранённый фрагмент", RuntimeError("secret")]
        self.feed(4*RATE)
        self.wait(lambda: self.session._continuous.committed > 0)
        self.feed(RATE//4)
        self.finish()
        self.assertEqual(self.transcripts.call_args.args[1:], ("сохранённый фрагмент", True))
        self.assertIn("неполный", self.status.call_args.args[1])
        self.writer.assert_not_called()

    def test_silence_never_sent(self):
        self.session.audio.audio_callback(pcm(5*RATE, 0), 5*RATE, None, None)
        self.wait(lambda: self.session._continuous.committed > 0)
        self.finish()
        self.stt.transcribe.assert_not_called()
        self.writer.assert_not_called()
