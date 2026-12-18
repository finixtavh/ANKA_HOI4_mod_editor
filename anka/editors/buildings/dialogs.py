"""Dialogs of the buildings editor."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from lark.exceptions import UnexpectedInput

from ..common import BaseDialog


class NewBuildingDialog(BaseDialog):
    """Custom building creator: writes ``common/buildings/<id>.txt`` plus its
    English localisation file with validated modifier lines."""

    def __init__(self, master, editor, on_create):
        super().__init__(master, editor, editor.t("buildings.dialog.title"), (575, 560))
        self._on_create = on_create
        self._scopes = {
            self.t("buildings.scope.state"): "state",
            self.t("buildings.scope.shared"): "shared",
            self.t("buildings.scope.province"): "province",
        }
        box = ttk.Frame(self, padding=14)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)
        fields = (
            ("building_id", "buildings.dialog.id", ""),
            ("name", "buildings.dialog.name", ""),
            ("description", "buildings.dialog.description", ""),
            ("scope", "buildings.dialog.scope", self.t("buildings.scope.state")),
            ("cost", "buildings.dialog.cost", "6000"),
            ("max_level", "buildings.dialog.max_level", "5"),
            ("icon_frame", "buildings.dialog.icon_frame", "1"),
        )
        self._fields = {}
        for row, (key, label_key, default) in enumerate(fields):
            ttk.Label(box, text=self.t(label_key)).grid(
                row=row, column=0, sticky="w", pady=2)
            variable = self._fields[key] = tk.StringVar(master=self, value=default)
            if key == "scope":
                entry = ttk.Combobox(box, textvariable=variable,
                                     values=tuple(self._scopes), state="readonly")
            else:
                entry = ttk.Entry(box, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", padx=(8, 0), pady=2)
        self._coastal = tk.BooleanVar(master=self)
        ttk.Checkbutton(box, text=self.t("buildings.dialog.coastal"),
                        variable=self._coastal).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Label(box, text=self.t("buildings.dialog.modifier_hint"),
                  style="Muted.TLabel", wraplength=520).grid(
            row=8, column=0, columnspan=2, sticky="w")
        tabs = ttk.Notebook(box)
        tabs.grid(row=9, column=0, columnspan=2, sticky="nsew", pady=(5, 2))
        box.rowconfigure(9, weight=1)
        self._modifiers = {}
        for key, label_key in (
                ("state_modifiers", "buildings.dialog.state_modifiers"),
                ("country_modifiers", "buildings.dialog.country_modifiers")):
            pane = ttk.Frame(tabs)
            tabs.add(pane, text=self.t(label_key))
            text = tk.Text(pane, height=4, wrap="none", undo=True,
                           bg=self.palette.surface_alt, fg=self.palette.text,
                           insertbackground=self.palette.text, font=("Consolas", 10))
            scrollbar = ttk.Scrollbar(pane, command=text.yview)
            scrollbar.pack(side="right", fill="y")
            text.configure(yscrollcommand=scrollbar.set)
            text.pack(fill="both", expand=True)
            self._modifiers[key] = text
        self._error = ttk.Label(box, foreground=self.palette.danger, wraplength=500)
        self._error.grid(row=10, column=0, columnspan=2, sticky="w")
        self.buttons_row(box, self.t("buildings.dialog.create")).grid(
            row=11, column=0, columnspan=2, sticky="ew")

    def _submit(self) -> None:
        options = {key: value.get() for key, value in self._fields.items()}
        for key, label_key in (("cost", "buildings.dialog.cost"),
                               ("max_level", "buildings.dialog.max_level"),
                               ("icon_frame", "buildings.dialog.icon_frame")):
            try:
                options[key] = int(options[key])
            except ValueError:
                self._error.configure(
                    text=self.t("buildings.dialog.bad_number",
                                label=self.t(label_key)))
                return
        options["scope"] = self._scopes.get(options["scope"], "state")
        options["coastal"] = self._coastal.get()
        options.update({key: text.get("1.0", "end-1c")
                        for key, text in self._modifiers.items()})
        try:
            building = self.editor.service.create(**options)
        except UnexpectedInput as exc:
            self._error.configure(
                text=self.t("buildings.dialog.bad_script",
                            line=exc.line, column=exc.column))
            return
        except (ValueError, OSError) as exc:
            self._error.configure(text=str(exc))
            return
        self.destroy()
        self._on_create(building)
