# Makes "Beat Finder Setup.exe" from a finished build. Usage: package.ps1 <build folder> [unpacked ffmpeg folder]
param([string]$out, [string]$ff="$PSScriptRoot\song opener")
$w=$PSScriptRoot; $py="$env:USERPROFILE\.beatfinder-env\Scripts\python.exe"; $before=$env:PYINSTALLER_ZLIB_COMPRESSION_LEVEL
@"
import sys, tarfile, lzma, io
from importlib import metadata
from pathlib import Path
app, ff, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
files = {'Beat Finder.exe': app / 'Beat Finder.exe', 'Uninstall.exe': out / 'un' / 'Uninstall.exe'}
for f in (app / '_internal').rglob('*'):  # only the program: never songs or data
    if f.is_file(): files[f.relative_to(app).as_posix()] = f
files['Licenses/FFmpeg/LICENSE'], files['Licenses/FFmpeg/README.txt'] = ff / 'LICENSE', ff / 'README.txt'
for d in metadata.distributions():
    for f in d.files or []:
        if any(t in f.name.upper() for t in ('LICENSE', 'LICENCE', 'COPYING', 'NOTICE')) and f.suffix != '.py' and f.locate().is_file():
            files[f"Licenses/{d.metadata['Name']}/{f.name}"] = Path(f.locate())
files['Licenses/Python/LICENSE.txt'] = Path(sys.base_prefix) / 'LICENSE.txt'
about = b'Beat Finder uses open source software. Each part keeps its own license, found in this folder.\nFFmpeg is a separate program under the GPL version 3. Its source code: https://ffmpeg.org/download.html and https://www.gyan.dev/ffmpeg/builds/\n'
total = len(about)
def plain(i):  # no user names, no odd dates
    i.uid = i.gid = 0; i.uname = i.gname = ''; return i
squeeze = [{'id': lzma.FILTER_X86}, {'id': lzma.FILTER_LZMA2, 'preset': 9 | lzma.PRESET_EXTREME, 'dict_size': 1 << 26}]
with lzma.open(out / 'app.tar.xz', 'wb', filters=squeeze) as x, tarfile.open(fileobj=x, mode='w|') as t:  # alike files side by side squeeze better
    for name, f in sorted(files.items(), key=lambda p: (p[1].suffix.lower() not in ('.exe', '.dll', '.pyd'), p[1].suffix.lower(), p[0].split('/')[-1])):
        t.add(f, name, filter=plain); total += f.stat().st_size
    i = tarfile.TarInfo('Licenses/About.txt'); i.size = len(about); t.addfile(i, io.BytesIO(about))
(out / 'size.txt').write_text(str(total))
"@ | Out-File -Encoding ascii "$out\pack.py"
$no="_ssl","_hashlib","ssl","unicodedata","pydoc","unittest","email","http","xml","multiprocessing","asyncio" | ForEach-Object { "--exclude-module",$_ }
$env:PYINSTALLER_ZLIB_COMPRESSION_LEVEL="0"
& $py -m PyInstaller --noconfirm --log-level ERROR --onefile --windowed --name "Uninstall" --icon "$w\icon.ico" --distpath "$out\un" --workpath "$out\work" --specpath $out --exclude-module tkinter $no "$w\setup.py"
$env:PYINSTALLER_ZLIB_COMPRESSION_LEVEL="9"
& $py -W ignore "$out\pack.py" "$out\dist\Beat Finder" $ff $out; if($LASTEXITCODE){throw "pack"}
& $py -m PyInstaller --noconfirm --log-level ERROR --onefile --windowed --name "Beat Finder Setup" --icon "$w\icon.ico" --distpath "$out\setup" --workpath "$out\work" --specpath $out --add-data "$out\app.tar.xz;." --add-data "$out\size.txt;." --add-data "$w\icon.ico;." --add-data "$w\icon.png;." $no "$w\setup.py"
$env:PYINSTALLER_ZLIB_COMPRESSION_LEVEL=$before