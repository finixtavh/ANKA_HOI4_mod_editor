"""Shared modal dialogs for editor modules (focuses, decisions, ...).

All dialogs follow the app pattern: themed `tk.Toplevel`, centered over the main
window, `grab_set()`, callbacks instead of return values. The `editor` handed in is
any editor module (provides `t`, `palette`); richer dialogs (icon gallery) also use
its sprite resolver.
"""
from __future__ import annotations

import re
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import ttk
from typing import Callable

from lark.exceptions import UnexpectedInput
from PIL import Image, ImageTk

from ...core.pdx import dumps
from ...services import recommended_icons
from ...ui.hotkeys import bind_ctrl
from ...ui.widgets import ImageDropZone

_ID_RE = re.compile(r"^\w+$")


class BaseDialog(tk.Toplevel):
    def __init__(self, master, editor, title: str, size: tuple[int, int]):
        super().__init__(master)
        self.editor = editor
        self.t = editor.t
        self.palette = editor.palette
        self.title(title)
        self.configure(bg=self.palette.bg)
        top = master.winfo_toplevel()
        self.transient(top)
        w, h = size
        self.geometry(f"{w}x{h}")
        self.update_idletasks()
        # Center over the application window, not over `master` (which may be a
        # narrow side panel — that used to shove dialogs to the screen edge).
        x = top.winfo_rootx() + (top.winfo_width() - w) // 2
        y = top.winfo_rooty() + (top.winfo_height() - h) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.grab_set()
        self.bind("<Escape>", lambda e: self.destroy())

    def buttons_row(self, parent, submit_text: str | None = None) -> ttk.Frame:
        row = ttk.Frame(parent, style="Card.TFrame")
        ttk.Button(row, text=self.t("common.cancel"), command=self.destroy).pack(
            side="right", padx=(6, 0))
        ttk.Button(row, text=submit_text or self.t("common.save"),
                   style="Accent.TButton", command=self._submit).pack(side="right")
        return row

    def _submit(self) -> None:  # pragma: no cover - overridden
        self.destroy()


class TextPromptDialog(BaseDialog):
    """One-line prompt (ids). Validates ``\\w+`` and uniqueness; optional kind choice."""

    def __init__(self, master, editor, title: str, label: str,
                 on_submit: Callable[[str], None], initial: str = "",
                 taken: set[str] | None = None,
                 choices_label: str = "", choices: list[tuple[str, str]] | None = None,
                 pattern: str | None = None):
        super().__init__(master, editor, title, (430, 210 if choices else 165))
        self._on_submit = on_submit
        self._taken = taken or set()
        self._pattern = re.compile(pattern) if pattern else _ID_RE

        body = ttk.Frame(self, style="Card.TFrame", padding=14)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=label, style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self._var = tk.StringVar(value=initial)
        entry = ttk.Entry(body, textvariable=self._var)
        entry.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        entry.focus_set()
        entry.icursor("end")
        entry.bind("<Return>", lambda e: self._submit())

        self._choice = tk.StringVar()
        self._choices = choices or []
        if self._choices:
            ttk.Label(body, text=choices_label, style="CardMuted.TLabel").grid(
                row=2, column=0, sticky="w")
            combo = ttk.Combobox(body, state="readonly",
                                 values=[label for _v, label in self._choices])
            combo.grid(row=3, column=0, sticky="ew", pady=(2, 8))
            combo.current(0)
            self._combo = combo
        self._error = ttk.Label(body, text="", style="CardMuted.TLabel",
                                foreground=self.palette.danger)
        self._error.grid(row=4, column=0, sticky="w")
        self.buttons_row(body, self.t("common.add")).grid(row=5, column=0, sticky="ew")

    def set_choice(self, value: str) -> None:
        for i, (v, _label) in enumerate(self._choices):
            if v == value:
                self._combo.current(i)
                return

    def _submit(self) -> None:
        value = self._var.get().strip()
        if not self._pattern.match(value):
            self._error.configure(text=self.t("focuses.err.bad_id"))
            return
        if value in self._taken:
            self._error.configure(text=self.t("focuses.err.duplicate_id"))
            return
        # Read widget state BEFORE destroy() — the combobox dies with the dialog.
        choice = self._choices[self._combo.current()][0] if self._choices else None
        self.destroy()
        if choice is not None:
            self._on_submit(value, choice)  # type: ignore[call-arg]
        else:
            self._on_submit(value)


class MultiPickDialog(BaseDialog):
    """Searchable multi-select list; calls `on_pick(selected_values)`.

    `items` may be plain strings or ``(display, value)`` pairs — the list shows
    the display text but selection returns the values. Shift/Ctrl extend the
    selection, and "Select all" / "Clear" act on the currently shown rows."""

    def __init__(self, master, editor, title: str,
                 items: "list[str] | list[tuple[str, str]]",
                 on_pick: Callable[[list[str]], None],
                 preselected: set[str] | None = None):
        super().__init__(master, editor, title, (440, 540))
        self._on_pick = on_pick
        self._options = [(it, it) if isinstance(it, str) else it for it in items]
        self._pre = set(preselected or ())
        self._shown = []
        self._labels = tk.Variable(master=self, value=())

        body = ttk.Frame(self, style="Card.TFrame", padding=12)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)

        self._search = tk.StringVar()
        self._search.trace_add("write", lambda *_: self._refresh())
        ttk.Entry(body, textvariable=self._search).grid(row=0, column=0, sticky="ew",
                                                        pady=(0, 8))
        self._tree = tk.Listbox(body, listvariable=self._labels, selectmode="extended",
                                exportselection=False, bg=self.palette.surface_alt,
                                fg=self.palette.text, relief="flat",
                                selectbackground=self.palette.accent)
        self._tree.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(body, orient="vertical", command=self._tree.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self._tree.configure(yscrollcommand=sb.set)
        self._tree.bind("<Double-1>", lambda e: self._submit())

        tools = ttk.Frame(body, style="Card.TFrame")
        tools.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(tools, text=self.t("common.select_all"),
                   command=self._select_all).pack(side="left")
        ttk.Button(tools, text=self.t("common.clear_selection"),
                   command=self._clear).pack(side="left", padx=6)
        self.buttons_row(body, self.t("common.save")).grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._refresh()

    def _refresh(self) -> None:
        self._sync_selection()
        q = self._search.get().strip().lower()
        self._shown = [(display, value) for display, value in self._options
                       if not q or q in display.lower() or q in str(value).lower()]
        self._tree.selection_clear(0, "end")
        self._labels.set(tuple(d for d, _ in self._shown))
        for i, (_, value) in enumerate(self._shown):
            if value in self._pre:
                self._tree.selection_set(i)

    def _sync_selection(self):
        self._pre.difference_update(value for _, value in self._shown)
        self._pre.update(self._shown[i][1] for i in self._tree.curselection())

    def _select_all(self) -> None:
        self._tree.selection_set(0, "end")

    def _clear(self) -> None:
        self._pre.clear()
        self._tree.selection_clear(0, "end")

    def _submit(self) -> None:
        self._sync_selection()
        picked = list(dict.fromkeys(value for _, value in self._options if value in self._pre))
        self.destroy()
        self._on_pick(picked)


class SinglePickDialog(BaseDialog):
    """Searchable single-select picker over (display, value) options.
    The search matches the whole display string — so states are found both by id
    and by name, countries by tag and name, etc."""

    def __init__(self, master, editor, title: str,
                 options: list[tuple[str, str]],
                 on_pick: Callable[[str], None], current: str = ""):
        super().__init__(master, editor, title, (440, 520))
        self._options = options
        self._on_pick = on_pick
        self._shown: list[tuple[str, str]] = []

        body = ttk.Frame(self, style="Card.TFrame", padding=12)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)

        self._search = tk.StringVar()
        self._search.trace_add("write", lambda *_: self._refresh())
        entry = ttk.Entry(body, textvariable=self._search)
        entry.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        entry.focus_set()
        entry.bind("<Return>", lambda e: self._submit())

        self._labels = tk.Variable(master=self, value=())
        self._list = tk.Listbox(body, listvariable=self._labels,
                                 bg=self.palette.surface_alt, fg=self.palette.text,
                                relief="flat", selectbackground=self.palette.accent,
                                font=("Consolas", 10), exportselection=False)
        self._list.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(body, orient="vertical", command=self._list.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self._list.configure(yscrollcommand=sb.set)
        self._list.bind("<Double-1>", lambda e: self._submit())

        row = ttk.Frame(body, style="Card.TFrame")
        row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(row, text=self.t("common.cancel"),
                   command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(row, text=self.t("common.ok"), style="Accent.TButton",
                   command=self._submit).pack(side="right")

        self._current = current
        self._refresh()

    def _refresh(self) -> None:
        q = self._search.get().strip().lower()
        self._shown = [(display, value) for display, value in self._options
                       if not q or q in display.lower() or q in str(value).lower()]
        self._list.selection_clear(0, "end")
        self._labels.set(tuple(d for d, _ in self._shown))
        for i, (_, value) in enumerate(self._shown):
            if value == self._current:
                self._list.selection_set(i)
                self._list.see(i)
                break

    def _submit(self) -> None:
        sel = self._list.curselection()
        if not sel:
            return
        value = self._shown[sel[0]][1]
        self.destroy()
        self._on_pick(value)


class PdxPreviewDialog(BaseDialog):
    """Plain script viewer with optional editing and one-click copy."""

    def __init__(self, master, editor, title: str, node, *, on_save=None, hint=""):
        super().__init__(master, editor, title, (640, 560))
        self.resizable(True, True)
        self._on_save = on_save
        script = node if isinstance(node, str) else dumps(node).rstrip("\n")

        body = ttk.Frame(self, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)
        if hint:
            ttk.Label(body, text=hint, style="CardMuted.TLabel", wraplength=545).grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.text = text = tk.Text(body, wrap="none", bg=self.palette.surface_alt,
                                   fg=self.palette.text, insertbackground=self.palette.text,
                                   relief="flat", font=("Consolas", 10), tabs="24",
                                   undo=on_save is not None)
        text.grid(row=1, column=0, sticky="nsew")
        ysb = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        ysb.grid(row=1, column=1, sticky="ns")
        xsb = ttk.Scrollbar(body, orient="horizontal", command=text.xview)
        xsb.grid(row=2, column=0, sticky="ew")
        text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        text.insert("1.0", script)
        if on_save is None:
            text.configure(state="disabled")
        else:
            text.edit_reset()
            text.focus_set()
            bind_ctrl(self, "s", self._save_shortcut)

        bar = ttk.Frame(body, style="Card.TFrame")
        bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._status = ttk.Label(body, text="", style="CardMuted.TLabel", wraplength=545)
        self._status.grid(row=4, column=0, columnspan=2, sticky="w")
        close_key = "common.close" if on_save is None else "common.cancel"
        ttk.Button(bar, text=self.t(close_key),
                   command=self.destroy).pack(side="right", padx=(6, 0))
        if on_save is not None:
            ttk.Button(bar, text=self.t("common.save"), style="Accent.TButton",
                       command=self._submit).pack(side="right")
        ttk.Button(bar, text="📋 " + self.t("focuses.script.copy"),
                   style="Accent.TButton" if on_save is None else "TButton",
                   command=self._copy).pack(side="right", padx=(0, 6))

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.text.get("1.0", "end-1c"))
        self._status.configure(text="✓ " + self.t("focuses.script.copied"),
                               foreground=self.palette.text_muted)

    def _save_shortcut(self, _event):
        self._submit()
        return "break"

    def _submit(self) -> None:
        if self._on_save is None:
            return
        try:
            self._on_save(self.text.get("1.0", "end-1c"))
        except UnexpectedInput as exc:
            message = self.t("ideas.code_syntax", line=exc.line, column=exc.column)
            self._status.configure(text=message, foreground=self.palette.danger)
            self.text.focus_set()
            self.text.see(f"{max(1, exc.line)}.{max(0, exc.column - 1)}")
            return
        except (OSError, ValueError) as exc:
            self._status.configure(text=str(exc), foreground=self.palette.danger)
            return
        self.destroy()


class IconPickerDialog(BaseDialog):
    """Contextual sprite gallery. Only the current page decodes thumbnails."""

    COLS = 6
    PAGE = 24
    THUMB = (88, 60)

    def __init__(self, master, editor, resolver, current: str,
                 on_pick: Callable[[str], None] | None,
                 on_import: Callable[[object, bool], None] | None = None,
                 prefixes: tuple[str, ...] = ("GFX_focus_", "GFX_goal_"), *,
                 profile: str | None = None, technology_ids=None,
                 assets_provider=None, on_asset=None):
        previous_grab = master.grab_current()
        super().__init__(master, editor, editor.t("icons.title"), (780, 580))
        self._resolver = resolver
        self._on_pick = on_pick
        self._on_asset = on_asset
        self._parent_grab = previous_grab
        self._photos = []
        self._candidates = None
        self._matches = []
        self._page = 0
        self._job = None
        self._search_job = None
        self._thumbnails = []
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="anka-icon")
        self.bind("<Destroy>", self._cleanup, add=True)

        body = ttk.Frame(self, style="Card.TFrame", padding=12)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.rowconfigure(2, weight=1)
        body.columnconfigure(0, weight=1)

        top = ttk.Frame(body, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text=self.t("icons.search"), style="CardMuted.TLabel").grid(
            row=0, column=0, sticky="w")
        self._search = tk.StringVar(master=self)
        entry = ttk.Entry(top, textvariable=self._search)
        entry.grid(row=1, column=0, sticky="ew")
        entry.focus_set()
        self._search.trace_add("write", self._schedule_search)
        self._recommended = tk.BooleanVar(master=self, value=True)
        for column, (label, value) in enumerate((("icons.recommended", True),
                                                ("icons.all", False)), 1):
            ttk.Radiobutton(top, text=self.t(label), value=value,
                            variable=self._recommended, command=self._refresh).grid(
                row=1, column=column, padx=(10, 0), sticky="w")
        self._current = current
        self._detail = ttk.Label(body, style="CardMuted.TLabel", width=95)
        self._detail.grid(row=1, column=0, sticky="ew")
        self._grid = ttk.Frame(body, style="Card.TFrame")
        self._grid.grid(row=2, column=0, sticky="nsew", pady=(5, 0))
        for col in range(self.COLS):
            self._grid.columnconfigure(col, weight=1, uniform="icon")
        self._placeholder = ImageTk.PhotoImage(Image.new("RGBA", self.THUMB), master=self)

        bottom = ttk.Frame(body, style="Card.TFrame")
        bottom.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self._previous = ttk.Button(bottom, text="‹", width=3, command=lambda: self._change_page(-1))
        self._next = ttk.Button(bottom, text="›", width=3, command=lambda: self._change_page(1))
        self._previous.pack(side="left")
        self._next.pack(side="left", padx=(3, 8))
        self.bind("<Prior>", lambda _: self._change_page(-1))
        self.bind("<Next>", lambda _: self._change_page(1))
        for button in (self._previous, self._next):
            button.state(["disabled"])
        self._counter = ttk.Label(bottom, text=self.t("icons.indexing"), style="CardMuted.TLabel")
        self._counter.pack(side="left")
        if on_import is not None:
            self._keep_size = tk.BooleanVar(master=self, value=False)
            zone = ImageDropZone(bottom,
                                 lambda p: on_import(p, self._keep_size.get()),
                                 prompt=self.t("focuses.import_icon"),
                                 preview_size=(76, 32), palette=self.palette)
            zone.pack(side="right")
            ttk.Checkbutton(bottom, text=self.t("focuses.import_no_resize"),
                            style="Card.TCheckbutton",
                            variable=self._keep_size).pack(side="right", padx=8)
        ttk.Button(bottom, text=self.t("common.cancel"),
                   command=self.destroy).pack(side="right", padx=8)
        self._index = self._pool.submit(
            lambda: recommended_icons.catalog(
                assets_provider() if assets_provider else resolver.assets(), profile, prefixes,
                technology_ids() if technology_ids else ()))
        self._job = self.after(25, self._read_index)

    def _cleanup(self, event):
        if event.widget is not self:
            return
        for job in (self._job, self._search_job):
            if job is not None:
                self.after_cancel(job)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._photos.clear()
        self._placeholder = None
        if self._parent_grab is not None and self._parent_grab.winfo_exists():
            try:
                self._parent_grab.grab_set()
            except tk.TclError:
                pass

    def _read_index(self):
        self._job = None
        if not self._index.done():
            self._job = self.after(25, self._read_index)
            return
        try:
            self._candidates = self._index.result()
        except Exception as exc:
            self._counter.configure(text=self.t("icons.index_error"))
            self._detail.configure(text=str(exc))
            return
        self._refresh()

    def _schedule_search(self, *_):
        if self._search_job is not None:
            self.after_cancel(self._search_job)
        self._search_job = self.after(125, self._refresh)

    def _refresh(self) -> None:
        if self._search_job is not None:
            self.after_cancel(self._search_job)
            self._search_job = None
        if self._candidates is None:
            return
        self._matches = recommended_icons.matches(
            self._candidates, self._search.get(), recommended=self._recommended.get())
        self._page = 0
        self._show_page()

    def _change_page(self, delta):
        page = self._page + delta
        if page >= 0 and page * self.PAGE < len(self._matches):
            self._page = page
            self._show_page()

    def _show_page(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        for future, _ in self._thumbnails:
            future.cancel()
        self._thumbnails.clear()
        for w in self._grid.winfo_children():
            w.destroy()
        self._photos.clear()
        start = self._page * self.PAGE
        page = self._matches[start:start + self.PAGE]
        self._counter.configure(text=(f"{start + 1}–{start + len(page)} / {len(self._matches)}"
                                      if page else self.t("icons.empty")))
        self._previous.configure(state="normal" if start else "disabled")
        self._next.configure(state="normal" if start + len(page) < len(self._matches) else "disabled")
        self._detail.configure(text=self._current if page else self.t("icons.empty_hint"))
        for i, asset in enumerate(page):
            text = asset.name.removeprefix("GFX_")
            style = "Accent.TButton" if asset.name == self._current else "TButton"
            button = ttk.Button(self._grid, image=self._placeholder, text=text[:15],
                                compound="top", style=style, state="disabled",
                                command=lambda a=asset: self._pick(a))
            button.grid(row=i // self.COLS, column=i % self.COLS, sticky="nsew", padx=2, pady=2)
            button.bind("<Enter>", lambda _e, a=asset: self._detail.configure(
                text=f"{a.name}   ·   {a.texture}"))
            button.bind("<FocusIn>", lambda _e, a=asset: self._detail.configure(text=a.name))
            self._thumbnails.append((self._pool.submit(self._load_thumbnail, self._resolver,
                                                        asset, self.THUMB), button))
        if self._thumbnails:
            self._job = self.after(16, self._render_thumbnails)

    @staticmethod
    def _load_thumbnail(resolver, asset, bounds):
        path = resolver.resolve(asset.name) if resolver is not None else asset.path
        if path is None or not path.is_file():
            return False, None
        try:
            return True, recommended_icons.load_frame(path, asset.frames, bounds)
        except Exception:
            return True, None  # still usable by HOI4 when Pillow cannot preview it

    def _render_thumbnails(self):
        self._job = None
        pending = []
        shown = 0
        for future, button in self._thumbnails:
            if shown >= 8 or not future.done():
                pending.append((future, button))
                continue
            shown += 1
            try:
                usable, image = future.result()
            except Exception:
                continue
            if image is not None:
                tile = Image.new("RGBA", self.THUMB)
                tile.paste(image, ((self.THUMB[0] - image.width) // 2,
                                   (self.THUMB[1] - image.height) // 2))
                photo = ImageTk.PhotoImage(tile, master=self)
                self._photos.append(photo)
                button.configure(image=photo)
            if usable:
                button.state(["!disabled"])
        self._thumbnails = pending
        if pending:
            self._job = self.after(16, self._render_thumbnails)

    def _pick(self, asset) -> None:
        self.destroy()
        if self._on_asset is not None:
            self._on_asset(asset)
        elif self._on_pick is not None:
            self._on_pick(asset.name)
