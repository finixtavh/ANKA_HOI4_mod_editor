"""Workspace launcher with named mod playsets and direct country starts."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from ...editors.common import BaseDialog
from ...services.playtest_service import launch_countries, resolve_playset


class PlaytestLauncher(BaseDialog):
    def __init__(self, workspace, country: str | None = None):
        installed = workspace.app.repo.list_mods()
        super().__init__(workspace, workspace.app, "Playtest Launcher",
                         (min(980, workspace.winfo_screenwidth() - 64),
                          min(640, workspace.winfo_screenheight() - 84)))
        self.minsize(755, 495)
        self.workspace = workspace
        self.service = workspace.app.playtest
        self.settings = workspace.app.settings.current
        self.mod = workspace.mod
        self._installed = installed
        self._mods = {mod.id: mod for mod in self._installed}
        self._mods[self.mod.id] = self.mod
        self._extras = []
        self._playsets = {}
        self._last_country_order = None
        self._countries = {}
        self._build(country)
        self._refresh_order()
        self._load_playsets()

    def _build(self, country):
        body = ttk.Frame(self, padding=13)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        ttk.Label(body, text=f"Testing: {self.mod.name}", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 8))

        presets = ttk.Frame(body)
        presets.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(presets, text="Playset").pack(side="left")
        self._pack = ttk.Combobox(presets, state="readonly", width=22)
        self._pack.pack(side="left", fill="x", expand=True, padx=6)
        self._pack.bind("<<ComboboxSelected>>", self._select_playset)
        ttk.Button(presets, text="Save playset…", command=self._save_playset).pack(side="left")
        self._delete = ttk.Button(presets, text="Delete playset", command=self._delete_playset)
        self._delete.pack(side="left", padx=(5, 0))

        lists = ttk.Frame(body)
        lists.grid(row=2, column=0, sticky="nsew")
        for col in (0, 1):
            lists.columnconfigure(col, weight=1, uniform="playset")
        lists.rowconfigure(0, weight=1)
        available, selected = ttk.Frame(lists), ttk.Frame(lists)
        available.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        selected.grid(row=0, column=1, sticky="nsew")
        ttk.Label(available, text="Installed mods", style="Section.TLabel").pack(anchor="w")
        self._search = tk.StringVar(master=self)
        ttk.Entry(available, textvariable=self._search).pack(fill="x", pady=(4, 0))
        self._available = self._tree(available, "Source")
        self._available.bind("<Double-1>", lambda _: self._add())
        ttk.Button(available, text="Add to playset", command=self._add).pack(fill="x")
        ttk.Label(selected, text="Load order (first → last)", style="Section.TLabel").pack(anchor="w")
        self._enabled = self._tree(selected, "Role")
        actions = ttk.Frame(selected)
        actions.pack(fill="x")
        for label, command in (("Earlier", lambda: self._move(-1)), ("Later", lambda: self._move(1)),
                               ("Remove", self._remove)):
            ttk.Button(actions, text=label, width=0, command=command).pack(
                side="left", fill="x", expand=True, padx=(0, 3))
        self._search.trace_add("write", lambda *_: self._refresh_available())

        choices = ttk.Frame(body)
        choices.grid(row=3, column=0, sticky="ew", pady=(9, 0))
        choices.columnconfigure(2, weight=1)
        self._mode = tk.StringVar(master=self, value="country" if country else "menu")
        ttk.Radiobutton(choices, text="Main menu", variable=self._mode, value="menu",
                        command=self._change_mode).grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Radiobutton(choices, text="Start as country:", variable=self._mode, value="country",
                        command=self._change_mode).grid(row=0, column=1, sticky="w", padx=(0, 6))
        self._country = tk.StringVar(master=self, value=country or "")
        self._country_box = ttk.Combobox(choices, textvariable=self._country, width=16)
        self._country_box.grid(row=0, column=2, sticky="ew")
        self._country_box.bind("<KeyRelease>", self._filter_countries)
        self._debug = tk.BooleanVar(master=self)
        ttk.Checkbutton(choices, text="Debug mode", variable=self._debug).grid(
            row=1, column=0, sticky="w", pady=(5, 0))
        self._help = ttk.Label(choices, style="Muted.TLabel", wraplength=650)
        self._help.grid(row=1, column=1, columnspan=2, sticky="w", padx=(0, 3), pady=(5, 0))
        self._change_mode()

        self._status = ttk.Label(body, style="Muted.TLabel", wraplength=700, justify="left")
        self._status.grid(row=4, column=0, sticky="ew", pady=(7, 5))
        bottom = ttk.Frame(body)
        bottom.grid(row=5, column=0, sticky="ew")
        ttk.Button(bottom, text="Close", width=0, command=self.destroy).pack(side="right", padx=(5, 0))
        ttk.Button(bottom, text="Save & launch", style="Accent.TButton",
                   command=self._launch).pack(side="right")
        self._folder = ttk.Button(bottom, text="Open test folder", width=0, command=self._open_folder)
        self._folder.pack(side="left")
        self._update_launch_state()

    @staticmethod
    def _tree(parent, heading):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True, pady=5)
        tree = ttk.Treeview(box, columns=("role",), show="tree headings",
                            height=5, selectmode="extended")
        tree.heading("#0", text="Mod", anchor="w")
        tree.heading("role", text=heading, anchor="w")
        tree.column("#0", width=219, minwidth=86)
        tree.column("role", width=90, minwidth=67, stretch=False)
        scroll = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def _message(self, text, error=False):
        self._status.configure(text=text, foreground=self.palette.danger if error
                               else self.palette.text_muted)

    def _load_playsets(self, desired=None):
        try:
            self._playsets = self.service.playsets()
        except (OSError, ValueError) as exc:
            self._message(str(exc), error=True)
        names = sorted(self._playsets, key=str.casefold)
        self._pack_names = [None, *names]
        self._pack.configure(values=["Custom selection", *names])
        self._pack.current(self._pack_names.index(desired) if desired in names else 0)
        self._delete.configure(state="normal" if self._pack.current() > 0 else "disabled")

    def _select_playset(self, _event=None):
        name = self._pack_names[self._pack.current()]
        self._delete.configure(state="normal" if name else "disabled")
        self._extras = [key for key in dict.fromkeys(self._playsets.get(name, ())) if key != self.mod.id]
        self._refresh_order()

    def _save_playset(self):
        initial = self._pack_names[self._pack.current()] or ""
        name = simpledialog.askstring("Save playset", "Playset name:", initialvalue=initial, parent=self)
        self.grab_set()
        if not name:
            return
        name = name.strip()
        try:
            if any(key.casefold() == name.casefold() for key in self._playsets):
                if not messagebox.askyesno("Replace playset", f'Replace "{name}"?', parent=self):
                    return
                self.service.save_playset(name, self._extras, replace=True)
            else:
                self.service.save_playset(name, self._extras)
            self._load_playsets(name)
            self._message(f'Playset saved: {name}')
        except (ValueError, OSError) as exc:
            self._message(str(exc), error=True)

    def _delete_playset(self):
        name = self._pack_names[self._pack.current()]
        if not name or not messagebox.askyesno("Delete playset", f'Delete "{name}"? No mods are removed.',
                                               parent=self):
            return
        try:
            self.service.delete_playset(name)
            self._load_playsets()
            self._message(f'Playset deleted: {name}')
        except (ValueError, OSError) as exc:
            self._message(str(exc), error=True)

    def _add(self):
        picked = set(self._available.selection())
        self._extras.extend(key for key in self._available.get_children() if key in picked)
        if picked:
            self._edited(picked)

    def _remove(self):
        picked = set(self._enabled.selection()) & set(self._extras)
        if picked:
            self._extras = [key for key in self._extras if key not in picked]
            self._edited()

    def _move(self, step):
        picked = set(self._enabled.selection()) & set(self._extras)
        if not picked:
            return
        indexes = range(1, len(self._extras)) if step < 0 else range(len(self._extras) - 2, -1, -1)
        for i in indexes:
            if self._extras[i] in picked and self._extras[i + step] not in picked:
                self._extras[i], self._extras[i + step] = self._extras[i + step], self._extras[i]
        self._edited(picked)

    def _edited(self, selection=()):
        self._pack.current(0)
        self._delete.configure(state="disabled")
        self._refresh_order(selection)

    def _refresh_available(self):
        words = self._search.get().casefold().split()
        unavailable = {*self._extras, self.mod.id}
        self._available.delete(*self._available.get_children())
        for mod in sorted(self._installed, key=lambda entry: (entry.name.casefold(), entry.id)):
            term = f"{mod.name} {mod.id}".casefold()
            if mod.id not in unavailable and all(word in term for word in words):
                self._available.insert("", "end", iid=mod.id, text=mod.name,
                                       values=("Local" if mod.is_local else "Workshop",))

    def _refresh_order(self, selected=()):
        try:
            ordered = resolve_playset(self.mod, self._extras, self._installed)
            keys = [mod.id for mod in ordered]
            self._message("The workspace mod is always included. Required dependencies are loaded first.")
        except ValueError as exc:
            ordered = []
            keys = [*self._extras, self.mod.id]
            self._message(str(exc), error=True)
        self._enabled.delete(*self._enabled.get_children())
        for index, key in enumerate(keys, 1):
            mod = self._mods.get(key)
            role = ("Workspace" if key == self.mod.id else "Missing" if mod is None
                    else "Extra" if key in self._extras else "Required")
            self._enabled.insert("", "end", iid=key, text=f"{index}. {mod.name if mod else key}",
                                 values=(role,))
        picks = [key for key in keys if key in selected]
        if picks:
            self._enabled.selection_set(picks)
            self._enabled.see(picks[0])
        self._refresh_available()
        self._order = ordered
        if self._mode.get() == "country":
            self._update_countries()

    def _change_mode(self):
        direct = self._mode.get() == "country"
        self._country_box.configure(state="normal" if direct else "disabled")
        self._help.configure(text=("HOI4 uses its automatic start scenario. The country must exist at that start."
                                   if direct else "Choose the start date and country inside the game."))
        if direct and hasattr(self, "_order"):
            self._update_countries()

    def _update_countries(self):
        key = tuple(mod.id for mod in self._order)
        if key != self._last_country_order:
            game = Path(self.settings.game_path)
            try:
                self._countries = launch_countries(game, self._order)
            except (OSError, ValueError) as exc:
                self._message(str(exc), error=True)
                return
            self._last_country_order = key
            self._country_box.configure(values=self._country_labels())

    def _country_labels(self):
        return [f"{tag} · {name}" for tag, name in self._countries.items()]

    def _filter_countries(self, event):
        if event.keysym not in ("Up", "Down", "Return", "Escape"):
            query = self._country.get().strip().casefold()
            self._country_box.configure(values=[label for label in self._country_labels()
                                               if query in label.casefold()])

    def _update_launch_state(self):
        self._folder.configure(state="normal" if self.service.last_plan is not None else "disabled")

    def _open_folder(self):
        if self.service.last_plan is not None:
            self.workspace._open_folder(self.service.last_plan.user_dir)

    def _launch(self):
        try:
            if self.service.running:
                raise ValueError("A playtest launched from ANKA is still running.")
            if not self.settings.game_path:
                raise ValueError("Set the HOI4 installation folder in Settings first.")
            game = Path(self.settings.game_path)
            self.service.executable(game)
            self.workspace._save_for_playtest()
            ordered = resolve_playset(self.mod, self._extras, self.workspace.app.repo.list_mods())
            tag = ""
            if self._mode.get() == "country":
                tag = self._country.get().split(" · ", 1)[0].strip().upper()
                if not tag:
                    raise ValueError("Select or type a country tag.")
            local = Path(self.settings.local_mods_path) if self.settings.local_mods_path else None
            self.service.launch(game, ordered, country=tag, debug=self._debug.get(), local_mods=local)
        except (OSError, ValueError) as exc:
            self._message(str(exc), error=True)
        else:
            self._message(f"Started HOI4{' as ' + tag if tag else ''}. Test saves and logs use a separate folder.")
            self.workspace._set_status(f"Playtest started{' · ' + tag if tag else ''}")
        finally:
            self._update_launch_state()
