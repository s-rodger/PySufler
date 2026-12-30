"""Qt controls for the optional, locally pinned PySufler update feed."""
import subprocess
import sys
import threading
import time
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

import httpx
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLineEdit, QMessageBox

import config_manager as config
from .app_info import build_info
from .meeting_store import atomic_json
from .updates import GitHubRateLimit, PackageSource, UpdateCancelled, UpdateStore, github_repo, public_key, release_channel, version
import json
import os

DEFAULT_INTERVAL = 30
PUBLIC_REPOSITORY = "s-rodger/PySufler"
RELEASE_VERIFY_KEY = "c3fa7819cb4188beed4ad010db3e02b6404ad741d21f7b1ff849802ba825df73"


class UpdateBridge(QObject):
    finished = Signal(str, object)
    progress = Signal(object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        state = host.profiles.path.parent
        self.store = UpdateStore(state / "updates", state)
        self.settings = self.store.root / "feed.json"
        self.check_path = self.store.root / "check-state.json"
        self.current = build_info()["version"]
        self.defaults = {"repo":PUBLIC_REPOSITORY,"key":RELEASE_VERIFY_KEY,"protected":"",
                         "channel":release_channel(self.current),
                         "localFolder":"","dismissed":"","automatic":True,"autoDownload":False,"interval":DEFAULT_INTERVAL}
        self.feed = self.defaults.copy()
        try:
            self.feed.update({name: value for name,value in json.loads(
                self.settings.read_text(encoding="utf-8")).items()
                if name in self.defaults and type(value) is type(self.defaults[name])})
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        if self.feed["channel"] not in ("stable", "preview"):
            self.feed["channel"] = self.defaults["channel"]
        if not 5 <= self.feed["interval"] <= 1440:
            self.feed["interval"] = DEFAULT_INTERVAL
        self.check_state = {"sources": {}, "limits": {}}
        try:
            if not self.check_path.is_symlink() and self.check_path.stat().st_size <= 256 * 1024:
                cached = json.loads(self.check_path.read_text(encoding="utf-8"))
                for part in self.check_state:
                    if isinstance(cached.get(part), dict):
                        self.check_state[part] = cached[part]
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        self.pending = None
        self.busy = ""
        self.message = ""
        self.transfer = None
        self.cancel = None
        self.auto_attempted = ""
        self.finished.connect(self.receive)
        self.progress.connect(self.receive_progress)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._automatic_check)
        self._schedule(1600)

    def _identity(self):
        source = [self.feed[k] for k in ("repo", "key", "protected", "channel", "localFolder")]
        return sha256(json.dumps(source).encode()).hexdigest()

    def _quota(self):
        return sha256(self.feed["protected"].encode()).hexdigest()

    def _retry_at(self):
        value = self.check_state["limits"].get(self._quota(), 0)
        if self.feed["localFolder"] or type(value) is not int or value <= time.time():
            return 0
        return value

    def _last_check(self):
        value = self.check_state["sources"].get(self._identity(), {})
        return value if isinstance(value, dict) else {}

    def _persist_checks(self):
        try:
            self.check_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.check_path, self.check_state)
        except OSError:
            pass  # The current session still enforces the cooldown.

    def public(self):
        available = self.pending[1]["version"] if self.pending else ""
        versions = self.store.installed()
        prepared = available in versions
        downloaded = bool(self.pending and not prepared and self.store.cached(self.pending[1]).is_file())
        return {"repo": self.feed["repo"], "key": self.feed["key"], "hasToken": bool(self.feed["protected"]),
                "local": bool(self.feed["localFolder"]), "busy": self.busy, "message": self.message,
                "available": available, "notify": bool(available and available != self.feed["dismissed"]),
                "automatic": self.feed["automatic"], "interval": self.feed["interval"],
                "autoDownload":self.feed["autoDownload"], "downloaded":downloaded,"prepared":prepared,
                "versions": versions, "history": list(reversed(self.store.history()[-15:])),
                "current": self.current, "channel": self.feed["channel"],
                "notes": self.pending[1].get("notes","") if self.pending else "",
                "transfer": self.transfer, "lastChecked": self._last_check().get("lastChecked", 0),
                "retryAt": self._retry_at()}

    def _save(self, fields, *, reset=False):
        self.settings.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(self.settings, fields)
        self.feed = fields
        if reset:
            self.pending = None
            self.auto_attempted = ""
        self._schedule(1600 if reset else None)

    def _schedule(self, delay=None):
        self.timer.stop()
        if self.feed["automatic"] and self.feed["key"] and (self.feed["repo"] or self.feed["localFolder"]):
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
            self.message = str(GitHubRateLimit(self._retry_at()))
            self._schedule()
            return
        feed = self.feed.copy()
        identity = self._identity()
        cached = self._last_check().get("cache")
        cache = cached.copy() if isinstance(cached, dict) else {}
        folder = Path(feed["localFolder"]) if feed["localFolder"] else None
        def check():
            token = config._dpapi_unprotect(feed["protected"]) if feed["protected"] and not folder else ""
            source = PackageSource(folder=folder, repo=feed["repo"], key=feed["key"], token=token,
                                   channel=feed["channel"])
            manifest, assets = source.check(cache)
            pending = (source, manifest, assets) if version(manifest["version"]) > version(self.current) else None
            return identity, cache, pending
        self._run("check", check)

    def close(self):
        self.timer.stop()
        if self.cancel is not None:
            self.cancel.set()

    def _idle(self):
        host = self.host
        if (host.library.writer or host.library.token or getattr(host.library,"batch_active",None)
                or getattr(host.library,"batch_running",False) or host.session.is_generating or host.speech.busy()
                or host.session.audio.running or host.state.get("dialogue") or host.sample_recorder.active
                or host.agent.pending or any(row["state"] == "checking" for row in
                                             host.agent.store.snapshot(*host.agent.identity())["connections"])):
            raise RuntimeError("Остановите запись, обработку встречи и разговор перед обновлением.")

    def _transfer(self, *, prepare):
        source, manifest, assets = self.pending
        self.cancel = cancel = threading.Event()
        def progress(received,total,attempt):
            if received is None or received == 0 or received % (4 * 1024**2) == 0 or received == total:
                self.progress.emit({"received":received,"total":total,"attempt":attempt})
        if prepare:
            self._run("stage",lambda:self.store.stage(source,manifest,assets,self.current,
                           Path(sys.executable) if getattr(sys,"frozen",False) else None,
                           cancel=cancel, progress=progress))
        else:
            self._run("download",lambda:self.store.download_only(source,manifest,assets,cancel=cancel,progress=progress))

    def dispatch(self, action, data):
        if not action.startswith("update:"):
            return False
        if action == "update:cancel" and self.busy in ("stage","download") and self.cancel is not None:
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
            repo,key = data.get("repo",""),data.get("key","")
            channel = data.get("channel", self.feed["channel"])
            automatic = data.get("automatic", self.feed["automatic"])
            auto_download = data.get("autoDownload", self.feed["autoDownload"])
            interval = data.get("interval", self.feed["interval"])
            if channel not in ("stable", "preview"):
                raise ValueError("Неизвестный канал обновлений.")
            if type(automatic) is not bool or type(auto_download) is not bool or type(interval) is not int or not 5 <= interval <= 1440:
                raise ValueError("Выберите интервал от 5 до 1440 минут.")
            if repo:
                github_repo(repo)
            if key:
                public_key(key)
            same_repo = repo.casefold() == self.feed["repo"].casefold()
            same_feed = same_repo and key == self.feed["key"] and channel == self.feed["channel"]
            self._save({**self.feed,"repo":repo,"key":key,"channel":channel,"automatic":automatic,
                        "autoDownload":auto_download,"interval":interval,"dismissed":self.feed["dismissed"] if same_feed else "",
                        "protected":self.feed["protected"] if same_repo else ""}, reset=not same_feed)
            if same_feed and automatic:
                self._schedule(1600)
            self.message = "Настройки сохранены."
        elif action == "update:token":
            if not self.feed["repo"]:
                raise RuntimeError("Сначала сохраните имя репозитория GitHub.")
            dialog = QInputDialog(self.host.parent())
            dialog.setWindowTitle("Токен GitHub")
            dialog.setLabelText("Токен с правом чтения Contents выбранного репозитория. Пустое значение удаляет токен.")
            dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
            if dialog.exec():
                token = dialog.textValue().strip()
                dialog.setTextValue("")
                if len(token) > 400 or any(not c.isascii() or not c.isprintable() or c.isspace() for c in token):
                    raise RuntimeError("Неверный формат токена GitHub.")
                self._save({**self.feed,"protected":config._dpapi_protect(token) if token else ""}, reset=True)
            dialog.deleteLater()
        elif action == "update:local":
            folder = QFileDialog.getExistingDirectory(self.host.parent(),"Каталог подписанных пакетов")
            if folder:
                self._save({**self.feed,"localFolder":folder,"dismissed":""}, reset=True)
                self.message = "Выбран локальный каталог."
        elif action == "update:github":
            self._save({**self.feed,"localFolder":"","dismissed":""}, reset=True)
            self.message = "Выбран GitHub."
        elif action == "update:check":
            self._check()
        elif action == "update:stage":
            self._idle()
            if self._retry_at():
                raise GitHubRateLimit(self._retry_at())
            if not self.pending:
                raise RuntimeError("Сначала проверьте наличие подписанного обновления.")
            self._transfer(prepare=True)
        elif action == "update:launch":
            self._idle()
            target_version = data.get("version")
            if target_version not in self.store.installed():
                raise RuntimeError("Выбранная версия недоступна.")
            message = f"Закрыть текущий PySufler и запустить сохранённую версию {target_version}?"
            if QMessageBox.question(self.host.parent(),"Переключение версии",message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self._idle()
                target = self.store.select(target_version)
                from .app_info import appdata_base
                env = {**os.environ,"APPDATA":str(appdata_base())}
                subprocess.Popen([str(target),"--wait-for-pysufler",str(os.getpid())],cwd=target.parent,env=env)
                self.host.parent().close()
        else:
            raise ValueError("Неизвестная операция обновления.")
        return True

    def _run(self, operation, call):
        self.timer.stop()
        self.busy = operation
        self.transfer = None
        self.message = {"check":"Проверяю выпуск…","download":"Скачиваю пакет в фоне…",
                        "stage":"Проверяю пакет и сохраняю версию и резервную копию…"}[operation]
        def work():
            try:
                result = call()
            except UpdateCancelled:
                result = ValueError("Подготовка отменена. Доступную версию можно скачать повторно.")
            except httpx.HTTPStatusError as exc:
                result = ValueError(f"GitHub вернул HTTP {exc.response.status_code}. Проверьте репозиторий и права чтения.")
            except (BadZipFile,httpx.HTTPError,OSError) as exc:
                result = ValueError("Не удалось прочитать пакет, выполнить проверку сети или сохранить файлы обновления.")
            except ValueError as exc:
                result = exc
            except Exception:
                result = ValueError("Обновление не завершено. Проверьте настройки и свободное место.")
            self.finished.emit(operation,result)
        threading.Thread(target=work,daemon=True,name="pysufler-update").start()

    def receive(self, operation, value):
        self.busy = ""
        self.cancel = self.transfer = None
        if self.host._closed:
            return
        if isinstance(value, GitHubRateLimit):
            limits = self.check_state["limits"]
            limits[self._quota()] = value.retry_at
            self.check_state["limits"] = {key: deadline for key, deadline in limits.items()
                                          if type(deadline) is int and deadline > time.time()}
            self._persist_checks()
            self.message = str(value)
        elif isinstance(value, ValueError):
            self.message = str(value)
        elif operation == "check":
            identity, cache, value = value
            sources = self.check_state["sources"]
            sources.pop(identity, None)
            sources[identity] = {"cache": cache, "lastChecked": int(time.time())}
            self.check_state["sources"] = dict(list(sources.items())[-6:])
            if not self.feed["localFolder"]:
                self.check_state["limits"].pop(self._quota(), None)
            self._persist_checks()
            self.pending = value
            self.message = "Подпись проверена. Доступна новая версия." if value else "Более новой версии нет."
            if value:
                manifest = value[1]
                if manifest["version"] in self.store.installed():
                    self.message = "Версия подготовлена. Запустите её из списка сохранённых."
                elif self.store.cached(manifest).is_file():
                    self.message = "Пакет скачан. Можно подготовить установку."
                elif self.feed["automatic"] and self.feed["autoDownload"] and self.auto_attempted != manifest["sha256"]:
                    self.auto_attempted = manifest["sha256"]
                    self._transfer(prepare=False)
                    self.host._emit()
                    return
        elif operation == "download":
            self.message = "Пакет скачан и проверен. Можно подготовить установку."
        else:
            self.message = "Версия и резервная копия сохранены. Выберите запуск сохранённой версии."
        self._schedule()
        self.host._emit()

    def receive_progress(self, value):
        if not self.host._closed and self.busy in ("stage","download"):
            self.transfer = value
            self.host._emit({"updates":self.public()})

