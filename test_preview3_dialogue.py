import json
from pathlib import Path
import tempfile
import unittest
import wave

import numpy as np

from pysufler.audio import _AudioBuffer, _FinalChunks
from pysufler.barge import SpeechOnset
from pysufler.dialogue import DialogueContext
from pysufler.session import SessionController


class Preview3Tests(unittest.TestCase):
    def test_context_retains_early_fact_and_latest_correction_in_order(self):
        context = DialogueContext()
        for i in range(20):
            context.add("user", f"Синтетическое замечание номер {i}")
        context.clear()
        context.add("user", "Анна запускает Систему Демо в среду в 10:15.")
        for i in range(16):
            context.add("assistant", f"Неутверждённое сообщение {i}")
        context.add("user", "Уточнение: запуск в четверг в 11:15.")
        data=json.loads(context.prompt())
        self.assertIn("среду в 10:15", data[0]["text"])
        self.assertEqual(data[-1]["text"], "Уточнение: запуск в четверг в 11:15.")
        self.assertLessEqual(len(data), 6)

    def test_barge_rejects_impulse_and_wideband_noise(self):
        detector = SpeechOnset()
        impulse = np.zeros(4800, dtype=np.int16)
        impulse[200] = 27000
        self.assertFalse(detector.feed(impulse))
        noise = np.random.default_rng(42).integers(-1600, 1600, 8000, dtype=np.int16)
        self.assertFalse(detector.feed(noise))
        x = np.arange(4000) / 16000
        voiced = (900 * np.sin(2*np.pi*182*x) + 600 * np.sin(2*np.pi*728*x)).astype(np.int16)
        self.assertTrue(SpeechOnset().feed(voiced))

    def test_failed_final_can_export_and_retry_same_endpoint(self):
        class Stt:
            def __init__(self):
                self.calls = []
            def transcribe(self, settings, audio, **kwargs):
                self.calls.append(settings["whisper_url"])
                if len(self.calls) == 1:
                    raise RuntimeError("Нет подключения.")
                return "Проверка."
        stt = Stt()
        buffer = _AudioBuffer(1)
        buffer.append(np.ones((8000, 1), dtype=np.int16) * 1000)
        settings = {"whisper_url":"http://127.0.0.1:8000", "mic_enabled":True}
        transcript = []
        session = SessionController(settings, on_status=lambda *_:None, on_transcript=lambda *args:transcript.append(args),
                                    on_answer=lambda *_:None, transcription=stt)
        session._final_chunks_worker(0, settings, _FinalChunks(buffer, None, settings))
        self.assertTrue(session.can_retry_transcription)
        with tempfile.TemporaryDirectory() as folder:
            target = session.export_retry_audio(folder)
            with wave.open(str(Path(target)/"mic.wav"), "rb") as wav:
                self.assertEqual(wav.getnframes(), 8000)
        session.retry_transcription()
        self.assertTrue(session.wait_for_idle())
        self.assertEqual(stt.calls, [settings["whisper_url"]]*2)
        self.assertFalse(session.can_retry_transcription)
        self.assertEqual(transcript, [(0, "Проверка.", True)])
        session.close()
