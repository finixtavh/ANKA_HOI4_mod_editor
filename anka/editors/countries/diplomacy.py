"""Structured startup effects and logistics in the Countries inspector."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from ...core.pdx import Block
from ...services.country_diplomacy import CountryDiplomacy
from ...services.mechanics_service import MechanicsService


class CountryDiplomacyPanel:
    def __init__(self, parent, editor):
        self.editor = editor
        self.service = CountryDiplomacy(editor.service)
        self.ref = None
        self.root = ttk.Frame(parent, padding=12)
        ttk.Label(self.root, text="Starting diplomacy", style="Section.TLabel").pack(anchor="w")
        ttk.Label(self.root, text=("Subject assignments are written from the selected country's "
                                  "perspective as overlord. Conditional or dated effects are shown "
                                  "as read-only; edit them in Additional Effects."),
                  style="Muted.TLabel", wraplength=580, justify="left").pack(anchor="w", pady=(4, 8))
        self.table = ttk.Treeview(self.root, columns=("kind", "id", "detail", "scope"),
                                  show="headings", height=6, selectmode="browse")
        for field, label, width in (("kind", "Effect", 110), ("id", "Subject / ID", 140),
                                    ("detail", "Autonomy / Start value", 180),
                                    ("scope", "Scope", 104)):
            self.table.heading(field, text=label)
            self.table.column(field, width=width, minwidth=65)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", lambda _: self._states())
        self.rows = []
        actions = ttk.Frame(self.root)
        actions.pack(fill="x", pady=(6, 10))
        self.add_subject = ttk.Button(actions, text="Add subject…",
                                      command=lambda: self._form("set_autonomy"))
        self.add_subject.pack(side="left")
        self.add_balance = ttk.Button(actions, text="Add balance…",
                                      command=lambda: self._form("set_power_balance"))
        self.add_balance.pack(side="left", padx=4)
        self.edit = ttk.Button(actions, text="Edit…", command=self._edit)
        self.edit.pack(side="left")
        self.delete = ttk.Button(actions, text="Remove", command=self._remove)
        self.delete.pack(side="left", padx=4)
        ttk.Separator(self.root).pack(fill="x")
        setup = ttk.Frame(self.root)
        setup.pack(fill="x", pady=(6, 0))
        ttk.Label(setup, text="Starting logistics", style="Section.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 5))
        self.variables = {}
        self.entries = []
        for col, (key, label) in enumerate((("set_convoys", "Convoys"),
                                           ("starting_train_buffer", "Train buffer"),
                                           ("set_fuel_ratio", "Fuel ratio (0–1)"))):
            ttk.Label(setup, text=label, style="Muted.TLabel").grid(row=1, column=col, sticky="w")
            var = self.variables[key] = tk.StringVar(master=self.root)
            entry = ttk.Entry(setup, textvariable=var, width=13)
            entry.grid(row=2, column=col, sticky="w", padx=(0, 6))
            entry.bind("<Return>", lambda _: self.save())
            self.entries.append(entry)
        self.save_button = ttk.Button(setup, text="Save logistics", command=self.save)
        self.save_button.grid(row=2, column=3, sticky="w")
        self.status = ttk.Label(self.root, style="Muted.TLabel", wraplength=550)
        self.status.pack(anchor="w", pady=(6, 0))
        self.baseline = {}
        self._states()

    def show(self, ref) -> None:
        self.ref = ref
        self.table.delete(*self.table.get_children())
        self.rows, self.baseline = [], {}
        self._status("")
        if ref and not ref.cosmetic:
            try:
                self.rows, self.baseline = self.service.read(ref.tag)
            except Exception as exc:
                self._status(f"Could not read country history: {exc}", True)
                self.ref = None
        for k, v in self.variables.items():
            v.set(self.baseline.get(k, ""))
        for i, effect in enumerate(self.rows):
            values = effect.values
            subject = effect.kind == "set_autonomy"
            self.table.insert("", "end", iid=str(i), values=(
                "Autonomy" if subject else "Balance of Power",
                values.get("target" if subject else "id", ""),
                values.get("autonomy_state" if subject else "set_value") or "Default",
                "Starting" if effect.index is not None else "Nested"))
        self._states()

    def _selected(self):
        sel = self.table.selection()
        return self.rows[int(sel[0])] if sel else None

    def _states(self):
        enabled = bool(self.ref and not self.ref.cosmetic)
        for item in (self.add_subject, self.add_balance, self.save_button, *self.entries):
            item.configure(state="normal" if enabled else "disabled")
        selected = self._selected()
        for item in (self.edit, self.delete):
            item.configure(state="normal" if enabled and selected and selected.index is not None
                           else "disabled")

    def _status(self, text, error=False):
        self.status.configure(text=text,
                              foreground=self.editor.palette.danger if error
                              else self.editor.palette.text_muted)

    def save(self) -> bool:
        if not self.ref or self.ref.cosmetic:
            return True
        values = {k: v.get().strip() for k, v in self.variables.items()
                  if v.get().strip() != self.baseline.get(k, "")}
        if not values:
            return True
        try:
            self.service.set_setup(self.ref.tag, self.ref.name, **values)
        except Exception as exc:
            self._status(str(exc), True)
            return False
        self.baseline.update(values)
        self.editor._refresh_effects_preview()
        self.editor.services.record_change(f"{self.ref.tag} logistics updated")
        self._status("Starting logistics saved.")
        return True

    def _edit(self):
        entry = self._selected()
        if entry and entry.index is not None:
            self._form(entry.kind, entry)

    def _remove(self):
        entry = self._selected()
        if (self.ref and entry and entry.index is not None
                and messagebox.askyesno("Remove starting effect", "Remove this history entry?",
                                         parent=self.root) and self.save()):
            try:
                self.service.set_effect(self.ref.tag, self.ref.name, entry.kind, None, entry.index)
            except Exception as exc:
                self._status(str(exc), True)
                return
            self._changed()

    def _changed(self):
        self.editor._refresh_effects_preview()
        self.editor.services.record_change(f"{self.ref.tag} diplomacy updated")
        self.show(self.ref)
        self._status("Starting diplomacy saved.")

    def _form(self, kind, entry=None):
        if not self.ref or not self.save():
            return
        subject = kind == "set_autonomy"
        definitions = MechanicsService(self.editor.context,
                                       "autonomy" if subject else "balance_of_power").definitions()
        dialog = tk.Toplevel(self.root)
        dialog.title("Starting subject" if subject else "Starting balance of power")
        dialog.transient(self.root.winfo_toplevel())
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        initial = entry.values if entry else {}
        fields = {}
        controls = {}

        def field(row, key, label, options=None):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=4)
            variable = tk.StringVar(master=dialog, value=initial.get(key, ""))
            fields[key] = variable
            input_widget = (ttk.Entry(form, width=28, textvariable=variable) if options is None
                            else ttk.Combobox(form, width=28, values=options, textvariable=variable))
            input_widget.grid(row=row, column=1, sticky="ew", padx=(8, 0))
            controls[key] = input_widget

        if subject:
            tags = sorted({r.tag for r in self.editor.service.list_tags(include_vanilla=True)
                           if not r.cosmetic and r.tag != self.ref.tag})
            field(0, "target", "Subject tag", tags)
            field(1, "autonomy_state", "Autonomy state", sorted(set(definitions) | {"autonomy_free"}))
            field(2, "freedom_level", "Freedom (0–1, optional)")
        else:
            field(0, "id", "Balance ID", sorted(definitions))
            field(1, "left_side", "Left side (optional)", [])
            field(2, "right_side", "Right side (optional)", [])
            field(3, "set_value", "Starting value (−1 to 1)")

            def sides(*_):
                block = definitions.get(fields["id"].get())
                ids = sorted({v.get_scalar_ci("id", "") for v in block.get_all_ci("side")
                              if isinstance(v, Block)} - {""}) if block is not None else []
                for key in ("left_side", "right_side"):
                    controls[key].configure(values=["", *ids])
            fields["id"].trace_add("write", sides)
            sides()

        status = ttk.Label(form, style="Muted.TLabel", wraplength=450,
                           foreground=self.editor.palette.danger)
        status.grid(row=4, column=0, columnspan=2, sticky="w", pady=6)

        def submit():
            values = {k: v.get() for k, v in fields.items()}
            try:
                selected_key = values["autonomy_state" if subject else "id"].strip()
                if selected_key and selected_key not in definitions and not (
                        subject and selected_key == "autonomy_free"):
                    if not messagebox.askyesno("Unresolved ID",
                                               f"“{selected_key}” was not found. Use it anyway?",
                                               parent=dialog):
                        return
                if not subject and selected_key in definitions:
                    block = definitions[selected_key]
                    left = values["left_side"].strip() or block.get_scalar_ci("left_side")
                    right = values["right_side"].strip() or block.get_scalar_ci("right_side")
                    if left and left == right:
                        raise ValueError("Effective left and right sides must be different.")
                self.service.set_effect(self.ref.tag, self.ref.name, kind, values,
                                        entry.index if entry else None)
            except Exception as exc:
                status.configure(text=str(exc))
                return
            dialog.destroy()
            self._changed()

        ttk.Button(form, text="Save", style="Accent.TButton", command=submit).grid(
            row=5, column=1, sticky="e")
        ttk.Button(form, text="Cancel", command=dialog.destroy).grid(row=5, column=0, sticky="w")
        dialog.grab_set()
