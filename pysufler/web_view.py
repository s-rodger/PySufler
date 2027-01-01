"""Qt WebEngine classes, imported after the native window opens."""
from pathlib import Path
import sys

from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineUrlRequestInterceptor
from PySide6.QtWebEngineWidgets import QWebEngineView

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
FRONTEND = ROOT / "frontend" / "dist"


class LocalRequests(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, info):
        url = info.requestUrl()
        allowed = url.scheme() in ("qrc", "data", "blob")
        if url.isLocalFile():
            allowed = Path(url.toLocalFile()).resolve().is_relative_to(FRONTEND.resolve())
        if not allowed:
            info.block(True)


class LocalPage(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main):
        return url.isLocalFile() and Path(url.toLocalFile()).resolve() == (FRONTEND / "index.html").resolve()

    def javaScriptConsoleMessage(self, level, message, line, source):
        # Never log page content, model output or arguments of JS exceptions.
        pass


class LocalFileView(QWebEngineView):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if not event.mimeData().hasUrls():
            super().dropEvent(event)
            return
        urls = event.mimeData().urls()
        host = self.parent().backend
        try:
            if not urls or not all(url.isLocalFile() for url in urls):
                raise RuntimeError("Перетащите локальные файлы.")
            host.documents.attach([url.toLocalFile() for url in urls])
            host._emit()
        except (RuntimeError, OSError) as exc:
            host._error(str(exc))
        event.acceptProposedAction()


