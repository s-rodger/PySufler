"""Local-only React host. One window/view/backend for full and compact modes."""

import base64
import json
import sys
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QSystemTrayIcon
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor
from PySide6.QtWebEngineWidgets import QWebEngineView

import config_manager as config
from .profiles import _atomic_json
from .web_backend import WebBackend
from .app_info import APP_ID
from .windows_brand import set_app_id, titlebar_theme
from .instance_guard import InstanceGuard, run_desktop, show_existing
from .startup_timing import mark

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


class WebWindow(QMainWindow):
    def __init__(self, *, backend_factory=WebBackend):
        super().__init__()
        self.setWindowTitle("PySufler")
        self.setWindowIcon(QIcon(str(ROOT / "meeting_helper.ico")))
        self.setMinimumSize(420, 580)
        self.resize(1240, 900)
        self.preferences_path = config.APP_DIR / "ui.json"
        try:
            self.preferences = json.loads(self.preferences_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.preferences = {}
        self.backend = backend_factory(self)
        mark("backend-created")
        self.backend.ui.update({k: v for k, v in self.preferences.items()
                                if k in ("theme", "collapsed", "mode", "topmost", "split", "questionFont", "answerFont", "compactQuestionCollapsed", "quickAnswers", "onboardingDone", "dialogueBarge")})
        self.backend.window_action.connect(self._window_action)
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.tray.setToolTip("PySufler")
            menu = QMenu(self)
            menu.addAction("Открыть PySufler", lambda: show_existing(self))
            menu.addAction("Выйти", self.close)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()
        self.view = LocalFileView(self)
        self.profile = QWebEngineProfile(self)  # off-the-record: no cookie/cache profile
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.NoPersistentCookies)
        self.interceptor = LocalRequests(self.profile)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.page = LocalPage(self.profile, self.view)
        self.view.setPage(self.page)
        self.page.setBackgroundColor(QColor("#101114"))
        options = self.page.settings()
        for flag in (QWebEngineSettings.LocalStorageEnabled, QWebEngineSettings.LocalContentCanAccessRemoteUrls,
                     QWebEngineSettings.JavascriptCanOpenWindows, QWebEngineSettings.JavascriptCanAccessClipboard,
                     QWebEngineSettings.PluginsEnabled):
            options.setAttribute(flag, False)
        self.channel = QWebChannel(self.page)
        self.channel.registerObject("backend", self.backend)
        self.page.setWebChannel(self.channel)
        self.setCentralWidget(self.view)
        self._restore_mode(initial=True)
        self._dwm_result={}
        QApplication.styleHints().colorSchemeChanged.connect(lambda *_:self._apply_native_theme())
        self.page.renderProcessTerminated.connect(self._renderer_failed)
        if not (FRONTEND / "index.html").exists():
            raise RuntimeError("Frontend не собран. Выполните npm ci и npm run build в frontend, либо запустите --classic.")
        self.view.load(QUrl.fromLocalFile(str(FRONTEND / "index.html")))
        mark("webengine-load-requested")

    def _apply_native_theme(self):
        theme=self.backend.ui.get('theme','dark')
        dark=theme=='dark' or (theme=='system' and QApplication.styleHints().colorScheme()==Qt.ColorScheme.Dark)
        try:
            self._dwm_result=titlebar_theme(int(self.winId()),dark)
        except (OSError,AttributeError):self._dwm_result={}
        background,foreground,border=('#2a2d35','#f0f1f5','#30333c') if dark else ('#e6e8f0','#242735','#dfe2eb')
        QApplication.instance().setStyleSheet(f'QToolTip{{background:{background};color:{foreground};border:1px solid {border};border-radius:8px;padding:8px;font:12px "Segoe UI";}}')
        self.page.setBackgroundColor(QColor('#101114' if dark else '#f4f5f8'))

    def showEvent(self,event):
        super().showEvent(event)
        if not getattr(self, "_startup_visible", False):
            self._startup_visible = True
            mark("window-shown")
        QTimer.singleShot(0,self._apply_native_theme)
        handle = self.windowHandle()
        if handle and handle is not getattr(self, "_screen_handle", None):
            self._screen_handle = handle
            handle.screenChanged.connect(self._screen_changed)

    def _screen_changed(self, *_):
        QTimer.singleShot(0, self._fit_screen)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and getattr(self, "tray", None) and self.isMinimized():
            QTimer.singleShot(0, self._hide_minimized)

    def _hide_minimized(self):
        if self.isMinimized():
            self.hide()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            show_existing(self)

    def _save_preferences(self):
        mode = self.backend.ui["mode"]
        self.preferences.update(self.backend.ui)
        self.preferences[mode + "Geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
        try:
            _atomic_json(self.preferences_path, self.preferences)
        except OSError:
            self.backend._error("Не удалось сохранить положение окна. Проверьте права на каталог настроек.")

    def _restore_mode(self, initial=False):
        compact = self.backend.ui["mode"] == "compact"
        self.setMinimumSize(0, 0)
        geometry = self.preferences.get(self.backend.ui["mode"] + "Geometry")
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        else:
            self.resize(480, 650) if compact else self.resize(1240, 900)
        self._fit_screen()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(self.backend.ui.get("topmost", False)))
        if not initial:
            self.show()

    def _fit_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry()
        # Leave space for the native title bar and resize handles even before
        # the very first show(), when Qt reports an empty frame margin.
        width = max(1, available.width() - 16)
        height = max(1, available.height() - 48)
        self.setMinimumSize(min(400 if self.backend.ui["mode"] == "compact" else 420, width),
                            min(430 if self.backend.ui["mode"] == "compact" else 580, height))
        if self.isMaximized() or self.isFullScreen():
            return
        self.resize(min(self.width(), width), min(self.height(), height))
        frame = self.frameGeometry()
        if not available.contains(frame):
            self.move(max(available.x(), min(frame.x(), available.right() + 1 - frame.width())),
                      max(available.y(), min(frame.y(), available.bottom() + 1 - frame.height())))

    def _window_action(self, action, payload):
        if action == "archive":
            indicator = {"recording": "● Запись встречи", "paused": "Пауза записи"}.get(payload)
            self.setWindowTitle("PySufler — " + indicator if indicator else "PySufler")
            if self.tray:
                self.tray.setToolTip(self.windowTitle())
            return
        if action == "close":
            self.close()
        elif action == "minimize":
            self.showMinimized()
        elif action == "maximize":
            self.showNormal() if self.isMaximized() else self.showMaximized()
        elif action == "mode":
            old = "full" if payload == "compact" else "compact"
            self.preferences[old + "Geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self._restore_mode()
            self._save_preferences()
        else:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, bool(self.backend.ui.get("topmost", False)))
            self.show()
            self._save_preferences()
        self._apply_native_theme()

    def _renderer_failed(self, *args):
        # Never leave a disk recorder active without its visible controls.
        try:
            self.backend.interrupt()
        finally:
            QTimer.singleShot(300, self.view.reload)

    def closeEvent(self, event):
        if getattr(getattr(self.backend, "updates", None), "busy", "") == "stage":
            event.ignore()
            show_existing(self)
            self.backend._error("Дождитесь сохранения резервной копии и новой версии или отмените подготовку.")
            return
        self._save_preferences()
        self.backend.close()
        if self.tray:
            self.tray.hide()
        event.accept()


def main(*, migration=None, migration_version=""):
    set_app_id(APP_ID)
    app = QApplication.instance() or QApplication(sys.argv)
    mark("qt-application")
    app.setApplicationName("PySufler")
    app.setWindowIcon(QIcon(str(ROOT / "meeting_helper.ico")))
    def create_window():
        if migration and not config.APP_DIR.exists() and (migration / "profiles.json").is_file():
            from sqlite3 import Error as SQLiteError
            from PySide6.QtWidgets import QMessageBox
            from .profile_migration import migrate_profile

            if QMessageBox.question(
                    None, "Перенос профиля PySufler",
                    f"Закройте PySufler {migration_version} перед переносом. Скопировать его настройки и данные в отдельный профиль?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                return None
            owner = InstanceGuard(migration)
            try:
                if not owner.try_reserve():
                    raise ValueError(f"Исходный профиль занят. Закройте PySufler {migration_version} и повторите запуск.")
                migrate_profile(migration, config.APP_DIR)
                mark("migration-completed")
            except (OSError, RuntimeError, SQLiteError, ValueError) as exc:
                message = str(exc) if isinstance(exc, ValueError) else "Проверьте доступ к файлам и свободное место."
                QMessageBox.warning(None, "Перенос не завершён", message)
                return None
            finally:
                owner.close()
        return WebWindow()

    return run_desktop(app, config.APP_DIR, create_window)
