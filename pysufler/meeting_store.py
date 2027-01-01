"""Profile-local meeting files. No service is contacted by the recorder."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import struct
import tempfile
import threading
import time
import uuid
import wave

from .audio import SAMPLE_RATE as RATE

SOURCES = ("mic", "sys", "file")
ID = re.compile(r"[0-9a-f]{32}")
TRACK = re.compile(r"(mic|sys|file)\.(wav|flac)")


def atomic_json(path, data):
    # Keep the temporary name no longer than meeting.json on legacy Windows paths.
    out = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="", suffix=".tmp",
                                      dir=path.parent, delete=False)
    tmp = Path(out.name)
    try:
        with out:
            json.dump(data, out, ensure_ascii=False, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path, default=None):
    if not path.exists():
        return default
    if path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Invalid metadata")
    return json.loads(path.read_text(encoding="utf-8"))


def clock_text(value, decimal=False):
    millis = max(0, round(value * 1000))
    seconds, ms = divmod(millis, 1000)
    minutes, s = divmod(seconds, 60)
    h, m = divmod(minutes, 60)
    return f"{h:02}:{m:02}:{s:02}" + (f".{ms:03}" if decimal else "")


def partition(settings):
    scope = settings.get("connection_scope", "personal")
    profile = settings.get("active_profile_id")
    if not profile or scope not in ("personal", "work"):
        raise RuntimeError("Выберите профиль для библиотеки встреч.")
    return scope + "-" + hashlib.sha256(profile.encode()).hexdigest()[:24]


@contextmanager
def lock_record(path):
    # The OS releases this lock after an abrupt exit, unlike a PID file.
    path = path / ".lock"
    if path.is_symlink():
        raise ValueError("Invalid lock")
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Встреча уже открыта для записи или обработки.") from exc
        yield


def wav_header(frames):
    size = int(frames) * 2
    if size > 0xffffffff - 36:
        raise RuntimeError("Достигнут предел размера WAV. Начните вторую запись.")
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size + 36, b"WAVE", b"fmt ", 16,
                       1, 1, RATE, RATE * 2, 2, 16, b"data", size)


def fix_track(path):
    if path.is_symlink() or not TRACK.fullmatch(path.name):
        raise ValueError("Invalid track")
    with path.open("r+b") as f:
        header = f.read(44)
        if header[8:40] != wav_header(0)[8:40] or header[:4] != b"RIFF":
            raise ValueError("Invalid PCM")
        frames = (f.seek(0, 2) - 44) // 2
        f.seek(0)
        f.write(wav_header(frames))
        return frames


class Library:
    """A selected parent directory always gets a separate per-profile subtree."""
    def __init__(self, base, settings):
        self.base = Path(base)
        self.key = partition(settings)
        self.config = self.base / "meeting_folders.json"
        locations = read_json(self.config, {})
        self.parent = Path(locations.get(self.key) or self.base)
        self.root = self.parent / "PySufler-Meetings" / self.key

    def choose(self, parent):
        parent = Path(parent).resolve(strict=True)
        if not parent.is_dir() or str(parent).startswith(("\\\\", "//")):
            raise RuntimeError("Выберите локальный каталог на этом компьютере.")
        values = read_json(self.config, {})
        values[self.key] = str(parent)
        self.base.mkdir(exist_ok=True, parents=True)
        atomic_json(self.config, values)

    def path(self, key):
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("Invalid meeting ID")
        directory = self.root / key
        for p in (self.root.parent, self.root, directory):
            if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
                raise RuntimeError("Каталог встречи не должен быть ссылкой.")
        return directory

    def create(self, title, sources, fmt="wav", importing=False, *, key=None, calendar=None):
        if not sources or not set(sources) <= set(SOURCES) or fmt not in ("wav", "flac"):
            raise ValueError("Invalid sources")
        now = datetime.now().astimezone()
        meta = dict(id=key or uuid.uuid4().hex, owner=self.key, date=now.isoformat(timespec="seconds"),
                    title=str(title).strip()[:180] or now.strftime("Встреча %d.%m.%Y %H:%M"),
                    status="importing" if importing else "recording",
                    duration=0, format=fmt, tracks={s: s + ".wav" for s in sorted(sources)},
                    participants=[], segments=[], minutes=None, diarized=False, warnings=[])
        if calendar:
            meta["calendar"] = calendar
        self.path(meta["id"]).mkdir(parents=True, exist_ok=False)
        self.save(meta)
        return meta

    def read(self, key):
        meta = read_json(self.path(key) / "meeting.json")
        if not isinstance(meta, dict) or meta.get("owner") != self.key or meta.get("id") != key:
            raise RuntimeError("Встреча недоступна для текущего профиля.")
        if (not isinstance(meta.get("tracks"), dict) or not meta["tracks"]
                or not isinstance(meta.get("segments"), list)
                or not isinstance(meta.get("participants"), list)
                or not isinstance(meta.get("date"), str) or not isinstance(meta.get("title"), str)
                or not all(isinstance(row, dict) and isinstance(row.get("text"), str)
                           and isinstance(row.get("speaker"), str) for row in meta["segments"])):
            raise RuntimeError("Метаданные встречи повреждены. Проверьте копию записи.")
        for source, name in meta["tracks"].items():
            if source not in SOURCES or not TRACK.fullmatch(name) or not name.startswith(source + "."):
                raise ValueError("Invalid track")
        return meta

    def save(self, meta):
        if meta["owner"] != self.key:
            raise ValueError("Invalid profile")
        atomic_json(self.path(meta["id"]) / "meeting.json", meta)

    def track(self, meta, source):
        if meta["owner"] != self.key or source not in meta["tracks"]:
            raise ValueError("Invalid track selection")
        name = meta["tracks"][source]
        if not TRACK.fullmatch(name):
            raise ValueError("Invalid track")
        path = self.path(meta["id"]) / name
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise RuntimeError("Аудиодорожка недоступна.")
        return path

    def search(self, query="", *, include_calendar=False):
        words = query.casefold().split()
        rows = []
        if not self.root.is_dir():
            return rows
        for folder in self.root.iterdir():
            if not ID.fullmatch(folder.name):
                continue
            try:
                meta = self.read(folder.name)
                if meta["status"] in ("failed", "deleted"):
                    continue
                title = meta["title"]
                if words:
                    date = datetime.fromisoformat(meta["date"]).strftime("%d.%m.%Y")
                    fields = [date, meta["date"], title, *meta["participants"],
                              *[r.get("speaker", "") + " " + r["text"] for r in meta["segments"]],
                              json.dumps(meta.get("minutes") or {}, ensure_ascii=False)]
                    haystack = " ".join(fields).casefold()
                    if not all(word in haystack for word in words):
                        continue
                rows.append({**{k: meta[k] for k in ("id", "title", "date", "status", "duration", "tracks", "participants")},
                             "transcribed": bool(meta["segments"]), "analyzed": bool(meta.get("minutes"))})
                if include_calendar:
                    calendar = meta.get("calendar") or {}
                    rows[-1]["calendar"] = {key: calendar.get(key, "") for key in ("title", "series")}
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError):
                continue
        return sorted(rows, key=lambda x: x["date"], reverse=True)

    def discard(self, key):
        """Remove from the active library without deleting source audio."""
        with lock_record(self.path(key)):
            meta = self.read(key)
            if meta["status"] not in ("ready", "recovered"):
                raise RuntimeError("Удалить можно только завершённую запись.")
            meta["status"] = "deleted"
            self.save(meta)

    def recover(self, key):
        with lock_record(self.path(key)):
            meta = self.read(key)
            if meta["status"] not in ("recording", "paused", "interrupted", "importing"):
                raise RuntimeError("Восстановление для этой записи не требуется.")
            lengths, tracks = [], {}
            for source, name in meta["tracks"].items():
                try:
                    samples = fix_track(self.track(meta, source))
                    if samples > 0:
                        lengths.append(samples)
                        tracks[source] = name
                except (RuntimeError, ValueError, OSError):
                    continue
            if not tracks:
                raise RuntimeError("Нет полных аудиоданных для восстановления. Файлы сохранены.")
            meta.update(status="recovered", duration=max(lengths) / RATE, tracks=tracks, format="wav",
                        warnings=["Восстановлено до последнего записанного блока. Проверьте конец дорожек."])
            self.save(meta)
            return meta


class Recorder:
    """Bounded callback queue. The writer aligns silent WASAPI intervals to MIC."""
    def __init__(self, library, title, sources, fmt, clock=time.monotonic, *, calendar=None):
        self.library, self.sources = library, set(sources)
        self.live_settings = None
        if not self.sources or not self.sources <= {"mic", "sys"}:
            raise RuntimeError("Выберите хотя бы один источник записи.")
        self.clock = clock
        self.meta = library.create(title, self.sources, fmt, calendar=calendar)
        self.elapsed = 0.0
        self.started = None
        self.problem = ""
        self._queue = queue.Queue(maxsize=512)
        self._closing = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._write, daemon=True, name="MeetingRecorder")
        self._thread.start()
        self._ready.wait()
        if self.problem:
            raise RuntimeError(self.problem)

    @property
    def seconds(self):
        start = self.started
        return self.elapsed + (max(0, self.clock() - start) if start is not None else 0)

    def resume(self):
        if self.problem or self._closing.is_set():
            raise RuntimeError("Завершите запись и восстановите доступные данные.")
        self.started = self.clock()

    def pause(self):
        if self.started is not None:
            self.elapsed = self.seconds
            self.started = None

    def accept(self, source, samples, end):
        if source not in self.sources or self.started is None or self.problem or end <= self.started:
            return
        # WASAPI commonly returns two channels. WAV time and offsets here
        # count mono frames, so average in float before packing signed PCM.
        if samples.ndim == 2 and samples.shape[1] > 1:
            samples = samples.mean(axis=1).astype("<i2")
        raw = samples.tobytes()
        # A buffered SYS block can start before attach or resume.
        allowed = int((end - self.started) * RATE)
        if allowed < 1:
            return
        target = round((self.elapsed + end - self.started) * RATE)
        try:
            self._queue.put_nowait((source, raw[-2 * allowed:], target))
        except queue.Full:
            self.problem = "Диск не успевает записывать аудио. Восстановите сохранённую часть."

    def finish(self):
        self.pause()
        self._closing.set()
        self._thread.join()
        if self.problem:
            raise RuntimeError(self.problem)
        return self.meta

    def copy_recent_audio(self, source, destination, seconds=35):
        """Copy the checkpointed WAV tail without locking or stopping its writer."""
        with wave.open(str(self.library.path(self.meta["id"]) / self.meta["tracks"][source]), "rb") as audio:
            length = min(audio.getnframes(), RATE * seconds)
            if length < RATE:
                raise RuntimeError("Дождитесь хотя бы секунды записи.")
            start = audio.getnframes() - length
            audio.setpos(start)
            pcm = audio.readframes(length)
        with wave.open(str(destination), "wb") as target:
            target.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            target.writeframes(pcm)
        return start / RATE, len(pcm) / (RATE * 2)

    def _write(self):
        streams = {}
        frames = {s: 0 for s in self.sources}
        def silence(source, target):
            while frames[source] < target:
                count = min(target - frames[source], RATE)
                streams[source].write(bytes(count * 2))
                frames[source] += count

        def checkpoint(final=False):
            for source, stream in streams.items():
                target = round(self.seconds * RATE)
                if final:
                    # Small scheduling jitter must not accumulate as track drift.
                    silence(source, target)
                    if frames[source] > target:
                        stream.truncate(44 + 2 * target)
                        frames[source] = target
                elif self._queue.empty():
                    silence(source, target - RATE)
                stream.seek(0)
                stream.write(wav_header(frames[source]))
                stream.seek(0, 2)
                stream.flush()
                if final:
                    os.fsync(stream.fileno())
        try:
            folder = self.library.path(self.meta["id"])
            with lock_record(folder):
                try:
                    for source in self.sources:
                        stream = (folder / self.meta["tracks"][source]).open("xb")
                        streams[source] = stream
                        stream.write(wav_header(0))
                        stream.flush()
                    self._ready.set()
                    last = time.monotonic()
                    while not self._closing.is_set() or not self._queue.empty():
                        try:
                            source, raw, target = self._queue.get(timeout=0.08)
                            start = target - len(raw) // 2
                            drift = start - frames[source]
                            if drift > RATE // 25:
                                silence(source, start)
                            elif drift < -RATE // 25:
                                raw = raw[-drift * 2:]
                            streams[source].write(raw)
                            frames[source] += len(raw) // 2
                        except queue.Empty:
                            pass
                        if time.monotonic() - last >= 1:
                            checkpoint()
                            last = time.monotonic()
                    checkpoint(True)
                    status = "interrupted" if self.problem else "ready"
                    # The device may fail to open before the clock ever starts.
                    self.meta.update(duration=self.elapsed, status=status if any(frames.values()) else "failed")
                    self.library.save(self.meta)
                finally:
                    for stream in streams.values():
                        stream.close()
        except (OSError, ValueError, RuntimeError, OverflowError):
            self.problem = "Запись прервана. Проверьте место на диске и восстановите встречу."
        finally:
            self._ready.set()
