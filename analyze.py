"""Listens to a song and measures its tempo, key, tone and catchiest section."""
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ.setdefault(_name, "1")  # songs run side by side, one core each

import numpy as np

SR = 22050
HOP = 512
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
AUDIO_TYPES = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".mp4", ".webm"}


def sound_tools():
    """librosa, with its one crash-prone compiled helper swapped for the same sum in plain numpy."""
    import librosa
    from librosa.util import utils

    def peaks(x, out=None):
        found = np.zeros(x.shape, dtype=bool)
        found[..., 1:-1] = (x[..., 1:-1] > x[..., :-2]) & (x[..., 1:-1] >= x[..., 2:])
        if out is None:
            return found
        out[...] = found
        return out

    utils._localmax = peaks
    return librosa


def decode(path):
    """Decode any audio file to mono samples with ffmpeg (at most 6 minutes)."""
    ours = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "ffmpeg.exe"  # the packaged app carries its own
    out = subprocess.run(
        [str(ours) if ours.exists() else "ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-t", "360", "-vn",
         "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
        capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    y = np.frombuffer(out.stdout, dtype=np.float32).copy()
    if len(y) < SR * 15:
        raise ValueError("That file is too short or isn't playable audio.")
    return y


def count_hits(onset):
    """Count drum and note hits. (librosa's own onset_detect crashes on some PCs.)"""
    o = onset / (onset.max() + 1e-9)
    around = np.convolve(o, np.ones(9) / 9, mode="same")
    peak = (o[1:-1] > o[:-2]) & (o[1:-1] >= o[2:]) & (o[1:-1] > around[1:-1] + 0.05)
    return int(peak.sum())


def find_tempo(onset, librosa):
    """Rough guess first, then a fine search for the exact speed that fits the whole song."""
    tempo = librosa.feature.tempo(onset_envelope=onset, sr=SR, hop_length=HOP, start_bpm=145) if onset.any() else 0.0
    if not np.any(tempo):
        raise ValueError("That file has no beat in it.")
    rough = float(np.atleast_1d(tempo)[0])
    while rough < 95:
        rough *= 2
    while rough > 195:
        rough /= 2
    o = onset - onset.mean()
    times = np.arange(len(o)) * HOP / SR
    grid = np.arange(rough * 0.94, rough * 1.06, 0.1)
    fit = np.zeros(len(grid))
    for multiple in (1, 2, 4):  # beats, half beats and hi-hat speed must all agree
        waves = np.exp(-2j * np.pi * np.outer(grid / 60 * multiple, times))
        strength = np.abs(waves @ o)
        fit += strength / (strength.max() + 1e-9)
    return round(float(grid[fit.argmax()]))

def find_key(chroma):
    total = chroma.mean(axis=1)
    scores = []
    for i in range(12):
        rolled = np.roll(total, -i)
        scores.append((np.corrcoef(rolled, MAJOR)[0, 1], f"{NOTES[i]} major"))
        scores.append((np.corrcoef(rolled, MINOR)[0, 1], f"{NOTES[i]} minor"))
    return max(scores)[1]


def find_hook(chroma, mfcc, rms, bpm):
    """The hook is the 8-bar part that comes back most while the song is loud."""
    fps = SR / HOP
    block = max(1, int(fps / 2))  # half-second blocks
    n = chroma.shape[1] // block

    def pool(m):
        return m[:, :n * block].reshape(m.shape[0], n, block).mean(axis=2)

    c = pool(chroma)
    c = c - c.mean(axis=1, keepdims=True)
    c /= np.linalg.norm(c, axis=0) + 1e-9
    m = pool(mfcc[1:])
    m = (m - m.mean(axis=1, keepdims=True)) / (m.std(axis=1, keepdims=True) + 1e-9)
    m /= np.linalg.norm(m, axis=0) + 1e-9
    loud = pool(rms[None, :])[0]
    loud = loud / (np.percentile(loud, 95) + 1e-9)
    sim = 0.7 * (c.T @ c) + 0.3 * (m.T @ m)

    win = int(np.clip(round(8 * 4 * 60 / bpm * 2), 16, 40))
    if n < win * 2:
        return 0.0, win / 2, 0.0
    best = (-9.0, 0, 0.0)
    for s in range(0, n - win, 2):
        # How well does this section line up with later or earlier repeats of itself?
        lines = [np.mean(sim[np.arange(s, s + win), np.arange(t, t + win)])
                 for t in range(0, n - win, 1) if abs(t - s) >= win // 2]
        if not lines:
            continue
        repeat = float(np.mean(sorted(lines)[-4:]))
        score = repeat + 0.35 * min(1.0, float(loud[s:s + win].mean()))
        if score > best[0]:
            best = (score, s, repeat)
    return best[1] * block / fps, win * block / fps, best[2]


def analyze(path):
    path = Path(path)
    return {"name": path.stem, "path": str(path), **measure(decode(path))}


def measure(y):
    """Everything worth knowing about a stretch of sound."""
    librosa = sound_tools()
    onset = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    bpm = find_tempo(onset, librosa)
    stft = librosa.stft(y, hop_length=HOP * 2)
    tonal = librosa.decompose.hpss(stft, margin=2.0)[0]
    harmonic = librosa.istft(tonal, hop_length=HOP * 2, length=len(y))
    chroma = librosa.feature.chroma_cqt(y=harmonic, sr=SR, hop_length=HOP)
    mfcc = librosa.feature.mfcc(y=y, sr=SR, hop_length=HOP, n_mfcc=13)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    frames = min(chroma.shape[1], mfcc.shape[1], len(rms))
    chroma, mfcc, rms = chroma[:, :frames], mfcc[:, :frames], rms[:frames]
    start, length, repeat = find_hook(chroma, mfcc, rms, bpm)

    spec = np.abs(stft) ** 2
    freqs = librosa.fft_frequencies(sr=SR)
    bass = float(np.sqrt(spec[freqs < 150]).sum() / np.sqrt(spec).sum())
    bright = float(np.median(librosa.feature.spectral_centroid(y=y, sr=SR, hop_length=HOP)))
    # Melody share is measured above the 808s, which would otherwise drown it out.
    notes = np.abs(tonal) ** 2
    melody = float(notes[freqs > 250].sum() / (spec[freqs > 250].sum() + 1e-9))
    hits = count_hits(onset) / (len(y) / SR)
    return {
        "seconds": round(len(y) / SR),
        "bpm": bpm, "key": find_key(chroma),
        "hook_start": round(start, 1), "hook_length": round(length, 1),
        # Repeats strongly + carried by melody = catchy.
        "hook_score": round(float(np.clip(repeat, 0, 1) * 0.6 + min(1.0, melody * 1.4) * 0.4) * 100),
        "bass": round(bass, 3), "bright": round(bright), "melody": round(melody, 3),
        "hits": round(hits, 2),
        "tone": [round(float(v), 2) for v in np.r_[mfcc.mean(axis=1), mfcc.std(axis=1)]],
    }


def _safe(path):
    try:
        return analyze(path)
    except Exception as err:  # one bad file must not stop the rest
        return {"path": str(path), "error": str(err)}


def vector(song):
    return np.array([song["bass"] * 10, song["bright"] / 400, song["melody"] * 8, song["hits"], *song["tone"]])


def closest_named(song, named, k=4):
    """The titled beats that sound closest to this one, nearest first."""
    named = [n for n in named if n.get("artists") and n["path"] != song["path"]]
    if not named:
        return []
    m = np.array([vector(n) for n in named])
    mean, std = m.mean(axis=0), m.std(axis=0) + 1e-6
    dist = np.linalg.norm((m - mean) / std - (vector(song) - mean) / std, axis=1)
    return [named[i] for i in np.argsort(dist)[:k]]

KNOWN = ["Playboi Carti", "Destroy Lonely", "Ken Carson", "Trippie Redd", "OsamaSon", "Nettspend",
         "1oneam", "Boolymon", "Benji Blue Bills", "Jace!", "iayze", "Pierre Bourne", "Kanye West",
         "Sk8star", "Tezzus", "Yves!", "Clams Casino", "Tana", "Che", "OK", "pz'"]
SCENE = json.loads((Path(__file__).parent / "underground.json").read_text(encoding="utf-8"))
KNOWN += [n for part in ("groups", "crews") for group in SCENE[part].values() for n in group if len(n) > 4 and n not in KNOWN]


def artists_from_title(title):
    """'[FREE] Ken Carson x Destroy Lonely type beat - "oxy"' -> two names."""
    parts = re.split(r"type\s*beat", title, flags=re.I)
    if len(parts) < 2:
        return []
    head = " ".join(parts[:2]) if re.match(r"\s*x\s", parts[1], flags=re.I) else parts[0]
    head = re.sub(r"[\[(_][^\])_]*free[^\])_]*[\])_]", " ", head, flags=re.I)
    found = [(m.start(), k) for k in KNOWN
             if (m := re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", head, flags=re.I))]
    if found:
        return [k for _, k in sorted(found)]
    names = re.split(r"\s+x\s+|\s*\+\s*|\s*&\s*|,", head, flags=re.I)
    return [n for n in (re.sub(r"\s+", " ", n).strip(" -_\"'") for n in names) if 1 < len(n) < 30]

def artists_of_video(title, channel):
    """Who a pasted video is by or made for: a type beat's names, or else "Artist - Song", or an artist's own music channel."""
    found = artists_from_title(title)
    if found or re.search(r"\b(beat|prod|free|instrumental)\b", title.split(" - ")[0], flags=re.I):
        return found
    who = title.split(" - ")[0] if " - " in title else channel[:-8] if channel.endswith(" - Topic") else ""
    names = re.split(r"\s+x\s+|\s*&\s*|,|\s+(?:feat|ft)\b\.?", who, flags=re.I)
    return [n for n in (n.strip(" -_\"'") for n in names) if 1 < len(n) < 30][:4]


def analyze_many(paths, workers=12):
    with ProcessPoolExecutor(workers) as pool:
        return list(pool.map(_safe, paths))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    folders, out = sys.argv[1:-1], sys.argv[-1]
    files = [p for f in folders for p in sorted(Path(f).iterdir())
             if p.suffix.lower() in AUDIO_TYPES - {".mp4", ".webm"} and p.stat().st_size > 1_000_000]
    songs = [s for s in analyze_many(files)]
    bad = [s for s in songs if "error" in s]
    songs = [s for s in songs if "error" not in s]
    for s in songs:
        s["artists"] = artists_from_title(s["name"])
    Path(out).write_text(json.dumps(songs, indent=1, ensure_ascii=False), encoding="utf-8")
    print(len(songs), "studied,", len(bad), "failed", bad[:3])
