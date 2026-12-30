"""ICS subscriptions and CalDAV/Nextcloud discovery and calendar queries."""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx

from .calendar_transport import CAL, DAV, CalendarError, identity, linked, request, xml_properties
from .meeting_calendar import IcsSource, MAX_ICS, MAX_EVENTS


DISCOVER = b"""<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>
<d:current-user-principal/><c:calendar-home-set/><d:resourcetype/><d:displayname/>
</d:prop></d:propfind>"""
QUERY = """<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR">
<c:comp-filter name="VEVENT"><c:time-range start="{start}" end="{end}"/></c:comp-filter>
</c:comp-filter></c:filter></c:calendar-query>"""
XML_HEADERS = {"Content-Type": "application/xml; charset=utf-8"}
MAX_CALENDARS = 32


def period(now=None):
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=30), now + timedelta(days=90)


def _conditional(value):
    if isinstance(value, str) and len(value) <= 256 and not any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
        return value
    return ""


def subscription(session, connection, account, token):
    previous = account.get("subscription", {})
    headers = {"Accept": "text/calendar, application/octet-stream, text/plain"}
    for key, header in (("etag", "If-None-Match"), ("modified", "If-Modified-Since")):
        value = _conditional(previous.get(key))
        if value and previous.get("ics"):
            headers[header] = value
    raw, reply, status = request(session, connection["url"], "GET", token, limit=MAX_ICS,
                                 headers=headers, follow=True, accepted=(200, 304))
    if status == 304:
        try:
            cached = previous["ics"]
            if not isinstance(cached, str) or len(cached) > MAX_ICS * 2:
                raise ValueError()
            raw = base64.b64decode(cached, validate=True)
        except (KeyError, ValueError, TypeError) as exc:
            raise CalendarError("Копия подписки повреждена. Снова сохраните адрес подписки.") from exc
        state = previous
    else:
        state = {"ics": base64.b64encode(raw).decode("ascii"),
                 "etag": _conditional(reply.get("ETag")), "modified": _conditional(reply.get("Last-Modified"))}
    return {"calendars": [{"id": "ics", "name": account["name"]}],
            "events": [replace(event, sources=("ics",)) for event in IcsSource.parse(raw)], "subscription": state}


def dav_calendars(session, connection, token):
    base = connection["url"].rstrip("/") + "/"
    auth = httpx.BasicAuth(connection["user"], connection["password"])

    def props(url, depth):
        raw, _, _ = request(session, url, "PROPFIND", token, auth=auth,
                            body=DISCOVER, headers={**XML_HEADERS, "Depth": depth}, follow=True, accepted=(207,))
        return xml_properties(raw)

    def href(rows, prop):
        for _, properties in rows:
            node = properties.get(prop)
            if node is not None:
                value = node.findtext(DAV + "href")
                if value:
                    return value
        return None

    def collections(rows, location):
        calendars = {}
        for reference, properties in rows:
            resource = properties.get(DAV + "resourcetype")
            if resource is None or resource.find(CAL + "calendar") is None:
                continue
            target = linked(location, reference)
            label = properties.get(DAV + "displayname")
            name = (label.text or "") if label is not None else ""
            calendars[identity(target)] = (target, name.strip()[:160] or "Календарь")
            if len(calendars) > MAX_CALENDARS:
                raise CalendarError("Доступно больше 32 календарей. Укажите адрес отдельного календаря.")
        return calendars

    rows = props(base, "0")
    direct = collections(rows, base)
    if direct:
        return direct, auth
    home = href(rows, CAL + "calendar-home-set")
    principal = href(rows, DAV + "current-user-principal")
    if not home and principal:
        principal_url = linked(base, principal)
        principal_rows = props(principal_url, "0")
        home = href(principal_rows, CAL + "calendar-home-set")
        if home:
            base = principal_url
    directory = linked(base, home) if home else base
    calendars = collections(props(directory, "1"), directory)
    if not calendars:
        raise CalendarError("CalDAV не обнаружил календари. Проверьте DAV-адрес и права чтения.")
    return calendars, auth


def caldav(session, connection, account, token):
    calendars, auth = dav_calendars(session, connection, token)
    selected = set(account.get("selected", ()))
    start, end = (stamp.strftime("%Y%m%dT%H%M%SZ") for stamp in period())
    query = QUERY.format(start=start,end=end).encode()
    events = []
    for identifier, (url, _) in calendars.items():
        if identifier not in selected:
            continue
        raw, _, _ = request(session, url, "REPORT", token, auth=auth,
                            body=query, headers={**XML_HEADERS, "Depth": "1"}, follow=True, accepted=(207,))
        for _, properties in xml_properties(raw, strict=True):
            item = properties.get(CAL + "calendar-data")
            if item is not None and item.text:
                events.extend(replace(event, sources=(identifier,))
                              for event in IcsSource.parse(item.text.encode("utf-8")))
                if len(events) > MAX_EVENTS:
                    raise CalendarError("Получено больше 1000 событий. Уменьшите число выбранных календарей.")
    return {"calendars":[{"id":key,"name":label} for key, (_,label) in calendars.items()], "events":events}
