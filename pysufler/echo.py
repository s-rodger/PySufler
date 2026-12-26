"""Time-aligned text matching for acoustic spill and local speech playback."""

from collections import deque
from difflib import SequenceMatcher
from itertools import groupby
import re
import threading
import time
import numpy as np


_WORD = re.compile(r"[\w]+", re.UNICODE)
_CLAUSE = re.compile(r"[^.!?…]+[.!?…]*")
_IMPORTANT = {"не", "без", "до", "после", "сегодня", "завтра", "вчера"}
_LEAD = {"коллеги", "пожалуйста", "скажите", "подскажите", "нам", "мне"}


def words(text):
    normalized = text.casefold().replace("ё", "е")
    normalized = re.sub(r"\bк следующей встрече\b", "к следующему совещанию", normalized)
    key = [word for word in _WORD.findall(normalized) if word not in _LEAD]
    if len(key) > 3 and key[0] == key[2] and key[1] in ("мы", "вы", "я", "ну"):
        key = key[2:]
    for i in range(len(key) - 3, -1, -1):
        if key[i] == key[i + 2] and key[i] in ("к", "с", "в", "на", "о") and len(key[i + 1]) <= 2:
            del key[i:i + 2]
    return tuple(key)


def overlaps(first, second, padding=.8):
    return first is not None and second is not None and (
        max(first[0], second[0]) <= min(first[1], second[1]) + padding)


def _close_word(a, b):
    return a == b or (min(len(a), len(b)) >= 5 and not (set(a + b) & set("0123456789"))
                      and SequenceMatcher(None, a, b).ratio() >= .80)


def matching(left, right, *, fragment=True):
    """Conservative text comparison for recordings of the same instant."""
    if not left or not right:
        return False
    if left == right:
        return True
    if len(left) > len(right):
        left, right = right, left
    if len(left) == 2 and fragment and len(right) >= 3:
        # A clipped question such as "Какие материалы?" can be the start of
        # a fuller reading. Require both words at the boundary and no negation.
        return left == right[:2] and not any(w in _IMPORTANT or w.isdecimal() for w in right[2:])
    if len(left) < 3 or (len(left) != len(right) and not fragment):
        return False
    for offset in range(len(right) - len(left) + 1):
        window = right[offset:offset + len(left)]
        if any(a != b and (a in _IMPORTANT or b in _IMPORTANT or any(c.isdigit() for c in a + b))
               for a, b in zip(left, window)):
            continue
        if all(_close_word(a, b) for a, b in zip(left, window)):
            if len(left) == len(right) or not any(
                w in _IMPORTANT or any(c.isdigit() for c in w)
                for w in (*right[:offset], *right[offset + len(left):])
            ):
                return True
    return False


def _own_clause(clause, reference):
    if len(clause) == 2 and all(len(w) >= 5 and not w.isdecimal() for w in clause):
        return any(clause == reference[i:i + 2] for i in range(len(reference) - 1))
    if len(clause) < 3 or len(clause) > len(reference):
        return False
    if matching(clause, reference):
        return True
    if len(clause) >= 4 and len(reference) == len(clause) + 1:
        return any(clause == reference[:i] + reference[i + 1:]
                   for i, word in enumerate(reference) if word not in _IMPORTANT and not word.isdecimal())
    return False


class PlaybackEcho:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._references = deque(maxlen=16)

    def begin(self, text):
        reference = [self._clock(), None, [words(part) for part in _CLAUSE.findall(text)], deque(), 0]
        with self._lock:
            self._references.append(reference)
        return reference

    def end(self, reference):
        with self._lock:
            reference[1] = self._clock()

    def retire_before(self, timestamp):
        """Release completed playback once no uncommitted window can contain it."""
        with self._lock:
            while self._references:
                end = self._references[0][1]
                if end is None or end >= timestamp:
                    break
                self._references.popleft()

    def clear(self):
        with self._lock:
            self._references.clear()

    def record(self, reference, block):
        if not len(block):
            return
        with self._lock:
            # A CPU synthesizer can stall between PCM packets. Keep the next
            # reference aligned to actual playback instead of compressing time.
            delay = round((self._clock() - reference[0]) * 16000) - reference[4]
            gap = delay if reference[4] and delay > 3200 else 0
            # Keep the latest minute even when the answer lasts longer. Never
            # allocate silence proportional to a stalled synthesizer's downtime.
            limit = 16_000 * 60
            blocks = reference[3]
            if gap >= limit:
                reference[0] += (reference[4] + gap) / 16000
                blocks.clear()
                reference[4] = 0
            elif gap:
                blocks.append(np.zeros((gap, 1), dtype=block.dtype))
                reference[4] += gap
            blocks.append(block)
            reference[4] += len(block)
            while reference[4] > limit:
                first = blocks.popleft()
                drop = min(len(first), reference[4] - limit)
                if drop < len(first):
                    blocks.appendleft(first[drop:].copy())
                reference[0] += drop / 16000
                reference[4] -= drop

    def audio_references(self, span, *, split_stalls=False, packets=False):
        if span is None:
            return ()
        with self._lock:
            data = [(start, tuple(blocks), min(length, int((end - start + .3) * 16000))
                     if end is not None else length)
                    for start, end, _, blocks, length in self._references
                    if blocks and overlaps(span, (start, min(end + .3, start + length / 16000)
                                                    if end is not None else start + length / 16000), padding=.4)]
        # A long wait between XTTS packets can change the relative latency
        # of the output device. Correlate each continuous run separately.
        def stalled(block):
            return split_stalls and len(block) > 3200 and not block.any()

        references = []
        for start, blocks, length in data:
            offset = 0
            runs = (((False, (block,)) for block in blocks) if packets
                    else groupby(blocks, key=stalled))
            for gap, group in runs:
                pieces = list(group)
                end = min(length, offset + sum(map(len, pieces)))
                timing = (start + offset / 16000, start + end / 16000)
                if not gap and overlaps(span, timing, padding=.4):
                    samples = pieces[0] if packets else np.concatenate(pieces)
                    if not packets or samples.any():
                        references.append((samples[:end-offset], timing))
                offset = end
                if offset >= length:
                    break
        return references

    def exclude(self, text, span):
        if span is None or not text:
            return text
        with self._lock:
            now = self._clock()
            groups = [parts for start, end, parts, _, _ in self._references
                      if overlaps(span, (start, end if end is not None else now), padding=.35)]
        candidates = [part for parts in groups for part in parts]
        if not candidates:
            return text
        # A short greeting on its own may be a genuine reply. Only remove it
        # with the rest of the same, fully matched utterance.
        entire = words(text)
        if len(entire) >= 3 and any(entire == sum(parts, ()) for parts in groups):
            return ""
        kept = []
        for clause in _CLAUSE.findall(text):
            key = words(clause)
            if any(_own_clause(key, part) for part in candidates):
                continue
            # Whisper can omit the sentence boundary between our playback and
            # an interlocutor. Remove only the confirmed playback subsequence.
            tokens = list(_WORD.finditer(clause))
            position, cuts = 0, []
            while position < len(tokens):
                match = next(
                    (len(part) for part in candidates if len(part) >= 3
                     and position + len(part) <= len(tokens)
                     and matching(words(clause[tokens[position].start():tokens[position + len(part) - 1].end()]),
                                  part, fragment=False)),
                    0,
                )
                if match:
                    cuts.append((tokens[position].start(), tokens[position + match - 1].end()))
                position += max(1, match)
            for left, right in reversed(cuts):
                clause = clause[:left] + clause[right:]
            if _WORD.search(clause):
                kept.append(clause.strip(" ,;:-"))
        return " ".join(kept)
