import json
from pathlib import Path

from paths import DATA
CONFIG = DATA / 'config.json'
DEFAULTS = {'pot1': 'master', 'pot2': 'spotify.exe', 'pot3': 'foreground'}


def loadConfig():
    try:
        data = json.loads(CONFIG.read_text(encoding='utf-8'))
        return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS and isinstance(v, str)}}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return DEFAULTS.copy()


def saveConfig(assignments):
    tmp = CONFIG.with_suffix('.tmp')
    tmp.write_text(json.dumps(assignments, indent=4, ensure_ascii=False), encoding='utf-8')
    tmp.replace(CONFIG)
