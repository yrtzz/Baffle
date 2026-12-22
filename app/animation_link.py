"""Prepare bounded RGB565 animation loops for the controller."""
import socket
import struct
import zlib

from PIL import Image, ImageOps, ImageSequence

from media import encode_rgb565

PORT = 40404
MAX_FRAMES = 24
COMPACT_FRAMES = 96
MIN_FRAME_MS = 50
MAX_LOOP_MS = 6000
MAX_GIF_BYTES = 5 * 1024 * 1024
SIZE = (240, 240)


def verify_gif(path):
    if path.stat().st_size > MAX_GIF_BYTES:
        raise ValueError('Choose a GIF no larger than 5 MB.')
    with Image.open(path, formats=('GIF',)) as source:
        if source.width * source.height > 4_000_000:
            raise ValueError('GIF dimensions are too large.')
        return source.is_animated


def encode_animation(path, *, compact=False):
    if not verify_gif(path):
        raise ValueError('This GIF contains only one frame.')
    durations = []
    total_ms = 0
    with Image.open(path, formats=('GIF',)) as source:
        for frame in ImageSequence.Iterator(source):
            remaining = MAX_LOOP_MS - total_ms
            if remaining < MIN_FRAME_MS:
                break
            duration = min(remaining, max(MIN_FRAME_MS, int(frame.info.get('duration') or 100)))
            durations.append(duration)
            total_ms += duration
            if total_ms == MAX_LOOP_MS:
                break
        count = min(len(durations), COMPACT_FRAMES if compact else MAX_FRAMES)
        boundaries = [i * len(durations) // count for i in range(count + 1)]
        entries = []
        size = (120, 120) if compact else SIZE
        source.seek(0)
        for start, end in zip(boundaries, boundaries[1:]):
            source.seek(start)
            canvas = Image.new('RGBA', size, 'black')
            canvas.alpha_composite(ImageOps.fit(source.convert('RGBA'), size, method=Image.Resampling.LANCZOS))
            entries.append((sum(durations[start:end]), encode_rgb565(canvas, size)))
    timing = struct.pack(f'<{len(entries)}H', *(duration for duration, _ in entries))
    return struct.pack('<H', len(entries)) + timing + b''.join(pixels for _, pixels in entries)


def send_animation(host, token, data):
    with socket.create_connection((host, PORT), timeout=10) as connection:
        connection.sendall(b'ANM1' + token + struct.pack('<II', len(data), zlib.crc32(data)))
        connection.sendall(data)
        with connection.makefile('rb') as stream:
            if stream.readline(64).strip() != b'OK':
                raise OSError('The controller did not accept the animation.')
