"""Store only the Firebase refresh token, protected by Windows for this user."""
import ctypes as ct
from tempfile import NamedTemporaryFile
from pathlib import Path

from paths import ROOT

FILE = ROOT / 'data' / 'community.bin'


class Blob(ct.Structure):
    _fields_ = [('size', ct.c_uint32), ('data', ct.c_void_p)]


def _crypt(data, protect):
    api = ct.WinDLL('crypt32', use_last_error=True)
    call = api.CryptProtectData if protect else api.CryptUnprotectData
    call.argtypes = [ct.POINTER(Blob), ct.c_void_p, ct.c_void_p, ct.c_void_p,
                     ct.c_void_p, ct.c_uint32, ct.POINTER(Blob)]
    free = ct.windll.kernel32.LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    buf = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buf))
    result = Blob()
    if not call(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(result.data, result.size)
    finally:
        free(result.data)


def load():
    try:
        with FILE.open('rb') as stream:
            data = stream.read(65537)
    except FileNotFoundError:
        return None
    if not data or len(data) > 65536:
        raise ValueError('Invalid stored session')
    return _crypt(data, False).decode()


def save(token):
    encrypted = _crypt(token.encode(), True)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=FILE.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(encrypted)
    try:
        tmp.replace(FILE)
    finally:
        tmp.unlink(missing_ok=True)


def clear():
    FILE.unlink(missing_ok=True)
