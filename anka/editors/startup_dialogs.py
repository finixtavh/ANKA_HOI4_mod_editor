"""Country roster and art tools for the startup preview."""
from __future__ import annotations

import tkinter as tk
import unicodedata
from pathlib import Path
from tkinter import filedialog, ttk

from .common import BaseDialog
from .common.dialogs import IconPickerDialog


class StartupChildDialog(BaseDialog):
    def __init__(self, preview, title, size):
        super().__init__(preview, preview.editor, title, size)
        self.preview = preview

    def destroy(self):
        super().destroy()
        if self.preview.winfo_exists():
            self.preview.grab_set()


def _searchable(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))


class FeaturedCountriesDialog(StartupChildDialog):
    def __init__(self, preview):
        super().__init__(preview, "Featured Countries", (900, 500))
        self.minsize(720, 375)
        self._bookmark = preview._bookmark
        self._groups = {
            kind: [c.tag for c in self._bookmark.countries if c.tag != "---" and c.minor == kind]
            for kind in (False, True)
        }
        self._catalog = dict(preview.catalog)
        self._names = preview.names
        self._keys = sorted(self._catalog, key=lambda tag: (_searchable(self._names[tag]), tag))
        self._search_labels = {tag: _searchable(f"{tag} {self._names[tag]} {self._catalog[tag]}")
                               for tag in self._keys}

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Choose which countries appear on this bookmark. The list order determines "
                             "their slots in each grid.", wraplength=670,
                  style="Muted.TLabel").pack(anchor="w")
        lists = ttk.Frame(body)
        lists.pack(fill="both", expand=True, pady=8)
        for col in range(3):
            lists.columnconfigure(col, weight=1, uniform="roster")
        lists.rowconfigure(0, weight=1)

        available = self._column(lists, 0)
        ttk.Label(available, text="Available countries", style="Heading.TLabel").pack(anchor="w")
        self._query = tk.StringVar(master=self)
        search = ttk.Entry(available, textvariable=self._query)
        search.pack(fill="x", pady=(4, 0))
        self._available = self._list(available)
        actions = ttk.Frame(available)
        actions.pack(fill="x")
        for kind, label in ((False, "Add as major"), (True, "Add as minor")):
            ttk.Button(actions, text=label, command=lambda k=kind: self._add(k)).pack(
                side="left", fill="x", expand=True)

        self._trees, self._headings = {}, {}
        for col, (kind, title) in enumerate(((False, "Major cards"), (True, "Minor cards")), 1):
            panel = self._column(lists, col)
            self._headings[kind] = ttk.Label(panel, text=title, style="Heading.TLabel")
            self._headings[kind].pack(anchor="w")
            self._trees[kind] = self._list(panel)
            actions = ttk.Frame(panel)
            actions.pack(fill="x")
            for label, command in (
                ("↑", lambda k=kind: self._shift(k, -1)),
                ("↓", lambda k=kind: self._shift(k, 1)),
                ("Remove", lambda k=kind: self._remove(k)),
                ("To major" if kind else "To minor", lambda k=kind: self._transfer(k)),
            ):
                ttk.Button(actions, text=label, padding=(4, 3), command=command).pack(
                    side="left", fill="x", expand=True)

        self._error = ttk.Label(body, foreground=self.palette.danger, wraplength=670)
        self._error.pack(anchor="w")
        ttk.Label(body, text="This changes featured cards only. A country still needs to exist "
                             "at the start date; HOI4 may hide minor cards without a dedicated focus tree.",
                  wraplength=670, style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        self.buttons_row(body, "Save countries").pack(fill="x")
        self._query.trace_add("write", self._refresh_available)
        self._refresh()
        search.focus_set()

    @staticmethod
    def _column(parent, col):
        box = ttk.Frame(parent)
        box.grid(row=0, column=col, sticky="nsew", padx=(0, 9 if col < 2 else 0))
        return box

    @staticmethod
    def _list(parent):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True, pady=5)
        tree = ttk.Treeview(box, show="tree", selectmode="extended", height=7)
        tree.column("#0", width=200, minwidth=75)

        def select_all(_event):
            tree.selection_set(tree.get_children())
            return "break"

        tree.bind("<Control-a>", select_all)
        scroll = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def _set_rows(self, tree, tags, selected=(), *, numbered=False):
        tree.delete(*tree.get_children())
        for i, tag in enumerate(tags, 1):
            number = f"{i}. " if numbered else ""
            title = f"{number}{tag} · {self._names.get(tag, tag)}"
            if tag == self._bookmark.default_country and numbered:
                title += " · Default"
            tree.insert("", "end", iid=tag, text=title)
        selected = [tag for tag in selected if tree.exists(tag)]
        if selected:
            tree.selection_set(selected)
            tree.focus(selected[0])
            tree.see(selected[0])

    def _refresh_available(self, *_):
        shown = set(self._groups[False]) | set(self._groups[True])
        words = _searchable(self._query.get()).split()
        tags = [tag for tag in self._keys if tag not in shown and
                all(word in self._search_labels[tag] for word in words)]
        self._set_rows(self._available, tags, self._available.selection())

    def _refresh(self, group=None, selected=()):
        for kind, tree in self._trees.items():
            title = "Minor cards" if kind else "Major cards"
            self._headings[kind].configure(text=f"{title} ({len(self._groups[kind])})")
            self._set_rows(tree, self._groups[kind], selected if kind == group else tree.selection(),
                           numbered=True)
        self._refresh_available()

    def _chosen(self, kind):
        tags = set(self._trees[kind].selection())
        return [tag for tag in self._groups[kind] if tag in tags]

    def _add(self, kind):
        tags = set(self._available.selection())
        chosen = [tag for tag in self._available.get_children() if tag in tags]
        self._groups[kind].extend(chosen)
        self._refresh(kind, chosen)

    def _remove(self, kind):
        chosen = set(self._chosen(kind))
        self._groups[kind] = [tag for tag in self._groups[kind] if tag not in chosen]
        self._refresh()

    def _transfer(self, kind):
        chosen = self._chosen(kind)
        self._groups[kind] = [tag for tag in self._groups[kind] if tag not in chosen]
        self._groups[not kind].extend(chosen)
        self._refresh(not kind, chosen)

    def _shift(self, kind, delta):
        chosen = self._chosen(kind)
        group = self._groups[kind]
        indexes = range(1, len(group)) if delta < 0 else range(len(group) - 2, -1, -1)
        for i in indexes:
            j = i + delta
            if group[i] in chosen and group[j] not in chosen:
                group[i], group[j] = group[j], group[i]
        self._refresh(kind, chosen)

    def _submit(self):
        try:
            path = self.preview.service.save_countries(self._bookmark, self._groups[False],
                                                       self._groups[True])
        except Exception as exc:
            self._error.configure(text=str(exc))
            return
        self.destroy()
        self.preview._after_roster_save(path)


class StartupArtDialog(StartupChildDialog):
    def __init__(self, preview):
        super().__init__(preview, "Startup Artwork", (550, 275))
        self._bookmark = preview._bookmark
        self._targets = {
            "countries": ("Country selection background", preview.layout.country_background),
            "dates": ("Start date selection background", preview.layout.scenario_background),
        } if preview.layout.source is not None else {}
        if self._bookmark is not None:
            self._targets["picture"] = ("Selected bookmark illustration", self._bookmark.picture)
        keys = list(self._targets)
        self._image = None

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text="Artwork target", style="Heading.TLabel").grid(row=0, column=0, sticky="w")
        self._target = ttk.Combobox(body, state="readonly", values=[v[0] for v in self._targets.values()])
        self._target.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 10))
        scene = preview.scene.get()
        self._target.current(keys.index(scene) if scene in keys else 0)
        self._target.bind("<<ComboboxSelected>>", self._select_target)
        self._sprite = tk.StringVar(master=self)
        ttk.Label(body, text="Existing sprite").grid(row=2, column=0, sticky="w")
        self._sprite_entry = ttk.Entry(body, textvariable=self._sprite)
        self._sprite_entry.grid(row=3, column=0, sticky="ew", padx=(0, 6))
        self._browse = ttk.Button(body, text="Browse sprites…", command=self._pick_sprite)
        self._browse.grid(row=3, column=1, sticky="ew")
        self._file_label = ttk.Label(body, text="Or import an image (cropped to fit).",
                                     style="Muted.TLabel", wraplength=365)
        self._file_label.grid(row=4, column=0, sticky="w", pady=10)
        ttk.Button(body, text="Import image…", command=self._pick_file).grid(
            row=4, column=1, sticky="ew")
        self._clear_file = ttk.Button(body, text="Use sprite instead", command=self._reset_file)
        self._clear_file.grid(row=5, column=0, sticky="w")
        self._error = ttk.Label(body, foreground=self.palette.danger, wraplength=509)
        self._error.grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.buttons_row(body, "Save artwork").grid(row=7, column=0, columnspan=2, sticky="sew")
        body.rowconfigure(7, weight=1)
        self._select_target()

    def _key(self):
        return list(self._targets)[self._target.current()]

    def _select_target(self, _event=None):
        self._sprite.set(self._targets[self._key()][1])
        self._reset_file()
        self._error.configure(text="")

    def _reset_file(self):
        self._image = None
        self._file_label.configure(text="Or import an image (cropped to fit).")
        self._sprite_entry.state(["!disabled"])
        self._browse.state(["!disabled"])
        self._clear_file.grid_remove()

    def _pick_sprite(self):
        IconPickerDialog(self, self.editor, self.preview.context.sprites,
                         self._sprite.get(), self._sprite.set,
                         prefixes=("GFX_select_date", "GFX_country_selection", "GFX_startup_"))

    def _pick_file(self):
        path = filedialog.askopenfilename(parent=self, title="Import startup artwork", filetypes=[
            ("Images", "*.png *.jpg *.jpeg *.tga *.dds *.bmp *.webp"), ("All files", "*.*")])
        if path:
            self._image = Path(path)
            self._file_label.configure(text=self._image.name)
            self._sprite_entry.state(["disabled"])
            self._browse.state(["disabled"])
            self._clear_file.grid()

    def _submit(self):
        key = self._key()
        try:
            path = self.preview.service.save_art(key, sprite=self._sprite.get(), image=self._image,
                                                 bookmark=self._bookmark)
        except Exception as exc:
            self._error.configure(text=str(exc))
            return
        self.destroy()
        self.preview._after_art_save(path, key)
