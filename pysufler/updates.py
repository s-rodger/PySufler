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
from .app_info import PROFILE_SCHEMA, STABLE_NAMESPACE, appdata_namespace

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


def _read_database(path):
    if os.name == "nt":
        # Preserve the extended Windows path in the URI, including the '?'
        # marker. SQLite also needs it for database sidecars.
        source_uri = "file://" + quote(_io_path(path).as_posix(), safe="/:")
        source_uri += "?mode=ro&vfs=win32-longpath"
    else:
        source_uri = path.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(source_uri, uri=True)


def _backup_database(source, target):
    from contextlib import closing

    with closing(_read_database(source)) as db:
        with closing(sqlite3.connect(_io_path(target))) as copy:
            db.backup(copy, pages=128)
            if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Не удалось проверить резервную копию SQLite.")


def _fingerprint(root):
    """Track only managed trees. Added files or changed content inhibit removal."""
    digest = hashlib.sha256()
    _regular(_io_path(root))
    for path in sorted(_io_path(root).rglob("*")):
        _regular(path)
        if path.is_file():
            digest.update(path.relative_to(_io_path(root)).as_posix().encode("utf-8") + b"\0")
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


class UpdateStore:
    def __init__(self, root, state):
        self.root, self.state = Path(root),Path(state)
        self.versions = self.root / "versions"
        self.path = self.root / "history.json"
        self.lifecycle = self.root / "managed.json"

    def _managed(self):
        if not self.lifecycle.exists():
            return {"schema": PROFILE_SCHEMA, "versions": {}, "backups": {}}
        _regular(_io_path(self.root))
        _regular(_io_path(self.lifecycle))
        with _io_path(self.lifecycle).open(encoding="utf-8") as file:
            data = json.load(file)
        if (type(data.get("schema")) is not int or
                not all(isinstance(data.get(key), dict) for key in ("versions", "backups"))):
            raise ValueError("Не удалось проверить состояние обновлений.")
        return data

    def profile_compatible(self, schema):
        try:
            return self._managed()["schema"] == schema
        except (OSError, ValueError, AttributeError):
            return False

    def runtime_compatible(self, release, schema):
        try:
            if appdata_namespace(release) != STABLE_NAMESPACE or not self.profile_compatible(schema):
                return False
            directory = self.versions / release
            for path in (self.root, self.versions, directory, directory / "_internal", directory / "PySufler.exe"):
                _regular(_io_path(path))
            identity = _io_path(directory / "_internal/build-info.json")
            _regular(identity)
            if identity.stat().st_size > 8192:
                return False
            with identity.open(encoding="utf-8") as stream:
                data = json.load(stream)
            return data.get("version") == release and data.get("profile_schema", 1 if release == "3.1.0" else None) == schema
        except (OSError, ValueError, AttributeError):
            return False

    def active_runtime(self, release, running, schema):
        active = self._managed().get("active")
        if not isinstance(active, str) or active == release or not self.runtime_compatible(active, schema):
            return None
        target = self.versions / active / "PySufler.exe"
        return target if target.resolve() != running.resolve() else None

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
        shared = appdata_namespace(current) == STABLE_NAMESPACE
        managed = self._managed() if shared else None
        if shared and (managed["schema"] != PROFILE_SCHEMA or appdata_namespace(name) != STABLE_NAMESPACE):
            raise ValueError("Обновление несовместимо с рабочим профилем.")
        if target.exists():
            raise ValueError("Эта версия уже сохранена.")
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=_io_path(self.root)) as scratch:
            draft = Path(scratch)
            if shared:
                (draft / ".managed-stage").touch()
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
            build = json.loads(identity.read_text(encoding="utf-8")) if identity.is_file() and identity.stat().st_size <= 8192 else {}
            if build.get("version") != name:
                raise UpdateAuthenticityError("Версия внутри пакета не совпадает с подписанным манифестом.")
            if shared and build.get("profile_schema") != PROFILE_SCHEMA:
                raise UpdateAuthenticityError("У пакета несовместимая схема рабочего профиля.")
            backup = self.root / "backups"
            backup.mkdir(exist_ok=True)
            _regular(backup)
            snapshot = draft / "snapshot"
            self._backup(snapshot, cancel)
            baseline_hash = None
            saved_runtime = self.versions / current
            if shared and running and running.resolve() == (saved_runtime / "PySufler.exe").resolve():
                if current not in managed["versions"] and any(
                    row.get("action") == "staged" and row.get("version") == current for row in self.history()
                ):
                    managed["versions"][current] = _fingerprint(saved_runtime)
            if running and not saved_runtime.exists():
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
                if shared:
                    baseline_hash = _fingerprint(baseline)
                baseline.rename(saved_runtime)
            _check_cancel(cancel)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            if shared:
                managed["versions"][name] = _fingerprint(candidate)
                if baseline_hash:
                    managed["versions"][current] = baseline_hash
                managed["backups"][stamp] = _fingerprint(snapshot)
                managed["pending"] = {"current": name, "previous": current, "backup": stamp}
            snapshot.rename(backup / stamp)
            candidate.rename(target)
            if shared:
                atomic_json(self.lifecycle, managed)
        self._note("staged",name)
        self.cached(information).unlink(missing_ok=True)
        return target / "PySufler.exe"

    def confirm(self, release, running, schema):
        """Only a ready executable from the store may rotate its verified copies."""
        managed = self._managed()
        pending = managed.get("pending", {})
        target = self.versions / release / "PySufler.exe"
        if (not pending or pending.get("current") != release or running.resolve() != target.resolve()
                or not self.runtime_compatible(release, schema)):
            return
        previous, stamp = pending["previous"], pending["backup"]
        if not self.runtime_compatible(previous, schema):
            return
        snapshot = self.root / "backups" / stamp
        if (not re.fullmatch(r"\d{8}-\d{6}-\d{6}", stamp) or
                _fingerprint(snapshot) != managed["backups"].get(stamp)):
            return
        # A missing original file can signal a failed migration, except transient SQLite sidecars.
        if not self._live_verified(snapshot):
            return
        for directory, records, keep, pattern in (
            (self.versions, managed["versions"], {release, previous}, _VERSION),
            (snapshot.parent, managed["backups"], {stamp}, re.compile(r"\d{8}-\d{6}-\d{6}")),
        ):
            for name in set(records) - keep:
                if not pattern.fullmatch(name):
                    continue
                path = directory / name
                try:
                    _regular(_io_path(directory))
                    if not path.exists():
                        del records[name]
                    elif (_fingerprint(path) == records[name] and
                          (directory == self.versions or self._snapshot_redundant(path, snapshot))):
                        shutil.rmtree(_io_path(path))
                        del records[name]
                except (OSError, ValueError):
                    continue
        managed.update(active=release, previous=previous)
        managed.pop("pending", None)
        atomic_json(self.lifecycle, managed)
        self._clear_finished_cache()

    def _live_verified(self, snapshot):
        from contextlib import closing

        for saved in _io_path(snapshot).rglob("*"):
            if not saved.is_file():
                continue
            current = _io_path(self.state / saved.relative_to(_io_path(snapshot)))
            if not current.is_file():
                return False
            _regular(current)
            with saved.open("rb") as stream:
                if stream.read(16) == b"SQLite format 3\0":
                    with closing(_read_database(current)) as db:
                        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                            return False
        return True

    def _clear_finished_cache(self):
        for path in _io_path(self.root).glob(".staging-*"):
            try:
                marker = path / ".managed-stage"
                if not marker.is_file() or marker.stat().st_size != 0:
                    continue
                _regular(path)
                for member in path.rglob("*"):
                    _regular(member)
                shutil.rmtree(path)
            except (OSError, ValueError):
                continue
        folder = _io_path(self.root / "downloads")
        if folder.is_dir():
            _regular(folder)
            for path in folder.glob("*.zip"):
                if not re.fullmatch(r"[a-f0-9]{64}", path.stem):
                    continue
                try:
                    _regular(path)
                    with path.open("rb") as stream:
                        matches = hashlib.file_digest(stream, "sha256").hexdigest() == path.stem
                    if matches:
                        path.unlink()
                except (OSError, ValueError):
                    continue

    @staticmethod
    def _snapshot_redundant(older, latest):
        # Old WAVs, exports and other extra files can contain the only surviving copy.
        def protected(value):
            if isinstance(value, dict):
                for key, entry in value.items():
                    if (key.endswith("_dpapi") or key in {"credential", "protected"}) and isinstance(entry, str) and entry:
                        yield entry
                    elif isinstance(entry, (dict, list)):
                        yield from protected(entry)
            elif isinstance(value, list):
                for entry in value:
                    yield from protected(entry)

        for path in _io_path(older).rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(_io_path(older))
            replacement = _io_path(latest / relative)
            if not replacement.is_file():
                return False
            _regular(replacement)
            with path.open("rb") as source, replacement.open("rb") as target:
                if relative.as_posix() in {"profiles.json", "config.json", "ui.json", "stt_profiles.json", "tts_profiles.json"}:
                    if not set(protected(json.load(source))).issubset(protected(json.load(target))):
                        return False
                    continue
                if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(target, "sha256").digest():
                    return False
        return True

    def select(self, release):
        version(release)
        if release not in self.installed():
            raise ValueError("Выбранная версия не сохранена.")
        target = self.versions / release / "PySufler.exe"
        _regular(target.parent)
        _regular(target)
        self._note("launch",release)
        return target

    def activate_rollback(self, release):
        managed = self._managed()
        if self.runtime_compatible(release, managed["schema"]):
            managed["active"] = release
            atomic_json(self.lifecycle, managed)

