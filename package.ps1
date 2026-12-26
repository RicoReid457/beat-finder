# Makes "Beat Finder Setup.exe" from a finished build. Usage: package.ps1 <build folder>
param([string]$out)
$ErrorActionPreference="Stop"; $w=$PSScriptRoot; $py="$env:USERPROFILE\.beatfinder-env\Scripts\python.exe"
@"
import sys, zipfile, os
from importlib import metadata
from pathlib import Path
app, ff, out = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
with zipfile.ZipFile(out, 'w', zipfile.ZIP_LZMA) as z:
    z.write(app / 'Beat Finder.exe', 'Beat Finder.exe')
    for f in sorted((app / '_internal').rglob('*')):  # only the program: never songs or data
        if f.is_file(): z.write(f, f.relative_to(app))
    z.write(ff / 'LICENSE', 'Licenses/FFmpeg/LICENSE'); z.write(ff / 'README.txt', 'Licenses/FFmpeg/README.txt')
    z.writestr('Licenses/About.txt', 'Beat Finder uses open source software. Each part keeps its own license, found in this folder.\nFFmpeg is a separate program under the GPL version 3. Its source code: https://ffmpeg.org/download.html and https://www.gyan.dev/ffmpeg/builds/\n')
    for d in metadata.distributions():
        for f in d.files or []:
            if any(t in f.name.upper() for t in ('LICENSE', 'LICENCE', 'COPYING', 'NOTICE')) and f.suffix != '.py' and f.locate().is_file():
                z.write(f.locate(), f"Licenses/{d.metadata['Name']}/{f.name}")
    z.write(Path(sys.base_prefix) / 'LICENSE.txt', 'Licenses/Python/LICENSE.txt')
"@ | Out-File -Encoding ascii "$out\zip.py"
$ff=Split-Path (Split-Path (Get-Command ffmpeg).Source)
& $py -W ignore "$out\zip.py" "$out\dist\Beat Finder" $ff "$out\app.zip"; if($LASTEXITCODE){throw "zip"}
$ErrorActionPreference="Continue"
& $py -m PyInstaller --noconfirm --log-level ERROR --onefile --windowed --name "Uninstall" --icon "$w\icon.ico" --distpath "$out\un" --workpath "$out\work" --specpath $out --exclude-module tkinter "$w\setup.py"
& $py -m PyInstaller --noconfirm --log-level ERROR --onefile --windowed --name "Beat Finder Setup" --icon "$w\icon.ico" --distpath "$out\setup" --workpath "$out\work" --specpath $out --add-data "$out\app.zip;." --add-data "$out\un\Uninstall.exe;." --add-data "$w\icon.ico;." --add-data "$w\icon.png;." "$w\setup.py"