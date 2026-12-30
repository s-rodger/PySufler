"""Copy an existing profile into a new desktop data directory."""
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from .meeting_store import read_json
from .updates import UpdateStore, _io_path, _regular


_PARTITION = re.compile(r"(?:personal|work)-[0-9a-f]{24}")


def _libraries(source, redirect):
    libraries = []
    for partition, parent in redirect.items():
        if not isinstance(partition, str) or not _PARTITION.fullmatch(partition) or not isinstance(parent, str):
            raise ValueError("Устаревшее расположение библиотеки встреч требует проверки.")
        if parent.startswith(("\\\\", "//")) or not Path(parent).is_absolute():
            raise ValueError("Внешняя библиотека должна быть на локальном диске.")
        original = Path(parent) / "PySufler-Meetings" / partition
        local = source / "PySufler-Meetings" / partition
        if _io_path(original).resolve() == _io_path(local).resolve():
            continue
        for path in (Path(parent), original.parent, original):
            path = _io_path(path)
            if path.exists() or path.is_symlink():
                _regular(path)
        if not _io_path(original).is_dir():
            raise ValueError("Внешняя библиотека встреч недоступна. Подключите её для переноса.")
        libraries.append((partition, UpdateStore(original / "updates", original)))
    return libraries


def _check_destination(target, files):
    if os.name != "nt":
        return
    for relative in files:
        path = target / relative
        # The snapshot uses long-path APIs. The live profile is also opened by
        # Qt and audio libraries, so leave room for their directory operations
        # and for SQLite sidecars on systems with legacy Win32 paths.
        path_size = len(os.path.abspath(path).encode("utf-16-le")) // 2
        directory_size = len(os.path.abspath(path.parent).encode("utf-16-le")) // 2
        sqlite_suffix = 8 if path.suffix.casefold() in {".db", ".sqlite", ".sqlite3"} else 0
        if path_size + sqlite_suffix >= 260 or directory_size >= 248:
            raise ValueError("Путь к новому профилю слишком длинный для Windows. Выберите более короткое "
                             "расположение данных и повторите перенос. Исходные данные сохранены.")


def migrate_profile(source, target):
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve() or target.exists() or target.is_symlink():
        raise ValueError("Для переноса нужен новый каталог данных PySufler.")
    if not _io_path(source).is_dir() or not _io_path(source / "profiles.json").is_file():
        raise ValueError("Исходный профиль PySufler не найден.")
    redirect = read_json(_io_path(source / "meeting_folders.json"), {})
    if not isinstance(redirect, dict):
        raise ValueError("Не удалось прочитать расположение библиотек встреч.")
    store = UpdateStore(source / "updates", source)
    libraries = _libraries(source, redirect)
    _check_destination(target, (Path("profiles.json"), Path("updates/feed.json")))
    _check_destination(target, store._backup_files())
    for partition, external in libraries:
        _check_destination(target / "PySufler-Meetings" / partition, external._backup_files())
        local = source / "PySufler-Meetings" / partition
        if _io_path(local).is_dir():
            previous = UpdateStore(local / "updates", local)
            _check_destination(target / "migration-previous-libraries" / partition, previous._backup_files())
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".profile-copy-", dir=_io_path(target.parent)) as work:
        snapshot = Path(work) / "profile"
        store._backup(snapshot)
        feed = _io_path(source / "updates" / "feed.json")
        if feed.is_file():
            _regular(feed.parent)
            _regular(feed)
            (snapshot / "updates").mkdir()
            shutil.copy2(feed, snapshot / "updates" / feed.name)
        for partition, external in libraries:
            destination = snapshot / "PySufler-Meetings" / partition
            # The redirected library is authoritative. Preserve any older local copy separately.
            if destination.exists():
                previous = snapshot / "migration-previous-libraries" / partition
                previous.parent.mkdir(exist_ok=True)
                destination.rename(previous)
            destination.parent.mkdir(exist_ok=True)
            external._backup(destination)
        (snapshot / "meeting_folders.json").unlink(missing_ok=True)
        snapshot.rename(_io_path(target))
