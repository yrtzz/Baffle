"""Full-duplex COV3 transport: one reader, one frame writer."""
import queue
import struct
import threading
import time
import zlib


class LinkLost(RuntimeError):
    """The current connection is no longer safe to use for another frame."""


def write_frame(esp, frame):
    if len(frame) != 240 * 240 * 2:
        raise ValueError('Bad frame size')
    header = b'COV3' + struct.pack('<II', len(frame), zlib.crc32(frame) & 0xffffffff)
    # The original full-frame transmission: no chunks, delays or protocol changes.
    if esp.write(header) != len(header) or esp.write(frame) != len(frame):
        raise LinkLost('Incomplete serial write; reconnect')
    esp.flush()


class SerialLink:
    def __init__(self, esp, stop_event, on_line):
        self.esp = esp
        self.stop_event = stop_event
        self.on_line = on_line
        self.lock = threading.Lock()
        self.pending = None
        self.failure = None
        self.closed = threading.Event()
        self.reader = threading.Thread(target=self._read, name='serial-rx', daemon=True)

    def start(self):
        self.reader.start()

    def _dispatch(self, line):
        if line == 'OK' or line.startswith('ERR'):
            with self.lock:
                if self.pending is not None:
                    self.pending.put(line)
                    return
        self.on_line(line)

    def _read(self):
        buf = bytearray()
        try:
            while not self.closed.is_set() and not self.stop_event.is_set():
                data = self.esp.read(max(1, min(4096, self.esp.in_waiting)))
                if not data:
                    continue
                buf.extend(data)
                while b'\n' in buf:
                    line, _, tail = buf.partition(b'\n')
                    buf = bytearray(tail)
                    self._dispatch(line.decode('ascii', errors='replace').strip())
                if len(buf) > 4096:
                    buf.clear()
        except Exception as exc:
            if not self.closed.is_set() and not self.stop_event.is_set():
                self.failure = exc

    def check(self):
        if self.failure is not None:
            raise LinkLost(f'Serial read failed: {self.failure}')
        if self.closed.is_set() or self.stop_event.is_set():
            raise LinkLost('Disconnected')

    def send_frame(self, frame):
        self._send(lambda: write_frame(self.esp, frame))

    def send_animation(self, data, *, compact=False):
        header = (b'GIF2' if compact else b'GIF1') + struct.pack('<II', len(data), zlib.crc32(data))

        def write_animation():
            if self.esp.write(header) != len(header):
                raise LinkLost('Incomplete GIF header')
            view = memoryview(data)
            for offset in range(0, len(view), 32768):
                self.check()
                chunk = view[offset:offset + 32768]
                if self.esp.write(chunk) != len(chunk):
                    raise LinkLost('Incomplete GIF data')
            self.esp.flush()

        self._send(write_animation)

    def configure_wifi(self, ssid, password):
        packet = b'WIF1' + bytes((len(ssid), len(password))) + ssid + password

        def send_settings():
            if self.esp.write(packet) != len(packet):
                raise LinkLost('Incomplete Wi-Fi configuration')
            self.esp.flush()

        self._send(send_settings)

    def resume_animation(self, signature):
        request = b'GON1' + struct.pack('<II', *signature)

        def write_resume():
            if self.esp.write(request) != len(request):
                raise LinkLost('Incomplete GIF resume command')
            self.esp.flush()

        return self._send(write_resume, allow_cache_miss=True)

    def _send(self, write, *, allow_cache_miss=False):
        self.check()
        response = queue.Queue()
        with self.lock:
            if self.pending is not None:
                raise RuntimeError('Another frame is already in flight')
            self.pending = response
        try:
            try:
                write()
            except Exception as exc:
                raise LinkLost(f'Serial write failed; reconnect: {exc}') from exc
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.check()
                try:
                    line = response.get(timeout=0.05)
                except queue.Empty:
                    continue
                if line == 'OK':
                    return True
                if allow_cache_miss and line == 'ERR_NO_ANIMATION':
                    return False
                raise RuntimeError('ESP32: ' + line)
            # A late OK cannot be safely associated with a subsequent COV3 frame.
            raise LinkLost('ESP32 did not send OK; reconnect')
        finally:
            with self.lock:
                self.pending = None

    def close(self):
        self.closed.set()
        if self.reader.is_alive():
            self.reader.join(timeout=1)
