import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from pysufler.meeting_export import export, public_document, subtitle_cues
from pysufler.meeting_memory import _extract
from pysufler.minutes import _sections, analyze
from pysufler.streaming import CancellationToken, GenerationEvent


def row(text, start, end, speaker="Спикер 1", overlap=()):
    return {"text": text, "at": start, "start": start, "end": end, "speaker": speaker,
            "overlap": list(overlap)}


def generate(segments, level):
    registry = Mock()
    answer = {"summary": [1], "decisions": [1], "actions": [], "details": [], "questions": []}
    registry.create.return_value.generate.return_value = [GenerationEvent("text", json.dumps(answer))]
    return analyze({"llm_model": "fixture"}, segments, level, CancellationToken(), lambda _: None, registry)


class ReleaseExports(unittest.TestCase):
    def test_calendar_fact_survives_model_omission_in_exports_and_memory(self):
        segments = [
            row("Утвердили план.", 0, 1),
            row("Откроем регистрацию 12 февраля.", 1, 2),
            row("Если всё готово, курс начнётся 17 марта.", 2, 3),
            row("Встреча не состоится 20 марта.", 3, 4),
            row("Решили сохранить резервный стенд.", 4, 5),
            row("Анна подготовит расписание до четверга.", 5, 6),
        ]
        for level in ("brief", "detailed"):
            notes = generate(segments, level)
            self.assertEqual([r["ref"] for r in notes["milestones"]], [2])
            self.assertEqual({r["ref"] for r in notes["decisions"]}, {1, 5})
            meta = dict(title="Учебный протокол", date="2026-02-01", duration=6, participants=[],
                        segments=segments, minutes=notes)
            milestone, = [item for item in _extract(meta, []) if item[0] == "milestone"]
            self.assertEqual(milestone[1], segments[1]["text"])
            self.assertEqual(milestone[2][0]["at"], 1)
            self.assertEqual(milestone[3:], ("", ""))
            self.assertEqual(notes["actions"][0]["due"], "до четверга")
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "protocol.docx"
                export(meta, "minutes", "docx", target)
                with ZipFile(target) as bundle:
                    body = bundle.read("word/document.xml").decode("utf8")
                self.assertIn("Даты событий", body)
                self.assertEqual(body.count("Откроем регистрацию 12 февраля."), 1)
                self.assertIn("реплика 2", body)

    def test_analysis_reuses_a_verified_block_and_retries_only_an_invalid_reply(self):
        segments = [row("Решили сохранить стенд.", 0, 1), row("Анна подготовит журнал до мая.", 2, 4)]
        batches = [[{"ref": 1, "line": 1, "text": segments[0]["text"], "speaker": ""}],
                   [{"ref": 2, "line": 2, "text": segments[1]["text"], "speaker": ""}]]
        config = {"llm_model": "fixture"}
        cache = {}
        def save(key, item):
            cache[key] = item
        with patch("pysufler.minutes._sections", return_value=batches):
            with patch("pysufler.minutes._generate", side_effect=[
                '{"decisions":[1]}', RuntimeError("LLM недоступна"),
            ]):
                with self.assertRaisesRegex(RuntimeError, "LLM недоступна"):
                    analyze(config, segments, "detailed", CancellationToken(), lambda _: None,
                            cached=cache, checkpoint=save)
            self.assertEqual(len(cache), 1)
            with patch("pysufler.minutes._generate", side_effect=[
                "Незавершённый JSON", '{"actions":[2]}',
            ]) as request:
                notes = analyze(config, segments, "detailed", CancellationToken(), lambda _: None,
                                cached=cache, checkpoint=save)
            self.assertEqual(request.call_count, 2)
        self.assertEqual(len(cache), 2)
        self.assertEqual([x["ref"] for x in notes["decisions"]], [1])
        self.assertEqual([x["ref"] for x in notes["actions"]], [2])

    def test_brief_word_and_markdown_keep_multisource_outcomes(self):
        segments = [
            row("Решили включить проверку обратной совместимости", 0, 3),
            row("в задачу DEMO-42.", 3, 5),
            row("Анна подготовит протокол", 6, 8),
            row("до 17 марта.", 8, 10),
            row("Сколько сред потребуется?", 11, 12, "Спикер 2"),
            row("Вопрос пока открыт.", 12, 14, "Спикер 2"),
            row("Обсуждение завершили.", 15, 16),
        ]
        meta = dict(title="Учебный протокол", date="2026-03-01", duration=17, participants=[],
                    segments=segments, minutes=generate(segments, "brief"))
        with tempfile.TemporaryDirectory() as folder:
            for ext in ("docx", "md"):
                target = Path(folder) / ("minutes." + ext)
                export(meta, "minutes", ext, target)
                if ext == "docx":
                    with ZipFile(target) as bundle:
                        body = bundle.read("word/document.xml").decode("utf8")
                else:
                    body = target.read_text("utf8")
                for phrase in ("совместимости в задачу DEMO", "Анна подготовит протокол до 17 марта.",
                               "Сколько сред потребуется?", "реплика 2", "реплика 4", "реплика 6"):
                    self.assertIn(phrase, body)
        document = public_document(meta, "minutes")
        self.assertEqual(set(document["sources"]), set(range(1, 7)))
        self.assertEqual(document["minutes"]["actions"][0]["refs"], [3, 4])

    def test_boundary_does_not_join_different_speakers(self):
        segments = [row("Анна подготовит протокол", 0, 1),
                    row("до 17 марта.", 1, 2, "Спикер 2")]
        batch, = _sections(segments)
        self.assertEqual([unit["text"] for unit in batch], [r["text"] for r in segments])

    def test_detailed_keeps_chronology_that_standard_omits(self):
        segments = [row("Утвердили план.", 0, 2), row("Сначала обсудили макет.", 3, 4),
                    row("Сравнили три варианта.", 5, 6), row("Срок выпуска 11 марта.", 8, 9)]
        standard = generate(segments, "standard")
        detailed = generate(segments, "detailed")
        self.assertIn("Сравнили три варианта.", [r["text"] for r in detailed["details"]])
        self.assertNotIn("Сравнили три варианта.", [r["text"] for r in standard["details"]])

    def test_subtitles_merge_only_homogeneous_duplicates_and_keep_source_intervals(self):
        original = [row("Первая", -.02, 2), row("Перебивание", 1, 2.8, "Спикер 2"),
                    row("Вторая", 1.8, 3.2)]
        meta = dict(title="Интервалы", date="2026-03-01", duration=3, participants=[],
                    segments=list(reversed(original)), source_segments=original, diarized=True)
        cues = subtitle_cues(meta)
        self.assertEqual([(v["start_ms"], v["end_ms"], v["speaker"]) for v in cues],
                         [(0, 3000, "Спикер 1"), (1000, 2800, "Спикер 2")])
        self.assertEqual(cues[0]["text"], "Первая Вторая")
        self.assertEqual(cues[0]["refs"], [3, 1])
        with tempfile.TemporaryDirectory() as folder:
            for ext in ("srt", "vtt", "json"):
                target = Path(folder) / ("export." + ext)
                export(meta, "transcript", ext, target)
                text = target.read_text("utf8")
                if ext == "json":
                    self.assertEqual(json.loads(text)["source_segments"], original)
                    self.assertEqual(json.loads(text)["subtitle_cues"], cues)
                else:
                    self.assertEqual(text.count(" --> "), 2)
                    self.assertNotIn("03,200", text)
                    self.assertNotIn("03.200", text)
                    self.assertIn("Перебивание", text)
