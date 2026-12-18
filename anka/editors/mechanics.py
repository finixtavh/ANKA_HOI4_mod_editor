"""Specialized script workspaces with templates, source layers and validation."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from lark.exceptions import UnexpectedInput

from ..core.pdx import Block, Scalar
from ..services._locutil import LocCatalog
from ..services.mechanics_service import MechanicsService
from ..ui.widgets.progressive_tree import ProgressiveTree, progressive
from ..ui.widgets.tree_menu import bind_tree_menu
from .base import EditorModule, EditorRegistry
from .common import ScriptEditorDialog, SinglePickDialog


class MechanicsEditor(EditorModule):
    hint = ""
    kinds = ("effect", "trigger", "modifier")

    def build(self, parent):
        self.root = ttk.Frame(parent)
        self.service = MechanicsService(self.context, self.id)
        self._loc = LocCatalog(self.context.mod.path, self.context.game_path,
                               vanilla_filter=self.id, default_pattern=f"{self.id}_l_{{lang}}.yml",
                               dep_roots=self.context.dependency_paths)
        self._ref = None
        self._baseline = ""
        panes = ttk.Panedwindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, style="Card.TFrame", padding=8)
        right = ttk.Frame(panes, style="Card.TFrame", padding=10)
        panes.add(left, weight=1)
        panes.add(right, weight=4)
        ttk.Label(left, text=self.service.folder, style="Heading.TLabel").pack(anchor="w")
        self.query = tk.StringVar(master=self.root)
        ttk.Entry(left, textvariable=self.query, width=22).pack(fill="x", pady=6)
        self.query.trace_add("write", lambda *_: self._list())
        self.vanilla = tk.BooleanVar(master=self.root)
        ttk.Checkbutton(left, text="Show base game", variable=self.vanilla,
                        command=self._list, style="Card.TCheckbutton").pack(anchor="w")
        self.tree = ProgressiveTree(left, columns=("source",), selectmode="browse")
        self.tree.heading("#0", text="File")
        self.tree.heading("source", text="Source")
        self.tree.column("#0", width=148, minwidth=70)
        self.tree.column("source", width=75, minwidth=55, stretch=False)
        self.tree.pack(fill="both", expand=True, pady=6)
        self.tree.bind("<<TreeviewSelect>>", self._select)
        self.tree.bind("<Delete>", self._delete_selected)
        self.tree.bind("<BackSpace>", self._delete_selected)
        bind_tree_menu(self.tree, self._row_menu)
        ttk.Button(left, text="New definition…", style="Accent.TButton",
                   command=self._new).pack(fill="x")
        self.info = ttk.Label(right, text=self.hint, style="CardMuted.TLabel",
                              wraplength=620, justify="left")
        self.info.pack(anchor="w", pady=(0, 6))
        bar = ttk.Frame(right, style="Card.TFrame")
        bar.pack(fill="x")
        self.filename = ttk.Label(bar, text="No file selected", style="Card.TLabel")
        self.filename.pack(side="left", fill="x", expand=True)
        self.save_btn = ttk.Button(bar, text="Save", command=self.on_leave)
        self.save_btn.pack(side="right")
        self.copy_btn = ttk.Button(bar, text="Copy into mod", command=self._copy)
        self.copy_btn.pack(side="right", padx=4)
        self.visual_btn = ttk.Button(bar, text="Visual editor", command=self._visual)
        self.visual_btn.pack(side="right", padx=4)
        editor = ttk.Frame(right, style="Card.TFrame")
        editor.pack(fill="both", expand=True, pady=6)
        self.text = tk.Text(editor, wrap="none", width=38, height=15, undo=True,
                            bd=0, padx=8, pady=6, font=("Consolas", 11),
                            bg=self.palette.surface_alt, fg=self.palette.text,
                            insertbackground=self.palette.text)
        editor.rowconfigure(0, weight=1)
        editor.columnconfigure(0, weight=1)
        scroll = ttk.Scrollbar(editor, command=self.text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(editor, orient="horizontal", command=self.text.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        self.text.configure(yscrollcommand=scroll.set, xscrollcommand=xscroll.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        self.status = ttk.Label(right, style="CardMuted.TLabel", wraplength=620, justify="left")
        self.status.pack(anchor="w", pady=4)
        controls = ttk.Frame(right, style="Card.TFrame")
        controls.pack(fill="x")
        ttk.Button(controls, text="Validate script", command=self._validate).pack(side="left")
        ttk.Button(controls, text="Refresh list", command=self._list).pack(side="left", padx=6)
        ttk.Button(controls, text="Revert draft", command=self._revert_draft).pack(side="right")
        self._buttons()
        self._list()
        return self.root

    def on_show(self):
        self._list()

    def _buttons(self):
        editable = self._ref is not None and self._ref.editable
        self.text.configure(state="normal" if editable else "disabled")
        for button in (self.save_btn, self.visual_btn):
            button.configure(state="normal" if editable else "disabled")
        self.copy_btn.configure(state="normal" if self._ref and not editable else "disabled")

    @progressive("tree")
    def _list(self):
        refs = self.service.files(self.vanilla.get())
        query = self.query.get().strip().casefold()
        self.tree.delete(*self.tree.get_children())
        self._refs = {}
        for i, ref in enumerate(refs):
            if query not in ref.path.name.casefold() and ref != self._ref:
                continue
            iid = str(i)
            self._refs[iid] = ref
            self.tree.insert("", "end", iid=iid, text=ref.path.name, values=(ref.source,))
            if self._ref == ref:
                self.tree.selection_set(iid)
        if not self._ref and self._refs:
            self.tree.selection_set(next(iter(self._refs)))

    def _select(self, _event=None):
        sel = self.tree.selection()
        ref = self._refs.get(sel[0]) if sel else None
        if ref and ref != self._ref:
            if self.on_leave():
                self._load(ref)
            else:
                for iid, old in self._refs.items():
                    if old == self._ref:
                        self.tree.selection_set(iid)
                        break

    def _row_menu(self, menu, row):
        ref = self._refs.get(row)
        if ref is None:
            menu.add_command(label="New definition…", command=self._new)
            return
        if not ref.editable:
            menu.add_command(label="Copy into mod", command=lambda: self._copy(ref))
            menu.add_command(label="Delete file…", state="disabled")
            return
        menu.add_command(label="Delete definition…", command=lambda: self._delete_definition(ref))
        menu.add_command(label="Delete file…", command=lambda: self._delete_file(ref), accelerator="Del")

    def _delete_selected(self, _event=None):
        selected = self.tree.selection()
        ref = self._refs.get(selected[0]) if selected else None
        if ref is not None:
            self._delete_file(ref)
        return "break"

    def _delete_file(self, ref):
        if not ref.editable:
            self._message("Only files in the current mod can be deleted.", True)
            return
        if not messagebox.askyesno("Delete file", f"Delete {ref.relative} and all definitions in it?",
                                   parent=self.root):
            return
        try:
            self.service.delete_file(ref)
        except (OSError, ValueError) as exc:
            self._message(str(exc), True)
            return
        if self._ref == ref:
            self._ref = None
            self._baseline = ""
            self._replace("")
            self.text.edit_reset()
            self.filename.configure(text="No file selected")
            self._buttons()
            self._validate()
        self.services.record_change(f"Deleted {ref.path.name}")
        self._list()
        self._message(f"Deleted {ref.path.name}.")

    def _delete_definition(self, ref):
        if not ref.editable or not self.on_leave():
            return
        try:
            text = ref.path.read_bytes().decode("utf-8")
            entries = self.service.definition_entries(text)
        except (OSError, ValueError, UnexpectedInput) as exc:
            self._message(f"Could not read definitions · {exc}", True)
            return
        if not entries:
            self._message("No definitions found in this file.")
            return

        def remove(index):
            entry = entries[int(index)]
            if not messagebox.askyesno("Delete definition", f"Delete {entry.name} from {ref.path.name}?",
                                       parent=self.root):
                return
            try:
                self.service.remove_definition(ref, text, entry)
            except (OSError, ValueError, UnexpectedInput) as exc:
                self._message(str(exc), True)
                return
            self.services.record_change(f"Deleted {entry.name}")
            self._load(ref)
            self._list()
            self._message(f"Deleted {entry.name}.")

        if len(entries) == 1:
            remove(0)
        else:
            options = []
            for index, entry in enumerate(entries):
                line = text.count("\n", 0, entry.start) + 1
                options.append((f"{entry.name} · line {line}", str(index)))
            SinglePickDialog(self.root, self, "Choose definition to delete", options, remove, current="0")

    def _load(self, ref):
        try:
            text = ref.path.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            self._message(str(exc), True)
            return
        self._ref = ref
        self.filename.configure(text=ref.path.name)
        self._baseline = text.replace("\r\n", "\n")
        self._replace(self._baseline)
        self.text.edit_reset()
        self._buttons()
        self._validate()

    def _replace(self, text):
        self.text.configure(state="normal")
        self.text.edit_separator()
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.edit_separator()

    def _message(self, text, error=False):
        self.status.configure(text=text,
                              foreground=self.palette.danger if error else self.palette.text_muted)

    def _validate(self):
        if not self._ref:
            return True
        try:
            warnings = self.service.validate(self.text.get("1.0", "end-1c"))
        except Exception as exc:
            self._message(f"Invalid script · {exc}", True)
            return False
        self._message("\n".join(warnings[:4]) if warnings else "Script syntax is valid.", bool(warnings))
        return True

    def on_leave(self):
        if not self._ref or not self._ref.editable:
            return True
        text = self.text.get("1.0", "end-1c")
        if text == self._baseline:
            return True
        if not self._validate():
            return False
        try:
            self.service.save(self._ref, text)
        except Exception as exc:
            self._message(f"Could not save · {exc}", True)
            return False
        self._baseline = text
        self.services.record_change(f"Saved {self._ref.path.name}")
        return True

    def _new(self):
        if not self.on_leave():
            return
        key = simpledialog.askstring(self.title, "New definition ID:", parent=self.root)
        if key is None:
            return
        try:
            ref = self.service.create(key.strip())
        except (OSError, ValueError) as exc:
            self._message(str(exc), True)
            return
        self.services.record_change(f"Created {key}")
        self._load(ref)
        self._list()

    def _copy(self, ref=None):
        source = ref or self._ref
        if source and not source.editable and self.on_leave():
            try:
                ref = self.service.copy(source)
            except (OSError, ValueError) as exc:
                self._message(str(exc), True)
                return
            self.services.record_change(f"Copied {ref.path.name}")
            self._load(ref)
            self._list()

    def _visual(self):
        if self._ref and self._ref.editable:
            ScriptEditorDialog(self.root, self, self._ref.path.name,
                               self.text.get("1.0", "end-1c"), self._accept_visual, self.kinds)

    def _accept_visual(self, text):
        self._replace(text + ("\n" if text else ""))
        self.on_leave()

    def _revert_draft(self):
        if self._ref and self._ref.editable:
            self._replace(self._baseline)
            self._validate()

    def loc_get(self, key, language):
        return self._loc.get(key, language) or ""

    def loc_set(self, key, language, text):
        self._loc.set(key, language, text)
        self.services.record_change(f"Updated localisation · {key}")


@EditorRegistry.register
class AutonomyEditor(MechanicsEditor):
    id = "autonomy"
    name_key = "editors.autonomy.name"
    desc_key = "editors.autonomy.desc"
    order = 11
    hint = ("Each autonomy_state has its own ID, freedom threshold, rules, modifiers, and "
            "transition triggers. Assign it in Countries → Diplomacy. Icons use GFX_<id>_icon.")
    kinds = ("trigger", "modifier")


@EditorRegistry.register
class BalanceEditor(MechanicsEditor):
    id = "balance_of_power"
    name_key = "editors.balance_of_power.name"
    desc_key = "editors.balance_of_power.desc"
    order = 12
    hint = ("Set two default sides. Ranges use −1 to +1 and may live at the top level or "
            "inside a side. Add rule, modifier, on_activate or on_deactivate blocks to a range.")

    def build(self, parent):
        root = super().build(parent)
        panel = ttk.Frame(root, style="Card.TFrame", padding=(10, 8))
        panel.pack(fill="x", pady=(6, 0))
        toolbar = ttk.Frame(panel, style="Card.TFrame")
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="Balance preview", style="Heading.TLabel").pack(side="left")
        self.balance_key = tk.StringVar(master=root)
        self.balance_picker = ttk.Combobox(toolbar, state="readonly",
                                           textvariable=self.balance_key, width=24)
        self.balance_picker.pack(side="right")
        self.balances = {}
        self.balance_value = tk.DoubleVar(master=root)
        self.balance_preview = tk.Canvas(panel, height=32, bd=0,
                                         highlightthickness=0, bg=self.palette.surface_alt)
        self.balance_preview.pack(fill="x", pady=(5, 2))
        ttk.Scale(panel, from_=-1, to=1, variable=self.balance_value, command=self._draw_balance
                  ).pack(fill="x", padx=4)
        self.balance_caption = ttk.Label(panel, style="CardMuted.TLabel")
        self.balance_caption.pack(anchor="w")
        self.balance_preview.bind("<Configure>", self._draw_balance)
        self.balance_picker.bind("<<ComboboxSelected>>", lambda _: self._reset_preview())
        self.text.bind("<FocusOut>", lambda _: self._refresh_preview(), add=True)
        return root

    def _validate(self):
        valid = super()._validate()
        if hasattr(self, "balance_preview"):
            self._refresh_preview()
        return valid

    def _refresh_preview(self):
        old = self.balance_key.get()
        try:
            self.balances = self.service.inspect(self.text.get("1.0", "end-1c"))
        except Exception:
            self.balances = {}
        self.balance_picker.configure(values=list(self.balances))
        if old not in self.balances:
            self.balance_key.set(next(iter(self.balances), ""))
        self._reset_preview()

    def _reset_preview(self):
        balance = self.balances.get(self.balance_key.get())
        value = balance.get_ci("initial_value") if balance is not None else None
        value = value.as_float(0) if isinstance(value, Scalar) else 0
        self.balance_value.set(value if -1 <= value <= 1 else 0)
        self._draw_balance()

    def _draw_balance(self, _event=None):
        canvas = self.balance_preview
        canvas.delete("all")
        balance = self.balances.get(self.balance_key.get())
        if balance is None:
            self.balance_caption.configure(text="Open a valid balance definition to preview it.")
            return
        width = max(30, canvas.winfo_width())
        value = round(self.balance_value.get(), 3)

        def x(number):
            return 8 + (width - 16) * (number + 1) / 2

        left, right = (balance.get_scalar_ci(key, "") for key in ("left_side", "right_side"))
        bands = [(balance, self.palette.text_muted)]
        for side_id, color in ((left, "#b47650"), (right, self.palette.accent)):
            for side in balance.get_all_ci("side"):
                if isinstance(side, Block) and side.get_scalar_ci("id", "") == side_id:
                    bands.append((side, color))
        active = []
        for parent, color in bands:
            for range_def in parent.get_all_ci("range"):
                if not isinstance(range_def, Block):
                    continue
                lo, hi = (range_def.get_ci(k) for k in ("min", "max"))
                if not isinstance(lo, Scalar) or not isinstance(hi, Scalar):
                    continue
                lo, hi = lo.as_float(2), hi.as_float(-2)
                if -1 <= lo < hi <= 1:
                    canvas.create_rectangle(x(lo), 8, x(hi), 24, fill=color, outline=self.palette.bg)
                    if lo <= value < hi or value == hi == 1:
                        active.append(range_def.get_scalar_ci("id", "(unnamed range)"))
        canvas.create_line(x(value), 3, x(value), 29, width=2, fill=self.palette.text)
        label = ", ".join(active) if active else "No matching range"
        self.balance_caption.configure(text=f"{value:+.3f}  ·  {label}  ·  {left or '—'} / {right or '—'}")


@EditorRegistry.register
class StaticModifiersEditor(MechanicsEditor):
    id = "static_modifiers"
    name_key = "editors.static_modifiers.name"
    desc_key = "editors.static_modifiers.desc"
    hint = ("Define static modifier IDs. For a balance of power, use power_balance_daily or "
            "power_balance_weekly and assign it with add_power_balance_modifier.")
    kinds = ("modifier",)


@EditorRegistry.register
class GameRulesEditor(MechanicsEditor):
    id = "game_rules"
    name_key = "editors.game_rules.name"
    desc_key = "editors.game_rules.desc"
    hint = "Configure setup options. Use a default block or make the first option the default."
    kinds = ("trigger",)


@EditorRegistry.register
class BookmarksEditor(MechanicsEditor):
    id = "bookmarks"
    name_key = "editors.bookmarks.name"
    desc_key = "editors.bookmarks.desc"
    hint = ("Use Startup Preview to edit dates, featured countries, layout and backgrounds. "
            "Use this script view for conditions, ideas, focuses and other bookmark fields.")
    kinds = ()

    def build(self, parent):
        outer = ttk.Frame(parent)
        header = ttk.Frame(outer, padding=(0, 0, 0, 8))
        header.pack(fill="x")
        ttk.Button(header, text="Startup Preview…", style="Accent.TButton",
                   command=self._preview_startup).pack(side="left")
        ttk.Label(header, text="Edit featured countries, start dates, layout and backgrounds.",
                  style="Muted.TLabel").pack(side="left", padx=8)
        super().build(outer).pack(fill="both", expand=True)
        return outer

    def _preview_startup(self):
        from .startup_preview import StartupPreview
        if not self.on_leave():
            return
        relative = self._ref.relative if self._ref else None

        def refresh():
            if not self.tree.winfo_exists():
                return
            if relative:
                ref = next((r for r in self.service.files(True) if r.relative == relative), None)
                if ref is not None:
                    self._load(ref)
            self._list()

        StartupPreview(self.root, self, current_file=relative, on_close=refresh)


@EditorRegistry.register
class TechnologySharingEditor(MechanicsEditor):
    id = "technology_sharing"
    name_key = "editors.technology_sharing.name"
    desc_key = "editors.technology_sharing.desc"
    hint = ("Create groups that grant research bonuses. Use the Visual editor to browse icons "
            "for picture. Assign members with add_to_tech_sharing_group in country scope.")
    kinds = ("trigger",)
