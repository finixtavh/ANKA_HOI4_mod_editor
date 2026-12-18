"""Decisions editor.

Layout: collapsible category→decision tree (left) · inspector (center/right) ·
collapsible problems panel (bottom). No canvas — decisions have no spatial layout.

The tree aggregates every mod file under ``common/decisions`` (a category may gain
decisions from several files); the vanilla checkbox adds base-game content read-only
(quick-scanned, parsed lazily on selection) with one-click "copy into mod". Edits mark
the owning document dirty; dirty documents are saved explicitly or on leave.
"""
from __future__ import annotations

from ...ui.widgets.progressive_tree import ProgressiveTree, progressive
from ...ui.widgets.tree_menu import bind_tree_delete

import tkinter as tk
from tkinter import messagebox, ttk

from ...services.decision_service import Decision, DecisionDocRef, DecisionService
from ..base import EditorModule, EditorRegistry
from ..common import BaseDialog, SinglePickDialog, TextPromptDialog
from .inspector import CategoryInspector, DecisionInspector


@EditorRegistry.register
class DecisionsEditor(EditorModule):
    id = "decisions"
    name_key = "editors.decisions.name"
    desc_key = "editors.decisions.desc"
    order = 60

    def __init__(self, context, services):
        super().__init__(context, services)
        self.service = DecisionService(context)
        self.resolver = context.sprites
        self.loc_language = {"ru": "russian"}.get(services.settings.current.language,
                                                  "english")
        self._resolver_ready = context.warm_sprites()
        self._mod_docs: list = []               # parsed mod decision documents
        self._dirty: set = set()                # document ids (paths)
        self._items: dict[str, tuple] = {}      # tree iid -> payload
        self._selection: tuple | None = None
        self._value_options: dict[str, list[tuple[str, str]]] = {}
        self.selected_category_name = ""

    # ------------------------------------------------------------------- build
    def build(self, parent) -> ttk.Widget:
        root = ttk.Frame(parent, style="TFrame")
        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)

        self._build_toolbar(root)
        self._build_list_panel(root)

        center = ttk.Frame(root, style="TFrame")
        center.grid(row=1, column=1, sticky="nsew")
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)
        self._insp_host = ttk.Frame(center, style="TFrame")
        self._insp_host.grid(row=0, column=0, sticky="nsew")
        self._insp_host.rowconfigure(0, weight=1)
        self._insp_host.columnconfigure(0, weight=1)
        self.decision_inspector = DecisionInspector(self._insp_host, self)
        self.decision_inspector.grid(row=0, column=0, sticky="nsew")
        self.category_inspector = CategoryInspector(self._insp_host, self)
        self.category_inspector.grid(row=0, column=0, sticky="nsew")
        self._placeholder = ttk.Label(self._insp_host,
                                      text=self.t("decisions.select_hint"),
                                      style="Muted.TLabel")
        self._placeholder.grid(row=0, column=0)
        self._show_inspector(None)

        self._build_problems(center)
        self.reload_tree()
        return root

    def resolver_ready(self) -> bool:
        return self._resolver_ready.is_set()

    def _build_toolbar(self, root) -> None:
        bar = ttk.Frame(root, style="TFrame")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._btn_list = ttk.Button(bar, text="☰ " + self.t("decisions.panel"),
                                    command=self._toggle_list)
        self._btn_list.pack(side="left")
        ttk.Button(bar, text="➕ " + self.t("decisions.new_decision"),
                   command=self._new_decision).pack(side="left", padx=4)
        ttk.Button(bar, text="🗂 " + self.t("decisions.new_category"),
                   command=self._new_category).pack(side="left", padx=2)
        ttk.Button(bar, text="💾 " + self.t("common.save"),
                   command=self.save_all).pack(side="left", padx=4)
        self._copy_btn = ttk.Button(bar, text="⧉ " + self.t("focuses.copy_to_mod"),
                                    command=self._copy_to_mod)
        self._btn_problems = ttk.Button(bar, text="⚠ 0", command=self._toggle_problems)
        self._btn_problems.pack(side="right")

    def _build_list_panel(self, root) -> None:
        panel = ttk.Frame(root, style="Card.TFrame", padding=10)
        panel.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        panel.rowconfigure(2, weight=1)
        panel.columnconfigure(0, weight=1)
        self._list_panel = panel
        self._list_visible = True
        self._grid_root = root
        root.columnconfigure(0, minsize=280)

        self._search = tk.StringVar()
        self._search.trace_add("write", lambda *_: self._refresh_tree())
        ttk.Entry(panel, textvariable=self._search).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self._vanilla = tk.BooleanVar(value=False)
        ttk.Checkbutton(panel, text=self.t("decisions.show_vanilla"),
                        style="Card.TCheckbutton", variable=self._vanilla,
                        command=self.reload_tree).grid(row=1, column=0, sticky="w",
                                                       pady=(0, 6))
        self._tree = ProgressiveTree(panel, show="tree", selectmode="browse")
        self._tree.grid(row=2, column=0, sticky="nsew")
        sb = ttk.Scrollbar(panel, orient="vertical", command=self._tree.yview)
        sb.grid(row=2, column=1, sticky="ns")
        self._tree.configure(yscrollcommand=sb.set)
        self._tree.tag_configure("vanilla", foreground=self.palette.text_muted)
        self._tree.tag_configure("category", font=("Segoe UI Semibold", 10))
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        bind_tree_delete(self._tree, self._delete_selected, select=self._on_select,
                         enabled=lambda row: row in self._items)

    def _build_problems(self, center) -> None:
        panel = ttk.Frame(center, style="Card.TFrame", padding=(8, 6))
        panel.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        panel.columnconfigure(0, weight=1)
        self._problems_panel = panel
        self._problems = ttk.Treeview(panel, columns=("sev", "subject", "msg"),
                                      show="headings", height=5)
        self._problems.heading("sev", text="!")
        self._problems.heading("subject", text=self.t("decisions.col.decision"))
        self._problems.heading("msg", text=self.t("focuses.col.problem"))
        self._problems.column("sev", width=30, anchor="center", stretch=False)
        self._problems.column("subject", width=240, stretch=False)
        self._problems.column("msg", width=400)
        self._problems.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(panel, orient="vertical", command=self._problems.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self._problems.configure(yscrollcommand=sb.set)
        self._problems.tag_configure("error", foreground=self.palette.danger)
        panel.grid_remove()
        self._problems_visible = False

    # ---------------------------------------------------------------- toggles
    def _toggle_list(self) -> None:
        self._list_visible = not self._list_visible
        if self._list_visible:
            self._grid_root.columnconfigure(0, minsize=280)
            self._list_panel.grid()
        else:
            # Drop the reserved column width too, or a 280px dead strip stays and
            # the inspector never claims the freed space.
            self._list_panel.grid_remove()
            self._grid_root.columnconfigure(0, minsize=0)

    def _toggle_problems(self) -> None:
        self._problems_visible = not self._problems_visible
        if self._problems_visible:
            self._validate()
            self._problems_panel.grid()
        else:
            self._problems_panel.grid_remove()

    # ------------------------------------------------------------------- tree
    def reload_tree(self, keep_selection: bool = False) -> None:
        selected = self._tree.selection() if keep_selection else ()
        self._category_cache = None
        self._mod_docs = [self.service.load(ref)
                          for ref in self.service.list_docs(False, "decisions")]
        self._vanilla_refs = ([r for r in self.service.list_docs(True, "decisions")
                               if r.is_vanilla] if self._vanilla.get() else [])
        # Defined categories must show up even with zero decisions in them —
        # otherwise a freshly created category would be invisible/unselectable.
        self._def_cats_mod = {name
                              for ref in self.service.list_docs(False, "categories")
                              for name in ref.categories}
        self._def_cats_vanilla = ({name
                                   for ref in self.service.list_docs(True, "categories")
                                   if ref.is_vanilla for name in ref.categories}
                                  if self._vanilla.get() else set())
        self._refresh_tree()
        if selected and self._tree.exists(selected[0]):
            self._tree.selection_set(selected[0])

    @progressive()
    def _refresh_tree(self) -> None:
        query = self._search.get().strip().lower()
        # Rebuilding must not collapse categories the user expanded.
        open_cats = {iid for iid in self._tree.get_children("")
                     if self._tree.item(iid, "open")}
        self._tree.delete(*self._tree.get_children())
        self._items.clear()

        # category -> [(payload, label, vanilla)], preserving mod-first order
        buckets: dict[str, list[tuple]] = {}
        for name in getattr(self, "_def_cats_mod", set()):
            buckets.setdefault(name, [])
        for doc in self._mod_docs:
            for d in doc.decisions():
                buckets.setdefault(d.category, []).append(
                    (("decision", doc.ref, d.id), d.id, False))
        for name in getattr(self, "_def_cats_vanilla", set()):
            buckets.setdefault(name, [])
        for ref in getattr(self, "_vanilla_refs", []):
            for cat, ids in ref.categories.items():
                for did in ids:
                    buckets.setdefault(cat, []).append(
                        (("decision", ref, did), did, True))

        for cat in sorted(buckets):
            rows = buckets[cat]
            if query:
                rows = [r for r in rows if query in r[1].lower()]
                if not rows and query not in cat.lower():
                    continue
            cat_iid = f"c::{cat}"
            label = self.service.name_of(cat, self.loc_language)
            text = cat if label == cat else f"{cat}  ·  {label}"
            self._tree.insert("", "end", iid=cat_iid, text=text,
                              open=bool(query) or cat_iid in open_cats,
                              tags=("category",))
            self._items[cat_iid] = ("category", cat)
            for payload, label, is_vanilla in rows:
                iid = f"d::{payload[1].rel_file}::{payload[2]}"
                if self._tree.exists(iid):
                    continue
                self._tree.insert(cat_iid, "end", iid=iid, text=label,
                                  tags=("vanilla",) if is_vanilla else ())
                self._items[iid] = payload

    def refresh_tree_labels(self) -> None:
        self._refresh_tree()

    def _on_select(self, _event=None) -> None:
        sel = self._tree.selection()
        if not sel:
            return
        payload = self._items.get(sel[0])
        if payload is None:
            return
        self._flush_inspectors()
        if payload[0] == "category":
            self.selected_category_name = payload[1]
            hit = self.service.find_category_def(payload[1])
            if hit is None:
                self._show_inspector("category")
                self.category_inspector.show(None, None, False)
            else:
                ref, cat = hit
                doc = self.service.load(ref)
                cat = doc.find_category(payload[1])
                self._show_inspector("category")
                self.category_inspector.show(doc, cat, not ref.is_vanilla)
                self._set_copy_btn(ref if ref.is_vanilla else None)
            return
        _kind, ref, did = payload
        doc = self.service.load(ref)
        decision = doc.find(did)
        self._show_inspector("decision" if decision is not None else None)
        if decision is not None:
            self.decision_inspector.show(doc, decision, not ref.is_vanilla)
        self._set_copy_btn(ref if ref.is_vanilla else None)

    def _set_copy_btn(self, vanilla_ref) -> None:
        self._copy_ref = vanilla_ref
        if vanilla_ref is not None:
            self._copy_btn.pack(side="left", padx=2)
        else:
            self._copy_btn.pack_forget()

    def _show_inspector(self, which: str | None) -> None:
        self.decision_inspector.grid_remove()
        self.category_inspector.grid_remove()
        self._placeholder.grid_remove()
        if which == "decision":
            self.decision_inspector.grid()
        elif which == "category":
            self.category_inspector.grid()
        else:
            self._placeholder.grid()

    def _flush_inspectors(self) -> None:
        self.decision_inspector.flush_pending()
        self.category_inspector.flush_pending()

    # ------------------------------------------------------------------ actions
    def _new_category(self) -> None:
        taken = set(self.service.category_names())

        def submit(name: str) -> None:
            self.service.create_category(name)
            self.reload_tree()
            iid = f"c::{name}"
            if self._tree.exists(iid):
                self._tree.selection_set(iid)
                self._tree.see(iid)

        TextPromptDialog(self._tree, self, self.t("decisions.new_category"),
                         self.t("decisions.category_id"), submit, taken=taken)

    def _new_decision(self) -> None:
        categories = self.service.category_names()
        if not categories:
            messagebox.showinfo("ANKA", self.t("decisions.no_categories"))
            return
        taken = set(self.known_ids())
        default_cat = self.selected_category_name or categories[0]
        choices = [(c, c) for c in categories]
        choices.sort(key=lambda cv: cv[0] != default_cat)
        base_options = [(f"{did}  ·  {cat}", did)
                        for did, cat in self._all_decision_ids()]

        def submit(did: str, category: str, base_id: str) -> None:
            doc = self.service.mod_target_doc(category)
            if base_id and (found := self.service.find_decision(base_id)) is not None:
                self._decision_from(doc, category, did, found[1])
            else:
                self.service.add_decision(doc, category, did)
            if all(d.ref.path != doc.ref.path for d in self._mod_docs):
                self._mod_docs.append(doc)
            self.mark_dirty(doc)
            self.save_all()
            self.reload_tree()
            iid = f"d::{doc.ref.rel_file}::{did}"
            if self._tree.exists(iid):
                self._tree.selection_set(iid)
                self._tree.see(iid)

        NewDecisionDialog(self._tree, self, submit, taken, choices, base_options)

    def _decision_from(self, doc, category: str, new_id: str, source) -> None:
        """Clone a decision into ``new_id`` and copy its localisation onto the new
        id's keys (english + the current UI language)."""
        src_key = source.name_key
        self.service.create_decision_from(doc, category, new_id, source)
        for lang in dict.fromkeys(("english", self.loc_language)):
            name = self.service.loc.get(src_key, lang)
            desc = self.service.loc.get(f"{src_key}_desc", lang)
            if name is not None or desc is not None:
                self.service.set_loc(new_id, lang, name, desc)

    def _all_decision_ids(self) -> list[tuple[str, str]]:
        """(id, category) of every decision (mod + vanilla) for the base picker."""
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for ref in self.service.list_docs(include_vanilla=True, kind="decisions"):
            for cat, ids in ref.categories.items():
                for did in ids:
                    if did not in seen:
                        seen.add(did)
                        out.append((did, cat))
        return sorted(out)

    def _copy_to_mod(self) -> None:
        ref = getattr(self, "_copy_ref", None)
        if ref is None:
            return
        selected = self._tree.selection()
        new_ref = self.service.copy_to_mod(ref)
        self.reload_tree()
        if selected:
            old = selected[0]
            if old.startswith("d::"):
                did = old.split("::")[-1]
                iid = f"d::{new_ref.rel_file}::{did}"
                if self._tree.exists(iid):
                    self._tree.selection_set(iid)
                    self._tree.see(iid)

    def rename_decision(self, decision: Decision, new_id: str) -> None:
        if new_id in set(self.known_ids()):
            messagebox.showerror("ANKA", self.t("focuses.err.duplicate_id"))
            return
        doc = self.decision_inspector.doc
        self.service.rename_decision(decision, new_id)
        self.mark_dirty(doc)
        self.reload_tree()
        iid = f"d::{doc.ref.rel_file}::{new_id}"
        if self._tree.exists(iid):
            self._tree.selection_set(iid)
            self._tree.see(iid)

    def duplicate_decision(self) -> None:
        insp = self.decision_inspector
        if insp.decision is None or insp.doc is None or insp.doc.ref.is_vanilla:
            return
        taken = set(self.known_ids())
        new_id = insp.decision.id + "_copy"
        while new_id in taken:
            new_id += "_copy"
        self.service.duplicate_decision(insp.doc, insp.decision, new_id)
        self.mark_dirty(insp.doc)
        self.reload_tree()
        iid = f"d::{insp.doc.ref.rel_file}::{new_id}"
        if self._tree.exists(iid):
            self._tree.selection_set(iid)
            self._tree.see(iid)         # also expands the parent category

    def delete_decision(self) -> None:
        insp = self.decision_inspector
        if insp.decision is None or insp.doc is None or insp.doc.ref.is_vanilla:
            return
        if not messagebox.askyesno("ANKA", self.t("decisions.confirm_delete",
                                                  name=insp.decision.id)):
            return
        category = insp.decision.category
        self.service.remove_decision(insp.doc, insp.decision)
        self.mark_dirty(insp.doc)
        self._show_inspector(None)
        self.reload_tree()
        # Keep the user's context: stay on the (still expanded) category.
        cat_iid = f"c::{category}"
        if self._tree.exists(cat_iid):
            self._tree.selection_set(cat_iid)
            self._tree.see(cat_iid)

    def delete_category(self) -> None:
        """Delete the selected category from the mod (definition + its mod decisions),
        after explicit confirmation. Vanilla categories are refused."""
        name = self.selected_category_name
        if not name:
            return
        in_mod_defs = name in getattr(self, "_def_cats_mod", set())
        count = self.service.count_mod_decisions(name)
        if not in_mod_defs and count == 0:
            messagebox.showinfo("ANKA", self.t("decisions.err.vanilla_category"))
            return
        if not messagebox.askyesno("ANKA", self.t("decisions.confirm_delete_category",
                                                  name=name, count=count)):
            return
        self._flush_inspectors()
        self.service.remove_category(name)   # saves every touched mod file itself
        self._show_inspector(None)
        self.reload_tree()
        self._validate()

    def _delete_selected(self, _event=None) -> None:
        """Delete key in the tree: route to decision/category deletion (both confirm)."""
        sel = self._tree.selection()
        if not sel:
            return
        payload = self._items.get(sel[0])
        if payload is None:
            return
        if payload[0] == "category":
            self.delete_category()
        else:
            insp = self.decision_inspector
            if insp.doc and insp.decision and (insp.doc.ref, insp.decision.id) == payload[1:]:
                self.delete_decision()

    def import_icon(self, path, decision: Decision, keep_size: bool = False) -> str | None:
        try:
            dds, _gfx = self.context.icons.add_decision_icon(path, decision.id,
                                                             resize=not keep_size)
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("focuses.err.icon", error=str(exc)))
            return None
        sprite = f"GFX_decision_{decision.id}"
        self.resolver.add(sprite, dds)
        return sprite

    def import_category_icon(self, path, category_name: str,
                             keep_size: bool = False) -> str | None:
        try:
            dds, _gfx = self.context.icons.add_decision_category_icon(
                path, category_name, resize=not keep_size)
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("focuses.err.icon", error=str(exc)))
            return None
        sprite = f"GFX_decision_category_{category_name}"
        self.resolver.add(sprite, dds)
        return sprite

    def import_category_picture(self, path, category_name: str) -> str | None:
        try:
            dds, _gfx = self.context.icons.add_decision_category_picture(
                path, category_name)
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("focuses.err.icon", error=str(exc)))
            return None
        sprite = f"GFX_decision_cat_{category_name}"
        self.resolver.add(sprite, dds)
        return sprite

    # ----------------------------------------------------------- shared protocol
    def known_ids(self) -> list[str]:
        ids = [d.id for doc in self._mod_docs for d in doc.decisions()]
        for ref in getattr(self, "_vanilla_refs", []):
            for cat_ids in ref.categories.values():
                ids.extend(cat_ids)
        return ids

    def category_options(self) -> list[str]:
        if getattr(self, "_category_cache", None) is None:
            self._category_cache = self.service.category_names()
        return self._category_cache

    def custom_cost_keys(self) -> list[str]:
        """Existing ``custom_cost_text`` loc keys used by the mod's decisions —
        offered when picking a key for a decision's custom cost."""
        keys: set[str] = set()
        for doc in self._mod_docs:
            for d in doc.decisions():
                value = d.get_raw("custom_cost_text")
                if value:
                    keys.add(value)
        return sorted(keys)

    def loc_get(self, key: str, language: str) -> str:
        value = self.service.name_of(key, language)
        return "" if value == key else value

    def loc_set(self, key: str, language: str, text: str) -> None:
        self.service.set_loc(key, language, text, None)

    def value_options(self, vtype: str) -> list[tuple[str, str]]:
        if vtype == "event":
            # never cached: events are created/renamed during the session
            from ...services.event_service import EventService
            if getattr(self, "_event_service", None) is None:
                self._event_service = EventService(self.context)
            return self._event_service.event_options()
        cached = self._value_options.get(vtype)
        if cached is not None:
            return cached
        opts: list[tuple[str, str]] = []
        if vtype == "country":
            from ...services.country_service import CountryService
            for ref in CountryService(self.context).list_tags(include_vanilla=True):
                opts.append((f"{ref.tag} · {ref.name}", ref.tag))
        elif vtype == "state":
            from ...services.state_service import StateService
            for st in StateService(self.context).list_states():
                opts.append((f"{st.id} · {st.name}", str(st.id)))
        elif vtype == "idea":
            from ...services.idea_service import IdeaService
            for idea in IdeaService(self.context).list_ideas():
                opts.append((f"{idea.id} · {idea.category}", idea.id))
        elif vtype == "focus":
            from ...services.focus_service import FocusService
            for fid in FocusService(self.context).focus_ids():
                opts.append((fid, fid))
        elif vtype == "modifier":
            from ..effects import ScriptCatalog
            for name, mod in sorted(ScriptCatalog.modifiers().items()):
                scopes = ", ".join(mod.scopes)
                opts.append((f"{name} · {scopes}" if scopes else name, name))
        elif vtype == "scripted_gui":
            from ...services.scripted_gui_service import ScriptedGuiService
            seen: set[str] = set()
            for ref in ScriptedGuiService(self.context).list_docs(include_vanilla=True):
                seen.update(ref.names)
            opts = [(n, n) for n in sorted(seen)]
        self._value_options[vtype] = opts
        return opts

    # ---------------------------------------------------------------- validation
    def _validate(self) -> None:
        sprite_exists = ((lambda s: self.resolver.resolve(s) is not None)
                         if self.resolver_ready() else None)
        issues = self.service.validate(self._mod_docs, language=self.loc_language,
                                       sprite_exists=sprite_exists)
        self._problems.delete(*self._problems.get_children())
        errors = 0
        for i, issue in enumerate(sorted(issues, key=lambda i: i.severity)):
            if issue.severity == "error":
                errors += 1
            msg = self.t(f"decisions.issue.{issue.code}", detail=issue.detail)
            self._problems.insert("", "end", iid=str(i),
                                  values=("⛔" if issue.severity == "error" else "⚠",
                                          issue.subject, msg),
                                  tags=(issue.severity,))
        label = f"⚠ {len(issues)}" if not errors else f"⛔ {errors} · ⚠ {len(issues) - errors}"
        self._btn_problems.configure(text=label)

    # ------------------------------------------------------------------ saving
    def mark_dirty(self, doc) -> None:
        if doc is not None:
            self._dirty.add(doc.ref.path)

    def save_all(self) -> None:
        self._flush_inspectors()
        for doc in self._mod_docs:
            if doc.ref.path in self._dirty:
                try:
                    self.service.save(doc)
                    self._dirty.discard(doc.ref.path)
                except Exception as exc:
                    messagebox.showerror("ANKA", self.t("focuses.err.save",
                                                        error=str(exc)))
        # category documents are edited through their own inspector
        cat_doc = self.category_inspector.doc
        if cat_doc is not None and cat_doc.ref.path in self._dirty:
            try:
                self.service.save(cat_doc)
                self._dirty.discard(cat_doc.ref.path)
            except Exception as exc:
                messagebox.showerror("ANKA", self.t("focuses.err.save", error=str(exc)))
        self._validate()

    def on_leave(self) -> None:
        self.save_all()


class NewDecisionDialog(BaseDialog):
    """New-decision form: id, category, and an optional *base decision* to clone.

    Picking a base copies that decision's whole block; the new id gets its own,
    fresh localisation keys (the source's ``name =`` override is dropped)."""

    def __init__(self, master, editor, on_submit, taken: set[str],
                 categories: list[tuple[str, str]],
                 base_options: list[tuple[str, str]]):
        super().__init__(master, editor, editor.t("decisions.new_decision"), (440, 300))
        self._on_submit = on_submit
        self._taken = taken
        self._categories = categories
        self._base_options = base_options
        self._base_id = ""
        import re
        self._id_re = re.compile(r"^\w+$")
        t = self.t

        body = ttk.Frame(self, style="Card.TFrame", padding=14)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.columnconfigure(0, weight=1)

        ttk.Label(body, text=t("decisions.decision_id"), style="Card.TLabel").grid(
            row=0, column=0, sticky="w")
        self._id_var = tk.StringVar()
        entry = ttk.Entry(body, textvariable=self._id_var)
        entry.grid(row=1, column=0, sticky="ew", pady=(4, 8))
        entry.focus_set()
        entry.bind("<Return>", lambda e: self._submit())

        ttk.Label(body, text=t("decisions.category"), style="CardMuted.TLabel").grid(
            row=2, column=0, sticky="w")
        self._cat = ttk.Combobox(body, state="readonly",
                                 values=[label for _v, label in categories])
        self._cat.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        self._cat.current(0)

        ttk.Label(body, text=t("common.base_on"), style="CardMuted.TLabel").grid(
            row=4, column=0, sticky="w")
        base_row = ttk.Frame(body, style="Card.TFrame")
        base_row.grid(row=5, column=0, sticky="ew", pady=(2, 8))
        base_row.columnconfigure(0, weight=1)
        self._base_label = ttk.Label(base_row, text=t("common.base_none"),
                                     style="Card.TLabel")
        self._base_label.grid(row=0, column=0, sticky="w")
        ttk.Button(base_row, text=t("common.choose"), width=10,
                   command=self._pick_base).grid(row=0, column=1, padx=(6, 0))
        ttk.Button(base_row, text="✕", width=2,
                   command=lambda: self._set_base("")).grid(row=0, column=2, padx=(4, 0))

        self._error = ttk.Label(body, text="", style="CardMuted.TLabel",
                                foreground=self.palette.danger)
        self._error.grid(row=6, column=0, sticky="w")
        self.buttons_row(body, t("common.add")).grid(row=7, column=0, sticky="ew")

    def _pick_base(self) -> None:
        SinglePickDialog(self, self.editor, self.t("common.base_on"),
                         self._base_options, self._set_base, current=self._base_id)

    def _set_base(self, value: str) -> None:
        self._base_id = value
        self._base_label.configure(text=value or self.t("common.base_none"))

    def _submit(self) -> None:
        did = self._id_var.get().strip()
        if not self._id_re.match(did):
            self._error.configure(text=self.t("focuses.err.bad_id"))
            return
        if did in self._taken:
            self._error.configure(text=self.t("focuses.err.duplicate_id"))
            return
        category = self._categories[self._cat.current()][0]
        base_id = self._base_id
        self.destroy()
        self._on_submit(did, category, base_id)
