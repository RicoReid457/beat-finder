"""Beat Finder: a small app that runs only on this PC, in its own window."""
import faulthandler
import hashlib
import io
import json
import mimetypes
import multiprocessing
import os
import random
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import wave
import webbrowser
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

PACKED = getattr(sys, "frozen", False)  # running as Beat Finder.exe
HERE = Path(__file__).resolve().parent
HOME = Path(sys.executable).parent if PACKED else HERE
DATA, SONGS = Path(os.environ.get("BEATFINDER_DATA", HOME / "data")), HOME / "songs"
if PACKED:  # keep the sound tools warmed up between starts, so adding a song is quick
    os.environ.setdefault("NUMBA_CACHE_DIR", str(DATA / "cache"))
    DATA.mkdir(parents=True, exist_ok=True)
    crashes = open(DATA / "crash.txt", "a")  # if it ever crashes hard, this says where
    faulthandler.enable(crashes)
if (DATA / "yt.txt").exists():  # a newer YouTube search, fetched from Settings
    newer = DATA / (DATA / "yt.txt").read_text().strip()
    if (newer / "yt_dlp" / "version.py").exists():
        sys.path.insert(0, str(newer))
        try:
            import yt_dlp
        except Exception:  # a bad update must never stop the app from opening: go back to the built-in one
            sys.path.remove(str(newer))
            for name in [n for n in sys.modules if n.split(".")[0] == "yt_dlp"]:
                del sys.modules[name]

import numpy as np
import yt_dlp.version

import analyze
import listen
import playing
import search
import updates

PORT = int(os.environ.get("BEATFINDER_PORT", 8765))
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
MAX_UPLOAD = 200 * 1024 * 1024
lock = threading.Lock()
SHORT, LONG = 12, 40  # seconds: how small or big a part someone can choose
CLOSE = 58  # by ear: 50 is two random songs, so only build on beats clearly above that


def load(name, default):
    file = DATA / name
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else default


def save(name, value):
    DATA.mkdir(exist_ok=True)
    temp = DATA / (name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(DATA / name)


def song_id(path):
    return hashlib.sha1(str(path).encode()).hexdigest()[:12]


library = {song_id(s["path"]): {**s, "id": song_id(s["path"])} for s in load("library.json", [])}
state = {"picked": [], "liked": [], "seen": [], "nope": [], "followed": [], **load("state.json", {})}
state["picked"] = [i for i in state["picked"] if i in library]
sounds, heard = load("sounds.json", {}), load("heard.json", {})  # your songs, YouTube beats
ears = threading.Lock()
measuring = threading.Lock()  # one sound at a time: the measuring tools crash when two threads load them together
warm = threading.Event()  # nothing may measure sound until the first-ever warm-up is done: two at once crash the app
if not PACKED or (DATA / "cache" / "ready").exists():
    warm.set()
links = {}  # YouTube links pasted since the app opened, waiting to be heard
shown_beats = {}  # beats sent to the page, so a score can be tied to its artist and producer


def learn_sounds():
    """Measure any of your songs the ears have not heard yet."""
    warm.wait()
    with ears:
        missing = [s for i, s in library.items() if i not in sounds and Path(s["path"]).exists()]
        if len(missing) > 4:
            with ProcessPoolExecutor(8) as pool:
                found = list(pool.map(listen.hear_song, missing))
        else:
            with measuring:
                found = [listen.hear_song(s) for s in missing]
        for s, f in zip(missing, found):
            if f:
                sounds[s["id"]] = f
        if missing:
            save("sounds.json", sounds)
        return listen.Ruler([v for i, v in sounds.items() if i in library])


def match(video_id, seconds=None, ruler=None):
    """How alike a heard beat is to the closest of your picked songs."""
    mine = [i for i in state["picked"] if i in sounds]
    if video_id not in heard or not mine:
        return None
    ruler = ruler or learn_sounds()
    score, i = max((ruler.compare(sounds[i], heard[video_id])["all"], i) for i in mine)
    same = score >= 92 and seconds is not None and abs(library[i]["seconds"] - seconds) <= 2
    # Taste: lean toward beats that sound like your saves, away from ones you rejected.
    def nearest(ids):
        return max((ruler.compare(heard[v], heard[video_id])["all"] for v in ids if v in heard and v != video_id), default=0)

    fit = score + 0.3 * max(0, nearest([b["id"] for b in state["liked"]]) - 55)
    fit -= 0.3 * max(0, nearest([n["id"] for n in state["nope"]]) - 55)
    fit += 6 * any(b["id"] == video_id for b in state["liked"])
    return {**ruler.compare(sounds[i], heard[video_id]), "like": library[i]["name"], "same": same,
            "fit": round(max(0, min(100, fit)), 1)}


def learned(ear):
    """Points for artists and producers whose beats keep fitting better (or worse) than the rest."""
    if len(ear) < 5:
        return {}
    middle, totals = float(np.median(list(ear.values()))), {}
    for i, fit in ear.items():
        info = heard[i].get("info") or {}
        for k in (*info.get("names", []), "@" + info.get("channel", "")):
            totals.setdefault(k, []).append(fit - middle)
    totals.pop("@", None)
    return {k: 0.8 * sum(v) / (len(v) + 1) for k, v in totals.items()}  # one lucky beat counts for half


def view(s):
    keep = ("id", "name", "seconds", "bpm", "key", "hook_start", "hook_length", "hook_score")
    return {**{k: s[k] for k in keep}, "video": s.get("video"), "auto": s.get("auto")}


def find_seeds(songs):
    """Start from titled beats you own that sound most like each pick, and from saves that fit them."""
    ruler = learn_sounds()
    named = [s for s in library.values() if s.get("artists") and s["id"] in sounds and not search.is_mainstream(" ".join(s["artists"]))]
    near = {}
    for s in songs:
        if s.get("artists") or s.get("video"):
            near.setdefault(s["path"], {})[s["id"]] = 1.0
        if s["id"] in sounds:
            alike = sorted(((ruler.compare(sounds[s["id"]], sounds[n["id"]])["all"], n["path"]) for n in named if n is not s), reverse=True)
            for score, path in alike[:3]:
                near.setdefault(path, {})[s["id"]] = max(0.4, min(0.95, score / 75))
    uploads = {**load("uploads.json", {}), **{s["path"]: s["video"] for s in library.values() if s.get("video")}}
    missing = [p for p in near if p not in uploads]
    with ThreadPoolExecutor(6) as pool:
        for path, (found, err) in zip(missing, pool.map(
                lambda p: search.attempt(search.find_upload, library[song_id(p)]), missing)):
            if not err:
                uploads[path] = found
    save("uploads.json", uploads)
    seeds = {uploads[p]: c for p, c in near.items() if uploads.get(p)}
    def fits(b):  # a save only steers this search if it sounds like these songs
        return max((ruler.compare(sounds[s["id"]], heard[b["id"]])["all"] for s in songs if s["id"] in sounds), default=0) if b["id"] in heard else 0
    for b in [b for b in state["liked"] if fits(b) >= 55][:4]:
        seeds[b["id"]] = {s["id"]: 0.7 for s in songs}
    return seeds


def lane_of(seeds):
    """Artists your starting beats are named after."""
    uploads = load("uploads.json", {})
    names = [n for s in library.values() if uploads.get(s["path"]) in seeds for n in s.get("artists") or []]
    return names + [n for b in state["liked"] if b["id"] in seeds for n in b.get("names") or []]


def from_scene(count, lean):
    """Underground artists for this search: some of the biggest, some from the crews, some others, turned toward whatever has fitted by ear."""
    rng, big = random.Random(), analyze.SCENE["biggest"]
    alike = analyze.SCENE["crews"]["More like them"]
    crews = list(dict.fromkeys(n for g in analyze.SCENE["crews"].values() for n in g if n not in big and n not in alike))
    rest = [n for g in analyze.SCENE["groups"].values() for n in g if n not in big and n not in crews and n not in alike]
    order = lambda names: sorted(names, key=lambda n: rng.random() * 10 + max(-6, min(6, lean.get(n.lower().strip("!*'"), 0))), reverse=True)
    third = max(1, count // 3)
    return order(big)[:third] + order(crews)[:third] + order(alike)[:third] + order(rest)[:third]


def snapshot():
    songs = sorted(library.values(), key=lambda s: -s["hook_score"])
    return {"version": updates.ABOUT["version"], "library": [view(s) for s in songs], "picked": state["picked"], "liked": state["liked"],
            "known": sorted(set(analyze.KNOWN) | {n for part in ("groups", "crews") for g in analyze.SCENE[part].values() for n in g}, key=str.lower),
            "scene": analyze.SCENE}


DWELL = 8  # seconds a beat must play before it counts
done_titles = set()


def spot_beat():
    """The beat playing anywhere on this PC, or None. Anything that is not a beat is ignored."""
    for p in playing.now_playing():
        name = search.plain(re.sub(r"\.(mp3|m4a|wav|flac|ogg|opus|aac|wma)$", "", p["title"], flags=re.I))
        song = next((s for s in library.values() if name and search.plain(s["name"]) == name), None)
        if name in done_titles:
            continue  # already followed; another player may have a new one
        if song or re.search(r"\b(type beat|beat|instrumental)\b", p["title"], flags=re.I):
            return {"key": name, "title": p["title"], "artist": p["artist"], "song": song}
    return None


def more_like_playing(beat, limit=6):
    """Up to six new beats in the lane of the one being played."""
    song = beat["song"]
    if song:
        target, seeds = song, find_seeds([song])
    else:
        found = search.yt_search(f"{beat['title']} {beat['artist']}", 6)
        want = search.plain(beat["title"])
        best = max(found, key=lambda e: search.SequenceMatcher(None, want, search.plain(e["title"])).ratio(), default=None)
        if not best or search.SequenceMatcher(None, want, search.plain(best["title"])).ratio() < 0.7:
            return []
        target = {"id": best["id"], "name": beat["title"], "key": "C minor",
                  "bpm": search.read_bpm(f"{best['title']} {best.get('description') or ''}") or 145}
        seeds = {best["id"]: {best["id"]: 1.0}}
    beats = search.find_beats([target], seeds, skip=old_beats(), skip_keys=old_keys(), limit=limit,
                              lane=lane_of(seeds) if song else search.names_in(beat["title"]))
    remember(beats)
    return beats


def old_beats():
    """Every beat already put in front of you, wherever it came up."""
    return (state["seen"] + state["followed"] + list(heard) + [b["id"] for b in state["liked"]]
            + [n["id"] for n in state["nope"]] + state.get("blocked", []) + [s["video"] for s in library.values() if s.get("video")])


def old_keys():
    return state.get("seen_keys", []) + [search.same_key(b) for b in state["liked"]]


def remember(beats):
    with lock:
        state["seen"] = list(dict.fromkeys(state["seen"] + [b["id"] for b in beats]))[-3000:]
        state["seen_keys"] = list(dict.fromkeys(state.get("seen_keys", []) + [search.same_key(b) for b in beats]))[-3000:]
        save("state.json", state)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, body, code=200, kind="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")  # YouTube's player needs this
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:
            return self.reply({"error": "no"}, 403)
        url = urlparse(self.path)
        if url.path == "/":
            if not self.headers["Host"].startswith("localhost"):  # YouTube refuses many beats on a bare number address
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{PORT}/")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            return self.reply((HERE / os.environ.get("BEATFINDER_PAGE", "index.html")).read_bytes(), kind="text/html; charset=utf-8")
        if url.path == "/icon.png":
            return self.reply((HERE / "icon.png").read_bytes(), kind="image/png")
        if url.path == "/api/news":  # is there a newer Beat Finder?
            try:
                return self.reply({"news": updates.tell(updates.look("now" in url.query))})
            except RuntimeError as err:
                return self.reply({"error": str(err)}, 400)
            except Exception:
                return self.reply({"error": "I couldn't check. Try again when you're online."}, 400)
        if url.path == "/api/state":
            updates.opened(DATA)
            return self.reply(snapshot())
        if url.path == "/audio":
            return self.audio(parse_qs(url.query).get("id", [""])[0])
        if url.path == "/api/follow":
            return self.follow()
        self.reply({"error": "not found"}, 404)

    def follow(self):
        """Runs only while the page keeps this open: closing the page or the switch ends it."""
        if self.headers.get("Sec-Fetch-Site") != "same-origin":
            return self.reply({"error": "no"}, 403)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def tell(kind, **data):
            self.wfile.write(f"data: {json.dumps({'kind': kind, **data}, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()

        current, since = None, 0.0
        try:
            tell("ready")
            while True:
                try:
                    beat = spot_beat()
                except (ImportError, OSError):
                    return tell("error", text="Windows wouldn't say what is playing, so I can't follow along.")
                key = beat and beat["key"]
                if key != current:
                    current, since = key, time.time()
                if beat and key not in done_titles and time.time() - since >= DWELL:
                    done_titles.add(key)
                    tell("looking", title=beat["title"])
                    found, err = search.attempt(more_like_playing, beat)
                    tell("found", title=beat["title"], beats=self.with_scores(found or []), failed=bool(err))
                tell("ping")
                time.sleep(2)
        except ConnectionError:
            pass  # switched off or page closed

    def audio(self, sid):
        song = library.get(sid)
        if not song or not Path(song["path"]).exists():
            return self.reply({"error": "That song file has moved."}, 404)
        path = Path(song["path"])
        size = path.stat().st_size
        first, last, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m[1] or m[2]):
            code = 206
            if m[1]:
                first, last = int(m[1]), min(int(m[2] or last), last)
            else:
                first = max(0, size - int(m[2]))
            if first > last:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()
        kind = {".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}.get(path.suffix.lower())
        self.send_response(code)
        self.send_header("Content-Type", kind or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        try:
            with path.open("rb") as f:
                f.seek(first)
                left = last - first + 1
                while left > 0 and (chunk := f.read(min(65536, left))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except ConnectionError:
            self.close_connection = True  # the player skipped ahead

    def do_POST(self):
        # The custom header stops other websites from sending commands to this app.
        if self.headers.get("Host") not in HOSTS or self.headers.get("X-Beat-Finder") != "1":
            self.close_connection = True
            return self.reply({"error": "no"}, 403)
        size = int(self.headers.get("Content-Length", 0))
        if size > MAX_UPLOAD:
            self.close_connection = True
            return self.reply({"error": "That file is bigger than 200 MB."}, 413)
        body = self.rfile.read(size)
        try:
            path = urlparse(self.path).path
            if path == "/api/add":
                return self.reply(self.add(unquote(self.headers.get("X-Name", "song")), body))
            if path == "/api/heard":
                return self.reply(self.heard(self.headers.get("X-Id", ""), self.headers.get("X-Seconds", "0"), body))
            if path == "/api/tune":
                return self.reply(self.tune(self.headers.get("X-Id", ""), self.headers.get("X-Start", "0"), body, float(self.headers.get("X-Chosen", "0"))))
            action = {"/api/link": self.link, "/api/part": self.part, "/api/pick": self.pick, "/api/find": self.find, "/api/like": self.like,
                      "/api/more": self.more, "/api/nope": self.nope, "/api/grow": self.grow, "/api/restore": self.restore, "/api/blocked": self.blocked,
                      "/api/forget": self.forget, "/api/update": self.update, "/api/newer": self.newer}.get(path)
            if not action:
                return self.reply({"error": "not found"}, 404)
            self.reply(action(json.loads(body or b"{}")))
        except (ValueError, KeyError, RuntimeError) as err:
            self.reply({"error": str(err)}, 400)
        except ConnectionError:  # the page was closed or reloaded meanwhile
            pass
        except Exception:  # never leave the page hanging, and keep a record of what went wrong
            (DATA / "last problem.txt").write_text(traceback.format_exc(), encoding="utf-8")
            self.reply({"error": "Something went wrong. Try that again."}, 500)

    def add(self, name, body):
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).name).strip(" .") or "song"
        if Path(name).suffix.lower() not in analyze.AUDIO_TYPES:
            raise ValueError("That isn't a song file. Use MP3, M4A, WAV or similar.")
        SONGS.mkdir(exist_ok=True)
        stem, ext = Path(name).stem[:60], Path(name).suffix
        digest = hashlib.sha1(body).hexdigest()[:6]
        path = SONGS / f"{stem} {digest}{ext}"
        path.write_bytes(body)
        try:
            warm.wait()
            with measuring:
                song = analyze.analyze(path)
        except Exception:
            path.unlink(missing_ok=True)
            raise ValueError("I couldn't read that song. It may be too short or damaged.")
        song.update(name=Path(name).stem, artists=analyze.artists_from_title(name), id=song_id(path))
        with lock:
            library[song["id"]] = song
            if song["id"] not in state["picked"]:
                state["picked"].append(song["id"])
            save("library.json", list(library.values()))
            save("state.json", state)
        return snapshot()

    def link(self, q):
        """A pasted YouTube link: look it up, so the page can play it and listen."""
        video_id = str(q["id"])
        if not re.fullmatch(r"[\w-]{11}", video_id):
            raise ValueError("That isn't a YouTube link.")
        found, err = search.attempt(search.yt_video, video_id)
        if err:
            gone = re.search(r"unavailable|private|removed|terminated|not exist|incomplete", err, flags=re.I)
            age = re.search(r"confirm your age|inappropriate", err, flags=re.I)
            raise RuntimeError("That video is gone or private. Try another link." if gone else "That one needs a YouTube sign-in, so I can't play it here. Try another upload of it."
                               if age else "YouTube didn't answer. Check your internet and try again.")
        if not found["seconds"] and not found["live"]:
            raise ValueError("That video is gone or private. Try another link.")
        if found["live"]:
            raise ValueError("That one is live. Use the link of one song.")
        if found["seconds"] < 30:
            raise ValueError("That video is too short to listen to. Use one that's 30 seconds or more.")
        if found["seconds"] > 900:
            raise ValueError("That video is over 15 minutes. Use the link of one song, not a mix.")
        if not found["embed"]:
            raise ValueError("That one only plays on YouTube itself. Try another upload of it.")
        links[video_id] = found
        return found

    def part(self, q):
        """The person chose which part of a song file to go by. (A YouTube song is played again instead, see tune.)"""
        song = library[q["id"]]
        first, last = float(q["from"]), float(q["to"])
        if song.get("video") or not (0 <= first and SHORT - 0.5 <= last - first <= LONG + 0.5 and last <= song["seconds"] + 1):
            raise ValueError(f"Pick a part between {SHORT} and {LONG} seconds long.")
        new = {**song, "auto": song.get("auto") or [song["hook_start"], song["hook_length"]], "hook_start": round(first, 1), "hook_length": round(last - first, 1)}
        warm.wait()
        with measuring:
            ear = listen.hear_song(new)
        if not ear:
            raise ValueError("I couldn't open that song. The file may have moved.")
        self.keep_part(new, ear)
        return snapshot()

    def keep_part(self, song, ear):
        with ears:
            sounds[song["id"]] = ear
            save("sounds.json", sounds)
        with lock:
            library[song["id"]] = song
            if song["id"] not in state["picked"]:
                state["picked"].append(song["id"])
            save("library.json", list(library.values()))
            save("state.json", state)

    def tune(self, video_id, start, body, chosen=0.0):
        """Sound the page heard while a pasted link played. Measured, then forgotten: only the numbers and the link are kept."""
        address = f"https://www.youtube.com/watch?v={video_id}"
        have, info = library.get(song_id(address)), links.get(video_id)
        if not info and not have:
            raise ValueError("Paste that link again.")
        wave = np.frombuffer(body[:len(body) // 4 * 4], dtype="<f4")
        if len(wave) < listen.SR * (SHORT - 3 if chosen else 20) or not np.isfinite(wave).all() or np.sqrt(np.mean(wave ** 2)) < 1e-4:
            raise ValueError("I couldn't hear that one. Turn the volume up a little and try again.")
        warm.wait()
        try:
            with measuring:
                song = {} if have else analyze.measure(wave.copy())
                ear = listen.sound(wave.copy(), whole=bool(chosen))
        except Exception:
            raise ValueError("I couldn't find a beat in that one.")
        first = max(0.0, float(start))
        if have:  # a new part of a song you already have: its speed and key stay
            song = {**have, "auto": have.get("auto") or [have["hook_start"], have["hook_length"]]}
        else:
            song.update(name=info["title"], path=address, video=video_id, seconds=info["seconds"], id=song_id(address),
                        hook_start=round(first + song["hook_start"], 1), artists=analyze.artists_of_video(info["title"], info["channel"]))
            if chosen:
                song["auto"] = [info["start"], min(26, info["seconds"] - info["start"])]
        if chosen:
            song.update(hook_start=round(first, 1), hook_length=round(max(SHORT, min(LONG, chosen)), 1))  # the length that was picked, even if a moment was lost while loading
        self.keep_part(song, ear)
        return snapshot()

    def heard(self, video_id, seconds, body):
        """Sound captured by the page while a beat played. Measured, then forgotten."""
        if not re.fullmatch(r"[\w-]{11}", video_id):
            raise ValueError("Bad video id.")
        wave = np.frombuffer(body[:len(body) // 4 * 4], dtype="<f4")
        if len(wave) < listen.SR * 8 or not np.isfinite(wave).all() or np.sqrt(np.mean(wave ** 2)) < 1e-4:
            raise ValueError("I couldn't hear that one.")
        ruler = learn_sounds()
        with measuring:
            measured = listen.sound(wave.copy())
        beat = shown_beats.get(video_id, {})
        with lock:
            heard[video_id] = {**measured, "info": {k: beat[k] for k in ("names", "channel") if k in beat}}
            save("heard.json", heard)
        return {"match": match(video_id, float(seconds), ruler)}

    def scores(self):
        """Ear scores for every beat heard so far, against the songs picked now."""
        if not heard:
            return {}
        ruler = learn_sounds()
        found = {i: match(i, ruler=ruler) for i in list(heard)}
        return {i: m["fit"] for i, m in found.items() if m and not (m["all"] >= 92)}  # 92+ is your own beat

    def grow(self, q):
        """Called during a listening run: look around whatever has fitted best so far."""
        songs = [library[i] for i in state["picked"]]
        if not songs:
            raise ValueError("Pick at least one song first.")
        ear, rng = self.scores(), random.Random()
        top = [i for i in sorted(ear, key=ear.get, reverse=True) if ear[i] >= CLOSE][:8]  # never build on a miss
        chosen = sorted(top, key=lambda i: -ear[i] - rng.random() * 12)[:4]
        original = find_seeds(songs)
        keep = dict(rng.sample(sorted(original.items()), min(3, len(original))))  # a little of the old, to stay varied
        page = [i for i in q.get("ids", []) if isinstance(i, str)]
        on_page = Counter(n for i in page for n in shown_beats.get(i, {}).get("names", []))
        beats = search.find_beats(
            songs, keep if chosen else original, explore={i: min(1.0, 0.45 + ear[i] / 130) for i in chosen},
            skip=page + old_beats(), skip_keys=old_keys(), nope=self.disliked(), heard=ear, lean=learned(ear),
            hop_count=4, on_page=on_page, most=4, each_time=1, limit=8, lane=lane_of(original), scene=from_scene(3, learned(ear)) if q.get("scene", True) else ())
        remember(beats)
        return {"beats": self.with_scores(beats), "from": [shown_beats[i]["title"] for i in chosen if i in shown_beats]}

    def pick(self, q):
        with lock:
            if q["id"] not in library:
                raise ValueError("I can't find that song.")
            state["picked"] = [i for i in state["picked"] if i != q["id"]] + ([q["id"]] if q["on"] else [])
            save("state.json", state)
        return snapshot()

    def find(self, q):
        songs = [library[i] for i in state["picked"]]
        if not songs:
            raise ValueError("Pick at least one song first.")
        styles = [str(s).strip()[:40] for s in q.get("styles", []) if str(s).strip()][:6]
        crews = {f"{name} crew": names for name, names in analyze.SCENE["crews"].items()}
        styles = list(dict.fromkeys(n for s in styles for n in crews.get(s, [s])))
        fresh = bool(q.get("fresh"))
        # Only wander outward from beats that were really heard to fit. Never from ones merely shown.
        ear = self.scores()
        best = [i for i in sorted(ear, key=ear.get, reverse=True) if ear[i] >= CLOSE][:5]
        explore = {i: min(1.0, 0.45 + ear[i] / 130) for i in best}
        seeds = find_seeds(songs)
        broad = 6 if seeds or explore else 18  # a first song with no artist in its name gives nothing to start from, so cast wider
        beats = search.find_beats(songs, seeds, styles, limit=34, lane=lane_of(seeds), explore=explore,  # a few spare, as some will not play
                                  skip=old_beats() if fresh else self.rejected(),
                                  skip_keys=old_keys() if fresh else (), nope=self.disliked(), heard=ear,
                                  lean=learned(ear), scene=() if styles or not q.get("scene", True) else from_scene(broad, learned(ear)))
        return self.shown(beats)

    def more(self, q):
        """Beats like one result: start only from it, and match its speed."""
        b = q["beat"]
        if not re.fullmatch(r"[\w-]{11}", b["id"]):
            raise ValueError("Bad video id.")
        nearest = library.get(b.get("like_id")) or next(iter(library.values()))
        target = {"id": b["id"], "name": str(b["title"])[:120], "bpm": b.get("bpm") or nearest["bpm"],
                  "key": b.get("key") or nearest["key"]}
        beats = search.find_beats([target], {b["id"]: {b["id"]: 1.0}}, skip=old_beats(), skip_keys=old_keys(), limit=12,
                                  lane=b.get("names") or search.names_in(str(b["title"])))
        return self.shown(beats)

    def nope(self, q):
        b = q["beat"]
        with lock:
            state["nope"] = [n for n in state["nope"] if n["id"] != b["id"]]
            if q.get("on", True):
                state["nope"].insert(0, {"id": str(b["id"]), "names": [str(n) for n in b.get("names", [])]})
                state["nope"] = state["nope"][:300]
            save("state.json", state)
        return {}

    def restore(self, q):
        """Beats the page kept from last time: remember them again and refresh their scores."""
        beats = {}
        for b in q.get("beats", [])[:250]:
            if isinstance(b, dict) and re.fullmatch(r"[\w-]{11}", str(b.get("id"))) and isinstance(b.get("title"), str):
                beats[b["id"]] = {**b, "names": [str(n) for n in b.get("names") or []], "channel": str(b.get("channel") or ""),
                                  "seconds": float(b.get("seconds") or 0)}
        remember(list(beats.values()))
        gone = set(self.rejected())
        return {"beats": self.with_scores([b for i, b in beats.items() if i not in gone])}

    def forget(self, q):
        """Settings: start one kind of memory over. Your songs and saves are never touched here."""
        global heard
        with lock:
            if q["what"] == "shown":
                state["seen"], state["seen_keys"], state["followed"] = [], [], []
            elif q["what"] == "nope":
                state["nope"] = []
            elif q["what"] == "scores":
                heard = {}
                save("heard.json", heard)
            else:
                raise ValueError("I don't know that one.")
            save("state.json", state)
        return {}

    def update(self, q):
        """YouTube changes often. Fetch the newest yt-dlp from its official home, check it, and use it from the next start."""
        number = lambda v: tuple(int(n) for n in re.findall(r"\d+", v))
        try:
            with urllib.request.urlopen("https://pypi.org/pypi/yt-dlp/json", timeout=15) as r:
                info = json.load(r)
            newest = info["info"]["version"]
            have = (DATA / "yt.txt").read_text().strip()[3:] if (DATA / "yt.txt").exists() else yt_dlp.version.__version__
            if number(newest) <= max(number(have), number(yt_dlp.version.__version__)):
                return {"text": "YouTube search is up to date. To update the app itself, use Beat Finder updates."}
            wheel = next(f for f in info["urls"] if f["filename"].endswith("-none-any.whl"))
            with urllib.request.urlopen(wheel["url"], timeout=60) as r:
                body = r.read()
        except (OSError, ValueError, StopIteration, KeyError):
            raise RuntimeError("I couldn't check for an update. Try again when you're online.")
        if hashlib.sha256(body).hexdigest() != wheel["digests"]["sha256"]:
            raise RuntimeError("The update didn't arrive in one piece, so I left things as they were. Try again.")
        folder = DATA / f"yt-{newest}"
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            z.extractall(folder)
        (DATA / "yt.txt").write_text(folder.name)
        return {"text": "Updated. Close Beat Finder and open it again to use it."}

    def newer(self, q):
        """The person pressed Update: put the new version in, then come back as it while the window stays open."""
        updates.put_in_place(DATA)
        threading.Timer(0.7, restart).start()
        return {}

    def rejected(self):
        return [n["id"] for n in state["nope"]] + state.get("blocked", [])

    def blocked(self, q):
        """Beats the page found will not play outside YouTube: never bring them up again."""
        ids = [i for i in q["ids"][:300] if isinstance(i, str) and re.fullmatch(r"[\w-]{11}", i)]
        with lock:
            state["blocked"] = list(dict.fromkeys(state.get("blocked", []) + ids))[-3000:]
            save("state.json", state)
        return {}

    def disliked(self):
        """An artist only counts against a beat after two rejections and no saves."""
        votes = Counter(n for x in state["nope"] for n in x["names"])
        votes.subtract(n for b in state["liked"] for n in b.get("names", []) * 2)
        return [n for n, v in votes.items() if v >= 2]

    def shown(self, beats):
        remember(beats)
        return {"beats": self.with_scores(beats)}

    def with_scores(self, beats):
        ruler = learn_sounds() if any(b["id"] in heard for b in beats) else None
        shown_beats.update({b["id"]: b for b in beats})
        return [{**b, "match": match(b["id"], b["seconds"], ruler)} for b in beats]

    def like(self, q):
        beat = q["beat"]
        if not re.fullmatch(r"[\w-]{11}", beat["id"]):
            raise ValueError("Bad video id.")
        with lock:
            state["liked"] = [b for b in state["liked"] if b["id"] != beat["id"]]
            if q["on"]:
                state["liked"].insert(0, beat)
            save("state.json", state)
        return {"liked": state["liked"]}


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows, reuse would let two copies run at once
    daemon_threads = True


def open_window(address):
    """Open the app in its own window. Returns that window's process, or None if only a normal browser tab was possible."""
    places = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for browser in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
        for place in places:
            exe = Path(place) / browser
            if place and exe.exists():
                return subprocess.Popen([str(exe), f"--app={address}", f"--user-data-dir={DATA / 'window'}", "--window-size=1360,900",
                                         "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                                         "--autoplay-policy=no-user-gesture-required", *os.environ.get("BEATFINDER_WINDOW", "").split()])
    webbrowser.open(address)
    return None


def warm_up():
    """The very first song would take three times as long, so get the slow part done with a made-up beat."""
    if warm.is_set():
        return
    ready = DATA / "cache" / "ready"
    practice = DATA / "practice.wav"
    try:
        t = np.arange(analyze.SR * 40) / analyze.SR
        beat = np.sin(2 * np.pi * 220 * t) * 0.3 + np.random.default_rng(1).normal(0, 0.4, len(t)) * (t % 0.43 < 0.05)
        with wave.open(str(practice), "wb") as w:
            w.setparams((1, 2, analyze.SR, 0, "NONE", ""))
            w.writeframes((np.clip(beat, -1, 1) * 32000).astype("<i2").tobytes())
        list(analyze.analyze_many([practice]))
        listen.hear_file(practice)
        ready.parent.mkdir(exist_ok=True)
        ready.touch()
    except Exception:  # only a head start, so never let it matter
        pass
    finally:
        warm.set()
    practice.unlink(missing_ok=True)


def restart():
    with lock:  # never stop halfway through saving
        for helper in multiprocessing.active_children():
            helper.kill()
        if PACKED:
            subprocess.Popen([sys.executable, "--come-back"], cwd=HOME, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        os._exit(0)


def is_us(address):
    try:
        with urllib.request.urlopen(address + "/", timeout=5) as r:
            return b"<title>Beat Finder</title>" in r.read(4000)
    except OSError:
        return False


def wait_for_close(window):
    """Until every Beat Finder window is shut. Chrome holds this file for as long as one is open."""
    if window:
        window.wait()
    time.sleep(1)
    while (DATA / "window" / "lockfile").exists():
        time.sleep(1)


def main():
    address = f"http://localhost:{PORT}"
    DATA.mkdir(parents=True, exist_ok=True)
    back = "--come-back" in sys.argv  # an update just went in, and the window is still open
    try:
        for _ in range(40 if back else 0):  # the old version may need a moment to let go
            try:
                server = Server(("127.0.0.1", PORT), Handler)
                break
            except OSError:
                time.sleep(0.25)
        else:
            server = Server(("127.0.0.1", PORT), Handler)
    except OSError:  # already open: just show it
        if is_us(address):
            open_window(address)
        else:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "Another program is using the spot Beat Finder needs. Restart your PC and open Beat Finder again.", "Beat Finder", 0x30)
        return
    if PACKED:
        threading.Thread(target=warm_up, daemon=True).start()
    if "--no-browser" in sys.argv:
        print(f"Beat Finder is running at {address}")
        return server.serve_forever()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    window = None if back else open_window(address)
    wait_for_close(window) if window or back else threading.Event().wait()
    with lock:  # never quit halfway through saving
        for helper in multiprocessing.active_children():
            helper.kill()
        os._exit(0)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()