"""Qt lifecycle for background calendar sync and explicit browser authorization."""
from datetime import datetime
from threading import Thread
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QInputDialog, QLineEdit

from . import calendar_cloud, calendar_sources
from .calendar_accounts import CalendarAccounts, now
from .calendar_oauth import BrowserFlow, PROVIDERS, exchange
from .calendar_transport import CalendarError, client
from .streaming import CancellationToken, GenerationCancelled


class CalendarController(QObject):
    completed = Signal(object)

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self.store = self.active = None
        self.pending = []
        self.error = ""
        self.completed.connect(self._receive)
        self.timer = QTimer(self)
        self.timer.setInterval(15000)
        self.timer.timeout.connect(self._automatic)

    def bind(self, library):
        self.close()
        self.error = ""
        if library:
            try:
                self.store = CalendarAccounts(library)
                self.timer.start()
            except (CalendarError, ValueError, OSError):
                self.error = "Не удалось открыть сохранённые подключения календаря этого профиля."

    def close(self):
        self.timer.stop()
        if self.active:
            self.active[2].cancel()
        self.active = self.store = None
        self.pending.clear()

    def events(self):
        return self.store.events() if self.store else []

    def public(self):
        return {"accounts": self.store.public() if self.store else [],
                "busy": self.active[0] if self.active else "",
                "stage": self.active[3] if self.active else "",
                "available": self.store is not None, "error": self.error}

    def action(self, action, data):
        if not self.store:
            raise CalendarError("Календарные подключения этого профиля недоступны.")
        if action == "calendarSyncCancel":
            self.pending.clear()
            if self.active:
                self.active[2].cancel()
            return
        if self.active:
            raise CalendarError("Дождитесь текущего обновления календаря или отмените его.")
        identifier = data.get("id")
        self.error = ""
        if action == "calendarSyncAdd":
            data = self._credentials(data)
            if data is None:
                return
            identifier = self.store.add(data)
            if self.store.get(identifier)["authorized"]:
                self._start(identifier)
        elif action == "calendarSyncRefresh":
            self._start(identifier)
        elif action == "calendarSyncRefreshAll":
            self.pending = [key for key, row in self.store.rows.items() if row["authorized"]]
            self._next_refresh()
        elif action == "calendarSyncAuthorize":
            if data.get("confirmed") is not True:
                raise CalendarError("Подтвердите вход в календарь через браузер.")
            self._start(identifier, authorize=True)
        elif action == "calendarSyncSettings":
            self.store.settings(identifier, data)
        elif action == "calendarSyncRemove":
            self.store.get(identifier)
            if data.get("confirmed") is not True:
                raise CalendarError("Подтвердите удаление подключения календаря.")
            self.store.put(identifier, None)
        else:
            raise CalendarError("Неизвестное действие календаря.")
        self.bridge.refresh_calendar()

    def _next_refresh(self):
        while self.pending:
            identifier = self.pending.pop(0)
            try:
                self._start(identifier)
                return
            except CalendarError as exc:
                row = dict(self.store.get(identifier), checked=now(), error=str(exc))
                self.store.put(identifier, row)

    def _credentials(self, data):
        provider = data.get("provider")
        if provider == "ics":
            key, label = "url", "URL подписки ICS"
        elif provider in ("caldav", "nextcloud"):
            key, label = "password", "Пароль приложения CalDAV"
        elif provider == "google" and data.get("withClientSecret") is True:
            key, label = "clientSecret", "Client secret настольного OAuth-приложения"
        else:
            return data
        value, accepted = QInputDialog.getText(self.bridge.backend.parent(),
            "PySufler · подключение календаря", label, QLineEdit.EchoMode.Password)
        return {**data, key: value} if accepted else None

    def _automatic(self):
        if not self.store or self.active:
            return
        for identifier, row in self.store.rows.items():
            if not row["auto"] or not row["authorized"]:
                continue
            checked = row.get("checked")
            try:
                age = time.time() - datetime.fromisoformat(checked).timestamp() if checked else float("inf")
                if age >= row["interval"] * 60:
                    self._start(identifier)
                    self.bridge.refresh_calendar()
                    break
            except (CalendarError, ValueError, OSError):
                self.error = "Не удалось запустить обновление календаря. Проверьте подключение."
                self.bridge.refresh_calendar()
                break

    def _start(self, identifier, authorize=False):
        store = self.store
        row = store.get(identifier)
        provider = row["provider"]
        connection = store.connection(row)
        if authorize:
            if provider not in PROVIDERS:
                raise CalendarError("Для этого подключения не требуется вход в браузере.")
            flow = BrowserFlow(provider, connection)
            if not QDesktopServices.openUrl(QUrl(flow.url)):
                flow.server.server_close()
                raise CalendarError("Не удалось открыть браузер для входа в календарь.")
        else:
            flow = None
            if not row["authorized"]:
                raise CalendarError("Сначала войдите в календарь через браузер.")
        token = CancellationToken()
        self.active = ticket = (identifier, store, token, "authorize" if flow else "sync")

        def worker():
            refreshed = None
            try:
                with client() as session:
                    if flow:
                        access, refreshed = flow.wait(session, provider, connection, token)
                    elif provider in PROVIDERS:
                        access, refreshed = exchange(session, provider, connection,
                            {"grant_type": "refresh_token", "refresh_token": connection["refresh_token"]}, token)
                    if provider in PROVIDERS:
                        result = calendar_cloud.fetch(session, provider, row, access, token)
                    elif provider == "ics":
                        result = calendar_sources.subscription(session, connection, row, token)
                    else:
                        result = calendar_sources.caldav(session, connection, row, token)
                self.completed.emit((ticket, connection, refreshed, result, ""))
            except GenerationCancelled:
                self.completed.emit((ticket, connection, refreshed, None, "Синхронизация отменена."))
            except (CalendarError, RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                message = str(exc) if isinstance(exc, CalendarError) else "Не удалось прочитать данные календаря."
                self.completed.emit((ticket, connection, refreshed, None, message))

        Thread(target=worker, daemon=True, name="CalendarSync").start()

    def _receive(self, payload):
        ticket, connection, refreshed, result, error = payload
        if ticket is not self.active:
            return
        identifier, store, token, _ = ticket
        self.active = None
        row = dict(store.get(identifier), checked=now(), error=error or "")
        try:
            if refreshed:
                row["protected"] = store.seal({**connection, "refresh_token": refreshed})
                row["authorized"] = True
            store.put(identifier, row)
            if result is not None and not token.event.is_set():
                store.save_snapshot(identifier, result)
        except (OSError, CalendarError, ValueError):
            self.error = "Не удалось сохранить обновление. Сохранённые события доступны."
        try:
            self._next_refresh()
        except (OSError, CalendarError, ValueError):
            self.pending.clear()
            self.error = "Не удалось продолжить синхронизацию календарей."
        self.bridge.refresh_calendar()
