"""Bounded meeting state and local Russian question detection."""

import re
from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import dataclass
from itertools import islice
from .echo import matching, overlaps, words as echo_words
from .meeting_intelligence import LiveMeeting


_SOURCES = frozenset(("mic", "sys", "mixed"))
_WORD = re.compile(r"[\w]+(?:-[\w]+)*", re.UNICODE)
_BOUNDARY = re.compile(r'[.!?…]+[»”"’)]*(?=\s|$)')
_ABBREVIATION = re.compile(r"\b(?:т\s*\.\s*[едкнп]|т|др|им|напр|рис|см|г|ул|руб|тыс|млн)\.$", re.I)
_LEAD_IN = re.compile(
    r"^(?:(?:ну|так|коллеги|слушайте|пожалуйста|хорошо|понятно|итак|кстати|"
    r"будьте добры)\s*[,–—:]+\s*)+", re.I
)
_ASK_WORD = re.compile(
    r"^(?:как(?:ой|ая|ое|ие|ого|ую|их|им)?|что|кто|кого|кому|кем|чем|где|"
    r"куда|откуда|когда|почему|зачем|сколько|чей|чья|чьё|чьи|насколько|"
    r"(?:до|за|на|для|из|с|в|по|о)\s+(?:чего|чем|что|какого|какой|сколько|кем|кого))\b"
)
_REQUEST = re.compile(
    r"^(?:(?:я\s+)?(?:хотел(?:а|ось)?\s+бы|хочу|прошу)\s+"
    r"(?:уточнить|спросить|узнать|понять|попросить)\s*[:,]?|"
    r"(?:(?:вы|ты)\s+)?(?:не\s+)?(?:мож(?:но|ете|ешь)|мог(?:ли|ла|л)\s+бы)"
    r"(?:\s+(?:вы|ты))?(?:\s*,?\s+пожалуйста\s*,?)?\s+"
    r"(?:рассказать|объяснить|пояснить|уточнить|сказать|показать|проверить|"
    r"прислать|помочь|подсказать|назвать|привести|напомнить|перечислить|разобрать)|"
    r"(?:не\s+)?подскаж(?:и(?:те)?|ете|ешь)|скажи(?:те)?|расскажи(?:те)?|объясни(?:те)?|поясни(?:те)?|"
    r"уточни(?:те)?|назови(?:те)?|покажи(?:те)?|проверь(?:те)?|пришли(?:те)?|"
    r"приведи(?:те)?|напомни(?:те)?|перечисли(?:те)?|опиши(?:те)?|"
    r"сравни(?:те)?|разбери(?:те)?|помоги(?:те)?)\b"
)
_NOISE = re.compile(
    r"^(?:как (?:известно|правило|обычно|минимум|таковой|слышно|будто|только)\b|"
    r"(?:как|что|когда)-то\b|"
    r"что (?:касается|ж(?:е)?\b)|кто (?:знает|бы мог подумать)$|"
    r"(?:как\s+)?(?:вы|ты)?\s*(?:меня|нас)\s+слыш(?:ите|ишь|но)\b|"
    r"слышно\s+(?:меня|нас|хорошо)\b|звук (?:есть|слышно)\b|"
    r"(?:раз два(?: три)?|да да|ну что|правда|верно|серьезно|можно вопрос|"
    r"как дела|есть (?:ли )?вопросы|у (?:кого|вас) есть вопросы|"
    r"вопросы есть|какие (?:есть )?вопросы|всем понятно|все понятно|"
    r"все (?:здесь|на месте)|все на связи|все хорошо|что нового)$|спасибо\b|"
    r"(?:(?:я|мы)\s+)?(?:не знаю|не знаем|не понимаю|не понимаем|не помню|"
    r"не помним|обсудили|рассмотрели|выяснили|договорились|решили)\b)"
)
_INCOMPLETE = re.compile(
    r"\b(?:а|и|или|но|чтобы|что|как|какой|какая|какие|какое|каких|когда|если|"
    r"ли|в|на|по|про|без|до|за|для|из|от|к|ко|о|об|у|с|со|это|"
    r"нам|мне|вам|тебе|будем|будете|должны|нужно|можете|можешь|следующему|следующей)$"
)
_SHORT_FOLLOWUP = re.compile(
    r"^(?:а |и |тогда )?(?:почему|зачем|откуда|когда|где именно|сколько|что дальше|"
    r"что еще|как именно|какие именно|куда|кто именно|можно подробнее|например|"
    r"в каком смысле|что из этого следует)$"
)
_FOLLOWUP_START = re.compile(r"^(?:а|и|тогда)\s+|\b(?:подробнее|в таком случае)\b")
_REFERENCE = re.compile(r"\b(?:это|этот|эта|эти|этого|этой|такой|там|тогда)\b")
_REPORTED = re.compile(
    r"^(?:(?:он[аи]?|мы|вы|я)\s+)?(?:[\w-]+\s+)?"
    r"(?:спросил[аи]?|уточнил[аи]?|сказал[аи]?|задал[аи]? вопрос)\s*[:,—–]"
)
_UNPUNCTUATED = re.compile(
    r"\b(?:как (?:правило|обычно)|(?:сроки|дату|это)\s+(?:мы\s+)?(?:уточним|согласуем)|"
    r"(?:подскажите|уточните|объясните|скажите)\s*,?\s*(?=кто\b|что\b|когда\b|"
    r"как\b|где\b|сколько\b|зачем\b|почему\b))\b", re.I
)


def _words(text):
    return " ".join(_WORD.findall(text.casefold().replace("ё", "е")))


def _fingerprint(text):
    words = _words(_LEAD_IN.sub("", text))
    words = re.sub(r"\bпожалуйста\b", "", words)
    words = re.sub(r"^(как|где|когда|что)\s+(?:нам|мне)\s+", r"\1 ", words)
    return " ".join(words.split())


def _sentences(text, *, truncated, complete):
    start = 0
    for boundary in _BOUNDARY.finditer(text):
        body = text[start:boundary.end()].strip()
        if boundary.group() == "." and _ABBREVIATION.search(body):
            continue
        if not truncated:
            yield start, boundary.end(), body
        truncated = False
        start = boundary.end()
    if complete and not truncated and (tail := text[start:].strip()):
        yield start, len(text), tail


def _timed_clauses(start, end, sentence):
    """Split clear ASR-joined turns before comparing echo candidates."""
    cursor = 0
    for boundary in _UNPUNCTUATED.finditer(sentence):
        middle = boundary.start()
        prefix = sentence[cursor:middle].strip()
        if len(_words(prefix).split()) < 4 or _REPORTED.match(prefix.casefold().replace("ё", "е")):
            continue
        yield start + cursor, start + middle, prefix
        cursor = middle
    yield start + cursor, end, sentence[cursor:].strip()


def _question_words(text):
    result = []
    for word in echo_words(text):
        if result and result[-1] == word:
            continue
        if (result and min(len(result[-1]), len(word)) >= 5 and not any(c.isdigit() for c in word)
                and abs(len(result[-1]) - len(word)) == 1
                and (word.startswith(result[-1]) or result[-1].startswith(word))):
            if len(word) > len(result[-1]):
                result[-1] = word
            continue
        result.append(word)
    return tuple(result)


def _classify(sentence, has_context):
    if not sentence or sentence[0] in '«„“"\'' or re.search(r"(?:\.{2,}|…)\s*$", sentence):
        return None
    punctuation = re.search(r'[.!?…]+[»”"’)]*$', sentence)
    question_mark = bool(punctuation and "?" in punctuation.group())
    lead = _LEAD_IN.sub("", sentence).casefold().replace("ё", "е")
    if _REPORTED.match(lead):
        return None
    addressed = _REQUEST.match(lead)
    if addressed:
        rest = lead[addressed.end():].lstrip(" ,:–—")
        rest = re.sub(r"^пожалуйста\s*[, ]*|[, ]*\bпожалуйста[.!?]*$", "", rest)
        words = _words(rest)
        if words and not _INCOMPLETE.search(words) and not re.fullmatch(r"(?:да|нет|спасибо)", words):
            return "indirect"
        return None
    words = _words(lead)
    core = re.sub(r"^(?:а|и|тогда)\s+", "", words)
    if not core or _NOISE.match(core):
        return None
    if _SHORT_FOLLOWUP.fullmatch(words):
        return "followup" if has_context else None
    if _INCOMPLETE.search(words):
        return None
    if core.startswith("если "):
        return "followup" if question_mark and has_context and words.startswith("а если ") else None
    if _ASK_WORD.match(core):
        if not question_mark and re.match(r"^(?:как|когда|где|куда)\b[^,]+,", lead):
            return None
        if has_context and (_FOLLOWUP_START.match(words) or _REFERENCE.search(core)):
            return "followup"
        return "direct" if " " in core else None
    if not question_mark and re.search(r"\bли\b", core) and core.startswith(("можно ", "нужно ", "стоит ", "будет ", "есть ", "надо ")):
        return "direct"
    if question_mark:
        if has_context and _FOLLOWUP_START.search(words):
            return "followup"
        if " " in core:
            return "direct"
    return None


@dataclass
class _Stream:
    text: str = ""
    offset: int = 0
    settled_until: int = 0
    final: bool = False
    ranges: tuple = ()

    def pending(self):
        return self.text[max(0, self.settled_until - self.offset):].strip()


class MeetingContext:
    """Own one instance per meeting. Calls are synchronous and made in event order."""

    def __init__(
        self, *, max_turns=16, max_questions=24, max_answers=12, max_tool_results=12,
        max_summary_chars=1200, max_text_chars=12000, max_context_chars=18000, task_prefixes=(),
    ):
        limits = (max_turns, max_questions, max_answers, max_tool_results,
                  max_summary_chars, max_text_chars, max_context_chars)
        if any(type(limit) is not int or limit < 1 for limit in limits):
            raise ValueError("Meeting context limits must be positive integers")
        self.mode = "manual"
        self._max_turns = max_turns
        self._max_summary_chars = max_summary_chars
        self._max_text_chars = max_text_chars
        self._max_context_chars = max_context_chars
        self._item_chars = min(max_text_chars, 1600)
        self._streams = {}
        self._capture = 0
        self._turns = OrderedDict()
        self._questions = deque(maxlen=max_questions)
        self._answers = deque(maxlen=max_answers)
        self._tools = deque(maxlen=max_tool_results)
        self._recent = deque(maxlen=max_questions * 4)
        self._timed = deque(maxlen=max_questions * 4)
        self._next_id = 1
        self._summary = ""
        self.intelligence = LiveMeeting(task_prefixes)

    def new_capture(self, now=None):
        """Discard unfinished STT for the old recording and preserve meeting history."""
        self._streams.clear()
        self._capture += 1
        if now is not None:
            self.intelligence.start(now)

    def ingest(self, text, source, final=False, ranges=()):
        """Replace one source's cumulative STT snapshot and return newly detected questions."""
        self._check_source(source)
        stream = self._streams.setdefault(source, _Stream())
        if stream.final:
            return []
        offset = max(0, len(text) - self._max_text_chars)
        latest = text[offset:]
        if not final and (offset, latest) == (stream.offset, stream.text):
            return []

        # Compare absolute positions in the bounded tails, which may have different offsets.
        shared_start = max(offset, stream.offset)
        shared_end = shared_start
        for before, after in zip(stream.text[shared_start - stream.offset:], latest[shared_start - offset:]):
            if before != after:
                break
            shared_end += 1
        if shared_end < stream.settled_until:
            stream.settled_until = max(
                (offset + end for _, end, _ in _sentences(latest, truncated=bool(offset), complete=False)
                 if offset + end <= shared_end),
                default=offset,
            )
            for key, (end, _) in list(self._turns.items()):
                if key[:2] == (self._capture, source) and end > stream.settled_until:
                    del self._turns[key]
            self.intelligence.correct(self._capture, source, stream.settled_until)

        stream.text, stream.offset = latest, offset
        stream.ranges = ranges
        if final:
            stream.final = True
            return self._commit(source, stream)
        return self._scan(source, stream, shared_end)

    def flush(self, source=None):
        """Commit the latest preview at a boundary; a later cumulative final can still arrive."""
        if source is not None:
            self._check_source(source)
            sources = (source,)
        else:
            sources = self._streams
        found = []
        for name in sources:
            stream = self._streams.get(name)
            if stream and not stream.final:
                found.extend(self._commit(name, stream))
        return found

    def public(self):
        """Return a detached, JSON-compatible view for the backend."""
        statuses = {row["status"] for row in self._questions}
        if "running" in statuses:
            status = "running"
        elif "pending" in statuses:
            status = "pending"
        elif any(stream.pending() for stream in self._streams.values() if not stream.final):
            status = "listening"
        else:
            status = "idle"
        return {"mode": self.mode, "status": status, "questions": deepcopy(list(self._questions)),
                "summary": self._summary}

    def next_question(self):
        return next((deepcopy(row) for row in self._questions if row["status"] == "pending"), None)

    def finish(self, id, status, answer="", sources=()):
        """Set a question's status and answer. Return whether the question is retained."""
        if not isinstance(status, str) or not status.strip() or len(status) > 40:
            raise ValueError("Invalid meeting question status")
        for row in self._questions:
            if row["id"] == id:
                answer = answer[:self._item_chars].strip()
                row.update(status=status, answer=answer, sources=self._copy_sources(sources))
                if answer:
                    old = next((entry for entry in self._answers if entry[0] == id), None)
                    if old:
                        self._answers.remove(old)
                    self._answers.append((id, row["text"], answer))
                return True
        return False

    def add_tool_result(self, tool, text, question_id=None):
        """Keep a bounded excerpt of a tool result as data for subsequent answers."""
        if excerpt := text[:self._item_chars].strip():
            self._tools.append((question_id, tool[:120], excerpt))

    def context(self):
        """Return bounded text for the answer generator."""
        entries = [self._summary] if self._summary else []
        entries.extend(f"[{source}] {text}" for (_, source, _), (_, text) in self._turns.items())
        entries.extend(
            f"[{source}] {stream.pending()}" for source, stream in self._streams.items()
            if not stream.final and stream.pending()
        )
        entries.extend(f"Вопрос {row['id']}: {row['text']}" for row in self._questions if not row["answer"])
        entries.extend(f"Вопрос {id}: {question}\nОтвет: {answer}" for id, question, answer in self._answers)
        entries.extend(
            f"Данные инструмента {tool}{f' (вопрос {id})' if id is not None else ''}: {excerpt}"
            for id, tool, excerpt in self._tools
        )
        return "\n".join(entries)[-self._max_context_chars:]

    def recent_evidence(self):
        """Only recognized turns. Generated answers and tools are excluded."""
        return [{"source": source, "text": text, "turn": index}
                for index, ((_, source, _), (_, text)) in enumerate(self._turns.items(), 1)][-30:]

    @staticmethod
    def _check_source(source):
        if source not in _SOURCES:
            raise ValueError("Meeting source must be mic, sys or mixed")

    def _copy_sources(self, sources):
        result = []
        for item in islice(sources or (), 12):
            if isinstance(item, str):
                result.append(item[:self._item_chars])
            elif isinstance(item, dict):
                result.append({
                    key[:80]: value[:self._item_chars] if isinstance(value, str) else value
                    for key, value in islice(item.items(), 12)
                    if isinstance(key, str) and (value is None or isinstance(value, (str, bool, int)))
                })
        return result

    def _commit(self, source, stream):
        return self._scan(source, stream, stream.offset + len(stream.text), complete=True)

    def _scan(self, source, stream, confirmed_until, *, complete=False):
        found = []
        sentences = _sentences(stream.text, truncated=bool(stream.offset), complete=complete)
        if stream.ranges:
            sentences = (part for start, end, _ in sentences
                         for part in _timed_clauses(start, end, stream.text[start:end]))
        for start, end, sentence in sentences:
            end += stream.offset
            if end > confirmed_until:
                break
            if end <= stream.settled_until:
                continue
            start += stream.offset
            if start < stream.settled_until:
                # A pause can settle an unpunctuated turn in the middle of cumulative text.
                start = stream.settled_until
                sentence = stream.text[start - stream.offset:end - stream.offset].strip()
            stream.settled_until = end
            if not _WORD.search(sentence):
                continue
            self._turns[self._capture, source, start] = (end, sentence[:self._item_chars])
            if len(self._turns) > self._max_turns:
                (_, old_source, _), (_, old_text) = self._turns.popitem(last=False)
                excerpt = " ".join(old_text.split())[:min(240, self._max_summary_chars)]
                self._summary = (f"{self._summary}\n[{old_source}] {excerpt}"
                                 .strip()[-self._max_summary_chars:])
            intervals = [span for lo, hi, span in stream.ranges if lo < end and start < hi]
            span = (min(v[0] for v in intervals), max(v[1] for v in intervals)) if intervals else None
            self.intelligence.add((self._capture, source, start), end, sentence[:self._item_chars], span)
            if row := self._detect(sentence, source, span):
                found.append(deepcopy(row))
        return found

    def _detect(self, sentence, source, span=None):
        text = sentence[:self._item_chars]
        key = _fingerprint(text)
        parent = next((row for row in reversed(self._questions)
                       if _fingerprint(row["text"]) != key), None)
        kind = _classify(sentence, parent is not None)
        if not kind:
            return None
        followup_to = parent["id"] if kind == "followup" else None
        if span is not None:
            words = _question_words(text)
            for capture, start_end, previous, row in reversed(self._timed):
                # Final STT can replace a live question clipped at the chunk
                # boundary, and a participant can repeat the same question later.
                clipped = min(len(words), len(previous)) >= 4 and (
                    words == previous[:len(words)] or previous == words[:len(previous)]
                )
                if capture == self._capture and (overlaps(span, start_end) or clipped) and matching(words, previous):
                    if row["status"] == "pending" and (
                        len(words) > len(previous) or (len(words) == len(previous) and source == "sys")
                    ):
                        row.update(text=text, source=source)
                    self._timed.append((self._capture, span, words, row))
                    return None
        if any(self._capture - capture <= 2 and seen == key and
               (parent_id == followup_to or parent_id is None or followup_to is None)
               for capture, seen, parent_id in self._recent) or any(
            row["status"] == "pending" and row["followup_to"] == followup_to and
            _fingerprint(row["text"]) == key for row in self._questions
        ):
            return None
        row = dict(id=self._next_id, text=text, source=source, kind=kind, followup_to=followup_to,
                   status="pending", answer="", sources=[])
        self._next_id += 1
        self._recent.append((self._capture, key, followup_to))
        self._questions.append(row)
        if span is not None:
            self._timed.append((self._capture, span, _question_words(text), row))
        return row
