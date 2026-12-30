"""Pinned TinyASR model catalog and transactional installation."""
import asyncio
from dataclasses import dataclass
import hashlib
import os
from urllib.parse import urljoin, urlsplit

import httpx

import config_manager as config
from .streaming import GenerationCancelled

ABI = 10
REVISION = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
MODEL_ID = "tinyasr-en-ru-uk"
URL = f"https://huggingface.co/TelegramMessenger/TinyASR/resolve/{REVISION}/models/"
LICENSE_URL = f"https://huggingface.co/TelegramMessenger/TinyASR/blob/{REVISION}/LICENSE"
HOSTS = {"huggingface.co", "cdn-lfs.huggingface.co", "cdn-lfs-us-1.hf.co", "cas-bridge.xethub.hf.co",
         "us.aws.cdn.hf.co"}


@dataclass(frozen=True)
class Model:
    id: str
    languages: tuple
    size: int
    sha256: str

    @property
    def filename(self):
        return self.id.removeprefix("tinyasr-") + ".tzf.gz"

    @property
    def bundled(self):
        return self.id == MODEL_ID


CATALOG = {m.id: m for m in (
    Model(MODEL_ID, ("ru", "en", "uk"), 33400935,
          "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    Model("tinyasr-en-es-it-pt", ("en", "es", "it", "pt"), 32201841,
          "7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20"),
    Model("tinyasr-fr-de", ("fr", "de"), 32274593,
          "bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226"),
)}


def model_for(identifier):
    if not isinstance(identifier, str) or identifier not in CATALOG:
        raise ValueError("Модель TinyASR отсутствует в каталоге этой версии.")
    return CATALOG[identifier]


def _reparse(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def model_path(model, *, pending=False):
    root = config.DATA_DIR / "tinyasr-models"
    for folder in (config.DATA_DIR, root):
        if (folder.exists() or folder.is_symlink()) and _reparse(folder):
            raise RuntimeError("Каталог моделей не может быть ссылкой.")
    return root / (model.filename + ".part" if pending else model.filename)


def installed(model):
    if model.bundled:
        from .tinyasr_worker import directory
        path = directory() / model.filename
    else:
        path = model_path(model)
    return path.is_file() and not _reparse(path) and path.stat().st_size == model.size


def public_catalog():
    rows = []
    for model in CATALOG.values():
        try:
            ready = installed(model)
        except (OSError, RuntimeError):
            ready = False
        rows.append({"id": model.id, "languages": model.languages, "size": model.size,
                     "installed": ready, "bundled": model.bundled, "revision": REVISION,
                     "abi": ABI, "license": "Apache 2.0", "licenseUrl": LICENSE_URL})
    return rows


async def _download(model, stream, token, progress):
    token.bind(asyncio.get_running_loop(), asyncio.current_task())
    digest, length = hashlib.sha256(), 0
    url = URL + model.filename
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(30, connect=8)) as client:
            for _ in range(5):
                token.check()
                address = urlsplit(url)
                if (address.scheme != "https" or address.hostname not in HOSTS or address.port not in (443, None)
                        or address.username is not None or address.password is not None):
                    raise RuntimeError("Ссылка загрузки TinyASR вышла за пределы разрешённых серверов.")
                async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    response.raise_for_status()
                    async for block in response.aiter_raw(256 * 1024):
                        token.check()
                        length += len(block)
                        if length > model.size:
                            raise RuntimeError("Размер файла TinyASR превышает указанный в каталоге.")
                        stream.write(block)
                        digest.update(block)
                        if length == model.size or length % (1024 * 1024) == 0:
                            progress(length)
                    if length != model.size or digest.hexdigest() != model.sha256:
                        raise RuntimeError("SHA256 или размер модели TinyASR не совпадает с каталогом.")
                    return
        raise RuntimeError("Слишком много перенаправлений при загрузке TinyASR.")
    except asyncio.CancelledError:
        raise GenerationCancelled() from None
    finally:
        token.unbind()


def install(identifier, token, progress, verify):
    model = model_for(identifier)
    if model.bundled:
        raise ValueError("Встроенный комплект входит в дистрибутив.")
    target, pending = model_path(model), model_path(model, pending=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if installed(model):
        raise ValueError("Комплект уже установлен.")
    # A previous interrupted transfer can only leave this known partial name.
    pending.unlink(missing_ok=True)
    try:
        with pending.open("xb") as stream:
            asyncio.run(_download(model, stream, token, progress))
            stream.flush()
            os.fsync(stream.fileno())
        token.check()
        verify(model.id, token)
        token.check()
        pending.replace(target)
    except httpx.HTTPError as exc:
        raise RuntimeError("Не удалось скачать модель с Hugging Face. Повторите загрузку.") from exc
    finally:
        pending.unlink(missing_ok=True)


def remove(identifier):
    model = model_for(identifier)
    if model.bundled:
        raise ValueError("Встроенный комплект нельзя удалить.")
    model_path(model).unlink(missing_ok=True)
