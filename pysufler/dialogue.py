"""Conservative local routing for an explicitly enabled Russian dialogue."""
import re

COMMANDS = {
    "стоп помощник": "stop",
    "продолжай": "continue",
    "объясни подробнее": "detail",
    "повтори ответ": "repeat",
}
QUESTION = re.compile(
    r"^(?:а\s+|пожалуйста\s+)?(?:как|почему|зачем|когда|где|сколько|како[йея]|какие|кто|"
    r"что (?:такое|делать|будет)|можно ли|расскажи|объясни|подскажи|сравни)\b", re.I)


def intent(text):
    text = text.strip()
    words = " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))
    if words in COMMANDS:
        return COMMANDS[words]
    if len(words.split()) < 2 or text.endswith(("…", "...")):
        return None
    if text.endswith("?") or QUESTION.search(words):
        return "question"
    return None
