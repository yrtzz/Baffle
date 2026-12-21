"""Release metadata and RSA signing shared by local tools and CI."""
import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
MAX_PACKAGE = 512 * 1024 * 1024

def version_check(value):
    if not VERSION_RE.fullmatch(value):
        raise ValueError("Version must be X.Y.Z")
    return value

def public_xml(key):
    values = key.public_key().public_numbers() if isinstance(key, rsa.RSAPrivateKey) else key.public_numbers()
    def encode(n):
        return base64.b64encode(n.to_bytes((n.bit_length()+7)//8, "big")).decode("ascii")
    return f"<RSAKeyValue><Modulus>{encode(values.n)}</Modulus><Exponent>{encode(values.e)}</Exponent></RSAKeyValue>"

def config_read(path=ROOT/"cloud-config.json"):
    config = json.loads(path.read_text(encoding="utf-8"))
    url = urlparse(config["manifest_url"])
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
        raise ValueError("Configure HTTPS Firebase manifest_url first")
    if not REPO_RE.fullmatch(config["release_repository"]):
        raise ValueError("Configure release_repository as owner/repo")
    if not config["rsa_public_key_xml"].startswith("<RSAKeyValue>"):
        raise ValueError("Generate signing key with tools/configure.py first")
    return config

def digest(file):
    h = hashlib.sha256()
    with file.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def sign_manifest(config, key, archive, version, notes):
    version_check(version)
    if public_xml(key) != config["rsa_public_key_xml"]:
        raise ValueError("Signing private key does not match embedded public key")
    name = f"AudioMeter-{version}-win-x64.zip"
    if archive.name != name or not 0 < archive.stat().st_size <= MAX_PACKAGE:
        raise ValueError("Invalid release archive")
    obj = {
        "product": "AudioMeter",
        "version": version,
        "url": f"https://github.com/{config['release_repository']}/releases/download/v{version}/{name}",
        "sha256": digest(archive),
        "size": archive.stat().st_size,
        "notes": notes[:5000],
    }
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = key.sign(payload, padding.PKCS1v15(), hashes.SHA256())
    return {"payload": base64.b64encode(payload).decode("ascii"), "signature": base64.b64encode(signature).decode("ascii")}
