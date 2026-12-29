"""Qt boundary for temporary document attachments and scoped transfer consent."""
import json
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox

from .documents import Document, FORMATS, MAX_FILES, Passage, evidence


class DocumentBridge(QObject):
    finished = Signal(int, object, object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.documents = []
        self.approved = None
        self.epoch = 0
        self.preview = None
        self.sources = []
        self.busy = False
        self.message = ""
        self.finished.connect(self.receive)

    def identity(self):
        settings = self.host.settings
        return (self.host.profiles.active_id, settings.get("connection_scope"), settings.get("_history_session"),
                settings.get("llm_api_type"), settings.get("llm_url"), settings.get("llm_model"),
                tuple(doc.id for doc in self.documents))

    def reset(self):
        self.epoch += 1
        self.documents.clear()
        self.approved = self.preview = None
        self.sources = []
        self.busy = False
        self.message = ""

    def public(self):
        return {"items": [d.summary() for d in self.documents], "approved": self.authorized(),
                "preview": self.preview, "sources": self.sources, "message": self.message,
                "busy": self.busy}

    def authorized(self):
        return bool(self.documents and self.approved == self.identity())

    def context(self, question):
        self.sources = evidence(self.documents,question) if self.authorized() else []
        if not self.sources:
            return ""
        return json.dumps([{k: row[k] for k in ("ref","name","location","text")} for row in self.sources],
                          ensure_ascii=False)

    def dispatch(self, action, data):
        if not action.startswith("document:"):
            return False
        if action in ("document:add", "document:remove", "document:allow", "document:revoke") and (
                self.host.session.is_generating or self.host.state.get("dialogue") or self.busy):
            raise RuntimeError("Остановите диалог и дождитесь обработки файла перед изменением вложений.")
        if action == "document:add":
            files, _ = QFileDialog.getOpenFileNames(self.host.parent(), "Добавить локальные документы", "",
                                                   "Документы (" + " ".join("*"+ext for ext in sorted(FORMATS)) + ")")
            if files:
                if len(files) + len(self.documents) > MAX_FILES:
                    raise RuntimeError(f"В одном разговоре можно открыть до {MAX_FILES} документов.")
                self.busy = True
                self.approved = None
                self.message = "Читаю документы локально…"
                epoch = self.epoch
                threading.Thread(target=self._read,args=(epoch,files),daemon=True,name="document-reader").start()
        elif action == "document:remove":
            self.documents[:] = [d for d in self.documents if d.id != data.get("id")]
            self.sources.clear()
            self.preview = self.approved = None
        elif action == "document:preview":
            doc = next((d for d in self.documents if d.id == data.get("id")),None)
            index = data.get("index",0)
            if doc is None or type(index) is not int or not 0 <= index < len(doc.passages):
                raise RuntimeError("Фрагмент больше не доступен.")
            passage = doc.passages[index]
            self.preview = {"id":doc.id,"index":index,"count":len(doc.passages),"name":doc.name,
                            "location":passage.location,"text":passage.text}
        elif action == "document:previewClose":
            self.preview = None
        elif action == "document:revoke":
            self.approved = None
            self.sources.clear()
        elif action == "document:allow":
            from .providers import uses_hub
            if (not self.documents or uses_hub(self.host.settings)
                    or self.host.settings.get("connection_scope") != "personal"
                    or self.host.state.get("answerSource") != "llm"):
                raise RuntimeError("Передача вложений доступна через личный прямой AI-профиль с источником «Обычный ответ».")
            self.host.settings.setdefault("_history_session", uuid.uuid4().hex)
            identity = self.identity()
            address = urlsplit(identity[4] or "")
            target = address.hostname or "Локальный AI"
            labels = "\n".join(d.name for d in self.documents)
            message = (f"Разрешить передачу релевантных фрагментов этих файлов в запросах этого разговора?\n\n"
                       f"Получатель: {target}\nМодель: {identity[5]}\n\n{labels}")
            if (QMessageBox.question(self.host.parent(),"Разрешить передачу вложений",message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
                    and identity == self.identity()):
                self.approved = identity
        else:
            raise ValueError("unknown document action")
        return True

    def _read(self, epoch, files):
        result, errors = [], []
        for source in files:
            if epoch != self.epoch:
                return
            path = Path(source)
            name = path.name[:180]
            base = [sys.executable] if getattr(sys,"frozen",False) else [
                sys.executable,"-B",str(Path(__file__).resolve().parents[1]/"meeting_helper_web_gui.py")]
            try:
                process = subprocess.run([*base,"--document-worker",str(path)],capture_output=True,timeout=18,
                                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0), check=True)
                payload = json.loads(process.stdout)
                if "error" in payload:
                    errors.append(f"{name}: {payload['error']}")
                    continue
                rows = tuple(Passage(*row) for row in payload["passages"])
                result.append(Document(uuid.uuid4().hex,name,rows,bool(payload["limited"])))
            except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
                errors.append(f"{name}: извлечение текста не завершилось.")
        self.finished.emit(epoch,result,errors)

    def receive(self, epoch, result, errors):
        if self.host._closed or epoch != self.epoch:
            return
        self.documents.extend(result)
        self.busy = False
        self.message = " ".join(errors) if errors else "Документы готовы к просмотру."
        self.host._emit()

