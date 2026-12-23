"""Firebase client for the moderated screen library."""
import base64
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from PIL import Image

from animation_link import MAX_GIF_BYTES
from custom_screens import import_picture

MAX_ENCODED = 4 * ((MAX_GIF_BYTES + 2) // 3)
CONFIG_PATH = Path(__file__).with_name('community_config.json')
VALID_ID = re.compile(r'[A-Za-z0-9_-]{1,100}')
FILE_FORMATS = {'png': 'PNG', 'gif': 'GIF'}


class CommunityError(RuntimeError):
    pass


def request_json(url, *, method='GET', data=None, limit=MAX_ENCODED + 4096):
    headers = {'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data, separators=(',', ':')).encode()
    try:
        with urlopen(Request(url, data=data, method=method, headers=headers), timeout=15) as reply:
            payload = reply.read(limit + 1)
    except HTTPError as exc:
        try:
            error = json.loads(exc.read(4096)).get('error')
            code = error.get('message', '') if isinstance(error, dict) else ''
        except (ValueError, OSError):
            code = ''
        messages = {
            'INVALID_LOGIN_CREDENTIALS': 'Email or password is incorrect.',
            'EMAIL_EXISTS': 'An account already uses this email.',
            'INVALID_EMAIL': 'Enter a valid email address.',
            'CONFIGURATION_NOT_FOUND': 'Community sign-in has not been enabled yet.',
            'OPERATION_NOT_ALLOWED': 'Email sign-in is unavailable.',
            'TOO_MANY_ATTEMPTS_TRY_LATER': 'Too many attempts. Try again later.',
        }
        if code.startswith('WEAK_PASSWORD'):
            raise CommunityError('Use a password with at least six characters.') from None
        raise CommunityError(messages.get(code, f'Community service request failed ({exc.code}).')) from None
    except OSError:
        raise CommunityError('Could not reach the community service.') from None
    if len(payload) > limit:
        raise CommunityError('The community response was too large.')
    if not payload:
        return None
    try:
        return json.loads(payload)
    except (UnicodeError, ValueError):
        raise CommunityError('The community service returned invalid data.') from None


@dataclass(frozen=True)
class Screen:
    id: str
    title: str
    format: str
    preview: str

    def thumbnail(self):
        if len(self.preview) > 65000:
            raise ValueError('Preview too large')
        with Image.open(io.BytesIO(base64.b64decode(self.preview, validate=True)), formats=('PNG',)) as image:
            if image.width > 128 or image.height > 128:
                raise ValueError('Preview dimensions too large')
            return image.convert('RGBA')


@dataclass(frozen=True)
class Session:
    user_id: str
    email: str
    token: str
    expires_at: float


class CommunityClient:
    def __init__(self):
        self.database = ''
        self.key = ''
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            database = urlsplit(config['database_url'])
            if (database.scheme == 'https' and database.hostname and not database.port
                    and not database.username and not database.password and database.path in ('', '/')
                    and not database.query and not database.fragment
                    and database.hostname.endswith(('.firebaseio.com', '.firebasedatabase.app'))):
                self.database = f'https://{database.hostname}'
                self.key = config['api_key']
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _database(self, path, *, method='GET', data=None, token=None, query=None):
        if not self.database:
            raise CommunityError('Community is unavailable in this build.')
        params = dict(query or {})
        if token:
            params['auth'] = token
        url = f'{self.database}/{path}.json'
        if params:
            url += '?' + urlencode(params)
        return request_json(url, method=method, data=data)

    def _auth(self, action, data):
        if not self.key:
            raise CommunityError('Community sign-in is unavailable in this build.')
        url = f'https://identitytoolkit.googleapis.com/v1/accounts:{action}?' + urlencode({'key': self.key})
        return request_json(url, method='POST', data=data, limit=16000)

    def register(self, email, password):
        payload = self._auth('signUp', {'email': email, 'password': password, 'returnSecureToken': True})
        self._auth('sendOobCode', {'requestType': 'VERIFY_EMAIL', 'idToken': payload['idToken']})

    def sign_in(self, email, password):
        payload = self._auth('signInWithPassword', {'email': email, 'password': password, 'returnSecureToken': True})
        profile = self._auth('lookup', {'idToken': payload['idToken']})['users'][0]
        if not profile.get('emailVerified'):
            self._auth('sendOobCode', {'requestType': 'VERIFY_EMAIL', 'idToken': payload['idToken']})
            raise CommunityError('Check your inbox to verify your email, then sign in again.')
        return Session(payload['localId'], profile['email'], payload['idToken'],
                       time.monotonic() + int(payload['expiresIn']))

    def reset_password(self, email):
        self._auth('sendOobCode', {'requestType': 'PASSWORD_RESET', 'email': email})

    def list_screens(self, before=None):
        params = {'orderBy': '"$key"', 'limitToLast': 26 if before else 25}
        if before:
            params['endAt'] = json.dumps(before)
        records = self._database('catalog', query=params) or {}
        if not isinstance(records, dict):
            raise CommunityError('Invalid catalog response.')
        return [
            Screen(key, record['title'], record['format'], record['preview'])
            for key, record in sorted(records.items(), reverse=True)
            if key != before and VALID_ID.fullmatch(key) and isinstance(record, dict)
            and isinstance(record.get('title'), str) and 0 < len(record['title']) <= 80
            and isinstance(record.get('format'), str) and record['format'] in FILE_FORMATS
            and isinstance(record.get('preview'), str)
        ]

    def download(self, screen):
        if not VALID_ID.fullmatch(screen.id) or screen.format not in FILE_FORMATS:
            raise CommunityError('Invalid screen.')
        encoded = self._database(f'files/{screen.id}')
        bits = decode_file(encoded, screen.format)
        stem = re.sub(r'[^\w .()-]', '_', screen.title).strip(' .')[:65] or 'Screen'
        with TemporaryDirectory() as folder:
            path = Path(folder) / f'Community - {stem}.{screen.format}'
            path.write_bytes(bits)
            return import_picture(path)

    def submit(self, session, path, title):
        if session.expires_at <= time.monotonic():
            raise CommunityError('Sign in again to publish a screen.')
        if not VALID_ID.fullmatch(session.user_id):
            raise CommunityError('Invalid account.')
        if not 1 <= len(title) <= 80:
            raise CommunityError('Enter a title of up to 80 characters.')
        if path.stat().st_size > MAX_GIF_BYTES:
            raise CommunityError('Choose a screen no larger than 5 MB.')
        fmt = path.suffix[1:]
        if fmt not in FILE_FORMATS:
            raise CommunityError('Choose a picture or GIF from My Screens.')
        target = f'submissions/{session.user_id}'
        existing = self._database(target, token=session.token, query={'shallow': 'true'})
        if existing is not None:
            raise CommunityError('You already have a screen waiting for review.')
        data = {'title': title, 'format': fmt, 'data': base64.b64encode(path.read_bytes()).decode('ascii')}
        self._database(target, method='PUT', data=data, token=session.token, query={'print': 'silent'})


def decode_file(encoded, fmt):
    if fmt not in FILE_FORMATS or not isinstance(encoded, str) or len(encoded) > MAX_ENCODED:
        raise CommunityError('Invalid screen file.')
    try:
        contents = base64.b64decode(encoded, validate=True)
        if len(contents) > MAX_GIF_BYTES:
            raise ValueError('File too large')
        with Image.open(io.BytesIO(contents), formats=(FILE_FORMATS[fmt],)) as image:
            if image.width * image.height > 4_000_000:
                raise ValueError('Image too large')
            image.load()
        return contents
    except (OSError, ValueError, EOFError, Image.DecompressionBombError):
        raise CommunityError('Invalid screen file.') from None
