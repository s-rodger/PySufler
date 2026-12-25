"""Optional local XTTS server. Run in a separate Python environment with coqui-tts."""

import argparse
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
from pathlib import Path
import tempfile
import wave


MAX_BODY = 21 * 1024 * 1024


def parse_request(content_type, body):
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode("ascii") + body)
    if not message.is_multipart():
        raise ValueError()
    fields, samples = {}, []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        data = part.get_payload(decode=True) or b""
        if name == "speaker_wav":
            if len(data) > 4 * 1024 * 1024:
                raise ValueError()
            with wave.open(io.BytesIO(data), "rb") as wav:
                if wav.getsampwidth() != 2 or not 3 <= wav.getnframes() / wav.getframerate() <= 30:
                    raise ValueError()
            samples.append(data)
        elif name in ("text", "speed", "language") and len(data) <= 32000:
            fields[name] = data.decode("utf-8")
    text = fields.get("text", "").strip()
    speed = float(fields.get("speed", "1"))
    if not 1 <= len(text) <= 8000 or not 1 <= len(samples) <= 5 or not .6 <= speed <= 1.8:
        raise ValueError()
    return text, speed, samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True, help="Local XTTS-v2 weights and config.json")
    parser.add_argument("--port", type=int, default=8019)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    args = parser.parse_args()
    directory = args.model_dir.resolve()
    if not (directory / "config.json").is_file() or not (directory / "model.pth").is_file():
        parser.error("--model-dir must contain local config.json and model.pth")

    import numpy as np
    from scipy.io import wavfile
    from TTS.tts.configs.xtts_config import XttsConfig
    from TTS.tts.models.xtts import Xtts

    settings = XttsConfig()
    settings.load_json(str(directory / "config.json"))
    tts = Xtts.init_from_config(settings)
    tts.load_checkpoint(settings, checkpoint_dir=str(directory), use_deepspeed=False, eval=True)
    tts.to(args.device)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *values):
            pass

        def do_POST(self):
            if self.headers.get("Host") != f"127.0.0.1:{args.port}" or self.headers.get("Origin"):
                self.send_error(403)
                return
            if self.path != "/tts":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    raise ValueError()
                self.connection.settimeout(10)
                text, speed, samples = parse_request(self.headers.get("Content-Type", ""), self.rfile.read(size))
            except (OSError, EOFError, ValueError, wave.Error):
                self.send_error(400)
                return
            try:
                with tempfile.TemporaryDirectory(prefix="pysufler-xtts-") as temp:
                    paths = []
                    for i, audio in enumerate(samples):
                        path = Path(temp) / f"{i}.wav"
                        path.write_bytes(audio)
                        paths.append(str(path))
                    latent, embedding = tts.get_conditioning_latents(audio_path=paths)
                    result = tts.inference(text, "ru", latent, embedding, speed=speed, enable_text_splitting=True)
                audio = io.BytesIO()
                wavfile.write(audio, settings.audio.output_sample_rate,
                              np.clip(np.asarray(result["wav"]) * 32767, -32768, 32767).astype("<i2"))
                response = audio.getvalue()
            except Exception:
                self.send_error(500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except OSError:
                pass

    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"XTTS local endpoint: http://127.0.0.1:{args.port}/tts", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
