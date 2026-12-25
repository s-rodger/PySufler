import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from pysufler.audio import _AudioBuffer, _subtract_spill
from pysufler.echo import PlaybackEcho
from pysufler.meeting import MeetingContext
from pysufler.speech import SpeechProfile, SpeechProfiles, available_voices
from pysufler.voice_samples import RATE, SampleRecorder, assess_voice
from test_speech_stage5 import sample_wav


class VoiceSamplesTests(unittest.TestCase):
    def test_quality_rejects_silence_clipping_and_shortness(self):
        for sample, message in ((np.zeros((RATE, 1), dtype=np.int16), "продолжительностью"),
                                (np.zeros((3 * RATE, 1), dtype=np.int16), "тишина"),
                                (np.full((3 * RATE, 1), -32768, dtype=np.int16), "перегружен")):
            with self.assertRaisesRegex(ValueError, message):
                assess_voice(RATE, sample)
        rng = np.random.default_rng(42)
        with self.assertRaisesRegex(ValueError, "достаточно речи"):
            assess_voice(RATE, rng.integers(-300, 300, (3 * RATE, 1), dtype=np.int16))

    def test_local_recording_produces_wav_and_can_be_closed_only_once(self):
        voice = np.frombuffer(sample_wav()[44:], dtype="<i2").reshape(-1, 1)
        recorder = SampleRecorder()
        with patch("sounddevice.InputStream") as stream:
            recorder.start(3)
            recorder._receive(voice, len(voice), None, None)
            self.assertEqual(recorder.finish(), sample_wav())
            self.assertFalse(recorder.active)
            recorder.cancel()
            stream.return_value.close.assert_called_once()

    def test_delete_one_sample_keeps_others_after_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SpeechProfiles(Path(tmp) / "tts_profiles.json")
            store.save({"name": "XTTS", "engine": "xtts", "url": "http://127.0.0.1:8019/tts"})
            store.add_samples([sample_wav(), sample_wav()], consent=True)
            first, second = store.profiles[store.active].samples
            store.delete_sample(first)
            self.assertFalse(store.sample_path(first).exists())
            self.assertEqual(store.read_sample(second), sample_wav())
            restored = SpeechProfiles(store.path)
            self.assertEqual(restored.profiles[restored.active].samples, (second,))
            restored.select("windows")
            with self.assertRaises(ValueError):
                restored.read_sample(second)

    def test_xtts_does_not_probe_undocumented_endpoint(self):
        with patch("httpx.Client") as client:
            self.assertIsNone(available_voices(SpeechProfile("x", engine="xtts")))
            client.assert_not_called()


class CaptureEchoTests(unittest.TestCase):
    @staticmethod
    def ingest(context, text, source, span):
        return context.ingest(text, source, True, [(0, len(text), span)])

    def test_joined_asr_turns_keep_second_question_and_remove_candidate_duplicates(self):
        context = MeetingContext()
        self.ingest(context, "Какие материалы подготовить к следующему совещанию?", "mic", (5, 9))
        combined = (
            "Коллеги, какие материалы подготовить к следующему как правило, мы рассылаем материалы заранее "
            "подскажите когда закончится проверка отчет отчета сроки мы уточним."
        )
        self.ingest(context, combined, "sys", (5, 10))
        self.assertEqual(len(context.public()["questions"]), 2)
        self.assertIn("проверка", context.public()["questions"][1]["text"])

    def test_questions_from_overlap_and_interruption_keep_independent_subjects(self):
        context = MeetingContext()
        first = "Когда отправим отчёт по закупкам?"
        second = "Когда отправим отчёт по поставкам?"
        self.ingest(context, first, "sys", (12, 16))
        self.ingest(context, second, "mic", (13, 17))
        self.assertEqual([q["text"] for q in context.public()["questions"]], [first, second])
        context.new_capture()
        self.assertEqual(self.ingest(context, first, "mic", (25, 30)), [])
        self.assertEqual(len(context.public()["questions"]), 2)

    def test_echo_residual_keeps_simultaneous_microphone_signal(self):
        rng = np.random.default_rng(42)
        sys_voice = rng.integers(-5000, 5000, (32000, 1), dtype=np.int16)
        real_mic = rng.integers(-750, 750, (32000, 1), dtype=np.int16)
        mixed = real_mic.copy()
        mixed[480:] += sys_voice[:-480]
        result = _subtract_spill(mixed, sys_voice, (1, 3), (1, 3))
        np.testing.assert_allclose(result[480:], real_mic[480:], atol=10)

    def test_rendered_tts_and_interrupting_voice_kept_separate(self):
        now = [5.0]
        guard = PlaybackEcho(lambda: now[0])
        reference = guard.begin("Как работает тестовый голос?")
        now[0] = 8.0
        guard.end(reference)
        self.assertEqual(guard.exclude("Как работает тестовый голос? Когда сдаём смету?", (6, 8)),
                         "Когда сдаём смету?")
        self.assertEqual(guard.exclude("Как работает тестовый голос?", (9, 12)), "Как работает тестовый голос?")

    def test_quieter_known_playback_can_be_removed_under_independent_speech(self):
        rng = np.random.default_rng(16)
        speech = rng.integers(-3000, 3000, (32000, 1), dtype=np.int16)
        playback = rng.integers(-1500, 1500, (32000, 1), dtype=np.int16)
        delay = 483
        mixed = speech.copy()
        mixed[delay:] += playback[:-delay]
        result = _subtract_spill(mixed, playback, (1, 3), (1, 3), min_similarity=.40)
        self.assertLess(float(np.mean(np.abs(result.astype(float)-speech))), 15)

    def test_missed_word_and_short_tail_match_own_tts_only_during_playback(self):
        now = [5.0]
        guard = PlaybackEcho(lambda: now[0])
        reference = guard.begin("Как работает тестовый голос помощника?")
        now[0] = 8.0
        guard.end(reference)
        self.assertEqual(guard.exclude("Как работает голос помощника? Где согласовать отчёт?", (6, 8)),
                         "Где согласовать отчёт?")
        self.assertEqual(guard.exclude("Голос помощника.", (6, 8)), "")
        self.assertEqual(guard.exclude("Голос помощника.", (9, 10)), "Голос помощника.")

    def test_audio_timeline_preserves_loopback_gaps(self):
        buffer = _AudioBuffer(10)
        chunk = np.full((1600, 1), 750, dtype=np.int16)
        buffer.append(chunk, end_time=1)
        buffer.append(chunk, end_time=3)
        self.assertEqual(buffer.samples, 33600)
        self.assertEqual(buffer.span(32000, 33600), (2.9, 3.0))
        self.assertFalse(np.any(buffer.read(1600, 30400)))
