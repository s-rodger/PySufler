"""Calendar connections and last successful snapshots, scoped to the meeting library."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

from config_manager import _dpapi_protect, _dpapi_unprotect

from .calendar_oauth import PROVIDERS
from .calendar_transport import CalendarError, origin
from .meeting_calendar import CalendarEvent
from .meeting_store import atomic_json, read_json


MAX_ACCOUNTS = 8
SOURCES = {"ics", "caldav", "nextcloud", *PROVIDERS}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CalendarAccounts:
    def __init__(self, library):
        library.path("0" * 32)
        self.path = library.root / "calendar-sync.json"
        self.rows = read_json(self.path, {})
        if not isinstance(self.rows, dict) or len(self.rows) > MAX_ACCOUNTS:
            raise CalendarError("Локальная копия подключений календаря повреждена.")

    def put(self, identifier, row):
        next_rows = dict(self.rows)
        if row is None:
            next_rows.pop(identifier)
        else:
            next_rows[identifier] = row
        if sum(len(json.dumps(value, ensure_ascii=False).encode("utf-8")) for value in next_rows.values()) > 60 * 1024 * 1024:
            raise CalendarError("Локальная копия календарей слишком велика. Уменьшите число выбранных календарей.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, next_rows)
        self.rows = next_rows

    def get(self, identifier):
        if not isinstance(identifier, str) or identifier not in self.rows:
            raise CalendarError("Подключение не найдено в календаре этого профиля.")
        return self.rows[identifier]

    @staticmethod
    def seal(connection):
        try:
            return _dpapi_protect(json.dumps(connection, ensure_ascii=False))
        except OSError as exc:
            raise CalendarError("Windows не смогла защитить реквизиты подключения.") from exc

    @staticmethod
    def connection(row):
        try:
            return json.loads(_dpapi_unprotect(row["protected"]))
        except (ValueError, KeyError, OSError) as exc:
            raise CalendarError("Windows не смогла открыть реквизиты. Добавьте подключение заново.") from exc

    def add(self, data):
        if len(self.rows) >= MAX_ACCOUNTS:
            raise CalendarError("В профиле можно хранить до восьми подключений.")
        provider, name = data.get("provider"), str(data.get("name") or "").strip()[:100]
        if not isinstance(provider, str) or provider not in SOURCES or not name:
            raise CalendarError("Выберите тип подключения и укажите название.")
        if provider in PROVIDERS:
            client_id = str(data.get("clientId") or "").strip()
            client_secret = str(data.get("clientSecret") or "").strip()
            if not re.fullmatch(r"[a-zA-Z0-9._-]{4,250}", client_id) or len(client_secret) > 512:
                raise CalendarError("Укажите Client ID зарегистрированного настольного приложения.")
            secret = {"client_id": client_id, "client_secret": client_secret if provider == "google" else ""}
        else:
            url = str(data.get("url") or "").strip()
            if len(url) > 4000:
                raise CalendarError("Адрес календаря слишком длинный.")
            origin(url)
            secret = {"url": url}
            if provider != "ics":
                user, password = str(data.get("user") or "").strip(), str(data.get("password") or "")
                if urlsplit(url).query or not user or ":" in user or not password or len(user) + len(password) > 4096:
                    raise CalendarError("Укажите DAV-адрес, имя пользователя и пароль приложения.")
                secret.update(user=user, password=password)
        identifier = uuid4().hex
        self.put(identifier, dict(provider=provider, name=name, protected=self.seal(secret),
                                  authorized=provider not in PROVIDERS, auto=True, interval=30,
                                  selected=["ics"] if provider == "ics" else [], calendars=[], events=[]))
        return identifier

    def settings(self, identifier, data):
        row = dict(self.get(identifier))
        selected = data.get("selected")
        if isinstance(selected, list) and row["provider"] != "ics":
            allowed = {calendar["id"] for calendar in row["calendars"]}
            row["selected"] = list(dict.fromkeys(key for key in selected if isinstance(key, str) and key in allowed))
            available = set(row["selected"])
            if not available or not set(row.get("cached_selection", ())) <= available:
                row["events"] = []
                row["cached_selection"] = []
            if row["selected"] and row["selected"] != self.get(identifier)["selected"]:
                row["checked"] = ""
        if isinstance(data.get("auto"), bool):
            row["auto"] = data["auto"]
        if type(data.get("interval")) is int:
            row["interval"] = min(1440, max(15, data["interval"]))
        self.put(identifier, row)

    def save_snapshot(self, identifier, result):
        row = dict(self.get(identifier))
        stamp = now()
        row.update(checked=stamp, success=stamp, error="", calendars=result["calendars"],
                   events=[asdict(event) for event in result["events"]], cached_selection=row["selected"])
        if "subscription" in result:
            row["subscription"] = result["subscription"]
        self.put(identifier, row)

    def events(self):
        events = []
        for identifier, row in self.rows.items():
            for entry in row["events"]:
                event = CalendarEvent(**entry)
                sources = tuple(f"{identifier}/{source}" for source in event.sources)
                if not sources and len(row.get("cached_selection", ())) == 1:
                    sources = (f"{identifier}/{row['cached_selection'][0]}",)
                events.append(replace(event, sources=sources or (identifier,)))
        return events

    def public(self):
        fields = ("provider", "name", "authorized", "auto", "interval", "selected",
                  "calendars", "checked", "success", "error")
        return [{**{key: row.get(key, "") for key in fields}, "id": identifier, "count": len(row["events"])}
                for identifier, row in self.rows.items()]
