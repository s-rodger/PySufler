"""A speaking style for the final model turn and local, deterministic text preparation."""
import re

SPOKEN_PROMPT = (
    "Ответ предназначен для произнесения вслух. Начни с сути, говори естественно от первого лица. "
    "Для простого вопроса хватит одной фразы. Если просят только число или слово, дай только его. "
    "Для пояснения используй до трёх коротких предложений без вступления, списков и таблиц. "
    "Читай сокращения естественно, "
    "сохраняй точные имена, числа, сроки и степень уверенности. Не додумывай факты."
)

TERMS = {
    "API": "эй пи ай", "AI": "эй ай", "LLM": "эл эл эм", "MCP": "эм си пи",
    "TTS": "ти ти эс", "STT": "эс ти ти", "XTTS": "икс ти ти эс", "HTTP": "эйч ти ти пи",
    "HTTPS": "эйч ти ти пи эс", "SQL": "эс кью эл", "GPU": "джи пи ю", "CPU": "си пи ю",
    "JSON": "джейсон", "SSH": "эс эс эйч", "GitLab": "Гитлаб", "GitHub": "Гитхаб",
    "PySufler": "Пайсуфлёр", "Whisper": "Виспер", "Jira": "Джира", "Python": "Пайтон",
    "CI/CD": "си ай си ди", "UI": "ю ай", "UX": "ю икс", "VPN": "ви пи эн",
    "DNS": "ди эн эс", "SSE": "эс эс и", "URL": "ю ар эл", "PCM": "пи си эм",
    "RAM": "оперативная память", "VRAM": "видеопамять", "CUDA": "ку́да",
    "Open WebUI": "Оупен Веб ю ай", "Ollama": "Оллама", "Docker": "Докер",
    "Kubernetes": "Кубернетес", "PostgreSQL": "Постгрес кью эл", "Windows": "Виндоус",
    "systemd": "систем ди", "Confluence": "Конфлюэнс", "TinyASR": "Тайни эй эс ар",
    "ТЗ": "техническое задание", "БД": "база данных", "РФ": "Российская Федерация",
}

_UNITS = {
    "мс": ("миллисекунда", "миллисекунды", "миллисекунд"),
    "сек": ("секунда", "секунды", "секунд"),
    "МБ": ("мегабайт", "мегабайта", "мегабайт"),
    "ГБ": ("гигабайт", "гигабайта", "гигабайт"),
    "МГц": ("мегагерц", "мегагерца", "мегагерц"),
    "ГГц": ("гигагерц", "гигагерца", "гигагерц"),
}


def _unit(match):
    number, unit = match.groups()
    forms = _UNITS[unit]
    if "." in number or "," in number:
        return number.replace(".", ",") + " " + forms[1]
    return _quantity(number, forms)


def _quantity(number, forms):
    value = int(number)
    last = value % 10
    index = 2 if 11 <= value % 100 <= 14 else 0 if last == 1 else 1 if 2 <= last <= 4 else 2
    return f"{value} {forms[index]}"


def _time(match):
    hours, minutes = match.groups()
    result = _quantity(hours, ("час", "часа", "часов"))
    if minutes != "00":
        result += " " + _quantity(minutes, ("минута", "минуты", "минут"))
    return result


def prepare(text, *, expand=False, custom=""):
    """Keep the original answer for display, history and context."""
    text = re.sub(r"\x60\x60\x60[\s\S]*?(?:\x60\x60\x60|$)", " ", text)
    text = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.split(r"(?im)^\s*(?:#+\s*)?(?:\*\*)?Источники\s*:", text, maxsplit=1)[0]
    text = re.sub(r"\[(?:\d{1,3}|(?:источник|реплика|source)\s*[:#]?\s*\d+)\]", "", text, flags=re.I)
    text = re.sub(r"(?im)^\s*(?:#+\s*)?(?:\*\*)?(?:По памяти совещаний|Общие знания модели|Найденные записи для проверки)(?:\*\*)?\s*$", "", text)
    text = re.sub(r"(?i)\b(?:https?://|www\.)[^\s<>]+", "", text)
    text = re.sub(r"(?m)^[ \t>#*|]+|[*_\x60]", "", text)
    if expand:
        text = re.sub(r"\bт\.\s*е\.", "то есть", text)
        text = re.sub(r"\bи\s+т\.\s*д\.", "и так далее", text)
        text = re.sub(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", _time, text)
        text = re.sub(r"(?<![\d.,])(\d{1,9})[ \t]*%",
                      lambda m: _quantity(m[1], ("процент", "процента", "процентов")), text)
        text = re.sub(r"(?<=\d)[ \t]*%", " процента", text)
        text = re.sub(r"(?<=\d)[ \t]*(МБ|ГБ|MB|GB)\s+(V?RAM)\b",
                      lambda m: " " + m[1] + (" видеопамяти" if m[2] == "VRAM" else " оперативной памяти"), text)
        text = re.sub(r"(?<=\d)[ \t]*(MB|GB|ms)\b",
                      lambda m: " " + {"GB": "ГБ", "MB": "МБ", "ms": "мс"}[m[1]], text)
        text = re.sub(r"(?<![\w.,])(\d{1,9}(?:[.,]\d+)?)[ \t]*(" + "|".join(_UNITS) + r")(?!\w)",
                      _unit, text)
        terms = dict(TERMS)
        for line in custom.splitlines():
            if "=" in line:
                key, value = map(str.strip, line.split("=", 1))
                if key and value:
                    terms[key] = value
        pattern = "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
        text = re.sub(r"(?<!\w)(?:" + pattern + r")(?!\w)", lambda m: terms[m.group()], text)
        text = re.sub(r"(?m)^\s*[-–•]\s+", "", text)
        text = re.sub(r"(?<![.!?…])\n+", ". ", text)
    text = re.sub(r"[ \t]+(?=[.,!?…;:])", "", text)
    return re.sub(r"\s+", " ", text).strip()


def sentences(text):
    """Split only at sentence boundaries, preserving decimals and abbreviations."""
    return re.split(r'(?<=[.!?…])\s+(?=[А-ЯЁA-Z0-9«])', text)
