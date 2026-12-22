"""Audio Mixer: full-duplex COV3 streaming and independent physical controls."""
import asyncio
import io
import queue
import threading
import time
import traceback
import logging
import sys
from pathlib import Path

import customtkinter as ctk
from PIL import Image
import serial
from serial.tools import list_ports

from audioSessions import active_app, get_apps, setAppValue, setVolume, update_volume_levels
from configManager import loadConfig, saveConfig
from media import (choose_session, windows_cover, media_kind, render_media,
                        encode_rgb565)
from serial_link import SerialLink, LinkLost
from pot_filter import PotFilter
from volume_overlay import VolumeOverlay
from paths import BASE, DATA
from version import VERSION
import cloud_update
import desktop_settings

BAUD = 921600
logging.basicConfig(filename=str(DATA/'mixer_debug.log'), level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', encoding='utf-8')
ctk.set_appearance_mode('dark')
ctk.set_default_color_theme('blue')


def send_media_key(button):
    """Use Windows media key events (prev/play-pause/next)."""
    import ctypes
    vk={1:0xB1,2:0xB3,3:0xB0}.get(button)
    if vk is None: return
    user32=ctypes.windll.user32
    user32.keybd_event(vk,0,0,0)
    user32.keybd_event(vk,0,0x0002,0)

class MixerApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title('AudioMeter · Desktop')
        self.geometry('980x700')
        self.minsize(840, 660)
        self.configure(fg_color='#101217')
        self.assignments = loadConfig()
        self.update_busy = False
        self.update_available = False
        self.events = queue.Queue()
        self.volume_overlay = VolumeOverlay(self)
        self.stop_event = threading.Event()
        self.worker = None
        self.connection_port = None
        self.auto_connect = True
        self.tray = None
        self.tray_thread = None
        self.last_values = {}
        self.settings_epoch = 0
        self.last_volume_apply = 0.0
        self.faders_enabled = False  # Safety: floating ADC pins must never change volume.
        self.serial_online = False
        self.cover_image = None
        self.build_ui()
        self.refresh_ports()
        self.refresh_apps()
        self.after(30, self.process_events)
        self.start_tray()
        self.protocol('WM_DELETE_WINDOW', self.hide_to_tray)
        self.after(500, self.reconnect)
        if cloud_update.available():
            self.after(1200, self.check_updates)

    def status(self, msg, good=False):
        self.state_text.configure(text=msg, text_color='#66dec4' if good else '#9ea9bd')

    def build_ui(self):
        header = ctk.CTkFrame(self, fg_color='transparent')
        header.pack(fill='x', padx=32, pady=(23, 13))
        ctk.CTkLabel(header, text='AUDIO', font=('Segoe UI', 29, 'bold'), text_color='#eef4ff').pack(side='left')
        ctk.CTkLabel(header, text=' / MIXER', font=('Segoe UI', 29), text_color='#8c9ab4').pack(side='left')
        self.update_btn = ctk.CTkButton(header, text='Check updates', width=130, height=30,
                                         fg_color='#2b3547', command=self.update_action)
        self.update_btn.pack(side='right')
        self.update_label = ctk.CTkLabel(header, text='v' + VERSION, font=('Segoe UI', 11), text_color='#73839c')
        self.update_label.pack(side='right', padx=12)

        panel = ctk.CTkFrame(self, fg_color='#1a1e27', corner_radius=16)
        panel.pack(fill='x', padx=30, pady=(0, 13))
        ctk.CTkLabel(panel, text='DEVICE', font=('Segoe UI', 11, 'bold'), text_color='#94a5c1').pack(side='left', padx=(18, 12), pady=15)
        self.port_menu = ctk.CTkComboBox(panel, width=145, height=34, values=['No ports'], fg_color='#252b38', border_color='#3a4458')
        self.port_menu.pack(side='left', padx=5)
        ctk.CTkButton(panel, text='↻', width=37, height=34, fg_color='#2b3547', command=self.refresh_ports).pack(side='left', padx=5)
        self.connect_btn = ctk.CTkButton(panel, text='Connect', width=100, height=34, fg_color='#387af0', hover_color='#2464d5', command=self.toggle_connection)
        self.connect_btn.pack(side='left', padx=(7, 10))
        self.state_text = ctk.CTkLabel(panel, text='Not connected', font=('Segoe UI', 12), text_color='#9ea9bd')
        self.state_text.pack(side='left', padx=7)

        body = ctk.CTkFrame(self, fg_color='transparent')
        body.pack(fill='both', expand=True, padx=30, pady=(0, 16))
        left = ctk.CTkFrame(body, fg_color='#1a1e27', corner_radius=16)
        left.pack(side='left', fill='both', expand=True, padx=(0, 10))
        right = ctk.CTkFrame(body, width=335, fg_color='#1a1e27', corner_radius=16)
        right.pack(side='right', fill='both')
        right.pack_propagate(False)
        ctk.CTkLabel(left, text='VOLUME MAPPING', font=('Segoe UI', 17, 'bold'), text_color='#e7ecf8').pack(anchor='w', padx=23, pady=(23, 3))
        ctk.CTkLabel(left, text='Assign each physical fader to a Windows audio session', font=('Segoe UI', 11), text_color='#8290a8').pack(anchor='w', padx=23, pady=(0, 11))
        self.menus, self.bars, self.pcts = {}, {}, {}
        for i in range(1,4):
            key = f'pot{i}'
            item = ctk.CTkFrame(left, fg_color='#242a36', corner_radius=12)
            item.pack(fill='x', padx=20, pady=7)
            ctk.CTkLabel(item, text=f'FADER 0{i}', font=('Segoe UI', 12, 'bold'), text_color='#bdc8dc').pack(anchor='w', padx=15, pady=(10,3))
            menu = ctk.CTkComboBox(item, height=32, values=['master','foreground'], fg_color='#303849', border_color='#48556b')
            menu.set(self.assignments.get(key, 'master'))
            menu.pack(fill='x', padx=14, pady=(0,8)); self.menus[key]=menu
            row=ctk.CTkFrame(item, fg_color='transparent'); row.pack(fill='x', padx=14, pady=(0,11))
            bar=ctk.CTkProgressBar(row, height=7, progress_color='#62a8ff', fg_color='#384155')
            bar.set(0); bar.pack(side='left', fill='x', expand=True, pady=8); self.bars[key]=bar
            pct=ctk.CTkLabel(row, text='--%', width=47, text_color='#adbad0'); pct.pack(side='right', padx=(11,0)); self.pcts[key]=pct
        self.fader_switch = ctk.CTkSwitch(
            left, text='Enable physical volume controls',
            command=self.on_fader_toggle, onvalue=True, offvalue=False,
            text_color='#e4e9f4', progress_color='#387af0')
        self.fader_switch.pack(anchor='w', padx=23, pady=(12, 2))
        self.fader_switch.deselect()
        self.fader_notice = ctk.CTkLabel(
            left, text='OFF — safe while potentiometers are disconnected',
            font=('Segoe UI', 11), text_color='#ffc075')
        self.fader_notice.pack(anchor='w', padx=23, pady=(0, 4))
        actions = ctk.CTkFrame(left, fg_color='transparent'); actions.pack(fill='x', padx=20, pady=(7,5))
        ctk.CTkButton(actions, text='Save mappings', height=34, command=self.save_settings, fg_color='#387af0').pack(side='left', padx=(0,8))
        ctk.CTkButton(actions, text='Refresh apps', height=34, command=self.refresh_apps, fg_color='#30394b').pack(side='left')
        ctk.CTkLabel(left, text='Live faders: GPIO1 / GPIO2 / GPIO4 · buttons: GPIO5 / GPIO6 / GPIO7',
                     font=('Segoe UI', 11), text_color='#7e8da7', wraplength=420).pack(anchor='w', padx=23, pady=(8,15))

        ctk.CTkLabel(right, text='NOW PLAYING', font=('Segoe UI', 17, 'bold'), text_color='#e7ecf8').pack(pady=(24,4))
        self.media_source = ctk.CTkLabel(right, text='WINDOWS MEDIA SESSION', font=('Segoe UI', 10, 'bold'), text_color='#6cb7f5')
        self.media_source.pack(pady=(0,15))
        self.cover_label = ctk.CTkLabel(right, text='◉', width=245, height=245, font=('Segoe UI', 70), text_color='#466081', fg_color='#111824', corner_radius=14)
        self.cover_label.pack(pady=(0,13))
        self.song_label = ctk.CTkLabel(right, text='Nothing playing', font=('Segoe UI', 16, 'bold'), text_color='#f1f4fb', wraplength=265)
        self.song_label.pack(padx=18, pady=(4,3))
        self.artist_label = ctk.CTkLabel(right, text='Play something to see its cover', font=('Segoe UI', 12), text_color='#91a1b7', wraplength=260)
        self.artist_label.pack(padx=18)
        ctk.CTkLabel(right, text='Cover art via Windows · no Spotify login', font=('Segoe UI', 10), text_color='#72839b').pack(side='bottom', pady=(9,14))
        if desktop_settings.startup_supported():
            self.startup_switch = ctk.CTkSwitch(right, text='Start with Windows', command=self.toggle_startup,
                                                 font=('Segoe UI', 11))
            self.startup_switch.pack(side='bottom', pady=(0,6))
            if desktop_settings.startup_enabled():
                self.startup_switch.select()

    def toggle_startup(self):
        try:
            desktop_settings.set_startup(bool(self.startup_switch.get()))
        except Exception as exc:
            if desktop_settings.startup_enabled():
                self.startup_switch.select()
            else:
                self.startup_switch.deselect()
            self.status('Startup setting: ' + str(exc)[:100])

    def update_action(self):
        if self.update_available:
            self.start_update()
        else:
            self.check_updates()

    def check_updates(self):
        if self.update_busy:
            return
        self.update_busy = True
        self.update_btn.configure(state='disabled', text='Checking...')
        def worker():
            try:
                self.events.put(('update_check', cloud_update.check()))
            except Exception as exc:
                self.events.put(('update_check', ('error', str(exc)[:160])))
        threading.Thread(target=worker, daemon=True).start()

    def start_update(self):
        if self.update_busy:
            return
        self.update_busy = True
        self.update_btn.configure(state='disabled', text='Updating...')
        def worker():
            try:
                self.events.put(('update_done', cloud_update.install()))
            except Exception as exc:
                self.events.put(('update_check', ('error', str(exc)[:160])))
        threading.Thread(target=worker, daemon=True).start()

    def refresh_ports(self, devices=None):
        if devices is None:
            devices = list(list_ports.comports())
        ports = [p.device for p in devices]
        self.port_menu.configure(values=ports or ['No ports'])
        current = self.port_menu.get()
        if current not in ports:
            self.port_menu.set(desktop_settings.preferred_port(devices) or
                               ('Select port' if ports else 'No ports'))

    def refresh_apps(self):
        try:
            apps=list(dict.fromkeys(['master','foreground',*get_apps()]))
            for menu in self.menus.values():
                cur=menu.get()
                menu.configure(values=apps if cur in apps else [cur,*apps])
        except Exception as exc:
            self.status(f'Audio discovery: {exc}')

    def on_fader_toggle(self):
        enabled = bool(self.fader_switch.get())
        if enabled:
            self.assignments = {key: menu.get().strip() for key, menu in self.menus.items()}
        self.settings_epoch += 1
        self.faders_enabled = enabled
        if enabled:
            self.fader_notice.configure(text='ON — connected potentiometers now control sound', text_color='#69dfb7')
            self.status('Volume control enabled: ensure all three potentiometers are wired', good=True)
        else:
            self.volume_overlay.hide()
            self.fader_notice.configure(text='OFF — volume changes disabled', text_color='#ffc075')
            self.status('Physical faders disabled — audio is protected', good=True)

    def save_settings(self):
        self.assignments = {key: menu.get().strip() for key, menu in self.menus.items()}
        saveConfig(self.assignments)
        self.settings_epoch += 1
        self.volume_overlay.hide()
        self.status('Volume mappings saved', good=True)

    def toggle_connection(self):
        if self.worker and self.worker.is_alive():
            self.auto_connect = False
            self.stop_event.set()
            self.volume_overlay.hide()
            self.connect_btn.configure(state='disabled', text='Closing...')
            return
        port=self.port_menu.get()
        if not port or port not in [p.device for p in list_ports.comports()]: return self.status('Select a COM port')
        self.auto_connect = True
        self.connect(port)

    def reconnect(self):
        if self.auto_connect:
            try:
                devices = list(list_ports.comports())
                if self.worker and self.worker.is_alive():
                    if self.connection_port not in {device.device for device in devices}:
                        self.stop_event.set()
                        self.volume_overlay.hide()
                        self.set_tray_status('Disconnected')
                        self.status('Controller disconnected. Waiting to reconnect...')
                else:
                    port = desktop_settings.remembered_port(devices)
                    if port:
                        self.refresh_ports(devices)
                        self.port_menu.set(port)
                        self.connect(port)
            except OSError:
                logging.exception('Could not find the remembered controller')
        self.after(2500, self.reconnect)

    def connect(self, port):
        self.connection_port = port
        self.stop_event.clear()
        self.set_tray_status('Connecting')
        self.worker=threading.Thread(target=self.serial_worker, args=(port,), daemon=True)
        self.worker.start()
        self.connect_btn.configure(text='Disconnect')
        self.status(f'Connecting to {port}...')
        logging.info('Connecting to %s', port)

    def serial_worker(self, port):
        # A separate audio worker consumes only the latest pot sample.
        # The serial reader never waits on Windows audio APIs or artwork.
        latest_pots = queue.Queue(maxsize=1)
        finished = threading.Event()
        received_pots = threading.Event()
        pot_filter = PotFilter()  # independent per connection; never filters buttons or cover data

        def on_line(line):
            if line.startswith('POT,'):
                try:
                    values = [max(0, min(100, int(v))) for v in line.split(',')[1:]]
                    if len(values) != 3:
                        return
                except ValueError:
                    return
                values = pot_filter.update(values)
                received_pots.set()
                self.events.put(('pots', values))
                try:
                    latest_pots.get_nowait()
                except queue.Empty:
                    pass
                latest_pots.put_nowait(values)
            elif line.startswith('BTN,'):
                try:
                    button = int(line.split(',')[1])
                    if button in (1, 2, 3):
                        send_media_key(button)
                        self.events.put(('button', button))
                except Exception:
                    logging.exception('Media key failed')
            elif line.startswith('ERR'):
                self.events.put(('status', (f'ESP32: {line}', False)))
                logging.error('ESP32: %s', line)
            elif line:
                logging.info('Serial: %s', line)

        def audio_worker():
            import comtypes
            comtypes.CoInitialize()
            applied = {}
            previous_values = None
            epoch = -1
            try:
                while not finished.is_set() and not self.stop_event.is_set():
                    try:
                        values = latest_pots.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    moved = [old != new for old, new in zip(previous_values or values, values)]
                    previous_values = values
                    if not self.faders_enabled:
                        continue
                    current_epoch = self.settings_epoch
                    if epoch != current_epoch:
                        applied.clear()
                        epoch = current_epoch
                    assignments = dict(self.assignments)
                    targets = []
                    levels = {}
                    show_overlay = False
                    for i, value in enumerate(values, 1):
                        if finished.is_set() or self.stop_event.is_set() or not self.faders_enabled or self.settings_epoch != epoch:
                            break
                        mapping = assignments.get(f'pot{i}', 'master')
                        target_key = None
                        try:
                            target = active_app() if mapping == 'foreground' else mapping
                            # Different knobs can address the same Windows volume.
                            target_key = (mapping == 'master', target.casefold()) if target else None
                            if not target or applied.get(i) == (target_key, value):
                                continue
                            if mapping == 'master':
                                setVolume(value)
                            elif not setAppValue(target, value):
                                continue  # session may open later
                            applied[i] = (target_key, value)
                            levels[target_key] = (value, None)
                            show_overlay |= moved[i - 1]
                        except Exception as exc:
                            logging.exception('Volume control failed')
                            self.events.put(('status', (f'Volume control: {exc}', False)))
                        finally:
                            targets.append((mapping, target_key))
                    if show_overlay and len(targets) == len(values):
                        try:
                            update_volume_levels({key for _, key in targets if key is not None}, levels)
                        except Exception:
                            logging.exception('Could not read current volumes for the overlay')
                        channels = [(mapping, *levels.get(key, (None, None)))
                                    for mapping, key in targets]
                        self.events.put(('volume_overlay', (epoch, channels)))
            finally:
                comtypes.CoUninitialize()

        volume_thread = threading.Thread(target=audio_worker, name='volume-control', daemon=True)
        try:
            async def main():
                with serial.Serial(port, BAUD, timeout=0.05, write_timeout=10) as esp:
                    link = SerialLink(esp, self.stop_event, on_line)
                    link.start()
                    volume_thread.start()
                    try:
                        await asyncio.sleep(2)
                        link.check()
                        self.events.put(('status', (f'Connected to {port} · cover streaming', True)))
                        self.events.put(('tray_status', 'Connected'))
                        logging.info('Serial open: %s at %s', port, BAUD)
                        device = None
                        try:
                            device = next((p for p in list_ports.comports() if p.device == port), None)
                            if device is not None and received_pots.is_set():
                                desktop_settings.remember_device(device)
                                device = None
                        except Exception:
                            logging.exception('Could not save selected device')
                        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
                        mgr = await asyncio.wait_for(GlobalSystemMediaTransportControlsSessionManager.request_async(), 5)
                        previous = None
                        next_refresh = 0
                        while not self.stop_event.is_set():
                            link.check()
                            if device is not None and received_pots.is_set():
                                try:
                                    desktop_settings.remember_device(device)
                                except OSError:
                                    logging.exception('Could not save selected device')
                                device = None
                            await asyncio.sleep(.12)
                            try:
                                session = choose_session(mgr)
                                if session is None:
                                    if previous is not None:
                                        previous = None
                                        self.events.put(('idle', None))
                                    continue
                                props = await asyncio.wait_for(session.try_get_media_properties_async(), 2)
                                if not props or not props.title:
                                    continue
                                sid = str(session.source_app_user_model_id)
                                title = str(props.title).strip()
                                artist = str(props.artist).strip()
                                kind = media_kind(sid, title, artist)
                                key = (sid, title, artist)
                                if key == previous or time.monotonic() < next_refresh:
                                    continue
                                raw = await asyncio.wait_for(windows_cover(props), 3)
                                image = await asyncio.to_thread(render_media, raw, title, artist, kind, str(BASE/'crop_template.json'))
                                self.events.put(('media', (title, artist, kind, image)))
                                frame = await asyncio.to_thread(encode_rgb565, image)
                                # The cover worker is the only writer. The independent
                                # serial reader handles POT/BTN and forwards OK/ERR.
                                link.send_frame(frame)
                                logging.info('COV3 frame sent: %s', title)
                                previous = key
                                self.events.put(('status', (f'Connected to {port} · cover sent', True)))
                            except LinkLost:
                                raise
                            except Exception as exc:
                                logging.exception('Cover read / COV3 transfer failed')
                                self.events.put(('status', (f'Cover transfer: {str(exc)[:100]}', False)))
                                next_refresh = time.monotonic() + 1.0
                    finally:
                        finished.set()
                        link.close()
            asyncio.run(main())
        except Exception as exc:
            if not self.stop_event.is_set():
                logging.exception('Connection worker error')
                self.events.put(('status', (f'Connection error: {str(exc)[:100]}', False)))
        finally:
            finished.set()
            if volume_thread.is_alive():
                volume_thread.join(timeout=2)
            logging.info('Connection worker ended')
            self.events.put(('closed', None))

    def process_events(self):
        overlay_channels = None
        while True:
            try: typ,data=self.events.get_nowait()
            except queue.Empty: break
            if typ=='status': self.status(*data)
            elif typ=='tray_status':
                if not self.stop_event.is_set():
                    self.set_tray_status(data)
            elif typ=='tray_open':
                self.deiconify()
                self.lift()
            elif typ=='tray_exit':
                self.close()
                return
            elif typ=='media':
                title,artist,kind,image=data
                self.song_label.configure(text=title[:70]); self.artist_label.configure(text=artist[:65] or 'Unknown artist')
                self.media_source.configure(text=kind.upper())
                from PIL import ImageOps
                picture=ImageOps.fit(image, (230,230), method=Image.Resampling.LANCZOS)
                self.cover_image=ctk.CTkImage(light_image=picture,dark_image=picture,size=(230,230))
                self.cover_label.configure(image=self.cover_image,text='')
            elif typ=='pots':
                for i,value in enumerate(data,1):
                    key=f'pot{i}'
                    self.bars[key].set(value/100)
                    self.pcts[key].configure(text=f'{value}%')
            elif typ=='volume_overlay':
                epoch, channels = data
                if epoch == self.settings_epoch:
                    overlay_channels = channels
            elif typ=='button':
                self.status(f'Button {data} pressed · media shortcut sent',good=True)
            elif typ=='idle':
                self.song_label.configure(text='Nothing playing'); self.artist_label.configure(text='Waiting for media')
            elif typ=='update_check':
                self.update_busy = False
                state, value = data
                self.update_available = state == 'new'
                self.update_btn.configure(state='normal',
                    text=('Update to ' + value) if self.update_available else 'Check updates',
                    fg_color='#387af0' if self.update_available else '#2b3547')
                if self.update_available:
                    self.update_label.configure(text='v' + VERSION + ' · update ready')
                elif state == 'latest':
                    self.update_label.configure(text='v' + VERSION + ' · up to date')
                else:
                    self.update_label.configure(text='v' + VERSION)
                    self.status(value)
            elif typ=='update_done':
                self.update_busy = False
                if data:
                    try:
                        cloud_update.relaunch_after_exit()
                        self.close()
                        return
                    except Exception as exc:
                        self.status('Installed; reopen from the desktop shortcut: ' + str(exc)[:80])
                self.update_btn.configure(state='normal', text='Check updates', fg_color='#2b3547')
                self.update_available = False
            elif typ=='closed':
                overlay_channels = None
                self.volume_overlay.hide()
                self.connect_btn.configure(state='normal',text='Connect')
                self.set_tray_status('Disconnected')
        if overlay_channels is not None and self.faders_enabled and not self.stop_event.is_set():
            self.volume_overlay.show(overlay_channels)
        self.after(100,self.process_events)

    def start_tray(self):
        if sys.platform != 'win32':
            return
        try:
            import pystray
            from volume_overlay import ICON_DIR

            with Image.open(ICON_DIR / 'volume-2.png') as picture:
                icon = picture.convert('RGBA')
            self.tray = pystray.Icon('AudioMeter', icon, 'AudioMeter · Disconnected', menu=pystray.Menu(
                pystray.MenuItem('Open settings', lambda *_: self.events.put(('tray_open', None)), default=True),
                pystray.MenuItem('Exit', lambda *_: self.events.put(('tray_exit', None))),
            ))
            self.tray_thread = threading.Thread(target=self.tray.run, name='system-tray', daemon=True)
            self.tray_thread.start()
        except Exception:
            logging.exception('Could not start the system tray icon')
            self.tray = None

    def set_tray_status(self, status):
        if self.tray is not None:
            self.tray.title = f'AudioMeter · {status}'

    def hide_to_tray(self):
        if self.tray is not None and self.tray_thread.is_alive() and self.tray.visible:
            self.withdraw()
        else:
            self.close()

    def close(self):
        self.stop_event.set()
        self.volume_overlay.close()
        if self.tray is not None:
            self.tray.stop()
        self.destroy()

if __name__=='__main__':
    import os
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateMutexW(None, False, r'Local\AudioMeterDesktop')
        if handle and ctypes.get_last_error() == 183:
            kernel.CloseHandle(handle)
            raise SystemExit(0)
        try:
            MixerApp().mainloop()
        finally:
            if handle:
                kernel.CloseHandle(handle)
    else:
        MixerApp().mainloop()
