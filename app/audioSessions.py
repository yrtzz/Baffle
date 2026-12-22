"""Windows audio sessions and foreground window detection."""
import ctypes
from ctypes import wintypes
import os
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


def foreground_window():
    """Return the foreground HWND and its executable, excluding Baffle itself."""
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value or pid.value == os.getpid():
        return None
    try:
        import psutil
        return hwnd, psutil.Process(pid.value).name()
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
        except (COMError, OSError, AttributeError):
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
