import sys
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import custom_screens
from animation_link import MAX_GIF_BYTES, encode_animation


class CustomScreensTests(unittest.TestCase):
    def test_chord_in_either_order_suppresses_track_commands(self):
        for first, second in ((1, 3), (3, 1)):
            shortcut = custom_screens.ScreenShortcut()
            self.assertEqual(shortcut.press(first, 1.0), [])
            self.assertEqual(shortcut.press(second, 1.1), ['toggle_screen'])
            self.assertEqual(shortcut.flush(2.0), [])

    def test_single_presses_and_repeats_keep_their_actions(self):
        shortcut = custom_screens.ScreenShortcut()
        self.assertEqual(shortcut.press(3, 1.0), [])
        self.assertEqual(shortcut.press(3, 1.1), [3])
        self.assertEqual(shortcut.press(1, 1.5), [3])
        self.assertEqual(shortcut.flush(1.6), [])
        self.assertEqual(shortcut.flush(1.7), [1])

    def test_picture_import_and_remembered_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / 'Picture.png'
            Image.new('RGBA', (500, 300), (255, 0, 0, 128)).save(source)
            with (patch.object(custom_screens, 'LIBRARY', folder / 'screens'),
                  patch.object(custom_screens, 'SETTINGS', folder / 'screen_settings.json')):
                first = custom_screens.import_picture(source)
                second = custom_screens.import_picture(source)
                self.assertNotEqual(first, second)
                preview = custom_screens.circular_preview(first)
                self.assertEqual(preview.size, (240, 240))
                self.assertEqual(preview.getpixel((0, 0))[3], 0)
                self.assertEqual(preview.getpixel((120, 120)), (128, 0, 0, 255))
                custom_screens.save_selection(second, True)
                self.assertEqual(custom_screens.load_selection(), (second, True))
                second.unlink()
                self.assertEqual(custom_screens.load_selection(), (None, False))

    def test_common_formats_are_normalized_to_png(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch.object(custom_screens, 'LIBRARY', folder / 'screens'):
                for extension in ('png', 'jpg', 'webp', 'bmp', 'dib', 'tiff', 'gif', 'ico'):
                    with self.subTest(extension=extension):
                        source = folder / f'art.{extension}'
                        Image.new('RGB', (64, 64), 'red').save(source)
                        result = custom_screens.import_picture(source)
                        with Image.open(result) as picture:
                            self.assertEqual((picture.format, picture.mode, picture.size),
                                             ('PNG', 'RGB', (240, 240)))

    def test_gif_preserves_animation_and_apng_imports_first_frame(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            red = Image.new('RGB', (64, 64), 'red')
            green = Image.new('RGB', (64, 64), 'green')
            blue = Image.new('RGB', (64, 64), 'blue')
            gif = folder / 'animation.gif'
            red.save(gif, save_all=True, append_images=[green], duration=100)
            apng = folder / 'poster.apng'
            blue.save(apng, format='PNG', save_all=True, default_image=True,
                      append_images=[red, green], duration=100)
            with patch.object(custom_screens, 'LIBRARY', folder / 'screens'):
                stored = custom_screens.import_picture(gif)
                preview = custom_screens.circular_preview(stored)
                self.assertEqual(preview.getpixel((120, 120)), (255, 0, 0, 255))
                data = encode_animation(stored)
                self.assertEqual(struct.unpack_from('<HHH', data), (2, 100, 100))
                self.assertEqual(data[6:8], b'\x00\xf8')
                self.assertEqual(data[6 + 115200:8 + 115200], b'\x00\x04')
                with Image.open(custom_screens.import_picture(apng)) as picture:
                    self.assertEqual(picture.getpixel((120, 120)), (255, 0, 0))

    def test_rename_and_delete_selected_screen_update_saved_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / 'Original.png'
            Image.new('RGB', (64, 64), 'red').save(source)
            with (patch.object(custom_screens, 'LIBRARY', folder / 'screens'),
                  patch.object(custom_screens, 'SETTINGS', folder / 'selection.json')):
                selected = custom_screens.import_picture(source)
                other = custom_screens.import_picture(source)
                custom_screens.save_selection(selected, True)
                for name in ('../bad', 'NUL', other.stem.upper()):
                    with self.assertRaises(ValueError):
                        custom_screens.rename_picture(selected, name)
                renamed = custom_screens.rename_picture(selected, 'Renamed.png')
                self.assertEqual(renamed.name, 'Renamed.png')
                self.assertFalse(selected.exists())
                self.assertEqual(custom_screens.load_selection(), (renamed, True))
                renamed = custom_screens.rename_picture(renamed, 'renamed')
                self.assertEqual(renamed.name, 'renamed.png')
                custom_screens.delete_picture(renamed)
                self.assertEqual(custom_screens.load_selection(), (None, False))
                self.assertTrue(source.exists())
                self.assertEqual(custom_screens.library_paths(), [other])

    def test_compact_animation_preserves_short_frames_without_growing_upload(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'fast.gif'
            frames = [Image.new('RGB', (8, 8), (i * 2, 0, 0)) for i in range(80)]
            frames[0].save(source, save_all=True, append_images=frames[1:], duration=70)
            regular = encode_animation(source)
            compact = encode_animation(source, compact=True)
            self.assertEqual(struct.unpack_from('<H', regular)[0], 24)
            self.assertEqual(struct.unpack_from('<H', compact)[0], 80)
            self.assertEqual(sum(struct.unpack_from('<80H', compact, 2)), 5600)
            self.assertLess(len(compact), len(regular))

    def test_oversize_gif_rejected_on_import_and_if_already_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / 'large.gif'
            first = Image.new('RGB', (16, 16), 'red')
            first.save(source, save_all=True, append_images=[Image.new('RGB', (16, 16), 'blue')], duration=80)
            with source.open('ab') as file:
                file.truncate(MAX_GIF_BYTES + 1)
            with (patch.object(custom_screens, 'LIBRARY', folder),
                  patch.object(custom_screens, 'SETTINGS', folder / 'screen_settings.json')):
                with self.assertRaisesRegex(ValueError, '5 MB'):
                    custom_screens.import_picture(source)
                with self.assertRaisesRegex(ValueError, '5 MB'):
                    encode_animation(source)
                custom_screens.save_selection(source, True)
                self.assertEqual(custom_screens.load_selection(), (source, False))
