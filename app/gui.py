"""Audio Mixer: full-duplex COV3 streaming and independent physical controls."""
import asyncio
from dataclasses import dataclass
import io
import queue
import threading
import time
import traceback
import logging
import sys
import zlib
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps
import serial
from serial.tools import list_ports

from audioSessions import foreground_window, get_apps, setAppValue, setVolume, update_volume_levels
from configManager import loadConfig, saveConfig
from media import (choose_session, windows_cover, media_kind, render_media,
                        encode_rgb565)
from serial_link import SerialLink, LinkLost
from pot_filter import PotFilter
from volume_overlay import VolumeOverlay
from paths import BASE, DATA
from version import VERSION
from patch_notes import PATCH_NOTES, github_patch_notes
import cloud_update
import desktop_settings
import custom_screens
from animation_link import MAX_GIF_BYTES, encode_animation
import session_store
from community import CommunityClient, CommunityError, SessionExpired
from hover_preview import HoverPreview
from screen_previews import load_frames

BAUD = 921600
PLAY, PAUSE = '\ue768', '\ue769'  # Segoe MDL2 Assets
logging.basicConfig(filename=str(DATA/'mixer_debug.log'), level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', encoding='utf-8')
ctk.set_appearance_mode('dark')
ctk.set_default_color_theme('blue')
ACCENT = '#5264ee'
ICON = BASE / 'baffle.ico'
TARGETS = {'master': 'System volume', 'foreground': 'Active app'}
for widget in ('CTkButton', 'CTkSwitch', 'CTkSegmentedButton'):
    theme = ctk.ThemeManager.theme[widget]
    if widget == 'CTkSegmentedButton':
        theme.update(selected_color=ACCENT, selected_hover_color='#6475ff',
                     fg_color='#202335', unselected_color='#202335', unselected_hover_color='#333850')
    elif widget == 'CTkButton':
        theme.update(fg_color=ACCENT, hover_color='#6475ff', corner_radius=9)
    else:
        theme.update(progress_color=ACCENT)



CONNECT_STEP_INTERVAL = .045


@dataclass
class VolumeChange:
    target: str
    current: int
    goal: int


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
        self.title('Baffle')
        self.iconbitmap(str(ICON))
        self.geometry('980x700')
        self.minsize(840, 660)
        self.configure(fg_color='#10121d')
        self.assignments = loadConfig()
        self.faders_enabled = self.assignments.pop('faders_enabled')
        self.minimize_to_tray = self.assignments.pop('minimize_to_tray')
        self.update_busy = False
        self.update_available = False
        self.notes_loading = False
        self.notes_loaded = False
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
        self.serial_online = False
        self.cover_image = None
        self.screen_choice, custom_active = custom_screens.load_selection()
        self.active_screen = self.screen_choice if custom_active else None
        self.screen_shortcut = custom_screens.ScreenShortcut()
        self.usb_animation_ready = False
        self.community = CommunityClient()
        self.community_session = None
        self.community_loaded = False
        self.community_busy = False
        self.community_screens = []
        self.community_downloads = set()
        self.hover_preview = HoverPreview(self, self.community_work)
        self.moderation_tab = None
        self.moderation_loading = False
        self.moderation_uid = None
        self.moderation_submission = None
        self.build_ui()
        self.renew_timer = None
        self.refresh_ports()
        self.refresh_apps()
        try:
            token = session_store.load()
        except (OSError, ValueError):
            self.community_status.configure(text='Could not restore your account. Sign in again.')
        else:
            if token:
                self.renew_session(token)
        self.after(15, self.process_events)
        self.start_tray()
        self.protocol('WM_DELETE_WINDOW', self.hide_to_tray)
        self.current_artwork = None
        self.playing = False
        self.pending_playback = None
        self.play_animation = None
        self.playback_stop = threading.Event()
        threading.Thread(target=self.watch_playback, name='playback-state', daemon=True).start()
        self.after(500, self.reconnect)
        if cloud_update.available():
            self.after(1200, self.check_updates)

    def status(self, msg, good=False):
        if self.notice_timer:
            self.after_cancel(self.notice_timer)
        self.state_text.configure(text=msg[:54], text_color='#aab6ff' if good else '#ffbb93')
        self.notice_timer = self.after(3500, self.show_connection)

    def show_connection(self):
        self.notice_timer = None
        self.state_text.configure(text='●  ' + self.connection_state,
                                  text_color='#69dfba' if self.connection_state == 'Connected' else '#abb3cc')

    def build_ui(self):
        header = ctk.CTkFrame(self, fg_color='transparent')
        header.pack(fill='x', padx=32, pady=(24, 8))
        with Image.open(ICON) as icon:
            logo = ctk.CTkImage(dark_image=icon.convert('RGBA'), size=(38, 38))
        ctk.CTkLabel(header, text='  Baffle', image=logo, compound='left',
                     font=('Segoe UI', 26, 'bold')).pack(side='left')
        self.connect_btn = ctk.CTkButton(header, text='Connect', width=110, height=36,
                                         command=self.toggle_connection)
        self.connect_btn.pack(side='right')
        self.state_text = ctk.CTkLabel(header, text='Disconnected', text_color='#abb3cc')
        self.state_text.pack(side='right', padx=18)
        self.notice_timer = None
        self.connection_state = 'Disconnected'

        self.tabs = ctk.CTkTabview(self, fg_color='#10121d', anchor='nw', command=self.on_tab_changed)
        self.tabs.pack(fill='both', expand=True, padx=24, pady=(0, 12))
        body = self.tabs.add('Mixer')
        self.build_screen_tabs(self.tabs.add('Screens'))
        self.build_settings(self.tabs.add('Settings'))
        notes = self.tabs.add('Patch Notes')
        self.notes_status = ctk.CTkLabel(notes, text='', text_color='#8290a8')
        self.notes_status.pack(anchor='w', padx=12)
        self.notes_history = ctk.CTkScrollableFrame(notes, fg_color='#191c2b', corner_radius=16)
        self.notes_history.pack(fill='both', expand=True, pady=4)
        self.render_patch_notes(PATCH_NOTES)
        left = ctk.CTkFrame(body, fg_color='#191c2b', corner_radius=16)
        left.pack(side='left', fill='both', expand=True, padx=(0, 10))
        right = ctk.CTkFrame(body, width=335, fg_color='#191c2b', corner_radius=16)
        right.pack(side='right', fill='both')
        right.pack_propagate(False)
        heading = ctk.CTkFrame(left, fg_color='transparent')
        heading.pack(fill='x', padx=24, pady=(22, 10))
        ctk.CTkLabel(heading, text='Volume controls', font=('Segoe UI', 20, 'bold')).pack(side='left')
        ctk.CTkButton(heading, text='Refresh apps', width=104, fg_color='#30354b',
                      command=self.refresh_apps).pack(side='right')
        self.menus, self.bars, self.pcts = {}, {}, {}
        self.targets = {label: key for key, label in TARGETS.items()}
        for i in range(1, 4):
            key = f'pot{i}'
            item = ctk.CTkFrame(left, fg_color='#23273a', corner_radius=14)
            item.pack(fill='both', expand=True, padx=20, pady=(8, 16 if i == 3 else 4))
            inner = ctk.CTkFrame(item, fg_color='transparent')
            inner.pack(fill='x', expand=True, padx=18)
            row = ctk.CTkFrame(inner, fg_color='transparent')
            row.pack(fill='x')
            ctk.CTkLabel(row, text=f'Knob {i}', font=('Segoe UI', 14, 'bold'),
                         text_color='#cfd4eb').pack(side='left')
            pct = ctk.CTkLabel(row, text='—', font=('Segoe UI', 20, 'bold'))
            pct.pack(side='right')
            self.pcts[key] = pct
            menu = ctk.CTkComboBox(inner, height=35, values=list(TARGETS.values()), state='readonly',
                                   fg_color='#171a29', border_width=0, button_color='#353b55',
                                   button_hover_color=ACCENT, command=self.on_mapping_selected)
            target = self.assignments.get(key, 'master')
            menu.set(self.target_label(target))
            menu.pack(fill='x', pady=(7, 15))
            self.menus[key] = menu
            bar = ctk.CTkProgressBar(inner, height=6, progress_color='#8090ff', fg_color='#3a4058')
            bar.set(0)
            bar.pack(fill='x')
            self.bars[key] = bar

        ctk.CTkLabel(right, text='Now playing', font=('Segoe UI', 20, 'bold')).pack(anchor='w', padx=24, pady=22)
        self.cover_label = ctk.CTkLabel(right, text='♫', width=230, height=230, font=('Segoe UI', 62),
                                        text_color='#7887da', fg_color='transparent', corner_radius=0)
        self.cover_label.pack(pady=(12, 20))
        self.song_label = ctk.CTkLabel(right, text='Nothing playing', font=('Segoe UI', 17, 'bold'), wraplength=280)
        self.song_label.pack(padx=18)
        self.artist_label = ctk.CTkLabel(right, text='', text_color='#adb5d1', wraplength=275)
        self.artist_label.pack(padx=18)
        controls = ctk.CTkFrame(right, fg_color='transparent')
        controls.pack(pady=12)
        for number, symbol in enumerate(('\ue892', PLAY, '\ue893'), 1):
            button = ctk.CTkButton(controls, text=symbol, font=('Segoe MDL2 Assets', 16),
                                   width=52, height=42, fg_color=ACCENT if number == 2 else '#2c3147',
                                   command=lambda key=number: self.media_key(key))
            button.pack(side='left', padx=5)
            if number == 2:
                self.play_button = button

    def media_key(self, key):
        if key == 2:
            desired = not (self.pending_playback if self.pending_playback is not None else self.playing)
            self.pending_playback = desired
            self.animate_play_button(desired)
            if hasattr(self, 'playback_timeout'):
                self.after_cancel(self.playback_timeout)
            self.playback_timeout = self.after(1000, self.confirm_playback)
        send_media_key(key)

    def confirm_playback(self):
        self.pending_playback = None
        self.animate_play_button(self.playing)

    def animate_play_button(self, playing):
        symbol = PAUSE if playing else PLAY
        if self.play_button.cget('text') == symbol:
            return
        if self.play_animation:
            self.after_cancel(self.play_animation)
        # Start with the new glyph immediately, then bring it up to full contrast.
        shades = ('#b0b9ff', '#c4cbff', '#dbdfff', '#eff1ff', '#ffffff')
        self.play_button.configure(text=symbol)

        def fade(index):
            self.play_button.configure(text_color=shades[index])
            self.play_animation = self.after(22, fade, index + 1) if index + 1 < len(shades) else None

        fade(0)

    def watch_playback(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

        async def load_artwork(session, key):
            props = await asyncio.wait_for(session.try_get_media_properties_async(), 2)
            if not props or not props.title:
                return None
            title, artist = str(props.title).strip(), str(props.artist).strip()
            track = (str(session.source_app_user_model_id), title, artist, str(props.album_title))
            if track == key:
                return key
            raw = await asyncio.wait_for(windows_cover(props), 3)
            kind = media_kind(track[0], title, artist)
            image = await asyncio.to_thread(render_media, raw, title, artist, kind, str(BASE/'crop_template.json'))
            self.current_artwork = (track, image)
            self.events.put(('media', (title, artist, image)))
            return track

        def clear_artwork():
            if self.current_artwork is not None:
                self.current_artwork = None
                self.events.put(('idle', None))

        async def watch():
            manager = None
            previous = None
            track = None
            artwork_task = None
            source = None
            next_check = 0
            while not self.playback_stop.is_set():
                try:
                    if manager is None:
                        manager = await asyncio.wait_for(Manager.request_async(), 5)
                    active = choose_session(manager)
                    session = active or manager.get_current_session()
                    playing = active is not None
                    if playing != previous:
                        self.events.put(('playing', playing))
                        previous = playing
                    current_source = str(session.source_app_user_model_id) if session else None
                    if current_source != source:
                        if artwork_task is not None:
                            artwork_task.cancel()
                            artwork_task = None
                        source = current_source
                        track = None
                        next_check = 0
                    if artwork_task is not None and artwork_task.done():
                        try:
                            track = artwork_task.result()
                            if track is None:
                                clear_artwork()
                        except Exception:
                            logging.exception('Could not read track artwork')
                        artwork_task = None
                        next_check = time.monotonic() + .4
                    if session is None:
                        clear_artwork()
                    elif artwork_task is None and time.monotonic() >= next_check:
                        artwork_task = asyncio.create_task(load_artwork(session, track))
                except (OSError, RuntimeError, TimeoutError):
                    manager = None
                await asyncio.sleep(.06 if manager else 1)

        try:
            asyncio.run(watch())
        except Exception:
            logging.exception('Could not monitor playback')

    def build_screen_tabs(self, tab):
        self.screen_tabs = ctk.CTkTabview(tab, fg_color='#10121d', command=self.on_screen_tab_changed)
        self.screen_tabs.pack(fill='both', expand=True)
        self.build_screens(self.screen_tabs.add('My Screens'))
        self.build_community(self.screen_tabs.add('Community'))

    def build_community(self, tab):
        toolbar = ctk.CTkFrame(tab, fg_color='transparent')
        toolbar.pack(fill='x', padx=10, pady=(8, 4))
        self.community_account = ctk.CTkButton(toolbar, text='Sign in', width=90, command=self.community_account_action)
        self.community_account.pack(side='right', padx=(8, 0))
        self.account_email = ctk.CTkLabel(toolbar, text='', text_color='#afb7d2')
        self.account_email.pack(side='right', padx=10)
        self.community_publish = ctk.CTkButton(toolbar, text='Publish selected', width=124,
                                              state='disabled', command=self.publish_screen)
        self.community_publish.pack(side='right')
        ctk.CTkButton(toolbar, text='Refresh', width=75, command=self.load_community).pack(side='left')
        self.community_status = ctk.CTkLabel(tab, text='Sign in to publish. Downloads are open to everyone.',
                                            text_color='#adbad0', justify='left', wraplength=700)
        self.community_status.pack(anchor='w', padx=10)
        self.community_grid = ctk.CTkScrollableFrame(tab, fg_color='#191c2b', corner_radius=16)
        self.community_grid.pack(fill='both', expand=True, padx=6, pady=4)
        self.community_grid.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform='community')
        self.community_more = ctk.CTkButton(tab, text='Load more', command=lambda: self.load_community(more=True))

    def on_screen_tab_changed(self):
        self.hover_preview.stop()
        if self.screen_tabs.get() == 'Community' and not self.community_loaded:
            self.load_community()
        elif self.screen_tabs.get() == 'Moderation':
            self.load_moderation()

    def community_work(self, action, done, failed):
        def worker():
            try:
                self.events.put(('community_result', (done, action())))
            except Exception as exc:
                message = str(exc) if isinstance(exc, CommunityError) else 'Could not complete the community request.'
                if not isinstance(exc, CommunityError):
                    logging.exception('Community request failed')
                self.events.put(('community_result', (failed, message)))
        threading.Thread(target=worker, name='community-request', daemon=True).start()

    def load_community(self, more=False):
        if self.community_busy:
            return
        self.community_busy = True
        self.community_status.configure(text='Loading screens…')
        before = self.community_screens[-1].id if more and self.community_screens else None

        def done(screens):
            self.community_busy = False
            self.community_loaded = True
            if not more:
                self.community_screens.clear()
            self.community_screens.extend(screens)
            self.render_community()
            if len(screens) >= 25:
                self.community_more.pack(pady=5)
            else:
                self.community_more.pack_forget()
            self.community_status.configure(text='Click a screen to download it to My Screens.' if self.community_screens
                                            else 'No community screens have been published yet.')

        def failed(message):
            self.community_busy = False
            self.community_status.configure(text=message)

        self.community_work(lambda: self.community.list_screens(before), done, failed)

    def render_community(self):
        self.hover_preview.stop()
        for widget in self.community_grid.winfo_children():
            widget.destroy()
        for index, screen in enumerate(self.community_screens):
            preview = None
            try:
                preview = ctk.CTkImage(screen.thumbnail(), size=(96, 96))
            except (OSError, ValueError):
                pass
            title = screen.title if len(screen.title) <= 19 else screen.title[:18] + '…'
            card = ctk.CTkButton(self.community_grid, image=preview, compound='top', text=title,
                                 fg_color='#242a36', hover_color='#30394b', height=146,
                                 command=lambda choice=screen: self.download_screen(choice))
            row, column = divmod(index, 4)
            card.grid(row=row, column=column, sticky='ew', padx=5, pady=5)
            if screen.format == 'gif' and preview is not None:
                self.hover_preview.bind(card, preview, ('community', screen.id),
                                        lambda choice=screen: self.community.preview_frames(choice))

    def download_screen(self, screen):
        if screen.id in self.community_downloads:
            return
        self.community_downloads.add(screen.id)
        self.community_status.configure(text=f'Downloading {screen.title}…')

        def done(path):
            self.community_downloads.discard(screen.id)
            self.refresh_screens()
            self.community_status.configure(text=f'Added {path.stem} to My Screens.')

        def failed(message):
            self.community_downloads.discard(screen.id)
            self.community_status.configure(text=message)

        self.community_work(lambda: self.community.download(screen), done, failed)

    def set_session(self, session):
        if self.renew_timer:
            self.after_cancel(self.renew_timer)
            self.renew_timer = None
        self.community_session = session
        if not session or not session.moderator:
            self.remove_moderation()
        elif self.moderation_tab is None:
            self.build_moderation(self.screen_tabs.add('Moderation'))
        self.community_account.configure(text='Sign out' if session else 'Sign in', state='normal')
        self.community_publish.configure(state='normal' if session else 'disabled')
        self.account_email.configure(text=session.email if session else '')
        if session:
            delay = max(30, session.expires_at - time.monotonic() - 300)
            self.renew_timer = self.after(int(delay * 1000), self.renew_session, session.refresh_token)
            try:
                session_store.save(session.refresh_token)
            except OSError:
                self.community_status.configure(text='Could not save your sign-in on this PC.')

    def renew_session(self, token):
        self.renew_timer = None
        previous = self.community_session
        if not previous:
            self.community_account.configure(text='Signing in…', state='disabled')

        def work():
            try:
                return self.community.renew(token)
            except SessionExpired:
                return None

        def done(session):
            if previous is not self.community_session:
                return
            if self.community_status.cget('text').startswith(('Account offline', 'Waiting for your account')):
                self.community_status.configure(text='')
            self.set_session(session)
            if session is None:
                try:
                    session_store.clear()
                except OSError:
                    logging.warning('Could not remove expired session')
                self.community_status.configure(text='Please sign in again.')

        def retry(_message):
            if previous is not self.community_session:
                return
            if not previous or previous.expires_at <= time.monotonic():
                self.community_publish.configure(state='disabled')
                self.community_account.configure(text='Sign out', state='normal')
                self.community_status.configure(text='Account offline. Retrying automatically…')
            self.renew_timer = self.after(60000, self.renew_session, token)

        self.community_work(work, done, retry)

    def community_account_action(self):
        if self.community_session is not None or self.renew_timer:
            try:
                session_store.clear()
            except OSError:
                self.community_status.configure(text='Could not remove saved sign-in. Try again.')
                return
            self.set_session(None)
            self.community_status.configure(text='Signed out.')
            return
        dialog = ctk.CTkToplevel(self)
        dialog.title('Baffle account')
        dialog.transient(self)
        dialog.grab_set()
        email = ctk.CTkEntry(dialog, placeholder_text='Email', width=285)
        email.pack(padx=18, pady=(16, 6))
        password = ctk.CTkEntry(dialog, placeholder_text='Password', width=285, show='*')
        password.pack(padx=18, pady=6)
        message = ctk.CTkLabel(dialog, text='', wraplength=290)
        message.pack(padx=12, pady=4)
        actions = ctk.CTkFrame(dialog, fg_color='transparent')
        actions.pack(padx=12, pady=(4, 12))
        buttons = []

        def submit(action):
            address, secret = email.get().strip(), password.get()
            if not address or (action != 'Reset password' and not secret):
                message.configure(text='Enter your email and password.' if action != 'Reset password' else 'Enter your email.')
                return
            for button in buttons:
                button.configure(state='disabled')
            message.configure(text='Connecting…')

            def work():
                if action == 'Create account':
                    return self.community.register(address, secret)
                if action == 'Reset password':
                    return self.community.reset_password(address)
                return self.community.sign_in(address, secret)

            def notice(text):
                if dialog.winfo_exists():
                    message.configure(text=text)
                    for button in buttons:
                        button.configure(state='normal')

            def done(session):
                if session:
                    if not dialog.winfo_exists():
                        return
                    self.community_status.configure(text='')
                    self.set_session(session)
                    dialog.destroy()
                else:
                    notice('Check your inbox for the verification link.' if action == 'Create account'
                           else 'Check your inbox for the password reset link.')

            self.community_work(work, done, notice)

        for action in ('Sign in', 'Create account', 'Reset password'):
            button = ctk.CTkButton(actions, text=action, width=96,
                                   command=lambda name=action: submit(name))
            button.pack(side='left', padx=3)
            buttons.append(button)
        dialog.bind('<Return>', lambda _: submit('Sign in') if buttons[0].cget('state') == 'normal' else None)
        dialog.bind('<Escape>', lambda _: dialog.destroy())
        email.focus_set()

    def publish_screen(self):
        choice, session = self.screen_choice, self.community_session
        if session is None or session.expires_at <= time.monotonic():
            self.community_status.configure(text='Waiting for your account to reconnect…')
            return
        if choice is None:
            self.community_status.configure(text='Choose a screen in My Screens first.')
            return
        dialog = ctk.CTkInputDialog(title='Publish to Community', text=f'Public title for {choice.name}')
        title = (dialog.get_input() or '').strip()
        if not title:
            return
        self.community_publish.configure(state='disabled')
        self.community_status.configure(text='Sending screen for review…')

        def finish(message):
            self.community_publish.configure(state='normal' if self.community_session else 'disabled')
            self.community_status.configure(text=message)

        self.community_work(lambda: self.community.submit(session, choice, title),
                            lambda _: finish('Submitted. The screen will appear in Community after approval.'), finish)

    def build_moderation(self, tab):
        self.moderation_tab = tab
        toolbar = ctk.CTkFrame(tab, fg_color='transparent')
        toolbar.pack(fill='x', padx=10, pady=(8, 4))
        ctk.CTkButton(toolbar, text='Refresh', width=75, command=self.load_moderation).pack(side='left')
        self.moderation_status = ctk.CTkLabel(toolbar, text='Pending submissions', text_color='#adbad0')
        self.moderation_status.pack(side='left', padx=12)
        body = ctk.CTkFrame(tab, fg_color='transparent')
        body.pack(fill='both', expand=True, padx=10, pady=(0, 6))
        self.moderation_list = ctk.CTkScrollableFrame(body, fg_color='#191c2b')
        self.moderation_list.pack(side='left', fill='both', expand=True, padx=(0, 8))
        details = ctk.CTkFrame(body, fg_color='#191c2b', width=265)
        details.pack(side='right', fill='both')
        details.pack_propagate(False)
        self.moderation_preview = ctk.CTkButton(details, text='Select a submission', width=190, height=200,
                                                fg_color='transparent', hover=False, compound='top')
        self.moderation_preview.pack(padx=12, pady=(10, 4))
        actions = ctk.CTkFrame(details, fg_color='transparent')
        actions.pack(pady=8)
        self.moderation_approve = ctk.CTkButton(actions, text='Approve', width=88, state='disabled',
                                                command=lambda: self.decide_submission(True))
        self.moderation_approve.pack(side='left', padx=4)
        self.moderation_reject = ctk.CTkButton(actions, text='Reject', width=88, state='disabled',
                                               fg_color='#30394b', command=lambda: self.decide_submission(False))
        self.moderation_reject.pack(side='left', padx=4)

    def remove_moderation(self):
        if self.moderation_tab is None:
            return
        self.hover_preview.stop()
        self.hover_preview.cache.clear()
        self.screen_tabs.delete('Moderation')
        self.moderation_tab = None
        self.moderation_loading = False
        self.moderation_uid = self.moderation_submission = None

    def load_moderation(self):
        tab = self.moderation_tab
        session = self.community_session
        if self.moderation_loading or session is None or not session.moderator:
            return
        self.moderation_loading = True
        self.moderation_status.configure(text='Loading pending submissions…')

        def done(entries):
            if self.moderation_tab is not tab:
                return
            self.moderation_loading = False
            self.moderation_status.configure(text=f'Pending submissions: {len(entries)}' if entries else 'No pending submissions.')
            for widget in self.moderation_list.winfo_children():
                widget.destroy()
            for uid, title in entries:
                ctk.CTkButton(self.moderation_list, text=title, anchor='w', fg_color='#242a36',
                              command=lambda key=uid: self.review_submission(key)).pack(fill='x', padx=4, pady=4)

        def failed(message):
            if self.moderation_tab is tab:
                self.moderation_loading = False
                self.moderation_status.configure(text=message)

        self.community_work(lambda: self.community.pending(session), done, failed)

    def review_submission(self, uid):
        tab = self.moderation_tab
        session = self.community_session
        if session is None or not session.moderator:
            return
        self.hover_preview.stop()
        self.hover_preview.unbind_preview(self.moderation_preview)
        self.moderation_uid, self.moderation_submission = uid, None
        self.moderation_preview.configure(text='Loading preview…', image=None)
        self.moderation_approve.configure(state='disabled')
        self.moderation_reject.configure(state='normal')

        def work():
            item = self.community.review(session, uid)
            return item, load_frames(item.data)

        def done(result):
            if self.moderation_tab is not tab or self.moderation_uid != uid:
                return
            item, frames = result
            self.moderation_submission = item
            poster = ctk.CTkImage(frames[0][0], size=(156, 156))
            self.moderation_preview.configure(text=item.title[:24], image=poster)
            if item.format == 'gif':
                self.hover_preview.bind(self.moderation_preview, poster, ('submission', uid, id(item)), lambda: frames)
            self.moderation_approve.configure(state='normal')

        def failed(message):
            if self.moderation_tab is tab and self.moderation_uid == uid:
                self.moderation_preview.configure(text='Preview unavailable')
                self.moderation_status.configure(text=message)

        self.community_work(work, done, failed)

    def decide_submission(self, approve):
        tab = self.moderation_tab
        session, uid, item = self.community_session, self.moderation_uid, self.moderation_submission
        if session is None or uid is None or (approve and item is None):
            return
        if not approve and not messagebox.askyesno('Reject screen', 'Reject this submission?', parent=self):
            return
        self.moderation_uid = self.moderation_submission = None
        self.moderation_reject.configure(state='disabled')
        self.moderation_approve.configure(state='disabled')
        self.moderation_status.configure(text='Saving decision…')

        def done(_):
            if self.moderation_tab is not tab:
                return
            self.hover_preview.stop()
            self.hover_preview.unbind_preview(self.moderation_preview)
            self.moderation_preview.configure(text='Published' if approve else 'Rejected', image=None)
            if approve:
                self.community_loaded = False
            self.load_moderation()

        def failed(message):
            if self.moderation_tab is tab:
                self.moderation_status.configure(text=message)
                self.moderation_preview.configure(text='Select a submission to retry.', image=None)

        self.community_work(lambda: self.community.moderate(session, uid, item if approve else None), done, failed)

    def build_screens(self, tab):
        panel = ctk.CTkFrame(tab, fg_color='#191c2b', corner_radius=16)
        panel.pack(fill='both', expand=True, pady=4)
        toolbar = ctk.CTkFrame(panel, fg_color='transparent')
        toolbar.pack(fill='x', padx=18, pady=(14, 4))
        self.screen_status = ctk.CTkLabel(toolbar, text='', text_color='#e7ecf8', anchor='w')
        self.screen_status.pack(side='left', fill='x', expand=True)
        self.import_screens_button = ctk.CTkButton(toolbar, text='Import files', command=self.import_screens)
        self.import_screens_button.pack(side='right')
        self.delete_screen_button = ctk.CTkButton(toolbar, text='Delete', width=70,
                                                  fg_color='#30394b', command=self.delete_selected_screen)
        self.delete_screen_button.pack(side='right', padx=(4, 10))
        self.rename_screen_button = ctk.CTkButton(toolbar, text='Rename', width=76,
                                                  fg_color='#30394b', command=self.rename_selected_screen)
        self.rename_screen_button.pack(side='right', padx=(8, 4))
        ctk.CTkLabel(panel, text='Previous + Next switches between album art and your last screen.',
                     text_color='#8290a8').pack(anchor='w', padx=18)
        self.screen_message = ctk.CTkLabel(panel, text='', text_color='#adbad0', wraplength=680, justify='left')
        self.screen_message.pack(anchor='w', padx=18)
        self.screen_grid = ctk.CTkScrollableFrame(panel, fg_color='transparent')
        self.screen_grid.pack(fill='both', expand=True, padx=10, pady=(2, 10))
        self.screen_grid.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform='screen')
        self.refresh_screens()

    def refresh_screens(self):
        self.hover_preview.stop()
        paths = custom_screens.library_paths()
        if self.screen_choice not in paths:
            self.screen_choice = paths[0] if paths else None
        for widget in self.screen_grid.winfo_children():
            widget.destroy()
        self.screen_cards = {}
        if not paths:
            ctk.CTkLabel(self.screen_grid, text='Import a picture or GIF to add your first screen.',
                         text_color='#adbad0').grid(row=0, column=0, columnspan=4, pady=45)
        for index, path in enumerate(paths):
            title = path.stem if len(path.stem) <= 17 else path.stem[:16] + '…'
            kind = 'GIF' if path.suffix == '.gif' else 'Picture'
            preview = None
            try:
                preview = ctk.CTkImage(custom_screens.circular_preview(path), size=(104, 104))
            except (OSError, ValueError):
                kind = 'Preview unavailable'
            card = ctk.CTkButton(
                self.screen_grid, text=f'{title}\n{kind}', image=preview, compound='top',
                height=155, corner_radius=12, border_width=2, fg_color='#242a36',
                hover_color='#30394b', command=lambda choice=path: self.apply_screen_choice(choice, True))
            row, column = divmod(index, 4)
            card.grid(row=row, column=column, sticky='ew', padx=5, pady=5)
            if path.suffix == '.gif' and preview is not None:
                self.hover_preview.bind(card, preview, ('local', path),
                                        lambda choice=path: load_frames(choice))
            self.screen_cards[path] = card
        self.update_screen_status()

    def import_screens(self):
        paths = filedialog.askopenfilenames(parent=self, title='Import screens',
                                           filetypes=custom_screens.PICTURE_FILETYPES)
        if not paths:
            return
        self.import_screens_button.configure(state='disabled')
        self.screen_message.configure(text='Importing files…')

        def worker():
            imported = 0
            errors = []
            for path in paths:
                try:
                    custom_screens.import_picture(path)
                    imported += 1
                except (OSError, ValueError, EOFError, Image.DecompressionBombError) as exc:
                    errors.append(f'{Path(path).name}: {exc}')
            self.events.put(('screen_imported', (imported, errors)))

        threading.Thread(target=worker, name='screen-import', daemon=True).start()

    def apply_screen_choice(self, choice, active):
        try:
            if active and choice.suffix == '.gif' and choice.stat().st_size > MAX_GIF_BYTES:
                self.screen_message.configure(text='Choose a GIF no larger than 5 MB.')
                return
            custom_screens.save_selection(choice, active)
        except OSError as exc:
            self.screen_message.configure(text=f'Could not save screen: {exc}')
            return
        self.screen_choice = choice
        self.active_screen = choice if active else None
        self.screen_message.configure(text='')
        self.update_screen_status()

    def toggle_screen(self):
        if self.screen_choice is None:
            self.status('Import a picture in My Screens first')
            return
        self.apply_screen_choice(self.screen_choice, self.active_screen is None)

    def rename_selected_screen(self):
        choice = self.screen_choice
        if choice is None:
            return
        name = simpledialog.askstring('Rename screen', 'Screen name', initialvalue=choice.stem, parent=self)
        if name is None:
            return
        try:
            target = custom_screens.rename_picture(choice, name)
        except (OSError, ValueError) as exc:
            self.screen_message.configure(text=str(exc))
            return
        self.screen_choice = target
        if self.active_screen == choice:
            self.active_screen = target
        self.refresh_screens()
        self.screen_message.configure(text=f'Renamed to {target.stem}.')

    def delete_selected_screen(self):
        choice = self.screen_choice
        if choice is None or not messagebox.askyesno(
                'Delete screen', f'Delete “{choice.stem}” from My Screens?', parent=self):
            return
        try:
            custom_screens.delete_picture(choice)
        except OSError as exc:
            self.screen_message.configure(text=str(exc))
            return
        self.screen_choice = None
        if self.active_screen == choice:
            self.active_screen = None
        self.refresh_screens()
        self.screen_message.configure(text='Screen deleted.')

    def update_screen_status(self):
        if self.active_screen is None:
            text = 'Album art selected'
        elif not self.serial_online and not self.usb_animation_ready:
            text = 'Connect the controller to show the selected screen'
        elif self.active_screen.suffix == '.gif' and not self.usb_animation_ready:
            text = 'Update the controller firmware to play GIFs over USB'
        else:
            name = self.active_screen.stem
            text = f'Selected: {name[:40]}{"…" if len(name) > 40 else ""}'
        self.screen_status.configure(text=text)
        state = 'normal' if self.screen_choice else 'disabled'
        self.rename_screen_button.configure(state=state)
        self.delete_screen_button.configure(state=state)
        for path, card in self.screen_cards.items():
            card.configure(border_color='#62a8ff' if path == self.active_screen else '#242a36')

    def run_screen_shortcut(self, actions):
        for action in actions:
            if action == 'toggle_screen':
                self.toggle_screen()
            else:
                send_media_key(action)

    def build_settings(self, tab):
        device = ctk.CTkFrame(tab, fg_color='#191c2b', corner_radius=16)
        device.pack(fill='x', pady=6)
        ctk.CTkLabel(device, text='Controller port', font=('Segoe UI', 16, 'bold')).pack(side='left', padx=24, pady=22)
        ctk.CTkButton(device, text='Refresh', width=90, command=self.refresh_ports).pack(side='right', padx=24)
        self.port_menu = ctk.CTkComboBox(device, values=['No ports'], state='readonly')
        self.port_menu.pack(side='right')
        updates = ctk.CTkFrame(tab, fg_color='#191c2b', corner_radius=16)
        updates.pack(side='bottom', fill='x', pady=6)
        self.update_label = ctk.CTkLabel(updates, text='v' + VERSION, text_color='#b2bcd9')
        self.update_label.pack(side='left', padx=24, pady=18)
        self.update_btn = ctk.CTkButton(updates, text='Check updates', command=self.update_action)
        self.update_btn.pack(side='right', padx=24)
        panel = ctk.CTkFrame(tab, fg_color='#191c2b', corner_radius=16)
        panel.pack(fill='x', pady=6)
        ctk.CTkLabel(panel, text='Preferences', font=('Segoe UI', 16, 'bold')).pack(anchor='w', padx=24, pady=(20, 0))
        self.startup_switch = ctk.CTkSwitch(panel, text='Start with Windows', command=self.toggle_startup)
        self.startup_switch.pack(anchor='w', padx=24, pady=(22, 8))
        if not desktop_settings.startup_supported():
            self.startup_switch.configure(state='disabled')
            ctk.CTkLabel(panel, text='Available in the installed app.', text_color='#8290a8').pack(anchor='w', padx=24)
        elif desktop_settings.startup_enabled():
            self.startup_switch.select()
        self.fader_switch = ctk.CTkSwitch(
            panel, text='Enable physical volume controls',
            command=self.on_fader_toggle, onvalue=True, offvalue=False)
        self.fader_switch.pack(anchor='w', padx=24, pady=(12, 6))
        if self.faders_enabled:
            self.fader_switch.select()
        self.tray_switch = ctk.CTkSwitch(panel, text='Minimize to tray on close', command=self.toggle_tray_setting)
        self.tray_switch.pack(anchor='w', padx=24, pady=(12, 22))
        if self.minimize_to_tray:
            self.tray_switch.select()

    def toggle_tray_setting(self):
        enabled = bool(self.tray_switch.get())
        try:
            saveConfig(self.assignments, self.faders_enabled, enabled)
        except OSError as exc:
            if self.minimize_to_tray:
                self.tray_switch.select()
            else:
                self.tray_switch.deselect()
            self.status('Could not save settings')
            return
        self.minimize_to_tray = enabled

    def render_patch_notes(self, notes):
        for widget in self.notes_history.winfo_children():
            widget.destroy()
        for version, changes in notes:
            ctk.CTkLabel(self.notes_history, text=version, font=('Segoe UI', 17, 'bold'),
                         text_color='#e7ecf8').pack(anchor='w', padx=16, pady=(12, 4))
            for change in changes:
                ctk.CTkLabel(self.notes_history, text=change, justify='left', wraplength=650,
                             text_color='#adbad0').pack(anchor='w', padx=16, pady=(0, 4))

    def on_tab_changed(self):
        self.hover_preview.stop()
        if self.tabs.get() == 'Screens':
            self.on_screen_tab_changed()
        if self.tabs.get() != 'Patch Notes' or self.notes_loading or self.notes_loaded:
            return
        self.notes_loading = True
        self.notes_status.configure(text='Loading…')

        def worker():
            try:
                self.events.put(('patch_notes', github_patch_notes()))
            except (OSError, ValueError):
                logging.exception('Could not load GitHub release notes')
                self.events.put(('patch_notes', None))

        threading.Thread(target=worker, name='patch-notes', daemon=True).start()

    def on_mapping_selected(self, _value):
        self.save_settings()

    def toggle_startup(self):
        try:
            desktop_settings.set_startup(bool(self.startup_switch.get()))
        except Exception as exc:
            if desktop_settings.startup_enabled():
                self.startup_switch.select()
            else:
                self.startup_switch.deselect()
            self.status('Could not change startup settings')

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

    def target_label(self, target):
        if target in TARGETS:
            return TARGETS[target]
        name = target[:-4] if target.lower().endswith('.exe') else target
        label = name[:1].upper() + name[1:]
        if label in self.targets and self.targets[label].lower() != target.lower():
            label = target
        self.targets[label] = target
        return label

    def refresh_apps(self):
        try:
            apps = list(dict.fromkeys([*TARGETS.values(), *map(self.target_label, get_apps())]))
            for menu in self.menus.values():
                cur = menu.get()
                menu.configure(values=apps if cur in apps else [cur, *apps])
        except Exception:
            logging.exception('Audio discovery failed')
            self.status('Could not refresh apps')

    def on_fader_toggle(self):
        enabled = bool(self.fader_switch.get())
        try:
            saveConfig(self.assignments, enabled, self.minimize_to_tray)
        except OSError as exc:
            if self.faders_enabled:
                self.fader_switch.select()
            else:
                self.fader_switch.deselect()
            self.status('Could not save settings')
            return
        self.settings_epoch += 1
        self.faders_enabled = enabled
        if enabled:
            self.status('Physical volume controls enabled', good=True)
        else:
            self.volume_overlay.hide()
            self.status('Volume knobs off', good=True)

    def save_settings(self):
        assignments = {key: self.targets[menu.get()] for key, menu in self.menus.items()}
        try:
            saveConfig(assignments, self.faders_enabled, self.minimize_to_tray)
        except OSError as exc:
            for key, menu in self.menus.items():
                menu.set(self.target_label(self.assignments[key]))
            self.status('Could not save volume controls')
            return
        self.assignments = assignments
        self.settings_epoch += 1
        self.volume_overlay.hide()

    def toggle_connection(self):
        if self.worker and self.worker.is_alive():
            self.auto_connect = False
            self.stop_event.set()
            self.volume_overlay.hide()
            self.connect_btn.configure(state='disabled', text='Closing...')
            return
        self.refresh_ports()
        port=self.port_menu.get()
        if not port or port not in [p.device for p in list_ports.comports()]:
            self.tabs.set('Settings')
            return self.status('Choose a controller port')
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
        self.screen_shortcut = custom_screens.ScreenShortcut()
        self.stop_event.clear()
        self.set_tray_status('Connecting')
        self.worker=threading.Thread(target=self.serial_worker, args=(port,), daemon=True)
        self.worker.start()
        self.connect_btn.configure(text='Disconnect')
        logging.info('Connecting to %s', port)

    def serial_worker(self, port):
        # A separate audio worker consumes only the latest pot sample.
        # The serial reader never waits on Windows audio APIs or artwork.
        latest_pots = queue.Queue(maxsize=1)
        finished = threading.Event()
        last_pot = None
        usb_animation = False
        compact_animation = False
        animation_cache = False
        pot_filter = PotFilter()  # independent per connection; never filters buttons or cover data

        def on_line(line):
            nonlocal usb_animation, compact_animation, animation_cache, last_pot
            if line.startswith('POT,'):
                try:
                    values = [max(0, min(100, int(v))) for v in line.split(',')[1:]]
                    if len(values) != 3:
                        return
                except ValueError:
                    return
                values = pot_filter.update(values)
                last_pot = time.monotonic()
                try:
                    latest_pots.get_nowait()
                except queue.Empty:
                    pass
                latest_pots.put_nowait(values)
            elif line.startswith('BTN,'):
                try:
                    button = int(line.split(',')[1])
                    if button in (1, 3):
                        self.events.put(('side_button', (button, time.monotonic())))
                    elif button == 2:
                        self.events.put(('media_key', button))
                except Exception:
                    logging.exception('Media key failed')
            elif line in ('CAP,ANMUSB1', 'CAP,ANMUSB2'):
                if line == 'CAP,ANMUSB2':
                    compact_animation = True
                if not usb_animation:
                    usb_animation = True
                    logging.info('Controller on %s supports USB GIF playback', port)
                    self.events.put(('usb_animation_ready', None))
            elif line == 'CAP,ANMCACHE1':
                animation_cache = True
            elif line == 'CAP,ANM1' or line.startswith('WIFI,'):
                return  # Ignore older firmware's Wi-Fi announcements without logging credentials.
            elif line.startswith('ERR'):
                logging.error('ESP32: %s', line)
            elif line:
                logging.info('Serial: %s', line)

        def audio_worker():
            import comtypes
            comtypes.CoInitialize()
            previous_values = None
            pending = {}
            volume_epoch = self.settings_epoch
            next_step = 0.0
            try:
                while not finished.is_set() and not self.stop_event.is_set():
                    timeout = max(0, next_step - time.monotonic()) if pending else .05
                    try:
                        values = latest_pots.get(timeout=timeout)
                    except queue.Empty:
                        values = None
                    first_report = previous_values is None
                    old_values = previous_values
                    if values is not None:
                        previous_values = values
                    epoch = self.settings_epoch
                    if volume_epoch != epoch or not self.faders_enabled:
                        pending.clear()
                    volume_epoch = epoch
                    if values is None and not pending:
                        continue

                    assignments = dict(self.assignments)
                    foreground = foreground_window() if 'foreground' in assignments.values() else None
                    targets = []
                    for i in range(len(previous_values)):
                        mapping = assignments.get(f'pot{i + 1}', 'master')
                        target = (foreground[1] if foreground else None) if mapping == 'foreground' else mapping
                        key = (mapping == 'master', target.casefold()) if target else None
                        targets.append((mapping, target, key))

                    now = time.monotonic()
                    if values is None and now < next_step:
                        continue
                    levels = {}
                    update_volume_levels({key for _, _, key in targets if key is not None}, levels)
                    changes = {}
                    if values is not None and self.faders_enabled:
                        for i, (mapping, target, key) in enumerate(targets):
                            if key is None:
                                continue
                            if first_report:
                                if mapping != 'foreground' and key in levels:
                                    current = levels[key][0]
                                    if current != values[i]:
                                        pending.setdefault(key, VolumeChange(target, current, values[i]))
                            elif values[i] != old_values[i]:
                                pending.pop(key, None)
                                if mapping == 'foreground':
                                    if key not in levels:
                                        continue
                                    current = levels[key][0]
                                    goal = max(0, min(100, current + values[i] - old_values[i]))
                                else:
                                    goal = values[i]
                                changes[key] = (target, goal)

                    manual = set(changes)
                    if pending and now >= next_step:
                        for key, ramp in pending.items():
                            step = ramp.current + (1 if ramp.goal > ramp.current else -1)
                            changes[key] = (ramp.target, step)
                        next_step = time.monotonic() + CONNECT_STEP_INTERVAL

                    show_overlay = False
                    for key, (target, value) in changes.items():
                        if finished.is_set() or self.stop_event.is_set() or not self.faders_enabled or self.settings_epoch != epoch:
                            break
                        try:
                            if key[0]:
                                setVolume(value)
                            elif not setAppValue(target, value):
                                pending.pop(key, None)
                                continue
                        except Exception:
                            logging.exception('Volume control failed')
                            self.events.put(('status', ('Could not change volume', False)))
                            pending.pop(key, None)
                            continue
                        levels[key] = (value, levels.get(key, (None, None))[1])
                        show_overlay |= key in manual
                        if key in pending:
                            ramp = pending[key]
                            ramp.current = value
                            if value == ramp.goal:
                                del pending[key]
                    channels = [(mapping, *levels.get(key, (None, None))) for mapping, _, key in targets]
                    self.events.put(('volume_levels', (epoch, channels, show_overlay)))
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
                        deadline = time.monotonic() + 5
                        while last_pot is None:
                            link.check()
                            if time.monotonic() >= deadline:
                                raise LinkLost('No POT reports from controller')
                            await asyncio.sleep(.05)
                        link.check()
                        self.events.put(('tray_status', 'Connected'))
                        logging.info('Controller confirmed on %s by POT report', port)
                        try:
                            device = next((p for p in list_ports.comports() if p.device == port), None)
                            if device is not None:
                                desktop_settings.remember_device(device)
                        except Exception:
                            logging.exception('Could not save selected device')
                        # Allow time for the firmware to announce GIF capabilities.
                        await asyncio.sleep(2)
                        previous = None
                        sent_screen = None
                        encoded_key = None
                        encoded_animation = None
                        animation_signature = None
                        next_refresh = 0
                        while not self.stop_event.is_set():
                            link.check()
                            if time.monotonic() - last_pot > 4:
                                raise LinkLost('Controller stopped sending POT reports')
                            await asyncio.sleep(.12)
                            try:
                                requested_screen = self.active_screen
                                screen = requested_screen
                                if screen is not None and screen.suffix == '.gif' and not usb_animation:
                                    screen = None
                                if screen is not None:
                                    if screen != sent_screen and time.monotonic() >= next_refresh:
                                        if screen.suffix == '.gif':
                                            compact = compact_animation
                                            key = (screen, compact)
                                            if key != encoded_key:
                                                encoded_animation = await asyncio.to_thread(
                                                    encode_animation, screen, compact=compact)
                                                animation_signature = (len(encoded_animation), zlib.crc32(encoded_animation))
                                                encoded_key = key
                                            if self.active_screen != screen:
                                                continue
                                            resumed = animation_cache and await asyncio.to_thread(
                                                link.resume_animation, animation_signature)
                                            if not resumed:
                                                if self.active_screen != screen:
                                                    continue
                                                self.events.put(('status', ('Sending animation…', True)))
                                                await asyncio.to_thread(link.send_animation, encoded_animation, compact=compact)
                                            sent_screen, previous = screen, None
                                            logging.info('GIF %s on controller %s: %s',
                                                         'resumed' if resumed else 'uploaded', port, screen.name)
                                            continue
                                        image = await asyncio.to_thread(Image.open, screen)
                                        with image:
                                            frame = await asyncio.to_thread(encode_rgb565, image)
                                        if self.active_screen == screen:
                                            link.send_frame(frame)
                                            sent_screen, previous = screen, None
                                    continue
                                if time.monotonic() < next_refresh:
                                    continue
                                artwork = self.current_artwork
                                if artwork is None:
                                    if sent_screen is not None and self.active_screen == requested_screen:
                                        link.send_frame(bytes(240 * 240 * 2))
                                        sent_screen = None
                                    previous = None
                                    continue
                                key, image = artwork
                                if key == previous:
                                    continue
                                frame = await asyncio.to_thread(encode_rgb565, image)
                                if self.active_screen != requested_screen:
                                    continue
                                link.send_frame(frame)
                                sent_screen = None
                                previous = key
                                logging.info('COV3 frame sent: %s', key[1])
                            except LinkLost:
                                raise
                            except Exception as exc:
                                logging.exception('Cover read / COV3 transfer failed')
                                self.events.put(('status', ('Could not update the display', False)))
                                next_refresh = time.monotonic() + 1.0
                    finally:
                        finished.set()
                        link.close()
            asyncio.run(main())
        except Exception as exc:
            if not self.stop_event.is_set():
                logging.exception('Connection worker error')
                self.events.put(('status', ('No response · unplug and reconnect USB', False)))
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
            elif typ=='patch_notes':
                self.notes_loading = False
                if data is None:
                    self.notes_status.configure(text='Offline · showing saved notes')
                else:
                    self.notes_loaded = True
                    self.render_patch_notes(data)
                    self.notes_status.configure(text='')
            elif typ=='tray_status':
                if not self.stop_event.is_set():
                    self.serial_online = data == 'Connected'
                    self.set_tray_status(data)
                    self.update_screen_status()
            elif typ=='tray_open':
                self.deiconify()
                self.lift()
            elif typ=='tray_exit':
                self.close()
                return
            elif typ=='media_key':
                self.media_key(data)
            elif typ=='playing':
                self.playing = data
                if self.pending_playback is None or data == self.pending_playback:
                    self.confirm_playback()
            elif typ=='media':
                title, artist, image = data
                self.song_label.configure(text=title[:70])
                self.artist_label.configure(text=artist[:65] or 'Unknown artist')
                picture = ImageOps.fit(image, (460, 460), method=Image.Resampling.LANCZOS).convert('RGBA')
                mask = Image.new('L', picture.size)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, 459, 459), radius=36, fill=255)
                picture.putalpha(mask)
                self.cover_image = ctk.CTkImage(dark_image=picture, size=(230, 230))
                self.cover_label.configure(image=self.cover_image, text='')
            elif typ=='volume_levels':
                epoch, channels, show_overlay = data
                if epoch == self.settings_epoch:
                    for i, (_, level, _) in enumerate(channels, 1):
                        key = f'pot{i}'
                        self.bars[key].set((level or 0) / 100)
                        self.pcts[key].configure(text='—' if level is None else f'{level}%')
                    if show_overlay:
                        overlay_channels = channels
            elif typ=='side_button':
                if not self.stop_event.is_set():
                    self.run_screen_shortcut(self.screen_shortcut.press(*data))
            elif typ=='usb_animation_ready':
                self.usb_animation_ready = True
                self.update_screen_status()
            elif typ=='screen_imported':
                count, errors = data
                self.import_screens_button.configure(state='normal')
                self.refresh_screens()
                lines = [f'Added {count} screen{"s" if count != 1 else ""}.'] if count else []
                lines.extend(errors[:2])
                if len(errors) > 2:
                    lines.append(f'{len(errors) - 2} more files could not be imported.')
                self.screen_message.configure(text='\n'.join(lines))
            elif typ=='community_result':
                callback, result = data
                callback(result)
            elif typ=='idle':
                self.song_label.configure(text='Nothing playing'); self.artist_label.configure(text='')
                self.cover_label.configure(image=None, text='♫')
            elif typ=='update_check':
                self.update_busy = False
                state, value = data
                self.update_available = state == 'new'
                self.update_btn.configure(state='normal',
                    text=('Update to ' + value) if self.update_available else 'Check updates',
                    fg_color='#5264ee' if self.update_available else '#2b3547')
                if self.update_available:
                    self.update_label.configure(text='v' + VERSION + ' · update ready')
                    self.status('Update available in Settings', good=True)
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
                self.screen_shortcut = custom_screens.ScreenShortcut()
                self.serial_online = False
                for key, bar in self.bars.items():
                    bar.set(0)
                    self.pcts[key].configure(text='—')
                self.usb_animation_ready = False
                self.update_screen_status()
                self.volume_overlay.hide()
                self.connect_btn.configure(state='normal',text='Connect')
                self.set_tray_status('Disconnected')
        if overlay_channels is not None and self.faders_enabled and not self.stop_event.is_set():
            self.volume_overlay.show(overlay_channels)
        if not self.stop_event.is_set():
            self.run_screen_shortcut(self.screen_shortcut.flush(time.monotonic()))
        self.after(15, self.process_events)

    def start_tray(self):
        if sys.platform != 'win32':
            return
        try:
            import pystray
            with Image.open(ICON) as picture:
                icon = picture.convert('RGBA')
            self.tray = pystray.Icon('AudioMeter', icon, 'Baffle · Disconnected', menu=pystray.Menu(
                pystray.MenuItem('Open Baffle', lambda *_: self.events.put(('tray_open', None)), default=True),
                pystray.MenuItem('Exit', lambda *_: self.events.put(('tray_exit', None))),
            ))
            self.tray_thread = threading.Thread(target=self.tray.run, name='system-tray', daemon=True)
            self.tray_thread.start()
        except Exception:
            logging.exception('Could not start the system tray icon')
            self.tray = None

    def set_tray_status(self, status):
        self.connection_state = status
        if status == 'Connected' and self.notice_timer:
            self.after_cancel(self.notice_timer)
            self.notice_timer = None
        if not self.notice_timer:
            self.show_connection()
        self.connect_btn.configure(fg_color='#30354b' if status == 'Connected' else ACCENT)
        if self.tray is not None:
            self.tray.title = f'Baffle · {status}'

    def hide_to_tray(self):
        self.hover_preview.stop()
        if self.minimize_to_tray and self.tray is not None and self.tray_thread.is_alive() and self.tray.visible:
            self.withdraw()
        else:
            self.close()

    def close(self):
        self.playback_stop.set()
        self.stop_event.set()
        self.hover_preview.stop()
        self.volume_overlay.close()
        if self.tray is not None:
            self.tray.stop()
        self.destroy()

if __name__=='__main__':
    if sys.argv[1:] == ['--self-test']:
        # Exercise the frozen imports and the packaged assets without opening the COM port.
        root = ctk.CTk()
        root.withdraw()
        try:
            root.iconbitmap(str(ICON))
        finally:
            root.destroy()
        raise SystemExit(0)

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
