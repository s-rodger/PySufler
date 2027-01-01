"""Opt-in per-profile history; legacy flat files are never imported/deleted."""

import json
import re
import threading
import uuid
import os
from datetime import datetime, timezone

import config_manager as config
from .memory_query import fold, groups, project_scope


class HistoryStore:
    def __init__(self, root=None):
        self.root = root or config.DATA_DIR / "profiles"
        self._lock = threading.Lock()

    def path(self, identifier):
        if identifier != "local" and not re.fullmatch(r"[a-f0-9]{32}", identifier or ""):
            raise OSError("Некорректный профиль истории")
        path = self.root / identifier / "sessions.jsonl"
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise OSError("Недопустимый путь истории")
        return path

    def append(self, settings, filename, text):
        if not settings.get("save_history", False):
            return False
        path = self.path(settings["active_profile_id"])
        entry = {"id": settings.get("_history_answer_id") or uuid.uuid4().hex, "session": settings.get("_history_session", ""),
                 "time": datetime.now(timezone.utc).isoformat(),
                 "kind": "question" if filename == "transcript.txt" else "answer", "text": text,
                 "question": settings.get("_history_question", "") if filename != "transcript.txt" else text,
                 "model": settings.get("llm_model", ""), "seconds": settings.get("_generation_seconds"),
                 "project": settings.get("_history_project", ""),
                 "channel": settings.get("_history_channel", "text"),
                 "document": bool(settings.get("_dialogue_documents")),
                 "private": bool(settings.get("_history_private") or settings.get("_dialogue_documents")),
                 "sources": settings.get("_history_sources", [])}
        original = settings.get("_stt_raw_question")
        corrected = settings.get("_stt_corrected_question")
        if filename == "transcript.txt" and corrected and corrected != text:
            entry.update(rawQuestion=text, question=corrected)
        elif filename != "transcript.txt" and original and original != entry["question"]:
            entry["rawQuestion"] = original
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as target:
                target.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True

    def list(self, identifier):
        path = self.path(identifier)
        if not path.exists():
            return []
        from collections import deque
        with self._lock, path.open(encoding="utf-8") as source:
            lines = deque(source, maxlen=200)
        entries = []
        seen = set()
        for line in reversed(lines):
            try:
                item = json.loads(line)
                if isinstance(item, dict) and isinstance(item.get("text"), str) and item.get("id") not in seen:
                    if item.get("id"):
                        seen.add(item["id"])
                    entries.append({key: item.get(key, "") for key in ("id", "session", "time", "kind", "text", "question",
                                    "rawQuestion", "model", "seconds", "channel", "document", "private", "sources", "project")})
            except (ValueError, TypeError):
                continue
        return entries

    def excerpts(self, identifier, question, project, limit=4):
        _, terms = project_scope(question)
        stop = {"что", "кто", "где", "как", "когда", "найди", "напомни", "покажи", "пожалуйста", "про",
                "сказал", "сказали", "обсуждали", "говорили", "упоминали", "истории", "разговоров",
                "разговоре", "диалога", "диалоге", "прошлом", "прошлых", "предыдущем", "предыдущих", "раньше"}
        query = " ".join(word for word in re.findall(r"\w+", fold(terms))
                         if len(word) >= 3 and word not in stop)
        required = groups(query, related=True)
        if not required and not project:
            return []
        found = []
        for entry in self.list(identifier):
            if entry["private"] or entry["document"] or entry["sources"]:
                continue
            topic = entry["project"] or project_scope(entry["question"])[0]
            if project and fold(topic) != fold(project):
                continue
            words = re.findall(r"\w+", fold(entry["question"] + " " + entry["text"]))
            if not all(any(all(any(word.startswith(stem) for word in words) for stem in alternative)
                           for alternative in alternatives) for alternatives in required):
                continue
            found.append({"kind": "history", "title": "Сохранённый разговор", "text": entry["text"][:600],
                          "historyId": entry["id"], "received": entry["time"]})
            if len(found) == limit:
                break
        return found

    def clear(self, identifier):
        with self._lock:
            self.path(identifier).unlink(missing_ok=True)

    def delete(self, identifier, entry_id):
        path = self.path(identifier)
        with self._lock:
            if not path.exists():
                return
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            kept = []
            for line in lines:
                try:
                    item = json.loads(line)
                    if isinstance(item, dict) and item.get("id") == entry_id:
                        continue
                except ValueError:
                    pass
                kept.append(line)
            temporary = path.with_suffix(".tmp")
            try:
                with temporary.open("w", encoding="utf-8", newline="") as target:
                    target.writelines(kept)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
