"""Synthetic Stage 4 acceptance tests. Run with python -m unittest test_meeting_stage4."""

import json
import unittest

from pysufler.meeting import MeetingContext


class MeetingDetectionTest(unittest.TestCase):
    def test_synthetic_precision_recall_and_types(self):
        examples = (
            ("Как получить доступ к журналу?", "direct"),
            ("Кто отвечает за интеграцию", "direct"),
            ("Какой срок согласования", "direct"),
            ("Сколько будет стоить поддержка?", "direct"),
            ("До какого числа принимаем замечания?", "direct"),
            ("Успеем довести релиз до пятницы?", "direct"),
            ("Можно ли перенести встречу", "direct"),
            ("Где посмотреть отчёт за прошлую неделю?!", "direct"),
            ("Подскажите, пожалуйста, где лежит отчёт.", "indirect"),
            ("Расскажите о порядке согласования", "indirect"),
            ("Не могли бы вы", None),
            ("Не могли бы объяснить, откуда расхождение?", "indirect"),
            ("Не могли бы вы объяснить причину задержки", "indirect"),
            ("Можете, пожалуйста, уточнить стоимость", "indirect"),
            ("Не подскажете, где журнал", "indirect"),
            ("Хотелось бы понять, почему задержали поставку.", "indirect"),
            ("Проверьте, пожалуйста, дату поставки", "indirect"),
            ("Мы уточнили, когда будет готов отчёт.", None),
            ("Я не знаю, как это работает?", None),
            ("Он спросил: где лежит отчёт?", None),
            ("«Кто ответственный за релиз?»", None),
            ("Как только получим ответ, сообщим.", None),
            ("Когда закончим, отправим письмо.", None),
            ("Что касается бюджета, обсудим позже.", None),
            ("Итак, как правило, начинаем с проверки.", None),
            ("Как минимум одну заявку мы закроем.", None),
            ("Как-то решили эту проблему.", None),
            ("Коллеги, меня слышно?", None),
            ("Хорошо, есть вопросы?", None),
            ("Спасибо, что подключились?", None),
            ("Кто бы мог подумать?", None),
            ("Подскажите, пожалуйста", None),
            ("Как нам", None),
            ("Что мы будем?", None),
            ("Как настроить…", None),
            ("Можно подробнее?", None),
            ("Как согласовать бюджет? План готов.", "direct"),
        )
        tp = fp = fn = 0
        for sample, expected in examples:
            found = MeetingContext().ingest(sample, "sys", final=True)
            actual = found[0]["kind"] if found else None
            tp += actual is not None and expected is not None
            fp += actual is not None and expected is None
            fn += actual is None and expected is not None
            with self.subTest(sample=sample):
                self.assertEqual(len(found), int(expected is not None))
                self.assertEqual(actual, expected)
        precision, recall = tp / (tp + fp), tp / (tp + fn)
        print(f"\nSynthetic detection n={len(examples)} TP={tp} FP={fp} FN={fn} "
              f"precision={precision:.1%} recall={recall:.1%}")

    def test_multiple_questions_with_abbreviation_and_decimal(self):
        meeting = MeetingContext()
        found = meeting.ingest("Назовите адрес в г. Москве. Почему тариф 2.5 руб.? Что дальше?",
                               "mixed", final=True)
        self.assertEqual([row["kind"] for row in found], ["indirect", "direct", "followup"])
        self.assertEqual(found[2]["followup_to"], found[1]["id"])
        self.assertTrue(all(row["source"] == "mixed" for row in found))

    def test_followups_bind_to_the_recent_question_and_may_repeat_in_a_new_thread(self):
        meeting = MeetingContext()
        found = meeting.ingest("Кто согласует поставку? А почему? А почему? Можно подробнее?",
                               "sys", final=True)
        self.assertEqual([row["kind"] for row in found], ["direct", "followup", "followup"])
        self.assertEqual([row["followup_to"] for row in found],
                         [None, found[0]["id"], found[1]["id"]])
        meeting.new_capture()
        other = meeting.ingest("Как обновить документацию? А почему?", "mic", final=True)
        self.assertEqual(other[1]["followup_to"], other[0]["id"])

    def test_cross_capture_dedup_near_match_and_recent_window(self):
        meeting = MeetingContext()
        original, = meeting.ingest("Как нам запустить тесты?", "sys", final=True)
        meeting.finish(original["id"], "answered", "Через unittest.")
        meeting.new_capture()
        self.assertEqual(meeting.ingest("Коллеги, как запустить тесты, пожалуйста?", "mic", True), [])
        meeting.new_capture()
        different, = meeting.ingest("Как запустить сборку?", "mic", True)
        self.assertNotEqual(different["id"], original["id"])
        meeting.new_capture()
        repeat, = meeting.ingest("Как запустить тесты?", "mixed", True)
        self.assertGreater(repeat["id"], different["id"])


class MeetingIngestTest(unittest.TestCase):
    def test_stable_live_sentence_replays_and_final_correction(self):
        meeting = MeetingContext()
        initial = "Как собрать проект?"
        self.assertEqual(meeting.ingest(initial, "sys"), [])
        self.assertEqual(meeting.ingest(initial, "sys"), [])
        self.assertEqual(meeting.ingest("Проект соберём. Кто проверит результат?", "sys"), [])
        stable, = meeting.ingest("Проект соберём. Кто проверит результат? После созвона", "sys")
        self.assertEqual(stable["text"], "Кто проверит результат?")
        self.assertEqual(stable["source"], "sys")
        self.assertEqual(meeting.ingest("Коллеги, проект соберём. Кто проверит результат?", "sys", True), [])
        self.assertEqual(meeting.ingest("Как собрать проект?", "sys", True), [])
        self.assertNotIn(initial, meeting.context())
        self.assertIn("Коллеги, проект соберём.", meeting.context())

    def test_independent_sources_and_flush_without_punctuation(self):
        meeting = MeetingContext()
        self.assertEqual(meeting.ingest("Как запустить", "mic"), [])
        self.assertEqual(meeting.ingest("Кто готовит отчёт", "sys"), [])
        self.assertEqual(meeting.ingest("Как запустить тесты", "mic"), [])
        mic, = meeting.flush("mic")
        self.assertEqual((mic["text"], mic["source"]), ("Как запустить тесты", "mic"))
        self.assertEqual(meeting.flush("mic"), [])
        sys, = meeting.flush()
        self.assertEqual(sys["source"], "sys")
        extra, = meeting.ingest("Как запустить тесты? Где посмотреть результат?", "mic", True)
        self.assertEqual(extra["text"], "Где посмотреть результат?")
        self.assertEqual(meeting.flush(), [])

    def test_live_continues_after_flush_with_no_punctuation_added(self):
        meeting = MeetingContext()
        meeting.ingest("Где проверить отчёт", "sys")
        self.assertEqual(len(meeting.flush()), 1)
        found, = meeting.ingest("Где проверить отчёт Кто ответственный за проверку?", "sys", True)
        self.assertEqual(found["text"], "Кто ответственный за проверку?")

    def test_shrinking_snapshot_and_empty_final_do_not_commit_stale_preview(self):
        meeting = MeetingContext()
        meeting.ingest("Коллеги, нам нужно решить одну задачу. Как закрыть заявку?", "mixed")
        meeting.ingest("Коллеги, нам нужно решить одну задачу.", "mixed")
        self.assertEqual(meeting.ingest("", "mixed", True), [])
        self.assertNotIn("Как закрыть заявку", meeting.context())
        self.assertEqual(meeting.public()["status"], "idle")

    def test_new_capture_keeps_finished_turns_and_discards_unfinished_preview(self):
        meeting = MeetingContext()
        first, = meeting.ingest("Когда поставка?", "sys", True)
        meeting.ingest("Как запустить черновик", "mic")
        meeting.new_capture()
        self.assertEqual(meeting.flush(), [])
        followup, = meeting.ingest("А сроки?", "sys", True)
        self.assertEqual(followup["followup_to"], first["id"])
        self.assertNotIn("черновик", meeting.context())

    def test_sliding_snapshot_does_not_repeat_old_question_or_match_a_cut_fragment(self):
        meeting = MeetingContext(max_text_chars=58, max_questions=2)
        text = "Когда отчёт?"
        meeting.ingest(text, "sys")
        text += " Перенос согласован."
        self.assertEqual(len(meeting.ingest(text, "sys")), 1)
        count = 0
        for _ in range(20):
            text += " Обсудили, как закрыть заявку?"
            count += len(meeting.ingest(text, "sys"))
        text += " Конец. Кто ответственный?"
        new = meeting.ingest(text, "sys", True)
        self.assertEqual(count, 0)
        self.assertEqual([row["text"] for row in new], ["Кто ответственный?"])


class MeetingStateTest(unittest.TestCase):
    def test_public_queue_status_copies_and_context(self):
        meeting = MeetingContext()
        self.assertEqual(meeting.public(), {"mode": "manual", "status": "idle", "questions": [], "summary": ""})
        meeting.mode = "auto"
        meeting.ingest("Подскажите, где список", "mic")
        self.assertEqual(meeting.public()["status"], "listening")
        first, second = meeting.ingest("Где список задач? Кто ответственный?", "mic", True)
        first["status"] = "modified"
        self.assertEqual(meeting.next_question()["status"], "pending")
        self.assertEqual(meeting.next_question()["id"], first["id"])
        self.assertTrue(meeting.finish(first["id"], "running"))
        self.assertEqual(meeting.public()["status"], "running")
        self.assertEqual(meeting.next_question()["id"], second["id"])
        sources = [{"title": "Протокол", "url": "https://example.test/notes"}]
        self.assertTrue(meeting.finish(first["id"], "answered", "В протоколе.", sources))
        sources[0]["title"] = "changed"
        public = meeting.public()
        self.assertEqual(public["mode"], "auto")
        self.assertEqual(public["questions"][0]["sources"][0]["title"], "Протокол")
        json.dumps(public)
        public["questions"][0]["sources"].clear()
        self.assertTrue(meeting.public()["questions"][0]["sources"])
        self.assertFalse(meeting.finish(9999, "error"))
        for id in (first["id"], second["id"]):
            meeting.add_tool_result("lookup", f"Результат {id}", id)
        self.assertIn("В протоколе.", meeting.context())
        self.assertIn("Результат 2", meeting.context())
        meeting.finish(second["id"], "skipped")
        self.assertIsNone(meeting.next_question())
        self.assertEqual(meeting.public()["status"], "idle")

    def test_one_capture_bounds_turns_questions_answers_tools_and_summary(self):
        meeting = MeetingContext(max_turns=2, max_questions=2, max_answers=1, max_tool_results=1,
                                 max_summary_chars=80, max_text_chars=200, max_context_chars=500)
        meeting.ingest("Начало встречи. Первый пункт. Второй пункт.", "mixed")
        meeting.flush()
        self.assertIn("Начало встречи.", meeting.public()["summary"])
        text = "Начало встречи. Первый пункт. Второй пункт."
        for name in ("альфа", "бета", "гамма"):
            text += f" Где отчёт {name}?"
            row, = meeting.ingest(text, "mixed") + meeting.flush()
            meeting.finish(row["id"], "answered", f"Ответ {name}")
            meeting.add_tool_result("lookup", f"Данные {name}", row["id"])
        state = meeting.public()
        context = meeting.context()
        self.assertEqual(len(state["questions"]), 2)
        self.assertIn("Второй пункт.", state["summary"])
        self.assertLessEqual(len(state["summary"]), 80)
        self.assertLessEqual(len(context), 500)
        self.assertIn("Ответ гамма", context)
        self.assertIn("Данные гамма", context)
        self.assertNotIn("Ответ бета", context)
        self.assertNotIn("Данные бета", context)
        self.assertIsNone(meeting.next_question())


if __name__ == "__main__":
    unittest.main()
