"""Small circular animation previews for the screen library."""
import io

from PIL import Image, ImageDraw, ImageOps, ImageSequence

SIZE = 96
MAX_FRAMES = 30


def thumbnail(image):
    result = ImageOps.fit(image.convert('RGBA'), (SIZE, SIZE), method=Image.Resampling.LANCZOS)
    mask = Image.new('L', result.size)
    ImageDraw.Draw(mask).ellipse((2, 2, SIZE - 3, SIZE - 3), fill=255)
    result.putalpha(mask)
    return result


def load_frames(source):
    if isinstance(source, bytes):
        source = io.BytesIO(source)
    with Image.open(source, formats=('GIF', 'PNG')) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError('Image dimensions too large')
        durations = []
        elapsed = 0
        for frame in ImageSequence.Iterator(image):
            duration = min(6000 - elapsed, max(50, int(frame.info.get('duration') or 100)))
            durations.append(duration)
            elapsed += duration
            if elapsed >= 6000:
                break
        if len(durations) <= 1:
            return [(thumbnail(image), 100)]
        count = min(len(durations), MAX_FRAMES)
        bounds = [i * len(durations) // count for i in range(count + 1)]
        frames = []
        for start, end in zip(bounds, bounds[1:]):
            image.seek(start)
            frames.append((thumbnail(image), sum(durations[start:end])))
        return frames


def animated_thumbnail(frames):
    if len(frames) < 2:
        return b''
    images, durations = zip(*frames)
    output = io.BytesIO()
    images[0].save(output, format='GIF', save_all=True, append_images=images[1:],
                   duration=list(durations), loop=0, disposal=2, optimize=True)
    return output.getvalue()
