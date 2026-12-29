import io
from pathlib import Path
import tempfile
import threading
import unittest
import wave
import numpy as np

from pysufler.audio import _subtract_spill
from pysufler.echo import PlaybackEcho
from pysufler.meeting import MeetingContext
from pysufler.speech import SpeechProfile, SpeechProfiles, SpeechService, voice_url, wav_audio


def sample_wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        t = np.arange(48000) / 16000
        envelope = (np.sin(2 * np.pi * 3 * t) + 1) ** 2
        stream.writeframes((450 * envelope * np.sin(2 * np.pi * 175 * t)).astype("<i2").tobytes())
    return output.getvalue()


class SpeechTests(unittest.TestCase):
    def test_owner_samples_require_explicit_consent_and_loopback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            store = SpeechProfiles(path / "tts_profiles.json")
            with self.assertRaises(ValueError):
                store.save({"name": "XTTS", "engine": "xtts", "url": "http://192.0.2.1/tts"})
            store.save({"name": "XTTS", "engine": "xtts", "url": "http://127.0.0.1:8080/tts"})
            sample = path / "sample.wav"
            sample.write_bytes(sample_wav())
            with self.assertRaises(ValueError):
                store.import_sample([sample], consent=False)
            store.import_sample([sample], consent=True)
            restored = SpeechProfiles(store.path)
            self.assertEqual(restored.public()["profiles"][-1]["samples"], 1)
            self.assertNotIn("sample.wav", str(restored.public()))
            restored.clear_samples()
            self.assertEqual(list(restored.voices.iterdir()), [])
            self.assertTrue(sample.exists())

    def test_endpoint_rejects_embedded_secrets_and_ambiguous_local_names(self):
        for url in ("http://user:secret@localhost", "http://localhost/tts?token=secret"):
            with self.assertRaises(ValueError):
                voice_url(url)
        with self.assertRaises(ValueError):
            voice_url("http://localhost/tts", samples=True)

    def test_stop_cancels_playback_and_drops_queue(self):
        synthesizing, release, playing, cancelled = (threading.Event() for _ in range(4))
        calls = []

        def play(frames, rate, channels, profile, token):
            next(frames)
            playing.set()
            if token.event.wait(2):
                cancelled.set()
            token.check()

        def synthesize(profile, text, token):
            calls.append(text)
            synthesizing.set()
            release.wait(2)
            return sample_wav()

        service = SpeechService(lambda *args: None, PlaybackEcho(), play=play, local=synthesize)
        profile = SpeechProfile("windows")
        service.enqueue("Первый ответ", profile)
        self.assertTrue(synthesizing.wait(2))
        self.assertIsNone(service.playback_ticket())
        release.set()
        self.assertTrue(playing.wait(2))
        ticket = service.playback_ticket()
        self.assertIsNotNone(ticket)
        service.enqueue("Второй ответ", profile)
        self.assertTrue(service.interrupt_ticket(ticket))
        self.assertFalse(service.interrupt_ticket(ticket))
        self.assertTrue(cancelled.wait(1))
        self.assertEqual(calls, ["Первый ответ"])
        self.assertTrue(service.close())

    def test_work_profile_cannot_send_text_to_http_tts(self):
        service = SpeechService(lambda *args: None, PlaybackEcho())
        with self.assertRaises(ValueError):
            service.enqueue("Рабочий ответ", SpeechProfile("x", engine="http"), work=True)

    def test_pcm_stream_preserves_byte_boundaries(self):
        blocks = list(SpeechService._pcm_blocks([b"\x01", b"\x00\xff", b"\xff"]))
        self.assertEqual([int(b[0, 0]) for b in blocks], [1, -1])
        self.assertEqual(wav_audio(sample_wav())[0], 16000)


class EchoTests(unittest.TestCase):
    def test_waveform_subtraction_retains_independent_voice(self):
        rng = np.random.default_rng(42)
        reference = rng.integers(-4500, 4500, (32000, 1), dtype=np.int16)
        distinct = rng.integers(-700, 700, reference.shape, dtype=np.int16)
        delay = 480
        microphone = distinct.copy()
        microphone[delay:] += reference[:-delay]
        residual = _subtract_spill(microphone, reference, (5, 7), (5, 7))
        self.assertLess(float(np.mean(np.abs(residual.astype(float) - distinct))), 25)
        np.testing.assert_array_equal(_subtract_spill(distinct, reference, (5, 7), (5, 7)), distinct)

    def test_discards_known_synthetic_clause_only_during_playback(self):
        now = [5.0]
        guard = PlaybackEcho(lambda: now[0])
        echo = guard.begin("Проверка голосового агента. Помощник готов озвучить ответ.")
        now[0] = 9.0
        guard.end(echo)
        combined = "Помощник готов озвучить ответ. Кто сегодня ведёт совещание?"
        self.assertEqual(guard.exclude(combined, (7, 9)), "Кто сегодня ведёт совещание?")
        no_boundary = "Помощник готов озвучить ответ кто сегодня ведёт совещание?"
        self.assertEqual(guard.exclude(no_boundary, (7, 9)), "кто сегодня ведёт совещание?")
        self.assertEqual(guard.exclude(combined, (11, 12)), combined)

    def test_cross_source_timed_overlap_keeps_distinct_facts(self):
        context = MeetingContext()
        mic = "Когда сдаём отчёт по продажам?"
        duplicate = "Когда сдаем отчет по продажам коллеги?"
        distinct = "Когда сдаём отчёт по закупкам?"
        context.ingest(mic, "mic", True, [(0, len(mic), (6, 8))])
        context.ingest(f"{duplicate} {distinct}", "sys", True, [
            (0, len(duplicate), (5, 8)),
            (len(duplicate) + 1, len(duplicate) + 1 + len(distinct), (8, 10)),
        ])
        self.assertEqual(len(context.public()["questions"]), 2)

    def test_overlap_does_not_remove_different_numbers_or_negation(self):
        for first, second in (
            ("Сколько будет стоить 150 билетов?", "Сколько будет стоить 160 билетов?"),
            ("Когда нужно отправить письмо?", "Когда не нужно отправить письмо?"),
        ):
            context = MeetingContext()
            for source, value in (("mic", first), ("sys", second)):
                context.ingest(value, source, True, [(0, len(value), (15, 20))])
            self.assertEqual(len(context.public()["questions"]), 2)

    def test_equivalent_meeting_phrase_and_live_prefix(self):
        context = MeetingContext()
        context.ingest("Какие материалы подготовить к следующей встрече?", "mic", True,
                       [(0, 60, (10, 12))])
        context.ingest("Какие материалы подготовить к следующему совещанию?", "sys", True,
                       [(0, 61, (12, 14))])
        other = MeetingContext()
        other.ingest("Подскажите, когда закончится проверка отчета.", "sys", ranges=[(0, 50, (4, 8))])
        other.flush()
        other.ingest("Подскажите, когда закончится проверка отчета, сроки мы уточним.", "sys",
                     True, [(0, 72, (3, 10))])
        self.assertEqual(len(context.public()["questions"]), 1)
        self.assertEqual(len(other.public()["questions"]), 1)


if __name__ == "__main__":
    unittest.main()
