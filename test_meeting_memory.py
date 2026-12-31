import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from pysufler.meeting_memory import MeetingMemory, answer, prepare, overview_counts
from pysufler.memory_reports import export_report
from pysufler.memory_embeddings import VectorCache, allow_route, hybrid_rank, probe
from pysufler.memory_assistant import respond
from pysufler.memory_query import natural_filters
from pysufler.meeting_store import Library
from pysufler.streaming import CancellationToken


def fixture(library, i, phrase=None):
    meeting = library.create(f"Демонстрационная встреча {i}", ["file"])
    text = phrase or f"Анна обновит DEMO-{i+1} до пятницы."
    meeting.update(status="ready", duration=3, date=f"2026-03-{i%28+1:02}T09:00:00+00:00",
                   segments=[dict(speaker="Спикер", text=text, start=.5,end=2.5,at=.5)],
                   minutes={"actions":[dict(text=text, ref=1, owner="Анна",due="до пятницы")],
                            "decisions":[dict(text=text, ref=1)]})
    library.save(meeting)
    return meeting


class MeetingMemoryTests(unittest.TestCase):
    def test_conversational_yesterday_and_open_tasks(self):
        intent, filters = natural_filters({}, "Что мы обсуждали вчера?", today=date(2027, 1, 10))
        self.assertEqual((intent, filters["since"], filters["until"], filters["query"]),
                         ("discussion", "2027-01-09", "2027-01-09", ""))
        for question in ("Какие поручения остались открытыми?", "А какие поручения остались открытыми?"):
            intent, filters = natural_filters({}, question)
            self.assertEqual((intent, filters["kind"], filters["unfinished"], filters["query"]),
                             ("open_tasks", "task", True, ""))

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)
        self.lib = Library(self.path, {"active_profile_id":"demo"})
        self.memory = MeetingMemory(self.lib)
        self.token = CancellationToken()

    def test_conversational_project_query_groups_confirmed_citations(self):
        for i, project, owner in ((1, "Фонарь", "Анна"), (2, "Фонарь", "Анна"), (3, "Вектор", "Ирина")):
            fixture(self.lib, i, f"По проекту «{project}» {owner} подготовит резервную копию до пятницы.")
        self.memory.refresh(self.token)
        for row in self.memory.search({"kind": "task"})["items"]:
            self.memory.update(row["id"], {"confirmed": True, "status": "open", "revision": 1})
        question = "Подскажи, пожалуйста, кто готовит бэкап по итогам встречи по проекту «Фонарь»?"
        result, = self.memory.candidates({}, question)
        self.assertEqual(result["project"], "Фонарь")
        self.assertIn("Анна", result["text"])
        self.assertEqual(len(result["origins"]), 2)
        self.assertEqual(len(self.memory.search({"kind": "task"}, confirmed=True)["items"]), 3)
        for origin in result["origins"]:
            self.assertEqual(self.memory.source(origin["id"], 1)[1]["at"], .5)

    def test_multiple_meetings_and_current_assignment_keep_provenance(self):
        fixture(self.lib, 1, 'По проекту «Фонарь» Анна проверит QA-42 до среды.')
        fixture(self.lib, 2, 'По проекту «Фонарь» Ирина проверит QA-42 до пятницы.')
        fixture(self.lib, 3, 'По проекту «Вектор» Борис проверит QA-42 до четверга.')
        self.memory.refresh(self.token)
        tasks = self.memory.search({"kind": "task"})["items"]
        for row, owner, due in zip(tasks, ("Борис", "Ирина", "Анна"), ("2026-03-19", "2026-03-20", "2026-03-18")):
            self.memory.update(row["id"], {"confirmed": True, "status": "open", "revision": 1,
                                          "owner": owner, "due": due})
        with self.assertRaisesRegex(RuntimeError, "разным проектам"):
            self.memory.supersede(tasks[1]["id"], tasks[0]["id"])
        self.memory.supersede(tasks[2]["id"], tasks[1]["id"])
        question = 'Подскажи, кто теперь отвечает за QA-42 по проекту «Фонарь» и какой срок?'
        current, = self.memory.candidates({}, question)
        self.assertEqual((current["owner"], current["due"]), ("Ирина", "2026-03-20"))
        changes = self.memory.candidates({}, 'Что изменилось по поручению QA-42 на предыдущих встречах проекта «Фонарь»?')
        self.assertEqual({row["owner"] for row in changes}, {"Ирина", "Анна"})
        self.assertTrue(any(row["superseded_by"] for row in changes))

    def test_100_meetings_search_and_reindex(self):
        for i in range(100):
            fixture(self.lib, i)
        self.assertEqual(self.memory.refresh(self.token), 100)
        self.assertEqual(self.memory.refresh(self.token), 0)
        view = self.memory.search({"query":"DEMO-100", "kind":"task"})
        self.assertTrue(view["fts"])
        self.assertEqual(len(view["meetings"]), 100)
        self.assertEqual([r["task"] for r in view["items"]], ["DEMO-100"])
        self.assertFalse(self.memory.search({"kind":"task"}, confirmed=True)["items"])

    def test_confirm_edit_scope_restore_and_deletion(self):
        meta = fixture(self.lib, 7)
        self.memory.refresh(self.token)
        task, = self.memory.search({"kind":"task"})["items"]
        with self.assertRaises(RuntimeError):
            self.memory.update(task["id"], {"status":"done","revision":1})
        self.memory.update(task["id"], {"status":"open", "confirmed":True, "revision":1})
        self.memory.set_owner("Анна")
        self.assertEqual(prepare(self.memory,{})["open"][0]["due_date"], "")
        self.assertEqual(self.memory.source(task["id"], 1)[1]["at"], .5)
        backup = self.path / "copy.sqlite3"
        self.memory.backup(backup)
        self.memory.update(task["id"], {"status":"done","revision":2})
        self.memory.restore(backup)
        self.assertEqual(self.memory.search({"mine":True})["items"][0]["status"], "open")
        other = MeetingMemory(Library(self.path, {"active_profile_id":"demo","connection_scope":"work"}))
        with self.assertRaises(RuntimeError):
            other.restore(backup)
        self.assertFalse(other.search({})["items"])
        meta["segments"][0]["text"] = "Мария изучит отчёт."
        meta["minutes"] = None
        self.lib.save(meta)
        self.memory.refresh(self.token)
        self.assertFalse(self.memory.search({}, confirmed=True)["items"])
        with self.assertRaises(RuntimeError):
            self.memory.source(task["id"], 1)
        self.lib.discard(meta["id"])
        self.memory.refresh(self.token)
        self.assertFalse(self.memory.search({"query":"отчёт"})["items"])
        self.assertEqual(self.lib.read(meta["id"])["status"], "deleted")

    def test_decision_revision_keeps_both_sources_and_ask_uses_only_selected_ids(self):
        fixture(self.lib, 1, "Решили сохранить стенд DEMO-3.")
        fixture(self.lib, 2, "Решили заменить стенд DEMO-3.")
        self.memory.refresh(self.token)
        later, earlier = self.memory.search({"kind":"decision"})["items"]
        for record in (later, earlier):
            self.memory.update(record["id"], {"confirmed":True,"revision":1})
        self.memory.supersede(earlier["id"], later["id"])
        view = self.memory.related(earlier["id"])
        self.assertEqual(view["linked"][0]["id"], later["id"])
        self.assertEqual(len(view["history"]), 3)
        self.assertEqual(view["history"][0]["snapshot"]["event"], "superseded")
        change = self.memory.candidates({}, "Что изменилось по сравнению с прошлым совещанием?")
        self.assertEqual({r["id"] for r in change}, {earlier["id"], later["id"]})
        previous = self.memory.candidates({}, "Что решили на предыдущей встрече?")
        self.assertEqual([r["id"] for r in previous], [later["id"]])
        confirmed = self.memory.search({"kind":"decision"}, confirmed=True)["items"]
        with patch("pysufler.meeting_memory._generate", return_value='{"ids":[1,99,1]}') as request:
            result = answer({"llm_model":"test"}, "Что решили?", confirmed, self.token)
        self.assertEqual([r["id"] for r in result["items"]], [later["id"]])
        self.assertNotIn(earlier["text"], str(request.call_args))

    def test_regeneration_preserves_accepted_record_when_evidence_is_unchanged(self):
        meta = fixture(self.lib, 4)
        self.memory.refresh(self.token)
        original, = self.memory.search({"kind":"task"})["items"]
        self.memory.update(original["id"], {"confirmed":True,"revision":1,"status":"progress","owner":"Вера"})
        meta["title"] = "Уточнённое название"
        self.lib.save(meta)
        self.memory.refresh(self.token)
        row, = self.memory.search({"kind":"task"}, confirmed=True)["items"]
        self.assertEqual((row["owner"], row["status"], row["revision"]), ("Вера", "progress", 2))

    def test_dictionary_russian_inflection_and_exact_issue(self):
        fixture(self.lib, 0, "Анна обновит поисковый каталог DEMO-12, версия v2.1.0.")
        fixture(self.lib, 1, "Анна обновит поисковый каталог DEMO-120, версия v2.1.3.")
        self.memory.refresh(self.token)
        dictionary = [{"term":"поисковый каталог","variants":["ПКТ"],"kind":"system"}]
        result = self.memory.search({"kind":"task", "query":"ПКТ DEMO–12 v2.1.0", "owner":"анна"},
                                    vocabulary=dictionary)["items"]
        self.assertEqual([r["task"] for r in result], ["DEMO-12"])
        self.assertEqual(len(self.memory.search({"kind":"task","query":"Анной каталога"})["items"]), 2)

    def test_lexical_and_model_failures_are_distinguished(self):
        fixture(self.lib, 1, "Решили сохранить стенд DEMO-3.")
        self.memory.refresh(self.token)
        row, = self.memory.search({"kind":"decision"})["items"]
        self.assertEqual(self.memory.candidates({}, "Какой стенд для DEMO-3?"), [])
        self.assertTrue(self.memory.candidates({}, "Какой стенд для DEMO-3?", confirmed=False))
        self.memory.update(row["id"], {"confirmed":True, "revision":1})
        actual = self.memory.candidates({"kind":"decision"}, "Какой стенд для DEMO-3?")
        with patch("pysufler.meeting_memory._generate", return_value='{"ids":[]}'):
            result = answer({}, "Какой стенд для DEMO-3?", actual, self.token)
        self.assertEqual(result["status"], "empty_selection")
        self.assertEqual([r["id"] for r in result["items"]], [row["id"]])
        with patch("pysufler.meeting_memory._generate", return_value="Другой формат"):
            self.assertEqual(answer({}, "Какой стенд?", actual, self.token)["status"], "invalid_response")
        self.assertFalse(self.memory.candidates({}, "Какой радиус Плутона?"))

    def test_weekly_completion_needs_a_confirmed_transition_and_report_revision(self):
        fixture(self.lib, 1)
        fixture(self.lib, 2)
        self.memory.refresh(self.token)
        task, promise = self.memory.search({"kind":"task"})["items"]
        self.memory.update(task["id"], {"confirmed":True,"revision":1,"status":"done"})
        self.memory.update(promise["id"], {"confirmed":True,"revision":1,"status":"open"})
        today = date.today().isoformat()
        criteria = {"since":today,"until":today}
        report = prepare(self.memory, criteria, report=True)
        done, = report["completed"]
        self.assertEqual(done["id"], task["id"])
        self.assertEqual([r["id"] for r in report["open"]], [promise["id"]])
        output = self.path / "period.md"
        export_report(output, "md", report, criteria, period=True,
                      reviewed={"completed:"+task["id"]:done["revision"]}, comment="Уточнить на встрече.")
        self.assertIn("реплика 1 · 00:00:00", output.read_text("utf-8"))
        with self.assertRaises(RuntimeError):
            export_report(self.path/"stale.md", "md", report, criteria, period=True,
                          reviewed={"completed:"+task["id"]:1})

    def test_deadlines_and_reversible_review(self):
        for i in range(3):
            fixture(self.lib, i)
        self.memory.refresh(self.token)
        past = (date.today()-timedelta(days=2)).isoformat()
        future = (date.today()+timedelta(days=2)).isoformat()
        rows = self.memory.search({"kind":"task"})["items"]
        for row, due in zip(rows, (past, future, past+" или "+future)):
            self.memory.update(row["id"], {"confirmed":True,"revision":1,"due":due})
        counts = overview_counts(self.memory,{})
        self.assertEqual((counts["overdue"],counts["deadlines"]), (1,1))
        self.memory.update(rows[0]["id"], {"confirmed":False,"withdraw":True,"revision":2,"status":"pending"})
        self.assertEqual(overview_counts(self.memory,{})["overdue"], 0)
        revised = self.memory.related(rows[0]["id"])["history"]
        self.assertEqual([r["snapshot"]["status"] for r in revised], ["pending","open","pending"])

    def test_embeddings_rank_without_exposing_other_profiles(self):
        settings = {"url":"http://127.0.0.1:11434","model":"test-embedding"}
        self.memory.save_embeddings(**settings)
        self.assertTrue(self.memory.embeddings()["url"].endswith("/api/embed"))
        with self.assertRaises(RuntimeError):
            self.memory.save_embeddings("http://user@example.test", "model")
        work = MeetingMemory(Library(self.path, {"connection_scope":"work","active_profile_id":"demo"}))
        self.assertEqual(work.embeddings()["model"], "")
        with self.assertRaises(RuntimeError):
            allow_route(self.memory.embeddings(),"work",{"_work_gateway":True,"llm_url":"https://example.test/v1/chat/completions"})
        lexical = [{"id":"literal","text":"точное совпадение"}]
        pool = [{"id":"semantic","text":"близкий смысл"},{"id":"other","text":"другая запись"}]
        with patch("pysufler.memory_embeddings.http_events", side_effect=[
            [{"embeddings":[[1, 0]]}], [{"embeddings":[[1, 0],[-1, 0]]}],
        ]):
            result = hybrid_rank(self.memory.embeddings(), "запрос", lexical, pool, self.token)
        self.assertEqual([row["id"] for row in result], ["literal","semantic"])

    def test_openai_response_order_and_separate_bearer(self):
        settings={"url":"https://example.test/v1/embeddings","api":"openai","model":"small","key":"demo-value"}
        with patch("pysufler.memory_embeddings.http_events",return_value=[{"data":[{"index":0,"embedding":[1,2]}]}]) as call:
            self.assertEqual(probe(settings,self.token),2)
        self.assertEqual(call.call_args.args[1],{"Authorization":"Bearer demo-value"})
        with self.assertRaises(RuntimeError):
            allow_route({**settings,"url":"http://192.0.2.1/api/embed"},"personal",{})

    def test_vector_cache_reuses_then_removes_changed_evidence(self):
        fixture(self.lib, 7)
        self.memory.refresh(self.token)
        row, = self.memory.search({"kind":"decision"})["items"]
        self.memory.update(row["id"],{"confirmed":True,"revision":1})
        row, = self.memory.search({"kind":"decision"},confirmed=True)["items"]
        cache=VectorCache(self.lib)
        cfg={"url":"http://127.0.0.1/api/embed","model":"test"}
        with patch("pysufler.memory_embeddings.http_events",return_value=[{"embeddings":[[1,0]]}]) as events:
            hybrid_rank(cfg,"вопрос",[],[row],self.token,cache=cache)
            self.assertEqual(events.call_count,2)
            hybrid_rank(cfg,"вопрос",[],[row],self.token,cache=cache)
            self.assertEqual(events.call_count,3)
            self.memory.update(row["id"],{"revision":2,"text":"Уточнили исходную договорённость."})
            saved, = self.memory.search({"kind":"decision"},confirmed=True)["items"]
            hybrid_rank(cfg,"вопрос",[],[saved],self.token,cache=cache)
            self.assertEqual(events.call_count,5)

    def test_current_obligations_and_priority_of_review(self):
        old=fixture(self.lib,1)
        self.memory.refresh(self.token)
        self.assertEqual(self.memory.search({"queue":True})["items"][0]["kind"],"decision")
        self.assertEqual({r["kind"] for r in self.memory.search({"queue":True,"category":"task","meeting":old["id"]})["items"]},{"task"})
        row,=self.memory.search({"kind":"task"})["items"]
        self.memory.update(row["id"],{"confirmed":True,"revision":1})
        self.assertEqual(len(prepare(self.memory,{"since":"2026-03-20"})["open"]),1)

    def test_mixed_prefers_grounded_answer_and_suppresses_general_generation(self):
        m=fixture(self.lib,1,"Решили сохранить стенд DEMO-3.")
        self.memory.refresh(self.token)
        row,=self.memory.search({"kind":"decision"})["items"]
        self.memory.update(row["id"],{"confirmed":True,"revision":1})
        with patch("pysufler.meeting_memory._generate",return_value='{"ids":[1]}'), patch(
                "pysufler.memory_assistant._generate",return_value="Тестовый стенд используют для проверок.") as general:
            result=respond(self.memory,{},"personal","mixed","Что решили по DEMO-3?",[],self.token,lambda _:None)
        self.assertEqual(result["sources"][0]["meeting"],m["id"])
        self.assertIn("По памяти совещаний",result["text"])
        self.assertNotIn("Общие знания модели",result["text"])
        general.assert_not_called()

    def test_mixed_without_evidence_uses_only_useful_general_answer(self):
        with patch("pysufler.memory_assistant._generate",return_value="Тестовый стенд используют для проверок."):
            result = respond(self.memory,{},"personal","mixed","Зачем тестируют?",[],self.token,lambda _:None)
        self.assertIn("Общие знания модели",result["text"])
        self.assertFalse(result["sources"])
        with patch("pysufler.memory_assistant._generate",return_value="У меня нет доступа к записи встречи."):
            empty = respond(self.memory,{},"personal","mixed","Что решили?",[],self.token,lambda _:None)
        self.assertNotIn("Общие знания модели",empty["text"])
        self.assertEqual(empty["status"],"unavailable")

    def test_embedding_index_resumes_without_reindexing_saved_batches(self):
        from pysufler.memory_embeddings import index
        from pysufler.streaming import GenerationCancelled
        cache=VectorCache(self.lib)
        self.lib.root.mkdir(parents=True,exist_ok=True)
        route={"url":"http://127.0.0.1/api/embed","model":"test"}
        pool=[{"id":str(i),"text":str(i),"revision":1} for i in range(18)]
        token=self.token
        signals=[]
        def fake(_route,texts,_token):
            import numpy as np
            return np.tile([1.0,0.0],(len(texts),1))
        def stop_if_second(progress):
            signals.append(progress)
            if len(signals)==2:
                token.cancel()
                token.check()
        with patch("pysufler.memory_embeddings._vectors",side_effect=fake) as run:
            with self.assertRaises(GenerationCancelled):
                index(route,pool,token,cache,stop_if_second)
            self.assertEqual(cache.status(route,pool),{"indexed":16,"total":18})
            run.reset_mock()
            self.assertEqual(index(route,pool,CancellationToken(),cache,lambda _:None),{"indexed":18,"total":18})
            self.assertEqual([len(x.args[1]) for x in run.call_args_list],[1,2])
