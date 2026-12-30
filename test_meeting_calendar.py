import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from pysufler.meeting_calendar import CalendarStore, IcsSource, conference_url, platform_for
from pysufler.meeting_store import Library, Recorder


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
