"""Inspector of one building (``common/buildings``).

A dumb form over the `BuildingEntry` block-view, rebuilt on every ``show()``:
localised name/description · scope · numeric definition fields · coastal flag
· state/country modifier rows (catalog-picked) · preserved unknown attributes
· actions (preview / rename / duplicate / delete). Edits commit straight into
the parsed block through the owning editor, which tracks dirty docs and saves
on demand / ``on_leave``.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from ...config.constants import HOI4_LANGUAGES
from ...core.pdx import Block, Pair, Scalar
from ..common import (
    InspectorBase,
    PdxPreviewDialog,
    SinglePickDialog,
    TextPromptDialog,
)

_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
_MOD_KEY_PATTERN = r"^[A-Za-z_][A-Za-z0-9_.]*$"


class BuildingsInspector(InspectorBase):
    def __init__(self, master, owner):
        super().__init__(master, owner)
        self.doc = None
        self.entry = None

    # -------------------------------------------------------------------- show
    def show(self, doc, entry, editable: bool) -> None:
        self.flush_pending()
        self._loading = True
        self.doc, self.entry, self._editable = doc, entry, editable
        for child in self.body.winfo_children():
            child.destroy()
        if entry is not None:
            self._build_form()
            self._set_state_all(editable)
            # Localisation can still be inspected for read-only (vanilla) rows.
            self._lang.configure(state="readonly")
            self._preview_btn.configure(state="normal")
            for btn in (self._rename_btn, self._dup_btn, self._delete_btn):
                btn.configure(state="normal" if editable else "disabled")
        self._loading = False

    def _rebuild(self) -> None:
        self.show(self.doc, self.entry, self._editable)

    # ------------------------------------------------------------------- build
    def _build_form(self) -> None:
        entry, b = self.entry, self.body
        r = 0
        ttk.Label(b, text=entry.name + ("  🔒" if not self._editable else ""),
                  style="Heading.TLabel").grid(row=r, column=0, columnspan=2,
                                               sticky="w")
        r += 1
        ttk.Label(b, text=self.doc.ref.rel_file, style="CardMuted.TLabel",
                  wraplength=430).grid(row=r, column=0, columnspan=2, sticky="w",
                                       pady=(0, 6))
        r += 1

        r = self._loc_section(r)
        r = self._core_section(r)
        r = self._modifier_section(r, "state_modifiers",
                                   "buildings.state_modifiers")
        r = self._modifier_section(r, "country_modifiers",
                                   "buildings.country_modifiers")
        r = self._other_section(r)
        self._actions_section(r)

    # ------------------------------------------------------------ localisation
    def _loc_section(self, r: int) -> int:
        b = self.body
        ttk.Label(b, text=self.t("focuses.inspector.language"),
                  style="CardMuted.TLabel").grid(row=r, column=0, sticky="w",
                                                 pady=3)
        self._lang = ttk.Combobox(b, state="readonly",
                                  values=list(HOI4_LANGUAGES), width=14)
        self._lang.grid(row=r, column=1, sticky="w", padx=(8, 0), pady=3)
        self._lang.set(self.owner.loc_language)
        self._lang.bind("<<ComboboxSelected>>", self._on_language)
        r += 1

        ttk.Label(b, text=self.t("focuses.inspector.name"),
                  style="CardMuted.TLabel").grid(row=r, column=0, sticky="w",
                                                 pady=3)
        self._name_var = tk.StringVar()
        name_entry = ttk.Entry(b, textvariable=self._name_var)
        name_entry.grid(row=r, column=1, sticky="ew", padx=(8, 0), pady=3)
        self._name_var.trace_add(
            "write", lambda *_: self._debounce("loc", self._commit_loc, 1200))
        name_entry.bind("<FocusOut>", lambda e: self._commit_loc())
        r += 1

        ttk.Label(b, text=self.t("buildings.field.desc"),
                  style="CardMuted.TLabel").grid(row=r, column=0, sticky="nw",
                                                 pady=3)
        self._desc_text = tk.Text(b, height=3, wrap="word", relief="flat",
                                  bg=self.palette.surface_alt,
                                  fg=self.palette.text,
                                  insertbackground=self.palette.text,
                                  font=("Segoe UI", 9))
        self._desc_text.grid(row=r, column=1, sticky="ew", padx=(8, 0), pady=3)
        self._desc_text.bind(
            "<KeyRelease>",
            lambda e: self._debounce("loc_desc", self._commit_desc, 1200))
        self._desc_text.bind("<FocusOut>", lambda e: self._commit_desc())
        r += 1
        self._reload_loc()
        return r

    def _reload_loc(self) -> None:
        lang = self._lang.get()
        self._name_var.set(self.owner.loc_get(self.entry.name, lang))
        self._desc_text.delete("1.0", "end")
        self._desc_text.insert(
            "1.0", self.owner.loc_get(f"{self.entry.name}_desc", lang))

    def _commit_loc(self) -> None:
        if not self._guard() or self.entry is None:
            return
        key, lang = self.entry.name, self._lang.get()
        name = self._name_var.get().strip()
        if name and name != self.owner.loc_get(key, lang):
            self.owner.loc_set(key, lang, name)
            self.owner.refresh_tree_labels()

    def _commit_desc(self) -> None:
        if not self._guard() or self.entry is None:
            return
        key, lang = f"{self.entry.name}_desc", self._lang.get()
        text = self._desc_text.get("1.0", "end").strip()
        if text and text != self.owner.loc_get(key, lang):
            self.owner.loc_set(key, lang, text)

    def _on_language(self, _event=None) -> None:
        self.flush_pending()
        self.owner.loc_language = self._lang.get()
        self._rebuild()

    # --------------------------------------------------------------- core fields
    def _core_section(self, r: int) -> int:
        b = self.body
        ttk.Separator(b).grid(row=r, column=0, columnspan=2, sticky="ew", pady=6)
        r += 1

        ttk.Label(b, text=self.t("buildings.field.scope"),
                  style="CardMuted.TLabel").grid(row=r, column=0, sticky="w",
                                                 pady=3)
        self._scope_labels = {
            self.t("buildings.scope.state"): "state",
            self.t("buildings.scope.shared"): "shared",
            self.t("buildings.scope.province"): "province",
        }
        self._scope = ttk.Combobox(b, state="readonly", width=22,
                                   values=tuple(self._scope_labels))
        current = next((label for label, value in self._scope_labels.items()
                        if value == self.entry.scope),
                       next(iter(self._scope_labels)))
        self._scope.set(current)
        self._scope.grid(row=r, column=1, sticky="w", padx=(8, 0), pady=3)
        self._scope.bind("<<ComboboxSelected>>",
                         lambda e: self._commit_scope())
        r += 1

        self._num_vars: dict[str, tk.StringVar] = {}
        fields = (
            ("base_cost", "buildings.field.base_cost", self.entry.base_cost),
            ("value", "buildings.field.value", self.entry.value),
            ("max_level", "buildings.field.max_level", self.entry.max_level),
            ("icon_frame", "buildings.field.icon_frame", self.entry.icon_frame),
        )
        for key, label_key, current_value in fields:
            ttk.Label(b, text=self.t(label_key),
                      style="CardMuted.TLabel").grid(row=r, column=0,
                                                     sticky="w", pady=3)
            var = tk.StringVar(value=str(current_value))
            entry = ttk.Entry(b, textvariable=var, width=12)
            entry.grid(row=r, column=1, sticky="w", padx=(8, 0), pady=3)
            self._num_vars[key] = var
            var.trace_add(
                "write",
                lambda *_a, k=key: self._debounce(
                    f"num:{k}", lambda k=k: self._commit_num(k)))
            entry.bind("<FocusOut>", lambda _e, k=key: self._commit_num(k))
            r += 1

        self._coastal = tk.BooleanVar(value=self.entry.only_coastal)
        ttk.Checkbutton(b, text=self.t("buildings.field.only_coastal"),
                        style="Card.TCheckbutton", variable=self._coastal,
                        command=self._commit_coastal).grid(
            row=r, column=0, columnspan=2, sticky="w", pady=3)
        r += 1
        return r

    def _commit_scope(self) -> None:
        if not self._guard() or self.entry is None:
            return
        scope = self._scope_labels.get(self._scope.get())
        if not scope or scope == self.entry.scope:
            return
        try:
            self.entry.set_scope(scope)
        except ValueError:
            return
        self.owner.mark_dirty(self.doc)
        self._rebuild()

    def _commit_num(self, key: str) -> None:
        if not self._guard() or self.entry is None:
            return
        try:
            number = int(self._num_vars[key].get().strip())
        except (KeyError, ValueError):
            return
        setters = {
            "base_cost": self.entry.set_base_cost,
            "value": self.entry.set_value,
            "max_level": self.entry.set_max_level,
            "icon_frame": self.entry.set_icon_frame,
        }
        try:
            setters[key](number)
        except (KeyError, ValueError):
            return
        self.owner.mark_dirty(self.doc)

    def _commit_coastal(self) -> None:
        if not self._guard() or self.entry is None:
            return
        self.entry.set_only_coastal(self._coastal.get())
        self.owner.mark_dirty(self.doc)

    # ---------------------------------------------------------------- modifiers
    def _modifier_section(self, r: int, group: str, title_key: str) -> int:
        b = self.body
        ttk.Separator(b).grid(row=r, column=0, columnspan=2, sticky="ew", pady=6)
        r += 1
        head = ttk.Frame(b, style="Card.TFrame")
        head.grid(row=r, column=0, columnspan=2, sticky="ew")
        ttk.Label(head, text=self.t(title_key), style="Card.TLabel",
                  font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Button(head, text="➕", width=3,
                   command=lambda g=group: self._add_modifier(g)).pack(side="right")
        r += 1
        for pair in self.entry.modifiers(group):
            r = self._modifier_row(r, pair, group)
        return r

    def _modifier_row(self, r: int, pair: Pair, group: str) -> int:
        b = self.body
        line = ttk.Frame(b, style="Card.TFrame")
        line.grid(row=r, column=0, columnspan=2, sticky="ew", pady=1)
        ttk.Label(line, text=pair.key, style="Card.TLabel").pack(
            side="left", padx=(10, 4))
        raw = pair.value.raw if isinstance(pair.value, Scalar) else ""
        var = tk.StringVar(value=raw)

        def commit(p=pair, v=var) -> None:
            if not self._guard() or self.entry is None:
                return
            try:
                self.entry.set_modifier_value(p, v.get().strip())
            except ValueError:
                return
            self.owner.mark_dirty(self.doc)

        e = ttk.Entry(line, textvariable=var, width=12)
        e.pack(side="left")
        var.trace_add(
            "write",
            lambda *_a, g=group, k=pair.key:
            self._debounce(f"{g}:{k}", commit))
        e.bind("<FocusOut>", lambda _e: commit())
        ttk.Button(line, text="✕", width=2,
                   command=lambda p=pair, g=group: self._remove_modifier(p, g)
                   ).pack(side="right", padx=2)
        return r + 1

    def _add_modifier(self, group: str) -> None:
        if not self._guard() or self.entry is None:
            return
        options = list(self.owner.value_options("modifier"))
        options.append((f"✏ {self.t('buildings.custom_key')}", "__custom__"))
        existing = {pair.key.casefold() for pair in self.entry.modifiers(group)}

        def picked(value: str) -> None:
            if value == "__custom__":
                TextPromptDialog(self, self.owner,
                                 self.t("buildings.add_modifier"),
                                 self.t("buildings.key_label"), add,
                                 pattern=_MOD_KEY_PATTERN)
            else:
                add(value)

        def add(key: str) -> None:
            if key.casefold() in existing:
                return
            try:
                self.entry.add_modifier(group, key, "0")
            except ValueError as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            self.owner.mark_dirty(self.doc)
            self._rebuild()

        SinglePickDialog(self, self.owner, self.t("buildings.add_modifier"),
                         options, picked)

    def _remove_modifier(self, pair: Pair, group: str) -> None:
        if not self._editable or self.entry is None:
            return
        self.entry.remove_modifier(group, pair)
        self.owner.mark_dirty(self.doc)
        self._rebuild()

    # -------------------------------------------------------------------- other
    def _other_section(self, r: int) -> int:
        extras = self.entry.other_keys()
        if not extras:
            return r
        ttk.Label(self.body,
                  text=self.t("buildings.other_attrs") + ": " + ", ".join(extras),
                  style="CardMuted.TLabel", wraplength=430, justify="left").grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(6, 0))
        return r + 1

    # ------------------------------------------------------------------ actions
    def _actions_section(self, r: int) -> None:
        b = self.body
        ttk.Separator(b).grid(row=r, column=0, columnspan=2, sticky="ew", pady=8)
        r += 1
        actions = ttk.Frame(b, style="Card.TFrame")
        actions.grid(row=r, column=0, columnspan=2, sticky="ew")
        self._preview_btn = ttk.Button(actions, text="👁 " + self.t("focuses.preview"),
                                       command=self._preview_pdx)
        self._preview_btn.pack(side="left")
        self._rename_btn = ttk.Button(actions, text="✎ " + self.t("buildings.rename"),
                                      command=self._rename)
        self._rename_btn.pack(side="left", padx=(4, 0))
        self._dup_btn = ttk.Button(actions, text="⧉ " + self.t("focuses.duplicate"),
                                   command=lambda: self.owner.duplicate_entry(
                                       self.doc, self.entry))
        self._dup_btn.pack(side="left", padx=(4, 0))
        self._delete_btn = ttk.Button(actions, text="🗑 " + self.t("buildings.delete"),
                                      command=self._delete)
        self._delete_btn.pack(side="right")

    def _rename(self) -> None:
        if not self._guard() or self.entry is None:
            return
        entry, doc = self.entry, self.doc
        TextPromptDialog(
            self, self.owner, self.t("buildings.rename"),
            self.t("focuses.rename_label"),
            lambda new: self.owner.rename_entry(doc, entry, new),
            initial=entry.name,
            taken=set(self.owner.known_names()) - {entry.name},
            pattern=_ID_PATTERN)

    def _preview_pdx(self) -> None:
        if self.entry is not None:
            self.flush_pending()
            PdxPreviewDialog(self, self.owner, self.entry.name,
                             Block([Pair("buildings", Block([self.entry.pair]))]))

    def _delete(self) -> None:
        if self.entry is None or not self._editable:
            return
        if not messagebox.askyesno("ANKA", self.t("buildings.confirm_delete",
                                                  name=self.entry.name)):
            return
        self.owner.delete_entry(self.doc, self.entry)
