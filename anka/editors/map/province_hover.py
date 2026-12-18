"""Delayed, cursor-positioned map tooltip with flag artwork."""
from __future__ import annotations

import tkinter as tk

from PIL import Image, ImageTk


class ProvinceHover:
    def __init__(self, canvas, palette, details):
        self.canvas = canvas
        self.palette = palette
        self.details = details
        self._pid = None
        self._job = None
        self._tip = None
        self._image = None
        for button in (1, 2, 3):
            canvas.bind(f"<ButtonPress-{button}>", self.hide, add=True)
        canvas.bind("<Destroy>", self.hide, add=True)
        canvas.bind("<Unmap>", self.hide, add=True)

    def update(self, pid):
        if pid == self._pid:
            return
        self.hide()
        self._pid = pid
        if pid is not None:
            self._job = self.canvas.after(450, self._show)

    def hide(self, _event=None):
        self._pid = None
        if self._job is not None:
            self.canvas.after_cancel(self._job)
            self._job = None
        if self._tip is not None:
            if self._tip.winfo_exists():
                self._tip.destroy()
            self._tip = None
        self._image = None

    def _show(self):
        self._job = None
        text, flag = self.details(self._pid)
        if not text or not self.canvas.winfo_viewable():
            return
        x, y = self.canvas.winfo_pointerxy()
        tip = self._tip = tk.Toplevel(self.canvas)
        tip.withdraw()
        tip.wm_overrideredirect(True)
        p = self.palette
        frame = tk.Frame(tip, bg=p.surface_alt, highlightthickness=1, highlightbackground=p.border)
        frame.pack(fill="both", expand=True)
        if flag is not None:
            try:
                with Image.open(flag) as source:
                    image = source.convert("RGBA")
                image.thumbnail((52, 34), Image.Resampling.LANCZOS)
                self._image = ImageTk.PhotoImage(image, master=tip)
            except (OSError, ValueError):
                pass
        if self._image is not None:
            tk.Label(frame, image=self._image, bg=p.surface_alt).pack(side="left", anchor="n", padx=(8, 0), pady=6)
        tk.Label(frame, text=text, bg=p.surface_alt, fg=p.text, justify="left",
                 wraplength=355, padx=8, pady=6, font=("Segoe UI", 9)).pack(side="left")
        tip.update_idletasks()
        # Flip the tooltip near the screen edge without covering the pointer.
        right = x + 16 + tip.winfo_reqwidth()
        below = y + 20 + tip.winfo_reqheight()
        if right > self.canvas.winfo_screenwidth():
            x -= tip.winfo_reqwidth() + 24
        if below > self.canvas.winfo_screenheight():
            y -= tip.winfo_reqheight() + 28
        tip.geometry(f"+{max(0, x + 16)}+{max(0, y + 20)}")
        tip.deiconify()
