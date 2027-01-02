"""Qt controls for updates from the official signed Stable channel."""
import subprocess
import sys
import threading
import time
import sqlite3
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

import httpx
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QMessageBox

from .app_info import PROFILE_SCHEMA, STABLE_NAMESPACE, appdata_base, appdata_namespace, build_info
from .meeting_store import atomic_json
from .updates import GitHubRateLimit, PackageSource, UpdateAuthenticityError, UpdateCancelled, UpdateStore, _regular, release_channel, version
import json
import os

DEFAULT_INTERVAL = 30
PUBLIC_REPOSITORY = "s-rodger/PySufler"
RELEASE_VERIFY_KEY = "c3fa7819cb4188beed4ad010db3e02b6404ad741d21f7b1ff849802ba825df73"


def update_preferences(saved):
    """Keep local scheduling choices; previous feed settings are never applied."""
    automatic = saved.get("automatic")
    interval = saved.get("interval")
    dismissed = saved.get("dismissed", "")
    if any(field in saved for field in ("repo", "key", "protected", "channel", "localFolder")):
        official = (str(saved.get("repo", PUBLIC_REPOSITORY)).casefold() == PUBLIC_REPOSITORY.casefold()
                    and saved.get("key", RELEASE_VERIFY_KEY) == RELEASE_VERIFY_KEY
                    and saved.get("channel", "stable") == "stable"
                    and not saved.get("protected") and not saved.get("localFolder"))
        if not official:
            dismissed = ""
    try:
        dismissed = dismissed if dismissed and release_channel(dismissed) == "stable" else ""
    except ValueError:
        dismissed = ""
    return {"automatic": automatic if type(automatic) is bool else True,
            "interval": interval if type(interval) is int and 5 <= interval <= 1440 else DEFAULT_INTERVAL,
            "dismissed": dismissed}


class UpdateBridge(QObject):
    finished = Signal(str, object)
    progress = Signal(object)

    def __init__(self, host, *, package_source=None):
        super().__init__(host)
        self.host = host
        state = host.profiles.path.parent
        self.store = UpdateStore(state / "updates", state)
        self.settings = self.store.root / "feed.json"
        self.check_path = self.store.root / "check-state.json"
        self.current = build_info()["version"]
        self.shared_profile = appdata_namespace(self.current) == STABLE_NAMESPACE
        self.confirming_update = False
        # A development harness can supply its own signed source in Python.
        # Neither the profile nor the renderer can select or configure one.
        self.source = package_source if package_source is not None else PackageSource(
            repo=PUBLIC_REPOSITORY, key=RELEASE_VERIFY_KEY, channel=release_channel(self.current))
        self.source_identity = sha256(json.dumps([PUBLIC_REPOSITORY, RELEASE_VERIFY_KEY, "", "stable", ""]).encode()).hexdigest()
        self.quota_identity = sha256(b"").hexdigest()
        self.testing_source = package_source is not None
        self.feed = update_preferences({})
        try:
            saved = json.loads(self.settings.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.feed = update_preferences(saved)
                if saved != self.feed:
                    atomic_json(self.settings, self.feed)
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        self.check_state = {"sources": {}, "limits": {}, "prepared": {}}
        try:
            if not self.check_path.is_symlink() and self.check_path.stat().st_size <= 256 * 1024:
                cached = json.loads(self.check_path.read_text(encoding="utf-8"))
                if not self.testing_source:
                    for part in self.check_state:
                        if isinstance(cached.get(part), dict):
                            self.check_state[part] = cached[part]
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        self.pending = None
        self.busy = ""
        self.status = "idle"
        self.message = "Проверьте наличие обновлений."
        self.transfer = None
        self.cancel = None
        self.finished.connect(self.receive)
        self.progress.connect(self.receive_progress)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._automatic_check)
        self._schedule(1600)

    def _retry_at(self):
        value = self.check_state["limits"].get(self.quota_identity, 0)
        if self.testing_source or type(value) is not int or value <= time.time():
            return 0
        return value

    def _last_check(self):
        value = self.check_state["sources"].get(self.source_identity, {})
        return value if isinstance(value, dict) else {}

    def _persist_checks(self):
        if self.testing_source:
            return
        try:
            self.check_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.check_path, self.check_state)
        except OSError:
            pass  # The current session still enforces the cooldown.

    def public(self):
        available = self.pending[1]["version"] if self.pending else ""
        versions = sorted(self._rollback_versions(), key=version)
        return {"busy": self.busy, "status": self.status, "message": self.message,
                "available": available, "notify": bool(available and available != self.feed["dismissed"]),
                "automatic": self.feed["automatic"], "prepared": self._prepared(), "versions": versions,
                "current": self.current,
                "notes": self.pending[1].get("notes","") if self.pending else "",
                "transfer": self.transfer,
                "retryAt": self._retry_at()}

    def _rollback_versions(self):
        versions = {item: self.store for item in self.store.installed()
                    if release_channel(item) == release_channel(self.current) and version(item) < version(self.current)
                    and (not self.shared_profile or self.store.runtime_compatible(item, PROFILE_SCHEMA))}
        if self.current != "3.1.0":
            return versions
        # A cross-version migration copies data into the new namespace.
        # The updater that staged this release kept its runtime in the old one.
        previous = "3.0.1"
        profile = appdata_base() / appdata_namespace(previous) / "PySufler"
        store = UpdateStore(profile / "updates", profile)
        try:
            if (profile / "profiles.json").is_file():
                _regular(profile)
                _regular(store.root)
                if previous in store.installed():
                    versions.setdefault(previous, store)
        except (OSError, ValueError):
            pass
        return versions

    def _prepared(self):
        if not self.pending:
            return False
        manifest = self.pending[1]
        return (self.check_state["prepared"].get(manifest["version"]) == manifest["sha256"]
                and manifest["version"] in self.store.installed())

    def _save(self, fields):
        self.settings.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(self.settings, fields)
        self.feed = fields

    def _schedule(self, delay=None):
        self.timer.stop()
        if self.feed["automatic"]:
            interval = delay if delay is not None else self.feed["interval"] * 60_000
            wait = self._retry_at()
            if wait:
                interval = max(interval, int((wait-time.time())*1000)+1000)
            self.timer.start(min(interval, 2_147_483_647))

    def _automatic_check(self):
        if self.host._closed or not self.feed["automatic"]:
            return
        if self.busy:
            self._schedule(15_000)
        else:
            self._check()
            self.host._emit({"updates":self.public()})

    def _check(self):
        if self._retry_at():
            self.status = "connection-error"
            self.message = str(GitHubRateLimit(self._retry_at()))
            self._schedule()
            return
        cached = self._last_check().get("cache")
        cache = cached.copy() if isinstance(cached, dict) else {}
        def check():
            manifest, assets = self.source.check(cache)
            pending = (self.source, manifest, assets) if version(manifest["version"]) > version(self.current) else None
            return cache, pending
        self._run("check", check)

    def close(self):
        self.timer.stop()
        if self.cancel is not None:
            self.cancel.set()

    def _idle(self):
        host = self.host
        if self.confirming_update:
            raise RuntimeError("Идёт проверка установленного обновления.")
        if (host.library.writer or host.library.token or getattr(host.library,"batch_active",None)
                or getattr(host.library,"batch_running",False) or host.session.is_generating or host.speech.busy()
                or host.session.audio.running or host.state.get("dialogue") or host.sample_recorder.active
                or host.agent.pending or any(row["state"] == "checking" for row in
                                             host.agent.store.snapshot(*host.agent.identity())["connections"])):
            raise RuntimeError("Остановите запись, обработку встречи и разговор перед обновлением.")

    def confirm_started(self):
        if not self.shared_profile or not getattr(sys, "frozen", False) or self.confirming_update:
            return
        self.confirming_update = True

        def verify():
            try:
                self.store.confirm(self.current, Path(sys.executable), PROFILE_SCHEMA)
            except (OSError, ValueError, AttributeError, sqlite3.Error):
                pass  # Leave the backup and pending receipt for a subsequent launch.
            finally:
                self.finished.emit("confirm", None)

        threading.Thread(target=verify, daemon=True, name="pysufler-update-verify").start()

    def _prepare(self):
        source, manifest, assets = self.pending
        self.cancel = cancel = threading.Event()
        def progress(received,total,attempt):
            if received is None or received == 0 or received % (4 * 1024**2) == 0 or received == total:
                self.progress.emit({"received":received,"total":total,"attempt":attempt})
        def stage():
            self.store.stage(source, manifest, assets, self.current,
                             Path(sys.executable) if getattr(sys, "frozen", False) else None,
                             cancel=cancel, progress=progress)
            return manifest
        self._run("stage", stage)

    def dispatch(self, action, data):
        if not action.startswith("update:"):
            return False
        if action == "update:cancel" and self.busy == "stage" and self.cancel is not None:
            self.cancel.set()
            self.message = "Отменяю загрузку или подготовку…"
            return True
        if action == "update:dismiss":
            if self.pending and data.get("version") == self.pending[1]["version"]:
                self._save({**self.feed,"dismissed":data["version"]})
            return True
        if self.busy:
            raise RuntimeError("Дождитесь завершения операции обновления.")
        if action == "update:save":
            if set(data) != {"automatic"} or type(data["automatic"]) is not bool:
                raise ValueError("Можно изменить только автоматическую проверку.")
            self._save({**self.feed, "automatic": data["automatic"]})
            self._schedule(1600)
        elif action == "update:check":
            self._check()
        elif action == "update:stage":
            self._idle()
            if self._retry_at():
                raise GitHubRateLimit(self._retry_at())
            if not self.pending:
                raise RuntimeError("Сначала проверьте наличие подписанного обновления.")
            if self.pending[1]["version"] in self.store.installed():
                raise RuntimeError("Копия этой версии уже сохранена. Центр обновлений не может подтвердить её для установки.")
            self._prepare()
        elif action == "update:launch":
            self._idle()
            target_version = data.get("version")
            rollback = self._rollback_versions()
            earlier = isinstance(target_version, str) and target_version in rollback
            if not earlier and not (self._prepared() and target_version == self.pending[1]["version"]):
                raise RuntimeError("Выбранная версия недоступна.")
            message = f"Закрыть текущий PySufler и запустить сохранённую версию {target_version}?"
            if QMessageBox.question(self.host.parent(),"Переключение версии",message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self._idle()
                target = (rollback[target_version] if earlier else self.store).select(target_version)
                env = {**os.environ,"APPDATA":str(appdata_base())}
                subprocess.Popen([str(target),"--wait-for-pysufler",str(os.getpid())],cwd=target.parent,env=env)
                if earlier and self.shared_profile:
                    self.store.activate_rollback(target_version)
                self.host.parent().close()
        else:
            raise ValueError("Неизвестная операция обновления.")
        return True

    def _run(self, operation, call):
        self.timer.stop()
        self.busy = operation
        self.transfer = None
        self.status = "checking" if operation == "check" else "preparing"
        self.message = ("Проверяю обновления…" if operation == "check"
                        else "Проверяю пакет и сохраняю резервную копию…")
        def work():
            try:
                result = call()
            except (UpdateCancelled, BadZipFile, httpx.HTTPError, OSError, ValueError) as exc:
                result = exc
            except Exception:
                result = ValueError("Не удалось подготовить обновление.")
            self.finished.emit(operation,result)
        threading.Thread(target=work,daemon=True,name="pysufler-update").start()

    def receive(self, operation, value):
        if operation == "confirm":
            self.confirming_update = False
            if not self.host._closed:
                self.host._emit({"updates": self.public()})
            return
        self.busy = ""
        self.cancel = self.transfer = None
        if self.host._closed:
            return
        if isinstance(value, Exception) and operation == "check":
            self.pending = None
        if isinstance(value, GitHubRateLimit):
            limits = self.check_state["limits"]
            limits[self.quota_identity] = value.retry_at
            self.check_state["limits"] = {key: deadline for key, deadline in limits.items()
                                          if type(deadline) is int and deadline > time.time()}
            self._persist_checks()
            self.status, self.message = "connection-error", str(value)
        elif isinstance(value, httpx.HTTPError):
            self.status, self.message = "connection-error", "Не удалось подключиться к серверу обновлений. Попробуйте позже."
        elif isinstance(value, (UpdateAuthenticityError, BadZipFile)):
            self.status, self.message = "authenticity-error", "Не удалось проверить подлинность обновления."
        elif isinstance(value, UpdateCancelled):
            self.status, self.message = "available", "Подготовка отменена. Можно повторить загрузку."
        elif isinstance(value, Exception):
            self.status, self.message = "error", "Не удалось проверить или сохранить обновление. Попробуйте ещё раз."
        elif operation == "check":
            cache, value = value
            sources = self.check_state["sources"]
            sources.pop(self.source_identity, None)
            sources[self.source_identity] = {"cache": cache, "lastChecked": int(time.time())}
            self.check_state["sources"] = dict(list(sources.items())[-6:])
            self.check_state["limits"].pop(self.quota_identity, None)
            self._persist_checks()
            self.pending = value
            if self._prepared():
                self.status, self.message = "ready", "Обновление готово к установке."
            elif value:
                self.status, self.message = "available", "Доступно обновление."
            else:
                self.status, self.message = "up-to-date", "Установлена актуальная версия."
        else:
            self.check_state["prepared"] = {value["version"]: value["sha256"]}
            self._persist_checks()
            self.status, self.message = "ready", "Обновление готово к установке."
        self._schedule()
        self.host._emit()

    def receive_progress(self, value):
        if not self.host._closed and self.busy == "stage":
            self.transfer = value
            if self.cancel and not self.cancel.is_set():
                if value["received"] is None:
                    self.status, self.message = "preparing", "Проверяю пакет и сохраняю резервную копию…"
                else:
                    self.status, self.message = "downloading", "Скачиваю обновление…"
            self.host._emit({"updates":self.public()})

