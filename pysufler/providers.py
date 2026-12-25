"""Explicit provider selection. No fallback or implicit network discovery."""

from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import requests

from meeting_helper import build_llm_request, parse_llm_response


@dataclass(frozen=True)
class ProviderCapabilities:
    # Stage 1 transports return complete answers; do not advertise untested tools.
    streaming: bool = False
    tools: bool = False


def connection_identity(settings):
    """In-memory identity; never log this tuple (it includes a credential)."""
    return tuple(settings.get(key, default) for key, default in (
        ("connection_scope", "personal"), ("llm_api_type", "openwebui"),
        ("llm_url", ""), ("llm_model", ""), ("openai_api_key", ""),
        ("openwebui_chat_id", ""), ("whisper_url", ""),
    ))


class ChatProvider:
    capabilities = ProviderCapabilities()

    def __init__(self, settings, transport=requests):
        self.settings = dict(settings)
        self.transport = transport

    def headers(self):
        key = self.settings.get("openai_api_key", "")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def models_url(self):
        parts = urlsplit(self.settings["llm_url"])
        api_type = self.settings["llm_api_type"]
        if api_type in ("ollama", "ollama_generate"):
            suffix, target = ("/api/chat" if api_type == "ollama" else "/api/generate"), "/api/tags"
        elif api_type == "openwebui":
            suffix, target = "/api/chat/completions", "/api/models"
        else:
            suffix, target = "/chat/completions", "/models"
        path = parts.path.rstrip("/")
        if not path.endswith(suffix):
            raise RuntimeError("URL LLM не соответствует выбранному типу API")
        return urlunsplit((parts.scheme, parts.netloc, path[:-len(suffix)] + target, "", ""))

    def _checked(self, response):
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            code = response.status_code
            if code == 404:
                detail = "Проверьте URL и модель. В Open WebUI очистите chat_id."
            elif code in (401, 403):
                detail = "Проверьте API-ключ и права доступа к модели."
            else:
                detail = "Сервер не выполнил запрос. Проверьте настройки LLM."
            raise RuntimeError(f"LLM HTTP {code}. {detail}") from exc
        return response

    def list_models(self):
        try:
            response = self.transport.get(self.models_url(), headers=self.headers(), timeout=10)
            data = self._checked(response).json()
            models = data.get("models", []) if self.settings["llm_api_type"] in (
                "ollama", "ollama_generate"
            ) else data.get("data", [])
            if not isinstance(models, list):
                raise ValueError("invalid model list")
            return models
        except requests.RequestException as exc:
            raise RuntimeError("Ошибка подключения к LLM. Проверьте доступность сервиса.") from exc
        except (ValueError, AttributeError) as exc:
            raise RuntimeError("LLM вернула некорректный список моделей") from exc

    def check_ready(self):
        models = self.list_models()
        ids = {item.get("id") or item.get("name") or item.get("model")
               for item in models if isinstance(item, dict)}
        if self.settings["llm_model"] not in ids:
            raise RuntimeError("Выбранная модель не найдена на сервере LLM")
        return models

    def complete(self, question, history=()):
        payload = build_llm_request(self.settings, question, list(history))
        if payload is None:
            raise RuntimeError("Некорректный тип API LLM")
        try:
            response = self.transport.post(
                self.settings["llm_url"], json=payload, headers=self.headers(),
                timeout=min(90, self.settings["llm_timeout"]),
            )
            self._checked(response)
        except requests.RequestException as exc:
            raise RuntimeError("Ошибка подключения к LLM. Проверьте доступность сервиса.") from exc
        try:
            answer = parse_llm_response(self.settings, response)
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError("empty answer")
            return answer
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            # Server bodies may contain private input; never include them in errors.
            raise RuntimeError("LLM вернула пустой или некорректный ответ") from exc


class ProviderRegistry:
    """Small factory registry; an integration registers its own adapter explicitly."""

    def __init__(self, transport=requests):
        self.transport = transport
        self._factories = {name: ChatProvider for name in (
            "openai", "openwebui", "ollama", "ollama_generate",
        )}

    def register(self, api_type, factory):
        self._factories[api_type] = factory

    def create(self, settings):
        api_type = settings.get("llm_api_type")
        if api_type not in self._factories:
            raise RuntimeError("Неизвестный тип API LLM; выберите поддерживаемый провайдер")
        return self._factories[api_type](dict(settings), transport=self.transport)
