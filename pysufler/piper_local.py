"""Use a separately installed Piper CLI with text input and raw PCM output."""

import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
import wave


def voice_files(profile):
    executable = Path(profile.piper_exe)
    model = Path(profile.piper_model)
    if (not executable.is_absolute() or executable.name.lower() != "piper.exe"
            or not model.is_absolute() or model.suffix.lower() != ".onnx"):
        raise ValueError("Укажите полные пути к piper.exe и модели .onnx.")
    executable, model = executable.resolve(), model.resolve()
    if any(str(path).startswith("\\\\") for path in (executable, model)):
        raise ValueError("Для Piper Local нужны файлы на локальном диске.")
    config = model.with_suffix(model.suffix + ".json")
    try:
        if not executable.is_file() or not model.is_file() or config.stat().st_size > 1024 * 1024:
            raise ValueError
        model_config = json.loads(config.read_text(encoding="utf-8-sig"))
        rate = model_config["audio"]["sample_rate"]
        if type(rate) is not int or not 8000 <= rate <= 96000:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError("Проверьте piper.exe и пару файлов голоса .onnx и .onnx.json.") from error
    if profile.voice:
        speakers = model_config.get("num_speakers", 1)
        if type(speakers) is not int or int(profile.voice) >= speakers:
            raise ValueError("В выбранной модели нет диктора с таким номером.")
    return executable, model, config, rate


def pcm(files, text, speed, pause_ms, speaker, token):
    executable, model, config, rate = files
    args = [str(executable), "--model", str(model), "--config", str(config), "--output_raw",
            "--json-input", "--length_scale", str(1 / speed),
            "--sentence_silence", str(pause_ms / 1000 if pause_ms else .2)]
    if speaker:
        args += ["--speaker", speaker]
    with tempfile.TemporaryFile() as input_file:
        input_file.write((json.dumps({"text": text}) + "\n").encode("ascii"))
        input_file.seek(0)
        token.check()
        try:
            process = subprocess.Popen(args, cwd=executable.parent, stdin=input_file,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except OSError as error:
            raise ValueError("Не удалось запустить Piper. Проверьте комплект Windows x64.") from error
        blocks = queue.Queue(maxsize=8)
        done = threading.Event()

        def read():
            try:
                while not done.is_set():
                    block = process.stdout.read1(8192)
                    while not done.is_set():
                        try:
                            blocks.put(block, timeout=.05)
                            break
                        except queue.Full:
                            pass
                    if not block:
                        return
            except OSError:
                pass

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        deadline = time.monotonic() + 120
        total = 0
        try:
            while True:
                token.check()
                if time.monotonic() > deadline:
                    raise TimeoutError("Piper Local превышен лимит времени синтеза.")
                try:
                    block = blocks.get(timeout=.05)
                except queue.Empty:
                    if not reader.is_alive():
                        raise ValueError("Не удалось прочитать PCM Piper.")
                    continue
                if not block:
                    break
                total += len(block)
                if total > rate * 2 * 180:
                    raise ValueError("Длина синтеза Piper Local превышает три минуты.")
                yield block
            try:
                status = process.wait(timeout=2)
            except subprocess.TimeoutExpired as error:
                raise TimeoutError("Piper Local не завершил синтез.") from error
            if status or not total:
                raise ValueError("Piper Local не вернул PCM. Проверьте версию голосовой модели "
                                 "и наличие DLL и данных eSpeak в папке с Piper.")
        finally:
            done.set()
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join()
            process.stdout.close()


class WarmPiper:
    """One Piper process, one outstanding request and an acknowledged WAV per request."""

    def __init__(self):
        self._process = None
        self._directory = None
        self._key = None
        self._sequence = 0

    def _start(self, files, speed, pause_ms, speaker, key):
        self.close()
        executable, model, config, _ = files
        directory = self._directory = tempfile.TemporaryDirectory(prefix="pysufler-piper-")
        args = [str(executable), "--model", str(model), "--config", str(config), "--json-input",
                "--output_dir", directory.name, "--length_scale", str(1 / speed),
                "--sentence_silence", str(pause_ms / 1000 if pause_ms else .2)]
        if speaker:
            args += ["--speaker", speaker]
        self._process = subprocess.Popen(args, cwd=executable.parent, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        process = self._process
        replies = self._replies = queue.Queue(maxsize=2)
        closing = self._closing = threading.Event()

        def listen():
            try:
                while not closing.is_set():
                    line = process.stdout.readline(32768)
                    replies.put_nowait(line)
                    if not line:
                        break
            except (OSError, queue.Full):
                pass

        self._reader = threading.Thread(target=listen, name="pysufler-piper-wav", daemon=True)
        self._reader.start()
        self._key = key

    def render(self, files, profile, text, check):
        check()
        writer = None
        try:
            stats = [path.stat() for path in files[:3]]
            inputs = tuple((path, stat.st_mtime_ns, stat.st_size) for path, stat in zip(files[:3], stats))
            key = inputs, profile.speed, profile.pause_ms, profile.voice
            if self._key != key or self._process.poll() is not None:
                self._start(files, profile.speed, profile.pause_ms, profile.voice, key)
            self._sequence += 1
            target = Path(self._directory.name) / f"{self._sequence}.wav"
            request = json.dumps({"text": text, "output_file": str(target)}) + "\n"
            pipe = self._process.stdin

            def send():
                try:
                    pipe.write(request.encode("ascii"))
                    pipe.flush()
                except OSError:
                    pass

            writer = threading.Thread(target=send, name="pysufler-piper-input", daemon=True)
            writer.start()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                check()
                try:
                    reply = self._replies.get(timeout=.05).rstrip(b"\r\n")
                except queue.Empty:
                    if not self._reader.is_alive():
                        raise ValueError("Прогретый Piper завершился до готовности WAV.")
                    continue
                if reply != os.fsencode(target):
                    raise ValueError("Piper не подтвердил WAV этой реплики. Проверьте совместимость CLI.")
                data = self._read_wave(target, files[-1], check)
                target.unlink()
                return data
            raise TimeoutError("Прогретый Piper превысил лимит времени синтеза.")
        except OSError as error:
            self.close()
            raise ValueError("Сеанс прогретого Piper прерван. Проверьте CLI или выберите потоковый PCM.") from error
        except BaseException:
            self.close()
            raise
        finally:
            if writer:
                writer.join()

    @staticmethod
    def _read_wave(path, rate, check):
        deadline = time.monotonic() + 2
        # Some CLI builds acknowledge the filename before closing its stream.
        # Accept only the acknowledged RIFF with all its declared mono PCM data.
        while time.monotonic() < deadline:
            check()
            try:
                size = path.stat().st_size
                if size > rate * 2 * 180 + 4096:
                    raise ValueError("Длина синтеза Piper Local превышает три минуты.")
                with path.open("rb") as stream:
                    header = stream.read(12)
                    if header[:4] == b"RIFF" and header[8:] == b"WAVE" and int.from_bytes(header[4:8], "little") + 8 == size:
                        stream.seek(0)
                        with wave.open(stream, "rb") as wav:
                            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (rate, 1, 2):
                                raise ValueError("Прогретый Piper должен вернуть mono WAV 16 бит выбранной частоты.")
                            count = wav.getnframes()
                            data = wav.readframes(count)
                            if 0 < count <= rate * 180 and len(data) == count * 2:
                                return data
            except (OSError, EOFError, wave.Error):
                pass
            time.sleep(.015)
        raise ValueError("Piper подтвердил файл, но полный WAV не получен.")

    def close(self):
        process, self._process = self._process, None
        self._key = None
        if process is not None:
            self._closing.set()
            if process.poll() is None:
                process.kill()
            process.wait()
            self._reader.join()
            process.stdin.close()
            process.stdout.close()
        if self._directory:
            self._directory.cleanup()
            self._directory = None
