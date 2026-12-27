"""Local query expansion for Russian inflections and workspace terminology."""
import re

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
)
_DASH = str.maketrans("‐‑‒–—−", "------")


def fold(value):
    return value.casefold().replace("ё", "е").translate(_DASH)


def issue_id(value):
    return JIRA.search(fold(value).upper())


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
        alternatives.extend([[(fold(word),) for word in group] for group in _CONCEPTS])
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
