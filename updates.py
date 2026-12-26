"""New versions of Beat Finder: look for one, check it is really ours, and put it in place when the person says yes.

The update is one small file on the web. It is signed, so even someone who took over that web address could not
send out a fake. Looking for it is a plain download: nothing about the person is sent.
"""
import base64
import hashlib
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ABOUT = json.loads((HERE / "version.json").read_text(encoding="utf-8"))
ENGINE = int(os.environ.get("BEATFINDER_ENGINE", 1))
FROM = os.environ.get("BEATFINDER_FROM", ABOUT["from"])
KINDS = {".py", ".html", ".json", ".png"}
found = {"when": 0, "news": None}


def genuine(body, signature):
    """RSA signature check (PKCS #1 v1.5, SHA-256) against the key every copy carries."""
    n = int(ABOUT["key"], 16)
    size = (n.bit_length() + 7) // 8
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(body).digest()
    wanted = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    value = int.from_bytes(signature, "big")
    return len(signature) == size and value < n and pow(value, 65537, n).to_bytes(size, "big") == wanted


def look(again=False):
    """The newest version, if it is newer than this one. Asks the web at most every six hours."""
    if not FROM:
        return None
    if again or time.time() - found["when"] > 6 * 3600:
        request = urllib.request.Request(FROM, headers={"Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=20) as r:
            letter = json.loads(r.read(20_000_000))
        body = base64.b64decode(letter["body"])
        if not genuine(body, base64.b64decode(letter["signature"])):
            raise RuntimeError("That update isn't really from Beat Finder, so I left it alone.")
        found.update(when=time.time(), news=json.loads(body))
    news = found["news"]
    return news if news and int(news["version"]) > ABOUT["version"] else None


def tell(news):
    """What the page needs to show."""
    return news and {"version": news["version"], "title": news["title"], "notes": news["notes"],
                     "setup": news["setup"] if int(news["engine"]) > ENGINE else ""}


def put_in_place(data):
    news = look()
    if not news or int(news["engine"]) > ENGINE:
        raise RuntimeError("There's no update to put in right now.")
    place = data / "update"
    fresh = place / str(int(news["version"]))
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    for name, body in news["files"].items():
        if name != Path(name).name or Path(name).suffix not in KINDS:
            raise RuntimeError("That update has something odd in it, so I left it alone.")
        (fresh / name).write_bytes(base64.b64decode(body))
    (place / "trying.txt").unlink(missing_ok=True)
    (place / "before.txt").unlink(missing_ok=True)
    if HERE.parent == place:  # running from an update already, so that is the one to go back to
        (place / "before.txt").write_text(HERE.name)
    (place / "use.txt").write_text(fresh.name)
    for old in place.iterdir():  # keep the one running now, drop anything older
        if old.is_dir() and old != fresh and old != HERE:
            shutil.rmtree(old, ignore_errors=True)


def opened(data):
    """The page came up, so this version works."""
    (data / "update" / "trying.txt").unlink(missing_ok=True)