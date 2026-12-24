"""Build a self-contained Windows desktop package + lightweight setup EXE."""
import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from release_common import ROOT, version_check, config_read


def require_embedded_icon(executable):
    extract = ctypes.windll.shell32.ExtractIconExW
    extract.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    extract.restype = ctypes.c_uint
    # Index -1 with no output handles returns the number of icon groups in the file.
    if extract(str(executable), -1, None, None, 0) in (0, 0xffffffff):
        raise RuntimeError(f"Missing embedded icon in {executable.name}")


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
           "--icon", str(app/"baffle.ico"),
           "--add-data", str(app/"baffle.ico")+";.",
           "--add-data", str(app/"overlay_icons")+";overlay_icons", str(app/"gui.py")]
    subprocess.run(cmd, cwd=app, check=True)
    appdist = stage/"dist"/"AudioMeter"
    if not (appdist/"AudioMeter.exe").is_file() or not (appdist/"_internal").is_dir():
        raise RuntimeError("PyInstaller did not create the expected distribution")
    require_embedded_icon(appdist/"AudioMeter.exe")
    bundled_icon = appdist/"_internal"/"baffle.ico"
    if not bundled_icon.is_file() or bundled_icon.read_bytes() != (app/"baffle.ico").read_bytes():
        raise RuntimeError("The packaged application is missing the Baffle icon")
    subprocess.run([str(appdist/"AudioMeter.exe"), "--self-test"], cwd=appdist,
                   check=True, timeout=30)
    subprocess.run(["dotnet", "build", str(ROOT/"bootstrap"/"AudioMeterSetup.csproj"),
                    "-c", "Release", "-o", str(stage/"bootstrap")], check=True)
    setup = stage/"bootstrap"/"AudioMeterSetup.exe"
    require_embedded_icon(setup)
    test = subprocess.run([str(setup), "--self-test"], capture_output=True, text=True, check=True)
    if test.stdout.strip() != "PASS":
        raise RuntimeError("Windows setup self-test or stdout pipe failed")
    archive = shutil.make_archive(str(dist/f"AudioMeter-{version}-win-x64"), "zip", appdist)
    shutil.copy2(setup, dist/"AudioMeterSetup.exe")
    print("Built:", archive, dist/"AudioMeterSetup.exe")
