"""Checkpointed processing of one meeting in its current profile."""
from copy import deepcopy
from hashlib import sha256
import json
import time

from .streaming import GenerationCancelled

STAGES = ("transcribe", "diarize", "align", "dictionary", "analyze")
LABELS = {
    "transcribe": "Распознаю речь", "diarize": "Определяю спикеров",
    "align": "Сопоставляю реплики", "dictionary": "Проверяю словарь",
    "analyze": "Готовлю протокол",
}
COMPLETED = ("done", "skipped")


def signature(track, detail, with_terms, stt, llm, options):
    fields = ("scope", "engine", "url", "model", "segmentation", "embedding",
              "speakers", "min_speakers", "max_speakers", "threshold", "threads")
    values = [
        track, detail, with_terms,
        [stt.get(k) for k in ("active_stt_profile_id", "stt_api_type", "whisper_url", "stt_model", "language")],
        [llm.get(k) for k in ("active_profile_id", "connection_scope", "llm_api_type", "llm_url", "llm_model")],
        [options.get(k) for k in fields],
    ]
    extra = {}
    if options.get("overlap_policy", "dominant") != "dominant":
        extra["overlap_policy"] = options["overlap_policy"]
    if options.get("engine") == "sherpa" and options.get("min_reaction", .25) != .25:
        extra["min_reaction"] = options["min_reaction"]
    if options.get("engine") in ("nemo", "pyannote"):
        engine = options["engine"]
        keys = ("nemo_cli", "nemo_model", "nemo_onset") if engine == "nemo" else ("pyannote_python", "pyannote_model")
        extra.update((key, options.get(key)) for key in (*keys, "device"))
    if extra:
        values.append(extra)
    return sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def content_signature(track, detail, with_terms, stt, llm, options):
    """Admission and hardware limits do not invalidate completed text stages."""
    neutral = {**options, "device": "", "threads": 0}
    return signature(track, detail, with_terms, stt, llm, neutral)


def plan(track, detail, with_terms, binding):
    return {"track": track, "detail": detail, "withTerms": with_terms,
            "binding": binding, "steps": {stage: {"status": "pending"} for stage in STAGES}}


def run(meta, pipeline, operations, *, token, save, publish, error_text, retry="", resume=False, before=None):
    """Commit each result independently, and yield to the user on dictionary review."""
    meta["workflow"] = pipeline
    states = pipeline["steps"]

    def update(stage, status, elapsed=None, reason=""):
        state = states[stage] = {"status": status}
        if elapsed is not None:
            state["seconds"] = round(elapsed, 2)
        if reason:
            state["reason"] = reason
        save(meta)
        publish(deepcopy(states))

    if retry:
        start = STAGES.index(retry)
        if not all(states[key]["status"] in COMPLETED for key in STAGES[:start]):
            raise RuntimeError("Сначала завершите предыдущие этапы.")
        selected = (retry,)
    else:
        if resume and states["dictionary"]["status"] == "review":
            token.check()
            update("dictionary", "done", states["dictionary"].get("seconds"))
        selected = STAGES

    for stage in selected:
        if not retry and states[stage]["status"] in COMPLETED:
            continue
        if states[stage]["status"] == "review" and not retry:
            return {"message": "Проверьте словарные правки и продолжите обработку."}
        since = time.monotonic()
        try:
            token.check()
            if before is not None:
                before(stage)
            update(stage, "running")
            # Stage mutations become visible only after a successful operation.
            changes, proposals, skipped = operations[stage]()
            token.check()
        except GenerationCancelled:
            update(stage, "cancelled", time.monotonic()-since)
            return {"message": "Действие отменено"}
        except Exception as exc:
            update(stage, "error", time.monotonic()-since)
            return {"error": error_text(exc)}
        if retry and changes:
            for later in STAGES[STAGES.index(stage)+1:]:
                states[later] = {"status": "pending"}
        meta.update(changes)
        status = "review" if proposals else "skipped" if skipped else "done"
        update(stage, status, time.monotonic()-since, skipped if isinstance(skipped, str) else "")
        if proposals:
            return {"suggestions": proposals, "message": "Проверьте словарные правки и продолжите обработку."}
    complete = all(states[key]["status"] in COMPLETED for key in STAGES)
    return {"message": "Совещание обработано" if complete else "Этап завершён"}
