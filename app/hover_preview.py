"""Animate only the screen card currently under the cursor."""
from collections import OrderedDict

import customtkinter as ctk


class HoverPreview:
    def __init__(self, root, submit):
        self.root = root
        self.submit = submit
        self.card = None
        self.poster = None
        self.timer = None
        self.leave_timer = None
        self.generation = 0
        self.cache = OrderedDict()

    def bind(self, card, poster, key, loader):
        if not hasattr(card, '_screen_hover'):
            card.bind('<Enter>', lambda _: self.enter(card, *card._screen_hover) if card._screen_hover else None)
            card.bind('<Leave>', lambda _: self.leave(card))
        card._screen_hover = (poster, key, loader)

    def unbind_preview(self, card):
        if hasattr(card, '_screen_hover'):
            card._screen_hover = None

    def enter(self, card, poster, key, loader):
        if self.card is card:
            return
        self.stop()
        self.card, self.poster = card, poster
        generation = self.generation

        def load():
            self.timer = None
            if key in self.cache:
                frames = self.cache[key]
                self.cache.move_to_end(key)
                start(frames)
            else:
                self.submit(loader, received, lambda _: None)

        def received(frames):
            if key[0] == 'submission' and generation != self.generation:
                return
            self.cache[key] = frames
            self.cache.move_to_end(key)
            if len(self.cache) > 6:
                self.cache.popitem(last=False)
            start(frames)

        def start(frames):
            if generation == self.generation and len(frames) > 1:
                images = [(ctk.CTkImage(frame, size=poster.cget('size')), duration)
                          for frame, duration in frames]
                play(images, 0)

        def play(frames, index):
            if generation != self.generation or not card.winfo_exists() or not card.winfo_viewable():
                return
            picture, duration = frames[index]
            card.configure(image=picture)
            self.timer = self.root.after(duration, play, frames, (index + 1) % len(frames))

        self.timer = self.root.after(230, load)

    def leave(self, card):
        if self.card is not card or self.leave_timer is not None:
            return

        def check_pointer():
            self.leave_timer = None
            if self.card is not card:
                return
            if card.winfo_exists() and card.winfo_viewable():
                x, y = card.winfo_pointerxy()
                left, top = card.winfo_rootx(), card.winfo_rooty()
                if left <= x < left + card.winfo_width() and top <= y < top + card.winfo_height():
                    return
            self.stop()

        self.leave_timer = self.root.after_idle(check_pointer)

    def stop(self):
        self.generation += 1
        for job in (self.timer, self.leave_timer):
            if job is not None:
                self.root.after_cancel(job)
        self.timer = self.leave_timer = None
        if self.card is not None and self.card.winfo_exists():
            self.card.configure(image=self.poster)
        self.card = self.poster = None
