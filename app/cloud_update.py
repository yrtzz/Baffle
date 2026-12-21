"""All download/signature/install work is delegated to the trusted Windows launcher."""
import os
import subprocess
from paths import SETUP, INSTALLED
from version import VERSION

def available():
    return bool(INSTALLED and os.name == "nt" and SETUP.is_file())

def check():
    if not available():
        return ("unavailable", "Install a packaged release to enable cloud updates.")
    result = subprocess.run([str(SETUP), "--check", VERSION], capture_output=True,
                            text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode == 0:
        return ("new", result.stdout.strip())
    if result.returncode == 2:
        return ("latest", VERSION)
    return ("error", (result.stderr.strip() or "Update check failed.")[:180])

def install():
    if not available():
        return False
    return subprocess.run([str(SETUP), "--update", VERSION]).returncode == 0

def relaunch_after_exit():
    subprocess.Popen([str(SETUP), "--launch-after", str(os.getpid())],
                     creationflags=subprocess.CREATE_NO_WINDOW)
