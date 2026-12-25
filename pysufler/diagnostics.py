"""Opt-in technical counters. No prompts, responses, URLs or credentials."""
import json
from datetime import datetime, timezone
import config_manager as config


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
