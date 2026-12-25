"""Voice profiles, cancellable synthesis and one local playback queue."""

import asyncio
from collections import deque
from contextlib import closing
from dataclasses import asdict, dataclass
import io
import ipaddress
import json
from math import gcd
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import uuid
import wave

import httpx
import numpy as np
from scipy.signal import resample_poly

from .streaming import CancellationToken, GenerationCancelled
from .profiles import _atomic_json
from .voice_samples import assess_voice

ENGINES = ("windows", "piper", "silero", "kokoro", "xtts", "http")
MAX_AUDIO = 24 * 1024 * 1024
MAX_SAMPLE = 4 * 1024 * 1024
TEST_TEXT = "Проверка голоса. Помощник готов озвучить ответ."


@dataclass(frozen=True)
class SpeechProfile:
    id: str
    name: str = "Голос Windows"
    engine: str = "windows"
    url: str = ""
    model: str = ""
    voice: str = ""
    device: str = ""
    volume: int = 70
    speed: float = 1.0
    auto: bool = False
    virtual: bool = False
    pcm_stream: bool = False
    pcm_rate: int = 24000
    samples: tuple = ()


def voice_url(url, *, samples=False):
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment):
        raise ValueError("Укажите URL TTS без ключей и параметров.")
    if samples:
        try:
            local = ipaddress.ip_address(parts.hostname).is_loopback
        except ValueError:
            local = False
        if not local:
            raise ValueError("Образцы голоса доступны только локальному XTTS на 127.0.0.1 или ::1.")
    return url


def wav_audio(data):
    with wave.open(io.BytesIO(data), "rb") as audio:
        channels, rate = audio.getnchannels(), audio.getframerate()
        if audio.getsampwidth() != 2 or not 1 <= channels <= 8 or not 8000 <= rate <= 96000:
            raise ValueError("TTS должен возвращать PCM WAV 16 бит.")
        if audio.getnframes() * channels * 2 > MAX_AUDIO:
            raise ValueError("Аудио превышает лимит.")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
        if len(samples) < channels or len(samples) % channels:
            raise ValueError("TTS вернул пустое или неполное аудио.")
    return rate, samples.reshape(-1, channels)


class SpeechProfiles:
    def __init__(self, path):
        self.path = Path(path)
        self.voices = self.path.parent / "voice_samples"
        self.profiles = {"windows": SpeechProfile("windows")}
        self.active = "windows"
        self.load()

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for record in data["profiles"]:
                if not isinstance(record, dict):
                    continue
                try:
                    profile = self.validate(record)
                except (TypeError, ValueError):
                    continue
                self.profiles[profile.id] = profile
            if data.get("active") in self.profiles:
                self.active = data["active"]
        except (OSError, KeyError, TypeError, ValueError):
            pass

    @staticmethod
    def validate(record):
        profile = SpeechProfile(**{k: v for k, v in record.items() if k in SpeechProfile.__dataclass_fields__})
        if any(not isinstance(getattr(profile, key), str)
               for key in ("id", "name", "engine", "url", "model", "voice", "device")):
            raise ValueError("Недопустимый формат профиля TTS.")
        if type(profile.volume) is not int or type(profile.pcm_rate) is not int or type(profile.speed) not in (int, float):
            raise ValueError("Недопустимый числовой параметр TTS.")
        if profile.id != "windows" and uuid.UUID(profile.id).hex != profile.id:
            raise ValueError("Недопустимый профиль TTS.")
        if profile.engine not in ENGINES or not profile.name.strip():
            raise ValueError("Укажите название и движок TTS.")
        if profile.id == "windows" and profile.engine != "windows":
            raise ValueError("Создайте отдельный профиль для другого движка.")
        if any(type(getattr(profile, key)) is not bool for key in ("auto", "virtual", "pcm_stream")):
            raise ValueError("Недопустимый параметр TTS.")
        if profile.device and not profile.device.isdecimal():
            raise ValueError("Выберите устройство вывода из списка.")
        if profile.pcm_stream and profile.engine not in ("silero", "kokoro", "http"):
            raise ValueError("Этот движок использует ответ WAV.")
        if not 0 <= profile.volume <= 100 or not 0.6 <= profile.speed <= 1.8:
            raise ValueError("Проверьте громкость и скорость.")
        if (not 8000 <= profile.pcm_rate <= 96000 or not isinstance(profile.samples, (tuple, list))
                or len(profile.samples) > 5):
            raise ValueError("Проверьте частоту PCM и число образцов.")
        for sample in profile.samples:
            if not isinstance(sample, str) or uuid.UUID(sample).hex != sample:
                raise ValueError("Недопустимый образец.")
        if profile.samples and profile.engine != "xtts":
            raise ValueError("Удалите образцы перед сменой типа движка.")
        if profile.engine != "windows":
            voice_url(profile.url, samples=profile.engine == "xtts")
        return SpeechProfile(**{**asdict(profile), "samples": tuple(profile.samples)})

    def public(self):
        return {"active": self.active, "profiles": [
            {**asdict(p), "samples": len(p.samples)} for p in self.profiles.values()]}

    def _commit(self, profiles, active):
        _atomic_json(self.path, {"active": active, "profiles": [asdict(p) for p in profiles.values()]})
        self.profiles, self.active = profiles, active

    def save(self, data):
        identifier = data.get("id") or uuid.uuid4().hex
        before = self.profiles.get(identifier, SpeechProfile(identifier))
        profile = self.validate({**asdict(before), **data, "id": identifier, "samples": before.samples})
        self._commit({**self.profiles, identifier: profile}, identifier)

    def select(self, identifier):
        if identifier in self.profiles:
            self._commit(self.profiles, identifier)

    def _sample_profile(self, consent):
        profile = self.profiles[self.active]
        if consent is not True or profile.engine != "xtts":
            raise ValueError("Подтвердите, что образцы содержат ваш собственный голос.")
        voice_url(profile.url, samples=True)
        return profile

    def import_sample(self, paths, *, consent):
        profile = self._sample_profile(consent)
        if len(paths) + len(profile.samples) > 5:
            raise ValueError("Можно добавить до пяти WAV-образцов.")
        recordings = []
        for path in map(Path, paths):
            with path.open("rb") as file:
                data = file.read(MAX_SAMPLE + 1)
            if len(data) > MAX_SAMPLE:
                raise ValueError("Один образец может занимать до 4 МБ.")
            recordings.append(data)
        self.add_samples(recordings, consent=consent)

    def add_samples(self, recordings, *, consent):
        profile = self._sample_profile(consent)
        if not recordings or len(recordings) + len(profile.samples) > 5:
            raise ValueError("Можно добавить до пяти WAV-образцов.")
        items = []
        for data in recordings:
            try:
                rate, audio = wav_audio(data)
            except (ValueError, wave.Error, EOFError):
                raise ValueError("Нужен читаемый PCM WAV 16 бит.") from None
            assess_voice(rate, audio)
            items.append((uuid.uuid4().hex, data))
        self.voices.mkdir(parents=True, exist_ok=True)
        stored = []
        try:
            for identifier, data in items:
                stored.append(self.sample_path(identifier))
                stored[-1].write_bytes(data)
            prepared = SpeechProfile(**{**asdict(profile), "samples": (*profile.samples, *(k for k, _ in items))})
            self._commit({**self.profiles, profile.id: prepared}, self.active)
        except Exception:
            for path in stored:
                path.unlink(missing_ok=True)
            raise

    def sample_path(self, identifier):
        return self.voices / (uuid.UUID(identifier).hex + ".wav")

    def read_sample(self, identifier):
        if identifier not in self.profiles[self.active].samples:
            raise ValueError("Образец не принадлежит активному профилю.")
        try:
            with self.sample_path(identifier).open("rb") as file:
                data = file.read(MAX_SAMPLE + 1)
            if len(data) > MAX_SAMPLE:
                raise ValueError("Образец превышает допустимый размер.")
            return data
        except OSError:
            raise ValueError("Не удалось открыть локальный образец.") from None

    def delete_sample(self, identifier):
        profile = self.profiles[self.active]
        if identifier not in profile.samples:
            raise ValueError("Образец не принадлежит активному профилю.")
        prepared = SpeechProfile(**{**asdict(profile), "samples": tuple(s for s in profile.samples if s != identifier)})
        self._commit({**self.profiles, profile.id: prepared}, self.active)
        try:
            self.sample_path(identifier).unlink(missing_ok=True)
        except OSError:
            self._commit({**self.profiles, profile.id: profile}, self.active)
            raise ValueError("Не удалось удалить локальный файл образца.") from None

    def clear_samples(self):
        profile = self.profiles[self.active]
        prepared = SpeechProfile(**{**asdict(profile), "samples": ()})
        self._commit({**self.profiles, profile.id: prepared}, self.active)
        for sample in profile.samples:
            self.sample_path(sample).unlink(missing_ok=True)

    def delete(self):
        if self.active == "windows":
            raise ValueError("Встроенный профиль Windows нельзя удалить.")
        self.clear_samples()
        self._commit({k: p for k, p in self.profiles.items() if k != self.active}, "windows")


_SAPI = """
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
$voice = New-Object -ComObject SAPI.SpVoice
$choices = $voice.GetVoices('Language=419')
if ($env:PYSUFLER_VOICE) {
    foreach ($candidate in $voice.GetVoices()) {
        if ($candidate.GetDescription() -eq $env:PYSUFLER_VOICE) { $voice.Voice = $candidate; break }
    }
    if ($voice.Voice.GetDescription() -ne $env:PYSUFLER_VOICE) { exit 3 }
} elseif ($choices.Count) {
    $voice.Voice = $choices.Item(0)
} else { exit 3 }
$voice.Rate = [int]$env:PYSUFLER_RATE
$output = New-Object -ComObject SAPI.SpMemoryStream
$output.Format.Type = 22 # SAFT22kHz16BitMono
$voice.AudioOutputStream = $output
$null = $voice.Speak([Console]::In.ReadToEnd(), 16)
$pcm = [byte[]]$output.GetData()
[Console]::OpenStandardOutput().Write($pcm, 0, $pcm.Length)
"""


def windows_wav(profile, text, token):
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "PYSUFLER_VOICE": profile.voice,
           "PYSUFLER_RATE": str(round((profile.speed - 1) * 10))}
    with subprocess.Popen([str(exe), "-NoProfile", "-NonInteractive", "-Command", _SAPI],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as worker:
        try:
            deadline = time.monotonic() + 40
            data = text.encode("utf-8")
            while True:
                token.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Windows TTS не завершился вовремя.")
                try:
                    pcm, _ = worker.communicate(data, timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.communicate()
        if worker.returncode == 3:
            raise ValueError("Голос Windows не найден. Установите русский голос или укажите его имя.")
        if worker.returncode != 0 or len(pcm) < 2:
            raise ValueError("Ошибка Windows TTS. Проверьте доступность выбранного голоса.")
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return output.getvalue()


def http_audio(profile, text, files, token):
    """OpenAI-style WAV/PCM or a local XTTS multipart endpoint."""
    messages = queue.Queue(maxsize=8)
    payload = {"model": profile.model, "input": text, "voice": profile.voice,
               "speed": profile.speed, "response_format": "pcm" if profile.pcm_stream else "wav"}
    url = voice_url(profile.url, samples=profile.engine == "xtts")
    multipart = profile.engine == "xtts"

    async def put(message):
        while True:
            try:
                messages.put_nowait(message)
                return
            except queue.Full:
                await asyncio.sleep(.01)

    async def download():
        token.bind(asyncio.get_running_loop(), asyncio.current_task())
        try:
            request = {"json": payload}
            if multipart:
                request = {"data": {"text": text, "language": "ru", "speed": str(profile.speed)},
                           "files": [("speaker_wav", ("voice.wav", path.read_bytes(), "audio/wav"))
                                     for path in files]}
            elif profile.engine == "piper":
                request = {"json": {"text": text, "length_scale": 1 / profile.speed}}
                if profile.model:
                    request["json"]["voice"] = profile.model
                if profile.voice:
                    request["json"]["speaker"] = profile.voice
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                         timeout=httpx.Timeout(30, connect=5)) as client:
                async with client.stream("POST", url, **request) as response:
                    if response.status_code != 200:
                        raise ValueError(f"TTS вернул HTTP {response.status_code}.")
                    content_type = response.headers.get("content-type", "").split(";")[0].strip()
                    if content_type not in ("audio/wav", "audio/x-wav", "audio/wave", "audio/pcm",
                                             "audio/L16", "application/octet-stream"):
                        raise ValueError("TTS вернул данные другого формата.")
                    if profile.pcm_stream and content_type in ("audio/wav", "audio/x-wav", "audio/wave"):
                        raise ValueError("Для потокового режима сервер должен вернуть сырой PCM.")
                    size = 0
                    async for data in response.aiter_bytes(4096):
                        size += len(data)
                        if size > MAX_AUDIO:
                            raise ValueError("Аудио превышает лимит.")
                        await put(data)
            await put(None)
        except (asyncio.CancelledError, GenerationCancelled):
            pass
        except httpx.HTTPError:
            await put(ValueError("TTS недоступен или превышено время ожидания."))
        except (OSError, ValueError) as error:
            await put(error if isinstance(error, ValueError) else ValueError("Не удалось прочитать образец."))
        finally:
            token.unbind()

    thread = threading.Thread(target=lambda: asyncio.run(download()), daemon=True)
    thread.start()
    try:
        while True:
            token.check()
            try:
                data = messages.get(timeout=.05)
            except queue.Empty:
                if not thread.is_alive():
                    token.check()
                    raise ValueError("Передача TTS прервана.")
                continue
            if data is None:
                return
            if isinstance(data, Exception):
                raise data
            yield data
    finally:
        if thread.is_alive():
            token.abort_io()


def output_devices():
    import sounddevice as sd
    return [dict(id=str(index), name=item["name"]) for index, item in enumerate(sd.query_devices())
            if item["max_output_channels"] > 0]


def available_voices(profile):
    """Return a voice list or None when the provider offers no catalog."""
    if profile.engine == "xtts":
        return None
    if profile.engine == "windows":
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
                  "$voice=New-Object -ComObject SAPI.SpVoice; "
                  "$items=@($voice.GetVoices() | ForEach-Object { $_.GetDescription() }); "
                  "ConvertTo-Json -Compress -InputObject $items")
        try:
            raw = subprocess.check_output([str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
                                          timeout=8, stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            names = json.loads(raw.decode("utf-8-sig"))
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ValueError("Не удалось получить установленные голоса Windows.") from None
    else:
        parts = urlsplit(voice_url(profile.url))
        stem = parts.path.rstrip("/")
        if stem.endswith("/audio/speech"):
            path = stem.rsplit("/", 1)[0] + "/voices"
        elif profile.engine == "piper":
            path = stem.removesuffix("/synthesize") + "/voices"
        else:
            return None
        url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                with client.stream("GET", url) as response:
                    if response.status_code in (404, 405, 501):
                        return None
                    if response.status_code != 200:
                        raise ValueError(f"Каталог голосов TTS вернул HTTP {response.status_code}.")
                    data = bytearray()
                    for block in response.iter_bytes():
                        data.extend(block)
                        if len(data) > 262144:
                            raise ValueError("Каталог голосов TTS превышает лимит.")
                payload = json.loads(data)
        except (httpx.HTTPError, json.JSONDecodeError):
            raise ValueError("Не удалось получить каталог голосов TTS.") from None
        names = payload.get("data", payload.get("voices")) if isinstance(payload, dict) else payload
        if isinstance(names, dict):
            names = list(names)
    if not isinstance(names, list):
        raise ValueError("Неизвестный формат каталога голосов TTS.")
    ids = (row.get("id", row.get("name")) if isinstance(row, dict) else row for row in names[:250])
    return list(dict.fromkeys(x for x in ids if isinstance(x, str) and 0 < len(x) <= 150 and x.isprintable()))


def play_pcm(blocks, rate, channels, profile, token):
    import sounddevice as sd
    device = int(profile.device) if profile.device else None
    output = sd.query_devices(device, "output")
    if not profile.virtual and any(name in output["name"].casefold()
            for name in ("vb-audio", "voicemeeter", "virtual", "cable input", "stereo mix")):
        raise ValueError("Выберите наушники или явно разрешите виртуальное устройство в профиле.")
    if channels > output["max_output_channels"]:
        raise ValueError("Устройство вывода не поддерживает число каналов.")
    stream = sd.OutputStream(device=device, channels=channels, samplerate=rate, dtype="float32", latency="low")
    try:
        stream.start()
        for block in blocks:
            for first in range(0, len(block), max(1, rate // 50)):
                token.check()
                frames = block[first:first + max(1, rate // 50)]
                stream.write(frames.astype("float32") * (profile.volume / (100 * 32768)))
        token.check()
        stream.stop()
    finally:
        if stream.active:
            stream.abort()
        stream.close()


class SpeechService:
    def __init__(self, notify, echo, *, play=play_pcm, local=windows_wav, remote=http_audio):
        self.notify, self.echo, self.play = notify, echo, play
        self.local, self.remote = local, remote
        self._jobs = deque()
        self._lock = threading.RLock()
        self._token = None
        self._running = False
        self.synthesis_seconds = None

    def telemetry(self):
        with self._lock:
            return {"queued": len(self._jobs), "synthesisSeconds": self.synthesis_seconds}

    def enqueue(self, text, profile, files=(), *, work=False):
        if work and profile.engine != "windows":
            raise ValueError("Для рабочего AI-профиля доступна озвучка Windows на этом ПК.")
        text = text.strip()
        if not text or len(text) > 8000:
            raise ValueError("Введите текст длиной от 1 до 8000 символов.")
        self._enqueue((text, profile, files, None))

    def preview(self, data, profile):
        self._enqueue(("", profile, (), data))

    def _enqueue(self, job):
        with self._lock:
            if len(self._jobs) >= 5:
                raise ValueError("Очередь озвучивания заполнена.")
            self._jobs.append(job)
            if self._running:
                return
            self._running = True
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        with self._lock:
            self._jobs.clear()
            if self._token:
                self._token.cancel()
            self.notify("idle", "Озвучивание остановлено")

    def _run(self):
        while True:
            with self._lock:
                if not self._jobs:
                    self._running, self._token = False, None
                    return
                text, profile, files, preview = self._jobs.popleft()
                token = self._token = CancellationToken()
                self.synthesis_seconds = None
                if preview is None:
                    self.notify("synthesizing", "Синтез речи…")
            started = time.monotonic()
            try:
                if preview is not None or profile.engine == "windows":
                    rate, samples = wav_audio(preview if preview is not None else self.local(profile, text, token))
                    frames, channels = (samples,), samples.shape[1]
                elif profile.pcm_stream and profile.engine != "xtts":
                    rate, channels = profile.pcm_rate, 1
                    frames = self._pcm_blocks(self.remote(profile, text, files, token))
                else:
                    rate, samples = wav_audio(b"".join(self.remote(profile, text, files, token)))
                    frames, channels = (samples,), samples.shape[1]
                with closing(self._tracked(frames, text, token, rate, started if preview is None else None)) as tracked:
                    self.play(tracked, rate, channels, profile, token)
                token.check()
                with self._lock:
                    token.check()
                    self.notify("idle", "Озвучивание завершено")
            except GenerationCancelled:
                pass
            except (ValueError, TimeoutError) as error:
                if not token.event.is_set():
                    self.notify("error", str(error))
            except Exception:
                if not token.event.is_set():
                    self.notify("error", "Не удалось озвучить текст. Проверьте движок и выходное устройство.")

    @staticmethod
    def _pcm_blocks(chunks):
        tail = b""
        for data in chunks:
            data = tail + data
            boundary = len(data) - len(data) % 2
            if not boundary:
                tail = data
                continue
            if data.startswith(b"RIFF"):
                raise ValueError("Для потокового режима сервер должен вернуть сырой PCM.")
            yield np.frombuffer(data[:boundary], dtype="<i2").reshape(-1, 1)
            tail = data[boundary:]
        if tail:
            raise ValueError("TTS вернул неполный PCM.")

    def _tracked(self, frames, text, token, rate, started=None):
        handle = None
        factor = gcd(rate, 16000)
        try:
            for block in frames:
                with self._lock:
                    token.check()
                    if handle is None:
                        handle = self.echo.begin(text)
                        if started is not None:
                            self.synthesis_seconds = round(time.monotonic() - started, 2)
                        self.notify("playing", "Воспроизведение")
                if len(block):
                    mono = block.mean(axis=1, dtype=np.float32)
                    reference = resample_poly(mono, 16000 // factor, rate // factor)
                    self.echo.record(handle, reference.reshape(-1, 1))
                yield block
        finally:
            if handle is not None:
                self.echo.end(handle)
            if hasattr(frames, "close"):
                frames.close()
