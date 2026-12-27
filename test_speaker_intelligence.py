from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from pysufler import diarization, meeting_speakers as edit, speaker_voices as voices
from pysufler.meeting_memory import MeetingMemory
from pysufler.meeting_processing import MeetingProcessing
from pysufler.meeting_store import Library
from pysufler.streaming import CancellationToken


def line(name, text, start=0, end=4, **values):
    return dict(speaker=name, text=text, start=start, at=start, end=end, **values)


class SpeakerIntelligence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = CancellationToken()

    def test_split_undo_and_edit_preserves_source(self):
        first = line("Спикер", "Первая реплика", words=[line("Спикер", "Первая")])
        meta = {"segments": [first, line("Спикер", "Вторая", 5, 10)]}
        edit.split(meta, "Спикер", "Сергей", [0])
        self.assertEqual(first["speaker"], "Сергей")
        self.assertEqual(first["words"][0]["speaker"], "Сергей")
        self.assertTrue(first["speaker_manual"])
        self.assertEqual(meta["source_segments"][0]["speaker"], "Спикер")
        first["text"] += "."
        edit.undo(meta)
        self.assertEqual(first["speaker"], "Спикер")
        self.assertEqual(first["text"], "Первая реплика.")
        self.assertNotIn("speaker_manual", first)
        with self.assertRaises(RuntimeError):
            edit.split(meta, "Спикер", "Другое имя", [0, 1])

    def test_statistics_union_and_missing_time(self):
        rows = [line("А", "Первая"), line("А", "Вторая", 3, 5),
                line("Б", "Вторая", 1, None), line("", "Без автора")]
        a, b = edit.statistics(rows)
        self.assertEqual(a["seconds"], 5)
        self.assertIsNone(b["seconds"])

    def test_overlap_can_keep_owner_unknown(self):
        turns = [line("А", "", 0, 4), line("Б", "", 1, 3)]
        row, = diarization.align([line("", "Реплика")], turns, 4, overlap_policy="unknown")
        self.assertEqual(row["overlap"], ["А", "Б"])
        self.assertEqual(row["speaker"], "")

    def test_voice_enrollment_partition_match_and_remove(self):
        store = voices.SpeakerVoices(self.root, "personal-one")
        other = voices.SpeakerVoices(self.root, "work-one")
        vector = voices._unit(np.ones(32))
        with (
            patch.object(voices.config, "_dpapi_protect", side_effect=lambda text: text[::-1]),
            patch.object(voices.config, "_dpapi_unprotect", side_effect=lambda text: text[::-1]),
        ):
            store.add("Сергей", "model1", vector, self.token)
            self.assertIsNone(store.match("model1", vector))
            store.add("Сергей", "model1", vector, self.token)
            self.assertEqual(store.match("model1", vector)["name"], "Сергей")
            self.assertIsNone(store.match("model2", vector))
            self.assertFalse(other.public())
            store.add("Другая запись", "model1", vector, self.token)
            self.assertIsNone(store.match("model1", vector))
            store.remove(store.public()[1]["id"])
            store.remove(store.public()[0]["id"])
            self.assertFalse(store.path.exists())

    def test_extraction_rejects_overlaps(self):
        with self.assertRaises(RuntimeError):
            voices.clean_span([line("А", "Текст", overlap=["Б", "А"])], "А")
        self.assertEqual(voices.clean_span([line("А", "Текст")], "А"), (.1, 3.9))

    def test_attribution_uses_confirmed_signature_not_mentioned_name(self):
        lib = Library(self.root, {"active_profile_id": "test"})
        meta = lib.create("Учебная встреча", ["file"])
        meta.update(status="ready", duration=20, segments=[
            line("Анна", "Сергей отсутствует. Я проверяю документацию.", speaker_manual=True),
            line("Сергей", "Предлагаю сохранить резервную площадку.", 5, 9, speaker_manual=True),
            line("Спикер 3", "Сбой случился в тестовом контуре.", 10, 14),
        ])
        lib.save(meta)
        memory = MeetingMemory(lib)
        memory.refresh(self.token)
        result, = memory.candidates({}, "Что Сергей предложил на предыдущем совещании?")
        self.assertEqual(result["refs"][0]["speaker"], "Сергей")
        self.assertEqual(memory.source(result["id"], 2)[1]["at"], 5)
        self.assertFalse(memory.candidates({}, "Кто сообщил о сбое в тестовом контуре?"))
        meta["segments"][-1].update(speaker="Марина", speaker_manual=True)
        lib.save(meta)
        memory.refresh(self.token)
        result, = memory.candidates({}, "Кто сообщил о сбое в тестовом контуре?")
        self.assertEqual(result["refs"][0]["speaker"], "Марина")

    def test_rttm_and_independent_local_profiles(self):
        rttm = self.root / "speakers.rttm"
        rttm.write_text("SPEAKER file 1 1.2 2.3 <NA> <NA> speaker_1 <NA> <NA>\n", encoding="utf-8")
        row, = diarization._rttm(rttm)
        self.assertAlmostEqual(row["end"], 3.5)
        profile = MeetingProcessing(self.root, "personal-one", "personal")
        profile.save({"engine": "nemo", "device": "cuda", "nemo_model": "local.gguf"})
        profile.save({"engine": "sherpa", "segmentation": "first.onnx"})
        self.assertEqual(profile.runtime()["nemo_model"], "local.gguf")
        self.assertEqual(MeetingProcessing(self.root, "work-one", "work").runtime()["nemo_model"], "")
