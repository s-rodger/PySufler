from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pysufler import diarization
from pysufler import diarization_worker
from pysufler.meeting_export import export
from pysufler.meeting_processing import MeetingProcessing, entries, export_dictionary, hints, load_dictionary, suggest
from pysufler.meeting_stt import extract
from pysufler.stt_profiles import SttProfileStore, idp_headers
from pysufler.streaming import CancellationToken, GenerationCancelled


def utterance(text="Пай Суфлёр обрабатывает ДЕМО-42.", a=0, b=2):
    return {"text": text, "speaker": "", "start": a, "end": b, "at": a or 0}


class DiarizationTests(unittest.TestCase):
    def setUp(self):
        self.turns = [
            {"start": 2, "end": 4.5, "speaker": 2},
            {"start": 0, "end": 2.5, "speaker": 9},
        ]

    def test_intervals_sort_and_use_first_appearance(self):
        first, second = diarization.intervals(self.turns, 5)
        self.assertEqual((first["speaker"], second["speaker"]), ("Спикер 1", "Спикер 2"))
        self.assertLess(first["start"], second["start"])

    def test_invalid_times_are_not_synthetic(self):
        for start in (-1, float("nan"), 4, True):
            with self.assertRaises(RuntimeError):
                diarization.intervals([dict(start=start, end=3, speaker=1)], 3)

    def test_merge_preserves_entire_text_and_annotations(self):
        first = utterance(a=0, b=4.5)
        first["words"] = [{"text": "один", "start": .4, "end": .8}, {"text": "два", "start": 3.2, "end": 3.4}]
        data = {"segments": [first], "minutes": {"old": True}}
        diarization.apply_turns(data, self.turns, duration=5, engine="sherpa")
        self.assertEqual(data["source_segments"], [first])
        result, = data["segments"]
        self.assertEqual(result["text"], first["text"])
        self.assertEqual(result["speaker"], "")
        self.assertEqual(result["overlap"], ["Спикер 1", "Спикер 2"])
        self.assertEqual([w["speaker"] for w in result["words"]], ["Спикер 1", "Спикер 2"])
        self.assertIsNone(data["minutes"])

    def test_mutual_turns_without_actual_overlap(self):
        turns = diarization.intervals([dict(start=0,end=2,speaker=1),dict(start=2,end=4,speaker=2)],4)
        result, = diarization.align([utterance(a=0,b=4)],turns,4)
        self.assertFalse(result["speaker"])
        self.assertFalse(result["overlap"])

    def test_missing_stt_times_retain_playable_speaker_intervals(self):
        data = {"segments": [utterance(a=None,b=None)]}
        diarization.apply_turns(data,self.turns,duration=5,engine="sherpa")
        self.assertTrue(data["speaker_turns"])
        self.assertEqual(data["segments"][0]["speaker"],"")
        self.assertIsNone(data["segments"][0]["start"])
        diarization.rename_speakers(data,"Спикер 1","Ведущий")
        self.assertEqual(data["speaker_aliases"]["Спикер 1"],"Ведущий")
        self.assertEqual(data["segments"][0]["speaker"],"")

    def test_rename_merge_and_rediarize_does_not_replace_manual_changes(self):
        data = {"segments": [utterance(),utterance(a=2.5,b=4)]}
        before = deepcopy(data["segments"])
        diarization.apply_turns(data,self.turns,duration=5,engine="endpoint")
        diarization.rename_speakers(data,"Спикер 1","Спикер 2")
        diarization.rename_speakers(data,"Спикер 2","Докладчик")
        data["segments"][1]["text"] = "Ручная правка."
        diarization.apply_turns(data,self.turns,duration=5,engine="sherpa")
        self.assertEqual(data["source_segments"],before)
        self.assertEqual([r["speaker"] for r in data["segments"]],["Докладчик","Докладчик"])
        self.assertEqual(data["segments"][1]["text"],"Ручная правка.")

    def test_diarization_stage_honors_cancel(self):
        token=CancellationToken()
        token.cancel()
        with patch.dict(diarization.ADAPTERS,{"endpoint":lambda *x:self.fail("Called adapter")}):
            with self.assertRaises(GenerationCancelled):
                diarization.run("endpoint",Path("demo.wav"),{},token,lambda _:None)

    def test_worker_returns_error_without_unhandled_exception(self):
        with patch.object(diarization_worker,"main",side_effect=RuntimeError("invalid input")), \
                patch.object(diarization_worker.sys,"platform","test"):
            self.assertEqual(diarization_worker.run_cli([]),2)

    def test_word_timing_extracted_only_on_real_intervals(self):
        raw={"segments":[{"text":"слово", "start":.1,"end":1.1}],
             "words":[{"word":"слово","start":.2,"end":.9},{"word":"пустота","start":2.1,"end":2.4}]}
        first, = extract(json.dumps(raw),"слово",5,3)
        self.assertEqual(first["words"],[{"text":"слово","start":5.2,"end":5.9}])

    def test_exports_keep_speaker_overlap_and_full_text(self):
        with tempfile.TemporaryDirectory() as folder:
            meta = {"segments":[utterance("Русская реплика",0,3)],
                    "participants":[],"title":"Синтетика","duration":5,"date":"2026-03-01"}
            diarization.apply_turns(meta,self.turns,duration=5,engine="sherpa")
            for ext in ("txt","md","json","srt","vtt","docx"):
                path=Path(folder)/f"x.{ext}"
                export(meta,"transcript",ext,path)
                if ext=="docx":
                    from zipfile import ZipFile
                    with ZipFile(path) as z:
                        content=z.read("word/document.xml").decode("utf-8")
                else:
                    content=path.read_text("utf-8")
                self.assertIn("Русская реплика",content)
                self.assertIn("Спикер 1",content)
                self.assertIn("Спикер 2",content)

class DictionaryTests(unittest.TestCase):
    def test_configured_identifiers_are_suggestions_only(self):
        source = utterance("Демо сорок два и DEMO – 42. Версия 2 . 1.0, адрес 240.2.1.0, встреча 2.1.0.")
        vocabulary = entries([
            {"term": "DEMO-42", "kind": "task", "variants": ["Демо сорок два"]},
            {"term": "2.1.0", "kind": "version"},
        ])
        edit, = suggest([source], vocabulary, CancellationToken())
        self.assertEqual(edit["before"], source["text"])
        self.assertEqual(edit["after"], "DEMO-42 и DEMO-42. Версия 2.1.0, адрес 240.2.1.0, встреча 2.1.0.")
        self.assertFalse(suggest([utterance("Сборка v2.1.0.5 и OTHER – 42.")], vocabulary, CancellationToken()))

    def test_sherpa_range_and_folder_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            settings = MeetingProcessing(root, "qa", "personal")
            self.assertEqual(settings.public()["threshold"], .5)
            with self.assertRaisesRegex(ValueError, "граница"):
                settings.save({"min_speakers": 5, "max_speakers": 2})
            with self.assertRaisesRegex(ValueError, "порог"):
                settings.save({"threshold": float("nan")})
            with self.assertRaisesRegex(ValueError, "однозначно"):
                diarization.models_in_folder(root)
            (root / "segmentation.onnx").write_bytes(b"fixture")
            (root / "embedding.onnx").write_bytes(b"fixture")
            settings.save({**diarization.models_in_folder(root), "min_speakers": 2, "max_speakers": 4})
            self.assertEqual(settings.public()["modelStatus"]["embedding"], "selected")
            (root / "embedding.onnx").write_bytes(b"")
            self.assertEqual(settings.public()["modelStatus"]["embedding"], "missing")

    vocabulary=[{"term":"PySufler","kind":"system","variants":["Пай Суфлёр","Пай Суфлер"]}]

    def test_per_scope_and_per_stt_partition(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)
            left=MeetingProcessing(p,"personal-one","personal")
            right=MeetingProcessing(p,"work-two","work")
            left.store_dictionary("a",self.vocabulary)
            self.assertEqual(left.dictionary("a"),self.vocabulary)
            self.assertFalse(right.dictionary("a"))
            self.assertFalse(left.dictionary("b"))

    def test_import_export_both_formats(self):
        with tempfile.TemporaryDirectory() as folder:
            for ext in ("json","csv"):
                path=Path(folder)/f"vocabulary.{ext}"
                export_dictionary(path,self.vocabulary)
                self.assertEqual(load_dictionary(path),self.vocabulary)

    def test_conflicts_and_csv_formulas_rejected(self):
        with self.assertRaises(ValueError):
            entries([*self.vocabulary,{"term":"Другая система","variants":["пай суфлёр"]}])
        with self.assertRaises(ValueError):
            entries([{"term":"=SUM(1,2)"}])

    def test_suggestions_do_not_edit_input(self):
        row=utterance()
        got=suggest([row],self.vocabulary,CancellationToken())
        self.assertEqual(got,[{"index":0,"before":row["text"],"after":"PySufler обрабатывает ДЕМО-42."}])
        self.assertIn("Пай Суфлёр",row["text"])
        self.assertEqual(hints(self.vocabulary),"PySufler")

    def test_protected_endpoint_key_removed_when_url_changes(self):
        with tempfile.TemporaryDirectory() as folder, patch("config_manager._dpapi_protect",return_value="encrypted"):
            prefs=MeetingProcessing(Path(folder),"work-one","work")
            prefs.save({"engine":"endpoint","url":"https://demo.invalid/diarize","model":"asr","key":"demo"})
            saved=prefs.public()
            self.assertTrue(saved["hasKey"])
            self.assertNotIn("credential",saved)
            self.assertNotIn('"demo"',prefs.path.read_text("utf8"))
            prefs.save({"url":"https://other.invalid/diarize"})
            self.assertFalse(prefs.public()["hasKey"])
            with self.assertRaises(RuntimeError):
                prefs.runtime()

    def test_no_work_diarization_over_clear_http(self):
        with tempfile.TemporaryDirectory() as folder:
            prefs=MeetingProcessing(Path(folder),"work-one","work")
            with self.assertRaises(ValueError):
                prefs.save({"engine":"endpoint","url":"http://demo.invalid/diarize"})

    def test_work_stt_dedicated_key_and_exact_url(self):
        with tempfile.TemporaryDirectory() as folder, patch("config_manager._dpapi_protect",return_value="encoded"), \
                patch("config_manager._dpapi_unprotect",return_value="test-bearer"):
            store=SttProfileStore(Path(folder)/"stt.json")
            ident=store.create("Рабочий",{"whisper_url":"https://stt.invalid/audio/transcriptions","stt_api_type":"idp"},scope="work")
            store.set_key(ident,"test-bearer")
            # A dedicated credential is independent of the selected LLM.
            cfg=store.connection_settings({"connection_scope":"work","active_profile_id":"a"},ident)
            self.assertEqual(idp_headers(cfg)["Authorization"],"Bearer test-bearer")
            with self.assertRaises(ValueError):
                store.connection_settings({"connection_scope":"personal","active_profile_id":"b"},ident)
            store.update(ident,{"whisper_url":"https://other.invalid/audio/transcriptions"})
            self.assertFalse(store.record(ident).get("credential"))

if __name__=="__main__":
    unittest.main()
