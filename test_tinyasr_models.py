import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pysufler import tinyasr_models as models
from pysufler.streaming import CancellationToken, GenerationCancelled
from pysufler.stt_corrections import correct, recognition_hints
from pysufler.stt_profiles import live_route, normalize_stt_settings


class TinyASRModelTests(unittest.TestCase):
    def test_catalogue_install_cancel_verify_and_remove(self):
        payload = b"fixture"
        pack = models.Model("tinyasr-demo", ("en",), len(payload), hashlib.sha256(payload).hexdigest())
        with tempfile.TemporaryDirectory() as folder, patch.dict(models.CATALOG, {pack.id: pack}), \
                patch.object(models.config, "DATA_DIR", Path(folder)):
            checks = []

            async def download(model, stream, token, progress):
                stream.write(payload)
                progress(len(payload))

            def validate(identifier, token):
                self.assertEqual(identifier, pack.id)
                self.assertFalse(models.installed(pack))
                self.assertEqual(models.model_path(pack, pending=True).read_bytes(), payload)

            with patch.object(models, "_download", download):
                token = CancellationToken()
                with self.assertRaises(GenerationCancelled):
                    models.install(pack.id, token, lambda _: token.cancel(), validate)
                self.assertFalse(models.model_path(pack, pending=True).exists())
                with self.assertRaisesRegex(RuntimeError, "ABI"):
                    models.install(pack.id, CancellationToken(), checks.append,
                                   lambda *_: (_ for _ in ()).throw(RuntimeError("ABI mismatch")))
                self.assertFalse(models.installed(pack))
                models.install(pack.id, CancellationToken(), checks.append, validate)
            self.assertTrue(models.installed(pack))
            models.remove(pack.id)
            self.assertFalse(models.installed(pack))
            with self.assertRaises(ValueError):
                models.remove(models.MODEL_ID)
            with self.assertRaises(ValueError):
                models.remove("../other")

    def test_model_language_and_hybrid_local_route(self):
        data = normalize_stt_settings({"stt_live_local": True, "stt_local_model": "tinyasr-fr-de",
                                      "language": "fr", "stt_model": "remote-selected"})
        self.assertEqual(live_route(data)["stt_model"], "tinyasr-fr-de")
        self.assertEqual(data["stt_model"], "remote-selected")
        with self.assertRaises(ValueError):
            normalize_stt_settings({**data, "language": "ru"})

    def test_task_number_requires_context_and_preserves_numbers(self):
        rules = "# Test\nдемо сорок два = DEMO-42 | задача\nдемо 42 = DEMO-42 | задача"
        self.assertEqual(correct("Тестовая задача демо сорок два.", rules), "Тестовая задача DEMO-42.")
        self.assertEqual(correct("Покажем демо сорок два раза. Задача отдельно.", rules),
                         "Покажем демо сорок два раза. Задача отдельно.")
        self.assertEqual(correct("Задача DEMO-42.", "DEMO-42 = TEST-42 | задача"), "Задача DEMO-42.")
        with self.assertRaises(ValueError):
            correct("Задача демо сорок два.", "демо сорок два = DEMO-43 | задача")
        self.assertEqual(recognition_hints(rules + "\nкью эл = SQL"), "SQL")
