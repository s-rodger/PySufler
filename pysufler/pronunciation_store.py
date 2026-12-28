"""Local pronunciation preferences, scoped to one AI profile."""
import json
from hashlib import sha256

from .meeting_store import atomic_json
from .pronunciation import validate


class PronunciationStore:
    def __init__(self, base, identifier, scope):
        if scope not in ("personal", "work"):
            raise ValueError("Неизвестный контур.")
        key = sha256(identifier.encode()).hexdigest()[:24]
        self.path = base / "pronunciation" / f"{scope}-{key}.json"

    def read(self):
        try:
            return self.load_file(self.path)
        except (OSError, ValueError):
            return validate({})

    @staticmethod
    def load_file(path):
        if path.stat().st_size > 160_000:
            raise ValueError("Словарь произношения превышает 160 КБ.")
        return validate(json.loads(path.read_text(encoding="utf-8-sig")))

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, validate(data))
