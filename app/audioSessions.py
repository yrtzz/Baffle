"""Windows audio sessions and foreground window detection."""
import ctypes
from ctypes import wintypes
from pycaw.pycaw import AudioUtilities


def get_apps():
    names = set()
    for session in AudioUtilities.GetAllSessions():
        try:
            if session.Process:
                names.add(session.Process.name())
        except (OSError, AttributeError):
            continue
    return sorted(names, key=str.lower)


def active_app():
    """Return the executable name of the foreground window (Windows)."""
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None
    try:
        import psutil
        return psutil.Process(pid.value).name()
    except (psutil.Error, OSError):
        return None


def setVolume(value):
    volume = AudioUtilities.GetSpeakers().EndpointVolume
    volume.SetMasterVolumeLevelScalar(max(0, min(100, value)) / 100, None)


def setAppValue(appName, value):
    found = False
    for session in AudioUtilities.GetAllSessions():
        try:
            if session.Process and session.Process.name().casefold() == appName.casefold():
                session.SimpleAudioVolume.SetMasterVolume(max(0, min(100, value)) / 100, None)
                found = True
        except (OSError, AttributeError):
            continue
    return found
