"""Explicit, non-cascading corrections for the copy of TinyASR text."""
import re
from functools import lru_cache

_WORD = r"[\w-]"
_NUMBERS = re.compile(r"\d+(?:[.,:]\d+)*")
_NEGATION = re.compile(r"\b(?:не|нет|ни|без|нельзя|никогда|кроме)\b", re.I)
_SINGLE_RUSSIAN = re.compile(r"[а-яё]+", re.I)
_ACRONYM = re.compile(r"[A-ZА-ЯЁ][A-ZА-ЯЁ0-9._-]{1,14}")
_TICKET = re.compile(r"([a-z][a-z0-9]{1,15})-(0|[1-9]\d{0,3})", re.I | re.ASCII)
_SOURCE_TICKET = re.compile(r"([a-z][a-z0-9]{1,15})[ -]+[0-9]", re.I | re.ASCII)
_UNITS = "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split()
_TENS = "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
_HUNDREDS = "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split()
_CLAUSES = re.compile(r"\n+|(?<=[!?;])(?=\s+)|(?<=\.)(?=\s+[А-ЯЁA-Z])")


def _literal(phrase):
    return r"(?<!" + _WORD + ")" + r"\s+".join(map(re.escape, phrase.split())) + r"(?!" + _WORD + ")"


def _spoken_number(number):
    if not 0 <= number < 1000:
        return ""
    head, rest = divmod(number, 100)
    parts = [_HUNDREDS[head - 1]] if head else []
    if rest >= 20:
        tens, rest = divmod(rest, 10)
        parts.append(_TENS[tens - 2])
    if rest or number == 0:
        parts.append(_UNITS[rest])
    return " ".join(parts)


def _safe_numbers(source, target, context):
    ticket = _TICKET.fullmatch(target)
    if ticket:
        old = _SOURCE_TICKET.match(source)
        prefix, space, suffix = source.partition(" ")
        if (context and space and re.fullmatch(r"[а-яёa-z][а-яёa-z0-9]{1,15}", prefix, re.I)
                and (not prefix.isascii() or prefix.casefold() == ticket[1].casefold())
                and suffix.casefold() == _spoken_number(int(ticket[2])) and not _NUMBERS.search(source)):
            return True
    return _NUMBERS.findall(source) == _NUMBERS.findall(target)


def _unsafe_ticket(source, target, context):
    ticket = _TICKET.fullmatch(target)
    if not ticket or source.casefold() == target.casefold():
        return False
    old = _SOURCE_TICKET.match(source)
    return not context or bool(old and old[1].casefold() != ticket[1].casefold())


def compile_rules(value):
    if not isinstance(value, str) or len(value) > 6000:
        raise ValueError("Словарь STT должен быть текстом до 6000 символов.")
    return _compile(value)


@lru_cache(maxsize=32)
def _compile(value):
    aliases = {}
    seen = set()
    for number, line in enumerate(value.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        source, sep, rest = line.partition("=")
        target, _, context = rest.partition("|")
        source, target, context = (" ".join(part.split()) for part in (source, target, context))
        key = source.casefold(), context.casefold()
        if (not sep or not source or not target or key in seen or len(seen) >= 80
                or any(len(part) > 100 for part in (source, target, context))
                or _NEGATION.findall(source.casefold()) != _NEGATION.findall(target.casefold())
                or not _safe_numbers(source, target, context)):
            raise ValueError(f"Проверьте правило STT в строке {number}. Сохраните число и отрицание; "
                             "для номера задачи укажите контекст и точное значение.")
        seen.add(key)
        if _unsafe_ticket(source, target, context):
            continue
        # Older profiles may contain unconditional changes such as «прод → PROD».
        # Keep the saved rule editable, but require context before applying it.
        if not context and _SINGLE_RUSSIAN.fullmatch(source) and _ACRONYM.fullmatch(target):
            continue
        aliases.setdefault(key[0], []).append((target, re.compile(_literal(context), re.I) if context else None))
    sources = sorted(aliases, key=len, reverse=True)
    pattern = "|".join(f"(?P<r{i}>{_literal(source)})" for i, source in enumerate(sources))
    return (re.compile(pattern, re.I) if pattern else None, tuple(tuple(aliases[source]) for source in sources))


def recognition_hints(value):
    """Provide optional lexical bias; keep identifiers out of the decoder hints."""
    _, rules = compile_rules(value)
    hints = dict.fromkeys(target for entries in rules for target, context in entries
                          if context is None and not _NUMBERS.search(target) and not _NEGATION.search(target))
    return "\n".join(list(hints)[:30])[:1500]


def correct(text, value):
    return review(text, value)[0]


def review(text, value):
    """Keep ambiguous aliases intact and report competing contextual matches."""
    if not value:
        return text, ()
    pattern, rules = compile_rules(value)
    if pattern is None:
        return text, ()
    conflicts = []

    def replace(match):
        candidates = rules[int(match.lastgroup[1:])]
        left, right = match.string[:match.start()], match.string[match.end():]
        matching = {target for target, context in candidates if context and
                    (context.search(left) or context.search(right))}
        if len(matching) == 1:
            return matching.pop()
        if matching:
            if match[0] not in conflicts:
                conflicts.append(match[0])
            return match[0]
        return next((target for target, context in candidates if context is None), match[0])

    # Keep line breaks and punctuation while limiting context to the original clause.
    last, result = 0, []
    for boundary in _CLAUSES.finditer(text):
        result.extend((pattern.sub(replace, text[last:boundary.start()]), boundary[0]))
        last = boundary.end()
    result.append(pattern.sub(replace, text[last:]))
    return "".join(result), tuple(conflicts)
