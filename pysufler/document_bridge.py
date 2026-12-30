"""Qt boundary for temporary document attachments and scoped transfer consent."""
import json
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from .documents import Document, FORMATS, IMAGES, MAX_FILES, Passage, evidence


class DocumentBridge(QObject):
    finished = Signal(int, object, object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.documents = []
        self.approved = None
        self.grant_revision = 0
        self.epoch = 0
        self.preview = None
        self.matches = []
        self.vision = False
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
        self.matches = []
        self.vision = False
        self.sources = []
        self.busy = False
        self.message = ""

    def public(self):
        return {"items": [d.summary() for d in self.documents], "approved": self.authorized(),
                "preview": self.preview, "sources": self.sources, "message": self.message,
                "busy": self.busy, "matches": self.matches, "vision": self.vision,
                "visionAvailable": self.host.settings.get("llm_api_type") in ("ollama", "openai")}

    def authorized(self):
        return bool(self.documents and self.approved == self.identity())

    def context(self, question, *, project=""):
        self.sources = evidence(self.documents, question, project=project) if self.authorized() else []
        if not self.sources:
            return ""
        return json.dumps([{k: row[k] for k in ("ref","name","location","text")} for row in self.sources],
                          ensure_ascii=False)

    def images(self, *, project=""):
        if self.vision and self.authorized():
            from .memory_query import fold
            import re

            match = re.compile(r"(?<!\w)" + re.escape(fold(project)) + r"(?!\w)") if project else None
            images = [doc for doc in self.documents if doc.image and (not match or match.search(fold(doc.name)))][:2]
            for index, doc in enumerate(images, 1):
                self.sources.append({"ref":f"I{index}","docId":doc.id,"index":0,"name":doc.name,
                                     "location":"Изображение","text":""})
            return [(doc.name, doc.image) for doc in images]
        return []

    def attach(self, files, temporary=None):
        try:
            if self.host.session.is_generating or self.host.state.get("dialogue") or self.busy:
                raise RuntimeError("Остановите диалог и дождитесь обработки файла перед изменением вложений.")
            if not files or len(files) + len(self.documents) > MAX_FILES:
                raise RuntimeError(f"В одном разговоре можно открыть до {MAX_FILES} документов.")
            self.busy = True
            self.approved = None
            self.message = "Читаю документы локально…"
            threading.Thread(target=self._read,args=(self.epoch,files,temporary),daemon=True,name="document-reader").start()
        except Exception:
            if temporary:
                temporary.cleanup()
            raise

    def paste(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        urls = mime.urls() if mime.hasUrls() else []
        if urls and all(url.isLocalFile() for url in urls):
            self.attach([url.toLocalFile() for url in urls])
        elif mime.hasImage():
            from PySide6.QtCore import Qt
            image = clipboard.image()
            if image.isNull() or image.width() * image.height() > 24_000_000:
                raise RuntimeError("Изображение слишком велико или недоступно.")
            if max(image.width(), image.height()) > 1440:
                image = image.scaled(1440, 1440, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            temporary = tempfile.TemporaryDirectory(prefix="pysufler-clipboard-")
            path = Path(temporary.name) / "Снимок.png"
            if not image.save(str(path), "PNG"):
                temporary.cleanup()
                raise RuntimeError("Не удалось прочитать изображение из буфера обмена.")
            self.attach([str(path)], temporary)
        else:
            raise RuntimeError("В буфере обмена нет локальных файлов или изображения.")

    def dispatch(self, action, data):
        if not action.startswith("document:"):
            return False
        if action in ("document:add", "document:paste", "document:remove", "document:allow", "document:revoke") and (
                self.host.session.is_generating or self.host.state.get("dialogue") or self.busy):
            raise RuntimeError("Остановите диалог и дождитесь обработки файла перед изменением вложений.")
        if action == "document:add":
            files, _ = QFileDialog.getOpenFileNames(self.host.parent(), "Добавить локальные документы", "",
                                                   "Документы и изображения (" + " ".join("*"+ext for ext in sorted(FORMATS | IMAGES)) + ")")
            if files:
                self.attach(files)
        elif action == "document:paste":
            self.paste()
        elif action == "document:remove":
            self.documents[:] = [d for d in self.documents if d.id != data.get("id")]
            self.sources.clear()
            self.matches = []
            self.preview = self.approved = None
        elif action == "document:search":
            query = str(data.get("query", ""))[:180].strip().casefold().replace("ё", "е")
            self.matches = []
            if query:
                for doc in self.documents:
                    for index, row in enumerate(doc.passages):
                        if query in (row.location + "\n" + row.text).casefold().replace("ё", "е"):
                            self.matches.append(dict(docId=doc.id,index=index,name=doc.name,location=row.location))
                        if len(self.matches) >= 30:
                            return True
        elif action == "document:preview":
            doc = next((d for d in self.documents if d.id == data.get("id")),None)
            index = data.get("index",0)
            if doc and doc.image and index == 0:
                self.preview = {"id":doc.id,"index":0,"count":1,"name":doc.name,
                                "location":"Изображение", "text":"", "image":doc.image}
                return True
            if doc is None or type(index) is not int or not 0 <= index < len(doc.passages):
                raise RuntimeError("Фрагмент больше не доступен.")
            passage = doc.passages[index]
            self.preview = {"id":doc.id,"index":index,"count":len(doc.passages),"name":doc.name,
                            "location":passage.location,"text":passage.text}
        elif action == "document:previewClose":
            self.preview = None
        elif action == "document:revoke":
            self.approved = None
            self.vision = False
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
            vision = data.get("vision") is True
            if vision and (not self.public()["visionAvailable"] or not any(d.image for d in self.documents)):
                raise RuntimeError("Выберите прямой Ollama или OpenAI-совместимый профиль с vision-моделью.")
            message = (f"Разрешить передачу релевантных фрагментов этих файлов в запросах этого разговора?\n\n"
                       f"Получатель: {target}\nМодель: {identity[5]}\n\n{labels}")
            if vision:
                message += "\n\nВ запросе может передаваться уменьшенная копия до двух изображений."
            if (QMessageBox.question(self.host.parent(),"Разрешить передачу вложений",message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
                    and identity == self.identity()):
                self.approved = identity
                self.grant_revision += 1
                self.vision = vision
        else:
            raise ValueError("unknown document action")
        return True

    def _read(self, epoch, files, temporary):
        try:
            self._read_files(epoch, files)
        finally:
            if temporary:
                temporary.cleanup()

    def _read_files(self, epoch, files):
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
                result.append(Document(uuid.uuid4().hex,name,rows,bool(payload["limited"]),
                                       payload["size"],payload.get("image","")))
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

