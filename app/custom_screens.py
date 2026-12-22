"""Import local artwork and recognize the controller's Previous + Next shortcut."""
import json
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageOps

from animation_link import MAX_GIF_BYTES, verify_gif
from paths import DATA

LIBRARY = DATA / 'screens'
SETTINGS = DATA / 'screen_settings.json'
CHORD_WINDOW = 0.16
PICTURE_TYPES = (
    ('PNG', '*.png *.apng'),
    ('JPEG', '*.jpg *.jpeg *.jpe *.jfif'),
    ('WEBP', '*.webp'),
    ('BMP', '*.bmp *.dib'),
    ('TIFF', '*.tif *.tiff'),
    ('GIF', '*.gif'),
    ('ICO', '*.ico'),
)
PICTURE_FORMATS = tuple(name for name, _ in PICTURE_TYPES) + ('DIB',)
PICTURE_FILETYPES = [('Supported pictures', ' '.join(pattern for _, pattern in PICTURE_TYPES)),
                     *PICTURE_TYPES]


def library_paths():
    return sorted((*LIBRARY.glob('*.png'), *LIBRARY.glob('*.gif')), key=lambda path: path.name.casefold())


def load_selection():
    try:
        settings = json.loads(SETTINGS.read_text(encoding='utf-8'))
        choice = next((path for path in library_paths() if path.name == settings['selected']), None)
        active = bool(choice and settings.get('active') is True)
        if active and choice.suffix == '.gif' and choice.stat().st_size > MAX_GIF_BYTES:
            active = False
        return choice, active
    except (OSError, ValueError, KeyError, TypeError):
        return None, False


def save_selection(choice, active):
    tmp = SETTINGS.with_suffix('.tmp')
    tmp.write_text(json.dumps({'selected': choice.name, 'active': active}), encoding='utf-8')
    tmp.replace(SETTINGS)


def import_picture(source):
    source = Path(source)
    with Image.open(source, formats=PICTURE_FORMATS) as image:
        if image.width * image.height > 32_000_000:
            raise ValueError('The picture is too large.')
        # APNG can include a separate poster image before its animation.
        if image.format == 'PNG' and image.info.get('default_image'):
            image.seek(1)
        keep_animation = False
        if image.format == 'GIF' and image.is_animated:
            keep_animation = verify_gif(source)
        square = ImageOps.fit(ImageOps.exif_transpose(image).convert('RGBA'), (240, 240),
                              method=Image.Resampling.LANCZOS)
    picture = Image.new('RGBA', square.size, 'black')
    picture.alpha_composite(square)
    LIBRARY.mkdir(exist_ok=True)
    stem = source.stem[:90]
    suffix = '.gif' if keep_animation else '.png'
    existing = {path.stem.casefold() for path in library_paths()}
    destination = LIBRARY / f'{stem}{suffix}'
    number = 2
    while destination.stem.casefold() in existing:
        destination = LIBRARY / f'{stem} ({number}){suffix}'
        number += 1
    tmp = destination.with_suffix('.tmp')
    if keep_animation:
        shutil.copyfile(source, tmp)
    else:
        picture.convert('RGB').save(tmp, format='PNG')
    tmp.replace(destination)
    return destination


def circular_preview(path):
    with Image.open(path) as source:
        preview = ImageOps.fit(source.convert('RGBA'), (240, 240), method=Image.Resampling.LANCZOS)
    mask = Image.new('L', preview.size)
    ImageDraw.Draw(mask).ellipse((6, 6, 233, 233), fill=255)
    preview.putalpha(mask)
    return preview


class ScreenShortcut:
    """Hold a side-button press briefly so a chord sends no track commands."""

    def __init__(self):
        self.pending = None

    def press(self, button, when):
        actions = self.flush(when)
        if self.pending is not None:
            previous, _ = self.pending
            self.pending = None
            if previous != button:
                return actions + ['toggle_screen']
            actions.append(previous)
        self.pending = (button, when)
        return actions

    def flush(self, when):
        if self.pending is not None:
            button, pressed = self.pending
            if when - pressed >= CHORD_WINDOW:
                self.pending = None
                return [button]
        return []
