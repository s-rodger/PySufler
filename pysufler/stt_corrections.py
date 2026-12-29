"""Explicit, non-cascading corrections for the copy of TinyASR text."""
import re

_WORD = r"[\w-]"
_GUARDED = re.compile(r"\d+(?:[.,:]\d+)*|\b(?:не|нет|ни|без|нельзя|никогда|кроме)\b", re.I)
_SINGLE_RUSSIAN = re.compile(r"[а-яё]+", re.I)
_ACRONYM = re.compile(r"[A-ZА-ЯЁ][A-ZА-ЯЁ0-9._-]{1,14}")


def _literal(phrase):
    return r"(?<!" + _WORD + ")" + r"\s+".join(map(re.escape, phrase.split())) + r"(?!" + _WORD + ")"


def compile_rules(value):
    if not isinstance(value, str) or len(value) > 6000:
        raise ValueError("Словарь STT должен быть текстом до 6000 символов.")
    aliases = {}
    seen = set()
    for number, line in enumerate(value.splitlines(), 1):
        if not line.strip():
            continue
        source, sep, rest = line.partition("=")
        target, _, context = rest.partition("|")
        source, target, context = (" ".join(part.split()) for part in (source, target, context))
        key = source.casefold(), context.casefold()
        if (not sep or not source or not target or key in seen or len(seen) >= 80
                or any(len(part) > 100 for part in (source, target, context))
                or _GUARDED.findall(source.casefold()) != _GUARDED.findall(target.casefold())):
            raise ValueError(f"Проверьте правило STT в строке {number}. Числа и отрицания должны сохраняться.")
        seen.add(key)
        # Older profiles may contain unconditional changes such as «прод → PROD».
        # Keep the saved rule editable, but require context before applying it.
        if not context and _SINGLE_RUSSIAN.fullmatch(source) and _ACRONYM.fullmatch(target):
            continue
        aliases.setdefault(key[0], []).append((target, re.compile(_literal(context), re.I) if context else None))
    sources = sorted(aliases, key=len, reverse=True)
    pattern = "|".join(f"(?P<r{i}>{_literal(source)})" for i, source in enumerate(sources))
    return (re.compile(pattern, re.I) if pattern else None, tuple(aliases[source] for source in sources))


def correct(text, value):
    if not value:
        return text
    pattern, rules = compile_rules(value)
    if pattern is None:
        return text

    def replace(match):
        candidates = rules[int(match.lastgroup[1:])]
        matching = {target for target, context in candidates if context and context.search(match.string)}
        if len(matching) == 1:
            return matching.pop()
        if matching:
            return match[0]
        return next((target for target, context in candidates if context is None), match[0])

    # Context is the original clause and cannot be introduced by another rule.
    return re.sub(r".+?(?:(?<=[!?;])(?=\s+)|(?<=\.)(?=\s+[А-ЯЁA-Z])|$)",
                  lambda match: pattern.sub(replace, match[0]), text, flags=re.S)
