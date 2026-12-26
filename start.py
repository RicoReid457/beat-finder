"""What Beat Finder.exe runs first: picks the newest version of the app that works, then hands over to it.

An update is only the app's own small files. If one ever fails to open, the version inside the .exe is used instead.
"""
import json
import multiprocessing
import os
import sys
from pathlib import Path

ENGINE = 1  # raise this when an update needs something new inside the .exe, so people are sent to the full setup file

MODULES = ("app", "analyze", "listen", "playing", "search", "updates")


DATA = Path(os.environ.get("BEATFINDER_DATA", Path(sys.executable).parent / "data")) / "update"


def read(name):
    try:
        return (DATA / name).read_text().strip()
    except OSError:
        return ""


def give_up(name):
    """This one doesn't open. Go back to the one before it, or to the one inside the .exe."""
    before = read("before.txt")
    for note in ("use.txt", "trying.txt", "before.txt"):
        (DATA / note).unlink(missing_ok=True)
    if before and before != name:
        (DATA / "use.txt").write_text(before)


def updated():
    """The folder of the newest accepted update that is newer than this .exe and did not fail last time."""
    built_in = json.loads((Path(__file__).parent / "version.json").read_text(encoding="utf-8"))["version"]
    for _ in range(2):
        name = read("use.txt")
        if name and read("trying.txt") == name:  # it never finished opening last time
            give_up(name)
            continue
        if not name.isdigit() or int(name) <= built_in or not (DATA / name / "app.py").exists():
            return None
        (DATA / "trying.txt").write_text(name)  # the app removes this once its page is up
        return DATA / name
    return None


def main():
    os.environ["BEATFINDER_ENGINE"] = str(ENGINE)
    for _ in range(3):
        try:
            newer = updated()
        except Exception:
            newer = None
        if not newer:
            break
        sys.path.insert(0, str(newer))
        try:
            import app
            return app.main()
        except Exception:
            sys.path.remove(str(newer))
            for name in MODULES:
                sys.modules.pop(name, None)
            give_up(newer.name)
    import app
    app.main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()