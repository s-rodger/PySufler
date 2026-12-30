"""Bounded read-only requests for explicitly configured calendar connections."""
from hashlib import sha256
import re
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as XML

import httpx


DAV = "{DAV:}"
CAL = "{urn:ietf:params:xml:ns:caldav}"
HTTP_REDIRECTS = {301, 302, 307, 308}
MAX_REPLY = 8 * 1024 * 1024


class CalendarError(RuntimeError):
    pass


def origin(value):
    try:
        url = urlsplit(value)
        if (url.username is not None or url.password is not None or not url.hostname or url.fragment
                or url.port == 0 or re.search(r"[\\\s\x00-\x1f\x7f]", value)):
            raise ValueError()
        if url.scheme == "https":
            return url.scheme, url.hostname.casefold(), url.port or 443
        if url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"):
            return url.scheme, url.hostname.casefold(), url.port or 80
    except (ValueError, TypeError):
        pass
    raise CalendarError("Укажите URL HTTPS без логина и пароля. HTTP доступен только на этом компьютере.")


def linked(base, reference):
    if not reference or not isinstance(reference, str):
        raise CalendarError("Сервер не указал адрес календаря.")
    target = urljoin(base, reference)
    if origin(base) != origin(target):
        raise CalendarError("Переход на другой сервер календарей требует отдельного подключения.")
    return target


def identity(value):
    return sha256(value.encode("utf-8")).hexdigest()


def client():
    return httpx.Client(timeout=httpx.Timeout(12, connect=5), trust_env=False, follow_redirects=False)


def request(session, url, method, token, *, limit=MAX_REPLY, headers=None, body=None, auth=None,
            follow=False, accepted=(200,)):
    origin(url)
    for _ in range(4):
        token.check()
        try:
            with session.stream(method, url, headers=headers, content=body, auth=auth) as response:
                status = response.status_code
                if follow and status in HTTP_REDIRECTS:
                    url = linked(url, response.headers.get("location"))
                    continue
                if status in (401, 403):
                    raise CalendarError("Календарь отклонил вход или доступ. Проверьте разрешение и реквизиты.")
                if status == 429:
                    raise CalendarError("Календарь ограничил частоту запросов. Повторите позже.")
                if status not in accepted:
                    raise CalendarError(f"Календарь вернул HTTP {status}.")
                data = bytearray()
                for block in response.iter_bytes(chunk_size=65536):
                    token.check()
                    data.extend(block)
                    if len(data) > limit:
                        raise CalendarError("Ответ календаря превышает допустимый размер.")
                return bytes(data), response.headers, status
        except httpx.TimeoutException as exc:
            raise CalendarError("Календарь не ответил вовремя. Сохранённые события доступны.") from exc
        except httpx.HTTPError as exc:
            raise CalendarError("Не удалось подключиться к календарю. Проверьте сеть и HTTPS.") from exc
    raise CalendarError("Слишком много перенаправлений календаря.")


def xml_properties(body, *, strict=False):
    try:
        text = body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
            raise ValueError()
        document = XML.fromstring(text)
    except (ValueError, XML.ParseError) as exc:
        raise CalendarError("Не удалось разобрать ответ CalDAV.") from exc
    if document.tag != DAV + "multistatus":
        raise CalendarError("Сервер не вернул ответ CalDAV Multi-Status.")
    result = []
    for item in document.findall(DAV + "response"):
        settings = {}
        direct = item.findtext(DAV + "status", "")
        if strict and direct and not re.search(r"\s2\d\d(?:\s|$)", direct):
            raise CalendarError("CalDAV вернул неполный список событий. Сохранённая копия доступна.")
        for state in item.findall(DAV + "propstat"):
            status = state.findtext(DAV + "status", "")
            prop = state.find(DAV + "prop")
            if re.search(r"\s200(?:\s|$)", status) and prop is not None:
                settings.update({child.tag: child for child in prop})
        if strict and CAL + "calendar-data" not in settings:
            raise CalendarError("CalDAV не вернул данные события. Сохранённая копия доступна.")
        if settings:
            result.append((item.findtext(DAV + "href"), settings))
    return result
