"""Independent connection profiles; legacy config/secrets remain compatible."""

import copy
import json
import os
import uuid

import config_manager as config
from .providers import completion_url, uses_hub
from .model_catalog import profile_catalog, selected_kind
from . import gateway
from .meeting_intelligence import task_prefixes

PROFILE_KEYS = {
    "llm_api_type", "llm_url", "llm_model", "openwebui_chat_id",
    "temperature", "max_tokens", "llm_timeout", "connect_timeout", "stream_answers", "ollama_think",
    "auth_method", "spoken_answers", "meeting_owner", "meeting_role", "meeting_task_prefixes", "openai_reasoning",
}
PROVIDER_TYPES = ("corporate", "ollama", "openwebui", "rustingstrata", "openai", "ollama_generate", "hub")
TEMPLATES = {
    "openai": "http://127.0.0.1:8000/v1",
    "corporate": "",
    "hub": "",
    "ollama": "http://127.0.0.1:11434",
    "ollama_generate": "http://127.0.0.1:11434",
    "openwebui": "http://127.0.0.1:3000",
    "rustingstrata": "http://127.0.0.1:8080/v1",
}


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False, indent=2)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class ProfileStore:
    def __init__(self, path=None):
        self.path = path or config.APP_DIR / "profiles.json"
        self.document = {"version": 1, "active_id": "", "profiles": []}

    def load(self, legacy_settings, persist_migration=False, *, allow_empty=False):
        if self.path.exists():
            try:
                document = json.loads(self.path.read_text(encoding="utf-8"))
                if document.get("version") != 1 or not isinstance(document.get("profiles"), list):
                    raise ValueError("unsupported profiles")
                ids = [p["id"] for p in document["profiles"]]
                if len(set(ids)) != len(ids) or (document["active_id"] not in ids and
                                                 (not allow_empty or document["active_id"] != "")):
                    raise ValueError("invalid profile identities")
                self.document = document
            except (ValueError, KeyError, TypeError) as exc:
                raise OSError("Не удалось прочитать профили. Исходный файл сохранён.") from exc
        else:
            if not allow_empty or any(legacy_settings.get(key) for key in ("llm_model", "openai_api_key")):
                identifier = self.create("Основной", legacy_settings.get("llm_api_type", "openwebui"),
                                         scope=legacy_settings.get("connection_scope", "personal"))
                self.update(identifier, legacy_settings, api_key=legacy_settings.get("openai_api_key", ""))
            if persist_migration:
                self.persist()
        return self

    def fork(self):
        result = ProfileStore(self.path)
        result.document = copy.deepcopy(self.document)
        return result

    @property
    def active_id(self):
        return self.document["active_id"]

    def record(self, identifier):
        for item in self.document["profiles"]:
            if item["id"] == identifier:
                return item
        raise ValueError("Профиль не найден")

    def list_profiles(self):
        return [{"id": p["id"], "name": p["name"], "scope": p["scope"],
                 "provider": p["settings"]["llm_api_type"]} for p in self.document["profiles"]]

    def create(self, name, provider="openai", scope="personal"):
        if provider not in PROVIDER_TYPES or scope not in ("personal", "work"):
            raise ValueError("Неизвестный тип профиля")
        identifier = uuid.uuid4().hex
        settings = {key: copy.deepcopy(config.DEFAULT_SETTINGS[key])
                    for key in PROFILE_KEYS if key in config.DEFAULT_SETTINGS}
        settings.update(llm_api_type=provider, llm_url=TEMPLATES[provider], stream_answers=True,
                        ollama_think=False, connect_timeout=10, auth_method="bearer", spoken_answers=False)
        self.document["profiles"].append({"id": identifier, "name": name.strip() or "Новый профиль",
                                          "scope": scope, "settings": settings, "api_key_dpapi": ""})
        if not self.active_id:
            self.document["active_id"] = identifier
        return identifier

    def update(self, identifier, settings, *, name=None, scope=None, api_key=None):
        item = self.record(identifier)
        settings = dict(settings)
        if "max_tokens" in settings and (type(settings["max_tokens"]) is not int or settings["max_tokens"] < 0):
            raise ValueError("Бюджет генерации должен быть целым числом от нуля.")
        if settings.get("openai_reasoning", "") not in ("", "none", "low"):
            raise ValueError("Неизвестный режим рассуждений.")
        for field in ("meeting_owner", "meeting_role"):
            if field in settings:
                value = settings[field]
                if not isinstance(value, str) or len(value) > 100 or any(ord(char) < 32 for char in value):
                    raise ValueError("Invalid meeting profile")
                settings[field] = " ".join(value.split())
        if "meeting_task_prefixes" in settings:
            settings["meeting_task_prefixes"] = ", ".join(task_prefixes(settings["meeting_task_prefixes"]))
        # Encrypt first. A DPAPI failure must not partially change the draft.
        encrypted = item.get("api_key_dpapi", "")
        if api_key is not None:
            try:
                encrypted = config._dpapi_protect(api_key) if api_key else ""
            except OSError as exc:
                raise OSError("Не удалось защитить ключ профиля через Windows DPAPI") from exc
        provider = settings.get("llm_api_type", item["settings"]["llm_api_type"])
        if provider != item["settings"]["llm_api_type"] and settings.get("llm_model", item["settings"]["llm_model"]) == item["settings"]["llm_model"]:
            settings["llm_model"] = ""
        if provider not in PROVIDER_TYPES or (scope is not None and scope not in ("personal", "work")):
            raise ValueError("Некорректный тип профиля")
        url = settings.get("llm_url", item["settings"]["llm_url"])
        method = settings.get("auth_method", item["settings"].get("auth_method", "bearer"))
        if method not in gateway.AUTH or type(settings.get("spoken_answers", False)) is not bool:
            raise RuntimeError("Проверьте параметры авторизации и ответа.")
        if item.get("template") == gateway.TEMPLATE:
            if (scope or item["scope"]) != "work":
                raise RuntimeError("HTTPS-шлюз доступен только в рабочем профиле.")
            gateway.validate_gateway(provider, url, method)
        if item.get("template") == "agent-hub-v1":
            if ((scope or item["scope"]) != "personal" or provider != "hub"
                    or method != "bearer" or api_key is not None or url != item["settings"]["llm_url"]):
                raise RuntimeError("Допуск, адрес и пространство Hub меняются только через сопряжение.")
            if ("llm_model" in settings and settings["llm_model"] != item["settings"]["llm_model"]
                    and settings["llm_model"] not in item.get("model_ids", [])):
                raise RuntimeError("Обновите каталог и выберите назначенную модель Hub.")
        if (api_key is None and encrypted and
                (url != item["settings"]["llm_url"] or provider != item["settings"]["llm_api_type"]
                 or method != item["settings"].get("auth_method", "bearer")
                 or scope is not None and scope != item["scope"])):
            raise RuntimeError("Перед сменой адреса, области или авторизации удалите ключ профиля и укажите его заново.")
        if url:
            completion_url(provider, url)
        if uses_hub({"llm_api_type": provider, "llm_url": url}) and method != "bearer":
            raise RuntimeError("AI Agent Hub v1 использует Bearer.")
        changed = api_key is not None or any(
            key in PROFILE_KEYS and item["settings"].get(key) != value for key, value in settings.items()
        ) or (scope is not None and scope != item["scope"])
        if changed:
            item.pop("checks", None)
            item.pop("model_error", None)
            if settings.get("llm_model", item["settings"]["llm_model"]) != item["settings"]["llm_model"]:
                item.pop("availability", None)
        if api_key is not None or (scope is not None and scope != item["scope"]) or any(
                                      item["settings"].get(key) != settings.get(key, item["settings"].get(key))
                                      for key in ("llm_api_type", "llm_url", "auth_method")):
            item.pop("model_ids", None)
            item.pop("model_catalog", None)
            item.pop("availability", None)
        item["settings"].update({key: copy.deepcopy(value) for key, value in settings.items() if key in PROFILE_KEYS})
        item["api_key_dpapi"] = encrypted
        if name is not None:
            item["name"] = name.strip() or "Профиль"
        if scope is not None:
            item["scope"] = scope

    def duplicate(self, identifier):
        source = copy.deepcopy(self.record(identifier))
        if source.get("template") == "agent-hub-v1":
            raise RuntimeError("Не копируйте допуск Hub. Для другого пространства выполните сопряжение.")
        if source.get("template") == gateway.TEMPLATE:
            source.pop("template")
            source.update(api_key_dpapi="")
            for key in ("availability", "checks", "model_ids", "model_catalog", "model_error"):
                source.pop(key, None)
        source["id"] = uuid.uuid4().hex
        source["name"] += " — копия"
        self.document["profiles"].append(source)
        return source["id"]

    def delete(self, identifier):
        self.record(identifier)
        if len(self.document["profiles"]) == 1:
            raise ValueError("Нельзя удалить последний профиль")
        self.document["profiles"] = [p for p in self.document["profiles"] if p["id"] != identifier]
        if self.active_id == identifier:
            self.document["active_id"] = self.document["profiles"][0]["id"]

    def activate(self, identifier):
        if identifier:
            self.record(identifier)
        self.document["active_id"] = identifier

    def runtime_settings(self, global_settings, identifier=None):
        selected = self.active_id if identifier is None else identifier
        if not selected:
            result = {key: copy.deepcopy(value) for key, value in global_settings.items()
                      if key not in PROFILE_KEYS and key not in ("_hub_link", "_hub_space", "_work_gateway")}
            result.update({key: copy.deepcopy(value) for key, value in config.DEFAULT_SETTINGS.items()
                           if key in PROFILE_KEYS})
            result.update(llm_url="", llm_model="", openai_api_key="", connection_scope="personal",
                          active_profile_id="local", profile_name="На этом компьютере")
            return result
        item = self.record(selected)
        try:
            key = config._dpapi_unprotect(item["api_key_dpapi"]) if item.get("api_key_dpapi") else ""
        except (OSError, ValueError) as exc:
            raise OSError("Ключ профиля недоступен этому пользователю Windows") from exc
        result = dict(global_settings)
        result.pop("_hub_link", None)
        result.pop("_hub_space", None)
        if item.get("template") == "agent-hub-v1":
            if item.get("scope") != "personal" or not item.get("hub_link_dpapi") or key:
                raise RuntimeError("Повторите сопряжение Hub в личном профиле.")
            result.update(_hub_link=item["hub_link_dpapi"], _hub_space=item["hub_space"])
        result.update(auth_method="bearer", spoken_answers=False, meeting_owner="", meeting_role="",
                      meeting_task_prefixes="", _work_gateway=item.get("template") == gateway.TEMPLATE)
        result.update(copy.deepcopy(item["settings"]))
        result.update(openai_api_key=key, connection_scope=item["scope"],
                      active_profile_id=item["id"], profile_name=item["name"])
        result.update(self.model_options(item))
        return result

    @staticmethod
    def model_options(item):
        name = item["settings"]["llm_model"]
        return {"_model_kind": selected_kind(item, name),
                "_hub_no_stream": item.get("checks", {}).get("streaming") == "UNSUPPORTED" or any(
                    row["id"] == name and row.get("stream") is False for row in profile_catalog(item))}

    def persist(self):
        _atomic_json(self.path, self.document)


def save_global_settings(runtime_settings):
    """Keep the old EXE's connection and credential; persist only global options."""
    from .stt_profiles import STT_PROFILE_KEYS
    legacy = config.load_config(import_env=False)
    excluded = PROFILE_KEYS | STT_PROFILE_KEYS | {"openai_api_key", "connection_scope", "active_profile_id", "profile_name", "active_stt_profile_id"}
    legacy.update({key: value for key, value in runtime_settings.items() if key not in excluded and not key.startswith("_")})
    config.save_config(legacy)
