"""Optional TinyASR/OpenAI speech endpoint. Python standard library and ffmpeg."""
import argparse
import ctypes as C
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

MODEL = "tinyasr-en-ru-uk"
LANGUAGES = {"ru", "en", "uk"}
RATE = 16000
MAX_BYTES = 64 * 1024 * 1024
MAX_SECONDS = 900


class Engine:
    def __init__(self, library, model, vad, threads):
        lib = C.CDLL(str(Path(library).resolve()))
        ptr, string, uint, size = C.c_void_p, C.c_char_p, C.c_uint32, C.c_size_t
        self.signals = C.POINTER(C.c_float)
        for name, result, args in (
            ("load_file", ptr, (string, string, string, size)),
            ("free", None, (ptr,)),
            ("set_threads", None, (ptr, uint)),
            ("file_new", ptr, (ptr, string, uint, string, size)),
            ("file_push", None, (ptr, self.signals, size)),
            ("file_next", string, (ptr,)),
            ("file_finish", None, (ptr,)),
            ("file_free", None, (ptr,)),
        ):
            call = getattr(lib, "tinyasr_" + name)
            call.argtypes, call.restype = args, result
            setattr(self, name, call)
        error = C.create_string_buffer(768)
        self.model = self.load_file(str(Path(model).resolve()).encode(),
                                    str(Path(vad).resolve()).encode(), error, len(error))
        if not self.model:
            raise RuntimeError("Unable to load TinyASR model and VAD")
        self.set_threads(self.model, threads)

    def decode(self, pcm, language):
        error = C.create_string_buffer(768)
        decoder = self.file_new(self.model, language.encode(), 4, error, len(error))
        if not decoder:
            raise RuntimeError("Unable to initialize TinyASR decoder")
        words = []
        try:
            for start in range(0, len(pcm), RATE * 4):
                block = pcm[start:start + RATE * 4]
                data = (C.c_float * (len(block) // 4)).from_buffer_copy(block)
                self.file_push(decoder, data, len(data))
                while (value := self.file_next(decoder)) is not None:
                    words.extend(json.loads(value))
            self.file_finish(decoder)
            while (value := self.file_next(decoder)) is not None:
                words.extend(json.loads(value))
            return words
        finally:
            self.file_free(decoder)


def response_payload(words, language, duration, verbose):
    text = ""
    segments = []
    part = []
    for row in words:
        begin, end = row["start"], row["end"]
        if not 0 <= begin <= end <= duration + .001:
            continue
        word = {"word": row["text"], "start": begin, "end": min(end, duration)}
        joined = bool(row.get("join"))
        text += ("" if not text or joined else " ") + word["word"]
        if part and (begin - part[-1]["end"] > .8 or begin - part[0]["start"] >= 12):
            segments.append(part)
            part = []
        part.append({**word, "join": joined})
    if part:
        segments.append(part)
    if not verbose:
        return {"text": text}
    result = []
    flat = []
    for part in segments:
        caption = ""
        for word in part:
            caption += ("" if not caption or word.pop("join") else " ") + word["word"] if caption else word["word"]
            word.pop("join", None)
        flat.extend(part)
        result.append({"id": len(result), "start": part[0]["start"], "end": max(w["end"] for w in part),
                       "text": caption, "words": part})
    return {"text": text, "language": language, "duration": duration, "segments": result, "words": flat}


class UploadLimit(ValueError):
    pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *_):
        pass

    def send_json(self, status, value, *, retry=False):
        data = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if retry:
            self.send_header("Retry-After", "2")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"ok": True, "loaded": True, "model": MODEL, "device": "cpu",
                                 "busy": self.server.slot.locked()})
        elif self.path == "/v1/models":
            self.send_json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        else:
            self.send_json(404, {"error": "Unknown route"})

    def _read_upload(self, *, retain):
        transfer = self.headers.get("Transfer-Encoding", "").strip().lower()
        length = self.headers.get("Content-Length")
        output = bytearray() if retain else None

        def read(size):
            while size:
                part = self.rfile.read(min(size, 64 * 1024))
                if not part:
                    raise ValueError("Incomplete upload")
                if retain:
                    output.extend(part)
                size -= len(part)

        if transfer:
            if transfer != "chunked" or length is not None:
                raise ValueError("Invalid transfer encoding")
            total = 0
            while True:
                line = self.rfile.readline(1025)
                if len(line) > 1024 or not line.endswith(b"\r\n"):
                    raise ValueError("Invalid chunk header")
                raw_size = line[:-2].split(b";", 1)[0]
                if not raw_size or any(c not in b"0123456789abcdefABCDEF" for c in raw_size):
                    raise ValueError("Invalid chunk size")
                size = int(raw_size, 16)
                if not size:
                    # The connection closes after the response. Trailers are unused.
                    break
                total += size
                if total > MAX_BYTES:
                    raise UploadLimit()
                read(size)
                if self.rfile.read(2) != b"\r\n":
                    raise ValueError("Invalid chunk terminator")
        else:
            size = int(length or "0")
            if not 0 < size <= MAX_BYTES:
                raise UploadLimit()
            read(size)
        return output

    def do_POST(self):
        if self.path != "/v1/audio/transcriptions":
            return self.send_json(404, {"error": "Unknown route"})
        if not self.server.slot.acquire(blocking=False):
            # Drain a bounded body so the OS does not reset a busy client's socket.
            try:
                self._read_upload(retain=False)
                return self.send_json(503, {"error": "TinyASR busy"}, retry=True)
            except UploadLimit:
                return self.send_json(413, {"error": "Upload limit: 64 MiB"})
            except (ValueError, OSError):
                return
        started = time.monotonic()
        try:
            try:
                status, result = self.transcribe()
            except UploadLimit:
                status, result = 413, {"error": "Upload limit: 64 MiB"}
            except (ValueError, KeyError, TimeoutError, subprocess.SubprocessError):
                status, result = 400, {"error": "Invalid audio or request fields"}
            except Exception:
                status, result = 500, {"error": "TinyASR inference failed"}
            print(f"transcriptions status={status} seconds={time.monotonic()-started:.3f}",
                  file=sys.stderr, flush=True)
            self.send_json(status, result)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.server.slot.release()

    def transcribe(self):
        kind = self.headers["Content-Type"]
        if not kind or self.headers.get_content_type() != "multipart/form-data":
            return 415, {"error": "Multipart upload required"}
        body = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + kind.encode("ascii") + b"\r\n\r\n" + self._read_upload(retain=True))
        fields = {}
        for item in body.iter_parts():
            name = item.get_param("name", header="content-disposition")
            if name in ("file", "model", "language", "response_format"):
                if name in fields:
                    raise ValueError("Duplicate field")
                value = item.get_payload(decode=True)
                fields[name] = value if name == "file" else value.decode("utf-8").strip()
        language = fields.get("language") or self.server.language
        if language not in LANGUAGES or fields.get("model", MODEL) != MODEL:
            return 400, {"error": "Supported languages: ru, en, uk. Check model ID."}
        fmt = fields.get("response_format", "json")
        if fmt not in ("json", "verbose_json"):
            return 400, {"error": "Supported response formats: json and verbose_json"}
        pcm = subprocess.run(
            [self.server.ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
             "-threads", "1", "-i", "pipe:0", "-map", "0:a:0", "-t", str(MAX_SECONDS + 1),
             "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
            input=fields["file"], capture_output=True, timeout=100, check=True).stdout
        duration = len(pcm) / (RATE * 4)
        if duration > MAX_SECONDS:
            return 413, {"error": "Duration limit: 15 minutes"}
        return 200, response_payload(self.server.engine.decode(pcm, language), language, duration,
                                     fmt == "verbose_json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--vad", required=True)
    parser.add_argument("--port", type=int, default=8018)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--language", choices=sorted(LANGUAGES), default="ru")
    parser.add_argument("--threads", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.slot = threading.Lock()
        server.ffmpeg, server.language = args.ffmpeg, args.language
        server.engine = Engine(args.library, args.model, args.vad, args.threads)
        server.serve_forever()


if __name__ == "__main__":
    main()
