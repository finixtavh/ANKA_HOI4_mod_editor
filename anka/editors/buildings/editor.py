"""Buildings editor (``common/buildings``).

Standard editor skeleton (shared with Ideologies / Ideas): collapsible
file → building tree (left) · building inspector (center) · problems panel
(bottom). Content is merged across the layers — base game → dependency submods
→ the edited mod — via the service's layered ``list_docs``; only the mod's own
files are editable, everything below is read-only with one-click copy-to-mod.
New buildings go into the selected mod file (else the first mod file, or a
fresh generated file). The guided "New custom building…" action writes a
standalone definition plus its English localisation.
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from lark.exceptions import UnexpectedInput

from ...services._locutil import LocCatalog
from ...services.building_service import BuildingService
from ...ui.widgets.progressive_tree import ProgressiveTree, progressive
from ...ui.widgets.tree_menu import bind_tree_delete
from ..base import EditorModule, EditorRegistry
from ..common import TextPromptDialog
from .inspector import BuildingsInspector

_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
_FILE_PATTERN = r"^[\w.-]+$"


@EditorRegistry.register
class BuildingsEditor(EditorModule):
    id = "buildings"
    name_key = "editors.buildings.name"
    desc_key = "editors.buildings.desc"
    order = 111

    def __init__(self, context, services):
        super().__init__(context, services)
        self.service = BuildingService(context)
        self.resolver = context.sprites
        self.loc_language = {"ru": "russian"}.get(services.settings.current.language,
                                                  "english")
        self.loc = self._make_loc()
        self._resolver_ready = context.warm_sprites()
        self._mod_refs: list = []
        self._mod_docs: list = []
        self._vanilla_refs: list = []
        self._dirty: set[str] = set()
        self._items: dict[str, tuple] = {}
        self._value_options: dict[str, list[tuple[str, str]]] = {}
        self._copy_ref = None

    def _make_loc(self) -> LocCatalog:
        return LocCatalog(self.context.mod.path, self.context.game_path,
                          vanilla_filter="building",
                          default_pattern="buildings_l_{lang}.yml",
                          dep_roots=self.context.dependency_paths)

    # ------------------------------------------------------------------- build
    def build(self, parent) -> ttk.Widget:
        threading.Thread(target=self._warm_loc, daemon=True).start()
        root = ttk.Frame(parent, style="TFrame")
        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)
        self._grid_root = root

        self._build_toolbar(root)
        self._build_list_panel(root)

        center = ttk.Frame(root, style="TFrame")
        center.grid(row=1, column=1, sticky="nsew")
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)
        host = ttk.Frame(center, style="TFrame")
        host.grid(row=0, column=0, sticky="nsew")
        host.rowconfigure(0, weight=1)
        host.columnconfigure(0, weight=1)
        self.inspector = BuildingsInspector(host, self)
        self.inspector.grid(row=0, column=0, sticky="nsew")
        self._placeholder = ttk.Label(host, text=self.t("buildings.select_hint"),
                                      style="Muted.TLabel")
        self._placeholder.grid(row=0, column=0)
        self._show_inspector(False)

        self._build_problems(center)
        self.reload_tree()
        return root

    def _warm_loc(self) -> None:
        # Preload the vanilla loc index (the first .get is the slow one).
        self.loc.get("infrastructure", self.loc_language)

    def resolver_ready(self) -> bool:
        return self._resolver_ready.is_set()

    def _build_toolbar(self, root) -> None:
        bar = ttk.Frame(root, style="TFrame")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._btn_list = ttk.Button(bar, text="☰ " + self.t("buildings.panel"),
                                    command=self._toggle_list)
        self._btn_list.pack(side="left")
        ttk.Button(bar, text="➕ " + self.t("buildings.new_entry"),
                   command=self._new_entry).pack(side="left", padx=4)
        ttk.Button(bar, text="🗎 " + self.t("buildings.new_file"),
                   command=self._new_file).pack(side="left", padx=2)
        ttk.Button(bar, text="🛠 " + self.t("buildings.new_custom"),
                   command=self._new_custom).pack(side="left", padx=4)
        ttk.Button(bar, text="💾 " + self.t("common.save"),
                   command=self.save_all).pack(side="left", padx=4)
        self._copy_btn = ttk.Button(bar, text="⧉ " + self.t("focuses.copy_to_mod"),
                                    command=self._copy_to_mod)
        self._btn_problems = ttk.Button(bar, text="⚠ 0",
                                        command=self._toggle_problems)
        self._btn_problems.pack(side="right")

    def _build_list_panel(self, root) -> None:
        panel = ttk.Frame(root, style="Card.TFrame", padding=10)
        panel.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        panel.rowconfigure(2, weight=1)
        panel.columnconfigure(0, weight=1)
        self._list_panel = panel
        self._list_visible = True
        root.columnconfigure(0, minsize=300)

        self._search = tk.StringVar()
        self._search.trace_add("write", lambda *_: self._refresh_tree())
        ttk.Entry(panel, textvariable=self._search).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self._vanilla = tk.BooleanVar(value=False)
        ttk.Checkbutton(panel, text=self.t("buildings.show_vanilla"),
                        style="Card.TCheckbutton", variable=self._vanilla,
                        command=self.reload_tree).grid(row=1, column=0,
                                                       sticky="w", pady=(0, 6))
        self._tree = ProgressiveTree(panel, show="tree", selectmode="browse")
        self._tree.grid(row=2, column=0, sticky="nsew")
        sb = ttk.Scrollbar(panel, orient="vertical", command=self._tree.yview)
        sb.grid(row=2, column=1, sticky="ns")
        self._tree.configure(yscrollcommand=sb.set)
        self._tree.tag_configure("vanilla", foreground=self.palette.text_muted)
        self._tree.tag_configure("file", font=("Segoe UI Semibold", 10))
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        bind_tree_delete(self._tree, self._delete_selected, select=self._on_select,
                         enabled=lambda row: row in self._items)

    def _build_problems(self, center) -> None:
        panel = ttk.Frame(center, style="Card.TFrame", padding=(8, 6))
        panel.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        panel.columnconfigure(0, weight=1)
        self._problems_panel = panel
        self._problems = ttk.Treeview(panel, columns=("sev", "subject", "msg"),
                                      show="headings", height=4)
        self._problems.heading("sev", text="!")
        self._problems.heading("subject", text=self.t("buildings.col.building"))
        self._problems.heading("msg", text=self.t("focuses.col.problem"))
        self._problems.column("sev", width=30, anchor="center", stretch=False)
        self._problems.column("subject", width=240, stretch=False)
        self._problems.column("msg", width=400)
        self._problems.grid(row=0, column=0, sticky="ew")
        self._problems.tag_configure("error", foreground=self.palette.danger)
        panel.grid_remove()
        self._problems_visible = False

    # ---------------------------------------------------------------- toggles
    def _toggle_list(self) -> None:
        self._list_visible = not self._list_visible
        if self._list_visible:
            self._grid_root.columnconfigure(0, minsize=300)
            self._list_panel.grid()
        else:
            self._list_panel.grid_remove()
            self._grid_root.columnconfigure(0, minsize=0)

    def _toggle_problems(self) -> None:
        self._problems_visible = not self._problems_visible
        if self._problems_visible:
            self._validate()
            self._problems_panel.grid()
        else:
            self._problems_panel.grid_remove()

    def _show_inspector(self, visible: bool) -> None:
        if visible:
            self._placeholder.grid_remove()
            self.inspector.grid()
        else:
            self.inspector.grid_remove()
            self._placeholder.grid()

    # ------------------------------------------------------------------- tree
    def reload_tree(self, keep_selection: bool = False) -> None:
        selected = self._tree.selection() if keep_selection else ()
        # list_docs(include_vanilla=False) still lists dependency layers; only
        # the edited mod's own files (is_vanilla=False) are editable.
        self._mod_refs = [r for r in self.service.list_docs(include_vanilla=False)
                          if not r.is_vanilla]
        self._mod_docs = []
        for ref in self._mod_refs:
            try:
                self._mod_docs.append(self.service.load(ref))
            except Exception:
                continue
        self._vanilla_refs = ([r for r in self.service.list_docs(True)
                               if r.is_vanilla]
                              if self._vanilla.get() else [])
        self._refresh_tree()
        if selected and selected[0] and self._tree.exists(selected[0]):
            self._tree.selection_set(selected[0])

    @progressive()
    def _refresh_tree(self) -> None:
        query = self._search.get().strip().lower()
        open_files = {iid for iid in self._tree.get_children("")
                      if self._tree.item(iid, "open")}
        self._tree.delete(*self._tree.get_children())
        self._items.clear()

        def add_file(rel_file: str, names: list[str], is_vanilla: bool,
                     payload) -> None:
            rows = [(i, name) for i, name in enumerate(names)
                    if not query or query in name.lower()]
            if not rows and query and query not in rel_file.lower():
                return
            if not rows and not query and is_vanilla:
                return
            file_iid = f"f::{rel_file}"
            self._tree.insert("", "end", iid=file_iid,
                              text=rel_file.rsplit("/", 1)[-1],
                              open=bool(query) or file_iid in open_files,
                              tags=("file",) + (("vanilla",) if is_vanilla
                                                else ()))
            self._items[file_iid] = ("file", payload, is_vanilla)
            for index, name in rows:
                iid = f"e::{rel_file}::{index}"
                label = self.loc_get(name, self.loc_language)
                shown = name if not label or label == name else f"{name}  ·  {label}"
                self._tree.insert(file_iid, "end", iid=iid, text=shown,
                                  tags=("vanilla",) if is_vanilla else ())
                self._items[iid] = ("entry", payload, index)

        for doc in self._mod_docs:
            add_file(doc.ref.rel_file, [e.name for e in doc.entries()],
                     False, doc)
        for ref in self._vanilla_refs:
            add_file(ref.rel_file, ref.names, True, ref)

    def refresh_tree_labels(self) -> None:
        self._refresh_tree()

    def _on_select(self, _event=None) -> None:
        sel = self._tree.selection()
        if not sel:
            return
        payload = self._items.get(sel[0])
        if payload is None:
            return
        self.inspector.flush_pending()
        if payload[0] == "file":
            self._set_copy_btn(payload[1] if payload[2] else None)
            self._show_inspector(False)
            return
        _kind, doc_or_ref, index = payload
        is_ref = not hasattr(doc_or_ref, "entries")
        try:
            doc = self.service.load(doc_or_ref) if is_ref else doc_or_ref
        except Exception:
            self._show_inspector(False)
            return
        entries = doc.entries()
        if index >= len(entries):
            self._show_inspector(False)
            return
        self._show_inspector(True)
        self.inspector.show(doc, entries[index],
                            editable=not doc.ref.is_vanilla)
        self._set_copy_btn(doc.ref if doc.ref.is_vanilla else None)

    def _set_copy_btn(self, vanilla_ref) -> None:
        self._copy_ref = vanilla_ref
        if vanilla_ref is not None:
            self._copy_btn.pack(side="left", padx=2)
        else:
            self._copy_btn.pack_forget()

    def _select_entry(self, doc, index: int | None) -> None:
        if index is None:
            return
        iid = f"e::{doc.ref.rel_file}::{index}"
        if self._tree.exists(iid):
            self._tree.selection_set(iid)
            self._tree.see(iid)
            self._on_select()

    # ------------------------------------------------------------------ actions
    def _target_doc(self):
        sel = self._tree.selection()
        payload = self._items.get(sel[0]) if sel else None
        if payload is not None:
            doc = payload[1]
            if hasattr(doc, "entries") and not doc.ref.is_vanilla:
                return doc
        return self.service.mod_target_doc()

    def _new_entry(self) -> None:
        taken = set(self.known_names())

        def create(name: str) -> None:
            try:
                doc = self._target_doc()
                entry = self.service.add_entry(doc, name)
            except (ValueError, OSError, UnexpectedInput) as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            if all(d.ref.path != doc.ref.path for d in self._mod_docs):
                self._mod_docs.append(doc)
            self.mark_dirty(doc)
            self.save_all()
            self.reload_tree()
            index = next((i for i, e in enumerate(doc.entries())
                          if e is entry or e.name == name), None)
            self._select_entry(doc, index)

        TextPromptDialog(self._tree, self, self.t("buildings.new_entry"),
                         self.t("buildings.name_label"), create,
                         taken=taken, pattern=_ID_PATTERN)

    def _new_file(self) -> None:
        def create(name: str) -> None:
            try:
                doc = self.service.create_doc(name)
            except (ValueError, OSError) as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            if any(d.ref.path == doc.ref.path for d in self._mod_docs):
                return
            self._mod_docs.append(doc)
            self.mark_dirty(doc)
            self.save_all()
            self.reload_tree()
            file_iid = f"f::{doc.ref.rel_file}"
            if self._tree.exists(file_iid):
                self._tree.selection_set(file_iid)
                self._tree.see(file_iid)
                self._on_select()

        TextPromptDialog(self._tree, self, self.t("buildings.new_file"),
                         self.t("buildings.file_label"), create,
                         pattern=_FILE_PATTERN)

    def _new_custom(self) -> None:
        from .dialogs import NewBuildingDialog
        NewBuildingDialog(self._grid_root, self, self._building_created)

    def _building_created(self, building) -> None:
        self.loc = self._make_loc()
        self.service.buildings(refresh=True)
        self.services.record_change(f"Created building {building.name}")
        self.reload_tree()
        for doc in self._mod_docs:
            index = next((i for i, entry in enumerate(doc.entries())
                          if entry.name.casefold() == building.name.casefold()),
                         None)
            if index is not None:
                self._select_entry(doc, index)
                break
        if self._problems_visible:
            self._validate()

    def _copy_to_mod(self) -> None:
        ref = self._copy_ref
        if ref is None:
            return
        selected = self._tree.selection()
        try:
            new_ref = self.service.copy_to_mod(ref)
        except OSError as exc:
            messagebox.showerror("ANKA", str(exc))
            return
        self._copy_ref = None
        self.reload_tree()
        if selected and selected[0].startswith("e::"):
            index = selected[0].split("::")[-1]
            iid = f"e::{new_ref.rel_file}::{index}"
        elif selected and selected[0].startswith("f::"):
            iid = f"f::{new_ref.rel_file}"
        else:
            iid = ""
        if iid and self._tree.exists(iid):
            self._tree.selection_set(iid)
            self._tree.see(iid)
            self._on_select()

    def rename_entry(self, doc, entry, new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name or new_name == entry.name:
            return
        old_name = entry.name
        if new_name.casefold() != old_name.casefold() and new_name.casefold() in {
                name.casefold() for name in self.known_names()}:
            messagebox.showerror("ANKA", self.t("focuses.err.duplicate_id"))
            return
        try:
            self.service.rename_entry(doc, entry, new_name)
        except ValueError as exc:
            messagebox.showerror("ANKA", str(exc))
            return
        # Carry mod-side localisation keys (name, description, plural).
        self.loc.rename(old_name, new_name)
        self.loc.rename_key(old_name + "_plural", new_name + "_plural")
        self.mark_dirty(doc)
        self.reload_tree()
        index = next((i for i, e in enumerate(doc.entries())
                      if e.name == new_name), None)
        self._select_entry(doc, index)

    def duplicate_entry(self, doc, entry) -> None:
        if doc is None or doc.ref.is_vanilla:
            return
        taken = {name.casefold() for name in self.known_names()}
        base = f"{entry.name}_copy"
        new_name = base
        while new_name.casefold() in taken:
            new_name += "_copy"
        try:
            clone = self.service.duplicate_entry(doc, entry, new_name)
        except ValueError as exc:
            messagebox.showerror("ANKA", str(exc))
            return
        self.mark_dirty(doc)
        self.reload_tree()
        index = next((i for i, e in enumerate(doc.entries())
                      if e.name == clone.name), None)
        self._select_entry(doc, index)

    def delete_entry(self, doc, entry) -> None:
        self.service.remove_entry(doc, entry)
        self.mark_dirty(doc)
        self._show_inspector(False)
        self.reload_tree(keep_selection=False)
        file_iid = f"f::{doc.ref.rel_file}"
        if self._tree.exists(file_iid):
            self._tree.selection_set(file_iid)

    def _delete_selected(self, _event=None) -> None:
        sel = self._tree.selection()
        if not sel:
            return
        payload = self._items.get(sel[0])
        if payload is None:
            return
        kind, doc_or_ref, index = payload
        if kind == "file":
            doc = doc_or_ref
            if not hasattr(doc, "entries") or doc.ref.is_vanilla:
                return
            filename = doc.ref.rel_file.rsplit("/", 1)[-1]
            if not messagebox.askyesno(
                    "ANKA", self.t("buildings.confirm_delete_file",
                                   file=filename)):
                return
            try:
                self.service.delete_file(doc.ref)
            except (OSError, ValueError) as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            self._dirty.discard(str(doc.ref.path))
            self._show_inspector(False)
            self.reload_tree(keep_selection=False)
            return
        if not hasattr(doc_or_ref, "entries") or doc_or_ref.ref.is_vanilla:
            return
        doc = doc_or_ref
        entries = doc.entries()
        if index < len(entries):
            entry = entries[index]
            if messagebox.askyesno("ANKA", self.t("buildings.confirm_delete",
                                                  name=entry.name)):
                self.delete_entry(doc, entry)

    # ----------------------------------------------------------- shared protocol
    def known_names(self) -> list[str]:
        names = [e.name for doc in self._mod_docs for e in doc.entries()]
        for ref in self._vanilla_refs:
            names.extend(ref.names)
        for name in self.service.buildings():
            if name not in names:
                names.append(name)
        return names

    def loc_get(self, key: str, language: str) -> str:
        return self.loc.get(key, language) or ""

    def loc_set(self, key: str, language: str, text: str) -> None:
        self.loc.set(key, language, text)

    def value_options(self, vtype: str) -> list[tuple[str, str]]:
        cached = self._value_options.get(vtype)
        if cached is not None:
            return cached
        opts: list[tuple[str, str]] = []
        if vtype == "modifier":
            from ..effects import ScriptCatalog
            for name, mod in sorted(ScriptCatalog.modifiers().items()):
                scopes = ", ".join(mod.scopes)
                opts.append((f"{name} · {scopes}" if scopes else name, name))
        self._value_options[vtype] = opts
        return opts

    # ---------------------------------------------------------------- validation
    def _validate(self) -> None:
        from ..effects import ScriptCatalog
        issues = self.service.validate(
            self._mod_docs,
            known_modifiers=ScriptCatalog.modifiers(),
            loc_has=lambda key: self.loc.has(key, self.loc_language),
            language=self.loc_language)
        self._problems.delete(*self._problems.get_children())
        errors = 0
        for i, issue in enumerate(sorted(issues, key=lambda x: x.severity)):
            if issue.severity == "error":
                errors += 1
            msg = self.t(f"buildings.issue.{issue.code}", detail=issue.detail)
            self._problems.insert("", "end", iid=str(i),
                                  values=("⛔" if issue.severity == "error"
                                          else "⚠", issue.subject, msg),
                                  tags=(issue.severity,))
        n = len(issues)
        label = f"⚠ {n}" if not errors else f"⛔ {errors} · ⚠ {n - errors}"
        self._btn_problems.configure(text=label)

    # ------------------------------------------------------------------ saving
    def mark_dirty(self, doc) -> None:
        if doc is not None:
            self._dirty.add(str(doc.ref.path))

    def save_all(self) -> None:
        self.inspector.flush_pending()
        for doc in self._mod_docs:
            key = str(doc.ref.path)
            if key in self._dirty:
                try:
                    self.service.save(doc)
                    self._dirty.discard(key)
                except Exception as exc:                  # noqa: BLE001
                    messagebox.showerror("ANKA", self.t("focuses.err.save",
                                                        error=str(exc)))
        self._validate()

    def on_leave(self) -> None:
        self.save_all()
