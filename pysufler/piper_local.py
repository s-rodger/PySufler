"""Use a separately installed Piper CLI with text input and raw PCM output."""

import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time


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
