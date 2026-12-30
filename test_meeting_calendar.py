import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from pathlib import Path

from pysufler.meeting_calendar import CalendarStore, IcsSource, conference_url, platform_for
from pysufler.meeting_store import Library, Recorder
from pysufler.meeting_memory import MeetingMemory, prepare_event
from pysufler.streaming import CancellationToken


def calendar(*events):
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Synthetic QA//EN\r\n" +
            "\r\n".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT" for event in events) +
            "\r\nEND:VCALENDAR\r\n").encode()


class CalendarTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.path = self.root / "fixture.ics"
        self.now = datetime(2026, 12, 30, tzinfo=timezone.utc)

    def test_timezone_folded_text_invitees_and_conference_query(self):
        self.path.write_bytes(calendar("UID:synthetic-1\r\nDTSTART;TZID=Europe/Moscow:20261231T143000\r\n"
                                       "DTEND;TZID=Europe/Moscow:20261231T153000\r\nSUMMARY:Новая\r\n  встреча\r\n"
                                       "ATTENDEE;CN=\"Иван, QA\":mailto:synthetic@example.invalid\r\n"
                                       "CONFERENCE;VALUE=URI:https://zoom.us/j/42?pwd=synthetic"))
        event, = IcsSource(self.path, now=self.now).events()
        self.assertEqual(event.start, "2026-12-31T14:30:00+03:00")
        self.assertEqual(event.end, "2026-12-31T15:30:00+03:00")
        self.assertEqual(event.title, "Новая встреча")
        self.assertEqual(event.invitees, ("Иван, QA",))
        self.assertEqual(event.platform, "Zoom")
        self.assertTrue(event.url.endswith("?pwd=synthetic"))
        self.assertNotIn("url", event.public())

    def test_recurrence_exclusion_move_cancel_and_all_day(self):
        self.path.write_bytes(calendar(
            "UID:series\r\nDTSTART:20261230T100000Z\r\nDTEND:20261230T103000Z\r\n"
            "RRULE:FREQ=DAILY;COUNT=4\r\nEXDATE:20261231T100000Z\r\nSUMMARY:Синтетическое совещание\r\n"
            "DESCRIPTION:Звонок https://meet.google.com/abc-defg-hij",
            "UID:series\r\nRECURRENCE-ID:20270101T100000Z\r\nDTSTART:20270101T110000Z",
            "UID:series\r\nRECURRENCE-ID:20270102T100000Z\r\nSTATUS:CANCELLED",
            "UID:allday\r\nDTSTART;VALUE=DATE:20261231\r\nSUMMARY:Весь день"))
        rows = IcsSource(self.path, now=self.now).events()
        self.assertEqual([x.start for x in rows], ["2026-12-30T10:00:00+00:00", "2026-12-31", "2027-01-01T11:00:00+00:00"])
        self.assertTrue(rows[1].allDay)
        self.assertEqual(rows[2].url, rows[0].url)

    def test_profile_separation_and_invitees_separate_from_speakers(self):
        self.path.write_bytes(calendar("UID:synthetic-1\r\nDTSTART:20261231T100000Z\r\nSUMMARY:Проверка\r\n"
                                       "ATTENDEE;CN=Приглашённый:mailto:test@example.invalid"))
        local = Library(self.root, {"active_profile_id":"one","connection_scope":"personal"})
        other = Library(self.root, {"active_profile_id":"two","connection_scope":"work"})
        store = CalendarStore(local)
        from pysufler.streaming import CancellationToken
        self.assertEqual(store.import_file(self.path, CancellationToken()), 1)
        self.assertEqual(CalendarStore(other).events(), [])
        event, = store.events()
        recorder = Recorder(local, event.title, {"sys"}, "wav", calendar=event.public())
        meta = recorder.finish()
        self.assertEqual(tuple(meta["calendar"]["invitees"]), ("Приглашённый",))
        self.assertEqual(meta["participants"], [])
        self.assertEqual(meta["segments"], [])
        store.clear()
        self.assertEqual(store.events(), [])
        self.assertEqual(local.read(meta["id"])["calendar"]["title"], "Проверка")
        self.assertTrue(self.path.is_file())

    def test_preparation_links_series_and_separates_conflicts_and_unconfirmed_facts(self):
        events = IcsSource.parse(calendar(
            "UID:demo\r\nDTSTART:20270107T100000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Приёмка Маяка"),
            now=self.now)
        first, second, target = events
        token = CancellationToken()
        lib = Library(self.root, {"active_profile_id": "one"})
        foreign = Library(self.root, {"active_profile_id": "two"})
        def add(library, event, title, owner, due, delta):
            task = f"{owner} сверит отчёт DEMO-12."
            meta = library.create(title, ["file"], calendar=event.public())
            when = datetime.fromisoformat(target.start) + timedelta(days=delta)
            meta.update(date=when.isoformat(), status="ready", duration=20, segments=[
                {"text":task,"speaker":"Спикер","start":0,"end":3},
                {"text":"Кто повторит замер?","speaker":"Спикер","start":4,"end":7},
            ], minutes={"actions":[{"text":task,"owner":owner,"due":due,"ref":1}],
                        "questions":[{"text":"Кто повторит замер?","ref":2}]})
            library.save(meta)
            return meta["id"]
        a = add(lib, first, "Проверка протокола", "Анна", "2027-01-19", -13)
        b = add(lib, second, "Приёмка Маяка", "Ирина", "2027-01-20", -6)
        add(foreign, second, "Приёмка Маяка", "Чужой профиль", "2027-01-20", -1)
        index = MeetingMemory(lib)
        index.refresh(token)
        for identifier in (a, b):
            task, = index.search({"meeting":identifier,"kind":"task"})["items"]
            index.update(task["id"], {"confirmed":True,"status":"open","revision":task["revision"]})
        result = prepare_event(index, target, token)
        self.assertEqual([x["id"] for x in result["discussions"]], [b, a])
        self.assertTrue(all(x["match"] == "series" for x in result["discussions"]))
        self.assertEqual({row["owner"] for row in result["groups"]["conflicts"]}, {"Анна", "Ирина"})
        self.assertTrue(all("ответственный" in row["conflict_fields"] for row in result["groups"]["open"]))
        self.assertEqual([row["refs"][0]["ref"] for row in result["groups"]["pending"]], [2, 2])
        self.assertEqual(result["groups"]["questions"], [])
        self.assertFalse(prepare_event(MeetingMemory(foreign), replace(target, series="", title="Другая встреча"), token)["discussions"])

    def test_duplicate_in_local_and_remote_calendar_retains_both_sources(self):
        token = CancellationToken()
        self.path.write_bytes(calendar("UID:shared\r\nDTSTART:20261231T100000Z\r\nSUMMARY:Старое название"))
        store = CalendarStore(Library(self.root, {"active_profile_id":"one"}))
        store.import_file(self.path, token)
        local, = store.events()
        remote = replace(local, sequence=2, title="Перенесённое событие", sources=("other/calendar",))
        merged, = store.events([remote])
        self.assertEqual(merged.title, "Перенесённое событие")
        self.assertEqual(merged.sources, ("local", "other/calendar"))

    def test_link_security_and_platform_domains(self):
        for bad in ("javascript:alert(1)", "file:///test", "https://teams.microsoft.com@evil.example/a",
                    "https://evil.example\\teams.microsoft.com/a", "https://evil.example/a\nnext"):
            self.assertEqual(conference_url(bad), "")
        self.assertEqual(platform_for("https://dion.vc.evil.example/a"), "")
        self.assertEqual(platform_for("https://meet.dion.vc/a"), "DION")
        self.assertEqual(platform_for("https://teams.microsoft.com/l/test"), "Microsoft Teams")

    def test_move_updates_identity_across_exports_and_ignores_stale_revision(self):
        from pysufler.streaming import CancellationToken
        local = Library(self.root, {"active_profile_id": "one"})
        store = CalendarStore(local)
        old = "UID:synthetic-1\r\nDTSTART:20261231T100000Z\r\nSEQUENCE:1\r\nSUMMARY:Исходная"
        self.path.write_bytes(calendar(old))
        store.import_file(self.path, CancellationToken())
        first, = store.events()
        renamed = self.root / "updated.ics"
        renamed.write_bytes(calendar(old.replace("T100000Z", "T110000Z").replace("SEQUENCE:1", "SEQUENCE:2")
                                     .replace("Исходная", "Перенесённая")))
        store.import_file(renamed, CancellationToken())
        store.import_file(self.path, CancellationToken())
        updated, = store.events()
        self.assertEqual(updated.id, first.id)
        self.assertEqual(updated.start, "2026-12-31T11:00:00+00:00")
        self.assertEqual(updated.title, "Перенесённая")
