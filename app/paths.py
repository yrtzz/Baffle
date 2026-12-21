"""Keep mutable settings outside replaceable version directories."""
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
INSTALLED = bool(getattr(sys, "frozen", False))
ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AudioMeter"
DATA = ROOT / "data" if INSTALLED else BASE
DATA.mkdir(parents=True, exist_ok=True)
SETUP = ROOT / "AudioMeterSetup.exe"
