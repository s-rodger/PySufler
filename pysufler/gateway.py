"""Connection rules for the opt-in workplace gateway. No hostnames or credentials in templates."""
from urllib.parse import urlsplit

NAME = "HTTPS-шлюз"
# Stable storage identifier shared with earlier releases and rollback.
TEMPLATE = "pochtatech"
TYPES = {"corporate": "LiteLLM · OpenAI API", "openai": "OpenAI-compatible"}
AUTH = {"bearer": "Authorization · Bearer", "litellm": "X-LiteLLM-API-Key",
        "x-api-key": "X-API-Key", "api-key": "API-Key"}


def validate_gateway(api_type, url, method):
    if api_type not in TYPES or method not in AUTH:
        raise RuntimeError("Выберите формат API и способ авторизации шлюза.")
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https" and parts.hostname and parts.port != 0
                 and parts.username is None and parts.password is None
                 and not any(c in url for c in "?#\\")
                 and all(c.isprintable() and not c.isspace() for c in url)
                 and "/hub/v1/" not in parts.path)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeError("Укажите прямой HTTPS-адрес AI-шлюза без ключей, параметров и фрагментов.")


def auth_headers(method, token):
    if method not in AUTH:
        raise RuntimeError("Неизвестный способ авторизации.")
    if not token:
        return {}
    if not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise RuntimeError("Токен содержит недопустимые символы.")
    if method == "bearer":
        return {"Authorization": f"Bearer {token}"}
    return {AUTH[method]: token}


def configure_gateway(store, *, api_type, url, method, token):
    """Update an explicit workplace preset without activating it or borrowing a personal key."""
    validate_gateway(api_type, url, method)
    if not token:
        raise RuntimeError("Введите API-токен.")
    auth_headers(method, token)
    identifier = next((p["id"] for p in store.document["profiles"] if p.get("template") == TEMPLATE), None)
    if not identifier:
        identifier = store.create(NAME, api_type, "work")
        store.record(identifier)["template"] = TEMPLATE
    previous = store.record(identifier)["settings"]
    settings = dict(llm_api_type=api_type, llm_url=url, auth_method=method)
    if not previous.get("llm_url") or previous.get("llm_url") != url or previous["llm_api_type"] != api_type:
        settings.update(llm_model="", spoken_answers=True)
    store.update(identifier, settings, scope="work", api_key=token)
    return identifier
