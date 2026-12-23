"""Build a self-contained Windows desktop package + lightweight setup EXE."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from release_common import ROOT, version_check, config_read

p = argparse.ArgumentParser()
p.add_argument("version")
a = p.parse_args()
version = version_check(a.version)
if sys.platform != "win32":
    p.error("Windows x64 is required to build the Windows package.")
config_read()
dist = ROOT/"dist"
dist.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix="audiometer-build-") as tmp:
    stage = Path(tmp)
    app = stage/"app"
    shutil.copytree(ROOT/"app", app, ignore=shutil.ignore_patterns(
        "__pycache__", "config.json", "device.json", "screens", "screen_settings.json", "*.log"))
    (app/"version.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
           "--windowed", "--name", "AudioMeter", "--distpath", str(stage/"dist"),
           "--workpath", str(stage/"work"), "--specpath", str(stage),
           "--collect-all", "customtkinter", "--collect-submodules", "winrt",
           "--hidden-import", "winrt.windows.media.control",
           "--hidden-import", "winrt.windows.storage.streams",
           "--hidden-import", "winrt.windows.foundation",
           "--hidden-import", "winrt.windows.foundation.collections",
           "--collect-submodules", "pycaw",
           "--hidden-import", "pystray._win32",
           "--add-data", str(app/"crop_template.json")+";.",
           "--add-data", str(app/"community_config.json")+";.",
           "--add-data", str(app/"overlay_icons")+";overlay_icons", str(app/"gui.py")]
    subprocess.run(cmd, cwd=app, check=True)
    appdist = stage/"dist"/"AudioMeter"
    if not (appdist/"AudioMeter.exe").is_file() or not (appdist/"_internal").is_dir():
        raise RuntimeError("PyInstaller did not create the expected distribution")
    archive = shutil.make_archive(str(dist/f"AudioMeter-{version}-win-x64"), "zip", appdist)
    subprocess.run(["dotnet", "build", str(ROOT/"bootstrap"/"AudioMeterSetup.csproj"),
                    "-c", "Release", "-o", str(stage/"bootstrap")], check=True)
    test = subprocess.run([str(stage/"bootstrap"/"AudioMeterSetup.exe"), "--self-test"], capture_output=True, text=True, check=True)
    if test.stdout.strip() != "PASS":
        raise RuntimeError("Windows setup self-test or stdout pipe failed")
    shutil.copy2(stage/"bootstrap"/"AudioMeterSetup.exe", dist/"AudioMeterSetup.exe")
    print("Built:", archive, dist/"AudioMeterSetup.exe")
