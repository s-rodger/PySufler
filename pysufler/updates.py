"""Signed, side-by-side PySufler desktop updates."""
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote, urlsplit
from zipfile import ZipFile

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .meeting_store import atomic_json

MANIFEST = "pysufler-update.json"
SIGNATURE = "pysufler-update.sig"
MAX_PACKAGE = 1024**3
MANIFEST_LIMIT = 16384
_VERSION = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-(preview|rc)\.(\d{1,4}))?")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
_ASSET = re.compile(r"PySufler-[A-Za-z0-9.-]{1,90}-portable\.zip")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?$", re.I)
_TRANSIENT_HTTP = {408, 429, 502, 503, 504}


class UpdateCancelled(Exception):
    pass


class UpdateAuthenticityError(ValueError):
    pass


class GitHubRateLimit(ValueError):
    def __init__(self, retry_at):
        super().__init__("Лимит запросов GitHub исчерпан. Доступность обновлений пока не проверена.")
        self.retry_at = retry_at


def _github_status(response):
    if response.status_code in (403, 429):
        headers = response.headers
        retry = headers.get("Retry-After")
        exhausted = headers.get("X-RateLimit-Remaining") == "0"
        identified = retry is not None or exhausted or response.status_code == 429
        if not identified:
            try:
                body = next(response.iter_bytes(chunk_size=4096), b"")
                identified = b"rate limit" in body.lower()
            except httpx.HTTPError:
                pass
        if identified:
            now = int(time.time())
            times = [now + 60]
            if retry:
                try:
                    times.append(now + int(retry))
                except ValueError:
                    try:
                        times.append(int(parsedate_to_datetime(retry).timestamp()))
                    except (ValueError, TypeError, OverflowError):
                        pass
            if exhausted:
                try:
                    times.append(int(headers.get("X-RateLimit-Reset", "")))
                except ValueError:
                    pass
            raise GitHubRateLimit(max(times))
    response.raise_for_status()


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled()


def version(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Недопустимый номер версии обновления.")
    a,b,c,label,step = match.groups()
    canonical = ".".join(str(int(v)) for v in (a,b,c)) + (f"-{label}.{int(step)}" if label else "")
    if canonical != value:
        raise ValueError("Номер версии должен быть в канонической форме.")
    return int(a),int(b),int(c),{"preview":0,"rc":1,None:2}[label],int(step or 0)


def release_channel(value):
    return "stable" if version(value)[3] == 2 else "preview"


def public_key(value):
    try:
        if not isinstance(value, str) or len(value) != 64:
            raise ValueError()
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(value))
    except ValueError:
        raise ValueError("Укажите доверенный открытый ключ Ed25519 в виде 64 шестнадцатеричных символов.") from None


def github_repo(value):
    if not isinstance(value,str) or not _REPO.fullmatch(value) or value.split("/")[1] in (".",".."):
        raise ValueError("Укажите репозиторий GitHub в формате владелец/репозиторий.")
    return value


def signed_manifest(raw, signature, key):
    if len(raw) > MANIFEST_LIMIT or len(signature) > 160:
        raise ValueError("Манифест обновления превышает лимит.")
    try:
        key.verify(base64.b64decode(signature.strip(), validate=True), raw)
    except (InvalidSignature, ValueError):
        raise ValueError("Подпись обновления не соответствует доверенному ключу.") from None
    data = json.loads(raw)
    required = {"app","version","package","sha256"}
    if (not isinstance(data, dict) or not required <= data.keys()
            or set(data) - required - {"size","notes"} or data["app"] != "PySufler"):
        raise ValueError("Неизвестный формат подписанного манифеста.")
    version(data["version"])
    size = data.get("size")
    notes = data.get("notes","")
    if (not _ASSET.fullmatch(str(data["package"])) or data["package"] != f"PySufler-{data['version']}-portable.zip"
            or not re.fullmatch(r"[a-f0-9]{64}", str(data["sha256"]))
            or (size is not None and (type(size) is not int or not 1 <= size <= MAX_PACKAGE))
            or not isinstance(notes,str) or len(notes)>4000):
        raise ValueError("Некорректное описание пакета в подписанном манифесте.")
    return {**data,"size":size,"notes":notes}


class PackageSource:
    def __init__(self, *, folder=None, repo="", key="", token="", channel=None):
        self.folder = Path(folder).resolve(strict=True) if folder else None
        self.repo = github_repo(repo) if repo else ""
        if self.folder is None and not self.repo:
            raise ValueError("Выберите локальный каталог или настройте репозиторий GitHub.")
        self.key = public_key(key)
        self.token = token
        self.channel = channel
        if channel not in (None, "stable", "preview"):
            raise ValueError("Неизвестный канал обновлений.")

    def _api(self, path):
        return "https://api.github.com/repos/" + self.repo + path

    def _headers(self, accept):
        headers = {"Accept": accept, "User-Agent":"PySufler-Update", "X-GitHub-Api-Version":"2022-11-28"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def _read_asset(self, client, assets, name, limit):
        if self.folder is not None:
            path = self.folder / name
            if not path.is_file() or path.is_symlink() or path.stat().st_size > limit:
                raise ValueError("Файл пакета отсутствует или превышает лимит.")
            with path.open("rb") as stream:
                yield from iter(lambda: stream.read(1024**2), b"")
            return
        identifier = assets.get(name)
        if type(identifier) is not int or identifier <= 0:
            raise UpdateAuthenticityError("В выпуске отсутствует подписанный файл обновления.")
        url = self._api(f"/releases/assets/{identifier}")
        headers = self._headers("application/octet-stream")
        for _ in range(3):
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code in (301,302,303,307,308):
                    url = response.headers.get("location", "")
                    address = urlsplit(url)
                    host = address.hostname or ""
                    if (address.scheme != "https" or not host.endswith(".githubusercontent.com")
                            or address.username or address.password or address.port not in (443,None)):
                        raise ValueError("Перенаправление пакета за пределы GitHub.")
                    headers = {}
                    continue
                _github_status(response)
                size = 0
                for chunk in response.iter_bytes(1024**2):
                    size += len(chunk)
                    if size > limit:
                            raise UpdateAuthenticityError("Пакет превышает подписанный лимит.")
                    yield chunk
                return
        raise ValueError("Слишком много перенаправлений пакета.")

    @staticmethod
    def _client():
        return httpx.Client(timeout=httpx.Timeout(45, connect=8), follow_redirects=False, trust_env=False)

    def check(self, cache=None):
        cache = {} if cache is None else cache
        with self._client() as client:
            assets, tag = {}, None
            if self.folder is None:
                headers = self._headers("application/vnd.github+json")
                etag = cache.get("etag", "")
                if isinstance(etag, str) and len(etag) <= 256 and re.fullmatch(r'(?:W/)?"[^"\r\n]+"', etag):
                    headers["If-None-Match"] = etag
                with client.stream("GET", self._api("/releases?per_page=16"),
                                  headers=headers) as response:
                    if response.status_code == 304:
                        raw = base64.b64decode(cache["manifest"], validate=True)
                        signature = base64.b64decode(cache["signature"], validate=True)
                        data = self._verified_release(raw, signature, cache["tag"])
                        return data, cache["assets"]
                    _github_status(response)
                    etag = response.headers.get("ETag", "")
                    payload = bytearray()
                    for chunk in response.iter_bytes():
                        payload.extend(chunk)
                        if len(payload) > 2 * 1024**2:
                            raise ValueError("Каталог выпусков слишком большой.")
                candidates = []
                for release in json.loads(payload):
                    names = {a["name"]: a["id"] for a in release.get("assets", [])}
                    tag_name = str(release.get("tag_name", "")).removeprefix("v")
                    if release.get("draft") or not _VERSION.fullmatch(tag_name):
                        continue
                    try:
                        release_version = version(tag_name)
                    except ValueError:
                        continue
                    if self.channel is None or release_channel(tag_name) == self.channel:
                        if self.channel == "stable" and release.get("prerelease"):
                            continue
                        candidates.append((release_version,tag_name,names))
                if not candidates:
                    raise UpdateAuthenticityError("Не найден подписанный выпуск PySufler для этого канала.")
                _,tag,assets = max(candidates, key=lambda row: row[0])
            try:
                raw = b"".join(self._read_asset(client, assets, MANIFEST, MANIFEST_LIMIT))
                signature = b"".join(self._read_asset(client, assets, SIGNATURE, 160))
            except GitHubRateLimit:
                raise
            except ValueError as exc:
                raise UpdateAuthenticityError(str(exc)) from exc
        data = self._verified_release(raw, signature, tag)
        if tag is not None and etag and len(etag) <= 256:
            names = (MANIFEST, SIGNATURE, data["package"])
            cache.update(etag=etag, tag=tag, assets={name: assets[name] for name in names if name in assets},
                         manifest=base64.b64encode(raw).decode("ascii"),
                         signature=base64.b64encode(signature).decode("ascii"))
        else:
            cache.clear()
        return data,assets

    def _verified_release(self, raw, signature, tag):
        try:
            data = signed_manifest(raw, signature, self.key)
            if tag is not None and tag != data["version"]:
                raise ValueError("Версия тега не совпадает с подписанным манифестом.")
            if self.channel is not None and release_channel(data["version"]) != self.channel:
                raise ValueError("Подписанный пакет относится к другому каналу.")
        except ValueError as exc:
            raise UpdateAuthenticityError(str(exc)) from exc
        return data

    def download(self, checked, assets, file, *, cancel=None, progress=lambda *_: None):
        size = checked.get("size")
        for attempt in range(1, 4):
            _check_cancel(cancel)
            total, digest = 0,hashlib.sha256()
            progress(total,size,attempt)
            try:
                # Restart from byte zero with a fresh digest after a transport failure.
                with httpx.Client(timeout=httpx.Timeout(8, connect=5), follow_redirects=False,
                                  trust_env=False) as client, file.open("xb") as stream:
                    for chunk in self._read_asset(client, assets, checked["package"], size or MAX_PACKAGE):
                        _check_cancel(cancel)
                        total += len(chunk)
                        if total > (size or MAX_PACKAGE):
                            raise UpdateAuthenticityError("Размер пакета превышает лимит.")
                        digest.update(chunk)
                        stream.write(chunk)
                        progress(total,size,attempt)
                _check_cancel(cancel)
                if (size is not None and total != size) or digest.hexdigest() != checked["sha256"]:
                    raise UpdateAuthenticityError("SHA256 или размер пакета не совпадает с манифестом.")
                return
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                file.unlink(missing_ok=True)
                if attempt == 3 or (isinstance(error,httpx.HTTPStatusError)
                                    and error.response.status_code not in _TRANSIENT_HTTP):
                    raise
                if cancel is not None:
                    cancel.wait(.25 * attempt)
            except (UpdateCancelled, ValueError):
                file.unlink(missing_ok=True)
                raise


def _members(archive):
    seen = set()
    total = 0
    if len(archive.infolist()) > 24000:
        raise ValueError("В пакете слишком много файлов.")
    for member in archive.infolist():
        name = member.filename
        path = PurePosixPath(name)
        parts = name.rstrip("/").split("/")
        allowed = parts[0] == "_internal" or (len(parts) == 1 and parts[0] in
                                               ("PySufler.exe", "Start PySufler.cmd", "README.txt"))
        if (not allowed or path.is_absolute() or "\\" in name or PureWindowsPath(name).drive
                or any(not p or p in (".","..") or p.endswith((".", " ")) or _RESERVED.fullmatch(p)
                       or any(ch in p for ch in '<>:"|?*') or any(ord(ch)<32 for ch in p) for p in parts)
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise ValueError("В пакете найден недопустимый путь.")
        key = "/".join(parts).casefold()
        if key in seen:
            raise ValueError("В пакете обнаружены повторяющиеся пути.")
        seen.add(key)
        total += member.file_size
        if total > 2 * MAX_PACKAGE:
            raise ValueError("Распакованный пакет превышает лимит.")
        yield member,parts
    if "pysufler.exe" not in seen:
        raise ValueError("В пакете отсутствует PySufler.exe.")


def _regular(path):
    if path.is_symlink() or (getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400):
        raise ValueError("Ссылки и точки повторного анализа в каталоге обновлений не поддерживаются.")


def _io_path(path):
    """Keep nested package paths usable under long Windows data directories."""
    path = Path(path)
    if os.name == "nt":
        absolute = os.path.abspath(path)
        if absolute.startswith(("\\\\?\\", "\\\\.\\")):
            return Path(absolute)
        if absolute.startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + absolute[2:])
        return Path("\\\\?\\" + absolute)
    return path


def _backup_database(source, target):
    from contextlib import closing

    if os.name == "nt":
        # Preserve the extended Windows path in the URI, including the '?'
        # marker. SQLite also needs it for database sidecars.
        source_uri = "file://" + quote(_io_path(source).as_posix(), safe="/:")
        source_uri += "?mode=ro&vfs=win32-longpath"
    else:
        source_uri = source.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source_uri, uri=True)) as db:
        with closing(sqlite3.connect(_io_path(target))) as copy:
            db.backup(copy, pages=128)


class UpdateStore:
    def __init__(self, root, state):
        self.root, self.state = Path(root),Path(state)
        self.versions = self.root / "versions"
        self.path = self.root / "history.json"

    def cached(self, information):
        digest = information["sha256"]
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Недопустимая контрольная сумма пакета.")
        return self.root / "downloads" / (digest + ".zip")

    def download_only(self, source, information, assets, *, cancel=None, progress=lambda *_: None):
        target = self.cached(information)
        self.root.mkdir(parents=True, exist_ok=True)
        _regular(self.root)
        target.parent.mkdir(exist_ok=True)
        _regular(target.parent)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=_io_path(target.parent)) as scratch:
            package = Path(scratch) / "package.zip"
            source.download(information, assets, package, cancel=cancel, progress=progress)
            _check_cancel(cancel)
            os.replace(package, target)
        for older in target.parent.glob("*.zip"):
            if older != target and re.fullmatch(r"[a-f0-9]{64}\.zip", older.name):
                older.unlink(missing_ok=True)
        return target

    def _copy_download(self, information, target, cancel):
        cached = self.cached(information)
        if not cached.exists():
            return False
        _regular(cached.parent)
        _regular(cached)
        size, digest = 0, hashlib.sha256()
        limit = information.get("size") or MAX_PACKAGE
        with cached.open("rb") as source, target.open("xb") as output:
            for block in iter(lambda: source.read(1024**2), b""):
                _check_cancel(cancel)
                size += len(block)
                if size > limit:
                    break
                digest.update(block)
                output.write(block)
        if (size > limit or (information.get("size") is not None and size != limit)
                or digest.hexdigest() != information["sha256"]):
            cached.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise UpdateAuthenticityError("Скачанный пакет повреждён. Скачайте его повторно.")
        return True

    def history(self):
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            return rows[-60:] if isinstance(rows,list) else []
        except (OSError,ValueError):
            return []

    def _note(self, action, release):
        self.root.mkdir(parents=True,exist_ok=True)
        _regular(self.root)
        log = self.history() + [{"action":action,"version":release,
                                 "time":datetime.now(timezone.utc).isoformat(timespec="seconds")}]
        atomic_json(self.path, log[-60:])

    def installed(self):
        if not self.versions.is_dir():
            return []
        _regular(self.versions)
        return sorted((p.name for p in self.versions.iterdir() if _VERSION.fullmatch(p.name)
                       and p.is_dir() and not p.is_symlink() and (p/"PySufler.exe").is_file()), key=version, reverse=True)

    def _backup_files(self, cancel=None):
        def fail(exc):
            raise exc

        state = _io_path(self.state)
        excluded = _io_path(self.root)
        _regular(state)
        for folder, dirs, names in os.walk(state, onerror=fail, followlinks=False):
            folder = Path(folder)
            dirs[:] = [name for name in dirs if folder / name != excluded]
            for name in dirs:
                _regular(folder / name)
            for name in names:
                _check_cancel(cancel)
                source = folder / name
                _regular(source)
                if name.endswith(("-wal", "-shm", "-journal")):
                    continue
                yield source.relative_to(state)

    def _backup(self, destination, cancel=None):
        destination = Path(destination)
        _io_path(destination).mkdir()
        for relative in self._backup_files(cancel):
            source = self.state / relative
            target = destination / relative
            target_io = _io_path(target)
            target_io.parent.mkdir(parents=True, exist_ok=True)
            with _io_path(source).open("rb") as material:
                sqlite = material.read(16) == b"SQLite format 3\0"
            if sqlite:
                _backup_database(source, target)
            else:
                shutil.copy2(_io_path(source), target_io)

    def stage(self, source, information, assets, current, running=None, *, cancel=None, progress=lambda *_: None):
        name = information["version"]
        if version(name) <= version(current):
            raise ValueError("Доступна текущая или более ранняя версия. Для отката выберите сохранённую.")
        self.root.mkdir(parents=True,exist_ok=True)
        _regular(self.root)
        self.versions.mkdir(exist_ok=True)
        _regular(self.versions)
        target = self.versions / name
        if target.exists():
            raise ValueError("Эта версия уже сохранена.")
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=_io_path(self.root)) as scratch:
            draft = Path(scratch)
            package = draft / "package.zip"
            if not self._copy_download(information, package, cancel):
                source.download(information, assets, package, cancel=cancel, progress=progress)
            _check_cancel(cancel)
            progress(None, None, 0)
            candidate = draft / "candidate"
            candidate.mkdir()
            with ZipFile(package) as archive:
                files = list(_members(archive))
                for member, parts in files:
                    _check_cancel(cancel)
                    path = candidate.joinpath(*parts)
                    if member.is_dir():
                        path.mkdir(parents=True,exist_ok=True)
                    else:
                        path.parent.mkdir(parents=True,exist_ok=True)
                        with archive.open(member) as original, path.open("xb") as copy:
                            shutil.copyfileobj(original,copy,1024**2)
            identity = candidate / "_internal" / "build-info.json"
            if (not identity.is_file() or identity.stat().st_size > 8192
                    or json.loads(identity.read_text(encoding="utf-8")).get("version") != name):
                raise UpdateAuthenticityError("Версия внутри пакета не совпадает с подписанным манифестом.")
            backup = self.root / "backups"
            backup.mkdir(exist_ok=True)
            _regular(backup)
            snapshot = draft / "snapshot"
            self._backup(snapshot, cancel)
            if running and not (self.versions / current).exists():
                baseline = draft / "baseline"
                baseline.mkdir()
                for path in (running, running.parent / "_internal"):
                    path = _io_path(path)
                    _regular(path)
                    if path.is_dir():
                        for item in path.rglob("*"):
                            _regular(item)
                        shutil.copytree(path, baseline / path.name)
                    else:
                        shutil.copy2(path, baseline / "PySufler.exe")
                baseline.rename(self.versions / current)
            _check_cancel(cancel)
            snapshot.rename(backup / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f"))
            candidate.rename(target)
        self._note("staged",name)
        self.cached(information).unlink(missing_ok=True)
        return target / "PySufler.exe"

    def select(self, release):
        version(release)
        if release not in self.installed():
            raise ValueError("Выбранная версия не сохранена.")
        target = self.versions / release / "PySufler.exe"
        _regular(target.parent)
        _regular(target)
        self._note("launch",release)
        return target

