"""Hardware-independent tests for the full-duplex COV3 link."""
import struct
import sys
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from serial_link import SerialLink, LinkLost


class FakeSerial:
    def __init__(self, reply=b'OK\r\n'):
        self.cv = threading.Condition()
        self.rx = bytearray()
        self.writes = []
        self.writing = threading.Event()
        self.release = threading.Event()
        self.reply = reply

    @property
    def in_waiting(self):
        with self.cv:
            return len(self.rx)

    def read(self, size):
        with self.cv:
            if not self.rx:
                self.cv.wait(0.02)
            result = bytes(self.rx[:size])
            del self.rx[:size]
            return result

    def feed(self, data):
        with self.cv:
            self.rx.extend(data)
            self.cv.notify_all()

    def write(self, data):
        self.writes.append(bytes(data))
        if len(data) > 12:
            self.writing.set()
            if not self.release.wait(2):
                raise TimeoutError('fake write timed out')
            if self.reply:
                self.feed(self.reply)
        return len(data)

    def flush(self):
        pass


class LinkTests(unittest.TestCase):
    def setup_link(self, reply=b'OK\r\n'):
        esp = FakeSerial(reply)
        stop = threading.Event()
        seen = []
        got_controls = threading.Event()

        def on_line(line):
            seen.append(line)
            if 'POT,25,50,75' in seen and 'BTN,3' in seen:
                got_controls.set()

        link = SerialLink(esp, stop, on_line)
        link.start()
        self.addCleanup(link.close)
        return esp, stop, seen, got_controls, link

    def test_controls_during_blocked_full_frame_write(self):
        esp, stop, seen, controls, link = self.setup_link()
        frame = bytes(range(256)) * 450
        errors = []
        def send():
            try:
                link.send_frame(frame)
            except Exception as e:
                errors.append(e)
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        try:
            self.assertTrue(esp.writing.wait(1))
            esp.feed(b'PO')
            time.sleep(0.03)
            esp.feed(b'T,25,50,75\r\nBTN,3\n')
            self.assertTrue(controls.wait(1), 'Controls must arrive before frame write completes')
            self.assertTrue(sender.is_alive())
        finally:
            esp.release.set()
            sender.join(2)
        self.assertFalse(sender.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(esp.writes, [b'COV3' + struct.pack('<II', len(frame), zlib.crc32(frame) & 0xffffffff), frame])
        self.assertEqual(seen, ['POT,25,50,75', 'BTN,3'])

    def test_esp_error_not_lost_or_delivered_as_telemetry(self):
        esp, _, seen, _, link = self.setup_link(b'BTN,2\r\nERR_CRC\r\n')
        esp.release.set()
        with self.assertRaisesRegex(RuntimeError, 'ERR_CRC'):
            link.send_frame(bytes(115200))
        self.assertEqual(seen, ['BTN,2'])

    def test_disconnect_interrupts_ack_wait(self):
        esp, stop, _, _, link = self.setup_link(b'')
        esp.release.set()
        errors = []
        def send():
            try:
                link.send_frame(bytes(115200))
            except Exception as e:
                errors.append(e)
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        self.assertTrue(esp.writing.wait(1))
        stop.set()
        sender.join(1)
        self.assertFalse(sender.is_alive())
        self.assertIsInstance(errors[0], LinkLost)

    def test_repeat_frames_and_unsolicited_status(self):
        esp, _, seen, _, link = self.setup_link()
        esp.release.set()
        esp.feed(b'READY\n')
        link.send_frame(bytes(115200))
        link.send_frame(bytes([7]) * 115200)
        self.assertEqual(len(esp.writes), 4)
        self.assertEqual(seen, ['READY'])

    def test_usb_animation_upload_keeps_receiving_controls(self):
        esp, _, seen, controls, link = self.setup_link(b'')
        data = b'x' * 115204
        errors = []

        def upload():
            try:
                link.send_animation(data, compact=True)
            except Exception as exc:
                errors.append(exc)

        sender = threading.Thread(target=upload, daemon=True)
        sender.start()
        try:
            self.assertTrue(esp.writing.wait(1))
            esp.feed(b'POT,25,50,75\nBTN,3\n')
            self.assertTrue(controls.wait(1))
        finally:
            esp.release.set()
            esp.feed(b'OK\n')
            sender.join(2)
        self.assertFalse(sender.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(esp.writes[0], b'GIF2' + struct.pack('<II', len(data), zlib.crc32(data)))
        self.assertEqual(b''.join(esp.writes[1:]), data)
        self.assertLessEqual(max(map(len, esp.writes[1:])), 32768)
        self.assertEqual(seen, ['POT,25,50,75', 'BTN,3'])

    def test_usb_gif_resume_distinguishes_cache_hit_and_miss(self):
        esp, _, _, _, link = self.setup_link()
        signature = (115204, 42)
        for response, expected in ((b'OK\n', True), (b'ERR_NO_ANIMATION\n', False)):
            def write_and_reply(data):
                esp.feed(response)
                return len(data)

            with patch.object(esp, 'write', side_effect=write_and_reply) as write:
                self.assertIs(link.resume_animation(signature), expected)
                write.assert_called_once_with(b'GON1' + struct.pack('<II', *signature))


if __name__ == '__main__':
    unittest.main()
