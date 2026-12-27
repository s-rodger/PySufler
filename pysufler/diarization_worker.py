"""Sherpa inference in a disposable process. The caller owns cancellation."""

import json
from pathlib import Path
import sys
import time
import wave


def embedding(args):
    import numpy as np
    import sherpa_onnx
    from .voice_samples import assess_voice

    audio, model, span, out = args
    target = Path(out)
    (target / "progress").write_text("models", encoding="ascii")
    bounds = json.loads(span)
    with wave.open(audio, "rb") as stream:
        rate = stream.getframerate()
        if (rate, stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
            return 2
        if bounds:
            start, end = (round(value * rate) for value in bounds)
            stream.setpos(start)
            count = end - start
        else:
            count = stream.getnframes()
        signal = np.frombuffer(stream.readframes(min(count, 30 * rate + 1)), dtype="<i2")
    try:
        assess_voice(rate, signal)
    except ValueError as exc:
        (target / "result.json").write_text(json.dumps({"quality": str(exc)}), encoding="utf-8")
        return 0
    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=2)
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    stream = extractor.create_stream()
    stream.accept_waveform(rate, signal.astype(np.float32) / 32768)
    stream.input_finished()
    if not extractor.is_ready(stream):
        return 2
    (target / "result.json").write_text(json.dumps(list(map(float, extractor.compute(stream))), allow_nan=False),
                                         encoding="utf-8")
    return 0


def main(args=None):
    import numpy as np
    import sherpa_onnx

    audio, segmentation, embedding, speakers, threads, out, *options = sys.argv[1:] if args is None else args
    threshold, minimum, maximum, reaction = (options + [".5", "0", "0", ".25"][len(options):])
    target = Path(out)
    (target / "progress").write_text("models", encoding="ascii")
    n = int(speakers) or -1
    minimum, maximum = int(minimum), int(maximum)
    threads = int(threads)
    model = sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=segmentation)
    settings = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(pyannote=model, num_threads=threads),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=embedding, num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=n, threshold=float(threshold)),
        min_duration_on=float(reaction), min_duration_off=.4,
    )
    if not settings.validate():
        return 2
    with wave.open(audio, "rb") as stream:
        if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
            return 2
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32)
    samples *= 1 / 32768
    worker = sherpa_onnx.OfflineSpeakerDiarization(settings)
    (target / "progress").write_text("0", encoding="ascii")
    last = -1
    updated = 0
    stage = "auto" if n < 0 and (minimum or maximum) else ""

    def callback(done, total):
        nonlocal last, updated
        value = min(99, int(100 * done / max(total, 1)))
        now = time.monotonic()
        if value != last and now - updated > .12:
            try:
                (target / "progress").write_text(f"{stage}:{value}" if stage else str(value), encoding="ascii")
            except PermissionError:
                return 0
            last, updated = value, now
        return 0

    def process():
        return [
            {"start": float(row.start), "end": float(row.end), "speaker": int(row.speaker)}
            for row in worker.process(samples, callback).sort_by_start_time()
        ]

    output = process()
    count = len({row["speaker"] for row in output})
    bound = minimum if count < minimum else maximum if maximum and count > maximum else 0
    if stage and count and bound:
        stage, last, updated = "bound", -1, 0
        settings.clustering = sherpa_onnx.FastClusteringConfig(num_clusters=bound)
        worker.set_config(settings)
        output = process()
    (target / "result.json").write_text(json.dumps(output, allow_nan=False), encoding="utf-8")
    return 0


def run_cli(args=None):
    # A worker has no UI. In a frozen Windows executable unhandled exceptions
    # otherwise produce a modal bootloader error, leaving its parent waiting.
    if sys.platform == "win32":
        from ctypes import windll
        windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    try:
        argv = sys.argv[1:] if args is None else args
        return embedding(argv[1:]) if argv and argv[0] == "embed" else main(argv)
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(run_cli())
