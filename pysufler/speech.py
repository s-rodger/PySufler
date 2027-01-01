"""Voice profiles, cancellable synthesis and one local playback queue."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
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

from .streaming import CancellationToken, GenerationCancelled
from .profiles import _atomic_json
from .voice_samples import assess_voice
from .xtts_tunnel import OWNER_URL, DEMO_URL
from . import expressive, oral, piper_local
from .dialogue import ReplySpeech

ENGINES = ("windows", "piper_local", "piper", "silero", "kokoro", "xtts", "http")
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
    temperature: float = .65
    top_p: float = .85
    top_k: int = 50
    repetition_penalty: float = 5
    stream_chunk_size: int = 12
    seed: int | None = None
    pause_ms: int = 0
    pronounce: bool = False
    dictionary: str = ""
    piper_exe: str = ""
    piper_model: str = ""
    piper_warm: bool = False

    @property
    def home(self):
        return ((self.engine == "xtts" and self.url == OWNER_URL)
                or (self.engine == "http" and self.url == DEMO_URL))

    def synthesis_params(self):
        result = dict(temperature=self.temperature, top_k=self.top_k, top_p=self.top_p,
                      repetition_penalty=self.repetition_penalty)
        if self.pcm_stream:
            result["stream_chunk_size"] = self.stream_chunk_size
        if self.seed is not None:
            result["seed"] = self.seed
        return result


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
    def __init__(self, path, *, windows_only=False):
        self.path = Path(path)
        self.windows_only = windows_only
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
                if not self.windows_only or profile.engine == "windows":
                    self.profiles[profile.id] = profile
            if data.get("active") in self.profiles:
                self.active = data["active"]
        except (OSError, KeyError, TypeError, ValueError):
            pass

    @staticmethod
    def validate(record):
        profile = SpeechProfile(**{k: v for k, v in record.items() if k in SpeechProfile.__dataclass_fields__})
        if any(not isinstance(getattr(profile, key), str)
               for key in ("id", "name", "engine", "url", "model", "voice", "device", "piper_exe", "piper_model")):
            raise ValueError("Недопустимый формат профиля TTS.")
        if type(profile.volume) is not int or type(profile.pcm_rate) is not int or type(profile.speed) not in (int, float):
            raise ValueError("Недопустимый числовой параметр TTS.")
        if profile.id != "windows" and uuid.UUID(profile.id).hex != profile.id:
            raise ValueError("Недопустимый профиль TTS.")
        if profile.engine not in ENGINES or not profile.name.strip():
            raise ValueError("Укажите название и движок TTS.")
        if profile.id == "windows" and profile.engine != "windows":
            raise ValueError("Создайте отдельный профиль для другого движка.")
        if any(type(getattr(profile, key)) is not bool for key in ("auto", "virtual", "pcm_stream", "pronounce", "piper_warm")):
            raise ValueError("Недопустимый параметр TTS.")
        if profile.device and not profile.device.isdecimal():
            raise ValueError("Выберите устройство вывода из списка.")
        if profile.pcm_stream and profile.engine not in ("silero", "kokoro", "http", "xtts"):
            raise ValueError("Этот движок использует ответ WAV.")
        if profile.pcm_stream and profile.home and profile.pcm_rate != 24000:
            raise ValueError("Для XTTS-v2 требуется PCM 24 000 Гц.")
        for value, lower, upper in ((profile.top_k, 1, 100), (profile.stream_chunk_size, 6, 48),
                                    (profile.pause_ms, 0, 1500), (profile.seed if profile.seed is not None else 0, 0, 2**31-1)):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError("Проверьте параметры синтеза, паузы и фиксированное зерно.")
        for value, lower, upper in ((profile.temperature, .1, 1.2), (profile.top_p, .1, 1),
                                    (profile.repetition_penalty, 1, 12)):
            if type(value) not in (int, float) or not lower <= value <= upper:
                raise ValueError("Проверьте температуру, Top P и штраф за повторы.")
        if not isinstance(profile.dictionary, str) or len(profile.dictionary) > 2000:
            raise ValueError("Словарь произношения ограничен 2000 символами.")
        for row in profile.dictionary.splitlines():
            if row.strip() and (row.count("=") != 1 or not all(v.strip() for v in row.split("="))):
                raise ValueError("Запишите замену в формате «термин = произношение» по одной на строку.")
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
        if profile.engine == "piper_local":
            if not (profile.piper_exe and profile.piper_model):
                raise ValueError("Укажите движок Piper и модель голоса.")
            if profile.voice and (not profile.voice.isascii() or not profile.voice.isdecimal() or len(profile.voice) > 5):
                raise ValueError("Укажите числовой номер диктора Piper.")
        elif profile.engine != "windows":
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
        if self.windows_only and profile.engine != "windows":
            raise ValueError("В рабочем режиме доступны только голоса Windows.")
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

    def add_samples(self, recordings, *, consent, replace=None):
        profile = self._sample_profile(consent)
        if replace is not None and (len(recordings) != 1 or replace not in profile.samples):
            raise ValueError("Выберите заменяемый образец активного профиля.")
        if not recordings or len(recordings) + len(profile.samples) - int(replace is not None) > 5:
            raise ValueError("Можно добавить до пяти WAV-образцов.")
        items = []
        for data in recordings:
            if len(data) > MAX_SAMPLE:
                raise ValueError("Один образец может занимать до 4 МБ.")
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
            new = tuple(key for key, _ in items)
            samples = (tuple(new[0] if s == replace else s for s in profile.samples)
                       if replace else profile.samples + new)
            prepared = SpeechProfile(**{**asdict(profile), "samples": samples})
            self._commit({**self.profiles, profile.id: prepared}, self.active)
        except Exception:
            for path in stored:
                path.unlink(missing_ok=True)
            raise
        if replace:
            try:
                self.sample_path(replace).unlink(missing_ok=True)
            except OSError:
                self._commit({**self.profiles, profile.id: profile}, self.active)
                stored[0].unlink(missing_ok=True)
                raise ValueError("Не удалось заменить образец. Прежняя запись сохранена.") from None

    def sample_info(self):
        result = []
        for key in self.profiles[self.active].samples:
            try:
                with wave.open(str(self.sample_path(key)), "rb") as wav:
                    seconds = round(wav.getnframes()/wav.getframerate(), 1)
            except (OSError, EOFError, wave.Error, ZeroDivisionError):
                seconds = 0
            result.append({"id": key, "seconds": seconds})
        return result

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
$flags = if ($env:PYSUFLER_SAPI_XML -eq '1') { 8 } else { 16 }
$null = $voice.Speak([Console]::In.ReadToEnd(), $flags)
$pcm = [byte[]]$output.GetData()
[Console]::OpenStandardOutput().Write($pcm, 0, $pcm.Length)
"""


def windows_wav(profile, text, token, *, markup=None):
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "PYSUFLER_VOICE": profile.voice,
           "PYSUFLER_RATE": str(round((profile.speed - 1) * 10)),
           "PYSUFLER_SAPI_XML": "1" if markup else "0"}
    with subprocess.Popen([str(exe), "-NoProfile", "-NonInteractive", "-Command", _SAPI],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as worker:
        try:
            deadline = time.monotonic() + 40
            data = (markup or text).encode("utf-8")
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


def _voice_upload(path):
    """Repack only PCM frames. Drop filenames and metadata from imported WAVs."""
    with path.open("rb") as source:
        data = source.read(MAX_SAMPLE + 1)
    if len(data) > MAX_SAMPLE:
        raise ValueError("Образец превышает допустимый размер.")
    rate, pcm = wav_audio(data)
    assess_voice(rate, pcm)
    out = io.BytesIO()
    with wave.open(out, "wb") as target:
        target.setparams((pcm.shape[1], 2, rate, 0, "NONE", ""))
        target.writeframes(pcm.tobytes())
    return out.getvalue()


def http_audio(profile, text, files, token, *, tunnel=None):
    """OpenAI-style WAV/PCM or a local XTTS multipart endpoint."""
    messages = queue.Queue(maxsize=8)
    payload = {"model": profile.model, "input": text, "voice": profile.voice,
               "speed": profile.speed, "response_format": "pcm" if profile.pcm_stream else "wav"}
    url = voice_url(profile.url, samples=profile.engine == "xtts")
    multipart = profile.engine == "xtts"
    if multipart and (url != OWNER_URL or not files or len(files) > 5):
        raise ValueError("Для своих образцов выберите XTTS через SSH и добавьте 1–5 записей.")
    if profile.home:
        if tunnel is None:
            raise ValueError("Для XTTS через SSH подключите SSH-туннель в PySufler.")
        guard = tunnel.guard(profile.pcm_stream)
        payload.update(profile.synthesis_params())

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
            token.check()
            request = {"json": payload}
            if multipart:
                fields = dict(text=text, language="ru", speed=profile.speed,
                              response_format=payload["response_format"], **profile.synthesis_params())
                request = {"data": {k:str(v) for k,v in fields.items()},
                           "files": [("speaker_wav", ("voice.wav", _voice_upload(path), "audio/wav"))
                                     for path in files]}
            elif profile.engine == "piper":
                request = {"json": {"text": text, "length_scale": 1 / profile.speed}}
                if profile.model:
                    request["json"]["voice"] = profile.model
                if profile.voice:
                    request["json"]["speaker"] = profile.voice
            if profile.home:
                request["extensions"] = {"trace": guard}
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                         timeout=httpx.Timeout(120 if profile.home else 30, connect=5)) as client:
                async with client.stream("POST", url, **request) as response:
                    if response.status_code == 503 and profile.home:
                        raise ValueError("XTTS загружается или занят. Повторите через несколько секунд.")
                    if response.status_code != 200:
                        raise ValueError(f"TTS вернул HTTP {response.status_code}.")
                    content_type = response.headers.get("content-type", "").split(";")[0].strip()
                    if content_type not in ("audio/wav", "audio/x-wav", "audio/wave", "audio/pcm",
                                             "audio/L16", "application/octet-stream"):
                        raise ValueError("TTS вернул данные другого формата.")
                    if profile.pcm_stream and content_type in ("audio/wav", "audio/x-wav", "audio/wave"):
                        raise ValueError("Для потокового режима сервер должен вернуть сырой PCM.")
                    size = 0
                    # Preserve the first XTTS packet even when smaller than 4096
                    # bytes. Keep the queue bounded for large transport frames.
                    packet = None if profile.home and profile.pcm_stream else 4096
                    async for data in response.aiter_bytes(packet):
                        size += len(data)
                        if size > MAX_AUDIO:
                            raise ValueError("Аудио превышает лимит.")
                        for offset in range(0, len(data), 4096):
                            await put(data[offset:offset+4096])
            await put(None)
        except (asyncio.CancelledError, GenerationCancelled):
            pass
        except httpx.HTTPError:
            await put(ValueError("TTS недоступен или превышено время ожидания."))
        except ValueError as error:
            await put(error if type(error) is ValueError else ValueError("Некорректный ответ TTS."))
        except Exception:
            await put(ValueError("Не удалось обработать образец или соединение TTS."))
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
        try:
            if stream.active:
                stream.abort()
        finally:
            stream.close()


class SpeechService:
    def __init__(self, notify, echo, *, play=play_pcm, local=windows_wav, remote=None, tunnel=None):
        self.notify, self.echo, self.play = notify, echo, play
        self.local = local
        self.remote = remote or (lambda *a: http_audio(*a, tunnel=tunnel))
        self._jobs = deque()
        self._lock = threading.RLock()
        self._token = None
        self._playback_token = None
        self._running = False
        self._worker = None
        self._closed = False
        self._warm_piper = piper_local.WarmPiper()
        self.synthesis_seconds = None

    def telemetry(self):
        with self._lock:
            return {"queued": len(self._jobs), "synthesisSeconds": self.synthesis_seconds}

    def enqueue(self, text, profile, files=(), *, work=False, echo_text=None, prepare=None,
                speech_style=None, playback=True):
        if work and profile.engine != "windows":
            raise ValueError("Для рабочего AI-профиля доступна озвучка Windows на этом ПК.")
        if not playback and profile.engine != "piper_local":
            raise ValueError("Тихая проверка PCM доступна для Piper Local.")
        text = oral.prepare(text, expand=True, custom=profile.dictionary) if profile.pronounce else text.strip()
        if not text or len(text) > 8000:
            raise ValueError("Введите текст длиной от 1 до 8000 символов.")
        self._enqueue((text, profile, files, None, echo_text, prepare, speech_style, playback))

    def preview(self, data, profile):
        self._enqueue(("", profile, (), data, None, None, None, True))

    def _enqueue(self, job):
        with self._lock:
            if self._closed:
                return
            if len(self._jobs) >= 5:
                raise ValueError("Очередь озвучивания заполнена.")
            self._jobs.append(job)
            if self._running:
                return
            self._running = True
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()

    def busy(self):
        with self._lock:
            return self._running

    def playback_ticket(self):
        with self._lock:
            ticket = self._playback_token
            return ticket if ticket is not None and not ticket.event.is_set() else None

    def interrupt_ticket(self, ticket):
        with self._lock:
            if ticket is None or ticket is not self._playback_token or ticket.event.is_set():
                return False
            self.stop()
            return True

    def stop(self):
        with self._lock:
            self._jobs.clear()
            if self._token and not self._token.event.is_set():
                self._token.cancel()
            if not self._running:
                self._warm_piper.close()
            if not self._closed:
                self.notify("idle", "Озвучивание остановлено")

    def close(self, timeout=3):
        with self._lock:
            self._closed = True
            self.stop()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout)
            return not worker.is_alive()
        return worker is None

    def _run(self):
        while True:
            with self._lock:
                if not self._jobs:
                    if self._closed:
                        self._warm_piper.close()
                    self._running, self._token = False, None
                    self._worker = None
                    return
                text, profile, files, preview, echo_text, prepare, speech_style, playback = self._jobs.popleft()
                token = self._token = CancellationToken()
                self.synthesis_seconds = None
                if preview is None:
                    self.notify("synthesizing", "Синтез речи…")
            started = time.monotonic()
            try:
                if preview is None and not (profile.engine == "piper_local" and profile.piper_warm):
                    self._warm_piper.close()
                if prepare:
                    text = prepare(text, token)
                    token.check()
                    if not text or len(text) > 8000:
                        raise ValueError("Подготовленный текст превышает лимит озвучивания или пуст.")
                if preview is None and profile.engine == "piper_local":
                    voice_files = piper_local.voice_files(profile)
                    rate = voice_files[-1]
                    chunks = (self._warm_chunks(voice_files, profile, text, token) if profile.piper_warm else
                              piper_local.pcm(voice_files, text, profile.speed, profile.pause_ms, profile.voice, token))
                    with closing(chunks), closing(self._pcm_blocks(chunks)) as frames:
                        if playback:
                            self._play_frames(frames, rate, 1, profile, echo_text or text, token, started)
                        else:
                            for _ in frames:
                                token.check()
                                if self.synthesis_seconds is None:
                                    with self._lock:
                                        self.synthesis_seconds = round(time.monotonic() - started, 2)
                    token.check()
                    with self._lock:
                        token.check()
                        self.notify("idle", "Озвучивание завершено" if playback else
                                    "Piper Local вернул PCM. Звук не воспроизводился.")
                    continue
                if preview is not None or profile.engine == "windows":
                    if preview is not None:
                        wav = preview
                    elif speech_style and self.local is windows_wav:
                        wav = self.local(profile, text, token, markup=expressive.sapi_markup(text, speech_style))
                    else:
                        wav = self.local(profile, text, token)
                    rate, samples = wav_audio(wav)
                    frames, channels = (samples,), samples.shape[1]
                elif profile.home and profile.pause_ms:
                    rate, channels = 24000, 1
                    frames = self._phrases(profile, text, files, token)
                elif profile.pcm_stream:
                    rate, channels = profile.pcm_rate, 1
                    frames = self._pcm_blocks(self.remote(profile, text, files, token))
                else:
                    rate, samples = wav_audio(b"".join(self.remote(profile, text, files, token)))
                    frames, channels = (samples,), samples.shape[1]
                self._play_frames(frames, rate, channels, profile, echo_text or text, token,
                                  started if preview is None else None)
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
            finally:
                with self._lock:
                    self._playback_token = None
                    if token.event.is_set():
                        self._warm_piper.close()

    def _warm_chunks(self, files, profile, text, token):
        sentences = ReplySpeech()
        sentences.start(token)
        sentences.feed(token, text, final=True)
        done = threading.Event()

        def check():
            token.check()
            if done.is_set():
                raise GenerationCancelled()

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="piper-next") as pool:
            request = pool.submit(self._warm_piper.render, files, profile, sentences.take(), check)
            try:
                while request is not None:
                    data = request.result()
                    check()
                    following = sentences.take()
                    request = (pool.submit(self._warm_piper.render, files, profile, following, check)
                               if following else None)
                    # Preserve the existing playback block and echo tracking contract.
                    for offset in range(0, len(data), 8192):
                        check()
                        yield data[offset:offset+8192]
            finally:
                done.set()

    def _play_frames(self, frames, rate, channels, profile, text, token, started):
        with closing(self._tracked(frames, text, token, rate, started)) as tracked:
            self.play(tracked, rate, channels, profile, token)

    def _phrases(self, profile, text, files, token):
        parts = oral.sentences(text)
        if len(parts) > 24:
            raise ValueError("Для настраиваемых пауз сократите текст до 24 предложений.")
        for index, phrase in enumerate(parts):
            token.check()
            if index:
                yield np.zeros((24 * profile.pause_ms, 1), dtype="<i2")
            chunks = self.remote(profile, phrase, files, token)
            if profile.pcm_stream:
                yield from self._pcm_blocks(chunks)
            else:
                rate, pcm = wav_audio(b"".join(chunks))
                if rate != 24000 or pcm.shape[1] != 1:
                    raise ValueError("XTTS должен вернуть mono WAV 24 кГц.")
                yield pcm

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
        from scipy.signal import resample_poly
        handle = None
        factor = gcd(rate, 16000)
        stride = rate // factor
        pending = np.empty(0, dtype=np.float32)
        try:
            # WAV engines can yield an entire long answer at once. Track only
            # the portion about to play, allowing cancellation between blocks.
            size = max(1, rate // 10)
            for block in (data[i:i+size] for data in frames for i in range(0, len(data), size)):
                with self._lock:
                    token.check()
                    if handle is None:
                        handle = self.echo.begin(text)
                        self._playback_token = token
                        if started is not None:
                            self.synthesis_seconds = round(time.monotonic() - started, 2)
                        self.notify("playing", "Воспроизведение")
                if len(block):
                    mono = block.mean(axis=1, dtype=np.float32)
                    # Preserve the polyphase alignment. Rounding each 2048-frame
                    # network block independently adds 36 samples in under 5 s.
                    if len(pending):
                        mono = np.concatenate((pending, mono))
                    boundary = len(mono) // stride * stride
                    pending = mono[boundary:].copy()
                    if boundary:
                        reference = resample_poly(mono[:boundary], 16000 // factor, stride)
                        self.echo.record(handle, reference.reshape(-1, 1))
                yield block
            if handle is not None and len(pending):
                tail = resample_poly(pending, 16000 // factor, stride)
                self.echo.record(handle, tail.reshape(-1, 1))
        finally:
            if handle is not None:
                self.echo.end(handle)
            if hasattr(frames, "close"):
                frames.close()
