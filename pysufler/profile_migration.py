"""Copy an existing profile into a new desktop data directory."""
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from .meeting_store import read_json
from .updates import UpdateStore, _regular


_PARTITION = re.compile(r"(?:personal|work)-[0-9a-f]{24}")


def migrate_profile(source, target):
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve() or target.exists() or target.is_symlink():
        raise ValueError("Для переноса нужен новый каталог данных PySufler.")
    if not source.is_dir() or not (source / "profiles.json").is_file():
        raise ValueError("Исходный профиль PySufler не найден.")
    redirect = read_json(source / "meeting_folders.json", {})
    if not isinstance(redirect, dict):
        raise ValueError("Не удалось прочитать расположение библиотек встреч.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".profile-copy-", dir=target.parent) as work:
        snapshot = Path(work) / "profile"
        UpdateStore(source / "updates", source)._backup(snapshot)
        feed = source / "updates" / "feed.json"
        if feed.is_file():
            _regular(feed.parent)
            _regular(feed)
            (snapshot / "updates").mkdir()
            shutil.copy2(feed, snapshot / "updates" / feed.name)
        for partition, parent in redirect.items():
            if not isinstance(partition, str) or not _PARTITION.fullmatch(partition) or not isinstance(parent, str):
                raise ValueError("Устаревшее расположение библиотеки встреч требует проверки.")
            if parent.startswith(("\\\\", "//")) or not Path(parent).is_absolute():
                raise ValueError("Внешняя библиотека должна быть на локальном диске.")
            original = Path(parent) / "PySufler-Meetings" / partition
            if original.resolve() == (source / "PySufler-Meetings" / partition).resolve():
                continue
            for path in (Path(parent), original.parent, original):
                if path.exists() or path.is_symlink():
                    _regular(path)
            if not original.is_dir():
                raise ValueError("Внешняя библиотека встреч недоступна. Подключите её для переноса.")
            destination = snapshot / "PySufler-Meetings" / partition
            # The redirected library is authoritative. Preserve any older local copy separately.
            if destination.exists():
                previous = snapshot / "migration-previous-libraries" / partition
                previous.parent.mkdir(exist_ok=True)
                destination.rename(previous)
            destination.parent.mkdir(exist_ok=True)
            UpdateStore(original / "updates", original)._backup(destination)
        (snapshot / "meeting_folders.json").unlink(missing_ok=True)
        snapshot.rename(target)
