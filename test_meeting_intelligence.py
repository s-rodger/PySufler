import tempfile
import unittest
from pathlib import Path

from pysufler import copilot
from pysufler.meeting import MeetingContext
from pysufler.meeting_intelligence import LiveMeeting, MAX_EVENTS, MAX_TURNS, archived_events, extract, task_ids
from pysufler.meeting_memory import MeetingMemory
from pysufler.meeting_store import Library
from pysufler.profiles import ProfileStore
from pysufler.streaming import CancellationToken


class MeetingIntelligenceTest(unittest.TestCase):
    def test_literal_event_types_distinguish_proposal_from_decision(self):
        examples = [
            ("Тема: запасная площадка.", "topic"),
            ("Анна предложила использовать запасную площадку до пятницы.", "proposal"),
            ("Решили использовать запасную площадку для DEMO-12.", "decision"),
            ("Анна подготовит расписание до пятницы по DEMO-12.", "action"),
            ("Анна подготовит расписание до пятницы по DEMO-12.", "deadline"),
            ("Сколько будет мест в учебной группе?", "question"),
            ("Блокер: не работает резервный сервер.", "blocker"),
        ]
        for text, kind in examples:
            with self.subTest(kind=kind):
                self.assertIn(kind, [row["kind"] for row in extract(text)])
        self.assertNotIn("decision", [row["kind"] for row in extract("Не согласовали перенос.")])
        self.assertNotIn("action", [row["kind"] for row in extract("Если успеем, Анна подготовит черновик.")])
        self.assertNotIn("blocker", [row["kind"] for row in extract("Блокер устранён.")])
        self.assertEqual(task_ids("DEMO-12 OPS-42 team/app#23 team/site/-/issues/9", ("DEMO",)),
                         ["DEMO-12", "team/app#23", "team/site#9"])

    def test_ingest_revision_invalidates_previous_live_fact(self):
        meeting = MeetingContext()
        meeting.new_capture(10)
        old = "Решили использовать основной стенд."
        meeting.ingest(old, "mic", ranges=((0, len(old), (11.5, 14)),))
        meeting.flush()
        live = meeting.intelligence
        item, = live.view()["events"]
        self.assertEqual(item["ref"]["at"], 1.5)
        live.confirm(item["id"], True)
        self.assertTrue(live.view()["events"][0]["confirmed"])
        text = "Не решили, какой стенд использовать."
        meeting.ingest(text, "mic", final=True, ranges=((0, len(text), (11.5, 14)),))
        self.assertFalse(any(row["kind"] == "decision" for row in live.view()["events"]))
        self.assertNotIn(item["id"], live.confirmed)
        with self.assertRaises(RuntimeError):
            live.confirm(item["id"], True)

    def test_adjacent_evidence_preserves_separate_proposals_and_suppresses_subordinate_clause(self):
        examples = [
            ("Следующая тема.", "Резервирование учебного канала."),
            ("Ольга предложила выполнить замер", "после переключения на резервный узел."),
            ("Ольга предложила выполнить замер", "перед сверкой резервной копии."),
            ("Когда обновление завершится,", "откроется страница проверки."),
        ]
        segments = []
        live = LiveMeeting()
        live.start(0)
        for pair, texts in enumerate(examples):
            for i, text in enumerate(texts):
                position = pair*15+i*2
                index = len(segments)
                segments.append({"text": text, "speaker": "speaker-x", "start": position, "end": position+1.9})
                live.add((1, "mic", index), index+1, text, (position, position+1.9))
        archived = archived_events({"duration": 90, "segments": segments})
        for events in (live.view()["events"], archived):
            self.assertEqual([e["kind"] for e in events], ["topic", "proposal", "proposal"])
            self.assertIn("Резервирование учебного канала", events[0]["ref"]["quote"])
            self.assertIn("резервный узел", events[1]["text"])
            self.assertIn("резервной копии", events[2]["text"])
            self.assertEqual(events[1]["ref"]["at"], 15)
        self.assertEqual(archived[2]["ref"]["indices"], [4, 5])
        self.assertEqual(extract("Когда переключимся, как проверить результат?")[0]["kind"], "question")
        self.assertEqual(extract("Как открыть панель, если сломалась кнопка?")[0]["kind"], "question")
        self.assertEqual(extract("Следующая тема. Маршрутизация.")[0]["text"], "Маршрутизация")

    def test_no_context_link_across_speakers_or_a_long_pause(self):
        meta = {"duration": 90, "segments": [
            {"text":"Тема.", "speaker":"a", "start":2, "end":3},
            {"text":"Обновление драйвера.", "speaker":"b", "start":3, "end":5},
            {"text":"Тема.", "speaker":"b", "start":10, "end":11},
            {"text":"План открытия.", "speaker":"b", "start":16, "end":20},
        ]}
        self.assertFalse(archived_events(meta))

    def test_quick_questions_role_followup_and_five_minute_window(self):
        live = LiveMeeting()
        live.start(100)
        turns = [
            (100, "Тема: резервный стенд."),
            (105, "Жанна подготовит стенд по DEMO-12 до пятницы."),
            (110, "Требуется передать материалы, ответственный: координатор."),
            (115, "Сколько мест в пилоте DEMO-12?"),
            (121, "Артём предложил перенести проверку."),
            (430, "Тема: проверка доступа."),
            (435, "Решили проверять по инструкции."),
        ]
        for index, (at, text) in enumerate(turns):
            live.add((1, "mic", index), index+1, text, (at, at+2))
        kind, rows, _ = live.quick("Что поручили мне?", "Жанна")
        self.assertEqual([row["owner"] for row in rows], ["Жанна"])
        self.assertEqual(live.quick("Какие поручения назначены мне?", "Жанна")[0], "mine")
        self.assertEqual(live.quick("Что осталось нерешённым?", "")[0], "question")
        self.assertEqual(live.quick("Что мы уже обсудили?", "")[0], "discussed")
        self.assertIn(rows[0]["ref"]["id"], {row["id"] for row in live.view()["recent"]})
        self.assertEqual(live.quick("Подробнее?", "Жанна", kind)[0], kind)
        self.assertEqual(live.quick("Что поручили мне?", "", role="координатор")[1][0]["owner"], "координатор")
        self.assertEqual(live.quick("Кто предложил это решение?", "")[1][0]["owner"], "Артём")
        self.assertEqual(len(live.quick("О чём говорили последние пять минут?", "")[1]), 2)
        self.assertIsNone(live.quick("Что решили на прошлой встрече?", ""))
        self.assertEqual(live.view()["topic"]["text"], "проверка доступа")
        live.select("DEMO-12")
        self.assertEqual(len(live.view()["mentions"]), 2)
        live.select("")
        self.assertEqual(live.view()["mentions"], [])

    def test_long_rolling_state_and_late_duplicate_remain_bounded(self):
        live = LiveMeeting()
        live.start(0)
        for index in range(1500):
            live.add((1, "sys", index), index+1, f"Решили проверить учебную сборку {index}.", (index*3, index*3+2))
        self.assertEqual(len(live.turns), MAX_TURNS)
        self.assertEqual(len(live.digest), MAX_EVENTS)
        self.assertEqual(len(live.view()["events"]), MAX_EVENTS)
        at = 1499*3
        live.add((1, "mic", 1500), 1501, "Решили проверить учебную сборку 1499.", (at, at+2))
        self.assertEqual(sum(row["text"].endswith("1499.") for row in live.view()["events"]), 1)

    def test_archived_review_has_real_ref_and_index_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Library(Path(tmp), {"active_profile_id": "test-intelligence", "connection_scope": "personal"})
            meta = lib.create("Синтетическое совещание", ["mic"])
            text = "Решили использовать резервный стенд."
            meta.update(status="ready", duration=40, segments=[
                {"text": text, "speaker": "Спикер А", "start": 10, "end": 13, "at": 10},
                {"text": "Анна подготовит отчёт до пятницы.", "speaker": "", "start": 14, "end": 17, "at": 14},
            ], minutes={"decisions": [{"text": text, "ref": 1}]})
            selected = archived_events(meta)[0]
            self.assertEqual(selected["ref"]["at"], 10)
            self.assertEqual(selected["ref"]["speaker"], "")
            meta["intelligence_approved"] = [selected["id"]]
            lib.save(meta)
            memory = MeetingMemory(lib)
            for _ in range(2):
                memory.refresh(CancellationToken())
                row, = memory.search({"kind": "decision"}, confirmed=True)["items"]
                self.assertEqual(row["refs"][0]["quote"], text)
            memory.update(row["id"], {"confirmed": False, "status": "pending", "revision": row["revision"], "withdraw": True})
            meta["title"] += " · уточнено"
            lib.save(meta)
            memory.refresh(CancellationToken())
            self.assertFalse(memory.search({"kind": "decision"}, confirmed=True)["items"])
            self.assertEqual(len(memory.search({"kind": "decision"})["items"]), 1)

    def test_profile_identity_fields_do_not_bleed_into_another_profile(self):
        profiles = ProfileStore()
        a = profiles.create("Учебный")
        b = profiles.create("Рабочий", scope="work")
        profiles.update(a, {"meeting_owner": " Тестов  Тест ", "meeting_role": "координатор",
                            "meeting_task_prefixes": "demo, test"})
        first = profiles.runtime_settings({}, a)
        second = profiles.runtime_settings(first, b)
        self.assertEqual(first["meeting_owner"], "Тестов Тест")
        self.assertEqual(first["meeting_task_prefixes"], "DEMO, TEST")
        self.assertFalse(second["meeting_owner"] or second["meeting_role"] or second["meeting_task_prefixes"])

    def test_gitlab_status_requires_exact_project_and_issue(self):
        schema = {"type": "object", "properties": {"project_id": {"type": "string"}, "issue_iid": {"type": "integer"}},
                  "required": ["project_id", "issue_iid"]}
        tool = {"operation": "gitlab_issue", "inputSchema": schema}
        self.assertEqual(copilot.plan([tool], "Статус задачи team/app#23")[0][1],
                         {"project_id": "team/app", "issue_iid": 23})
        self.assertEqual(copilot.plan([tool], "Статус задачи #23"), [])
