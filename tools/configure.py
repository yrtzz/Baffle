"""Run once locally. Do not share or commit the private signing key."""
import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlparse
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from release_common import ROOT, REPO_RE, public_xml

p = argparse.ArgumentParser()
p.add_argument("--repo", required=True, help="Public downloads repository, owner/repo")
p.add_argument("--firebase", required=True, help="Firebase project ID, not the URL")
p.add_argument("--key", type=Path, default=Path.home()/".audiometer-signing"/"release-private.pem")
a = p.parse_args()
if not REPO_RE.fullmatch(a.repo):
    p.error("repo must be owner/repo")
import re
if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,29}", a.firebase):
    p.error("invalid Firebase project ID")
a.key = a.key.expanduser().resolve()
if a.key == ROOT or ROOT in a.key.parents:
    p.error("signing key must be outside the source repository")
if a.key.exists():
    key = serialization.load_pem_private_key(a.key.read_bytes(), password=None)
else:
    a.key.parent.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    with os.fdopen(os.open(a.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(private)
old = json.loads((ROOT/"cloud-config.json").read_text())
if old.get("rsa_public_key_xml") and old["rsa_public_key_xml"] != public_xml(key):
    p.error("existing public key mismatch; do not rotate keys without updating installed launchers")
if old.get("manifest_url") and old["manifest_url"] != f"https://{a.firebase}.web.app/manifest.json":
    p.error("existing Firebase channel differs; installed launchers cannot follow a new URL")
if old.get("release_repository") and old["release_repository"] != a.repo:
    p.error("existing release repository differs; installed launchers cannot follow it")
(ROOT/"cloud-config.json").write_text(json.dumps({
    "manifest_url": f"https://{a.firebase}.web.app/manifest.json",
    "release_repository": a.repo,
    "rsa_public_key_xml": public_xml(key),
}, indent=2)+"\n", encoding="utf-8")
(ROOT/".firebaserc").write_text(json.dumps({"projects":{"default":a.firebase}},indent=2)+"\n", encoding="utf-8")
print("Configured. Keep the private key safely backed up and outside Git:", a.key)
print("Commit only cloud-config.json and .firebaserc, not the key.")
