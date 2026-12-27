import json
import unittest
from copy import deepcopy

from pysufler import diarization, meeting_workflow as workflow
from pysufler.meeting_stt import _drop_shared_prefix, extract
from pysufler.minutes import _notes, _sections
from pysufler.streaming import CancellationToken


def word(text, start, end):
    return {"text": text, "start": start, "end": end}


class AlignmentTests(unittest.TestCase):
    def test_exact_boundaries_split_and_survive_reprocessing(self):
        source = {"text": "Первая фраза. Вторая фраза.", "speaker": "", "at": 0, "start": 0, "end": 4,
                  "words": [word("Первая", .2, .5), word("фраза.", .5, 1.5),
                            word("Вторая", 2.2, 2.5), word("фраза.", 2.5, 3.2)]}
        turns = [dict(start=0, end=2, speaker=0), dict(start=2, end=4, speaker=1)]
        meta = {"segments": [deepcopy(source)]}
        diarization.apply_turns(meta, turns, duration=4, engine="sherpa")
        self.assertEqual([(r["speaker"], r["start"], r["text"]) for r in meta["segments"]],
                         [("Спикер 1", .2, "Первая фраза."), ("Спикер 2", 2.2, "Вторая фраза.")])
        meta["segments"][1]["text"] = "Исправленная фраза."
        diarization.rename_speakers(meta, "Спикер 2", "Ведущий")
        for _ in range(2):
            diarization.apply_turns(meta, turns, duration=4, engine="sherpa")
        self.assertEqual(meta["segments"][1]["text"], "Исправленная фраза.")
        self.assertEqual(meta["segments"][1]["speaker"], "Ведущий")
        self.assertEqual(meta["source_segments"], [source])

    def test_speaker_change_without_word_anchors_leaves_owner_open(self):
        rows = [dict(start=0, end=4, at=0, speaker="", text="Один. Два.")]
        turns = diarization.intervals([dict(start=0, end=3, speaker=1),
                                      dict(start=3, end=4, speaker=2)], 4)
        row, = diarization.align(rows, turns, 4, split=True)
        self.assertEqual(row["speaker"], "")
        self.assertTrue(row["speaker_change"])
        self.assertEqual(row["text"], "Один. Два.")

    def test_measured_metadata_offset_and_overlap(self):
        payload = dict(language="ru", language_probability=.95, segments=[
            dict(start=.1, end=2, text="да да и дальше", avg_logprob=-.2,
                 words=[{**word("да", .1, .2), "probability": .9}, word("да", .4, .45),
                        word("и", .6, .7), word("дальше", .8, 1.0)])])
        rows = extract(json.dumps(payload), "", 39.5, 3)
        prior = [{"words": [word("да", 39.61, 39.71)]}]
        row, = _drop_shared_prefix(prior, rows, 40)
        self.assertEqual(row["text"], "да и дальше")
        self.assertAlmostEqual(row["start"], 39.9)
        self.assertEqual((row["language"], row["language_probability"], row["avg_logprob"]), ("ru", .95, -.2))
        self.assertEqual(rows[0]["words"][0]["probability"], .9)

    def test_citation_points_to_the_sentence_word_time(self):
        row = dict(text="Готово. Когда начнём?", speaker="", start=0, end=4,
                   words=[word("Готово.", .2, .8), word("Когда", 3, 3.2), word("начнём?", 3.2, 3.9)])
        batch, = _sections([row])
        choice = _notes('{"questions":[2]}', batch)
        self.assertEqual(choice["questions"], [{"text": "Когда начнём?", "at": 3, "ref": 1}])


class WorkflowTests(unittest.TestCase):
    def test_pause_resume_error_and_single_stage_retry(self):
        meta = {}
        state = workflow.plan("file", "standard", False, "matching")
        calls, saves = [], []
        token = CancellationToken()

        def action(stage):
            calls.append(stage)
            if stage == "analyze" and calls.count("analyze") == 1:
                raise RuntimeError("Отказ LLM")
            return {stage: True}, [{"index": 0}] if stage == "dictionary" else [], False

        handlers = {s: lambda stage=s: action(stage) for s in workflow.STAGES}
        options = dict(token=token, save=lambda row: saves.append(deepcopy(row)),
                       publish=lambda _: None, error_text=str)
        pause = workflow.run(meta, state, handlers, **options)
        self.assertTrue(pause["suggestions"])
        self.assertEqual(state["steps"]["dictionary"]["status"], "review")
        self.assertNotIn("analyze", calls)
        result = workflow.run(meta, state, handlers, resume=True, **options)
        self.assertEqual(result["error"], "Отказ LLM")
        self.assertEqual(state["steps"]["analyze"]["status"], "error")
        result = workflow.run(meta, state, handlers, retry="analyze", **options)
        self.assertEqual(result["message"], "Совещание обработано")
        self.assertEqual(calls, [*workflow.STAGES, "analyze"])
        self.assertTrue(saves[-1]["analyze"])

    def test_cancel_keeps_completed_stages_and_never_commits_partial_work(self):
        meta = {}
        state = workflow.plan("file", "standard", False, "matching")
        token = CancellationToken()

        def abort():
            token.cancel()
            return {"turns": "partial"}, [], False

        handlers = {"transcribe": lambda: ({"segments": ["saved"]}, [], False), "diarize": abort}
        value = workflow.run(meta, state, handlers, token=token, save=lambda _: None,
                             publish=lambda _: None, error_text=str)
        self.assertEqual(value["message"], "Действие отменено")
        self.assertEqual(meta["segments"], ["saved"])
        self.assertNotIn("turns", meta)
        self.assertEqual(state["steps"]["diarize"]["status"], "cancelled")
