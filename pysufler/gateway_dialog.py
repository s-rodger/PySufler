"""Native input only. Never place tokens on the WebChannel or in process arguments."""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)

from .gateway import AUTH, NAME, TYPES, configure_gateway


class _Choice(QComboBox):
    """Keep the Windows drop-down affordance visible on a dark background."""
    def paintEvent(self, event):
        super().paintEvent(event)
        x, y = self.width() - 17, self.height() / 2
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor("#c8c4de"), 1.6))
            painter.drawPolyline(QPolygonF([QPointF(x-4, y-2), QPointF(x, y+2), QPointF(x+4, y-2)]))


class GatewayDialog(QDialog):
    def __init__(self, parent, draft, initial=None):
        super().__init__(parent)
        self.draft = draft
        self.identifier = None
        values = initial or {}
        self.setWindowTitle("PySufler · " + NAME)
        self.setMinimumWidth(440)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setStyleSheet("""
            QDialog {background:#17181e} QLabel {color:#dadce6;font:14px 'Segoe UI'}
            QLabel#title {font-size:23px;font-weight:600;color:#f5f4fc}
            QLabel#hint {color:#b4b6c8} QLabel#error {color:#ffabb3}
            QLineEdit, QComboBox, QPushButton {border:none;border-radius:10px;padding:10px 12px;
                background:#2b2d38;color:#f2f1ff;font:14px 'Segoe UI'}
            QLineEdit:focus,QComboBox:focus,QPushButton:focus{background:#39364c}
            QComboBox::drop-down {width:30px;border:0;background:transparent}
            QComboBox::down-arrow {image:none}
            QComboBox QAbstractItemView {background:#252631;color:#f2f1ff;selection-background-color:#49465e}
            QPushButton:hover {background:#3c3e4c}
            QPushButton#save {background:#c0afff;color:#211e2c;font-weight:600}
            QPushButton#save:hover {background:#d2c5ff}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 22, 25, 24)
        layout.setSpacing(10)

        def label(text, name=""):
            item = QLabel(text)
            item.setObjectName(name)
            item.setWordWrap(True)
            item.setTextFormat(Qt.PlainText)
            layout.addWidget(item)
            return item

        def combo(title, choices, value):
            label(title)
            control = _Choice()
            control.setAccessibleName(title)
            for k, v in choices.items():
                control.addItem(v, k)
            control.setCurrentIndex(max(0, control.findData(value)))
            layout.addWidget(control)
            return control

        label(NAME, "title")
        label("Отдельное рабочее подключение. Проверьте адрес перед вводом токена. "
              "После сохранения PySufler запросит только каталог моделей.", "hint")
        self.api = combo("Тип API", TYPES, values.get("llm_api_type", "corporate"))
        label("Адрес шлюза")
        self.url = QLineEdit(values.get("llm_url", ""))
        self.url.setPlaceholderText("https://…/v1")
        self.url.setAccessibleName("Адрес шлюза")
        self.url.setMaxLength(1024)
        layout.addWidget(self.url)
        self.auth = combo("Авторизация", AUTH, values.get("auth_method", "bearer"))
        label("API-токен")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setAccessibleName("API-токен")
        self.token.setMaxLength(8192)
        self.token.setPlaceholderText("Только токен, без префикса Bearer")
        layout.addWidget(self.token)
        label("Токен защищён Windows DPAPI. Доступен только вашей учётной записи Windows.", "hint")
        self.error = label("", "error")
        self.error.hide()
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("Сохранить и загрузить модели")
        save.setObjectName("save")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        self.resize(524, self.sizeHint().height())
        (self.token if self.url.text() else self.url).setFocus()

    def accept(self):
        try:
            self.identifier = configure_gateway(
                self.draft, api_type=self.api.currentData(), url=self.url.text().strip(),
                method=self.auth.currentData(), token=self.token.text().strip())
        except (OSError, RuntimeError) as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.token.clear()
        super().accept()

    def reject(self):
        self.token.clear()
        super().reject()
