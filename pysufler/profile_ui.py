"""Profile editor behavior using the existing soft-glass settings controls."""

import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QHBoxLayout

from .capabilities import CapabilityChecker
from .profiles import ProfileStore, PROVIDER_TYPES, save_global_settings
from .providers import ProviderRegistry, connection_identity
from .streaming import CancellationToken


class ProfileEvents(QObject):
    result = Signal(int, str, object)


class ProfileMainMixin:
    def _refresh_profile_bar(self):
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for item in self.profile_store.list_profiles():
            suffix = " · рабочий" if item["scope"] == "work" else ""
            self.profile_combo.addItem(item["name"] + suffix, item["id"])
        self.profile_combo.setCurrentIndex(self.profile_combo.findData(self.profile_store.active_id))
        self.profile_combo.blockSignals(False)
        record = self.profile_store.record(self.profile_store.active_id)
        models = record.get("model_ids", record.get("checks", {}).get("model_ids", []))
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for model in dict.fromkeys([self.settings["llm_model"]] + models):
            self.model_combo.addItem(model)
        self.model_combo.setCurrentText(self.settings["llm_model"])
        self.model_combo.blockSignals(False)
        self.connection_label.setText("AI: не проверено")

    def _apply_profile(self, draft):
        if self.is_recording:
            raise RuntimeError("Остановите запись перед сменой профиля")
        settings = draft.runtime_settings(self.settings)
        draft.persist()
        changed = self.session.configure(settings)
        self.settings, self.profile_store = settings, draft
        self._cancel_main_check()
        if changed:
            self.question_box.clear()
            self.answer_box.clear()
        self._generation_controls(False)
        self._refresh_profile_bar()
        self._refresh_mode_label()
        self.set_status("Профиль переключён; контекст очищен")

    def _choose_profile(self, index):
        identifier = self.profile_combo.itemData(index)
        if not identifier or identifier == self.profile_store.active_id:
            return
        try:
            draft = self.profile_store.fork()
            draft.activate(identifier)
            self._apply_profile(draft)
        except (OSError, RuntimeError, ValueError):
            self._refresh_profile_bar()
            self.set_status("Остановите запись и проверьте доступ к профилю и DPAPI")

    def _choose_model(self, index):
        model = self.model_combo.itemText(index)
        if model == self.settings["llm_model"]:
            return
        try:
            draft = self.profile_store.fork()
            draft.update(draft.active_id, {"llm_model": model})
            self._apply_profile(draft)
        except (OSError, RuntimeError, ValueError):
            self._refresh_profile_bar()
            self.set_status("Не удалось изменить модель; остановите запись")

    def _generation_controls(self, active):
        if hasattr(self, "stop_ai_btn"):
            self.stop_ai_btn.setEnabled(active)
            self.answer_btn.setEnabled(not active)

    def _receive_generation(self, generation, serial, kind, text):
        if not self.session.answer_is_current(generation, serial):
            return
        if kind == "started":
            self.answer_box.clear()
            self._generation_controls(True)
            self.connection_label.setText("AI: запрос...")
            self.set_status("Запрашиваю ответ...")
        elif kind == "text":
            self.answer_box.setPlainText(text)
            scrollbar = self.answer_box.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())
            self.connection_label.setText("AI: получает ответ")
        else:
            self._generation_controls(False)
            if kind == "completed":
                self.answer_box.setPlainText(text)
                self.connection_label.setText("AI: подключено")
                self.set_status("Ответ получен")
                self._refresh_mode_label()
            elif kind == "cancelled":
                self.connection_label.setText("AI: остановлено")
                self.set_status("Генерация остановлена; частичный ответ не сохранён")
            else:
                self.connection_label.setText("AI: ошибка")
                self.set_status("Ошибка: " + text)

    def _cancel_main_check(self):
        self._main_check_serial += 1
        if self._main_check_token:
            self._main_check_token.cancel()

    def _start_main_check(self):
        self._cancel_main_check()
        serial, settings = self._main_check_serial, dict(self.settings)
        self._main_check_token = CancellationToken()
        token = self._main_check_token
        self.connection_label.setText("AI: проверка...")
        import weakref
        reference = weakref.ref(self.profile_events)
        def work():
            try:
                result = CapabilityChecker().check(settings, token)
            except Exception:
                result = {"error": True}
            events = reference()
            if events is not None and not token.event.is_set():
                try:
                    events.result.emit(serial, "check", result)
                except RuntimeError:
                    pass
        threading.Thread(target=work, daemon=True).start()

    def _main_profile_result(self, serial, kind, report):
        if serial != self._main_check_serial:
            return
        if report.get("error"):
            self.connection_label.setText("AI: BLOCKED")
            self.set_status("Сервис недоступен. Проверьте адрес и авторизацию.")
            return
        self.profile_store.record(self.profile_store.active_id)["checks"] = report
        self.profile_store.record(self.profile_store.active_id)["model_ids"] = report.get("model_ids", [])
        try:
            self.profile_store.persist()
        except OSError:
            self.set_status("Проверка завершена; не удалось сохранить результат")
        self._refresh_profile_bar()
        success = report.get("generation") == "PASS"
        self.connection_label.setText("AI: проверено" if success else "AI: BLOCKED / FAIL")
        self.connection_label.setToolTip("\n".join(f"{key}: {value}" for key, value in report.items()
                                                 if key not in ("model_ids",)))
        self.set_status("Ответ: " + report.get("generation", "BLOCKED") +
                        " · Streaming: " + report.get("streaming", "BLOCKED") +
                        " · Tools: " + report.get("tools", "BLOCKED"))


class ProfileSettingsMixin:
    def init_profiles(self, settings, store=None):
        self.profile_store = (store.fork() if store else ProfileStore().load(settings))
        self._profile_loading = False
        self._profile_job = 0
        self._profile_token = None
        self.profile_events = ProfileEvents(self)
        self.profile_events.result.connect(self._profile_result)

    def build_profile_controls(self, page, settings):
        item = self.profile_store.record(self.profile_store.active_id)
        self.profile_select = self._combo([], "", 180)
        self.profile_name = self._line(item["name"])
        self.profile_name.setMaxLength(80)
        self.profile_scope = self._combo(["Личный", "Рабочий"], "Рабочий" if item["scope"] == "work" else "Личный", 160)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        for label, callback in (("Создать", self.new_profile), ("Копия", self.copy_profile), ("Удалить", self.delete_profile)):
            button = self._button(label)
            button.setMinimumWidth(0)
            button.clicked.connect(callback)
            actions.addWidget(button)
        self.stream_answers, stream_row = self._toggle_row("Показывать ответ постепенно", settings.get("stream_answers", True))
        self.ollama_think, think_row = self._toggle_row("Внутренние рассуждения Ollama", settings.get("ollama_think", False))
        self.clear_api_key, key_row = self._toggle_row("Удалить ключ этого профиля", False)
        page.addWidget(self._group("Профили", [
            self._setting_row("Активный профиль", "Изменения вступят в силу после сохранения.", self.profile_select),
            self._setting_row("Название", "Любое понятное название подключения.", self.profile_name),
            self._setting_row("Область", "Контекст личного и рабочего подключения не переносится.", self.profile_scope),
            self._setting_row("Управление", "Создание, копирование и удаление выполняются в черновике.", actions),
            self._setting_row("Потоковый ответ", "Выключите для API без streaming.", stream_row),
            self._setting_row("Рассуждения", "Только Ollama chat. Увеличивает задержку и расход лимита ответа.", think_row),
            self._setting_row("API-ключ", "Пустое поле сохраняет прежний ключ; этот переключатель удаляет его.", key_row),
        ]))
        self._refresh_profiles()
        self.profile_select.currentIndexChanged.connect(self._select_profile)

    def _refresh_profiles(self):
        self.profile_select.blockSignals(True)
        self.profile_select.clear()
        for item in self.profile_store.list_profiles():
            self.profile_select.addItem(item["name"], item["id"])
        self.profile_select.setCurrentIndex(self.profile_select.findData(self.profile_store.active_id))
        self.profile_select.blockSignals(False)

    def _stash_profile(self):
        if self._profile_loading:
            return
        key = self.api_key.text().strip() or ("" if self.clear_api_key.isChecked() else None)
        self.profile_store.update(
            self.profile_store.active_id, self._collect(), name=self.profile_name.text(),
            scope="work" if self.profile_scope.currentText() == "Рабочий" else "personal", api_key=key,
        )

    def _load_selected_profile(self):
        self._profile_loading = True
        try:
            item = self.profile_store.record(self.profile_store.active_id)
            settings = self.profile_store.runtime_settings(self._initial_settings)
            self.profile_name.setText(item["name"])
            self.profile_scope.setCurrentText("Рабочий" if item["scope"] == "work" else "Личный")
            self.llm_api_type.setCurrentText(settings["llm_api_type"])
            self.llm_url.setText(settings["llm_url"])
            self.llm_model.clear()
            self.llm_model.addItem(settings["llm_model"])
            for model in item.get("model_ids", []):
                if model != settings["llm_model"]:
                    self.llm_model.addItem(model)
            self.temperature.setValue(settings["temperature"])
            self.max_tokens.setValue(settings["max_tokens"])
            self.llm_timeout.setValue(settings["llm_timeout"])
            self.connect_timeout.setValue(settings.get("connect_timeout", 10))
            self.chat_id.setText(settings.get("openwebui_chat_id", ""))
            self.stream_answers.setChecked(settings.get("stream_answers", True))
            self.ollama_think.setChecked(settings.get("ollama_think", False))
            self.clear_api_key.setChecked(False)
            self._initial_api_key = settings["openai_api_key"]
            self.api_key.clear()
            self.api_key.setPlaceholderText("Защищённый ключ сохранён — введите новый для замены" if self._initial_api_key else "Введите API-ключ")
            self._initial_settings["connection_scope"] = item["scope"]
            self._initial_settings["active_profile_id"] = item["id"]
            self._cancel_profile_job()
            self._set_model_status("Подключение не проверено", "info")
        finally:
            self._profile_loading = False
        self._refresh_profiles()

    def _select_profile(self, index):
        identifier = self.profile_select.itemData(index)
        if self._profile_loading or not identifier or identifier == self.profile_store.active_id:
            return
        try:
            self._stash_profile()
            self.profile_store.activate(identifier)
            self._load_selected_profile()
        except (OSError, ValueError, RuntimeError):
            self._set_model_status("Не удалось открыть профиль. Проверьте адрес и DPAPI.", "error")
            self._refresh_profiles()

    def new_profile(self):
        try:
            self._stash_profile()
            identifier = self.profile_store.create("Новый профиль", self.llm_api_type.currentText())
            self.profile_store.activate(identifier)
            self._load_selected_profile()
        except (OSError, ValueError, RuntimeError):
            self._set_model_status("Проверьте адрес и доступность DPAPI перед созданием профиля.", "error")

    def copy_profile(self):
        try:
            self._stash_profile()
            identifier = self.profile_store.duplicate(self.profile_store.active_id)
            self.profile_store.activate(identifier)
            self._load_selected_profile()
        except (OSError, ValueError, RuntimeError):
            self._set_model_status("Не удалось скопировать профиль. Проверьте адрес и DPAPI.", "error")

    def delete_profile(self):
        if not self.show_result_dialog("Удаление профиля", [("warn", "Удалить профиль и его защищённый ключ после сохранения?")], "warn", "Удалить"):
            return
        try:
            self.profile_store.delete(self.profile_store.active_id)
            self._load_selected_profile()
        except ValueError:
            self._set_model_status("Последний профиль удалить нельзя", "warn")

    def _cancel_profile_job(self):
        self._profile_job += 1
        if self._profile_token:
            self._profile_token.cancel()

    def _start_profile_job(self, kind):
        self._cancel_profile_job()
        serial, settings = self._profile_job, dict(self._collect())
        self._job_identity = connection_identity(settings)
        self._job_think = settings.get("ollama_think", False)
        self._profile_token = CancellationToken()
        token = self._profile_token
        self._set_model_status("Проверяю подключение..." if kind == "check" else "Обновляю список моделей...", "info")
        # A weak Qt sender prevents workers retaining a closed dialog.
        import weakref
        reference = weakref.ref(self.profile_events)
        def work():
            try:
                if kind == "check":
                    result = CapabilityChecker().check(settings, token)
                else:
                    result = ProviderRegistry().create(settings).list_models()
            except Exception:
                result = {"error": "Сервис недоступен. Проверьте адрес, авторизацию и модель."}
            events = reference()
            if events is not None and not token.event.is_set():
                try:
                    events.result.emit(serial, kind, result)
                except RuntimeError:
                    pass
        threading.Thread(target=work, daemon=True).start()

    def _profile_result(self, serial, kind, result):
        if serial != self._profile_job:
            return
        current = self._collect()
        if connection_identity(current) != self._job_identity or current.get("ollama_think", False) != self._job_think:
            self._set_model_status("Параметры изменились. Повторите проверку подключения.", "info")
            return
        if isinstance(result, dict) and result.get("error"):
            self._set_model_status(result["error"], "error")
            return
        if kind == "models":
            current = self.llm_model.currentText()
            self.llm_model.clear()
            ids = [p.get("id") or p.get("name") or p.get("model") for p in result if isinstance(p, dict)]
            self.profile_store.record(self.profile_store.active_id)["model_ids"] = [p for p in ids if p]
            for name in dict.fromkeys([current] + [p for p in ids if p]):
                if name:
                    self.llm_model.addItem(name)
            self.llm_model.setCurrentText(current)
            self._set_model_status(f"Моделей найдено: {len(ids)}. Выбранная модель сохранена.", "ok")
        else:
            labels = {"server": "Сервер", "authorization": "Авторизация", "models": "Модель",
                      "generation": "Ответ", "streaming": "Streaming", "tools": "Tools"}
            self._set_model_status(" · ".join(f"{label}: {result.get(key, 'BLOCKED')}" for key, label in labels.items()),
                                   "ok" if result.get("generation") == "PASS" else "warn")
            self.profile_store.record(self.profile_store.active_id)["checks"] = result
            self.profile_store.record(self.profile_store.active_id)["model_ids"] = result.get("model_ids", [])

    def save_profile_settings(self):
        self._stash_profile()
        settings = self.profile_store.runtime_settings(self._collect())
        self.profile_store.persist()
        save_global_settings(settings)
        self.settings_result = settings

    def reject(self):
        self._cancel_profile_job()
        super().reject()

    def closeEvent(self, event):
        self._cancel_profile_job()
        super().closeEvent(event)
