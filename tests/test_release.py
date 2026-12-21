import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from release_common import public_xml, sign_manifest, version_check, digest
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
from cryptography.exceptions import InvalidSignature

class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.config = {"release_repository": "test-user/test-releases", "rsa_public_key_xml": public_xml(cls.key)}

    def test_sign_and_reject_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"AudioMeter-1.2.3-win-x64.zip"
            path.write_bytes(b"test-package")
            envelope = sign_manifest(self.config, self.key, path, "1.2.3", "Test")
            payload, sig = (base64.b64decode(envelope[k]) for k in ("payload", "signature"))
            self.key.public_key().verify(sig, payload, padding.PKCS1v15(), hashes.SHA256())
            data = json.loads(payload)
            self.assertEqual(data["sha256"], digest(path))
            self.assertEqual(data["size"], path.stat().st_size)
            self.assertTrue(data["url"].endswith("/v1.2.3/AudioMeter-1.2.3-win-x64.zip"))
            with self.assertRaises(InvalidSignature):
                self.key.public_key().verify(sig, payload.replace(b"1.2.3", b"1.2.4"), padding.PKCS1v15(), hashes.SHA256())
            path.write_bytes(b"modified")
            self.assertNotEqual(data["sha256"], digest(path))

    def test_wrong_key_and_bad_version(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)/"AudioMeter-1.2.3-win-x64.zip"
            p.write_bytes(b"a")
            with self.assertRaises(ValueError):
                sign_manifest(self.config, other, p, "1.2.3", "")
        for bad in ["../1", "1.02.3", "1.2", "1.2.3-beta", "10000.1.1"]:
            with self.assertRaises(ValueError):
                version_check(bad)
