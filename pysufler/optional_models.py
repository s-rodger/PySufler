"""Opt-in verified download of a public Sherpa segmentation model."""
import hashlib
import os
from pathlib import Path
import tarfile
import tempfile
from urllib.parse import urlsplit

import requests

NAME = "sherpa-onnx-pyannote-segmentation-3-0"
SOURCE = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/{NAME}.tar.bz2"
SIZE = 6_958_444
ARCHIVE_SHA256 = "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
MODEL_SHA256 = "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"


def _ordinary(path):
    return not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()


def download_segmentation(base, token, progress):
    parent = Path(base) / "components"
    target = parent / NAME
    if not (_ordinary(parent) and _ordinary(target)):
        raise RuntimeError("Выберите обычную папку компонентов.")
    if target.exists():
        file = target / "model.onnx"
        if _ordinary(file) and file.is_file() and file.stat().st_nlink == 1:
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == MODEL_SHA256:
                    return file
        raise RuntimeError("В папке уже есть другая версия модели. Выберите её вручную или перенесите папку.")
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as scratch, requests.Session() as session:
        cache = Path(scratch)
        archive = cache / "download"
        model = cache / NAME
        model.mkdir()
        url = SOURCE
        session.trust_env = False
        for _ in range(4):
            token.check()
            routed = urlsplit(url)
            if routed.scheme != "https" or routed.hostname not in ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
                raise RuntimeError("Источник модели перенаправил запрос на неожиданный адрес.")
            with session.get(url, allow_redirects=False, stream=True, timeout=(6, 8)) as response:
                if response.is_redirect:
                    url = response.headers["Location"]
                    continue
                if response.status_code != 200:
                    raise RuntimeError(f"Не удалось получить модель. HTTP {response.status_code}.")
                digest = hashlib.sha256()
                size = 0
                with archive.open("xb") as out:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        token.check()
                        size += len(chunk)
                        if size > SIZE:
                            raise RuntimeError("Размер загрузки отличается от каталога.")
                        out.write(chunk)
                        digest.update(chunk)
                        progress(f"Загрузка модели · {size * 100 // SIZE}%")
                if size != SIZE or digest.hexdigest() != ARCHIVE_SHA256:
                    raise RuntimeError("Контрольная сумма архива модели не совпала.")
                break
        else:
            raise RuntimeError("Слишком много перенаправлений при загрузке модели.")
        with tarfile.open(archive, "r:bz2") as tar:
            for name, ceiling in (("model.onnx", 6_000_000), ("LICENSE", 65_536)):
                entry = tar.getmember(f"{NAME}/{name}")
                if not entry.isfile() or not 1 <= entry.size <= ceiling:
                    raise RuntimeError("Неожиданный файл в архиве модели.")
                with tar.extractfile(entry) as incoming:
                    (model / name).write_bytes(incoming.read(ceiling+1))
        token.check()
        with (model / "model.onnx").open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != MODEL_SHA256:
                raise RuntimeError("Контрольная сумма файла ONNX не совпала.")
        os.rename(model, target)
    return target / "model.onnx"
