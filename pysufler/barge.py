"""Speech onset detector fed with microphone residual after playback subtraction."""
import numpy as np


def interruption_samples(original, residual):
    """Reject weak playback residue for the detector only. STT keeps its audio."""
    if residual is None:
        return np.zeros_like(original)
    original_power = np.mean(np.square(original, dtype=np.float32))
    residual_power = np.mean(np.square(residual, dtype=np.float32))
    if residual_power < .08 * original_power:
        return np.zeros_like(original)
    return residual


class SpeechOnset:
    def __init__(self, sample_rate=16000):
        self.frame = sample_rate // 50
        self.voiced = 0
        self.noise = 66.
        self.pending = np.empty(0, dtype=np.int16)

    def feed(self, samples):
        pcm = np.concatenate((self.pending, np.asarray(samples).reshape(-1)))
        usable = len(pcm) // self.frame * self.frame
        self.pending = pcm[usable:].copy()
        for frame in pcm[:usable].astype(np.float32).reshape(-1, self.frame):
            centered = frame - frame.mean()
            rms = float(np.sqrt(np.mean(centered**2)))
            peak = float(np.max(np.abs(centered)))
            crossings = np.count_nonzero(centered[1:] * centered[:-1] < 0) / self.frame
            # Reject narrow impulses and strongly noise-like or DC-only frames.
            if rms > max(112., self.noise * 2.45) and peak < 7 * rms and .012 < crossings < .42:
                self.voiced += 1
            else:
                self.voiced = max(0, self.voiced - 3)
                self.noise = .94 * self.noise + .06 * min(rms, 280.)
            if self.voiced >= 11:
                return True
        return False
