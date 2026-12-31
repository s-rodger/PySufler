"""Local query expansion for Russian inflections and workspace terminology."""
import re
from datetime import date, timedelta

from .meeting_facts import JIRA

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_CYRILLIC = re.compile(r"[а-я]+")
_ENDINGS = ("иями", "ями", "ами", "ого", "ему", "ыми", "ими", "айте", "яйте",
            "ить", "еть", "ать", "ять", "или", "али", "яло", "ился", "ения",
            "ов", "ев", "ам", "ям", "ах", "ях", "ой", "ей", "ом", "ем", "ую", "юю",
            "ая", "яя", "ое", "ее", "ые", "ие", "ий", "ый", "ил", "ал", "ит", "ет",
            "а", "я", "у", "ю", "е", "ы", "и", "о")
_CONCEPTS = (
    ("срок", "дедлайн", "когда"),
    ("утвердили", "согласовали", "договорились", "решили", "одобрили"),
    ("доступ", "вход", "авторизация", "разрешение"),
    ("проверка", "проверить", "испытания", "тестирование", "приёмка"),
    ("запуск", "выпуск", "релиз", "внедрение"),
    ("резервная копия", "резервную копию", "бэкап", "бекап", "backup"),
)
_DASH = str.maketrans("‐‑‒–—−", "------")


def fold(value):
    return value.casefold().replace("ё", "е").translate(_DASH)


def issue_id(value):
    return JIRA.search(fold(value).upper())


_PROJECT = re.compile(
    r"\b(?i:проект(?:у|е|а|ом)?|тем[аеуы])\s+(?:«([^»]{1,120})»|\"([^\"\r\n]{1,120})\"|([A-ZА-ЯЁ][\w-]{1,60}))"
)


def project_scope(question):
    """Extract one explicitly named project and its span, or leave the request unscoped."""
    matches = list(_PROJECT.finditer(question))
    if not matches or len(project_names(question)) != 1:
        return "", question
    match = matches[0]
    return next(name for name in match.groups() if name), _PROJECT.sub(" ", question)


def project_names(question):
    return {fold(name.strip()) for match in _PROJECT.finditer(question) for name in match.groups() if name and name.strip()}


_FOLLOWUP = re.compile(
    r"(?i)^(?:а\s+)?(?:(?:какой|каков)\s+(?:сейчас\s+|теперь\s+)?срок|"
    r"кто\s+(?:сейчас\s+|теперь\s+)?(?:ответственный|отвечает)|к\s+какому\s+сроку|"
    r"когда\s+(?:сдавать|готовить|срок)|что\s+(?:решили|согласовали))(?:\s+по\s+(?:этому|нему))?\s*[?.!]*$"
)


def follow_up(question):
    return bool(_FOLLOWUP.fullmatch(question.strip()))


_WEEK = r"\b(?:за\s+)?(?:последн\w*|прошл\w*)\s+недел\w*\b"
_INTENTS = (
    ("changes", r"\bчто\s+(?:изменилось|поменялось|обновилось)\b"),
    ("preparation", r"\b(?:что\s+нужно\s+подготовить|подготовка)\s+к\s+(?:следующ\w+\s+)?(?:совещан|встреч)\w*"),
    ("mine", r"\b(?:какие\s+)?(?:поручения|задачи)\s+(?:назначен\w+\s+мне|на\s+мне)\b|\bмои\s+поручения\b"),
    ("open_tasks", r"\b(?:какие\s+)?(?:поручения\s+(?:остались|остаются)\s+открытыми|открытые\s+поручения)\b"),
    ("questions", r"\b(?:какие\s+)?(?:открытые\s+вопросы|вопросы\s+(?:остались|остаются)\s+открытыми)\b"),
    ("decision", r"\bкогда\s+(?:было\s+)?принят\w*\s+(?:конкретное\s+)?решение\b"),
    ("discussion", r"\bчто\s+(?:мы\s+)?(?:вчера\s+)?обсуждал\w*\b"),
    ("conflicts", r"\b(?:какие\s+)?(?:противоречия|расхождения)(?:\s+есть)?\b"),
)


def natural_filters(filters, question, today=None):
    """Recognize a small set of explicit local intents without guessing unknown terms."""
    text = fold(question.strip())
    kind, match = next(((kind, match) for kind, pattern in _INTENTS
                        if (match := re.search(pattern, text))), ("", None))
    yesterday = bool(re.search(r"\bвчера\b", text))
    week = bool(re.search(_WEEK, text))
    if not match or kind == "discussion" and not (yesterday or week):
        return "", filters
    remainder = text[match.end():].strip(" ?.!,")
    if (kind == "changes" and not (yesterday or week) and remainder
            and not (filters.get("project") and remainder in ("по", "в", "по этому проекту", "в этом проекте"))):
        return "", filters
    today = today or date.today()
    result = {**filters, "offset": 0}
    prefix = text[:match.start()]
    if prefix.strip(" ,") in ("а", "и"):
        prefix = ""
    rest = prefix + " " + text[match.end():]
    rest = re.sub(_WEEK + r"|\bвчера\b", " ", rest)
    rest = re.sub(r"^\W*(?:(?:по|о|для)\s+)+", "", rest)
    if kind == "changes" and filters.get("project") and rest.strip(" ?.!,") in ("по", "в", "этому проекту", "в этом проекте"):
        rest = ""
    result["query"] = rest.strip(" \t?.!,:;«»")
    if yesterday or week or kind == "changes" and not filters.get("project"):
        end = today - timedelta(days=1) if yesterday else today
        start = end if yesterday else end - timedelta(days=6)
        first = max(result.get("since") or start.isoformat(), start.isoformat())
        last = min(result.get("until") or end.isoformat(), end.isoformat())
        if kind == "changes":
            result.update(changed=(first, last), since="", until="")
        else:
            result.update(since=first, until=last)
    if kind == "mine":
        result.update(mine=True, unfinished=True, current=True)
    if kind == "open_tasks":
        result.update(kind="task", unfinished=True, current=True)
    if kind == "questions":
        result.update(kind="question", status="open", current=True)
    if kind == "decision":
        result["kind"] = "decision"
    if kind == "discussion":
        result["discussion"] = True
    return kind, result


def _stem(token):
    if _CYRILLIC.fullmatch(token):
        for suffix in _ENDINGS:
            if len(token) - len(suffix) >= 3 and token.endswith(suffix):
                return token[:-len(suffix)]
    return token


def groups(query, vocabulary=(), *, related=False):
    """Keep distinct user terms conjunctive; expand alternatives within each group."""
    terms = [tuple(_WORD.findall(fold(x))) for x in query.split()]
    alternatives = []
    for row in vocabulary:
        variants = [tuple(_WORD.findall(fold(x))) for x in (row["term"], *row["variants"]) if x]
        if len(variants) > 1:
            alternatives.append(variants[:13])
    if related:
        alternatives.extend([tuple(_WORD.findall(fold(word))) for word in group] for group in _CONCEPTS)
    words = [word for group in terms for word in group][:14]
    result = []
    while words:
        options, width = [], 1
        for variants in alternatives:
            for variant in variants:
                if (variant and len(variant) >= width
                        and [_stem(word) for word in words[:len(variant)]] == [_stem(word) for word in variant]):
                    if len(variant) > width:
                        options.clear()
                    width = len(variant)
                    options.extend(candidate for candidate in variants if candidate)
        original = tuple(words[:width])
        options = [original, *options]
        result.append(tuple(dict.fromkeys(tuple(_stem(word) for word in option) for option in options))[:16])
        words = words[width:]
    return result


def fts_query(term_groups, relaxed):
    clauses = ["(" + " OR ".join(" + ".join('"' + word + '"*' for word in option) for option in options) + ")"
               for options in term_groups]
    return (" OR " if relaxed else " AND ").join(clauses)
