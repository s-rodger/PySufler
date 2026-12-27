import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pysufler.meeting_memory import MeetingMemory, answer, prepare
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
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)
        self.lib = Library(self.path, {"active_profile_id":"demo"})
        self.memory = MeetingMemory(self.lib)
        self.token = CancellationToken()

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
        self.assertEqual(len(view["history"]), 2)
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
