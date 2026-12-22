"""Windows artwork -> ESP32 with optional template crop calibration."""
import argparse
import asyncio
import io
import json
import struct
import time
from pathlib import Path

import serial
from PIL import Image, ImageOps, ImageDraw, ImageFont
import math
from serial.tools import list_ports
from serial_link import write_frame


def wait_line(esp, expected, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        s = esp.readline().decode('ascii', errors='replace').strip()
        if s == expected:
            return
        if s.startswith('ERR'):
            raise RuntimeError('ESP32: ' + s)
    raise TimeoutError('ESP32 did not send ' + expected)


def send_frame(esp, frame):
    # Standalone CLI has no background reader; GUI uses SerialLink instead.
    esp.reset_input_buffer()
    write_frame(esp, frame)
    wait_line(esp, 'OK', 8)


def load_template(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    for key in ('left_ratio', 'top_ratio', 'right_ratio', 'bottom_ratio'):
        if key not in data:
            raise ValueError(f'Missing key in template: {key}')
    return data


def extract_artwork(data, mode='off', trim_bottom_px=0, trim_bottom_ratio=0.0, template_json=None):
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert('RGB')
    w, h = im.size

    if mode == 'template':
        if not template_json:
            raise ValueError('template mode requires --template-json')
        tpl = load_template(template_json)
        left = max(0, min(w-1, int(round(w * tpl['left_ratio']))))
        top = max(0, min(h-1, int(round(h * tpl['top_ratio']))))
        right = max(left+1, min(w, int(round(w * tpl['right_ratio']))))
        bottom = max(top+1, min(h, int(round(h * tpl['bottom_ratio']))))
        return im.crop((left, top, right, bottom))

    if mode == 'trim-bottom':
        trim = int(trim_bottom_px) if trim_bottom_px > 0 else int(h * trim_bottom_ratio)
        trim = max(0, min(trim, h - 1))
        kept_h = h - trim
        side = min(w, kept_h)
        left = max(0, (w - side) // 2)
        top = max(0, (kept_h - side) // 2)
        return im.crop((left, top, left + side, top + side))

    return im


def rgb565_frame(data, crop_mode='off', trim_bottom_px=0, trim_bottom_ratio=0.0, template_json=None):
    original = extract_artwork(data, crop_mode, trim_bottom_px, trim_bottom_ratio, template_json)
    image = ImageOps.fit(original, (240, 240), method=Image.Resampling.LANCZOS)
    raw = image.tobytes()
    out = bytearray(240 * 240 * 2)
    for p in range(240 * 240):
        i = p * 3
        v = ((raw[i] >> 3) << 11) | ((raw[i+1] >> 2) << 5) | (raw[i+2] >> 3)
        struct.pack_into('<H', out, p * 2, v)
    return bytes(out)


async def windows_cover(properties):
    if not properties.thumbnail:
        return None
    from winrt.windows.storage.streams import InputStreamOptions
    stream = await properties.thumbnail.open_read_async()
    try:
        data = bytearray()
        while len(data) < 4_000_000:
            buf = bytearray(65536)
            result = await stream.read_async(buf, len(buf), InputStreamOptions.PARTIAL)
            if len(result) == 0:
                break
            data.extend(bytes(result))
        return bytes(data) if data else None
    finally:
        if hasattr(stream, 'close'):
            stream.close()


def media_kind(app_id, title='', artist=''):
    name = (app_id or '').lower()
    # The session ID identifies the source application. Song names/artists
    # must not accidentally classify unrelated apps as a music service.
    combined = name

    if 'spotify' in combined:
        return 'spotify'
    if 'yandex' in combined or 'яндекс' in combined:
        return 'yandex'
    if 'applemusic' in combined or 'apple.music' in combined or 'apple music' in combined:
        return 'apple'
    if 'youtube music' in combined or 'yt music' in combined or 'ytmusic' in combined:
        return 'ytmusic'
    if 'youtube' in combined:
        return 'youtube'
    if 'soundcloud' in combined:
        return 'soundcloud'
    if 'vk music' in combined or 'vkmusic' in combined or 'vk музыка' in combined or 'вк музыка' in combined or 'vk.com' in combined:
        return 'vk'
    if 'deezer' in combined:
        return 'deezer'
    if 'tidal' in combined:
        return 'tidal'
    if 'amazon music' in combined or 'amazonmusic' in combined:
        return 'amazon'
    if any(x in combined for x in ('chrome', 'msedge', 'firefox', 'brave', 'opera')):
        return 'browser'
    return 'other'


def playing(session):
    try:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus
        status = session.get_playback_info().playback_status
        return status == GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING
    except Exception:
        return False


def choose_session(manager):
    sessions = list(manager.get_sessions())
    if not sessions:
        return None
    active = [s for s in sessions if playing(s)]
    if not active:
        return None
    current = manager.get_current_session()
    if current is not None:
        cid = str(current.source_app_user_model_id)
        for s in active:
            if str(s.source_app_user_model_id) == cid:
                return s
    # Prefer known music players, then the first playing session.
    order = {'spotify': 0, 'yandex': 1, 'apple': 2, 'ytmusic': 3, 'youtube': 4, 'soundcloud': 5, 'vk': 6, 'deezer': 7, 'tidal': 8, 'amazon': 9, 'browser': 10, 'other': 11}
    return min(active, key=lambda s: order[media_kind(str(s.source_app_user_model_id))])


def get_font(size):
    for candidate in ('C:/Windows/Fonts/segoeuib.ttf',
                      'C:/Windows/Fonts/arial.ttf',
                      '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            pass
    return ImageFont.load_default()


def fit_lines(draw, text, font, max_width, max_lines=3):
    words = text.split()
    if not words:
        return ['Unknown track']
    lines = []
    line = ''
    for word in words:
        trial = word if not line else line + ' ' + word
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines[:max_lines]


def placeholder_image(title, artist=''):
    im = Image.new('RGB', (240, 240), (13, 18, 29))
    d = ImageDraw.Draw(im)
    d.ellipse((10,10,230,230), outline=(61,80,105), width=2)
    for r in (94, 83, 72):
        d.ellipse((120-r,120-r,120+r,120+r), outline=(30,42,61), width=1)
    font = get_font(20)
    lines = fit_lines(d, title, font, 170)
    small = get_font(13)
    label_h = len(lines) * 27 + (20 if artist else 0)
    y = 120 - label_h // 2
    for line in lines:
        box = d.textbbox((0, 0), line, font=font)
        d.text(((240-(box[2]-box[0]))//2, y), line, font=font, fill='white')
        y += 27
    if artist:
        text = artist[:32]
        box = d.textbbox((0,0), text, font=small)
        d.text(((240-(box[2]-box[0]))//2, y+3), text, font=small, fill=(150,170,193))
    return im


def encode_rgb565(image, size=(240, 240)):
    image = ImageOps.fit(image.convert('RGB'), size, method=Image.Resampling.LANCZOS)
    raw = image.tobytes()
    pixels = size[0] * size[1]
    out = bytearray(pixels * 2)
    for i in range(pixels):
        k = i*3
        v = ((raw[k] >> 3) << 11) | ((raw[k+1] >> 2) << 5) | (raw[k+2] >> 3)
        struct.pack_into('<H', out, i*2, v)
    return bytes(out)


def render_media(cover, title, artist, kind, template_json):
    # Spotify: use the manual crop template because Windows adds branding below the cover.
    if kind == 'spotify':
        if cover and Path(template_json).exists():
            return extract_artwork(cover, 'template', template_json=template_json)
        return placeholder_image(title, artist)

    # Services we explicitly support with direct artwork from Windows.
    direct_art_kinds = {
        'yandex', 'apple', 'ytmusic', 'youtube', 'soundcloud',
        'vk', 'deezer', 'tidal', 'amazon', 'browser'
    }
    if kind in direct_art_kinds and cover:
        try:
            with Image.open(io.BytesIO(cover)) as img:
                return img.convert('RGB').copy()
        except Exception:
            pass

    # Everything else gets the fallback animated vinyl with track text.
    return placeholder_image(title, artist)


async def run(args):
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    mgr = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    print('Windows media session monitoring started — Spotify API not used')
    print('Available COM ports:', ', '.join(p.device for p in list_ports.comports()))
    last_key = None
    next_try = 0.0
    cache = {}
    with serial.Serial(args.port, 921600, timeout=0.3, write_timeout=10) as esp:
        await asyncio.sleep(2)
        esp.reset_input_buffer()
        while True:
            await asyncio.sleep(args.poll)
            session = choose_session(mgr)
            if session is None:
                continue
            sid = str(session.source_app_user_model_id)
            try:
                props = await asyncio.wait_for(session.try_get_media_properties_async(), timeout=2.0)
            except (Exception, asyncio.TimeoutError) as e:
                print('Windows metadata:', e)
                continue
            if not props or not props.title:
                continue
            title, artist = str(props.title).strip(), str(props.artist).strip()
            kind = media_kind(sid, title, artist)
            key = (sid, title, artist)
            if key == last_key or time.monotonic() < next_try:
                continue
            start = time.monotonic()
            try:
                cover = await asyncio.wait_for(windows_cover(props), timeout=3.0)
                if args.save_thumbnail and cover:
                    Path('last_windows_thumbnail.png').write_bytes(cover)
                if key in cache:
                    frame = cache[key]
                else:
                    picture = await asyncio.to_thread(render_media, cover, title, artist, kind, args.template_json)
                    if args.save_thumbnail:
                        picture.save('last_cropped_artwork.png')
                    frame = await asyncio.to_thread(encode_rgb565, picture)
                    cache[key] = frame
                    if len(cache) > 25:
                        cache.pop(next(iter(cache)))
                print(f'{kind}: {title} — {artist}; sending...')
                await asyncio.to_thread(send_frame, esp, frame)
                print(f'ON SCREEN in {time.monotonic()-start:.2f}s')
                last_key = key
                next_try = 0.0
            except Exception as exc:
                print('Transfer/cover error:', repr(exc))
                next_try = time.monotonic()+1.0


def main():
    parser = argparse.ArgumentParser(description='Automatic Windows music display -> ESP32')
    parser.add_argument('--port', default='COM3')
    parser.add_argument('--poll', type=float, default=0.15)
    parser.add_argument('--save-thumbnail', action='store_true')
    parser.add_argument('--template-json', default='crop_template.json')
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print('Stopped')

if __name__ == '__main__':
    main()
