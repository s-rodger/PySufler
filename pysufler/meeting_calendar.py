"""Local iCalendar import and contracts for optional conference providers."""
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import re
from typing import BinaryIO, Protocol
from urllib.parse import urlsplit

from dateutil.rrule import rrulestr
from icalendar import Calendar

from .meeting_store import atomic_json, read_json

MAX_ICS = 2 * 1024 * 1024
MAX_EVENTS = 1000
MAX_FILES = 20

_PLATFORMS = (
    ("Microsoft Teams", ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")),
    ("DION", ("dion.vc",)),
    ("Zoom", ("zoom.us", "zoom.com", "zoomgov.com")),
    ("Google Meet", ("meet.google.com",)),
    ("Яндекс Телемост", ("telemost.yandex.ru", "telemost.yandex.com")),
    ("Контур.Толк", ("tolk.kontur.ru",)),
    ("МТС Линк", ("mts-link.ru", "webinar.ru")),
    ("TrueConf", ("trueconf.ru", "trueconf.com")),
    ("Webex", ("webex.com",)), ("Jitsi", ("meet.jit.si",)), ("Whereby", ("whereby.com",)),
)
_LINK = re.compile(r'https://[^\s<>"\']+', re.I)
_RULE_KEYS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH", "BYMONTHDAY", "BYSETPOS", "WKST"}


@dataclass(frozen=True)
class CalendarEvent:
    id: str
    title: str
    start: str
    end: str
    allDay: bool
    timeZone: str
    timeUncertain: bool
    invitees: tuple[str, ...]
    platform: str
    url: str
    sequence: int = 0
    stamp: str = ""
    legacy_id: str = ""
    series: str = ""
    sources: tuple[str, ...] = ()

    def public(self):
        return {key: value for key, value in asdict(self).items()
                if key not in {"url", "sequence", "stamp", "legacy_id"}} | {
                    "host": urlsplit(self.url).hostname or ""}


def agenda(events, question, *, now=None, project="", first_only=False):
    """Return bounded calendar evidence without attendees, links or credentials."""
    now = now or datetime.now().astimezone()
    query = question.casefold().replace("ё", "е")
    day = (now.date() + timedelta(days=1) if re.search(r"\bзавтра\b", query)
           else now.date() if re.search(r"\bсегодня\b", query) else None)
    if day is None and not re.search(r"\b(ближайш\w+|следующ\w+|предстоящ\w+|дальше)\b", query):
        return "Уточните день или спросите о ближайших встречах.", []
    rows = []
    event_limit = 1 if first_only or re.search(r"\b(?:следующ|ближайш)(?:ая|ую|ей)\s+встреч[ауеи]\b", query) else 5
    for event in sorted(events, key=lambda item: datetime.fromisoformat(item.start.replace("Z", "+00:00"))):
        if project and not re.search(r"(?<!\w)" + re.escape(project.casefold().replace("ё", "е")) + r"(?!\w)",
                                     event.title.casefold().replace("ё", "е")):
            continue
        start = datetime.fromisoformat(event.start.replace("Z", "+00:00"))
        start = start.astimezone(now.tzinfo) if not event.allDay else start
        if day is not None and start.date() != day:
            continue
        if day is None and (start.date() < now.date() if event.allDay else start < now):
            continue
        stamp = start.strftime("%d.%m.%Y")
        if event.allDay:
            stamp += " · весь день"
        elif event.timeUncertain:
            stamp += start.strftime(" %H:%M") + " · часовой пояс не подтверждён"
        else:
            stamp += start.strftime(" %H:%M")
        rows.append({"kind": "calendar", "ref": f"K{len(rows)+1}", "title": "Календарь",
                     "text": f"{stamp} · {event.title}", "eventId": event.id})
        if len(rows) == event_limit:
            break
    result = "\n".join(row["text"] for row in rows) or "В сохранённом календаре подходящих встреч нет."
    return result, rows


@dataclass(frozen=True)
class MeetingArtifact:
    id: str
    title: str
    kind: str  # recording or transcript
    media_type: str


class CalendarSource(Protocol):
    def events(self) -> list[CalendarEvent]: ...


class ConferenceArtifacts(Protocol):
    """Optional authorized access. Adapters keep private download URLs outside the meeting card."""

    def artifacts(self, event_id: str) -> list[MeetingArtifact]: ...

    def open_artifact(self, event_id: str, artifact_id: str) -> BinaryIO: ...


def conference_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2200 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and url.username is None and url.password is None and url.port != 0:
            return value
    except ValueError:
        pass
    return ""


def platform_for(url):
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    for name, domains in _PLATFORMS:
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return name
    return ""


def _properties(component, key):
    value = component.get(key, [])
    return value if isinstance(value, list) else [value]


def _conference(component):
    candidates = []
    for field in ("CONFERENCE", "X-MICROSOFT-SKYPETEAMSMEETINGURL", "URL", "LOCATION", "DESCRIPTION"):
        for value in _properties(component, field):
            text = str(value)[:12000]
            urls = _LINK.findall(text)
            for candidate in urls:
                safe = conference_url(candidate.rstrip(".,;:)]}"))
                if not safe:
                    continue
                platform = platform_for(safe)
                if platform:
                    return platform, safe
                if field in ("CONFERENCE", "X-MICROSOFT-SKYPETEAMSMEETINGURL", "URL", "LOCATION"):
                    candidates.append(safe)
    return ("Видеоконференция", candidates[0]) if candidates else ("", "")


def _clean(text, limit):
    return " ".join(str(text).split())[:limit]


def _invitees(component):
    people = []
    for item in _properties(component, "ATTENDEE")[:100]:
        if not hasattr(item, "params"):
            continue
        label = item.params.get("CN")
        if not label and str(item).casefold().startswith("mailto:"):
            label = str(item)[7:]
        if label:
            people.append(_clean(label, 120))
    return tuple(dict.fromkeys(name for name in people if name))


def _iso(value):
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else value.isoformat()


def _occurrence_key(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        value = value.astimezone(timezone.utc)
    return _iso(value)


def _time_property(component, field):
    prop = component.get(field)
    value = getattr(prop, "dt", None)
    if not isinstance(value, date) or not 1900 <= value.year <= 2150:
        return None
    return value


def _as_datetime(value):
    return value if isinstance(value, datetime) else datetime.combine(value, time.min)


def _dates(component, field):
    for prop in _properties(component, field):
        for part in getattr(prop, "dts", [])[:128]:
            value = getattr(part, "dt", None)
            if isinstance(value, date):
                yield value


def _starts(component, start, now):
    occurrences = {_occurrence_key(start): start}
    rule = component.get("RRULE")
    if hasattr(rule, "to_ical"):
        # Bound expansion to a calendar view, and reject sub-daily or dense rules.
        parts = set(rule.keys())
        frequency = {str(value).upper() for value in rule.get("FREQ", ())}
        if parts <= _RULE_KEYS and frequency <= {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"} and frequency:
            dt = _as_datetime(start)
            anchor = now.astimezone(dt.tzinfo) if dt.tzinfo else now.astimezone().replace(tzinfo=None)
            low, high = anchor - timedelta(days=30), anchor + timedelta(days=90)
            if dt >= low - timedelta(days=3650):
                try:
                    generated = rrulestr(rule.to_ical().decode("ascii"), dtstart=dt)
                    for item in generated.xafter(low, count=121, inc=True):
                        if item > high:
                            break
                        value = item if isinstance(start, datetime) else item.date()
                        occurrences[_occurrence_key(value)] = value
                except (TypeError, ValueError, OverflowError):
                    pass
    for extra in _dates(component, "RDATE"):
        if 1900 <= extra.year <= 2150:
            occurrences[_occurrence_key(extra)] = extra
    for excluded in _dates(component, "EXDATE"):
        occurrences.pop(_occurrence_key(excluded), None)
    return occurrences


def _revision(component):
    revision = component.get("SEQUENCE", 0)
    stamp = _time_property(component, "LAST-MODIFIED") or _time_property(component, "DTSTAMP")
    return max(0, revision) if isinstance(revision, int) else 0, _occurrence_key(stamp) if stamp else ""


def _event(component, parent, uid, slot, start):
    original = _time_property(component, "DTSTART")
    end = _time_property(component, "DTEND")
    duration = getattr(component.get("DURATION"), "dt", None)
    if original is not None and type(start) is type(original) is type(end):
        try:
            duration = end - original
        except TypeError:
            pass
    try:
        finish = _iso(start + duration) if isinstance(duration, timedelta) and timedelta(0) < duration < timedelta(days=366) else ""
    except OverflowError:
        finish = ""
    is_all_day = not isinstance(start, datetime)
    tzid = _clean(getattr(component.get("DTSTART"), "params", {}).get("TZID", ""), 80)
    uncertain = bool(tzid and not is_all_day and start.utcoffset() is None)
    platform, url = _conference(component)
    if not url and parent is not None:
        platform, url = _conference(parent)
    raw_title = component.get("SUMMARY") or (parent.get("SUMMARY") if parent is not None else "")
    invitees = _invitees(component) or (_invitees(parent) if parent is not None else ())
    sequence, stamp = max(_revision(row) for row in (component, parent) if row is not None)
    legacy = sha256(f"{uid}\0{_occurrence_key(start)}".encode()).hexdigest()[:32] if slot == "single" else ""
    return CalendarEvent(sha256(f"{uid}\0{slot}".encode()).hexdigest()[:32],
                         _clean(raw_title, 180) or "Встреча без названия", _iso(start), finish, is_all_day,
                         tzid, uncertain, invitees, platform, url, sequence, stamp, legacy,
                         series_key(uid) if slot != "single" else "")


def series_key(uid):
    return sha256(str(uid).encode("utf-8")).hexdigest()[:32]


class IcsSource:
    def __init__(self, path, *, now=None):
        self.path = path
        self.now = now or datetime.now().astimezone()

    def events(self):
        if str(self.path).startswith(("\\\\", "//")):
            raise RuntimeError("Импортируйте ICS с локального диска.")
        if self.path.is_symlink() or self.path.suffix.casefold() != ".ics" or not self.path.is_file():
            raise RuntimeError("Выберите локальный обычный файл ICS.")
        with self.path.open("rb") as stream:
            raw = stream.read(MAX_ICS + 1)
        return self.parse(raw, now=self.now)

    @staticmethod
    def parse(raw, *, now=None):
        now = now or datetime.now().astimezone()
        if not raw or len(raw) > MAX_ICS:
            raise RuntimeError("Файл ICS пуст или больше 2 МБ.")
        raw = raw.removeprefix(b"\xef\xbb\xbf")
        if len(re.findall(rb"(?im)^BEGIN:VEVENT\s*$", raw)) > MAX_EVENTS:
            raise RuntimeError("Файл содержит более 1000 событий.")
        try:
            calendar = Calendar.from_ical(raw)
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            raise RuntimeError("Не удалось прочитать календарь ICS.") from exc
        events = defaultdict(list)
        for component in calendar.walk("VEVENT"):
            uid = component.get("UID")
            start = _time_property(component, "DTSTART")
            if uid or start:
                identity = _clean(uid, 300) if uid else _iso(start)+" "+_clean(component.get("SUMMARY", ""), 180)
                events[identity].append(component)
        result = []
        for uid, series in events.items():
            parent = max((row for row in series if not row.get("RECURRENCE-ID")), key=_revision, default=None)
            slots = {}
            if parent is not None and str(parent.get("STATUS", "")).upper() != "CANCELLED":
                start = _time_property(parent, "DTSTART")
                if start is not None:
                    repeats = any(parent.get(field) for field in ("RRULE", "RDATE")) or any(
                        row.get("RECURRENCE-ID") for row in series)
                    slots = ({key: (parent, when) for key, when in _starts(parent, start, now).items()}
                             if repeats else {"single": (parent, start)})
            elif parent is not None:
                continue
            for row in sorted(series, key=_revision):
                original = _time_property(row, "RECURRENCE-ID")
                if original is None:
                    continue
                key = _occurrence_key(original)
                adjusted = _time_property(row, "DTSTART")
                if str(row.get("STATUS", "")).upper() == "CANCELLED":
                    slots.pop(key, None)
                elif adjusted is not None:
                    slots[key] = (row, adjusted)
            if len(result) + len(slots) > MAX_EVENTS:
                raise RuntimeError("После раскрытия повторов получилось больше 1000 событий. Экспортируйте меньший период.")
            result.extend(_event(row, parent if row is not parent else None, uid, key, start)
                          for key, (row, start) in slots.items())
        return sorted(result, key=lambda event: event.start)


class CalendarStore:
    def __init__(self, library):
        self.library = library
        self.path = library.root / "calendar-ics.json"

    def _read(self):
        self.library.path("0" * 32)  # Apply the meeting library's local-path rules.
        if self.path.is_symlink():
            raise RuntimeError("Файл календаря должен быть обычным локальным файлом.")
        data = read_json(self.path, {})
        if not isinstance(data, dict):
            raise RuntimeError("Локальный календарь повреждён.")
        return data

    def import_file(self, path, token):
        token.check()
        events = IcsSource(path).events()
        token.check()
        sources = self._read()
        key = sha256(str(path.resolve()).casefold().encode()).hexdigest()
        if key not in sources and len(sources) >= MAX_FILES:
            raise RuntimeError("Достигнут лимит файлов календаря. Очистите локальный список.")
        # Equal-version exports use the most recently imported file as the tie-breaker.
        original = {event["id"]: CalendarEvent(**event) for event in sources.pop(key, [])}
        merged = []
        aliases = {event.legacy_id for event in events if event.legacy_id}
        for event in events:
            previous = original.get(event.id)
            if previous and (previous.sequence, previous.stamp) > (event.sequence, event.stamp):
                event = previous
            merged.append(asdict(event))
        # Older Preview 3 caches used the start date in the identity of single events.
        sources = {key: [row for row in rows if row["id"] not in aliases] for key, rows in sources.items()}
        sources[key] = merged
        if sum(map(len, sources.values())) > 2 * MAX_EVENTS:
            raise RuntimeError("В календаре больше 2000 событий. Очистите список или импортируйте меньший период.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, sources)
        return len(events)

    def events(self, extra=()):
        unique = {}
        for rows, local in [(rows, True) for rows in self._read().values()] + [(extra, False)]:
            for row in rows:
                event = row if isinstance(row, CalendarEvent) else CalendarEvent(**row)
                previous = unique.get(event.id)
                winner = (previous if previous and (previous.sequence, previous.stamp) > (event.sequence, event.stamp)
                          else event)
                sources = ("local",) if local else tuple(event.sources)
                if previous:
                    sources = (*previous.sources, *sources)
                unique[event.id] = replace(winner, sources=tuple(dict.fromkeys(sources)))
        for event in tuple(unique.values()):
            if event.legacy_id and event.legacy_id != event.id:
                unique.pop(event.legacy_id, None)
        return sorted(unique.values(), key=lambda event: event.start)

    def find(self, identifier, extra=()):
        for event in self.events(extra):
            if identifier and (event.id == identifier or event.legacy_id == identifier):
                return event
        raise RuntimeError("Событие больше не доступно в календаре текущего профиля.")

    def clear(self):
        self._read()
        self.path.unlink(missing_ok=True)
