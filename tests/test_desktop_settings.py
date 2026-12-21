import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
import desktop_settings as d

def port(device, vid, pid, serial=None, location=None):
    return SimpleNamespace(device=device, vid=vid, pid=pid, serial_number=serial, location=location)

class DeviceTests(unittest.TestCase):
    def test_port_saved_then_changed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "DEVICE", Path(tmp)/"device.json"):
            d.remember_device(port("COM3", 0x10C4, 0xEA60, "abc"))
            self.assertEqual(d.preferred_port([
                port("COM7", 0x10C4, 0xEA60, "abc"), port("COM9", 0x10C4, 0xEA60, "other")]), "COM7")
    def test_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "DEVICE", Path(tmp)/"device.json"):
            self.assertIsNone(d.preferred_port([port("COM3", 0x10C4, 0xEA60), port("COM4", 0x10C4, 0xEA60)]))
