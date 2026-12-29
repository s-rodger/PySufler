"""Local pronunciation preferences, scoped to one AI profile."""
import json
from hashlib import sha256

from .meeting_store import atomic_json
from .pronunciation import validate


VOICE_MODES = ("brief", "natural", "owner", "custom")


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

    def voice_modes(self):
        try:
            path = self.path.with_suffix(".voices.json")
            return self.validate_modes(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {"active": "custom", "voices": {}}

    @staticmethod
    def validate_modes(data):
        if not isinstance(data, dict) or set(data) != {"active", "voices"}:
            raise ValueError("Проверьте параметры голосового режима.")
        active, voices = data["active"], data["voices"]
        if active not in VOICE_MODES or not isinstance(voices, dict) or set(voices) - set(VOICE_MODES):
            raise ValueError("Выберите допустимый голосовой режим.")
        if any(not isinstance(voice, str) or not 1 <= len(voice) <= 64 for voice in voices.values()):
            raise ValueError("Укажите профиль озвучивания для режима.")
        return {"active": active, "voices": dict(voices)}

    def save_modes(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path.with_suffix(".voices.json"), self.validate_modes(data))
