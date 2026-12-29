import importlib.util
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from pysufler.dialogue import intent
from pysufler.pronunciation import validate
from pysufler.stt_profiles import SttProfileStore, normalize_stt_settings

server_file = Path(__file__).parent / "experiments" / "tinyasr" / "server.py"
spec = importlib.util.spec_from_file_location("tinyasr_experiment", server_file)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class ConversationTests(unittest.TestCase):
    def test_commands_require_exact_standalone_phrase(self):
        for phrase, action in (
            ("Стоп, помощник!", "stop"), ("Продолжай.", "continue"),
            ("Объясни подробнее", "detail"), ("Повтори ответ", "repeat"),
            ("Скажи: «стоп, помощник»", None),
            ("Когда отключится сервис?", "question"), ("Подскажи, где журнал.", "question"),
            ("Я открыл журнал.", None), ("Где указан...", None),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(intent(phrase), action)

    def test_ruaccent_is_loopback_only(self):
        self.assertEqual(validate({"ruaccent_url": "http://127.0.0.1:8020/accent"})["ruaccent_url"],
                         "http://127.0.0.1:8020/accent")
        for value in ("http://example.test/accent", "http://localhost/accent",
                      "http://127.0.0.1/accent?secret=x", "http://example.test@127.0.0.1/accent"):
            with self.assertRaises(ValueError):
                validate({"ruaccent_url": value})

    def test_stt_scope_and_options(self):
        url = "http://127.0.0.1:8018/v1/audio/transcriptions"
        values = normalize_stt_settings({"whisper_url": url, "stt_api_type": "tinyasr",
                                         "stt_diarize": True, "stt_hint": "prompt"})
        self.assertFalse(values["stt_diarize"])
        self.assertTrue(values["stt_word_times"])
        self.assertFalse(values["stt_hint"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "stt.json"
            store = SttProfileStore(path)
            item = store.create("Test", {"stt_live_tiny_url": url}, scope="work")
            with self.assertRaises(ValueError):
                store.connection_settings({"connection_scope": "work"}, item)
            pid = store.create("Personal", {"stt_live_tiny_url": url})
            store.persist()
            self.assertEqual(SttProfileStore(path).load({}).connection_settings({}, pid)["stt_live_tiny_url"], url)

    def test_chunked_upload_accepts_open_webui_and_rejects_ambiguous_size(self):
        handler = object.__new__(server.Handler)
        handler.headers = {"Transfer-Encoding": "chunked"}
        handler.rfile = BytesIO(b"3\r\none\r\n4;tag=value\r\ntwo!\r\n0\r\n\r\n")
        self.assertEqual(handler._read_upload(retain=True), b"onetwo!")
        handler.headers["Content-Length"] = "9"
        with self.assertRaises(ValueError):
            handler._read_upload(retain=True)
        handler.headers.pop("Content-Length")
        handler.rfile = BytesIO(b"4000001\r\n")
        with self.assertRaises(server.UploadLimit):
            handler._read_upload(retain=False)

    def test_verbose_response_preserves_model_times_and_punctuation(self):
        data = [
            {"text": "Да", "start": .1, "end": .6},
            {"text": ".", "start": .6, "end": .61, "join": True},
            {"text": "Дальше", "start": 2, "end": 2.5},
            {"text": "Вне файла", "start": 9, "end": 10},
        ]
        result = server.response_payload(data, "ru", 3, True)
        self.assertEqual(result["text"], "Да. Дальше")
        self.assertEqual([(s["start"], s["end"], s["text"]) for s in result["segments"]],
                         [(0.1, 0.61, "Да."), (2, 2.5, "Дальше")])
        self.assertEqual(server.response_payload([], "ru", 1, False), {"text": ""})
