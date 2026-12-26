"""Finds beats on YouTube and scores them against your songs. Nothing is downloaded."""
import math
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import yt_dlp

from analyze import NOTES

FLATS = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#", "Cb": "B", "Fb": "E", "E#": "F", "B#": "C"}
QUIET = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 12, "retries": 1}
_details, _mixes = {}, {}


def read_bpm(text):
    for pattern in (r"(?<!\d)(\d{2,3})(?:\.\d+)?\s*bpm", r"(?:bpm|tempo)\s*[:=\-–|➜]*\s*(\d{2,3})(?!\d)"):
        for m in re.finditer(pattern, text, flags=re.I):
            if 60 <= int(m.group(1)) <= 220:
                return int(m.group(1))
    return None


def read_key(text):
    # Capital letter needed, so words like "am" are not read as a key.
    m = re.search(r"(?<![A-Za-z#])([A-G])\s?(#|♯|b(?![a-z])|♭|[Ss]harp|[Ff]lat)?\s?"
                  r"((?i:major|maj|minor|min)|m)(?![A-Za-z])", text)
    if not m:
        return None
    accidental = {"♯": "#", "sharp": "#", "♭": "b", "flat": "b"}.get((m.group(2) or "").lower(), m.group(2) or "")
    note = m.group(1) + accidental
    note = FLATS.get(note, note)
    mode = "major" if m.group(3).lower().startswith("maj") else "minor"
    return f"{note} {mode}" if note in NOTES else None


def tempo_fit(a, b, reach=0.08):
    """1 = same speed, 0 = 8% (or `reach`) or more apart. Half and double speed count as the same."""
    gap = min(abs(a * f / b - 1) for f in (0.5, 1, 2))
    return max(0.0, 1 - gap / reach)


def key_fit(a, b):
    (n1, m1), (n2, m2) = a.split(), b.split()
    if a == b:
        return 1.0
    i, j = NOTES.index(n1), NOTES.index(n2)
    if m1 != m2:
        major, minor = (i, j) if m1 == "major" else (j, i)
        return 0.85 if (minor + 3) % 12 == major else 0.4 if i == j else 0.0
    return 0.5 if (i - j) % 12 in (5, 7) else 0.0


def yt_search(query, count=20):
    with yt_dlp.YoutubeDL({**QUIET, "extract_flat": True}) as y:
        return y.extract_info(f"ytsearch{count}:{query}", download=False)["entries"]


def yt_details(video_id):
    if video_id not in _details:
        with yt_dlp.YoutubeDL({**QUIET, "ignore_no_formats_error": True}) as y:
            d = y.extract_info(video_id, download=False)
        _details[video_id] = {"text": d.get("description") or "", "embed": d.get("playable_in_embed") is not False}
    return _details[video_id]


def yt_video(video_id):
    """What the page needs to play one pasted video and listen to its best part."""
    with yt_dlp.YoutubeDL({**QUIET, "ignore_no_formats_error": True}) as y:
        d = y.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    seconds = int(d.get("duration") or 0)
    return {"id": video_id, "title": (d.get("title") or "YouTube song")[:120], "channel": d.get("channel") or d.get("uploader") or "",
            "seconds": seconds, "live": bool(d.get("is_live")) or d.get("live_status") == "is_upcoming",
            "embed": d.get("playable_in_embed") is not False, "start": best_part(d.get("heatmap"), seconds)}


def best_part(heat, seconds, clip=26):
    """Where to start listening: the part people replay most, if YouTube knows it, or else a quarter in."""
    last = max(0, seconds - clip - 3)
    spots = [s for s in range(int(seconds * 0.06), last + 1, 2)]  # the first moments always look popular
    if not heat or not spots:
        return min(int(seconds * 0.25), last)
    return max(spots, key=lambda s: sum(h["value"] * max(0, min(h["end_time"], s + clip) - max(h["start_time"], s)) for h in heat))


def attempt(fn, *args):
    try:
        return fn(*args), None
    except Exception as err:
        return None, str(err)


def looks_like_beat(e):
    title = (e.get("title") or "").lower()
    return (re.search(r"\b(beat|instrumental|prod)\b", title) and 60 <= (e.get("duration") or 0) <= 420
            and not re.search(r"tutorial|how to|making a|reaction|playlist|\bmix\b|beat ?tape", title))


def yt_mix(video_id, count=40):
    """YouTube's own 'mix': what its listeners play alongside this video."""
    if video_id not in _mixes:
        with yt_dlp.YoutubeDL({**QUIET, "extract_flat": True, "playlistend": count}) as y:
            found = y.extract_info(f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}", download=False)
        _mixes[video_id] = [e for e in found.get("entries") or [] if e and e["id"] != video_id]
    return _mixes[video_id]


def plain(text):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\b\d{3,4}p\b|\[medium\]", "", text.lower())).strip()


def find_upload(song):
    """The YouTube upload of a titled beat: close title and nearly the same length."""
    best = (0.6, None)
    query = re.sub(r"\b\d{3,4}p\b|\[medium\]|[_＂\"+|]", " ", song["name"])
    for e in yt_search(query, 6):
        alike = SequenceMatcher(None, plain(song["name"]), plain(e["title"])).ratio()
        if alike > best[0] and abs((e.get("duration") or 0) - song["seconds"]) <= 3:
            best = (alike, e["id"])
    return best[1]


def names_in(title):
    """Every artist named in a beat's title, in one plain spelling, for counting repeats."""
    head = re.split(r"type\s*beat|instrumental", title, flags=re.I)[0]
    head = re.sub(r"[\[(*][^\])*]*[\])*]|\bfree\b( for (non ?)?profit)?|\bsold\b", " ", head, flags=re.I)
    names = [re.sub(r"[^a-z0-9 ]", "", n.lower().replace("$", "s").replace("ø", "o")).strip()
             for n in re.split(r"\s+x\s+|[+&/,|]|\s-\s", head, flags=re.I)]
    names = [re.sub(r"\b(sample|sampled|dark|melodic|hard)$", "", n).strip() for n in names]
    return list(dict.fromkeys(n for n in names if 1 < len(n) < 28))


# YouTube mixes drift toward big names. These rank last unless you ask for them.
MAINSTREAM = ("drake", "travis scott", "don toliver", "j cole", "kendrick", "21 savage", "future",
              "kanye", "asap rocky", "logic", "jid", "juice wrld", "lil baby", "metro boomin", "kid cudi",
              "joji", "the weeknd", "tyler", "eminem", "post malone", "lil durk", "nba youngboy", "roddy ricch",
              "kodak black", "lil wayne", "russ", "joey badass", "mac miller", "baby keem", "polo g", "rod wave",
              "a boogie", "bryson tiller", "sza", "brent faiyaz", "central cee", "pop smoke", "dababy", "gorillaz")


def is_mainstream(title):
    words = f" {plain(title.replace(chr(36), chr(115)))} ".replace(" a ap ", " asap ")
    return any(f" {name} " in words for name in MAINSTREAM)


def same_key(b):
    """Two uploads of one beat share this: the beat's own name plus its artists, or else title plus channel."""
    name = re.search(r"[\"\u201c\u201d]([^\"\u201c\u201d]{2,})[\"\u201c\u201d]", b["title"])
    names = b.get("names") or names_in(b["title"])
    if name and names and plain(name[1]):
        return "|".join([plain(name[1]), *sorted(n.lower() for n in names)])
    return plain(b["title"]) + "|" + (b.get("channel") or "").lower()


def is_by(artist, names):
    """Whether a beat is made for this artist, by whole name, so OK does not match smoke."""
    k = re.sub(r"[^a-z0-9 ]", "", artist.lower().replace("$", "s").replace("ø", "o")).strip()
    return any(n == k or n.startswith(k + " ") or n.endswith(" " + k) for n in names)


def find_beats(songs, seeds, styles=(), skip=(), nope=(), explore=None, heard=None, limit=30,
               lean=None, hop_count=10, on_page=(), most=2, each_time=99, skip_keys=(), lane=(), scene=()):
    """songs: your picks. seeds: {video_id: {song_id: closeness 0..1}} for beats known to be your taste."""
    heard = heard or {}  # {video_id: how well it fitted by ear, 0-100}
    lean = lean or {}  # {artist or @producer: points learned from listening}
    explore = explore or {}  # {video_id: closeness 0..1} extra starting beats
    # scene: underground artists to bring in this time. Every third beat comes from them.
    skip, nope, styles = set(skip) | set(seeds), set(nope), [s.lower() for s in styles]
    rng = random.Random()
    beats, answered = {}, 0
    lane, together = {n.lower() for n in lane}, Counter()  # artists in the same lane as your songs

    def take(entries, closeness):
        for e in entries or []:
            if e["id"] in skip or not looks_like_beat(e):
                continue
            b = beats.setdefault(e["id"], {
                "id": e["id"], "title": e["title"], "channel": e.get("channel") or e.get("uploader") or "",
                "views": e.get("view_count") or 0, "seconds": int(e["duration"]),
                "names": names_in(e["title"]), "near": {}, "votes": 0, "scene": False, "luck": rng.random() * 6, "bpm": None, "key": None})
            b["votes"] += 1
            for sid, c in closeness.items():
                b["near"][sid] = max(c, b["near"].get(sid, 0)) + (0.1 if sid in b["near"] else 0)
            text = f"{e['title']} {e.get('description') or ''}"
            b["bpm"], b["key"] = b["bpm"] or read_bpm(text), b["key"] or read_key(text)

    with ThreadPoolExecutor(8) as pool:
        # 1. What sits next to beats you already like.
        starts = {**{v: {s["id"]: c for s in songs} for v, c in explore.items()}, **seeds}
        for (entries, _), closeness in zip(pool.map(lambda v: attempt(yt_mix, v), starts), starts.values()):
            answered += entries is not None
            take(entries, closeness)
            together.update({n.lower() for e in entries or [] for n in names_in(e["title"])})
        # An artist who keeps turning up beside your beats is in the lane too.
        home = set(lane)
        given = [n for n in lane if not is_mainstream(n)]
        lane |= {n for n, times in together.items() if times >= (4 if len(starts) > 3 else 2)}
        close = lambda b: b["votes"] >= 2 or bool(lane & {n.lower() for n in b["names"]})
        # 2. One step further out, from the closest finds, each by a different artist.
        hops, used = {}, set()
        calm = [b for b in beats.values() if close(b) and (styles or not is_mainstream(b["title"]))]
        for b in sorted(calm, key=lambda b: -max(b["near"].values()) - rng.random() * 0.4):
            if len(hops) < hop_count and b["names"] and not used & set(b["names"]) and not nope & set(b["names"]):
                used |= set(b["names"])
                hops[b["id"]] = {sid: 0.65 * min(1, c) for sid, c in b["near"].items()}
        # 3. If you named artists, search for them too.
        queries = [f"{n} type beat" for n in (styles if len(styles) <= 8 else rng.sample(styles, 8))]
        asked = [(yt_mix, v, c) for v, c in hops.items()]
        if not styles:  # fresh beats made for artists your own songs are named after
            asked += [(lambda q: yt_search(q, 30), f"{n} type beat", {s["id"]: 0.6 for s in songs})
                      for n in rng.sample(sorted(given), min(6, len(given)))]
            asked += [(lambda q: yt_search(q, 30), f"{n} type beat", {s["id"]: 0.5 for s in songs}) for n in scene]
        asked += [(lambda q: yt_search(q, 50), q, {s["id"]: 0.7 for s in songs}) for q in queries]
        for (entries, _), (_, _, closeness) in zip(pool.map(lambda a: attempt(a[0], a[1]), asked), asked):
            answered += entries is not None
            take(entries, closeness)
    if not answered:
        raise RuntimeError("YouTube didn't answer. Check your internet and try again.")

    def rate(b, s):
        # Sitting near beats you like matters most. Speed only breaks ties, and key is ignored.
        near = min(1.4, b["near"].get(s["id"], 0)) / 1.4
        speed = tempo_fit(b["bpm"], s["bpm"], 0.25) if b["bpm"] else 0.5
        total = 85 * near + 15 * speed + 30 * bool(home & {n.lower() for n in b["names"]}) + 8 * min(2, b["votes"] - 1)
        if not styles and is_mainstream(b["title"]):
            total -= 60
        if b["id"] in heard:
            total += heard[b["id"]] - 55  # real listening beats guessing
        learned = [lean[k] for k in (*b["names"], "@" + b["channel"]) if k in lean]
        total += max(-20, min(20, sum(learned)))
        return total - 30 * bool(nope & set(b["names"])) + b["luck"]

    for b in beats.values():
        b["scene"] = any(is_by(n, b["names"]) for n in scene)
    if styles:
        beats = {i: b for i, b in beats.items() if any(is_by(st, b["names"]) for st in styles)}
    else:
        beats = {i: b for i, b in beats.items() if (close(b) or b["scene"]) and not is_mainstream(b["title"])}
    shortlist, taken = [], set(skip_keys)
    for b in sorted(beats.values(), key=lambda b: -b["views"]):  # of two uploads, keep the better known
        key = same_key(b)
        if key not in taken:
            taken.add(key)
            shortlist.append(b)

    # 3. Your songs take turns choosing, and no artist or producer may take over.
    out, artists, added, channels = [], Counter(on_page), Counter(), Counter()
    most = math.ceil(limit / len(styles)) + 2 if len(styles) > 1 else 99 if styles else most  # several artists share the page
    for turn in range(limit * 2):
        if len(out) >= limit:
            break
        s = songs[turn % len(songs)]
        open_ = [b for b in shortlist if channels[b["channel"]] < 2 and all(artists[n] < most and added[n] < each_time for n in b["names"])]
        if not open_:
            break
        from_scene = [b for b in open_ if b["scene"]] if turn % 3 == 2 else []
        # From the scene, lean toward beats people really play.
        b = max(from_scene, key=lambda b: rate(b, s) + 6 * math.log10(b["views"] + 10)) if from_scene else max(open_, key=lambda b: rate(b, s))
        shortlist.remove(b)
        artists.update(b["names"])
        added.update(b["names"])
        channels[b["channel"]] += 1
        out.append({**{k: b[k] for k in ("id", "title", "channel", "views", "seconds", "bpm", "key", "names")},
                    "like": s["name"], "like_id": s["id"], "guess": round(rate(b, s))})
    return out
