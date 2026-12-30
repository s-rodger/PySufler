"""Read-only Google Calendar and Microsoft Graph event adapters."""
from datetime import datetime, timezone
from dataclasses import replace
import re
from urllib.parse import quote, urlencode

from .calendar_oauth import json_reply
from .calendar_sources import MAX_CALENDARS, period
from .calendar_transport import CalendarError, identity, linked, request
from .meeting_calendar import CalendarEvent, MAX_EVENTS, conference_url, platform_for, series_key


GOOGLE = "https://www.googleapis.com/calendar/v3"
GRAPH = "https://graph.microsoft.com/v1.0/me"
LINK = re.compile(r'https://[^\s<>"\']+')


def _time(value, *, all_day=False):
    if not isinstance(value, str) or not value:
        return ""
    try:
        if all_day:
            return datetime.fromisoformat(value).date().isoformat()
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat(timespec="seconds")
    except ValueError:
        return ""


def _event(item, provider, calendar):
    google = provider == "google"
    if item.get("status") == "cancelled" or item.get("isCancelled"):
        return None
    start_data, end_data = item.get("start") or {}, item.get("end") or {}
    all_day = "date" in start_data if google else bool(item.get("isAllDay"))
    key = "date" if google and all_day else "dateTime"
    start, end = (_time(data.get(key), all_day=all_day) for data in (start_data, end_data))
    if not start or not item.get("id"):
        return None
    original = (item.get("originalStartTime") or {}).get(key) if google else item.get("originalStart")
    slot = _time(original or start, all_day=all_day)
    if not all_day:
        slot = datetime.fromisoformat(slot or start).astimezone(timezone.utc).isoformat(timespec="seconds")
    recurring = bool(item.get("recurringEventId") or item.get("seriesMasterId"))
    uid = item.get("iCalUID" if google else "iCalUId") or f"{provider}/{calendar}/{item['id']}"
    identifier = identity(str(uid) + "\0" + (slot if recurring else "single"))[:32]
    invitees = []
    for attendee in item.get("attendees", [])[:64]:
        data = attendee if google else attendee.get("emailAddress", {})
        name = data.get("displayName" if google else "name") or data.get("email" if google else "address")
        if isinstance(name, str) and name not in invitees:
            invitees.append(name[:180])
    direct = item.get("hangoutLink") if google else (item.get("onlineMeeting") or {}).get("joinUrl")
    location = item.get("location") or ""
    if not google:
        location = location.get("displayName", "") if isinstance(location, dict) else ""
    link = conference_url(direct)
    if not link:
        for candidate in LINK.findall(str(location)[:4000]):
            candidate = conference_url(candidate.rstrip(".,;:)]}"))
            if candidate and platform_for(candidate):
                link = candidate
                break
    sequence = item.get("sequence")
    return CalendarEvent(identifier, str(item.get("summary" if google else "subject") or "Без названия")[:220],
                         start, end, all_day, str(start_data.get("timeZone", ""))[:100], False,
                         tuple(invitees), platform_for(link), link,
                         sequence if isinstance(sequence, int) else 0,
                         _time(item.get("updated" if google else "lastModifiedDateTime")),
                         series=series_key(uid if google else f"graph/{calendar}/{item.get('seriesMasterId')}")
                         if recurring else "")


def fetch(session, provider, account, access, token):
    google = provider == "google"
    base = GOOGLE if google else GRAPH
    headers = {"Authorization": f"Bearer {access}"}
    if not google:
        headers["Prefer"] = 'outlook.timezone="UTC"'

    def pages(path, args, cap):
        prefix = base + path
        url = prefix + "?" + urlencode(args)
        total, visited = 0, set()
        while url:
            if url in visited or len(visited) >= 24:
                raise CalendarError("Календарь вернул слишком много страниц или повтор страницы.")
            visited.add(url)
            raw, _, _ = request(session, url, "GET", token, headers=headers)
            payload = json_reply(raw)
            rows = payload.get("items" if google else "value")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise CalendarError("Календарь вернул некорректный список.")
            total += len(rows)
            if total > cap:
                raise CalendarError(f"В ответе больше {cap} записей. Сократите число календарей.")
            yield from rows
            if google:
                cursor = payload.get("nextPageToken")
                url = prefix + "?" + urlencode({**args, "pageToken": cursor}) if cursor else None
            else:
                cursor = payload.get("@odata.nextLink")
                url = linked(prefix, cursor) if cursor else None

    calendar_args = ({"fields": "nextPageToken,items(id,summary,summaryOverride)", "maxResults": 50} if google
                     else {"$select": "id,name", "$top": 50})
    rows = pages("/users/me/calendarList" if google else "/calendars", calendar_args, MAX_CALENDARS)
    calendars = {identity(str(row["id"])): (str(row["id"]),
                 str(row.get("summaryOverride") or row.get("summary" if google else "name") or "Календарь")[:160])
                 for row in rows if row.get("id")}
    start, end = (stamp.isoformat() for stamp in period())
    events = []
    for identifier in account.get("selected", ()):
        if identifier not in calendars:
            continue
        key, _ = calendars[identifier]
        path = "/calendars/" + quote(key, safe="") + ("/events" if google else "/calendarView")
        args = ({"singleEvents": "true", "showDeleted": "true", "timeMin": start, "timeMax": end,
                 "maxResults": 200, "fields": "nextPageToken,items(id,iCalUID,recurringEventId,originalStartTime,"
                 "start,end,summary,attendees,hangoutLink,location,status,sequence,updated)"}
                if google else {"startDateTime": start, "endDateTime": end, "$top": 100,
                                "$select": "id,iCalUId,seriesMasterId,originalStart,start,end,subject,isAllDay,"
                                "attendees,onlineMeeting,location,isCancelled,lastModifiedDateTime"})
        for row in pages(path, args, MAX_EVENTS):
            event = _event(row, provider, key)
            if event:
                events.append(replace(event, sources=(identifier,)))
                if len(events) > MAX_EVENTS:
                    raise CalendarError("Получено больше 1000 событий. Уменьшите число выбранных календарей.")
    return {"calendars": [{"id": key, "name": label} for key, (_, label) in calendars.items()], "events": events}
