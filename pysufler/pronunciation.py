"""Prepare a private copy for synthesis. Display and history keep the original."""
import re
import unicodedata
from datetime import date
from functools import lru_cache
from urllib.parse import urlsplit

import httpx

from . import oral

STYLES = {
    "neutral": "Формулируй нейтрально.",
    "natural": "Отвечай разговорным русским, короткими связанными предложениями.",
    "business": "Говори деловым языком. Сохраняй даты, условия и технические названия.",
    "friendly": "Говори спокойно и дружелюбно, без фамильярности.",
    "brief": "Начни с сути. Умести ответ в одно-три предложения.",
}
DEFAULT = {"enabled": False, "accents": False, "ipa": False, "style": "neutral",
           "answer_style": "neutral", "ruaccent_url": "", "rules": [],
           "pause_style": "preserve", "silero_marks": False,
           "expressive": False, "expressive_strength": 75, "schema_compatible": False}
VOWELS = "аеёиоуыэюя"
ACCENT = "\u0301"
YO = {"елка": "ёлка", "елки": "ёлки", "елку": "ёлку", "зеленый": "зелёный",
      "зеленые": "зелёные", "расчет": "расчёт", "отчет": "отчёт", "еще": "ещё",
      "приемка": "приёмка", "приемки": "приёмки", "платеж": "платёж",
      "отчеты": "отчёты", "отчета": "отчёта", "отчете": "отчёте",
      "подтвержден": "подтверждён", "подтвержденный": "подтверждённый",
      "подключен": "подключён", "включен": "включён", "учет": "учёт"}
# These pronunciations are known for Russian Piper's eSpeak phoneme inventory.
PHONES = {"за́мок": "zˈamək", "замо́к": "zamˈok", "му́ка": "mˈukə", "мука́": "mukˈa"}
CONTEXT = {"замок": (("крепост", "старинн", "древн", "дворец", "экскурс"), ("двер", "ключ", "слесар")),
           "мука": (("нестерпим", "страдан", "задержка", "настоящая"), ("пшенич", "теста", "мукомол")),
           "орган": (("сердце", "тела", "внутренний", "власти"), ("играл", "концерт", "клавиш"))}
SMALL = ("ноль один два три четыре пять шесть семь восемь девять десять одиннадцать "
         "двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать").split()
TENS = "ноль десять двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
HUNDREDS = "ноль сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split()
ORDINALS = ("первого второго третьего четвёртого пятого шестого седьмого восьмого девятого "
            "десятого одиннадцатого двенадцатого тринадцатого четырнадцатого пятнадцатого "
            "шестнадцатого семнадцатого восемнадцатого девятнадцатого двадцатого").split()
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DENOMINATORS = {1: ("десятая", "десятых"), 2: ("сотая", "сотых"), 3: ("тысячная", "тысячных")}


def _form(n, variants):
    return variants[0 if n % 10 == 1 and n % 100 != 11 else
                    1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2]


def number(n, feminine=False):
    if n < 0:
        return "минус " + number(-n, feminine)
    if n >= 1_000_000_000:
        return " ".join(SMALL[int(digit)] for digit in str(n))
    if n >= 1000:
        scale, forms = ((1_000_000, ("миллион", "миллиона", "миллионов")) if n >= 1_000_000 else
                        (1000, ("тысяча", "тысячи", "тысяч")))
        prefix, remainder = divmod(n, scale)
        return " ".join(filter(None, (number(prefix, scale == 1000), _form(prefix, forms),
                                     number(remainder, feminine) if remainder else "")))
    if n >= 100:
        return HUNDREDS[n // 100] + (" " + number(n % 100, feminine) if n % 100 else "")
    if n >= 20:
        return TENS[n // 10] + (" " + number(n % 10, feminine) if n % 10 else "")
    return ("одна" if n == 1 else "две") if feminine and n in (1, 2) else SMALL[n]


def _date(match):
    first, month, last = re.split(r"[-./]", match[0])
    year, day = (int(first), int(last)) if len(first) == 4 else (int(last), int(first))
    try:
        value = date(year, int(month), day)
    except ValueError:
        return match[0]
    day_name = ORDINALS[day - 1] if day <= 20 else (
        "тридцатого" if day == 30 else TENS[day // 10] + " " + ORDINALS[day % 10 - 1])
    remainder = year % 100
    if 2001 <= year <= 2099 and remainder <= 20:
        year_name = "две тысячи " + ORDINALS[remainder - 1]
    elif 2001 <= year <= 2099 and remainder % 10:
        year_name = "две тысячи " + TENS[remainder // 10] + " " + ORDINALS[remainder % 10 - 1]
    else:
        return day_name + " " + MONTHS[value.month - 1] + ", год " + number(year)
    return day_name + " " + MONTHS[value.month - 1] + " " + year_name + " года"


def _quantity(match):
    raw = match[0]
    if raw.count(".") > 1:
        return " точка ".join(number(int(part)) for part in raw.split("."))
    pieces = re.split(r"[.,]", raw, maxsplit=1)
    if len(pieces) == 1:
        return number(int(raw))
    whole, fraction = pieces
    n = int(fraction)
    if len(fraction) not in DENOMINATORS:
        return number(int(whole)) + " запятая " + " ".join(SMALL[int(d)] for d in fraction)
    label = DENOMINATORS[len(fraction)][int(not (n % 10 == 1 and n % 100 != 11))]
    return number(int(whole), True) + (" целая " if int(whole) % 10 == 1 and int(whole) % 100 != 11 else
                                       " целых ") + number(n, True) + " " + label


def _time(match):
    hour, minute = map(int, match.groups())
    return (number(hour) + " " + _form(hour, ("час", "часа", "часов")) +
            (" " + number(minute, True) + " " + _form(minute, ("минута", "минуты", "минут")) if minute else ""))


def _text(value, maximum):
    if not isinstance(value, str) or len(value) > maximum or any(ch in value for ch in "[]<>\r\n"):
        raise ValueError("Проверьте длину и формат правила произношения.")
    return unicodedata.normalize("NFC", value.strip())


def validate(value):
    if not isinstance(value, dict) or set(value) - DEFAULT.keys():
        raise ValueError("Неверный формат словаря произношения.")
    result = {**DEFAULT, **value}
    if (any(type(result[key]) is not bool for key in ("enabled", "accents", "ipa", "silero_marks", "expressive", "schema_compatible"))
            or type(result["expressive_strength"]) is not int or not 0 <= result["expressive_strength"] <= 100
            or any(not isinstance(result[key], str) or result[key] not in STYLES
                   for key in ("style", "answer_style"))
            or result["pause_style"] not in ("preserve", "deliberate")
            or not isinstance(result["rules"], list) or len(result["rules"]) > 120):
        raise ValueError("Недопустимые параметры произношения.")
    endpoint = result["ruaccent_url"]
    if not isinstance(endpoint, str) or len(endpoint) > 160:
        raise ValueError("Проверьте адрес RUAccent.")
    if endpoint:
        parts = urlsplit(endpoint)
        if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "::1")
                or parts.username or parts.password or parts.query or parts.fragment or parts.path != "/accent"):
            raise ValueError("RUAccent должен быть на этом ПК. Укажите адрес loopback и путь /accent.")
    rules = []
    seen = set()
    for row in result["rules"]:
        if not isinstance(row, dict) or set(row) - {"term", "reading", "context", "stress", "enabled"}:
            raise ValueError("Неверный формат правила произношения.")
        term, reading, context = (_text(row.get(key, ""), maximum) for key, maximum in
                                  (("term", 96), ("reading", 160), ("context", 120)))
        stress, enabled = row.get("stress", 0), row.get("enabled", True)
        identity = term.casefold(), context.casefold()
        if (not term or not (reading or stress) or identity in seen or type(enabled) is not bool
                or type(stress) is not int or not 0 <= stress <= sum(c.lower() in VOWELS for c in reading or term)):
            raise ValueError("Нужны уникальное правило, чтение или номер гласной для ударения.")
        seen.add(identity)
        rules.append(dict(term=term, reading=reading, context=context, stress=stress, enabled=enabled))
    return {**result, "rules": rules}


def local_accentuator(endpoint):
    def apply(text):
        try:
            with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
                response = client.post(endpoint, json={"text": text})
                response.raise_for_status()
                marked = response.json()["text"]
            def plain(value):
                return " ".join(value.casefold().replace("ё", "е").split())
            if (not isinstance(marked, str) or len(marked) > 2 * len(text)
                    or plain(re.sub(r"\+([аеёиоуыэюя])", r"\1", marked, flags=re.I)) != plain(text)):
                raise ValueError("RUAccent изменил исходные слова.")
            return marked
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            raise ValueError("Локальный RUAccent не ответил. Проверьте запуск или очистите его адрес.") from None
    return apply


@lru_cache(maxsize=8)
def cached_accentuator(endpoint, profile, scope):
    """Cache only successful exact phrases, scoped by profile, endpoint and domain."""
    return lru_cache(maxsize=128)(local_accentuator(endpoint))


def _accent(word, index):
    for offset, char in enumerate(word):
        if char.lower() in VOWELS:
            index -= 1
            if not index:
                return word[:offset+1] + ACCENT + word[offset+1:]
    return word


def _prepare_sentence(sentence, settings, engine, accentuator):
    # Keep user-authored rules ahead of built-in normalizations. Replace only once.
    rules = sorted((row for row in settings["rules"] if row["enabled"] and
                   (not row["context"] or row["context"].casefold() in sentence.casefold())),
                   key=lambda row: (-len(row["term"]), not bool(row["context"])))
    by_term = {}
    for rule in rules:
        by_term.setdefault(rule["term"].casefold(), rule)
    protected = []
    if by_term:
        def custom(match):
            rule = by_term[match[0].casefold()]
            word = (rule["reading"] or match[0]).replace(ACCENT, "")
            if rule["stress"]:
                word = _accent(word, rule["stress"])
            protected.append(word)
            return chr(0xe000 + len(protected) - 1)
        sentence = re.sub(r"(?<!\w)(?:" + "|".join(re.escape(term) for term in by_term) + r")(?!\w)",
                          custom, sentence, flags=re.I)
    sentence = re.sub(r"(?<![\w\d])(?:\d{4}-\d{2}-\d{2}|\d{2}[./]\d{2}[./]\d{4})(?!\d)", _date, sentence)
    sentence = re.sub(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", _time, sentence)
    sentence = oral.prepare(sentence, expand=True)
    sentence = re.sub(r"(?<!\w)-?\d+(?:\.\d+){2,}(?!\w)|(?<!\w)-?\d+(?:[.,]\d+)?(?!\w)",
                      _quantity, sentence)
    if settings["accents"]:
        if accentuator is not None:
            sentence = re.sub(r"\+([аеёиоуыэюя])", r"\1" + ACCENT, accentuator(sentence), flags=re.I)
        else:
            context = sentence.casefold()
            cuts = [0, *(match.end() for match in re.finditer(r"[,;:]", sentence)), len(sentence)]
            def lexical(match):
                word = match[0]
                lower = word.casefold()
                rendered = YO.get(lower, lower)
                if lower in CONTEXT:
                    clause = next((context[left:right] for left, right in zip(cuts, cuts[1:])
                                   if left <= match.start() < right), context)
                    first, last = (any(part in clause for part in group) for group in CONTEXT[lower])
                    if first != last:
                        rendered = _accent(rendered, 1 if first else 2)
                return rendered.capitalize() if word[0].isupper() else rendered if word.islower() else word
            sentence = re.sub(r"[А-Яа-яЁё]+", lexical, sentence)
    for index, value in enumerate(protected):
        sentence = sentence.replace(chr(0xe000 + index), value)
    if engine == "piper" and settings["ipa"]:
        sentence = re.sub(r"[А-Яа-яЁё\u0301]+", lambda m: "[[ " + PHONES[m[0].casefold()] + " ]]"
                          if m[0].casefold() in PHONES else m[0], sentence)
    sentence = sentence.replace("+", " плюс ")
    if engine == "silero" and settings["silero_marks"]:
        # Silero places the plus before the stressed vowel. Never send these
        # markers to compatible endpoints unless explicitly enabled.
        sentence = re.sub(r"([аеёиоуыэюя])" + ACCENT, r"+\1", sentence, flags=re.I)
    return sentence.replace(ACCENT, "")


def prepare(text, settings, engine, *, accentuator=None):
    """Accentuation is opt-in. PCM and the original answer are never changed here."""
    opts = validate(settings)
    if not opts["enabled"]:
        return text.strip()
    cleaned = oral.prepare(text.replace("[[", "").replace("]]", ""), expand=False)
    cleaned = re.sub(r"[\ue000-\uf8ff]", "", cleaned)
    if opts["pause_style"] == "deliberate":
        cleaned = re.sub(r";\s*", ". ", cleaned)
    if opts["style"] in ("natural", "friendly"):
        cleaned = re.sub(r"\s+[—–]\s+", ", ", cleaned)
    elif opts["style"] == "brief":
        cleaned = re.sub(r";\s*", ". ", cleaned)
    return " ".join(_prepare_sentence(s, opts, engine, accentuator) for s in oral.sentences(cleaned)).strip()


def answer_style(settings):
    style = settings.get("_spoken_style", "neutral")
    return "\n" + STYLES[style] if style in STYLES and style != "neutral" else ""
