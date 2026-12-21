"""Sign an existing ZIP. Never uploads or changes any account."""
import argparse
import base64
import json
import os
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from release_common import ROOT, config_read, sign_manifest

p = argparse.ArgumentParser()
p.add_argument("version")
p.add_argument("--key", type=Path, default=Path.home()/".audiometer-signing"/"release-private.pem")
p.add_argument("--notes", default="AudioMeter update")
a = p.parse_args()
secret = os.getenv("AUDIOMETER_SIGNING_KEY_B64")
private = base64.b64decode(secret, validate=True) if secret else a.key.read_bytes()
key = serialization.load_pem_private_key(private, password=None)
archive = ROOT/"dist"/f"AudioMeter-{a.version}-win-x64.zip"
manifest = sign_manifest(config_read(), key, archive, a.version, a.notes)
target = ROOT/"hosting"/"manifest.json"
target.write_text(json.dumps(manifest, separators=(",", ":"))+"\n", encoding="utf-8")
print("Signed manifest written:", target)
