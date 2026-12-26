"""The app's ears: measures drums, bass, synth and hook so beats can be compared by sound.

YouTube beats are heard only while they play in the page. The sound is measured and dropped; just the numbers are kept.
"""
import json
from pathlib import Path

import analyze  # first, because it limits each worker to one CPU thread
import numpy as np

SR, HOP = analyze.SR, 1024
CLIP, WINDOW = 40, 24  # seconds taken around a hook, seconds compared
PARTS = ("drums", "bass", "synth", "hook")
WEIGHTS = {"drums": 0.3, "bass": 0.15, "synth": 0.35, "hook": 0.2}


def loudest(y):
    """The fullest-sounding stretch, so intros aren't compared with drops."""
    size = WINDOW * SR
    if len(y) <= size:
        return y
    starts = range(0, len(y) - size + 1, SR * 2)
    power = np.r_[0, np.cumsum(y.astype(np.float64) ** 2)]
    best = max(starts, key=lambda s: power[s + size] - power[s])
    return y[best:best + size]


def sound(y, whole=False):
    librosa = analyze.sound_tools()
    y = y if whole else loudest(y)
    y = y / (np.sqrt(np.mean(y ** 2)) + 1e-9) * 0.1  # same loudness for every beat
    stft = librosa.stft(y, hop_length=HOP)
    tonal, hits = librosa.decompose.hpss(stft)
    mag, tonal, hits = np.abs(stft), np.abs(tonal), np.abs(hits)
    f = librosa.fft_frequencies(sr=SR)
    total = mag.sum() + 1e-9

    def share(m, low, high):
        return float(m[(f >= low) & (f < high)].sum() / total)

    onset = librosa.onset.onset_strength(y=y, sr=SR, hop_length=512)
    seconds = len(y) / SR
    kick = mag[(f > 30) & (f < 150)].sum(axis=0)
    jump = np.maximum(0, np.diff(kick)) / (kick.mean() + 1e-9)
    drums = [share(hits, 0, 200), share(hits, 200, 2000), share(hits, 2000, 6000), share(hits, 6000, 12000),
             float(np.percentile(onset, 95) / (onset.mean() + 1e-9)), analyze.count_hits(onset) / seconds,
             float(np.percentile(jump, 95))]
    low = mag[(f >= 30) & (f < 200)]
    bass = [share(mag, 20, 60), share(mag, 60, 120), share(mag, 120, 250),
            float(np.percentile(low.sum(axis=0), 20) / (low.sum(axis=0).mean() + 1e-9))]  # held 808 or short thump

    notes = tonal * (f > 250)[:, None]
    mel = librosa.feature.melspectrogram(S=notes ** 2, sr=SR, n_mels=64, fmin=250)
    tone = librosa.feature.mfcc(S=librosa.power_to_db(mel, ref=np.max), n_mfcc=11)[1:]
    bright = (f[:, None] * notes).sum(axis=0) / (notes.sum(axis=0) + 1e-9)
    synth = [*tone.mean(axis=1), float(np.median(bright)) / 100, float(bright.std()) / 100,
             share(tonal, 250, 1000), share(tonal, 1000, 4000), share(tonal, 4000, 11000)]

    chroma = librosa.feature.chroma_stft(S=notes ** 2, sr=SR)
    chroma = chroma / (np.linalg.norm(chroma, axis=0) + 1e-9)
    step = int(SR / HOP / 4) or 1  # quarter-second steps
    c = chroma[:, :chroma.shape[1] // step * step].reshape(12, -1, step).mean(axis=2)
    c = c - c.mean(axis=1, keepdims=True)
    c /= np.linalg.norm(c, axis=0) + 1e-9
    sim = c.T @ c
    repeat = [float(np.diagonal(sim, k).mean()) for k in range(6, c.shape[1] // 2)]
    hook = [max(repeat, default=0.0), float(np.mean(repeat)) if repeat else 0.0,
            float(1 - np.diagonal(sim, 1).mean()),  # how busy the melody is
            float(notes.sum() / (mag[f > 250].sum() + 1e-9)),
            float(np.sort(chroma.mean(axis=1))[-4:].sum() / (chroma.mean(axis=1).sum() + 1e-9))]
    return {k: [round(float(v), 4) for v in vals]
            for k, vals in zip(PARTS, (drums, bass, synth, hook))}


def hear_file(path, start=0.0, clip=CLIP):
    """One of your own songs, around its hook."""
    try:
        y = analyze.decode(path)
    except ValueError:
        return None
    first = int(max(0, min(start - 4, len(y) / SR - clip)) * SR)
    return sound(y[first:first + int(clip * SR)])


def hear_song(song):
    if song.get("auto"):  # the person chose the part, so listen to exactly that
        try:
            y = analyze.decode(song["path"])
        except ValueError:
            return None
        first = int(song["hook_start"] * SR)
        return sound(y[first:first + int(song["hook_length"] * SR)], whole=True)
    return hear_file(song["path"], song["hook_start"])


class Ruler:
    """Turns raw measurements into 0-100 likeness, scaled by how much your own library varies."""

    def __init__(self, sounds):
        self.mid, self.spread, self.typical = {}, {}, {}
        if len(sounds) < 20:  # too few songs to judge by yet, so start from ready-made averages
            ready = json.loads((Path(__file__).parent / "scale.json").read_text(encoding="utf-8"))
            self.mid, self.spread = ({k: np.array(v) for k, v in ready[p].items()} for p in ("mid", "spread"))
            self.typical = ready["typical"]
            return
        for part in PARTS:
            m = np.array([s[part] for s in sounds])
            self.mid[part], self.spread[part] = np.median(m, axis=0), m.std(axis=0) + 1e-6
            z = self.scale(part, m)
            gaps = np.sqrt(((z[:, None] - z[None]) ** 2).mean(axis=2))
            self.typical[part] = float(np.median(gaps[np.triu_indices(len(z), 1)]))

    def scale(self, part, values):
        return np.clip((np.asarray(values) - self.mid[part]) / self.spread[part], -4, 4)

    def compare(self, a, b):
        """100 = the same sound, 50 = as different as two random songs of yours."""
        out = {}
        for part in PARTS:
            gap = float(np.sqrt(np.mean((self.scale(part, a[part]) - self.scale(part, b[part])) ** 2)))
            out[part] = round(100 * 0.5 ** (gap / self.typical[part]))
        out["all"] = round(sum(WEIGHTS[p] * out[p] for p in PARTS), 1)
        return out
