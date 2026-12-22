"""Opt-in Windows startup and remembered device identity (no serial probing)."""
import json
import os
from paths import DATA, INSTALLED, SETUP

DEVICE = DATA / "device.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
START_NAME = "AudioMeter"

def remember_device(port):
    serial = getattr(port, "serial_number", None)
    location = getattr(port, "location", None)
    obj = {"device": port.device, "vid": port.vid, "pid": port.pid,
           "serial": serial, "location": location}
    tmp = DEVICE.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    tmp.replace(DEVICE)

def remembered_port(ports):
    """Return a unique hardware match. A COM number alone is a hint only."""
    try:
        old = json.loads(DEVICE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if isinstance(old, dict) and old.get("vid") is not None and old.get("pid") is not None:
        matches = [p for p in ports if p.vid == old["vid"] and p.pid == old["pid"] and
                   ((old.get("serial") and p.serial_number == old["serial"]) or
                    (not old.get("serial") and old.get("location") and p.location == old["location"]))]
        if len(matches) == 1:
            return matches[0].device
    return None

def preferred_port(ports):
    remembered = remembered_port(ports)
    if remembered:
        return remembered
    # The remaining matches are suggestions for manual connection only.
    usb_uart = [p for p in ports if (p.vid, p.pid) in {
        (0x10C4, 0xEA60), (0x1A86, 0x7523), (0x1A86, 0x55D4), (0x0403, 0x6001)}]
    if len(usb_uart) == 1:
        return usb_uart[0].device
    if len(ports) == 1:
        return ports[0].device
    return None

def startup_supported():
    return bool(INSTALLED and os.name == "nt" and SETUP.is_file())

def startup_enabled():
    if not startup_supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, START_NAME)
            return value == f'"{SETUP}" --launch'
    except OSError:
        return False

def set_startup(enabled):
    if not startup_supported():
        raise RuntimeError("Available only for installed AudioMeter.")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, START_NAME, 0, winreg.REG_SZ, f'"{SETUP}" --launch')
        else:
            try:
                winreg.DeleteValue(key, START_NAME)
            except FileNotFoundError:
                pass
