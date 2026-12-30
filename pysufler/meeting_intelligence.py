"""Local, bounded meeting event extraction with literal source evidence."""

import math
import re
from collections import OrderedDict, deque
from hashlib import sha256

from . import meeting_facts as facts

_TOPIC = re.compile(r"^(?:(?:следующая|текущая|новая)\s+)?тема(?:\s*[:—–-]\s*|\s+)(.+)|"
                    r"^(?:переходим к|обсуждаем|на повестке)\s+(.+)", re.I)
_PROPOSAL = re.compile(r"\b(?:предлага\w*|предложил[аи]?|вариант\s*[:—–-]|можно попробовать|давайте попробуем)\b", re.I)
_BLOCKER = re.compile(r"\b(?:блокер[а-я]*|блокирует|мешает|заблокирован[оаы]?|не работает|проблема\s*[:—–-])", re.I)
_RESOLVED = re.compile(r"\b(?:устранили|устран[её]н\w*|снят[оаы]?|разблокирова\w*|больше не|нет блокер\w*)\b", re.I)
_OWNER_PROPOSAL = re.compile(r"^([А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+)?)\s+предложил[аи]?\b")
_ROLE = re.compile(r"\b(?:ответственный|исполнитель)\s*[:—–-]\s*([\w -]{2,70})(?=[,.;!?]|$)", re.I)
_ISSUE_URL = re.compile(r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)+?)(?:/-)?/issues/(\d{1,9})\b", re.I)
_ISSUE_REF = re.compile(r"(?<![\w/.-])([\w.-]+(?:/[\w.-]+)+)#(\d{1,9})\b")
_PREFIX = re.compile(r"[A-Z][A-Z0-9_]{1,14}")
_COMPLETION = re.compile(r"\b(?:поручени\w*|работ\w*)\b[^.!?]{0,80}\b(?:выполнен\w*|заверш[её]н\w*)\b", re.I)
_ANSWERED = re.compile(r"\bвопрос\b[^.!?]{0,80}\b(?:закрыт\w*|реш[её]н\w*|снят\w*)\b", re.I)
_CONDITION = re.compile(r"^(?:когда|где|как)\b[^,?]+,\s*(.*)$", re.I)
_QUERY_CLAUSE = re.compile(r"^(?:то\s+)?(?:кто|что|как|зачем|когда|где|како\w+|почему|сколько|можно ли|будет ли)\b", re.I)
_QUERY_TAIL = re.compile(r"^(?:если|пока|когда|при условии)\b|\bили\b", re.I)
_TOPIC_MARKER = re.compile(r"^(?:(?:следующая|текущая|новая)\s+)?тема\s*[.:—–-]?$", re.I)
_CONTINUATION = re.compile(r"^(?:перед|после|чтобы|для|до|без|вместо|по|при|из-за)\s+")
_ILLUSTRATION = re.compile(r"^(?:для|в)\s+(?:(?:эт\w+|данн\w+|учебн\w+)\s+){0,3}"
                           r"(?:иллюстрац\w*|демонстрац\w*|пример\w*)\b", re.I)
_QUESTION = {
    "mine": re.compile(r"\b(?:поручи\w*|сделать|выполнить|назначены)\s+мне\b|\bмне\s+(?:поручи\w*|нужно|надо)\b|\bчто я должен\w*\b", re.I),
    "decision": re.compile(r"\b(?:какие решения|что (?:мы )?(?:решили|согласовали))\b", re.I),
    "action": re.compile(r"\b(?:что (?:ещ[её] )?осталось (?:сделать|выполнить)|какие поручения)\b", re.I),
    "question": re.compile(r"\b(?:открытые вопросы|вопросы (?:остались|ещ[её])|что осталось (?:открытым|нереш[её]нным))\b", re.I),
    "proposal": re.compile(r"\bкто\s+(?:это\s+)?предложил\w*\b", re.I),
    "deadline": re.compile(r"\b(?:какие сроки|сроки были|к какому сроку|сроки\?)", re.I),
    "recent": re.compile(r"\bпоследние\s+(?:пять|5)\s+минут\b", re.I),
    "discussed": re.compile(r"\b(?:что (?:мы )?уже обсудили|что (?:мы )?обсудили|о ч[её]м говорили)\b", re.I),
}
_PAST = re.compile(r"\b(?:раньше|ранее|прошл\w*|предыдущ\w*|в памяти)\b", re.I)
MEMORY_KINDS = {"decision": "decision", "action": "task", "question": "question", "deadline": "milestone", "blocker": "blocker"}
MAX_TURNS = 480
MAX_EVENTS = 320


def task_prefixes(value):
    if not isinstance(value, str) or len(value) > 400:
        raise ValueError("Invalid task prefixes")
    values = tuple(dict.fromkeys(re.split(r"[,\s]+", value.strip().upper()))) if value.strip() else ()
    if len(values) > 24 or not all(_PREFIX.fullmatch(item) for item in values):
        raise RuntimeError("Укажите до 24 префиксов вроде DEMO, TEST через запятую.")
    return values


def task_ids(text, prefixes=()):
    found = [(m.start(), m[0]) for m in facts.JIRA.finditer(text)
             if not prefixes or m[0].rsplit("-", 1)[0] in prefixes]
    found.extend((m.start(), f"{m[1]}#{m[2]}") for pattern in (_ISSUE_URL, _ISSUE_REF) for m in pattern.finditer(text))
    return list(dict.fromkeys(value for _, value in sorted(found)))[:12]


def _key(text):
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


def _add(events, kind, text, **fields):
    if text.strip():
        events.append({"kind": kind, "text": text.strip(), **fields})


def _conditional(text):
    match = _CONDITION.match(text)
    return bool(match and not ("?" in match[1] and
                               (_QUERY_CLAUSE.match(match[1]) or _QUERY_TAIL.search(match[1]))))


def _adjacent(left, right, gap):
    end, at = left.get("end"), right.get("at")
    return end is not None and at is not None and -0.15 <= at - end <= gap


def _linked_candidates(left, right, prefixes):
    """Link only explicit topic labels and clear grammatical continuations."""
    first, following = left["quote"].strip(), right["quote"].strip()
    if not following or len(first) + len(following) > 1600:
        return []
    if _TOPIC_MARKER.fullmatch(first):
        phrase = following.rstrip(".!? ")
        if (not 1 <= len(phrase.split()) <= 14 or len(phrase) < 3 or "?" in following or facts.category(phrase)
                or _PROPOSAL.search(phrase) or _BLOCKER.search(phrase)):
            return []
        return [{"kind": "topic", "text": phrase}]
    if not first.endswith((".", "!", "?", "…")) and _PROPOSAL.search(first) and _CONTINUATION.match(following):
        return [event for event in extract(first+" "+following, prefixes) if event["kind"] == "proposal"]
    return []


def extract(quote, prefixes=()):
    result = []
    clauses = [raw.strip() for raw in facts.sentences(quote) if raw.strip()]
    for index, text in enumerate(clauses):
        ids = task_ids(text, prefixes)
        if topic := _TOPIC.match(text):
            _add(result, "topic", (topic[1] or topic[2]).rstrip(".!? "))
        elif _TOPIC_MARKER.fullmatch(text) and index+1 < len(clauses):
            result.extend(_linked_candidates({"quote": text}, {"quote": clauses[index+1]}, prefixes))
        for task in ids:
            _add(result, "task", task)
        kind = facts.category(text)
        proposal = _PROPOSAL.search(text) and not re.search(r"\bне предлага", text, re.I)
        subject = _OWNER_PROPOSAL.match(text)
        if proposal and kind != "questions":
            _add(result, "proposal", text, owner=subject[1] if subject else "", tasks=ids)
        if kind == "decisions" and not proposal and not _ILLUSTRATION.search(text):
            _add(result, "decision", text, tasks=ids)
        if kind == "actions" and not proposal:
            fields = {"text": text}
            facts.task_fields(fields)
            if not fields["owner"] and (role := _ROLE.search(text)):
                fields["owner"] = role[1].strip()
            _add(result, "action", tasks=ids, **fields)
            if fields["due"]:
                _add(result, "deadline", text, due=fields["due"], tasks=ids)
        elif kind == "questions" and not _RESOLVED.search(text) and not _conditional(text):
            _add(result, "question", text, tasks=ids)
        elif facts.dated_event(text) or re.match(r"^срок(?: выполнения)?\s*[:—–-]", text, re.I):
            fields = {"text": text}
            facts.task_fields(fields)
            if fields["due"] or facts.dated_event(text):
                _add(result, "deadline", text, due=fields["due"], tasks=ids)
        if _BLOCKER.search(text) and not (_RESOLVED.search(text) or "?" in text):
            _add(result, "blocker", text, tasks=ids)
    return result


def _event_id(kind, text, quote, source=""):
    return sha256("\0".join((kind, text, quote, source)).encode()).hexdigest()[:32]


def _seconds(value):
    return round(max(0, value), 2) if type(value) in (float, int) and math.isfinite(value) else None


class LiveMeeting:
    def __init__(self, prefixes=()):
        self.prefixes = prefixes
        self.origin = None
        self.turns = OrderedDict()
        self.digest = deque(maxlen=MAX_EVENTS)
        self.confirmed = set()
        self.anchor = ""
        self.revision = 0
        self._view = None

    def start(self, now):
        if self.origin is None:
            self.origin = now

    def add(self, key, end, quote, span):
        if self.origin is None:
            return
        at = _seconds(span[0] - self.origin) if span else None
        last = _seconds(span[1] - self.origin) if span else None
        turn = {"id": ":".join(map(str, key)), "source": key[1], "at": at, "end": last, "quote": quote,
                "charEnd": end}
        candidates = [(item, turn) for item in extract(quote, self.prefixes)]
        previous = next((value[1] for origin, value in reversed(self.turns.items()) if origin[:2] == key[:2]), None)
        if previous and (_adjacent(previous, turn, 1.5) or (
                previous["at"] == at and previous["end"] == last and at is not None)):
            linked = {**turn, "at": previous["at"], "quote": previous["quote"]+" "+quote,
                      "previous": previous["id"]}
            candidates.extend((event, linked) for event in _linked_candidates(previous, turn, self.prefixes))
        group = [{**item, "id": _event_id(item["kind"], item["text"], ref["quote"], turn["id"]), "ref": ref}
                 for item, ref in candidates]
        self.turns[key] = (end, turn, group)
        if len(self.turns) > MAX_TURNS:
            _, (_, _, earlier) = self.turns.popitem(last=False)
            self.digest.extend(earlier)
        self._changed()

    def correct(self, capture, source, after):
        affected = [key for key, (end, _, _) in self.turns.items() if key[:2] == (capture, source) and end > after]
        old_count = len(self.digest)
        self.digest = deque((row for row in self.digest
                             if not (row["ref"]["id"].startswith(f"{capture}:{source}:")
                                     and row["ref"]["charEnd"] > after)), maxlen=MAX_EVENTS)
        for key in affected:
            del self.turns[key]
        if affected or len(self.digest) != old_count:
            self._changed()

    def _changed(self):
        self._view = None
        self.revision += 1

    def select(self, identifier):
        if identifier != "" and identifier not in self.view()["tasks"]:
            raise RuntimeError("Упоминание задачи больше не доступно.")
        self.anchor = identifier
        self._changed()

    def confirm(self, identifier, value):
        if not any(row["id"] == identifier for row in self.view()["events"]):
            raise RuntimeError("Реплика изменилась. Проверьте обновлённую сводку.")
        if value:
            if len(self.confirmed) >= MAX_EVENTS and identifier not in self.confirmed:
                raise RuntimeError("Достигнут лимит проверок в оперативной сводке.")
            self.confirmed.add(identifier)
        else:
            self.confirmed.discard(identifier)
        self._changed()

    def view(self):
        if self._view is not None:
            return self._view
        grouped = OrderedDict()
        rows = (*self.digest, *(r for _, _, group in self.turns.values() for r in group))
        linked_proposals = {row["ref"]["previous"] for row in rows
                            if row["kind"] == "proposal" and "previous" in row["ref"]}
        for row in rows:
            ref = row["ref"]
            if row["kind"] == "proposal" and ref["id"] in linked_proposals:
                continue
            signature = (row["kind"], _key(row["text"]))
            old = grouped.get(signature)
            if old and row["id"] not in self.confirmed:
                # Source deliveries can arrive in a different order than speech.
                if old["id"] in self.confirmed or (
                    old["ref"]["end"] is not None and ref["at"] is not None and ref["at"] < old["ref"]["end"]
                ):
                    continue
            grouped[signature] = row
            grouped.move_to_end(signature)
        rows = list(grouped.values())[-MAX_EVENTS:]
        self.confirmed.intersection_update(row["id"] for row in rows)
        events = [{**row, "confirmed": row["id"] in self.confirmed} for row in rows]
        tasks = [row["text"] for row in events if row["kind"] == "task"]
        theme = max((row for row in events if row["kind"] == "topic"),
                    key=lambda row: row["ref"]["at"] if row["ref"]["at"] is not None else -1, default=None)
        notes = [row for row in events if row["kind"] in ("proposal", "decision", "blocker", "question")]
        selected = self.anchor if self.anchor in tasks else ""
        mentions = [turn for _, turn, group in self.turns.values() if selected and any(
            row["kind"] == "task" and row["text"] == selected for row in group)][-12:]
        self._view = {"events": events, "tasks": tasks, "selected": selected, "mentions": mentions,
                      "topic": theme, "highlights": notes[-3:], "turns": len(self.turns), "recent": self.recent()}
        return self._view

    def quick(self, question, owner, previous="", details=False, *, role=""):
        if _PAST.search(question):
            return None
        kind = next((kind for kind, pattern in _QUESTION.items() if pattern.search(question)), "")
        if not kind and previous and re.fullmatch(r"(?:а\s+)?(?:можно\s+)?(?:подробнее|ещ[её]|покажи источники)[?!. ]*", question, re.I):
            kind, details = previous, True
        if not kind:
            return None
        if kind == "mine" and not (owner or role):
            return kind, [], "Укажите имя или роль в настройках активного AI-профиля."
        if kind == "discussed":
            events = [row for row in self.view()["events"]
                      if row["kind"] in ("topic", "decision", "action", "question", "blocker")]
            if not events:
                events = [{"kind": "recent", "text": turn["quote"], "ref": turn, "confirmed": False}
                          for turn in self.recent()]
            return kind, events[-(12 if details else 3):], "В текущей встрече пока нет завершённых реплик."
        if kind == "recent":
            turns = [turn for _, turn, _ in self.turns.values() if turn["at"] is not None]
            latest = max((turn["end"] for turn in turns), default=0)
            rows = [{"kind": "recent", "text": turn["quote"], "ref": turn, "confirmed": False}
                    for turn in sorted(turns, key=lambda row: row["at"])
                    if turn["end"] > latest - 300]
            if len(rows) > 3 and not details:
                selected = [rows[0], rows[len(rows)//2], rows[-1]]
            else:
                selected = rows[-12:]
            return kind, selected, "За последние пять минут нет реплик с временной привязкой."
        rows = self.view()["events"]
        filtered = [row for row in rows if row["kind"] == ("action" if kind == "mine" else kind)]
        if kind == "mine":
            names = {_key(value) for value in (owner, role) if value}
            filtered = [row for row in filtered if _key(row.get("owner", "")) in names]
        named = task_ids(question, self.prefixes)
        if len(named) == 1:
            filtered = [row for row in filtered if named[0] in row.get("tasks", ())]
        elif self.view()["selected"] and re.search(r"\bэт\w+\b", question, re.I):
            filtered = [row for row in filtered if self.view()["selected"] in row.get("tasks", ())]
        if kind in ("action", "mine", "question"):
            # Only explicit same-task later evidence removes an item from quick answers.
            filtered = [row for row in filtered if not self._resolved(row, kind)]
        return kind, filtered[-(12 if details else 3):], "В текущих репликах подходящие сведения не найдены."

    def recent(self):
        return [turn for _, turn, _ in list(self.turns.values())[-30:]]

    def _resolved(self, row, kind):
        ids = set(row.get("tasks", ()))
        end = row["ref"]["end"]
        if not ids or end is None:
            return False
        pattern = _ANSWERED if kind == "question" else _COMPLETION
        sibling = "question" if kind == "question" else "action"
        if sum(1 for other in self.view()["events"]
               if other["kind"] == sibling and ids.intersection(other.get("tasks", ()))) != 1:
            return False
        return any(turn["at"] is not None and turn["at"] >= end and pattern.search(turn["quote"])
                   and not re.search(r"\b(?:не|ещ[её] нет|будет|если)\b", turn["quote"], re.I)
                   and ids.intersection(task_ids(turn["quote"], self.prefixes))
                   for _, turn, _ in self.turns.values())


def archived_events(meta, prefixes=()):
    grouped = OrderedDict()
    approvals = set(meta.get("intelligence_approved", ()))
    segments = meta["segments"]
    for index, row in enumerate(segments):
        quote = row["text"]
        at = _seconds(row.get("start"))
        if at is not None and at >= meta["duration"]:
            at = None
        ref = {"id": str(index + 1), "index": index, "at": at, "quote": quote,
               "speaker": row.get("speaker") if row.get("speaker_manual") else ""}
        candidates = [(event, ref) for event in extract(quote, prefixes)]
        if index+1 < len(segments):
            following = segments[index+1]
            start_next, end = _seconds(following.get("start")), _seconds(row.get("end"))
            speaker = row.get("speaker")
            if (speaker == following.get("speaker") and not (row.get("overlap") or following.get("overlap"))
                    and _adjacent({"end": end}, {"at": start_next}, 1.25 if speaker else .6)):
                continued = _linked_candidates(ref, {"quote": following["text"]}, prefixes)
                if continued:
                    full = {**ref, "quote": quote+" "+following["text"], "indices": [index,index+1]}
                    candidates = [(event, source) for event, source in candidates
                                  if not any(item["kind"] == event["kind"] for item in continued)]
                    candidates.extend((event, full) for event in continued)
        for event, source in candidates:
            event_id = _event_id(event["kind"], event["text"], source["quote"])
            signature = (event["kind"], _key(event["text"]))
            if signature in grouped and event_id not in approvals:
                continue
            grouped[signature] = {**event, "id": event_id, "confirmed": event_id in approvals, "ref": source}
    return list(grouped.values())
