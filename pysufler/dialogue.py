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

class Utterance:
    """Hold an explicitly unfinished clause through one short pause."""

    def __init__(self):
        self.pending = ""
        self.deadline = 0.

    def accept(self, phrase, now):
        phrase = phrase.strip()
        if not phrase:
            return ""
        if intent(phrase) in COMMANDS.values():
            self.pending = ""
            return phrase
        if self.pending and now <= self.deadline and not QUESTION.match(phrase):
            phrase = self.pending + " " + phrase
        self.pending = ""
        if phrase.endswith(("…", "...")) or re.search(
            r"\b(?:и|или|но|если|что|потому что|чтобы|про|для)\s*[,.:]?$", phrase, flags=re.I
        ):
            self.pending = phrase.rstrip(" .…")[-800:]
            self.deadline = now + 7
            return ""
        return phrase


_SENTENCE_END = re.compile(r"""[.!?…]+[»”"')\]]*(?=\s)""")
_ABBREVIATION = re.compile(r"(?:\b[А-ЯЁа-яёA-Za-z]|\b(?:им|гг|стр|рис|см|ред|руб|мин|сек|ул))\.$", re.I)


class ReplySpeech:
    """One generation supplies cumulative text; emit stable sentences once."""

    def __init__(self):
        self.cancel()

    def start(self, key):
        self.cancel()
        self.key = key

    def cancel(self):
        self.key = None
        self.text = ""
        self.offset = 0
        self.final = False

    def feed(self, key, text, *, final=False):
        if self.key != key or self.final:
            return
        if self.offset and text[:self.offset] != self.text[:self.offset]:
            self.cancel()
            return
        self.text = text
        self.final = final

    def take(self):
        if self.key is None:
            return ""
        for match in _SENTENCE_END.finditer(self.text, self.offset):
            end = match.end()
            if _ABBREVIATION.search(self.text[self.offset:end]):
                continue
            if end - self.offset < 6:
                continue
            return self._take(end)
        if self.final:
            return self._take(len(self.text))
        return ""

    def _take(self, end):
        start, self.offset = self.offset, end
        return self.text[start:end].strip()
