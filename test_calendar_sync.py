import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

import httpx

from pysufler.calendar_accounts import CalendarAccounts
from pysufler.calendar_cloud import fetch
from pysufler.calendar_oauth import BrowserFlow
from pysufler.calendar_sources import caldav, subscription
from pysufler.calendar_transport import CalendarError, identity, xml_properties
from pysufler.meeting_calendar import CalendarStore
from pysufler.meeting_store import Library
from pysufler.streaming import CancellationToken


ICS = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:demo\r\n"
       b"DTSTART:20270108T100000Z\r\nSUMMARY:Demo meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def dav(href, props):
    return (f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            f'<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop>'
            f'<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>')


class CalendarSyncTest(unittest.TestCase):
    def setUp(self):
        self.token = CancellationToken()

    def test_ics_conditional_request_and_reject_cross_origin(self):
        calls = []

        def replies(request):
            calls.append(request)
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://other.invalid/private"})
            if request.headers.get("If-None-Match") == '"sample"':
                return httpx.Response(304)
            return httpx.Response(200, content=ICS, headers={"ETag": '"sample"'})

        with httpx.Client(transport=httpx.MockTransport(replies)) as client:
            connection = {"url": "https://calendar.example.invalid/demo.ics"}
            first = subscription(client, connection, {"name": "Demo"}, self.token)
            same = subscription(client, connection, {"name": "Demo", **first}, self.token)
            self.assertEqual(first["events"], same["events"])
            with self.assertRaises(CalendarError):
                subscription(client, {"url": "https://calendar.example.invalid/redirect"}, {"name": "Demo"}, self.token)
        self.assertEqual(len(calls), 3)

    def test_nextcloud_dav_discovery_then_report_only_selected_calendar(self):
        base = "https://calendar.example.invalid"
        calendar = "/remote.php/dav/calendars/demo/main/"
        selected = identity(base + calendar)
        requests = []

        def replies(request):
            requests.append((request.method, request.url.path, request.headers["Depth"]))
            self.assertTrue(request.headers["Authorization"].startswith("Basic "))
            properties = {
                "/remote.php/dav/": '<d:current-user-principal><d:href>/principal/</d:href></d:current-user-principal>',
                "/principal/": '<c:calendar-home-set><d:href>/calendar-home/</d:href></c:calendar-home-set>',
                "/calendar-home/": '<d:resourcetype><c:calendar/></d:resourcetype><d:displayname>Demo</d:displayname>',
                calendar: f'<c:calendar-data>{escape(ICS.decode())}</c:calendar-data>',
            }[request.url.path]
            return httpx.Response(207, text=dav(calendar, properties))

        with httpx.Client(transport=httpx.MockTransport(replies)) as client:
            connection = {"url": base + "/remote.php/dav/", "user": "demo", "password": "test"}
            discovery = caldav(client, connection, {}, self.token)
            self.assertEqual(discovery["calendars"], [{"id": selected, "name": "Demo"}])
            self.assertEqual(discovery["events"], [])
            result = caldav(client, connection, {"selected": [selected]}, self.token)
            self.assertEqual(result["events"][0].title, "Demo meeting")
        self.assertEqual([verb for verb, _, _ in requests].count("REPORT"), 1)
        for unsafe in (b'<!DOCTYPE x><x/>', dav(calendar, '<d:displayname>Missing</d:displayname>').encode()):
            with self.assertRaises(CalendarError):
                xml_properties(unsafe, strict=True)

    def test_oauth_adapters_use_read_only_endpoints_and_merge_ics_uid(self):
        for provider in ("google", "microsoft"):
            with self.subTest(provider=provider):
                google = provider == "google"

                def replies(request):
                    self.assertEqual(request.method, "GET")
                    self.assertEqual(request.headers["Authorization"], "Bearer demo")
                    if request.url.path.endswith(("calendarList", "/calendars")):
                        rows = [{"id": "test", "summary" if google else "name": "Calendar"}]
                    else:
                        rows = [{"id": "event", "iCalUID" if google else "iCalUId": "demo",
                                 "summary" if google else "subject": "Updated",
                                 "start": {"dateTime": "2027-01-08T11:00:00Z"}}]
                    return httpx.Response(200, json={"items" if google else "value": rows})

                with httpx.Client(transport=httpx.MockTransport(replies)) as client:
                    result = fetch(client, provider, {"selected": [identity("test")]}, "demo", self.token)
                self.assertEqual(result["events"][0].id, identity("demo\0single")[:32])
                self.assertEqual(result["events"][0].start, "2027-01-08T11:00:00+00:00")

    def test_oauth_browser_request_has_pkce_and_no_email_or_contacts_scope(self):
        for provider in ("google", "microsoft"):
            flow = BrowserFlow(provider, {"client_id": "desktop-test"})
            try:
                args = parse_qs(urlsplit(flow.url).query)
                self.assertEqual(args["code_challenge_method"], ["S256"])
                self.assertEqual(args["state"], [flow.state])
                self.assertNotIn(flow.verifier, flow.url)
                self.assertNotRegex(args["scope"][0].lower(), "mail|contacts")
            finally:
                flow.server.server_close()

    @unittest.skipUnless(__import__("os").name == "nt", "Windows DPAPI")
    def test_isolated_cache_credentials_offline_and_archived_meeting(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Library(Path(tmp), {"active_profile_id": "alpha", "connection_scope": "personal"})
            other = Library(Path(tmp), {"active_profile_id": "beta", "connection_scope": "work"})
            store = CalendarAccounts(library)
            url = "https://calendar.invalid/list?secret=synthetic-secret"
            identifier = store.add({"name": "Demo", "provider": "ics", "url": url})
            self.assertNotIn("synthetic-secret", store.path.read_text(encoding="utf-8"))
            self.assertNotIn("protected", json.dumps(store.public()))
            self.assertEqual(store.connection(store.get(identifier))["url"], url)
            with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=ICS))) as client:
                result = subscription(client, {"url": url}, store.get(identifier), self.token)
            store.save_snapshot(identifier, result)
            store.put(identifier, dict(store.get(identifier), error="Offline"))
            restored = CalendarAccounts(library)
            entry = CalendarStore(library).events(restored.events())[0]
            meeting = library.create("Archive", ["file"], calendar=entry.public())
            self.assertEqual(CalendarAccounts(other).public(), [])
            restored.put(identifier, None)
            self.assertEqual(restored.events(), [])
            self.assertEqual(library.read(meeting["id"])["calendar"]["id"], entry.id)
