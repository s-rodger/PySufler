"""Local, opt-in enrolment. QWebChannel never sees the code or application key."""
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .hub_pairing import PairError, TIMEOUT, receive
from .paired_hub import ROLE, HubProblem, discover_service, enroll
from .profiles import _atomic_json


def _fingerprint(path):
    if not path.exists():
        return None
    info = path.stat()
    return info.st_ino, info.st_size, info.st_mtime_ns


def accept_grant(draft, confirm, *, cancelled, ready):
    # The app keeps its existing profile until confirmation from BOTH processes.
    # A late storage failure can require re-pairing, but never activates another profile.
    previous = _fingerprint(draft.path)
    stage = draft.path.with_name(".hub-" + uuid4().hex)
    identifier = None

    def store(role, base, space, key):
        nonlocal identifier
        if cancelled() or previous != _fingerprint(draft.path):
            raise HubProblem("Профили были изменены. Повторите подключение.")
        identifier = enroll(draft, role, base, space, key)
        _atomic_json(stage, draft.document)

    try:
        receive(ROLE, confirm, store, cancelled=cancelled, ready=ready)
        if previous != _fingerprint(draft.path):
            raise HubProblem("Изменения профилей не перезаписаны. Повторите сопряжение в Hub.")
        os.replace(stage, draft.path)
        return identifier
    finally:
        stage.unlink(missing_ok=True)


class PairDialog(QDialog):
    compare = Signal(int, str, str)
    outcome = Signal(str, str)
    discovery = Signal(str)

    def __init__(self, parent, draft):
        super().__init__(parent)
        self.draft = draft
        self.identifier = None
        self.cancelled, self.agreed, self.ready = Event(), Event(), Event()
        self.until = monotonic() + TIMEOUT
        self.setWindowTitle("PySufler · AI Agent Hub")
        self.setMinimumWidth(435)
        self.resize(540, 320)
        self.setStyleSheet("""
            QDialog { background: #191b20; color: #e8e7f2; }
            QLabel { color: #ddddea; font: 10pt 'Segoe UI'; }
            QLabel#code { color: #b6a2ff; font: 600 24pt 'Segoe UI'; }
            QLabel#title { font: 600 13pt 'Segoe UI'; }
            QPushButton { color: #ededf5; background: #333541; padding: 10px 18px; border-radius: 8px; }
            QPushButton#allow { background: #7153cf; }
            QPushButton#allow:disabled { background: #323443; color: #9698b0; }
            QPushButton:focus { border: 1px solid #b6a2ff; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 21, 25, 21)
        layout.setSpacing(12)
        for label in ("title", "instructions", "service", "code", "time"):
            view = QLabel()
            view.setObjectName(label)
            view.setTextFormat(Qt.TextFormat.PlainText)
            view.setWordWrap(True)
            view.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
            layout.addWidget(view)
            setattr(self, label, view)
        self.title.setText("Сопряжение с AI Agent Hub")
        self.instructions.setText("В Hub выберите локальное пространство и откройте «Приложения → "
            "PySufler → Подключить». Нажмите «Сверить код». Допуск сохранится через Windows DPAPI.")
        self.code.setText("Ожидание Hub…")
        self.service.setText("Проверяю локальную службу…")
        self.confirm = QPushButton("Код совпадает")
        self.confirm.setObjectName("allow")
        self.confirm.setEnabled(False)
        self.confirm.setAutoDefault(False)
        self.confirm.clicked.connect(self._agree)
        self.dismiss = QPushButton("Отмена")
        self.dismiss.setDefault(True)
        self.dismiss.clicked.connect(self.reject)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.dismiss)
        actions.addWidget(self.confirm)
        layout.addLayout(actions)
        self.compare.connect(self._compare)
        self.outcome.connect(self._finish)
        self.discovery.connect(self.service.setText)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.worker = Thread(target=self._receive, daemon=True, name="hub-pair")

    def _compare(self, pid, path, code):
        if self.cancelled.is_set():
            return
        self.title.setText("Проверьте программу и код в обоих окнах")
        self.instructions.setText(f"PID {pid} · {Path(path)}\n\nПодтвердите только запущенный вами Hub. "
                                  "При несовпадении пути или кода нажмите «Отмена».")
        self.code.setText(code)
        self.confirm.setEnabled(True)

    def _agree(self):
        if not self.confirm.isEnabled():
            return
        self.confirm.setEnabled(False)
        self.code.setText("Подтверждение…")
        self.agreed.set()

    def _tick(self):
        seconds = max(0, int(self.until - monotonic()))
        self.time.setText(f"До закрытия канала · {seconds} с" if self.ready.is_set()
                          else "Открываем локальный канал Windows…")

    def _receive(self):
        if discover_service(self.cancelled.is_set):
            self.discovery.emit("Найдена работающая служба Hub.")
        else:
            self.discovery.emit("Запустите службу в выбранном пространстве Hub. Здесь открывается канал сопряжения.")

        def match(pid, path, code):
            self.compare.emit(pid, path, code)
            while not self.cancelled.is_set() and monotonic() < self.until:
                if self.agreed.wait(.05):
                    return not self.cancelled.is_set()
            return False

        try:
            identifier = accept_grant(self.draft, match, cancelled=self.cancelled.is_set, ready=self.ready.set)
        except (PairError, HubProblem) as exc:
            self.outcome.emit("", str(exc))
        except Exception:
            self.outcome.emit("", "Не удалось сохранить допуск. Проверьте права профиля и выполните сопряжение ещё раз.")
        else:
            self.outcome.emit(identifier, "")

    def _finish(self, identifier, error):
        self.timer.stop()
        self.identifier = identifier
        if identifier:
            self.accept()
        elif self.cancelled.is_set():
            super().reject()
        else:
            self.title.setText("Сопряжение не завершено")
            self.instructions.setText(error)
            self.code.clear()
            self.time.clear()
            self.dismiss.setText("Закрыть")
            self.confirm.hide()

    def reject(self):
        if self.worker.is_alive():
            self.cancelled.set()
            self.confirm.setEnabled(False)
            self.dismiss.setEnabled(False)
            self.code.setText("Завершение…")
        else:
            super().reject()

    def run(self):
        self._tick()
        self.timer.start(500)
        self.worker.start()
        self.exec()
        self.cancelled.set()
        self.worker.join(timeout=2)
        return self.identifier
