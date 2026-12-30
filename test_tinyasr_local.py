import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from pysufler.streaming import CancellationToken
from pysufler.stt_profiles import SttProfileStore, live_route, normalize_stt_settings
from pysufler.tinyasr_local import LiveReader, _payload, uncommitted_text
from pysufler.transcription import TranscriptionService


class TinyASRLocalTests(unittest.TestCase):
    def test_local_cancel_or_error_cannot_fall_back_to_http(self):
        service = TranscriptionService()
        settings = normalize_stt_settings({"stt_api_type": "tinyasr_local"})
        self.assertEqual(settings["whisper_url"], "")
        with patch.object(service, "_send") as network:
            with patch("pysufler.transcription.RECOGNIZER.recognize", side_effect=RuntimeError("worker failed")):
                with self.assertRaisesRegex(RuntimeError, "worker failed"):
                    service.transcribe(settings, np.zeros(12, dtype=np.int16))
            network.assert_not_called()

    def test_preview_routing_preserves_old_final_provider_and_binding(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "stt.json"
            legacy = {"active_profile_id": "ai-one", "stt_api_type": "whisper",
                      "whisper_url": "https://example.invalid/v1/audio/transcriptions"}
            store = SttProfileStore(path).load(legacy, persist_migration=True)
            identifier = store.active_id
            store = SttProfileStore(path).load({})
            self.assertEqual(store.active_for_ai("ai-one"), identifier)
            original = store.record(identifier)["settings"]
            self.assertEqual(original["whisper_url"], legacy["whisper_url"])
            self.assertFalse(original["stt_live_local"])
            hybrid = normalize_stt_settings({**original, "stt_live_local": True})
            local = live_route(hybrid)
            self.assertEqual(local["stt_api_type"], "tinyasr_local")
            self.assertEqual(local["whisper_url"], "")
            self.assertEqual(hybrid["stt_api_type"], "whisper")
            self.assertEqual(hybrid["whisper_url"], legacy["whisper_url"])

    def test_live_sends_only_new_samples_and_replaces_open_text(self):
        token = CancellationToken()
        with patch("pysufler.tinyasr_local.Worker") as worker:
            item = worker.return_value
            item.ready = True
            first = {"text": "Первая", "start": .01, "end": .1}
            item.exchange.side_effect = [
                None,
                [{"type": "partial", "open": [first]}],
                [{"type": "partial", "open": [first, {"text": "проверка", "start": .12, "end": .32}]}],
                [{"type": "commit", "words": [first, {"text": "проверка.", "start": .12, "end": .35}]}],
            ]
            reader = LiveReader({"language": "ru"}, token)
            try:
                self.assertEqual(reader.read("mic", 0, np.zeros(4000), False), "Первая")
                self.assertEqual(reader.read("mic", 0, np.zeros(6500), True), "Первая проверка.")
                self.assertEqual([len(c.kwargs["audio"]) for c in item.exchange.call_args_list
                                  if c.args[0] == "push"], [4000, 2500])
            finally:
                reader.close()

    def test_export_preserves_original_word_intervals(self):
        words = [{"text": "Дата.", "start": .51, "end": .94}]
        raw, text = _payload(words, "ru")
        self.assertEqual(text, "Дата.")
        values = json.loads(raw)
        self.assertEqual(values["segments"][0]["words"], words)
        self.assertEqual(values["language"], "ru")

    def test_timing_keeps_distinct_repetitions_beyond_the_window_overlap(self):
        words = [{"text": "Да", "start": .12, "end": .21},
                 {"text": "да", "start": .48, "end": .64},
                 {"text": "проверим.", "start": .69, "end": 1.03}]
        self.assertEqual(uncommitted_text(words, 8000), "да проверим.")
