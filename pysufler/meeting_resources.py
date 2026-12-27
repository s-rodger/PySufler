"""Local admission policy for batch work. Network destinations are unchanged."""

import os
import shutil
import subprocess


MODES = ("auto", "quality", "performance", "economy", "manual")
LOCAL_GPU = ("nemo", "pyannote")


def local_gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        result = subprocess.run(
            [exe, "-i", "0", "--query-gpu=memory.free,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        free, total, load = (int(value) for value in result.stdout.strip().split(","))
        if 0 <= free <= total and 0 <= load <= 100:
            return {"freeMiB": free, "totalMiB": total, "loadPercent": load}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def select(options, telemetry, cores=None):
    """Return local execution parameters, or None while CUDA is unavailable."""
    mode = options.get("resource_mode", "manual")
    engine = options["engine"]
    result = dict(options)
    if mode == "manual" or engine not in (*LOCAL_GPU, "sherpa"):
        return result
    cores = cores or os.cpu_count() or 2
    threads = options.get("threads", 4)
    result["threads"] = min(threads, max(1, cores // 2))
    if mode == "economy":
        result.update(device="cpu", threads=min(2, result["threads"]))
        return result
    if mode == "performance":
        result["threads"] = min(threads, max(1, cores - 1))
    if engine not in LOCAL_GPU or options.get("device") != "cuda":
        return result
    reserve = options.get("gpu_reserve_mib", 2048)
    if telemetry and telemetry["freeMiB"] >= reserve:
        return result
    if options.get("allow_cpu_fallback") and mode != "quality":
        return {**result, "device": "cpu"}
    return None


def admitted(options, token, progress, probe=local_gpu):
    needs_probe = (options["engine"] in LOCAL_GPU and options.get("device") == "cuda"
                   and options.get("resource_mode", "manual") not in ("manual", "economy"))
    if not needs_probe:
        return select(options, None)
    for _ in range(6):
        token.check()
        telemetry = probe()
        result = select(options, telemetry)
        if result is not None:
            if result["device"] == "cpu":
                progress("Свободная VRAM не подтверждена. Использую разрешённый CPU.")
            return result
        if telemetry is None:
            raise RuntimeError("Локальная телеметрия NVIDIA недоступна. Выберите CPU или ручной режим.")
        progress(f"Жду свободную VRAM · {telemetry['freeMiB']} из {options['gpu_reserve_mib']} МиБ")
        token.event.wait(4)
    token.check()
    raise RuntimeError("Свободной видеопамяти недостаточно. Освободите ресурсы и повторите этап диаризации.")
