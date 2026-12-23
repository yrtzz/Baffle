"""Audio Mixer: full-duplex COV3 streaming and independent physical controls."""
import asyncio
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
from PIL import Image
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
from community import CommunityClient, CommunityError
from hover_preview import HoverPreview
from screen_previews import load_frames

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

        self.tabs = ctk.CTkTabview(self, fg_color='#101217', command=self.on_tab_changed)
        self.tabs.pack(fill='both', expand=True, padx=24, pady=(0, 12))
        body = self.tabs.add('Mixer')
        self.build_screen_tabs(self.tabs.add('Screens'))
        self.build_settings(self.tabs.add('Settings'))
        notes = self.tabs.add('Patch Notes')
        self.notes_status = ctk.CTkLabel(notes, text='', text_color='#8290a8')
        self.notes_status.pack(anchor='w', padx=12)
        self.notes_history = ctk.CTkScrollableFrame(notes, fg_color='#1a1e27', corner_radius=16)
        self.notes_history.pack(fill='both', expand=True, pady=4)
        self.render_patch_notes(PATCH_NOTES)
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
            menu = ctk.CTkComboBox(item, height=32, values=['master','foreground'],
                                   fg_color='#303849', border_color='#48556b', command=self.on_mapping_selected)
            menu.set(self.assignments.get(key, 'master'))
            menu.pack(fill='x', padx=14, pady=(0,8)); self.menus[key]=menu
            row=ctk.CTkFrame(item, fg_color='transparent'); row.pack(fill='x', padx=14, pady=(0,11))
            bar=ctk.CTkProgressBar(row, height=7, progress_color='#62a8ff', fg_color='#384155')
            bar.set(0); bar.pack(side='left', fill='x', expand=True, pady=8); self.bars[key]=bar
            pct=ctk.CTkLabel(row, text='--%', width=47, text_color='#adbad0'); pct.pack(side='right', padx=(11,0)); self.pcts[key]=pct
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

    def build_screen_tabs(self, tab):
        self.screen_tabs = ctk.CTkTabview(tab, fg_color='#101217', command=self.on_screen_tab_changed)
        self.screen_tabs.pack(fill='both', expand=True)
        self.build_screens(self.screen_tabs.add('My Screens'))
        self.build_community(self.screen_tabs.add('Community'))

    def build_community(self, tab):
        toolbar = ctk.CTkFrame(tab, fg_color='transparent')
        toolbar.pack(fill='x', padx=10, pady=(8, 4))
        self.community_account = ctk.CTkButton(toolbar, text='Sign in', width=90, command=self.community_account_action)
        self.community_account.pack(side='right', padx=(8, 0))
        self.community_publish = ctk.CTkButton(toolbar, text='Publish selected', width=124,
                                              state='disabled', command=self.publish_screen)
        self.community_publish.pack(side='right')
        ctk.CTkButton(toolbar, text='Refresh', width=75, command=self.load_community).pack(side='left')
        self.community_status = ctk.CTkLabel(tab, text='Sign in to publish. Downloads are open to everyone.',
                                            text_color='#adbad0', justify='left', wraplength=700)
        self.community_status.pack(anchor='w', padx=10)
        self.community_grid = ctk.CTkScrollableFrame(tab, fg_color='#1a1e27', corner_radius=16)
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

    def community_account_action(self):
        if self.community_session is not None:
            self.community_session = None
            self.remove_moderation()
            self.community_account.configure(text='Sign in')
            self.community_publish.configure(state='disabled')
            self.community_status.configure(text='Signed out. Downloads are still available.')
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
                    self.community_session = session
                    if session.moderator:
                        self.build_moderation(self.screen_tabs.add('Moderation'))
                    self.community_account.configure(text='Sign out')
                    self.community_publish.configure(state='normal')
                    self.community_status.configure(text=f'Signed in as {session.email}.')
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
        email.focus_set()

    def publish_screen(self):
        choice, session = self.screen_choice, self.community_session
        if session is None or session.expires_at <= time.monotonic():
            if session:
                self.community_account_action()
            self.community_account_action()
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
        self.moderation_list = ctk.CTkScrollableFrame(body, fg_color='#1a1e27')
        self.moderation_list.pack(side='left', fill='both', expand=True, padx=(0, 8))
        details = ctk.CTkFrame(body, fg_color='#1a1e27', width=265)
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
        session = self.community_session
        if self.moderation_loading or session is None or not session.moderator:
            return
        self.moderation_loading = True
        self.moderation_status.configure(text='Loading pending submissions…')

        def done(entries):
            if self.community_session is not session:
                return
            self.moderation_loading = False
            self.moderation_status.configure(text=f'Pending submissions: {len(entries)}' if entries else 'No pending submissions.')
            for widget in self.moderation_list.winfo_children():
                widget.destroy()
            for uid, title in entries:
                ctk.CTkButton(self.moderation_list, text=title, anchor='w', fg_color='#242a36',
                              command=lambda key=uid: self.review_submission(key)).pack(fill='x', padx=4, pady=4)

        def failed(message):
            if self.community_session is session:
                self.moderation_loading = False
                self.moderation_status.configure(text=message)

        self.community_work(lambda: self.community.pending(session), done, failed)

    def review_submission(self, uid):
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
            if self.community_session is not session or self.moderation_uid != uid:
                return
            item, frames = result
            self.moderation_submission = item
            poster = ctk.CTkImage(frames[0][0], size=(156, 156))
            self.moderation_preview.configure(text=item.title[:24], image=poster)
            if item.format == 'gif':
                self.hover_preview.bind(self.moderation_preview, poster, ('submission', uid, id(item)), lambda: frames)
            self.moderation_approve.configure(state='normal')

        def failed(message):
            if self.community_session is session and self.moderation_uid == uid:
                self.moderation_preview.configure(text='Preview unavailable')
                self.moderation_status.configure(text=message)

        self.community_work(work, done, failed)

    def decide_submission(self, approve):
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
            if self.community_session is not session:
                return
            self.hover_preview.stop()
            self.hover_preview.unbind_preview(self.moderation_preview)
            self.moderation_preview.configure(text='Published' if approve else 'Rejected', image=None)
            if approve:
                self.community_loaded = False
            self.load_moderation()

        def failed(message):
            if self.community_session is session:
                self.moderation_status.configure(text=message)
                self.moderation_preview.configure(text='Select a submission to retry.', image=None)

        self.community_work(lambda: self.community.moderate(session, uid, item if approve else None), done, failed)

    def build_screens(self, tab):
        panel = ctk.CTkFrame(tab, fg_color='#1a1e27', corner_radius=16)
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
                self.status(f'Button {action} pressed · media shortcut sent', good=True)

    def build_settings(self, tab):
        panel = ctk.CTkFrame(tab, fg_color='#1a1e27', corner_radius=16)
        panel.pack(fill='x', pady=4)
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
            self.status(f'Could not save settings: {exc}')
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
        self.notes_status.configure(text='Loading release notes from GitHub…')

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
        try:
            saveConfig(self.assignments, enabled, self.minimize_to_tray)
        except OSError as exc:
            if self.faders_enabled:
                self.fader_switch.select()
            else:
                self.fader_switch.deselect()
            self.status(f'Could not save settings: {exc}')
            return
        self.settings_epoch += 1
        self.faders_enabled = enabled
        if enabled:
            self.status('Physical volume controls enabled', good=True)
        else:
            self.volume_overlay.hide()
            self.status('Physical faders disabled — audio is protected', good=True)

    def save_settings(self):
        assignments = {key: menu.get().strip() for key, menu in self.menus.items()}
        try:
            saveConfig(assignments, self.faders_enabled, self.minimize_to_tray)
        except OSError as exc:
            self.status(f'Could not save mappings: {exc}')
            return
        self.assignments = assignments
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
        self.screen_shortcut = custom_screens.ScreenShortcut()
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
        usb_animation = False
        compact_animation = False
        animation_cache = False
        pot_filter = PotFilter()  # independent per connection; never filters buttons or cover data

        def on_line(line):
            nonlocal usb_animation, compact_animation, animation_cache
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
                    if button in (1, 3):
                        self.events.put(('side_button', (button, time.monotonic())))
                    elif button == 2:
                        send_media_key(button)
                        self.events.put(('button', button))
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
                self.events.put(('status', (f'ESP32: {line}', False)))
                logging.error('ESP32: %s', line)
            elif line:
                logging.info('Serial: %s', line)

        def audio_worker():
            import comtypes
            comtypes.CoInitialize()
            previous_values = None
            try:
                while not finished.is_set() and not self.stop_event.is_set():
                    try:
                        values = latest_pots.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    old_values = previous_values or values
                    previous_values = values
                    if not self.faders_enabled:
                        continue
                    epoch = self.settings_epoch
                    assignments = dict(self.assignments)
                    foreground = foreground_window() if 'foreground' in assignments.values() else None
                    targets = []
                    levels = {}
                    show_overlay = False
                    for i, (old, value) in enumerate(zip(old_values, values), 1):
                        if finished.is_set() or self.stop_event.is_set() or not self.faders_enabled or self.settings_epoch != epoch:
                            break
                        mapping = assignments.get(f'pot{i}', 'master')
                        target_key = None
                        try:
                            target = mapping
                            if mapping == 'foreground':
                                target = foreground[1] if foreground else None
                            # Different knobs can address the same Windows volume.
                            target_key = (mapping == 'master', target.casefold()) if target else None
                            if not target or old == value:
                                continue
                            if mapping == 'foreground':
                                show_overlay = True
                                update_volume_levels({target_key}, levels)
                                level = levels.get(target_key)
                                if level is None:
                                    continue
                                # An absolute knob position belongs to the previous app.
                                # Apply only its movement to the current app's volume.
                                value = max(0, min(100, level[0] + value - old))
                                if value == level[0]:
                                    continue
                            if mapping == 'master':
                                setVolume(value)
                            elif not setAppValue(target, value):
                                continue  # session may open later
                            levels[target_key] = (value, None)
                            show_overlay = True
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
                        channels = [(mapping, *levels.get(key, (None, None))) for mapping, key in targets]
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
                        mgr = None
                        previous = None
                        sent_screen = None
                        encoded_key = None
                        encoded_animation = None
                        animation_signature = None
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
                                                self.events.put(('status', (f'Uploading GIF: {screen.stem}', True)))
                                                await asyncio.to_thread(link.send_animation, encoded_animation, compact=compact)
                                            sent_screen, previous = screen, None
                                            logging.info('GIF %s on controller %s: %s',
                                                         'resumed' if resumed else 'uploaded', port, screen.name)
                                            if self.active_screen == screen:
                                                self.events.put(('status', (f'Connected to {port} · playing {screen.stem}', True)))
                                            continue
                                        image = await asyncio.to_thread(Image.open, screen)
                                        with image:
                                            frame = await asyncio.to_thread(encode_rgb565, image)
                                        if self.active_screen == screen:
                                            link.send_frame(frame)
                                            sent_screen, previous = screen, None
                                            self.events.put(('status', (f'Connected to {port} · showing {screen.stem}', True)))
                                    continue
                                if time.monotonic() < next_refresh:
                                    continue
                                if mgr is None:
                                    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
                                    mgr = await asyncio.wait_for(GlobalSystemMediaTransportControlsSessionManager.request_async(), 5)
                                session = choose_session(mgr)
                                props = await asyncio.wait_for(session.try_get_media_properties_async(), 2) if session else None
                                if not props or not props.title:
                                    if sent_screen is not None:
                                        if self.active_screen == requested_screen:
                                            link.send_frame(bytes(240 * 240 * 2))
                                            sent_screen = None
                                            self.events.put(('idle', None))
                                    if previous is not None:
                                        previous = None
                                        self.events.put(('idle', None))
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
                                if self.active_screen != requested_screen:
                                    continue
                                link.send_frame(frame)
                                sent_screen = None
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
            elif typ=='patch_notes':
                self.notes_loading = False
                if data is None:
                    self.notes_status.configure(text='GitHub unavailable · showing bundled release notes')
                else:
                    self.notes_loaded = True
                    self.render_patch_notes(data)
                    self.notes_status.configure(text='GitHub Releases')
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
                self.screen_shortcut = custom_screens.ScreenShortcut()
                self.serial_online = False
                self.usb_animation_ready = False
                self.update_screen_status()
                self.volume_overlay.hide()
                self.connect_btn.configure(state='normal',text='Connect')
                self.set_tray_status('Disconnected')
        if overlay_channels is not None and self.faders_enabled and not self.stop_event.is_set():
            self.volume_overlay.show(overlay_channels)
        if not self.stop_event.is_set():
            self.run_screen_shortcut(self.screen_shortcut.flush(time.monotonic()))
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
        self.hover_preview.stop()
        if self.minimize_to_tray and self.tray is not None and self.tray_thread.is_alive() and self.tray.visible:
            self.withdraw()
        else:
            self.close()

    def close(self):
        self.stop_event.set()
        self.hover_preview.stop()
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
