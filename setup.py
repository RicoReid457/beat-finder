"""Beat Finder Setup: copies the app into place, adds shortcuts, and can take it all away again.

Beat Finder Setup.exe            install or update
Beat Finder Setup.exe --quiet    the same without a window
Uninstall.exe is a small build of this same file without the app inside.
"""
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import uuid
import winreg
import zipfile
from pathlib import Path

NAME = "Beat Finder"
INSIDE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
PAYLOAD = INSIDE / "app.zip"
KEY = os.environ.get("BEATFINDER_KEY", r"Software\Microsoft\Windows\CurrentVersion\Uninstall\BeatFinder")
OURS = ("_internal", "Licenses", "Beat Finder.exe")  # everything else in the folder belongs to the person
HIDDEN = subprocess.CREATE_NO_WINDOW


def place():
    """Update a copy that is already here, or else use the normal spot for apps."""
    if os.environ.get("BEATFINDER_TO"):
        return Path(os.environ["BEATFINDER_TO"])
    first = Path.home() / NAME
    if (first / "Beat Finder.exe").exists():
        return first
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / NAME


def shortcut(file, target=None):
    """Write a shortcut, or read where one points. Asks Windows directly, so names in any language work."""
    ole, wide = ctypes.windll.ole32, ctypes.c_wchar_p
    ole.CoInitialize(None)
    guid = lambda text: (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)

    def do(thing, slot, *args, kinds=()):
        table = ctypes.cast(ctypes.cast(thing, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        result = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)(table[slot])(thing, *args)
        if result < 0:
            raise OSError(f"shortcut step {slot} failed: {result & 0xffffffff:x}")

    link, disk = ctypes.c_void_p(), ctypes.c_void_p()
    if ole.CoCreateInstance(guid("00021401-0000-0000-C000-000000000046"), None, 1, guid("000214F9-0000-0000-C000-000000000046"), ctypes.byref(link)):
        raise OSError("no shortcuts on this PC")
    do(link, 0, guid("0000010b-0000-0000-C000-000000000046"), ctypes.byref(disk), kinds=(ctypes.c_void_p, ctypes.c_void_p))
    try:
        if target is None:
            do(disk, 5, str(file), 0, kinds=(wide, ctypes.c_ulong))
            text = ctypes.create_unicode_buffer(1024)
            do(link, 3, text, 1024, None, 4, kinds=(wide, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong))
            return text.value
        do(link, 20, str(target), kinds=(wide,))
        do(link, 9, str(target.parent), kinds=(wide,))
        do(link, 7, "Finds new beats that hit like your beats", kinds=(wide,))
        do(link, 17, str(target), 0, kinds=(wide, ctypes.c_int))
        do(disk, 6, str(file), 1, kinds=(wide, ctypes.c_int))
    finally:
        for thing in (disk, link):
            do(thing, 2)


def shortcuts(target=None):
    """Make (or, without a target, remove) the Desktop and Start menu icons."""
    spots = [s for s in os.environ.get("BF_SPOTS", "").split(";") if s]
    for folder in () if spots else ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "A77F5D77-2E2B-44C3-A6A2-ABA601054A51"):
        found = ctypes.c_wchar_p()
        if not ctypes.windll.shell32.SHGetKnownFolderPath((ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(folder).bytes_le), 0, None, ctypes.byref(found)):
            spots.append(found.value)
    for spot in spots:
        file = Path(spot) / "Beat Finder.lnk"
        try:
            if target:
                shortcut(file, target)
            elif file.exists() and Path(shortcut(file)) == Path(sys.executable).parent / "Beat Finder.exe":
                file.unlink()
        except OSError:  # a missing icon should not spoil the whole install
            pass

def running(folder):
    """Windows refuses to rename a program that is open."""
    exe = folder / "Beat Finder.exe"
    if not exe.exists():
        return False
    try:
        exe.rename(exe.with_suffix(".tmp"))
        exe.with_suffix(".tmp").rename(exe)
        return False
    except OSError:
        return True


def install(progress=lambda part: None):
    to = place()
    if running(to):
        raise RuntimeError("Beat Finder is open. Close it, then press Try again.")
    with zipfile.ZipFile(PAYLOAD) as z:
        files = z.infolist()
        total, done = sum(f.file_size for f in files), 0
        to.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(to).free < total * 1.3:
            raise RuntimeError("There isn't enough space. Free up about 1 GB and try again.")
        fresh = to / "new version"
        shutil.rmtree(fresh, ignore_errors=True)
        for f in files:  # unpack beside the old one, so a failure halfway leaves the old one working
            z.extract(f, fresh)
            done += f.file_size
            progress(done / total)
    for name in OURS:
        old = to / name
        if old.is_dir():
            shutil.rmtree(old)
        elif old.exists():
            old.unlink()
        (fresh / name).rename(old)
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copy2(INSIDE / "Uninstall.exe", to / "Uninstall.exe")
    exe = to / "Beat Finder.exe"
    shortcuts(exe)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
        for name, value in {"DisplayName": NAME, "DisplayIcon": str(exe), "InstallLocation": str(to), "Publisher": NAME,
                            "UninstallString": f'"{to / "Uninstall.exe"}"', "DisplayVersion": "1.0"}.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, total // 1024)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1)
    return exe


def ask(text, flags):
    return ctypes.windll.user32.MessageBoxW(None, text, NAME, flags | 0x40000)


def uninstall(quiet=False):
    """Only ever touches our own files, and the person's songs and saves only if they say so."""
    home = Path(sys.executable).parent
    if not (home / "Beat Finder.exe").exists() or not (home / "_internal").is_dir():
        return ask("Beat Finder isn't in this folder, so there is nothing to remove.", 0x40)
    if not quiet and ask("Remove Beat Finder from this PC?", 0x24) != 6:
        return
    while running(home):
        if quiet or ask("Beat Finder is open. Close it, then press Retry.", 0x35) != 4:
            return
    mine = [home / n for n in ("data", "songs") if (home / n).exists()]
    if mine and not quiet and ask("Delete your saved beats, scores and added songs too?\n\nPress No to keep them for next time.", 0x124) == 6:
        for folder in mine:
            shutil.rmtree(folder, ignore_errors=True)
    for name in OURS:
        thing = home / name
        shutil.rmtree(thing, ignore_errors=True) if thing.is_dir() else thing.unlink(missing_ok=True)
    shortcuts()
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY)
    except OSError:
        pass
    if not quiet:
        ask("Beat Finder is gone. Thanks for listening!", 0x40)
    # A program cannot delete itself, so a tiny helper does it a moment later. rmdir only removes the folder if it is empty.
    subprocess.Popen('cmd /c ping -n 4 127.0.0.1 >nul & del "%BF_ME%" & rmdir "%BF_HOME%"', creationflags=HIDDEN, cwd=os.environ["TEMP"],
                     env={**os.environ, "BF_ME": sys.executable, "BF_HOME": str(home)})


def window():
    import tkinter as tk
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    zoom = root.winfo_fpixels("1i") / 96
    px = lambda n: int(n * zoom)
    red, ink = "#ff2e2e", "#120c0c"
    root.title(NAME + " Setup")
    root.configure(bg=red)
    root.resizable(False, False)
    root.iconbitmap(str(INSIDE / "icon.ico"))
    wide, high = px(520), px(400)
    root.geometry(f"{wide}x{high}+{(root.winfo_screenwidth() - wide) // 2}+{(root.winfo_screenheight() - high) // 2}")
    disc = tk.PhotoImage(file=str(INSIDE / "icon.png")).subsample(max(1, round(4 / zoom)))
    tk.Label(root, image=disc, bg=red).pack(pady=(px(26), px(6)))
    tk.Label(root, text=NAME, font=("Impact", 40), bg=red, fg=ink).pack()
    updating = (place() / "Beat Finder.exe").exists()
    note = tk.Label(root, text="Updates the app. Your songs and saves stay." if updating else "New beats that hit like your beats.",
                    font=("Segoe UI Semibold", 12), bg=red, fg=ink, wraplength=px(460))
    note.pack(pady=(px(2), px(16)))
    bar = tk.Canvas(root, width=px(360), height=px(12), bg="#b81f1f", highlightthickness=0)
    fill = bar.create_rectangle(0, 0, 0, px(12), fill=ink, width=0)
    state = {"part": 0.0, "end": None, "busy": False}

    def work():
        try:
            state["end"] = install(lambda p: state.update(part=p))
        except RuntimeError as err:
            state["end"] = str(err)
        except Exception:
            state["end"] = "That didn't work. Restart your PC and run this again."

    def watch():
        bar.coords(fill, 0, 0, px(360) * state["part"], px(12))
        if state["end"] is None:
            return root.after(100, watch)
        state["busy"] = False
        bar.pack_forget()
        if isinstance(state["end"], Path):
            note.config(text="All set. There's an icon on your Desktop.")
            button.config(text="Open Beat Finder", command=done)
        else:
            note.config(text=state["end"])
            button.config(text="Try again", command=start)
        button.pack()

    def start():
        state.update(part=0.0, end=None, busy=True)
        button.pack_forget()
        note.config(text="Installing. This takes under a minute.")
        bar.pack(pady=px(14))
        threading.Thread(target=work, daemon=True).start()
        watch()

    def done():
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI", "TCL_", "TK_"))}
        subprocess.Popen([str(state["end"])], cwd=str(state["end"].parent), env={**clean, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        root.destroy()

    button = tk.Button(root, text="Update" if updating else "Install", command=start, font=("Segoe UI", 15, "bold"), bg=ink, fg="#f6f1e8",
                       activebackground="#3a2c2c", activeforeground="#f6f1e8", relief="flat", bd=0, padx=px(28), pady=px(9), cursor="hand2")
    button.pack()
    button.focus_set()
    root.bind("<Return>", lambda e: button.winfo_ismapped() and button.invoke())
    root.protocol("WM_DELETE_WINDOW", lambda: None if state["busy"] else root.destroy())
    root.after(200, lambda: (root.lift(), root.focus_force()))
    root.mainloop()


if __name__ == "__main__":
    quiet = "--quiet" in sys.argv
    if not PAYLOAD.exists():
        uninstall(quiet)
    elif quiet:
        try:
            install()
        except Exception:
            sys.exit(1)
    else:
        window()