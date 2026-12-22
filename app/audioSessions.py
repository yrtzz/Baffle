"""Windows audio sessions and foreground window detection."""
import ctypes
from ctypes import wintypes
from comtypes import COMError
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


def update_volume_levels(targets, levels):
    """Read current Windows levels for the overlay, keeping successful writes as fallbacks."""
    if (True, 'master') in targets:
        try:
            scalar = AudioUtilities.GetSpeakers().EndpointVolume.GetMasterVolumeLevelScalar()
            levels[True, 'master'] = (round(scalar * 100), None)
        except (COMError, OSError, AttributeError):
            pass

    apps = {name for master, name in targets if not master}
    if not apps:
        return
    try:
        sessions = AudioUtilities.GetAllSessions()
    except (COMError, OSError, AttributeError):
        return
    for session in sessions:
        try:
            process = session.Process
            name = process.name().casefold() if process else None
            if name in apps:
                scalar = session.SimpleAudioVolume.GetMasterVolume()
                levels[False, name] = (round(scalar * 100), process.pid)
                apps.remove(name)
                if not apps:
                    break
        except (COMError, OSError, AttributeError):
            continue
