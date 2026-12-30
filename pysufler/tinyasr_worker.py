"""Private stdio worker for the pinned TinyASR C API."""
import ctypes
import gzip
import hashlib
import json
import os
import struct
import sys

from .app_info import ROOT
from .tinyasr_models import ABI, MODEL_ID, model_for, model_path, installed

LANGUAGES = model_for(MODEL_ID).languages
ASSETS = {
    "en-ru-uk.tzf.gz": (model_for(MODEL_ID).sha256, 64 * 1024**2),
    "silero_vad.onnx.gz": ("4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13", 8 * 1024**2),
}
MAX_SAMPLES = 16000
MAX_MESSAGE = 1024**2


def directory():
    return ROOT / ("tinyasr" if getattr(sys, "frozen", False) else "dist/native-tinyasr")


def available(identifier=MODEL_ID):
    return sys.platform == "win32" and all(
        (directory() / name).is_file() for name in ("tinyasr.dll", "silero_vad.onnx.gz")
    ) and installed(model_for(identifier))


def read_message(stream):
    header = stream.read(4)
    if not header:
        return None
    size, = struct.unpack("<I", header)
    if not 0 < size <= MAX_MESSAGE:
        raise ValueError("Invalid worker frame")
    data = stream.read(size)
    if len(data) != size:
        raise EOFError
    return json.loads(data)


def write_message(stream, value, pcm=b""):
    data = json.dumps(value, ensure_ascii=False).encode("utf-8")
    if not 0 < len(data) <= MAX_MESSAGE:
        raise ValueError("Invalid worker frame")
    stream.write(struct.pack("<I", len(data)) + data + pcm)
    stream.flush()


def _asset(path, fingerprint, limit):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != fingerprint:
            raise RuntimeError("Нарушена целостность комплекта TinyASR.")
        stream.seek(0)
        with gzip.GzipFile(fileobj=stream) as packed:
            data = packed.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("Вес модели TinyASR превышает допустимый размер.")
    return data


class Engine:
    def __init__(self, identifier=MODEL_ID, *, pending=False):
        self.spec = model_for(identifier)
        if not pending and not available(identifier):
            raise RuntimeError("Выбранный комплект TinyASR отсутствует. Проверьте менеджер моделей.")
        self.api = ctypes.CDLL(str(directory() / "tinyasr.dll"), winmode=0x1100)
        ptr, gain = ctypes.c_void_p, ctypes.c_float
        text, size, number = ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32
        signatures = {
            "version": (number, []),
            "load": (ptr, [text, size, text, size, ptr, size]),
            "free": (None, [ptr]),
            "set_threads": (None, [ptr, number]),
            "file_new": (ptr, [ptr, text, number, ptr, size]),
            "file_set_context": (None, [ptr, text, text, text, gain]),
            "file_push": (None, [ptr, ptr, size]),
            "file_next": (text, [ptr]),
            "file_finish": (None, [ptr]),
            "file_free": (None, [ptr]),
            "session_new": (ptr, [ptr, text, ptr, number, ctypes.c_int, ptr, size]),
            "session_set_context": (None, [ptr, text, text, text, gain]),
            "session_push": (text, [ptr, ptr, size]),
            "session_finish": (text, [ptr]),
            "session_free": (None, [ptr]),
        }
        for name, (returns, args) in signatures.items():
            func = getattr(self.api, "tinyasr_" + name)
            func.restype, func.argtypes = returns, args
            setattr(self, name, func)
        if self.version() != ABI:
            raise RuntimeError("Версия C API TinyASR не совпадает с версией приложения.")
        err = ctypes.create_string_buffer(768)
        asset = directory() / self.spec.filename if self.spec.bundled else model_path(self.spec, pending=pending)
        model = _asset(asset, self.spec.sha256, 64 * 1024**2)
        vad = _asset(directory() / "silero_vad.onnx.gz", *ASSETS["silero_vad.onnx.gz"])
        self.model = self.load(model, len(model), vad, len(vad), err, len(err))
        if not self.model:
            raise RuntimeError("Не удалось загрузить встроенные веса TinyASR.")
        self.handle = None
        self.live = False
        self.threads = 1

    def begin(self, params):
        self.end()
        language = params["language"]
        threads = params["threads"]
        if language not in self.spec.languages or type(threads) is not int or not 1 <= threads <= 8:
            raise ValueError("Некорректный язык или число потоков TinyASR.")
        if self.threads != threads:
            self.set_threads(self.model, threads)
            self.threads = threads
        err = ctypes.create_string_buffer(768)
        self.live = params.get("live") is True
        options = [None, 4, 0] if self.live else [4]
        create = self.session_new if self.live else self.file_new
        self.handle = create(self.model, language.encode(), *options, err, len(err))
        if not self.handle:
            raise RuntimeError("Не удалось открыть сессию TinyASR.")
        context = params.get("context", "")[:4000].encode("utf-8")
        if context:
            configure = self.session_set_context if self.live else self.file_set_context
            configure(self.handle, None, None, context, 0)

    def push(self, pcm):
        if not self.handle:
            raise RuntimeError("Нет сессии TinyASR.")
        integers = memoryview(pcm).cast("h")
        samples = (ctypes.c_float * len(integers))(*(value / 32768 for value in integers))
        if self.live:
            return json.loads(self.session_push(self.handle, samples, len(samples)) or b"[]")
        self.file_push(self.handle, samples, len(samples))
        return self.drain()

    def drain(self):
        words = []
        while raw := self.file_next(self.handle):
            words.extend(json.loads(raw))
        return words

    def finish(self):
        if not self.handle:
            return []
        try:
            if self.live:
                return json.loads(self.session_finish(self.handle) or b"[]")
            self.file_finish(self.handle)
            return self.drain()
        finally:
            self.end()

    def end(self):
        if self.handle:
            release = self.session_free if self.live else self.file_free
            release(self.handle)
            self.handle = None

    def close(self):
        self.end()
        self.free(self.model)


def _stdio(number, mode):
    stream = sys.stdin if number == -10 else sys.stdout
    if stream is not None:
        return stream.buffer
    # PyInstaller's Windows GUI bootloader has no console streams. The
    # parent's anonymous pipes are still inherited as Windows standard handles.
    import msvcrt

    get_handle = ctypes.WinDLL("kernel32").GetStdHandle
    get_handle.argtypes, get_handle.restype = [ctypes.c_uint32], ctypes.c_void_p
    descriptor = msvcrt.open_osfhandle(get_handle(number), os.O_BINARY)
    return os.fdopen(descriptor, mode)


def main():
    engine = None
    try:
        with _stdio(-10, "rb") as incoming, _stdio(-11, "wb") as outgoing:
            while (request := read_message(incoming)) is not None:
                try:
                    action = request["action"]
                    result = None
                    if action == "begin":
                        identifier = request.get("model", MODEL_ID)
                        if engine is None or engine.spec.id != identifier:
                            if engine is not None:
                                engine.close()
                                engine = None
                            engine = Engine(identifier)
                        engine.begin(request)
                    elif action == "verify_model":
                        spec = model_for(request["model"])
                        with_model = Engine(spec.id, pending=True)
                        try:
                            for language in spec.languages:
                                with_model.begin({"language": language, "threads": 1})
                        finally:
                            with_model.close()
                    elif action == "push":
                        count = request["samples"]
                        if engine is None or type(count) is not int or not 1 <= count <= MAX_SAMPLES:
                            return 2
                        raw = incoming.read(2 * count)
                        if len(raw) != 2 * count:
                            return 2
                        result = engine.push(raw)
                    elif action == "finish" and engine:
                        result = engine.finish()
                    elif action == "end" and engine:
                        engine.end()
                    else:
                        return 2
                    write_message(outgoing, {"result": result})
                except (RuntimeError, ValueError, OSError) as exc:
                    message = str(exc) if type(exc) is RuntimeError else "Встроенный TinyASR не смог обработать запрос."
                    write_message(outgoing, {"error": message})
    except (OSError, EOFError, ValueError):
        return 2
    finally:
        if engine is not None:
            engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
