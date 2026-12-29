"""Safe AI diagnostics. Reachability of a gateway and successful inference are separate."""


class ProviderError(RuntimeError):
    def __init__(self, message, availability="reachable", *, status=None):
        super().__init__(message)
        self.availability = availability
        self.status = status


class GenerationBudgetError(ProviderError):
    pass


def connection_error():
    return ProviderError("Не удалось подключиться к серверу AI. Проверьте адрес, сеть и сертификат.", "offline")


def timeout_error():
    return ProviderError("Время ожидания ответа AI истекло. Проверьте нагрузку и таймаут профиля.", "unknown")


def http_error(code, *, catalog=False, hint=b""):
    state = "reachable"
    if code == 401:
        state, detail = "auth", "Авторизация отклонена. Проверьте API-ключ и способ авторизации."
    elif code == 403 and catalog:
        state, detail = "auth", "Нет доступа к каталогу. Проверьте права токена."
    elif code == 403:
        detail = "Нет прав на генерацию этой моделью. Проверьте разрешения профиля."
    elif 300 <= code < 400:
        detail = "Перенаправление запрещено. Укажите конечный адрес API."
    elif code == 429:
        detail = "Превышен лимит запросов. Повторите позже."
    elif catalog:
        detail = "Сервер ответил, но каталог моделей недоступен. Проверьте адрес API и права доступа."
    elif code == 400 and b"invalid model" in hint:
        detail = "Шлюз отклонил ID модели. Обновите каталог или выберите другую модель."
    elif code >= 500 and (b"out of memory" in hint or b"insufficient memory" in hint):
        detail = "Провайдеру не хватило памяти для загрузки модели. Выберите более лёгкую модель или повторите позже."
    elif code >= 500 and (b"server connection error" in hint or b"cannot connect to host" in hint):
        detail = "Шлюз доступен, но не смог подключиться к сервису выбранной модели. Выберите другую модель или проверьте её службу."
    elif code >= 500:
        detail = "Сервер доступен, но генерация выбранной моделью не удалась. Повторите позже или выберите другую модель."
    elif code == 404:
        detail = "Проверьте адрес API и доступность модели. В Open WebUI проверьте также chat_id."
    else:
        detail = "Запрос генерации отклонён. Проверьте модель и параметры запроса."
    return ProviderError(f"LLM HTTP {code}. {detail}", state, status=code)
