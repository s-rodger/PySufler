"""Conservative local routing for an explicitly enabled Russian dialogue."""
import re

COMMANDS = {
    "стоп помощник": "stop",
    "продолжай": "continue",
    "объясни подробнее": "detail",
    "повтори ответ": "repeat",
}
QUESTION = re.compile(
    r"^(?:а\s+|пожалуйста\s+)?(?:в какой|на какой|как|почему|зачем|когда|где|сколько|како[йея]|какие|кто|"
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

class DialogueContext:
    """Bounded verbatim conversation; only user turns are treated as factual evidence."""

    def __init__(self):
        from collections import deque
        self.turns = deque(maxlen=20)

    def clear(self):
        self.turns.clear()

    def add(self, speaker, text):
        text = " ".join(text.split())
        if text:
            self.turns.append((speaker, text[:440]))

    def prompt(self):
        import json
        recent = list(self.turns)
        evidence = []
        budget = 3100
        for index in range(len(recent) - 1, -1, -1):
            speaker, text = recent[index]
            if speaker == "assistant" and index < len(recent) - 4:
                continue
            cost = len(text) + 35
            if cost > budget:
                continue
            evidence.append({"speaker": speaker, "text": text})
            budget -= cost
        return json.dumps(evidence[::-1], ensure_ascii=False)
