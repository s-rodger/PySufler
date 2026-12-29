"""Qt controls for the optional, locally pinned PySufler update feed."""
import subprocess
import sys
import threading
from pathlib import Path
from zipfile import BadZipFile

import httpx
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLineEdit, QMessageBox

import config_manager as config
from .app_info import build_info
from .meeting_store import atomic_json
from .updates import PackageSource, UpdateCancelled, UpdateStore, github_repo, public_key, release_channel, version
import json
import os


class UpdateBridge(QObject):
    finished = Signal(str, object)
    progress = Signal(object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        state = host.profiles.path.parent
        self.store = UpdateStore(state / "updates", state)
        self.settings = self.store.root / "feed.json"
        self.current = build_info()["version"]
        self.defaults = {"repo":"","key":"","protected":"","channel":release_channel(self.current)}
        self.feed = self.defaults.copy()
        try:
            self.feed.update({name: value for name,value in json.loads(
                self.settings.read_text(encoding="utf-8")).items() if name in self.defaults and isinstance(value,str)})
        except (OSError,ValueError,TypeError,AttributeError):
            pass
        if self.feed["channel"] not in ("stable", "preview"):
            self.feed["channel"] = self.defaults["channel"]
        self.folder = None
        self.pending = None
        self.busy = ""
        self.message = ""
        self.transfer = None
        self.cancel = None
        self.finished.connect(self.receive)
        self.progress.connect(self.receive_progress)

    def public(self):
        return {"repo": self.feed["repo"], "key": self.feed["key"], "hasToken": bool(self.feed["protected"]),
                "local": self.folder is not None, "busy": self.busy, "message": self.message,
                "available": self.pending[1]["version"] if self.pending else "",
                "versions": self.store.installed(), "history": list(reversed(self.store.history()[-15:])),
                "current": self.current, "channel": self.feed["channel"],
                "notes": self.pending[1].get("notes","") if self.pending else "",
                "transfer": self.transfer}

    def _save(self, fields):
        self.settings.parent.mkdir(parents=True,exist_ok=True)
        atomic_json(self.settings, fields)
        self.feed = fields
        self.pending = None

    def _idle(self):
        host = self.host
        if host.library.writer or host.library.token or host.session.is_generating or host.speech.busy() or host.session.audio.running:
            raise RuntimeError("Остановите запись, обработку встречи и разговор перед обновлением.")

    def dispatch(self, action, data):
        if not action.startswith("update:"):
            return False
        if action == "update:cancel" and self.busy == "stage" and self.cancel is not None:
            self.cancel.set()
            self.message = "Отменяю загрузку или подготовку…"
            return True
        if self.busy:
            raise RuntimeError("Дождитесь завершения операции обновления.")
        if action == "update:save":
            repo,key = data.get("repo",""),data.get("key","")
            channel = data.get("channel", self.feed["channel"])
            if channel not in ("stable", "preview"):
                raise ValueError("Неизвестный канал обновлений.")
            if repo:
                github_repo(repo)
            if key:
                public_key(key)
            same_repo = repo.casefold() == self.feed["repo"].casefold()
            self._save({"repo":repo,"key":key,"channel":channel,
                        "protected":self.feed["protected"] if same_repo else ""})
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
                self._save({**self.feed,"protected":config._dpapi_protect(token) if token else ""})
            dialog.deleteLater()
        elif action == "update:local":
            folder = QFileDialog.getExistingDirectory(self.host.parent(),"Каталог подписанных пакетов")
            if folder:
                self.folder, self.pending = Path(folder), None
                self.message = "Выбран локальный каталог."
        elif action == "update:github":
            self.folder = self.pending = None
            self.message = "Выбран GitHub."
        elif action == "update:check":
            self.pending = None
            token = config._dpapi_unprotect(self.feed["protected"]) if self.feed["protected"] and not self.folder else ""
            source = PackageSource(folder=self.folder, repo=self.feed["repo"],key=self.feed["key"],token=token,
                                   channel=self.feed["channel"])
            def check():
                manifest, assets = source.check()
                return (source,manifest,assets) if version(manifest["version"]) > version(self.current) else None
            self._run("check",check)
        elif action == "update:stage":
            self._idle()
            if not self.pending:
                raise RuntimeError("Сначала проверьте наличие подписанного обновления.")
            source, manifest, assets = self.pending
            self.cancel = cancel = threading.Event()
            def progress(received,total,attempt):
                if received is None or received == 0 or received % (4 * 1024**2) == 0 or received == total:
                    self.progress.emit({"received":received,"total":total,"attempt":attempt})
            self._run("stage",lambda:self.store.stage(source,manifest,assets,self.current,
                       Path(sys.executable) if getattr(sys,"frozen",False) else None,
                       cancel=cancel, progress=progress))
        elif action == "update:launch":
            self._idle()
            target_version = data.get("version")
            if target_version not in self.store.installed():
                raise RuntimeError("Выбранная версия недоступна.")
            message = f"Закрыть текущий PySufler и запустить сохранённую версию {target_version}?"
            if QMessageBox.question(self.host.parent(),"Переключение версии",message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                target = self.store.select(target_version)
                subprocess.Popen([str(target),"--wait-for-pysufler",str(os.getpid())],cwd=target.parent)
                QTimer.singleShot(0,self.host.parent().close)
        else:
            raise ValueError("Неизвестная операция обновления.")
        return True

    def _run(self, operation, call):
        self.busy = operation
        self.transfer = None
        self.message = "Проверяю выпуск…" if operation == "check" else "Скачиваю и сохраняю версию и резервную копию…"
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
        if isinstance(value, ValueError):
            self.message = str(value)
        elif operation == "check":
            self.pending = value
            self.message = "Подпись проверена. Доступна новая версия." if value else "Более новой версии нет."
        else:
            self.pending = None
            self.message = "Версия и резервная копия сохранены. Выберите запуск сохранённой версии."
        self.host._emit()

    def receive_progress(self, value):
        if not self.host._closed and self.busy == "stage":
            self.transfer = value
            self.host._emit({"updates":self.public()})

