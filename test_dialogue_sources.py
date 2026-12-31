import threading
import unittest
from unittest.mock import Mock

from pysufler import dialogue_sources as sources
from pysufler.memory_assistant import respond
from pysufler.streaming import CancellationToken, GenerationCancelled


class DialogueSourcesTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.access = Mock()
        self.route = Mock()
        self.report = Mock()
        self.token = CancellationToken()
        self.tool = {"operation": "jira_issue", "connection": "Тест Jira", "inputSchema": {
            "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}}
        self.access.allows.return_value = True
        self.route.call.return_value = {"structuredContent": {"key": "QA-42", "status": "Открыта"}}
        self.store.candidates.return_value = [
            {"id":"old", "meeting":"one", "kind":"task", "task":"QA-42", "text":"В плане на четверг",
             "day":"2026-03-05", "confirmed":True, "superseded_by":"new"},
            {"id":"new", "meeting":"two", "kind":"task", "task":"QA-42", "text":"Перенесено на пятницу",
             "day":"2026-03-06", "confirmed":True},
            {"text":"Не принято", "day":"2026-03-07", "confirmed":False},
        ]

    def collect(self, question, *, enabled=True, context=(), **options):
        return sources.collect(question, self.token, self.report, context=list(context), turns=[],
                               store=self.store, vocabulary=[], access=self.access, tools=[self.tool],
                               route=self.route, focus="", length="normal", enabled=enabled, **options)

    def test_ordinary_talk_and_ungranted_source(self):
        self.assertNotIn("prompt", self.collect("Что такое Jira?"))
        self.assertIn("включите доступ", self.collect("Проверь статус QA-42", enabled=False)["local"])
        self.access.allows.return_value = False
        answer = self.collect("Проверь статус QA-42")
        self.assertIn("Не удалось подтвердить", answer["local"])
        self.route.call.assert_not_called()
        self.store.refresh.assert_not_called()

    def test_history_and_live_result_share_one_context(self):
        result = self.collect("Сверь прошлые протоколы и текущий статус Jira QA-42")
        self.assertIn('"superseded": true', result["prompt"])
        self.assertIn("2026-03-06", result["prompt"])
        self.assertNotIn("Не принято", result["prompt"])
        self.assertIn("Открыта", result["prompt"])
        self.assertEqual(self.route.call.call_args.args[1], {"key": "QA-42"})
        self.assertTrue(self.store.candidates.call_args.kwargs["confirmed"])

    def test_conflicting_task_has_the_same_local_summary_in_text_and_voice(self):
        prototype = {"kind": "task", "confirmed": True, "project": "Фонарь", "status": "open",
                     "day": "2026-03-05", "text": "Подготовить копию", "due": "", "due_date": ""}
        self.store.candidates.return_value = [
            dict(prototype, id="a", meeting="one", task="QA-42", owner="Анна"),
            dict(prototype, id="b", meeting="two", task="QA-42", owner="Мария"),
            dict(prototype, id="c", meeting="two", task="QA-43", owner="Борис", text="Проверить журнал"),
        ]
        question = "Какие поручения остались открытыми?"
        voice = self.collect(question, intent_override="memory")
        text = respond(self.store, {}, {}, "memory", question, [], self.token, Mock(), llm_allowed=False)
        self.assertEqual(voice["local"], text["text"])
        self.assertEqual(voice["local"].count("QA-42"), 1)
        self.assertIn("Версия 1. [M1]", voice["local"])
        self.assertIn("Версия 2. [M2]", voice["local"])
        self.assertIn("[M3] Проверить журнал", voice["local"])
        self.assertNotIn("prompt", voice)

    def test_ambiguity_does_not_send_query(self):
        context = [{"text": "QA-42 и QA-43 проверяются."}]
        self.assertIn("Уточните", self.collect("Какой статус?", context=context)["local"])
        self.route.call.assert_not_called()

    def test_cancel_reaches_tool_and_excludes_late_evidence(self):
        cancelled = threading.Event()
        def wait_for_cancel(tool, arguments, child, **kwargs):
            self.token.cancel()
            if child.event.wait(1):
                cancelled.set()
            return {"structuredContent": {"status": "Запоздалый результат"}}
        self.route.call.side_effect = wait_for_cancel
        with self.assertRaises(GenerationCancelled):
            self.collect("Проверь статус QA-42")
        self.assertTrue(cancelled.wait(1))
        self.assertNotIn("sources", [call.args[0] for call in self.report.call_args_list])

    def test_unavailable_source_cannot_be_replaced_with_assumption(self):
        self.route.call.side_effect = RuntimeError("offline")
        result = self.collect("Проверь статус QA-42")
        self.assertIsNotNone(result.get("local"))
        self.assertNotIn("prompt", result)

    def test_modes_adapt_to_explicit_request(self):
        self.assertEqual(sources.answer_length("Объясни подробно", "brief"), "detailed")
        self.assertEqual(sources.answer_length("Коротко напомни", "natural"), "brief")
        self.assertEqual(sources.answer_length("Как это устроено?", "natural"), "normal")

    def test_auto_routes_explicit_sources_and_keeps_actions_separate(self):
        classify = sources.automatic_source
        self.assertEqual(classify("Что такое Jira?"), "llm")
        self.assertEqual(classify("Что согласовали в предыдущих встречах?"), "memory")
        self.assertEqual(classify("Что мы обсуждали вчера?"), "memory")
        self.assertEqual(classify("Какие поручения остались открытыми?"), "memory")
        self.assertEqual(classify("Что изменилось по этому проекту?"), "memory")
        self.assertEqual(classify("Когда следующая встреча и что нужно к ней подготовить?"), "preparation")
        self.assertEqual(classify("А какой срок?", memory_followup=True), "memory")
        self.assertEqual(classify("Что указано во вложении?"), "documents")
        self.assertEqual(classify("А кто отвечает?", document_followup=True), "documents")
        self.assertEqual(classify("Найди договор в истории разговоров"), "history")
        self.assertEqual(classify("Проверь статус Jira QA-42"), "external")
        self.assertEqual(classify("Поменяй Jira QA-42"), "action")
        self.assertEqual(classify("Измени Jira QA-42"), "action")

    def test_calendar_keeps_local_reply_separate_from_opted_in_workspace(self):
        lookup = Mock(return_value=("Встреча в 10:30", [{"kind": "calendar", "ref": "K1", "text": "10:30"}]))
        local = self.collect("Что в календаре сегодня?", calendar=lookup)
        self.assertEqual(local["local"], "Встреча в 10:30")
        self.assertNotIn("prompt", local)
        evidence = self.collect("Что в календаре сегодня?", calendar=lookup, workspace=True)
        self.assertIn("K1", evidence["prompt"])
        self.route.call.assert_not_called()
        self.store.refresh.assert_not_called()
