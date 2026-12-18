"""Interactive preview of the bookmark picker and featured-country screen."""
from __future__ import annotations

import tkinter as tk
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk

from ..core.guirender.layout import Rect
from ..services.recommended_icons import load_frame
from ..services.startup_service import GRID_SPECS, TIMELINE_FIELDS, StartupService, date_parts
from ..ui.widgets.background_read import BackgroundRead
from ..ui.widgets.scrollable import ScrollableFrame
from .common import BaseDialog
from .startup_dialogs import FeaturedCountriesDialog, StartupArtDialog, StartupChildDialog

_FIELDS = (
    ("x", "Grid X"), ("y", "Grid Y"), ("step_x", "Slot width"), ("step_y", "Slot height"),
    ("columns", "Max columns"), ("rows", "Max rows"), ("scale", "Card scale (%)"),
)


class StartupPreview(BaseDialog):
    def __init__(self, master, editor, current_file=None, on_close=None):
        screen = master.winfo_toplevel()
        super().__init__(master, editor, "Startup Preview",
                         (min(1200, screen.winfo_screenwidth() - 64),
                          min(750, screen.winfo_screenheight() - 92)))
        self.minsize(840, 600)
        self.context = editor.context
        self.service = StartupService(self.context)
        self.countries = self.service.countries
        self.catalog = self.service.country_catalog()
        self.names = {tag: editor.loc_get(tag, "english") or name for tag, name in self.catalog.items()}
        self._on_close = on_close
        self._cache = OrderedDict()
        self._flags = {}
        self._portrait_ids, self._portrait_countries = {}, {}
        self._portrait_paths = {}
        self._hits = []
        self._areas = {}
        self._handle = None
        self._drag = None
        self._selected_tag = ""
        self._country_options = []
        self._draw_job = None
        self._art_job = None
        self._key = "major"
        self._bookmark = None
        self._sprites_ready = self.context.warm_sprites()
        self._build()
        self._reload(preferred_file=current_file)
        self._art_job = self.after(75, self._art_ready)
        if self.bookmarks:
            BackgroundRead(self.canvas, self.service.portraits, self._set_portraits,
                           lambda _exc: None)  # preview remains usable with placeholders

    def _build(self):
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        # Only the canvas/inspector row may shrink. Keep the footer readable at
        # high display scaling even when the inspector needs to scroll.
        outer.rowconfigure(2, weight=1)
        top = ttk.Frame(outer)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(top, text="Bookmark", style="Muted.TLabel").pack(side="left", padx=(0, 5))
        self.bookmark_picker = ttk.Combobox(top, state="readonly", width=29)
        self.bookmark_picker.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.bookmark_picker.bind("<<ComboboxSelected>>", self._select_bookmark)
        ttk.Label(top, text="Start date", style="Muted.TLabel").pack(side="left", padx=(0, 5))
        self.date = tk.StringVar(master=self)
        self.date_entry = ttk.Entry(top, textvariable=self.date, width=14)
        self.date_entry.pack(side="left")
        self.date_entry.bind("<Return>", lambda _: self._set_date())
        self.save_date = ttk.Button(top, text="Save date", style="Accent.TButton",
                                    command=self._set_date)
        self.save_date.pack(side="left", padx=(5, 8))
        ttk.Button(top, text="Timeline limits…", command=self._edit_timeline).pack(side="right")

        view = ttk.Frame(outer)
        view.grid(row=1, column=0, sticky="ew", pady=(0, 7))
        self.scene = tk.StringVar(master=self, value="countries")
        for label, value in (("Country selection", "countries"), ("Start date cards", "dates")):
            ttk.Radiobutton(view, text=label, variable=self.scene, value=value,
                            command=self._change_scene).pack(side="left", padx=(0, 14))
        self.tool = tk.StringVar(master=self, value="order")
        self.order_tool = ttk.Radiobutton(
            view, text="Place countries", variable=self.tool, value="order", command=self._draw)
        self.order_tool.pack(side="right", padx=(8, 0))
        ttk.Radiobutton(view, text="Arrange layout", variable=self.tool, value="layout",
                        command=self._draw).pack(side="right")

        middle = ttk.Frame(outer)
        middle.grid(row=2, column=0, sticky="nsew")
        middle.columnconfigure(0, weight=1)
        middle.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(middle, bg=self.palette.surface_alt, bd=0, highlightthickness=0,
                                width=590, height=350)
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.canvas.bind("<Configure>", self._queue_draw)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)

        inspector = ScrollableFrame(middle, bg=self.palette.surface, autohide=True,
                                    width=round(self.winfo_fpixels("2.65i")))
        inspector.grid(row=0, column=1, sticky="nsew")
        side = inspector.body
        side.configure(style="Card.TFrame", padding=9)
        side.columnconfigure(1, weight=1)
        ttk.Label(side, text="Layout", style="Heading.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.grid_picker = ttk.Combobox(side, state="readonly", width=23)
        self.grid_picker.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(5, 8))
        self.grid_picker.bind("<<ComboboxSelected>>", self._select_grid)
        self.numbers = {}
        for row, (key, label) in enumerate(_FIELDS, 2):
            self.numbers[key] = variable = tk.StringVar(master=self)
            ttk.Label(side, text=label, style="CardMuted.TLabel").grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(side, width=7, textvariable=variable)
            entry.grid(row=row, column=1, sticky="e", pady=2)
            entry.bind("<Return>", lambda _: self._save_layout())
            variable.trace_add("write", self._queue_draw)
        self.apply = ttk.Button(side, text="Save layout", command=self._save_layout)
        self.apply.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(7, 0))
        ttk.Button(side, text="Reset draft", command=self._fill_layout).grid(
            row=10, column=0, columnspan=2, sticky="ew", pady=(4, 6))
        ttk.Separator(side).grid(row=11, column=0, columnspan=2, sticky="ew", pady=6)
        self.selection = ttk.Label(side, style="Card.TLabel", wraplength=194, justify="left")
        self.selection.grid(row=12, column=0, columnspan=2, sticky="w")
        self.make_default = ttk.Button(side, text="Set as default country", command=self._set_default)
        self.make_default.grid(row=13, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        countries = ttk.Frame(side, style="Card.TFrame")
        countries.grid(row=14, column=0, columnspan=2, sticky="ew", pady=(7, 0))
        self.country_picker = ttk.Combobox(countries, state="readonly", width=21)
        self.country_picker.pack(fill="x")
        self.country_picker.bind("<<ComboboxSelected>>", self._pick_country)
        self.order_arrows = []
        for label, offset in (("Move earlier", -1), ("Move later", 1)):
            button = ttk.Button(countries, text=label, padding=(4, 3),
                                command=lambda delta=offset: self._move_country(delta))
            button.pack(side="left", fill="x", expand=True, pady=(4, 0))
            self.order_arrows.append(button)
        ttk.Label(side, text="Drop cards in either grid. In Arrange layout, drag the grid or its "
                            "square handle. Columns / rows use 0 for automatic.",
                  style="CardMuted.TLabel", wraplength=194, justify="left").grid(
            row=15, column=0, columnspan=2, sticky="nw", pady=(8, 0))

        bottom = ttk.Frame(outer)
        bottom.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self.close_button = ttk.Button(bottom, text="Close", width=0, command=self.destroy)
        self.close_button.pack(side="right")
        self.edit_countries = ttk.Button(bottom, text="Edit featured countries…",
                                         command=self._edit_countries)
        self.edit_countries.pack(side="left")
        self.art = ttk.Button(bottom, text="Backgrounds & artwork…", command=self._edit_art)
        self.art.pack(side="left", padx=(6, 0))
        self.status = ttk.Label(outer, style="Muted.TLabel", wraplength=820)
        self.status.grid(row=4, column=0, sticky="ew", pady=(5, 0))

    def _reload(self, preferred_file=None, *, keep_layout=False, keep_date=False):
        draft = {k: v.get() for k, v in self.numbers.items()} if keep_layout else None
        date_draft = self.date.get()
        address = self._bookmark.address if self._bookmark else None
        self.bookmarks = self.service.bookmarks()
        self.layout = self.service.layout()
        self.bookmark_picker.configure(values=[
            f"{b.date or '—'}  ·  {self._bookmark_name(b)}" for b in self.bookmarks])
        if self.bookmarks:
            index = next((i for i, b in enumerate(self.bookmarks) if b.address == address), None)
            if index is None and preferred_file:
                index = next((i for i, b in enumerate(self.bookmarks)
                              if b.file.relative == preferred_file), None)
            if index is None:
                index = next((i for i, b in enumerate(self.bookmarks) if b.is_default), 0)
            self.bookmark_picker.current(index)
            self._select_bookmark()
            if keep_date and self._bookmark.address == address:
                self.date.set(date_draft)
        else:
            self._bookmark = None
            self.date.set("")
            self._refresh_country_picker()
            self._message("No bookmarks found. Create one in Bookmarks or check the game path.")
        for widget in (self.date_entry, self.save_date):
            widget.configure(state="normal" if self.bookmarks else "disabled")
        self.art.configure(state="normal" if self.bookmarks or self.layout.source else "disabled")
        self._set_grids()
        if draft:
            for key, value in draft.items():
                self.numbers[key].set(value)
        if not self.layout.source and self.bookmarks:
            self._message("Game setup GUI missing or unreadable. You can still edit the bookmark roster and date.")
        elif self.bookmarks and not self.status.cget("text"):
            self._message("Layout preview: DLC conditions, leader selection and overflow are handled by HOI4.")

    def _bookmark_name(self, bookmark):
        return (self.editor.loc_get(bookmark.name, "english") if bookmark.name else "") or (
            bookmark.name or bookmark.file.path.stem)

    def _select_bookmark(self, _event=None):
        index = self.bookmark_picker.current()
        if index < 0:
            return
        bookmark = self.bookmarks[index]
        if not self._bookmark or self._bookmark.address != bookmark.address:
            self._selected_tag = bookmark.default_country
        self._bookmark = bookmark
        tags = {entry.tag for entry in bookmark.countries}
        if self._selected_tag not in tags:
            self._selected_tag = bookmark.default_country if bookmark.default_country in tags else ""
        self.date.set(bookmark.date)
        self._refresh_country_picker()
        self._queue_draw()

    def _set_grids(self):
        self._keys = ["dates"] if self.scene.get() == "dates" else ["major", "medium", "mini"]
        if self._key not in self._keys:
            self._key = self._keys[0]
        self.grid_picker.configure(values=[GRID_SPECS[k].label for k in self._keys])
        self.grid_picker.current(self._keys.index(self._key))
        self._fill_layout()

    def _change_scene(self):
        dates = self.scene.get() == "dates"
        self.order_tool.configure(state="disabled" if dates else "normal")
        self._drag = None
        if dates:
            self.tool.set("layout")
        self._refresh_country_picker()
        self._set_grids()

    def _select_grid(self, _event=None):
        index = self.grid_picker.current()
        if index >= 0:
            self._key = self._keys[index]
            self.tool.set("layout")
            self._fill_layout()

    def _fill_layout(self):
        grid = self.layout.grids[self._key]
        for key, _ in _FIELDS:
            self.numbers[key].set("100" if key == "scale" else str(getattr(grid, key)))
        self.apply.configure(state="normal" if grid.editable else "disabled")
        self._queue_draw()

    def _form(self):
        result = {}
        for key, _ in _FIELDS:
            raw = self.numbers[key].get().strip()
            try:
                result[key] = float(raw) / 100 if key == "scale" else int(raw)
            except ValueError as exc:
                raise ValueError("Enter numbers in the layout fields.") from exc
        if not 0.25 <= result["scale"] <= 4:
            raise ValueError("Card scale must be between 25% and 400%.")
        return result

    def _preview_grid(self, key):
        grid = self.layout.grids[key]
        if self.tool.get() != "layout" or key != self._key:
            return grid
        try:
            values = self._form()
            if not (0.25 <= values["scale"] <= 4 and
                    -8192 <= values["x"] <= 8192 and -8192 <= values["y"] <= 8192 and
                    1 <= values["step_x"] <= 4096 and 0 <= values["step_y"] <= 4096 and
                    0 <= values["columns"] <= 100 and 0 <= values["rows"] <= 100):
                return grid
        except ValueError:
            return grid
        scale = values.pop("scale")
        return replace(grid, **values, width=round(grid.width * scale),
                       height=round(grid.height * scale))

    def _message(self, text, *, error=False):
        self.status.configure(text=text, foreground=self.palette.danger if error
                              else self.palette.text_muted)

    def _record(self, path, text):
        if path is not None:
            self.editor.services.record_change(text)
        self._message(text if path else "Nothing to save.")

    def _set_date(self):
        if self._bookmark is None:
            return
        try:
            path = self.service.set_date(self._bookmark, self.date.get())
            self._reload(keep_layout=True)
            self._record(path, "Bookmark start date saved")
            limits = self.service.timeline()
            start = date_parts(limits["NGame.START_DATE"])
            end = date_parts(limits["NGame.END_DATE"])
            if self._bookmark is not None and not start <= date_parts(self._bookmark.date) < end:
                self._message("Bookmark saved outside the engine timeline. Update Timeline limits before playing.",
                              error=True)
            elif path and date_parts(self.service.earliest_date()) != start:
                self._message("Bookmark saved. The earliest bookmark differs from Engine start; "
                              "review Timeline limits.")
        except Exception as exc:
            self._message(str(exc), error=True)

    def _set_default(self):
        if self._bookmark is None or not self._selected_tag:
            return
        try:
            path = self.service.set_default_country(self._bookmark, self._selected_tag)
            self._reload(keep_layout=True, keep_date=True)
            self._record(path, "Default country saved")
        except Exception as exc:
            self._message(str(exc), error=True)

    def _save_layout(self):
        try:
            path = self.service.set_layout(self._key, **self._form())
            self.layout = self.service.layout()
            self._fill_layout()
            self._record(path, "Startup layout saved")
        except Exception as exc:
            self._message(str(exc), error=True)

    def _edit_timeline(self):
        TimelineDialog(self, self.service, self._record)

    def _edit_countries(self):
        if self._bookmark is not None and self.scene.get() == "countries":
            FeaturedCountriesDialog(self)

    def _edit_art(self):
        if self.layout.source or self._bookmark is not None:
            StartupArtDialog(self)

    def _after_roster_save(self, path):
        self._record(path, "Featured countries saved")
        self._reload(keep_layout=True, keep_date=True)

    def _after_art_save(self, path, key):
        self._record(path, "Bookmark illustration saved" if key == "picture" else "Startup background saved")
        self._reload(keep_layout=True, keep_date=True)

    def _refresh_country_picker(self):
        self._country_options = [c for c in self._bookmark.countries if c.tag != "---"] if (
            self._bookmark is not None and self.scene.get() == "countries") else []
        self.country_picker.configure(
            values=[f"{c.tag} · {self._country_name(c.tag)} · {'Minor' if c.minor else 'Major'}"
                    for c in self._country_options],
            state="readonly" if self._country_options else "disabled")
        self.edit_countries.configure(state="normal" if self._bookmark is not None
                                      and self.scene.get() == "countries" else "disabled")
        index = next((i for i, c in enumerate(self._country_options) if c.tag == self._selected_tag), None)
        if index is None:
            self.country_picker.set("")
        else:
            self.country_picker.current(index)

    def _pick_country(self, _event=None):
        index = self.country_picker.current()
        if index >= 0:
            self._selected_tag = self._country_options[index].tag
            self._queue_draw()

    def _move_country(self, step):
        if not self._bookmark:
            return
        group, pos = self._order_position()
        if pos is not None and 0 <= pos + step < len(group):
            self._commit_order(self._selected_tag, group[pos + step], after=step > 0)

    def _order_position(self):
        selected = next((c for c in self._country_options if c.tag == self._selected_tag), None)
        if selected is None:
            return [], None
        group = [c.tag for c in self._country_options if c.minor == selected.minor]
        return group, group.index(selected.tag)

    def _commit_order(self, tag, target, *, after=False):
        try:
            path = self.service.reorder(self._bookmark, tag, target, after=after)
            self._record(path, "Country order saved")
            self._reload(keep_layout=True, keep_date=True)
        except Exception as exc:
            self._message(str(exc), error=True)

    def _queue_draw(self, *_):
        if self._draw_job is None:
            self._draw_job = self.after_idle(self._run_draw)

    def _run_draw(self):
        self._draw_job = None
        self._draw()

    def _art_ready(self):
        self._art_job = None
        if self._sprites_ready.is_set():
            self._queue_draw()
        else:
            self._art_job = self.after(100, self._art_ready)

    def _set_portraits(self, data):
        self._portrait_ids, self._portrait_countries = data
        self._queue_draw()

    def _draw(self):
        if not hasattr(self, "layout"):
            return
        self.canvas.delete("all")
        self._photos = []
        self._hits.clear()
        self._areas.clear()
        self._handle = None
        dates = self.scene.get() == "dates"
        w, h = self.layout.scenario_size if dates else self.layout.country_size
        cw, ch = max(32, self.canvas.winfo_width()), max(32, self.canvas.winfo_height())
        self._factor = factor = min((cw - 20) / w, (ch - 20) / h)
        self._origin = ((cw - w * factor) / 2, (ch - h * factor) / 2)
        window = Rect(0, 0, w, h)
        self.canvas.create_rectangle(*self._box(window), fill=self.palette.surface,
                                     outline=self.palette.border)
        bg = self.layout.scenario_background if dates else self.layout.country_background
        self._sprite(bg, window, fill=True)
        self._text(w / 2, 18, "Select a start date" if dates else "Select your country", size=17)
        if dates:
            self._draw_cards("dates", self.bookmarks)
        elif self._bookmark:
            major = [c for c in self._bookmark.countries if not c.minor and c.tag != "---"]
            minor = [c for c in self._bookmark.countries if c.minor or c.tag == "---"]
            minor_key = "mini" if sum(c.tag != "---" for c in minor) > 8 else "medium"
            if self.tool.get() == "layout" and self._key in ("mini", "medium"):
                minor_key = self._key
            self._draw_cards("major", major)
            self._draw_cards(minor_key, minor)
            if self._drag and self._drag[0] == "order":
                for key, cards in (("major", major), (minor_key, minor)):
                    if not cards:
                        area = self._areas[key]
                        self.canvas.create_rectangle(*self._box(area), outline=self.palette.accent,
                                                     dash=(5, 4))
                        self._text(area.x + area.w / 2, area.y + area.h / 2,
                                   "Drop as major" if key == "major" else "Drop as minor")
            if self._selected_tag:
                name = self._country_name(self._selected_tag)
                self._text(w / 2, h - 45, f"{name}  ·  {self._selected_tag}", size=13)
        if self.tool.get() == "layout":
            area = self._areas.get(self._key)
            if area is not None:
                self.canvas.create_rectangle(*self._box(area), outline=self.palette.accent,
                                             dash=(5, 4), width=2)
                grid = self._preview_grid(self._key)
                first = grid.slots(1)[0]
                rx, ry = self._point(first[0] + grid.width, first[1] + grid.height)
                self._handle = Rect(rx - 6, ry - 6, 12, 12)
                self.canvas.create_rectangle(rx - 5, ry - 5, rx + 5, ry + 5,
                                             fill=self.palette.accent, outline=self.palette.text)
        self._refresh_selection()

    def _draw_cards(self, key, cards):
        grid = self._preview_grid(key)
        positions = grid.slots(len(cards) or 1)
        extents = [Rect(x, y, grid.width, grid.height) for x, y in positions]
        lo_x, lo_y = min(r.x for r in extents), min(r.y for r in extents)
        hi_x, hi_y = max(r.x2 for r in extents), max(r.y2 for r in extents)
        self._areas[key] = Rect(lo_x, lo_y, hi_x - lo_x, hi_y - lo_y)
        if len(cards) > len(extents):
            self._text(lo_x, max(19, lo_y - 10), f"+{len(cards) - len(extents)} beyond visible slots",
                       size=13, anchor="w")
        for item, rect in zip(cards, extents):
            if key == "dates":
                selected = self._bookmark is not None and item.address == self._bookmark.address
            else:
                selected = self._selected_tag == item.tag
            if not self._sprite(grid.sprite, rect, fill=True):
                self.canvas.create_rectangle(*self._box(rect), fill=self.palette.surface_alt,
                                             outline=self.palette.border)
            if key == "dates":
                self._sprite(item.picture, self._inset(rect, .12, .13, .76, .50))
                self._text(rect.x + rect.w / 2, rect.y + rect.h * .73, item.date or "—",
                           size=14, max_width=rect.w * .9)
            else:
                flag = self._flag(item)
                if key == "major":
                    self._portrait(item, self._inset(rect, .12, .09, .76, .58))
                    self._image(flag, 1, self._inset(rect, .20, .69, .60, .20))
                    self._text(rect.x + rect.w / 2, rect.y + rect.h * .92, item.tag,
                               size=13, max_width=rect.w)
                else:
                    self._image(flag, 1, self._inset(rect, .14, .14, .70, .66))
                    if flag is None:
                        self._text(rect.x + rect.w / 2, rect.y + rect.h / 2,
                                   "Other" if item.tag == "---" else item.tag, size=13)
            if selected:
                self.canvas.create_rectangle(*self._box(rect), outline=self.palette.accent, width=2)
            self._hits.append((key, rect, item))

    @staticmethod
    def _inset(rect, x, y, w, h):
        return Rect(rect.x + rect.w * x, rect.y + rect.h * y, rect.w * w, rect.h * h)

    def _flag(self, entry):
        if entry.tag == "---":
            return None
        key = (entry.tag, entry.ideology)
        if key not in self._flags:
            self._flags[key] = (self.countries.flag_path(entry.tag, entry.ideology)
                                or self.countries.flag_path(entry.tag))
        return self._flags[key]

    def _portrait(self, entry, rect):
        sprite = entry.portrait_override
        if sprite:
            sprite = self._portrait_ids.get(sprite, sprite)
        else:
            sprite = (self._portrait_countries.get((entry.tag, entry.ideology.casefold()))
                      or self._portrait_countries.get((entry.tag, "")))
        if sprite and sprite.lower().startswith(("gfx/", "gfx\\")):
            relative = Path(sprite.replace("\\", "/"))
            if not relative.anchor and ".." not in relative.parts:
                if relative not in self._portrait_paths:
                    roots = self.context.search_roots(relative.as_posix()) + self.context.dlc_paths()
                    self._portrait_paths[relative] = next((root / relative for root in roots
                                                           if (root / relative).is_file()), None)
                if self._image(self._portrait_paths[relative], 1, rect):
                    return
        elif self._sprite(sprite, rect):
            return
        self._sprite("GFX_leader_unknown", rect)

    def _point(self, x, y):
        return self._origin[0] + x * self._factor, self._origin[1] + y * self._factor

    def _box(self, rect):
        return (*self._point(rect.x, rect.y), *self._point(rect.x2, rect.y2))

    def _text(self, x, y, text, *, size=12, max_width=0, anchor="center"):
        self.canvas.create_text(*self._point(x, y), text=text, fill=self.palette.text,
                                font=("Segoe UI Semibold", -max(7, round(size * self._factor))),
                                width=round(max_width * self._factor), anchor=anchor)

    def _sprite(self, name, rect, **options):
        if not name or not self._sprites_ready.is_set():
            return False
        resolver = self.context.sprites
        asset = resolver.asset(name)
        return self._image(resolver.resolve(name), asset.frames if asset else 1, rect, **options)

    def _image(self, path, frames, rect, *, fill=False):
        if path is None:
            return False
        bounds = max(1, round(rect.w * self._factor)), max(1, round(rect.h * self._factor))
        if max(bounds) > 2500:
            return False
        key = (path, frames, bounds, fill)
        if key not in self._cache:
            try:
                image = load_frame(path, frames, None if fill else bounds)
                if fill and image.size != bounds:
                    image = image.resize(bounds, Image.Resampling.LANCZOS)
                self._cache[key] = ImageTk.PhotoImage(image, master=self)
            except Exception:
                self._cache[key] = None
            if len(self._cache) > 100:
                self._cache.popitem(last=False)
        photo = self._cache.get(key)
        if photo is None:
            return False
        self._cache.move_to_end(key)
        self._photos.append(photo)
        self.canvas.create_image(*self._point(rect.x + rect.w / 2, rect.y + rect.h / 2), image=photo)
        return True

    def _logical(self, x, y):
        return (x - self._origin[0]) / self._factor, (y - self._origin[1]) / self._factor

    def _hit(self, x, y):
        x, y = self._logical(x, y)
        return next(((key, rect, item) for key, rect, item in reversed(self._hits)
                     if rect.contains(x, y)), None)

    def _refresh_selection(self):
        selected = next((c for c in self._country_options if c.tag == self._selected_tag), None)
        can_default = selected is not None
        self.make_default.configure(state="normal" if can_default else "disabled")
        if can_default:
            tag = self._selected_tag
            text = f"{self._country_name(tag)} ({tag}) · {'Minor' if selected.minor else 'Major'}"
            if tag == self._bookmark.default_country:
                text += " · Default"
        elif self._selected_tag == "---" and self.scene.get() != "dates":
            text = "Other countries"
        elif self.scene.get() == "dates":
            text = "Click a start date card to select its bookmark."
        else:
            text = "Select a country card."
        self.selection.configure(text=text)
        group, pos = self._order_position()
        self.order_arrows[0].configure(state="normal" if pos is not None and pos > 0 else "disabled")
        self.order_arrows[1].configure(
            state="normal" if pos is not None and pos + 1 < len(group) else "disabled")

    def _country_name(self, tag):
        return "Other countries" if tag == "---" else self.names.get(tag, tag)

    def _press(self, event):
        if not hasattr(self, "_origin"):
            return
        hit = self._hit(event.x, event.y)
        if self.tool.get() == "order":
            if hit:
                key, _, item = hit
                self._selected_tag = item.tag
                self._refresh_country_picker()
                if item.tag != "---":
                    self._drag = ("order", key, item.tag, event.x, event.y)
                self._draw()
            return
        if self._handle and self._handle.contains(event.x, event.y):
            if self.layout.grids[self._key].editable:
                self._start_drag("scale", event.x)
            return
        x, y = self._logical(event.x, event.y)
        key = hit[0] if hit else next((k for k, area in self._areas.items() if area.contains(x, y)), None)
        if key is not None:
            if key != self._key:
                self._key = key
                self.grid_picker.current(self._keys.index(key))
                self._fill_layout()
            if self.layout.grids[key].editable:
                self._start_drag("move", x, y)
        if hit and hit[0] != "dates":
            self._selected_tag = hit[2].tag
            self._refresh_country_picker()
            self._queue_draw()

    def _start_drag(self, kind, *position):
        try:
            self._drag = (kind, *position, self._form())
        except ValueError as exc:
            self._message(str(exc), error=True)

    def _motion(self, event):
        if self._drag is None:
            return
        tool, *data = self._drag
        if tool == "move":
            x0, y0, form = data
            x, y = self._logical(event.x, event.y)
            self.numbers["x"].set(str(max(-8192, min(8192, round(form["x"] + x - x0)))))
            self.numbers["y"].set(str(max(-8192, min(8192, round(form["y"] + y - y0)))))
        elif tool == "scale":
            start, form = data
            width = self.layout.grids[self._key].width
            factor = max(.25, min(4, form["scale"] + (event.x - start) / (self._factor * width)))
            ratio = factor / form["scale"]
            self.numbers["scale"].set(str(round(factor * 100)))
            self.numbers["step_x"].set(str(max(1, min(4096, round(form["step_x"] * ratio)))))
            self.numbers["step_y"].set(str(max(0, min(4096, round(form["step_y"] * ratio)))))
        else:
            self.canvas.delete("drop_target")
            drop = self._country_drop(event.x, event.y)
            if drop:
                self.canvas.create_rectangle(*self._box(drop[1]), outline=self.palette.accent_hover,
                                             dash=(4, 3), width=2, tags="drop_target")

    def _country_drop(self, x, y):
        hit = self._hit(x, y)
        if hit and hit[0] != "dates":
            key, rect, item = hit
            return key, rect, None if item.tag == "---" else item.tag
        x, y = self._logical(x, y)
        return next(((key, area, None) for key, area in self._areas.items()
                     if key != "dates" and area.contains(x, y)), None)

    def _drop_after(self, key, rect, x, y):
        x, y = self._logical(x, y)
        direction = self.layout.grids[key].format.upper()
        if direction in ("DOWN", "LOWER_LEFT", "LOWER_RIGHT"):
            return y >= rect.y + rect.h / 2
        return (x >= rect.x + rect.w / 2) != (direction in ("RIGHT", "UPPER_RIGHT"))

    def _release(self, event):
        drag, self._drag = self._drag, None
        if not hasattr(self, "_origin"):
            return
        hit = self._hit(event.x, event.y)
        if drag and drag[0] == "order":
            drop = self._country_drop(event.x, event.y)
            self._draw()
            _, origin, tag, x, y = drag
            if drop and abs(event.x - x) + abs(event.y - y) > 5:
                key, rect, target = drop
                after = self._drop_after(key, rect, event.x, event.y)
                try:
                    path = self.service.move_country(self._bookmark, tag, minor=key != "major",
                                                     target=target, after=after)
                    self._record(path, "Country card moved" if origin == key else "Country card type changed")
                    self._reload(keep_layout=True, keep_date=True)
                except Exception as exc:
                    self._message(str(exc), error=True)
        elif drag and drag[0] in ("scale", "move") and self._form_changed(drag[-1]):
            self._message("Layout draft updated. Click Save layout to apply it.")
        elif hit and hit[0] == "dates":
            self.bookmark_picker.current(self.bookmarks.index(hit[2]))
            self._select_bookmark()

    def _form_changed(self, before):
        try:
            return before != self._form()
        except ValueError:
            return True

    def destroy(self):
        for job in (self._draw_job, self._art_job):
            if job is not None:
                self.after_cancel(job)
        super().destroy()
        if self._on_close is not None and self.master.winfo_exists():
            self._on_close()


class TimelineDialog(StartupChildDialog):
    def __init__(self, master, service, on_save):
        super().__init__(master, "Timeline limits", (465, 250))
        self._service, self._on_save = service, on_save
        box = ttk.Frame(self, padding=14)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="These defines apply to all bookmarks. Use YYYY.MM.DD.HH.",
                  style="Muted.TLabel", wraplength=420).grid(row=0, column=0, columnspan=2, sticky="w")
        values = service.timeline()
        self._vars = {}
        for row, (key, (label, _)) in enumerate(TIMELINE_FIELDS.items(), 1):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=4)
            self._vars[key] = variable = tk.StringVar(master=self, value=values[key])
            ttk.Entry(box, textvariable=variable).grid(row=row, column=1, sticky="ew", padx=(12, 0))
        box.columnconfigure(1, weight=1)
        self._error = ttk.Label(box, style="Muted.TLabel", foreground=self.palette.danger,
                                wraplength=408)
        self._error.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Button(box, text="Use earliest bookmark", command=self._use_earliest).grid(
            row=5, column=0, sticky="w")
        self.buttons_row(box).grid(row=5, column=1, sticky="ew")

    def _use_earliest(self):
        earliest = self._service.earliest_date()
        if earliest:
            self._vars["NGame.START_DATE"].set(earliest)
            self._vars["NDiplomacy.TENSION_TIME_SCALE_START_DATE"].set(earliest)

    def _submit(self):
        try:
            path = self._service.save_timeline({key: var.get() for key, var in self._vars.items()})
        except Exception as exc:
            self._error.configure(text=str(exc))
            return
        self.destroy()
        self._on_save(path, "Timeline limits saved")
