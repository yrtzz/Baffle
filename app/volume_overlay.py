"""Transient Windows volume indicators, rendered on the Tk UI thread."""
import ctypes
from ctypes import wintypes as w
from contextlib import contextmanager
from functools import lru_cache
import logging
import os
from pathlib import Path
import time

from PIL import Image, ImageDraw
import psutil


HOLD_MS = 1350
FADE_MS = 250
FADE_FRAME_MS = 16
DIAMETER = 40
GAP = 6
FACE = '#161a22'
TRACK = '#424955'
ACCENT = '#8bc8ff'
ICON_DIR = Path(__file__).resolve().with_name('overlay_icons')

WS_POPUP = 0x80000000
OVERLAY_STYLE = (
    0x00000008    # WS_EX_TOPMOST
    | 0x00000020  # WS_EX_TRANSPARENT
    | 0x00000080  # WS_EX_TOOLWINDOW
    | 0x00080000  # WS_EX_LAYERED
    | 0x08000000  # WS_EX_NOACTIVATE
)
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 2
SPI_GETWORKAREA = 0x0030
DI_NORMAL = 3


class BitmapHeader(ctypes.Structure):
    _fields_ = [
        ('size', w.DWORD), ('width', w.LONG), ('height', w.LONG),
        ('planes', w.WORD), ('bits', w.WORD), ('compression', w.DWORD),
        ('image_size', w.DWORD), ('x_ppm', w.LONG), ('y_ppm', w.LONG),
        ('colors_used', w.DWORD), ('colors_important', w.DWORD),
    ]


class BlendFunction(ctypes.Structure):
    _fields_ = [('operation', w.BYTE), ('flags', w.BYTE),
                ('opacity', w.BYTE), ('alpha_format', w.BYTE)]


@lru_cache(maxsize=32)
def _lucide_icon(name, size):
    with Image.open(ICON_DIR / f'{name}.png') as source:
        return source.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)


def render_indicators(channels, scale, app_icon):
    """Render anti-aliased circles on a fully transparent surface."""
    oversample = 3
    step = round((DIAMETER + GAP) * scale)
    diameter = round(DIAMETER * scale)
    size = (diameter, step * (len(channels) - 1) + diameter)
    image = Image.new('RGBA', tuple(side * oversample for side in size))
    draw = ImageDraw.Draw(image)
    circle = diameter * oversample
    inset = max(1, round(1.5 * scale * oversample))
    ring_width = max(1, round(2 * scale * oversample))
    icon_size = max(1, round(18 * scale))

    for index, (_, value, _) in enumerate(channels):
        top = index * step * oversample

        ring = (inset, top + inset, circle - inset - 1, top + circle - inset - 1)
        draw.ellipse(ring, fill=FACE, outline=TRACK, width=ring_width)
        if value == 100:
            draw.ellipse(ring, outline=ACCENT, width=ring_width)
        elif value:
            draw.arc(ring, -90, -90 + 3.6 * value, fill=ACCENT, width=ring_width)

    image = image.resize(size, Image.Resampling.LANCZOS)
    for index, (mapping, value, pid) in enumerate(channels):
        icon = app_icon(pid, icon_size) if pid is not None else None
        if icon is None:
            name = 'monitor' if mapping == 'foreground' else 'app-window'
            if mapping == 'master':
                name = 'volume-x' if value == 0 else 'volume-2'
            icon = _lucide_icon(name, icon_size)
        offset = (diameter - icon_size) // 2
        image.alpha_composite(icon, (offset, index * step + offset))
    return image


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


class _LayeredWindow:
    def __init__(self):
        user = ctypes.WinDLL('user32', use_last_error=True)
        gdi = ctypes.WinDLL('gdi32', use_last_error=True)
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        ptr = ctypes.POINTER
        create_window = _bind(user, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR,
                              w.LPCWSTR, w.DWORD, w.INT, w.INT, w.INT, w.INT,
                              w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
        self.destroy = _bind(user, 'DestroyWindow', w.BOOL, w.HWND)
        self.show = _bind(user, 'ShowWindow', w.BOOL, w.HWND, w.INT)
        self.get_dpi = _bind(user, 'GetDpiForWindow', w.UINT, w.HWND)
        self.system_parameters = _bind(user, 'SystemParametersInfoW', w.BOOL,
                                       w.UINT, w.UINT, w.LPVOID, w.UINT)
        self.update = _bind(user, 'UpdateLayeredWindow', w.BOOL, w.HWND, w.HDC,
                            ptr(w.POINT), ptr(w.SIZE), w.HDC, ptr(w.POINT),
                            w.DWORD, ptr(BlendFunction), w.DWORD)
        self.create_dc = _bind(gdi, 'CreateCompatibleDC', w.HDC, w.HDC)
        self.create_bitmap = _bind(gdi, 'CreateDIBSection', w.HBITMAP, w.HDC,
                                   ptr(BitmapHeader), w.UINT, ptr(w.LPVOID), w.HANDLE, w.DWORD)
        self.select = _bind(gdi, 'SelectObject', w.HGDIOBJ, w.HDC, w.HGDIOBJ)
        self.delete_object = _bind(gdi, 'DeleteObject', w.BOOL, w.HGDIOBJ)
        self.delete_dc = _bind(gdi, 'DeleteDC', w.BOOL, w.HDC)
        self.flush = _bind(gdi, 'GdiFlush', w.BOOL)
        self.extract_icon = _bind(shell, 'SHDefExtractIconW', w.LONG, w.LPCWSTR, w.INT,
                                  w.UINT, ptr(w.HICON), ptr(w.HICON), w.UINT)
        self.draw_icon = _bind(user, 'DrawIconEx', w.BOOL, w.HDC, w.INT, w.INT, w.HICON,
                               w.INT, w.INT, w.UINT, w.HBRUSH, w.UINT)
        self.destroy_icon = _bind(user, 'DestroyIcon', w.BOOL, w.HICON)
        self.app_icon = lru_cache(maxsize=32)(self._app_icon)
        self.hwnd = create_window(OVERLAY_STYLE, 'Static', None, WS_POPUP,
                                  0, 0, 0, 0, None, None, None, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.frame = None

    @contextmanager
    def _bitmap(self, image):
        width, height = image.size
        info = BitmapHeader(ctypes.sizeof(BitmapHeader), width, -height, 1, 32)
        pixels = w.LPVOID()
        dc = self.create_dc(None)
        if not dc:
            raise ctypes.WinError(ctypes.get_last_error())
        bitmap = previous = None
        try:
            bitmap = self.create_bitmap(dc, ctypes.byref(info), 0, ctypes.byref(pixels), None, 0)
            if not bitmap:
                raise ctypes.WinError(ctypes.get_last_error())
            previous = self.select(dc, bitmap)
            if not previous:
                raise ctypes.WinError(ctypes.get_last_error())
            # UpdateLayeredWindow expects BGRA with premultiplied alpha.
            data = image.convert('RGBa').tobytes('raw', 'BGRa')
            ctypes.memmove(pixels, data, len(data))
            yield dc, pixels
        finally:
            if previous:
                self.select(dc, previous)
            if bitmap:
                self.delete_object(bitmap)
            self.delete_dc(dc)

    def _app_icon(self, pid, size):
        try:
            path = psutil.Process(pid).exe()
        except (psutil.Error, OSError):
            return None
        source_size = max(48, size * 2)
        icon = w.HICON()
        if self.extract_icon(path, 0, 0, ctypes.byref(icon), None, source_size) != 0 or not icon.value:
            return None
        try:
            background = Image.new('RGBA', (source_size, source_size), FACE)
            with self._bitmap(background) as (dc, pixels):
                if self.draw_icon(dc, 0, 0, icon, source_size, source_size, 0, None, DI_NORMAL):
                    self.flush()
                    data = ctypes.string_at(pixels, source_size * source_size * 4)
                    # GDI may leave the alpha byte unset for legacy icons.
                    picture = Image.frombytes('RGB', background.size, data, 'raw', 'BGRX')
                    return picture.resize((size, size), Image.Resampling.LANCZOS).convert('RGBA')
        finally:
            self.destroy_icon(icon)
        return None

    def display(self, channels):
        area = w.RECT()
        if not self.system_parameters(SPI_GETWORKAREA, 0, ctypes.byref(area), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        scale = (self.get_dpi(self.hwnd) or 96) / 96
        margin = round(14 * scale)
        position = w.POINT(area.left + margin, area.top + margin)
        image = render_indicators(channels, scale, self.app_icon)
        self.frame = (position, image)
        self.set_opacity(255)
        self.show(self.hwnd, SW_SHOWNOACTIVATE)

    def set_opacity(self, opacity):
        position, image = self.frame
        origin = w.POINT()
        blend = BlendFunction(0, 0, opacity, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
        size = w.SIZE(*image.size)
        with self._bitmap(image) as (dc, _):
            if not self.update(self.hwnd, None, ctypes.byref(position), ctypes.byref(size),
                               dc, ctypes.byref(origin), 0, ctypes.byref(blend), ULW_ALPHA):
                raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self.app_icon.cache_clear()
        self.destroy(self.hwnd)


class VolumeOverlay:
    def __init__(self, root):
        self.root = root
        self.window = None
        self.hide_job = None
        self.available = os.name == 'nt'

    def show(self, channels):
        if not self.available:
            return
        try:
            if self.window is None:
                self.window = _LayeredWindow()
            self.window.display(channels)
        except (OSError, AttributeError, ValueError):
            logging.exception('Volume overlay unavailable')
            self.close()
            self.available = False
            return
        self._cancel_hide()
        self.hide_job = self.root.after(HOLD_MS, self._fade, time.monotonic() + HOLD_MS / 1000)

    def _fade(self, started):
        self.hide_job = None
        fraction = max(0, 1 - (time.monotonic() - started) * 1000 / FADE_MS)
        if fraction <= 0:
            self.hide()
            return
        try:
            self.window.set_opacity(round(255 * min(fraction, 1)))
        except OSError:
            logging.exception('Could not fade the volume overlay')
            self.hide()
            return
        self.hide_job = self.root.after(FADE_FRAME_MS, self._fade, started)

    def _cancel_hide(self):
        if self.hide_job is not None:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None

    def hide(self):
        self._cancel_hide()
        if self.window is not None:
            self.window.show(self.window.hwnd, SW_HIDE)

    def close(self):
        self._cancel_hide()
        if self.window is not None:
            self.window.close()
            self.window = None
