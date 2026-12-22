import json
from pathlib import Path

from paths import DATA
CONFIG = DATA / 'config.json'
DEFAULTS = {'pot1': 'master', 'pot2': 'spotify.exe', 'pot3': 'foreground'}


def loadConfig():
    try:
        data = json.loads(CONFIG.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS and isinstance(v, str)},
            'faders_enabled': data.get('faders_enabled') is not False}


def saveConfig(assignments, faders_enabled):
    tmp = CONFIG.with_suffix('.tmp')
    settings = {**assignments, 'faders_enabled': faders_enabled}
    tmp.write_text(json.dumps(settings, indent=4, ensure_ascii=False), encoding='utf-8')
    tmp.replace(CONFIG)
