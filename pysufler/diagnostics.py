"""Opt-in technical counters. No prompts, responses, URLs or credentials."""
import json
import os
import re
import time
from collections import Counter, deque
from datetime import datetime, timezone
import config_manager as config

ERROR_CODES = frozenset({"stt", "llm", "tts", "source", "meeting", "command", "connection"})
STATES = frozenset({"idle", "listening", "processing", "ready", "error", "cancelled", "generating",
                    "completed", "synthesizing", "playing", "online", "offline", "busy", "auth",
                    "reachable", "unknown", "blocked", "disconnected", "checking", "configured"})
QUEUE_STATES = frozenset({"queued", "running", "done", "cancelled", "error", "failed", "interrupted", "review"})
STAGES = frozenset({"transcribe", "diarize", "align", "dictionary", "analyze", "import", "memory"})


def _enum(value, entries, fallback="unknown"):
    return value if isinstance(value, str) and value in entries else fallback


def _number(value, maximum=1 << 40):
    return round(value, 3) if type(value) in (int, float) and 0 <= value <= maximum else None


class SessionDiagnostics:
    """Keep process-local counters and event codes only. No raw messages or endpoints."""

    def __init__(self):
        self.started = time.monotonic()
        self.errors = deque(maxlen=8)
        self.timings = {}
        self._copilot_start = None

    def error(self, code):
        if code not in ERROR_CODES:
            return
        at = round(time.monotonic() - self.started, 1)
        if self.errors and self.errors[-1]["code"] == code and at - self.errors[-1]["at"] < 2:
            return
        self.errors.append({"code": code, "at": at})

    def timing(self, kind, value):
        if kind in ("stt", "generation", "firstText", "copilot", "synthesis", "dialogue_memory", "dialogue_mcp"):
            if (seconds := _number(value, 86400)) is not None:
                self.timings[kind] = seconds

    def start_copilot(self):
        self._copilot_start = time.monotonic()

    def finish_copilot(self, completed):
        if completed and self._copilot_start is not None:
            self.timing("copilot", time.monotonic() - self._copilot_start)
        self._copilot_start = None

    def snapshot(self, *, build, scope, route, state, audio, capture, queue, services, rings):
        version = build.get("version")
        revision = build.get("commit")
        stage = (queue.get("active") or {}).get("stage")
        counts = Counter(_enum(item.get("status"), QUEUE_STATES) for item in queue.get("items", ()))
        gpu = queue.get("gpu")
        gpu = {key: value for key in ("freeMiB", "totalMiB", "loadPercent")
               if isinstance(gpu, dict) and (value := _number(gpu.get(key))) is not None}
        source_counts = Counter(_enum(source.get("state"), STATES) for source in services)
        return {
            "schema": 1,
            "version": version if isinstance(version, str) and re.fullmatch(r"\d+(?:\.\d+){2}(?:-[a-z]+\.\d+)?", version) else "",
            "commit": revision if isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{7,40}", revision) else "",
            "uptimeSeconds": round(time.monotonic() - self.started, 1),
            "profile": {"scope": _enum(scope, ("personal", "work")), "route": _enum(route, ("direct", "hub"))},
            "services": {
                "ai": _enum(state.get("connection", {}).get("state"), STATES),
                "stt": _enum(state.get("stt", {}).get("state"), STATES),
                "tts": _enum(state.get("speech", {}).get("state"), STATES),
                "sourcesByState": dict(source_counts),
            },
            "capture": {
                "assistant": audio.get("recording") is True,
                "meeting": capture.get("active") is True,
                "paused": capture.get("paused") is True,
                "mic": audio.get("micOpen") is True,
                "sys": audio.get("sysOpen") is True,
                "assistantSeconds": _number(audio.get("seconds")),
                "meetingSeconds": _number(capture.get("seconds")),
            },
            "queue": {"running": queue.get("running") is True, "stage": _enum(stage, STAGES),
                      "counts": dict(counts)},
            "resources": {"cpuThreads": os.cpu_count(), "audioBufferBytes": _number(rings),
                          "localGpu": gpu or None},
            "latencySeconds": dict(self.timings),
            "recentErrors": list(self.errors),
        }


def diagnostic_event(enabled, event, **metrics):
    if not enabled:
        return
    allowed = {"raw_bytes", "extracted_chars", "cleaned_chars", "merged_chars", "status_code"}
    safe = {key: value for key, value in metrics.items() if key in allowed and isinstance(value, (int, float))}
    error = metrics.get("error_type")
    if isinstance(error, str) and error.isidentifier() and len(error) <= 40:
        safe["error_type"] = error
    try:
        config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with (config.LOGS_DIR / "web-technical.log").open("a", encoding="utf-8") as target:
            target.write(json.dumps({"time": datetime.now(timezone.utc).isoformat(),
                                     "event": event if event in ("whisper_live_error", "whisper_final_error", "whisper_live_chunk") else "technical", **safe}) + "\n")
    except OSError:
        pass
