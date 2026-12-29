"""One transcript checkpoint per recording. No audio or worker threads are kept here."""

from .echo import matching, overlaps, words
from .transcription import merge_segment_text


def _append(text, part):
    # Already-normalized long transcripts need boundary matching on the tail only.
    if len(text) <= 4096:
        return merge_segment_text(text, part)
    cut = text.rfind(" ", 0, len(text) - 4096) + 1
    return text[:cut] + merge_segment_text(text[cut:], part)


def _distinct(parts, spans):
    """Prefer clean loopback only for a matching, simultaneous reading."""
    if parts.get("mic") and parts.get("sys") and overlaps(spans.get("mic"), spans.get("sys"), 0):
        mic, system = words(parts["mic"]), words(parts["sys"])
        if matching(mic, system, fragment=False):
            return {"sys": parts["sys"]}
    return parts


class ContinuousTranscript:
    """Replace the volatile tail. Only complete windows advance the durable cursor."""

    def __init__(self):
        self.committed = self.shown = 0
        self.retry_at = 0.
        self.lost = False
        self.text = ""
        self.sources = {}
        self.ranges = {}
        self.displayed = {}
        self.ended_at_pause = False

    def update(self, window, parts, *, speech_boundary=False):
        text = self.text
        sources, ranges = self.sources.copy(), self.ranges.copy()
        append = _append
        if speech_boundary:
            # The STT input starts after the previous commit. An identical
            # first word here is new speech, never overlap from the last turn.
            append = _join_disjoint
        for source, part in _distinct(parts, window.spans).items():
            if not part:
                continue
            text = append(text, part)
            if source:
                before = sources.get(source, "")
                value = sources[source] = append(before, part)
                if value != before:
                    # MeetingContext consumes only the last 12,000 characters.
                    previous = [entry for entry in ranges.get(source, ()) if entry[1] > len(value) - 12000]
                    ranges[source] = (*previous, (max(0, len(before) - 1), len(value), window.spans[source]))
        self.shown = window.end
        self.lost |= window.lost
        if window.complete:
            self.committed = window.end
            self.text, self.sources, self.ranges = text, sources, ranges
            self.ended_at_pause = window.pause
        return text, sources, ranges


def _join_disjoint(text, part):
    return f"{text} {part}".strip()
