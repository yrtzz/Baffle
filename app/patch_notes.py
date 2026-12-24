"""Release history shown in the desktop app."""
import json
import re
from urllib.request import Request, urlopen


# Bundled history is available before the first request and when offline.
PATCH_NOTES = (
    ('1.1.1', (
        'Fixed a crash that prevented Baffle 1.1.0 from opening after installation.',
    )),
    ('1.1.0', (
        'Redesigned the Baffle desktop app and added the new app, installer, and shortcut icon.',
        'Baffle remembers your Community sign-in using Windows protection and reconnects automatically after a brief outage.',
        'The Now playing card keeps showing album art while the controller displays a GIF. Play/Pause follows the player.',
        'Volume syncs gradually on connection. Turning a knob takes effect as soon as movement is confirmed.',
        'Connection status now confirms that the controller is sending data.',
    )),
    ('1.0.7', (
        'Review, approve, and reject submissions from the moderator-only Screens tab.',
        'Hover over a GIF to preview its animation in My Screens and Community.',
        'Choose whether closing the window minimizes Baffle to the tray or exits.',
    )),
    ('1.0.6', (
        'Screens has a local gallery with batch import, rename, and delete.',
        'Download community screens without an account. Sign in with a verified email to submit a screen for review.',
        'The desktop app sends GIFs over USB.',
    )),
    ('1.0.5', (
        'My Screens imports local pictures and GIFs with a circular preview.',
        'Press Previous and Next together to switch between your screen and album art.',
        'Updated controller firmware adds smoother USB GIF playback, caches the last GIF, and rotates the display 180°.',
    )),
    ('1.0.4', (
        'Reduced idle potentiometer jitter and added a fade-out to the volume overlay.',
        'Added Settings and Patch Notes with automatic GitHub release notes.',
        'Foreground volume responds immediately from the active app’s current level.',
    )),
    ('1.0.3', (
        'Automatically reconnect to the remembered controller after startup or USB reconnect.',
        'Keep controls running in the system tray when you close the mixer window.',
    )),
    ('1.0.2', (
        'Added a temporary desktop overlay with circular volume indicators and app icons.',
    )),
    ('1.0.1', (
        'Filtered potentiometer jitter to keep volume steady while the knobs are at rest.',
    )),
    ('1.0.0', (
        'First cloud release with a Windows installer and signed in-app updates.',
        'Control Windows and app volume, use media buttons, and send cover art to the display.',
    )),
)

RELEASES_URL = 'https://api.github.com/repos/yrtzz/Baffle/releases'
VERSION_TAG = re.compile(r'v?(\d+\.\d+\.\d+)')


def github_patch_notes():
    notes = dict(PATCH_NOTES)
    for page in range(1, 21):
        request = Request(f'{RELEASES_URL}?per_page=100&page={page}', headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'AudioMeter-Desktop',
        })
        with urlopen(request, timeout=8) as response:
            releases = json.load(response)
            has_next = 'rel="next"' in response.headers.get('Link', '')
        if not isinstance(releases, list):
            raise ValueError('Unexpected GitHub release list')
        for release in releases:
            match = VERSION_TAG.fullmatch(release.get('tag_name', ''))
            if match and not release.get('draft') and not release.get('prerelease'):
                body = (release.get('body') or '').strip()
                notes[match[1]] = (body,) if body else notes.get(match[1], ('No release notes.',))
        if not has_next:
            break
    return sorted(notes.items(), key=lambda item: tuple(map(int, item[0].split('.'))), reverse=True)
