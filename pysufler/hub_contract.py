"""Read the assigned model from an explicitly configured Hub v1 chat endpoint."""

from urllib.parse import urlsplit, urlunsplit

import httpx

from .app_info import VERSION


CHAT_PATH = "/hub/v1/pysufler/chat/completions"
CATALOG_PATH = "/hub/v1/pysufler/catalog"


def hub_headers(api_key):
    headers = {"X-Hub-Client-Version": VERSION}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def list_hub_models(chat_url, *, api_key, timeout=30, connect_timeout=10, transport=None):
    """Return None for a non-Hub path, [] for no assignment, or one model row.

    Pass the configured URL before provider-specific normalization. The stream
    field is the Hub's advertised capability and requires no generation probe.
    """
    url = chat_url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        raise RuntimeError("Некорректный адрес Hub") from None
    if parts.path != CHAT_PATH:
        return None

    try:
        valid = (
            parts.hostname and parts.port != 0
            and parts.username is None and parts.password is None
            and (parts.scheme == "https" or (
                parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
            ))
            and not any(char in url for char in "?#\\")
            and all(char.isprintable() and not char.isspace() for char in url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise RuntimeError("Некорректный адрес Hub")
    if any(not 33 <= ord(char) <= 126 for char in api_key):
        raise RuntimeError("Некорректный ключ Hub")

    catalog_url = urlunsplit((parts.scheme, parts.netloc, CATALOG_PATH, "", ""))
    headers = hub_headers(api_key)
    try:
        with httpx.Client(transport=transport, follow_redirects=False, trust_env=False,
                          timeout=httpx.Timeout(timeout, connect=min(timeout, connect_timeout))) as client:
            response = client.get(catalog_url, headers=headers)
    except (httpx.RequestError, httpx.InvalidURL):
        raise RuntimeError("Ошибка подключения к каталогу Hub") from None
    if response.status_code != 200:
        raise RuntimeError(f"LLM HTTP {response.status_code}. Каталог Hub недоступен.")

    invalid_catalog = "Hub вернул некорректный каталог моделей"
    try:
        catalog = response.json()
    except ValueError:
        raise RuntimeError(invalid_catalog) from None
    if (not isinstance(catalog, dict) or type(catalog.get("version")) is not int
            or catalog["version"] != 1 or catalog.get("client") != "pysufler" or "model" not in catalog):
        raise RuntimeError(invalid_catalog)

    model = catalog["model"]
    if model is None:
        return []
    if (not isinstance(model, dict) or not isinstance(model.get("id"), str)
            or not model["id"].strip() or type(model.get("stream")) is not bool):
        raise RuntimeError(invalid_catalog)
    return [{"id": model["id"], "stream": model["stream"]}]
