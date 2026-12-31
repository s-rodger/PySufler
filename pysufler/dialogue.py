"""Conservative local routing for an explicitly enabled Russian dialogue."""
import json
import re
from collections import deque
from difflib import SequenceMatcher

from .memory_query import fold, project_scope

COMMANDS = {
    "стоп помощник": "stop",
    "продолжай": "continue",
    "помощник продолжай": "continue",
    "продолжай помощник": "continue",
    "объясни подробнее": "detail",
    "повтори ответ": "repeat",
    "повтори последнее предложение": "repeat-last",
    "повтори последнюю фразу": "repeat-last",
    "помощник повтори последнее предложение": "repeat-last",
}
QUESTION = re.compile(
    r"^(?:а\s+|пожалуйста\s+)?(?:в какой|на какой|как|почему|зачем|когда|где|сколько|како[йея]|какие|кто|"
    r"что (?:мы )?(?:такое|делать|будет|там|изменилось|решили|согласовали|обсуждали|нужно)|можно ли|расскажи|объясни|подскажи|"
    r"сравни|проверь|поищи|найди|сверь)\b", re.I)


def intent(text):
    text = text.strip()
    words = " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))
    if words in COMMANDS:
        return COMMANDS[words]
    if words in ("привет", "здравствуйте", "доброе утро", "добрый день", "добрый вечер", "спасибо", "до встречи"):
        return "question"
    if len(words.split()) < 2 or text.endswith(("…", "...")):
        return None
    if text.endswith("?") or QUESTION.search(words):
        return "question"
    return None

_NAME_CORRECTION = re.compile(
    r"^(?:поправка(?: распознавания)?|исправление(?: имени)?|уточнение имени)[: ,—-]+"
    r"(?:(?:её|ее|его) )?имя (?P<name>[а-яё-]+ [а-яё-]+)(?=[,.!?]|$)", re.I
)
_EVIDENCE = re.compile(
    r"\b(?:понедельник|вторник|сред[ау]|четверг|пятниц[ау]|суббот[ау]|воскресенье|"
    r"ответствен\w*|перенос\w*|срок\w*|услови\w*|поправк\w*|исправлени\w*)\b"
    r"|\b\d{1,2}:\d{2}\b|\b\d{1,2}[./]\d{1,2}\b", re.I
)


class DialogueContext:
    """Bounded verbatim conversation; only user turns are treated as factual evidence."""

    def __init__(self):
        self.turns = deque(maxlen=40)
        self._repairs = deque(maxlen=40)
        self._tags = deque(maxlen=40)
        self._topics = deque(maxlen=40)

    def clear(self):
        self.turns.clear()
        self._repairs.clear()
        self._tags.clear()
        self._topics.clear()

    def _name_repair(self, text, topic):
        match = _NAME_CORRECTION.search(text)
        if not match:
            return None
        name = match["name"]
        first, surname = name.split()
        candidates = set()
        for (speaker, previous), (_, private, _), previous_topic in list(zip(self.turns, self._tags, self._topics))[-8:]:
            if speaker != "user" or private or fold(previous_topic) != fold(topic):
                continue
            for found in re.finditer(r"(?<!\w)" + re.escape(first) + r" ([а-яё-]+)(?!\w)", previous, re.I):
                older = found[1].casefold()
                if older != surname.casefold() and SequenceMatcher(None, older, surname.casefold()).ratio() >= .80:
                    candidates.add(found[0].casefold())
        if len(candidates) == 1:
            return candidates.pop(), name
        return None

    def add(self, speaker, text, *, channel="text", private=False, access=None, project=None):
        text = " ".join(text.split())
        if text:
            topic = self.topic(text if speaker == "user" else "", access=access) if project is None else project
            self._repairs.append(self._name_repair(text, topic) if speaker == "user" and not private else None)
            self.turns.append((speaker, text[:440]))
            self._tags.append((channel, private, access))
            self._topics.append(topic)

    def public(self):
        return [{"speaker": speaker, "text": text, "channel": channel}
                for (speaker,text),(channel,_,_) in zip(self.turns,self._tags)][-20:]

    def replace_last_answer(self, answer):
        if self.turns and self.turns[-1][0] == "assistant":
            self.turns[-1] = ("assistant", " ".join(answer.split())[:440])

    def topic(self, question="", *, access=None):
        explicit, _ = project_scope(question)
        if explicit:
            return explicit
        return next((topic for (speaker, _), (_, private, grant), topic
                     in zip(reversed(self.turns), reversed(self._tags), reversed(self._topics))
                     if speaker == "user" and (not private or access is not None and grant == access)), "")

    def source_turns(self, question=""):
        topic = fold(self.topic(question))
        return [text for (speaker,text),(_,private,_), previous_topic in zip(self.turns,self._tags,self._topics)
                if speaker == "user" and not private and fold(previous_topic) == topic]

    def prompt(self, *, access=None, question="", project=None):
        topic = fold(self.topic(question, access=access) if project is None else project)
        visible = [(turn, repair) for turn,repair,(_,private,grant),previous_topic
                   in zip(self.turns,self._repairs,self._tags,self._topics)
                   if fold(previous_topic) == topic and (not private or access is not None and grant == access)]
        recent = [item[0] for item in visible]
        repairs = [item[1] for item in visible]
        evidence = {}
        priority = [
            index for index, (speaker, text) in enumerate(recent[:-8])
            if speaker == "user" and intent(text) is None and _EVIDENCE.search(text)
        ][-8:]
        # Reserve a part of the existing budget for dated commitments and
        # explicit corrections when the conversation moves to another topic.
        budgets = [1100 if priority else 0, 0]
        budgets[1] = 3098 - budgets[0]
        for index in range(len(recent) - 1, -1, -1):
            speaker, text = recent[index]
            if speaker == "assistant" and index < len(recent) - 4:
                continue
            for repair in repairs[index + 1:]:
                if repair:
                    old, new = repair
                    text = re.sub(r"(?<!\w)" + re.escape(old) + r"(?!\w)", lambda _: new, text, flags=re.I)
            entry = json.dumps({"speaker": speaker, "text": text}, ensure_ascii=False)
            cost = len(entry) + 2
            group = 0 if index in priority and cost <= budgets[0] else 1
            if cost <= budgets[group]:
                evidence[index] = entry
                budgets[group] -= cost
        return "[" + ", ".join(evidence[index] for index in sorted(evidence)) + "]"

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
            r"\b(?:(?:и|или|но|если|что|потому что|чтобы|про|для)\s*[,:]?|(?:если|чтобы|потому что)\.)$",
            phrase, flags=re.I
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
        self.style = None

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

    def peek(self):
        offset = self.offset
        try:
            return self.take()
        finally:
            self.offset = offset


def last_sentence(text):
    reply = ReplySpeech()
    reply.start("completed")
    reply.feed("completed", text, final=True)
    last = ""
    while piece := reply.take():
        last = piece
    return last
