"""Explicit, non-cascading corrections for the copy of TinyASR text."""
import re

_WORD = r"[\w-]"
_GUARDED = re.compile(r"\d+(?:[.,:]\d+)*|\b(?:не|нет|ни|без|нельзя|никогда|кроме)\b", re.I)


def _literal(phrase):
    return r"(?<!" + _WORD + ")" + r"\s+".join(map(re.escape, phrase.split())) + r"(?!" + _WORD + ")"


def compile_rules(value):
    if not isinstance(value, str) or len(value) > 6000:
        raise ValueError("Словарь STT должен быть текстом до 6000 символов.")
    result = []
    seen = set()
    for number, line in enumerate(value.splitlines(), 1):
        if not line.strip():
            continue
        source, sep, rest = line.partition("=")
        target, _, context = rest.partition("|")
        source, target, context = (" ".join(part.split()) for part in (source, target, context))
        key = source.casefold()
        if (not sep or not source or not target or key in seen or len(result) >= 80
                or any(len(part) > 100 for part in (source, target, context))
                or _GUARDED.findall(source.casefold()) != _GUARDED.findall(target.casefold())):
            raise ValueError(f"Проверьте правило STT в строке {number}. Числа и отрицания должны сохраняться.")
        seen.add(key)
        result.append((source, target, re.compile(_literal(context), re.I) if context else None))
    result.sort(key=lambda row: -len(row[0]))
    pattern = "|".join(f"(?P<r{i}>{_literal(row[0])})" for i, row in enumerate(result))
    return (re.compile(pattern, re.I) if pattern else None, tuple(result))


def correct(text, value):
    if not value:
        return text
    pattern, rules = compile_rules(value)
    if pattern is None:
        return text

    def replace(match):
        _, target, context = rules[int(match.lastgroup[1:])]
        if context is not None and not context.search(match.string):
            return match[0]
        return target

    # Context is the original clause and cannot be introduced by another rule.
    return re.sub(r".+?(?:(?<=[!?;])(?=\s+)|(?<=\.)(?=\s+[А-ЯЁA-Z])|$)",
                  lambda match: pattern.sub(replace, match[0]), text, flags=re.S)
