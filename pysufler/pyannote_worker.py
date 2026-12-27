"""Runs in a separate user-selected Python environment with local weights."""

import json
from pathlib import Path
import sys
import wave


def main():
    audio, model, device, exact, minimum, maximum, threads, output = sys.argv[1:]
    target = Path(output)
    (target / "progress").write_text("models", encoding="ascii")
    import numpy as np
    import torch
    from pyannote.audio import Pipeline

    torch.set_num_threads(int(threads))
    pipeline = Pipeline.from_pretrained(model)
    pipeline.to(torch.device(device))
    with wave.open(audio, "rb") as stream:
        rate = stream.getframerate()
        if stream.getnchannels() != 1 or stream.getsampwidth() != 2 or rate != 16000:
            raise ValueError("Expected 16 kHz mono PCM")
        pcm = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32)
    waveform = torch.from_numpy(pcm[None, :] / 32768)
    options = ({"num_speakers": int(exact)} if int(exact) else
               {k: int(v) for k, v in (("min_speakers", minimum), ("max_speakers", maximum)) if int(v)})
    (target / "progress").write_text("0", encoding="ascii")
    def progress(step_name, step_artifact, file=None, total=None, completed=None):
        if total and completed is not None and step_name == "segmentation":
            (target / "progress").write_text(str(min(99, int(75 * completed / total))), encoding="ascii")

    result = pipeline({"waveform": waveform, "sample_rate": rate}, hook=progress, **options)
    turns = [{"start": float(turn.start), "end": float(turn.end), "speaker": str(label)}
             for turn, _, label in result.speaker_diarization.itertracks(yield_label=True)]
    (target / "result.json").write_text(json.dumps(turns, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
