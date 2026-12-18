"""Technologies editor.

Layout: collapsible folder list (left) · toolbar + canvas + collapsible problems
panel (center) · inspector (right). The editor orchestrates `TechnologyService`
(model/IO over ``common/technologies`` + ``technology_tags``), `TechGuiService`
(per-folder pixel layout from the interface ``.gui`` files) and `TechCanvas`.

Unlike the focuses editor a folder view spans *many* documents (vanilla splits
folders across files and paths cross file boundaries), so the editor tracks a set
of open documents: techs from vanilla files render read-only (copy-to-mod
override per file), techs from mod files are editable in place. Undo snapshots
every document a command touched.
"""
from __future__ import annotations

from ...ui.widgets.background_read import BackgroundRead
from ...ui.widgets.progressive_tree import ProgressiveTree, progressive

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from ...core.pdx import dumps
from ...services.interface_service import InterfaceService
from ...services.tech_gui_service import FolderView, TechGuiService
from ...services.technology_service import (
    TechDocRef,
    TechDocument,
    Technology,
    TechnologyService,
)
from ...ui.widgets.tooltip import attach_help
from ..base import EditorModule, EditorRegistry
from ..common import TextPromptDialog
from ..common.commands import Command, CommandStack
from .canvas import (
    LINK_DEP,
    LINK_PATH,
    LINK_PATH_IGNORED,
    LINK_XOR,
    ZOOM_STEPS,
    CanvasModel,
    CanvasNode,
    TechCanvas,
)

DEFAULT_TECH_FILE = "technologies.txt"


class _SnapshotCommand(Command):
    """Undo/redo one mutation by swapping the serialized text of every document
    the command touched (techs and their references may span several files)."""

    label_key = "technologies.cmd.edit"

    def __init__(self, entries: list[tuple[TechDocRef, str, str]]):
        self.entries = entries               # (ref, before, after)

    def undo(self, editor) -> None:
        editor._restore_snapshot([(r, b) for r, b, _a in self.entries])

    def redo(self, editor) -> None:
        editor._restore_snapshot([(r, a) for r, _b, a in self.entries])


@EditorRegistry.register
class TechnologiesEditor(EditorModule):
    id = "technologies"
    name_key = "editors.technologies.name"
    desc_key = "editors.technologies.desc"
    order = 95

    def __init__(self, context, services):
        super().__init__(context, services)
        self.service = TechnologyService(context)
        self.interface = InterfaceService(context)
        self.gui = TechGuiService(context, self.interface, self.service)
        self.loc_language = {"ru": "russian"}.get(services.settings.current.language,
                                                  "english")
        self._folder_id: str | None = None
        self._folder_view: FolderView | None = None
        self._techs: list[tuple[TechDocRef, Technology]] = []
        self._docs: dict[Path, tuple[TechDocRef, TechDocument]] = {}
        self._dirty: set[Path] = set()
        self._issues_by_tech: dict[str, str] = {}
        self._menu: tk.Menu | None = None
        self._target_ref: TechDocRef | None = None      # where new techs go
        self._gui_autogen_failed: set[str] = set()      # folders whose GUI autogen failed
        # Undo/redo — multi-document snapshot history.
        self._history = CommandStack(limit=60)
        self._baselines: dict[Path, str] = {}
        self._restoring = False
        self._equipment_tab = None
        self._tree_built = False
        self._views = {}
        self._layout_loading = False
        self._folder_counts = {}
        self._count_job = None
        self._resolver_ready = context.warm_sprites()

    def resolver_ready(self) -> bool:
        return self._resolver_ready.is_set()

    # ------------------------------------------------------------------- build
    def build(self, parent) -> ttk.Widget:
        self._nb = ttk.Notebook(parent)
        self._pages: dict[str, ttk.Frame] = {}
        for key in ("tree", "equipment"):
            page = ttk.Frame(self._nb, style="TFrame", padding=(0, 8, 0, 0))
            page.rowconfigure(0, weight=1)
            page.columnconfigure(0, weight=1)
            self._nb.add(page, text=self.t(f"technologies.tab.{key}"))
            self._pages[key] = page
        self._nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self._build_tab("tree")
        return self._nb

    def _on_tab_changed(self, _event=None) -> None:
        index = self._nb.index(self._nb.select())
        key = ("tree", "equipment")[index]
        if self._tree_built:
            self.inspector.flush_pending()
        if self._equipment_tab is not None:
            self._equipment_tab.flush_pending()
        self._build_tab(key)

    def _build_tab(self, key: str) -> None:
        if key == "equipment":
            if self._equipment_tab is None:
                from .equipment_tab import EquipmentTab
                self._equipment_tab = EquipmentTab(self._pages[key], self)
                self._equipment_tab.grid(row=0, column=0, sticky="nsew")
            return
        if not self._tree_built:
            self._tree_built = True
            self._build_tree_tab(self._pages[key])

    def _build_tree_tab(self, parent) -> None:
        root = ttk.Frame(parent, style="TFrame")
        root.grid(row=0, column=0, sticky="nsew")
        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)

        self._build_toolbar(root)
        self._build_folder_panel(root)

        center = ttk.Frame(root, style="TFrame")
        center.grid(row=1, column=1, sticky="nsew")
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)
        self.canvas = TechCanvas(
            center, self.palette,
            resolve_icon=self.interface.resolver().resolve,
            on_select=self._on_select,
            on_move=self._on_move,
            on_create=self._on_create,
            on_link=self._on_link,
            on_context=self._on_context,
            on_delete=self._delete_selected,
            on_link_end=lambda: None,
            on_gridbox_move=self._on_gridbox_move,
            link_hints={
                LINK_PATH: self.t("technologies.link_status.path"),
                LINK_DEP: self.t("technologies.link_status.dep"),
                LINK_XOR: self.t("technologies.link_status.xor"),
                "single": self.t("technologies.link_status.path"),
            },
            icons_ready=self.resolver_ready,
            icon_frames=self.icon_frames,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        from ...ui.hotkeys import bind_ctrl, bind_local_history
        for widget in (self.canvas.canvas, self._folders_list):
            bind_local_history(widget, self.undo, self.redo)
        for letter, action in (("c", self.copy_selection),
                               ("v", self.paste_clipboard),
                               ("d", self.duplicate_selection)):
            bind_ctrl(self.canvas.canvas, letter,
                      lambda e, a=action: (a(), "break")[1])
        self._folders_list.bind(
            "<Delete>", lambda e: (self._delete_selected_folder(), "break")[1])
        self._build_problems(center)

        side = ttk.Frame(root, style="TFrame")
        side.grid(row=1, column=2, sticky="nsew", padx=(10, 0))
        side.rowconfigure(0, weight=1)
        self._inspector_panel = side
        from .inspector import TechInspector
        self.inspector = TechInspector(side, self)
        self.inspector.grid(row=0, column=0, sticky="nsew")
        side.columnconfigure(0, minsize=340)

        self._load_initial_layout()

    def _build_toolbar(self, root) -> None:
        bar = ttk.Frame(root, style="TFrame")
        bar.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))

        self._btn_folders = ttk.Button(bar, text="☰ " + self.t("technologies.panel.folders"),
                                       command=self._toggle_folders)
        self._btn_folders.pack(side="left")
        self._folder_label = ttk.Label(bar, text="—", style="Muted.TLabel")
        self._folder_label.pack(side="left", padx=12)

        b_add = ttk.Button(bar, text="➕ " + self.t("technologies.add_tech"),
                           command=self._add_tech_toolbar)
        b_add.pack(side="left", padx=2)
        b_tags = ttk.Button(bar, text="🏷 " + self.t("technologies.tags.title"),
                            command=self._open_tags)
        b_tags.pack(side="left", padx=2)
        attach_help(b_add, self.t, "technologies.add_tech", self.palette)
        attach_help(b_tags, self.t, "technologies.tags", self.palette)
        attach_help(self._btn_folders, self.t, "technologies.folders", self.palette)
        from ...services.doctrine_service import DoctrineService
        if DoctrineService(self.context).exists():
            b_doc = ttk.Button(bar, text="🎖 " + self.t("technologies.doctrines.title"),
                               command=self._open_doctrines)
            b_doc.pack(side="left", padx=2)
            attach_help(b_doc, self.t, "technologies.doctrines", self.palette)
        self._undo_btn = ttk.Button(bar, text="↶", width=3, command=self.undo,
                                    state="disabled")
        self._undo_btn.pack(side="left", padx=(6, 1))
        self._redo_btn = ttk.Button(bar, text="↷", width=3, command=self.redo,
                                    state="disabled")
        self._redo_btn.pack(side="left", padx=1)
        ttk.Button(bar, text="💾 " + self.t("common.save"),
                   command=self._save).pack(side="left", padx=2)

        self._btn_inspector = ttk.Button(
            bar, text=self.t("technologies.panel.inspector") + " ▸",
            command=self._toggle_inspector)
        self._btn_inspector.pack(side="right")
        attach_help(self._btn_inspector, self.t, "technologies.inspector",
                    self.palette)
        self._btn_problems = ttk.Button(bar, text="⚠ 0", command=self._toggle_problems)
        self._btn_problems.pack(side="right", padx=4)

        ttk.Button(bar, text="－", width=3, command=lambda: self._zoom(-1)).pack(
            side="right", padx=(8, 0))
        self._zoom_label = ttk.Label(bar, text="100%", style="Muted.TLabel", width=5,
                                     anchor="center")
        self._zoom_label.pack(side="right")
        ttk.Button(bar, text="＋", width=3, command=lambda: self._zoom(1)).pack(side="right")

        self._layout_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text=self.t("technologies.layout_mode"),
                        variable=self._layout_var,
                        command=self._toggle_layout_mode).pack(side="right", padx=10)
        self._boxes_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text=self.t("technologies.gridboxes"),
                        variable=self._boxes_var,
                        command=lambda: self.canvas.set_boxes(self._boxes_var.get())
                        ).pack(side="right", padx=(10, 0))

    def _build_folder_panel(self, root) -> None:
        panel = ttk.Frame(root, style="Card.TFrame", padding=10)
        panel.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        panel.rowconfigure(1, weight=1)
        panel.columnconfigure(0, weight=1)
        self._folders_panel = panel

        self._search = tk.StringVar()
        self._search.trace_add("write", lambda *_: self._refresh_folders())
        ttk.Entry(panel, textvariable=self._search).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self._folders_list = ProgressiveTree(
            panel, columns=("ledger", "count"), show="tree headings",
            selectmode="browse")
        self._folders_list.heading("#0", text=self.t("technologies.col.folder"))
        self._folders_list.heading("ledger", text=self.t("technologies.col.ledger"))
        self._folders_list.heading("count", text="#")
        self._folders_list.column("#0", width=170)
        self._folders_list.column("ledger", width=62, anchor="center")
        self._folders_list.column("count", width=42, anchor="e")
        self._folders_list.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(panel, orient="vertical", command=self._folders_list.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self._folders_list.configure(yscrollcommand=sb.set)
        self._folders_list.tag_configure("nogui", foreground=self.palette.danger)
        self._folders_list.tag_configure("doctrine", foreground="#b08a3e")
        self._folders_list.bind("<<TreeviewSelect>>", self._on_pick_folder)
        self._folders_list.bind("<ButtonRelease-1>", self._on_folder_click)
        self._folders_list.bind("<Button-3>", self._folder_context)
        self._folders_list.bind("<Destroy>", self._stop_folder_counts, add=True)

        btns = ttk.Frame(panel, style="Card.TFrame")
        btns.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        btns.columnconfigure(0, weight=1)
        self._new_folder_btn = ttk.Button(
            btns, text="➕ " + self.t("technologies.new_folder"),
            style="Accent.TButton", command=self._new_folder)
        self._new_folder_btn.grid(row=0, column=0, sticky="ew")
        attach_help(self._new_folder_btn, self.t, "technologies.new_folder",
                    self.palette)
        attach_help(self._folders_list, self.t, "technologies.folders",
                    self.palette)

    def _build_problems(self, center) -> None:
        panel = ttk.Frame(center, style="Card.TFrame", padding=(8, 6))
        panel.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        panel.columnconfigure(0, weight=1)
        self._problems_panel = panel
        self._problems = ttk.Treeview(panel, columns=("sev", "tech", "msg"),
                                      show="headings", height=5)
        self._problems.heading("sev", text="!")
        self._problems.heading("tech", text=self.t("technologies.col.tech"))
        self._problems.heading("msg", text=self.t("technologies.col.problem"))
        self._problems.column("sev", width=30, anchor="center", stretch=False)
        self._problems.column("tech", width=230, stretch=False)
        self._problems.column("msg", width=400)
        self._problems.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(panel, orient="vertical", command=self._problems.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self._problems.configure(yscrollcommand=sb.set)
        self._problems.tag_configure("error", foreground=self.palette.danger)
        self._problems.bind("<Double-1>", self._jump_to_problem)
        panel.grid_remove()
        self._problems_visible = False

    # ------------------------------------------------------------- panel toggles
    def _toggle_folders(self) -> None:
        self._folders_visible = not getattr(self, "_folders_visible", True)
        if self._folders_visible:
            self._folders_panel.grid()
        else:
            self._folders_panel.grid_remove()

    def _toggle_inspector(self) -> None:
        self._inspector_visible = not getattr(self, "_inspector_visible", True)
        if self._inspector_visible:
            self._inspector_panel.grid()
            self._btn_inspector.configure(
                text=self.t("technologies.panel.inspector") + " ▸")
        else:
            self._inspector_panel.grid_remove()
            self._btn_inspector.configure(
                text="◂ " + self.t("technologies.panel.inspector"))

    def _toggle_problems(self) -> None:
        self._problems_visible = not self._problems_visible
        if self._problems_visible:
            self._problems_panel.grid()
        else:
            self._problems_panel.grid_remove()

    def _toggle_layout_mode(self) -> None:
        self.canvas.model.layout_mode = self._layout_var.get()
        self.canvas.render()

    def _zoom(self, direction: int) -> None:
        steps = list(ZOOM_STEPS)
        idx = min(range(len(steps)), key=lambda i: abs(steps[i] - self.canvas.zoom))
        idx = max(0, min(idx + direction, len(steps) - 1))
        self.canvas.set_zoom(steps[idx])
        self._zoom_label.configure(text=f"{round(steps[idx] * 100)}%")

    # --------------------------------------------------------------- folder list
    def _load_initial_layout(self):
        self._layout_loading = True
        self._folder_label.configure(text=self.t("common.loading"))
        self._new_folder_btn.state(["disabled"])
        BackgroundRead(self._folders_list, self.gui.folder_views,
                       self._initial_layout_ready, self._initial_layout_failed)

    def _initial_layout_ready(self, views):
        self._layout_loading = False
        self._new_folder_btn.state(["!disabled"])
        self._folder_label.configure(text="—")
        self._views = views
        self._refresh_folders()
        self._count_folders()

    def _initial_layout_failed(self, error):
        self._initial_layout_ready({})
        self._folder_label.configure(text=str(error))

    def _reload_folders(self) -> None:
        self.gui.invalidate()
        self._views = self.gui.folder_views(refresh=True)
        self._refresh_folders()
        self._count_folders()

    @progressive("_folders_list")
    def _refresh_folders(self) -> None:
        query = self._search.get().strip().lower()
        self._folders_list.delete(*self._folders_list.get_children())
        for folder_id, view in self._views.items():
            name = self.service.loc_get(folder_id, self.loc_language) or folder_id
            if query and query not in folder_id.lower() and query not in name.lower():
                continue
            tags = []
            if view.definition.doctrine:
                tags.append("doctrine")
            if not view.has_gui:
                tags.append("nogui")
            label = folder_id if name == folder_id else f"{folder_id} · {name}"
            self._folders_list.insert(
                "", "end", iid=folder_id, text=label,
                lazy_values=lambda fid=folder_id, ledger=view.definition.ledger: (
                    ledger, self._folder_counts.get(fid, "—")),
                tags=tuple(tags))

    def _stop_folder_counts(self, _event=None):
        if self._count_job is not None:
            self._folders_list.after_cancel(self._count_job)
            self._count_job = None

    def _count_folders(self):
        """Warm tech documents a file at a time without blocking folder search."""
        self._stop_folder_counts()
        refs = iter(self.service.list_docs(include_vanilla=True))
        counts = {}

        def count_next():
            self._count_job = None
            ref = next(refs, None)
            if ref is None:
                self._folder_counts = dict.fromkeys(self._views, 0) | counts
                for iid in self._folders_list.get_children():
                    self._folders_list.set(iid, "count", self._folder_counts.get(iid, 0))
                return
            try:
                doc = self.service.load(ref)
            except Exception:
                pass
            else:
                for tech in doc.techs:
                    for folder in tech.folders:
                        counts[folder.name] = counts.get(folder.name, 0) + 1
            self._count_job = self._folders_list.after(12, count_next)

        self._count_job = self._folders_list.after(12, count_next)
    def _folder_context(self, event) -> None:
        row = self._folders_list.identify_row(event.y)
        if not row:
            return
        self._folders_list.selection_set(row)
        view = self._views.get(row)
        if view is None:
            return
        if self._menu is not None:
            self._menu.destroy()
        menu = tk.Menu(self._folders_list, **self._menu_colors())
        self._menu = menu
        if not view.has_gui:
            menu.add_command(
                label="🛠 " + self.t("technologies.generate_folder_gui"),
                command=lambda: self._generate_folder_gui(row))
        vanilla_refs = self._vanilla_refs_for(row)
        if vanilla_refs:
            menu.add_command(
                label=("⧉ " + self.t("technologies.copy_folder_to_mod",
                                     count=len(vanilla_refs))),
                command=lambda: self._copy_folder_to_mod(row))
        menu.add_command(label="🏷 " + self.t("technologies.tags.title"),
                         command=self._open_tags)
        fdef = self.service.folders().get(row)
        if fdef is not None and not fdef.is_vanilla:
            menu.add_separator()
            menu.add_command(label="🗑 " + self.t("technologies.delete_folder"),
                             command=lambda: self._delete_folder(row))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _generate_folder_gui(self, folder_id: str) -> None:
        """Give an existing folder (e.g. a vanilla dummy doctrine container) a
        working GUI skeleton cloned from a template folder."""
        view = self._views.get(folder_id)
        if view is None:
            return
        if not messagebox.askyesno("ANKA", self.t(
                "technologies.confirm_generate_gui", folder=folder_id)):
            return
        try:
            self.gui.create_folder_gui(folder_id,
                                       doctrine=view.definition.doctrine,
                                       template_folder="infantry_folder")
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("technologies.err.save",
                                                error=str(exc)))
            return
        self._reload_folders()
        self._folders_list.selection_set(folder_id)
        self.open_folder(folder_id)

    def _on_pick_folder(self, _event=None) -> None:
        sel = self._folders_list.selection()
        if not sel:
            return
        if sel[0] in self._views and sel[0] != self._folder_id:
            self.open_folder(sel[0])

    def _on_folder_click(self, event) -> None:
        """Clicking the already-open folder re-shows its properties. Needed
        because <<TreeviewSelect>> does not fire when the selection is
        unchanged — after inspecting a tech, re-clicking the folder row looked
        like 'the folder properties editor does not open'."""
        row = self._folders_list.identify_row(event.y)
        if row and row == self._folder_id:
            self.inspector.show_folder(self._folder_view)

    def open_folder(self, folder_id: str) -> None:
        self._folder_id = folder_id
        self._folder_view = self._views.get(folder_id)
        self._ensure_folder_gui(folder_id)
        label = folder_id
        if self._folder_view is not None and not self._folder_view.has_gui:
            label += "  ⚠ " + self.t("technologies.no_gui")
        self._folder_label.configure(text=label)
        self.inspector.show_folder(self._folder_view)
        self.refresh_canvas(keep_view=False)
        self._validate()

    def _ensure_folder_gui(self, folder_id: str) -> None:
        """A folder without a .gui container can't lay out its techs — generate
        the skeleton automatically on first open (the context-menu command
        remains for regenerating). Failures are remembered so a broken template
        doesn't retrigger on every click."""
        view = self._folder_view
        if view is None or view.has_gui or folder_id in self._gui_autogen_failed:
            return
        try:
            self.gui.create_folder_gui(folder_id,
                                       doctrine=view.definition.doctrine,
                                       template_folder="infantry_folder")
        except Exception:
            self._gui_autogen_failed.add(folder_id)
            return
        self._views = self.gui.folder_views(refresh=True)
        self._folder_view = self._views.get(folder_id)
        self._refresh_folders()               # drop the red "no gui" mark
        if self._folders_list.exists(folder_id):
            self._folders_list.selection_set(folder_id)

    # ---------------------------------------------------------------- model → view
    def _load_doc(self, ref: TechDocRef) -> TechDocument:
        doc = self.service.load(ref)
        self._docs[ref.path] = (ref, doc)
        self._baselines.setdefault(ref.path, dumps(doc.root))
        return doc

    def _find(self, tid: str) -> tuple[TechDocRef, TechDocument, Technology] | None:
        for ref, tech in self._techs:
            if tech.id == tid:
                doc = self._docs.get(ref.path)
                if doc is None:
                    return ref, self._load_doc(ref), tech
                return ref, doc[1], tech
        return None

    def _editable(self, ref: TechDocRef) -> bool:
        return not ref.is_vanilla

    def refresh_canvas(self, keep_view: bool = True) -> None:
        folder_id = self._folder_id
        view = self._folder_view
        if folder_id is None or view is None:
            self.canvas.set_model(CanvasModel(), keep_view=False)
            return
        self._techs = self.service.techs_in_folder(folder_id)
        for ref, _tech in self._techs:
            if ref.path not in self._docs:
                self._load_doc(ref)
        assignment = self._assignment = self.gui.assign_gridboxes(folder_id,
                                                                  self._techs)
        in_folder = {t.id for _r, t in self._techs}

        nodes: list[CanvasNode] = []
        links: list[tuple[str, str, str, str]] = []
        xor_pairs: set[frozenset[str]] = set()
        for ref, tech in self._techs:
            doc = self._docs[ref.path][1]
            fa = tech.folder_in(folder_id)
            if fa is None:
                continue
            cell = fa.cell(doc.consts)
            gb_name = assignment.by_tech.get(tech.id, "")
            gb = view.gridboxes.get(gb_name)
            if gb is not None:
                px = gb.cell_to_px(cell)
            else:
                px = (cell[0] * 70.0, cell[1] * 70.0)     # unresolved fallback
            # Squares are the default look: only techs that unlock equipment
            # (or force the flag off) use the wide item box. Civilian-ledger
            # folders (industry/electronics style) are square across the board,
            # matching the game's rendering.
            civilian = (view.definition.ledger or "").lower() == "civilian"
            small = (tech.get_flag("force_use_small_tech_layout")
                     or civilian
                     or (not tech.enable_equipments
                         and not tech.enable_equipment_modules))
            nodes.append(CanvasNode(
                tid=tech.id, px=px, cell=cell, gridbox=gb_name,
                icon=f"GFX_{tech.id}_medium",
                name=self.service.tech_name(tech.id, self.loc_language, tech),
                small=small, doctrine=tech.doctrine,
                editable=self._editable(ref),
                has_issues=tech.id in self._issues_by_tech,
                sub_count=len(tech.sub_technologies)))
            for path in tech.paths:
                target = path.leads_to_tech
                if target in in_folder:
                    kind = LINK_PATH_IGNORED if path.ignore_for_layout else LINK_PATH
                    coeff = path.research_cost_coeff
                    label = (f"×{coeff:g}" if coeff is not None and coeff != 1 else "")
                    links.append((target, tech.id, kind, label))
            for dep in tech.dependencies:
                if dep in in_folder:
                    links.append((tech.id, dep, LINK_DEP, ""))
            for other in tech.xor:
                if other in in_folder:
                    xor_pairs.add(frozenset((tech.id, other)))
        for pair in xor_pairs:
            if len(pair) == 2:
                a, b = sorted(pair)
                links.append((a, b, LINK_XOR, ""))

        from ...services.tech_gui_service import TextLabel
        selection = list(self.canvas.selection)
        model = CanvasModel(
            nodes=nodes, links=links, gridboxes=dict(view.gridboxes),
            labels=[TextLabel(name=lb.name, pos=lb.pos,
                              text=self._label_text(lb.text), font=lb.font)
                    for lb in view.labels],
            item=view.item, small_item=view.small_item,
            layout_mode=self._layout_var.get())
        self.canvas.set_model(model, keep_view=keep_view)
        self.canvas.set_selection(selection)

    def _label_text(self, key: str) -> str:
        value = self.service.loc_get(key, self.loc_language)
        return value if value is not None else key

    # -------------------------------------------------------------- canvas events
    def _on_select(self, tids: list[str]) -> None:
        if not tids:
            self.inspector.show(None)
            return
        found = self._find(tids[0])
        if found is None:
            self.inspector.show(None)
            return
        ref, doc, tech = found
        self.inspector.show(tech, doc=doc, editable=self._editable(ref))

    def _on_move(self, tids: list[str], delta: tuple[int, int]) -> None:
        if self._folder_id is None:
            return
        touched: list[TechDocument] = []
        for tid in tids:
            found = self._find(tid)
            if found is None:
                continue
            ref, doc, tech = found
            if not self._editable(ref):
                continue
            fa = tech.folder_in(self._folder_id)
            if fa is None:
                continue
            x, y = fa.cell(doc.consts)
            fa.set_cell(x + delta[0], y + delta[1], doc)
            touched.append(doc)
        if touched:
            self.mark_dirty(touched)
            self.refresh_canvas()
            self._validate()
            self.inspector.refresh()

    def _on_gridbox_move(self, name: str, delta: tuple[float, float]) -> None:
        view = self._folder_view
        if view is None or name not in view.gridboxes:
            return
        gb = view.gridboxes[name]
        gui_ref = view.gui_ref
        if gui_ref is None or gui_ref.is_vanilla:
            if not self._offer_gui_override():
                return
            view = self._folder_view
            gb = view.gridboxes.get(name)
            if gb is None:
                return
        x, y = gb.node.get_position()
        gb.node.set_position(round(x + delta[0]), round(y + delta[1]))
        gb.origin = (gb.origin[0] + round(delta[0]), gb.origin[1] + round(delta[1]))
        self._save_gui()
        self.refresh_canvas()

    def _offer_gui_override(self, ask: bool = True) -> bool:
        """The folder's .gui is vanilla: copy it into the mod. With ``ask`` the
        user confirms first (layout edits of vanilla folders); tech creation
        passes ask=False — a new tech ALWAYS needs its root gridbox, so the
        override must happen automatically, never be silently skipped."""
        view = self._folder_view
        if view is None or view.gui_ref is None:
            return False
        if ask and not messagebox.askyesno("ANKA", self.t("technologies.confirm_gui_copy",
                                                          file=view.gui_ref.rel_file)):
            return False
        self.interface.copy_to_mod(view.gui_ref)
        self._reload_folders()
        if self._folder_id:
            self._folder_view = self._views.get(self._folder_id)
        return True

    def _save_gui(self) -> None:
        view = self._folder_view
        if view is None or view.gui_ref is None or view.gui_ref.is_vanilla:
            return
        try:
            self.interface.save(self.interface.load_gui(view.gui_ref))
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("technologies.err.save", error=str(exc)))

    # ------------------------------------------------------------------ creation
    def _target_doc(self) -> TechDocument | None:
        """The mod document new techs go to (created on demand).

        The current folder picks the file: prefer the mod file that already holds
        techs of this folder, then a file named after the folder. Falling back to
        "any first mod file" placed e.g. an infantry tech into ``air_tech.txt``
        just because it sorted first."""
        refs = [r for r in self.service.list_docs(include_vanilla=False)
                if not r.is_vanilla]
        ref = self._folder_target(refs)
        if ref is None and self._target_ref is not None:
            ref = next((r for r in refs if r.path == self._target_ref.path), None)
        if ref is None and refs:
            ref = refs[0]
        if ref is None:
            try:
                target = self.context.generated_path(
                    f"{self.service.TECH_DIR}/{DEFAULT_TECH_FILE}", unique=True)
                ref = self.service.create_doc(target.name)
            except FileExistsError:
                return None
        self._target_ref = ref
        return self._load_doc(ref)

    def _folder_target(self, refs: list[TechDocRef]) -> TechDocRef | None:
        """The mod tech file that best matches the currently open folder."""
        if self._folder_id is None:
            return None
        folder = self._folder_id.lower()
        best: TechDocRef | None = None
        best_count = 0
        for r in refs:
            try:
                doc = self._load_doc(r)
            except Exception:
                continue
            count = sum(1 for t in doc.techs if t.folder_in(self._folder_id) is not None)
            if count > best_count:
                best, best_count = r, count
        if best is not None:
            return best
        # No mod file holds this folder's techs yet: match by file name
        # ("infantry_folder" -> "infantry.txt" / "infantry_folder.txt").
        stem_targets = {folder, folder.removesuffix("_folder")}
        return next((r for r in refs
                     if Path(r.rel_file).stem.lower() in stem_targets), None)

    def _on_create(self, gridbox: str | None, cell: tuple[int, int],
                   px: tuple[float, float]) -> None:
        if self._folder_id is None:
            return
        doc = self._target_doc()
        if doc is None:
            return
        taken = set(self.service.tech_index())
        base = "my_tech"
        n = 1
        while f"{base}_{n}" in taken:
            n += 1

        def submit(tid: str) -> None:
            doctrine = bool(self._folder_view is not None
                            and self._folder_view.definition.doctrine)
            try:
                tech = self.service.add_tech(doc, tid, folder=self._folder_id,
                                             cell=cell, doctrine=doctrine)
            except ValueError as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            # A standalone new tech is a branch ROOT: the game maps techs to
            # gridboxes strictly by name ("<root>_tree"), never by the box it
            # was visually dropped into — without its own gridbox the game logs
            # "Found no grid box for tech ..." and ANKA can't drag it.
            self._ensure_created_root_gridbox(tech, tid, gridbox, cell, px, doc)
            self.mark_dirty([doc])
            self.refresh_canvas()
            self._validate()
            self.canvas.set_selection([tid], notify=True)

        TextPromptDialog(self.canvas, self, self.t("technologies.add_tech"),
                         self.t("technologies.tech_id"), submit,
                         initial=f"{base}_{n}", taken=taken)

    def _ensure_created_root_gridbox(self, tech, tid: str, gridbox: str | None,
                                     cell: tuple[int, int],
                                     px: tuple[float, float], doc) -> None:
        """Give a freshly created (path-less) tech its own ``<tid>_tree`` box.

        Dropped outside every gridbox: create the box at the drop point.
        Dropped into an EMPTY box (the generated placeholder): rename that box.
        Dropped into a populated box: create a new box at the same visual spot
        and rebase the tech's cell to (0, 0) so nothing shifts on screen."""
        if self._folder_id is None:
            return
        if gridbox is None:
            self._ensure_root_gridbox(tid, px)
            return
        box_used = any(n.gridbox == gridbox for n in self.canvas.model.nodes)
        if not box_used and self._claim_empty_gridbox(gridbox, tid):
            return
        info = self.canvas.model.gridboxes.get(gridbox)
        spot = info.cell_to_px(cell) if info is not None else px
        fa = tech.folder_in(self._folder_id)
        if fa is not None:
            fa.set_cell(0, 0, doc)
        self._ensure_root_gridbox(tid, spot)

    def _claim_empty_gridbox(self, name: str, tid: str) -> bool:
        """Rename an empty (tech-less) gridbox to ``<tid>_tree`` in the mod-side
        .gui, making the new tech its root. Vanilla .gui files are never touched."""
        view = self._folder_view
        if (view is None or view.gui_ref is None or view.gui_ref.is_vanilla
                or name == f"{tid}_tree"):
            return name == f"{tid}_tree"
        info = view.gridboxes.pop(name, None)
        if info is None:
            return False
        info.node.set_attr("name", f"{tid}_tree")
        info.name = f"{tid}_tree"
        view.gridboxes[info.name] = info
        self._save_gui()
        return True

    def _ensure_root_gridbox(self, tid: str, px: tuple[float, float]) -> None:
        """A tech dropped outside every gridbox starts a new branch: it needs its
        own ``<tid>_tree`` gridbox at that pixel position (mod-side .gui only).
        A vanilla .gui is copied into the mod automatically — without the box the
        game logs "Found no grid box for tech" and the node can't be dragged."""
        view = self._folder_view
        if view is None or self._folder_id is None or view.container is None:
            return
        if view.gui_ref is not None and view.gui_ref.is_vanilla:
            if not self._offer_gui_override(ask=False):
                return
            view = self._folder_view
            if view is None or view.container is None:
                return
        doctrine = view.definition.doctrine
        self.gui.ensure_gridbox(self._folder_id, f"{tid}_tree",
                                origin=(max(px[0], 0), max(px[1], 0)))
        try:
            self.gui.save_gui(doctrine)
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("technologies.err.save",
                                                error=str(exc)))

    def _add_tech_toolbar(self) -> None:
        if self._folder_id is None or self._folder_view is None:
            return
        gridboxes = self.canvas.model.gridboxes
        name = next(iter(gridboxes), None)
        cell = (0, 0)
        if name is not None:
            cells = {n.cell for n in self.canvas.model.nodes if n.gridbox == name}
            while cell in cells:
                cell = (cell[0] + 1, cell[1])
        self._on_create(name, cell, (0.0, 0.0))

    def _add_child(self, parent_id: str) -> None:
        """Create a tech one cell after `parent_id` and wire a path to it."""
        found = self._find(parent_id)
        if found is None or self._folder_id is None:
            return
        _pref, pdoc, parent = found
        fa = parent.folder_in(self._folder_id)
        base_cell = fa.cell(pdoc.consts) if fa is not None else (0, 0)
        doc = self._target_doc()
        if doc is None:
            return
        taken = set(self.service.tech_index())
        n = 1
        while f"{parent_id}_{n}" in taken:
            n += 1

        def submit(tid: str) -> None:
            doctrine = bool(self._folder_view is not None
                            and self._folder_view.definition.doctrine)
            try:
                tech = self.service.add_tech(
                    doc, tid, folder=self._folder_id,
                    cell=(base_cell[0] + 2, base_cell[1]), doctrine=doctrine)
            except ValueError as exc:
                messagebox.showerror("ANKA", str(exc))
                return
            touched = [doc]
            parent_editable = not self._find(parent_id)[0].is_vanilla
            if parent_editable:
                parent.add_path(tid)
                if pdoc is not doc:
                    touched.append(pdoc)
            self.mark_dirty(touched)
            self.refresh_canvas()
            self._validate()
            self.canvas.set_selection([tid], notify=True)

        TextPromptDialog(self.canvas, self, self.t("technologies.add_child"),
                         self.t("technologies.tech_id"), submit,
                         initial=f"{parent_id}_{n}", taken=taken)

    # -------------------------------------------------------------------- links
    def _on_link(self, source: str, target: str, kind: str) -> None:
        found_src = self._find(source)
        if found_src is None:
            return
        ref, doc, tech = found_src
        if not self._editable(ref):
            messagebox.showinfo("ANKA", self.t("technologies.err.vanilla_tech"))
            return
        touched = [doc]
        if kind == LINK_PATH:
            if tech.path_to(target) is None:
                tech.add_path(target)
        elif kind == LINK_DEP:
            deps = tech.dependencies
            if target not in deps:
                deps[target] = 1
                tech.dependencies = deps
        elif kind == LINK_XOR:
            if target not in tech.xor:
                tech.xor = tech.xor + [target]
            found_other = self._find(target)
            if found_other is not None and self._editable(found_other[0]):
                _oref, odoc, other = found_other
                if source not in other.xor:
                    other.xor = other.xor + [source]
                if odoc is not doc:
                    touched.append(odoc)
        self.mark_dirty(touched)
        self.refresh_canvas()
        self._validate()
        self.inspector.refresh()

    def _unlink(self, tech: Technology, kind: str, other: str) -> None:
        found = self._find(tech.id)
        if found is None or not self._editable(found[0]):
            return
        doc = found[1]
        touched = [doc]
        if kind == LINK_PATH:
            tech.remove_path(other)
        elif kind == LINK_DEP:
            deps = tech.dependencies
            deps.pop(other, None)
            tech.dependencies = deps
        elif kind == LINK_XOR:
            tech.xor = [t for t in tech.xor if t != other]
            found_other = self._find(other)
            if found_other is not None and self._editable(found_other[0]):
                _oref, odoc, twin = found_other
                if tech.id in twin.xor:
                    twin.xor = [t for t in twin.xor if t != tech.id]
                if odoc is not doc:
                    touched.append(odoc)
        self.mark_dirty(touched)
        self.refresh_canvas()
        self._validate()
        self.inspector.refresh()

    # ---------------------------------------------------------------- context menu
    def _menu_colors(self) -> dict:
        return dict(tearoff=0, bg=self.palette.surface, fg=self.palette.text,
                    activebackground=self.palette.accent,
                    activeforeground=self.palette.accent_text, bd=0)

    def _on_context(self, event, tid: str | None, gridbox: str | None,
                    px: tuple[float, float]) -> None:
        if self._folder_id is None:
            return
        if self._menu is not None:
            self._menu.destroy()
        menu = tk.Menu(self.canvas, **self._menu_colors())
        self._menu = menu
        t = self.t
        found = self._find(tid) if tid else None

        if tid is None or found is None:
            cell = (0, 0)
            if gridbox and self._folder_view is not None:
                gb = self._folder_view.gridboxes.get(gridbox)
                if gb is not None:
                    cell = gb.px_to_cell(px)
            menu.add_command(label="➕ " + t("technologies.add_tech_here"),
                             command=lambda: self._on_create(gridbox, cell, px))
            menu.add_command(label="📥 " + t("technologies.paste"),
                             command=self.paste_clipboard)
            self._add_template_menu(menu, gridbox, cell, px)
        else:
            ref, doc, tech = found
            editable = self._editable(ref)
            menu.add_command(label="🔍 " + t("technologies.center_here"),
                             command=lambda: self.canvas.center_on(tid))
            menu.add_command(label="📋 " + t("technologies.copy"),
                             command=self.copy_selection)
            if ref.is_vanilla:
                menu.add_command(
                    label="⧉ " + t("technologies.copy_file_to_mod", file=ref.name),
                    command=lambda: self._copy_file_to_mod(ref))
            if editable:
                menu.add_separator()
                menu.add_command(label="➕ " + t("technologies.add_child"),
                                 command=lambda: self._add_child(tid))
                menu.add_command(
                    label="→ " + t("technologies.link_path"),
                    command=lambda: self.canvas.start_link_mode(tid, LINK_PATH))
                menu.add_command(
                    label="⇢ " + t("technologies.link_dep"),
                    command=lambda: self.canvas.start_link_mode(tid, LINK_DEP))
                menu.add_command(
                    label="⇄ " + t("technologies.link_xor"),
                    command=lambda: self.canvas.start_link_mode(tid, LINK_XOR))
                self._add_unlink_menu(menu, tech)
                menu.add_separator()
                menu.add_command(label="⧉ " + t("technologies.duplicate"),
                                 command=lambda: self._duplicate(doc, tech))
                menu.add_command(label="🗑 " + t("technologies.delete"),
                                 command=lambda: self.delete_tech(tech))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            self.canvas.clear_preview()

    # ------------------------------------------------------------- templates
    def _template_px(self, gridbox: str | None, cells: list[tuple[int, int]],
                     base_cell: tuple[int, int],
                     base_px: tuple[float, float]) -> list[tuple[float, float]]:
        """World pixel anchors for template cells (LEFT-style fallback when the
        click landed outside every gridbox)."""
        view = self._folder_view
        gb = view.gridboxes.get(gridbox) if view is not None and gridbox else None
        out = []
        for cell in cells:
            if gb is not None:
                out.append(gb.cell_to_px(cell))
            else:
                dx, dy = cell[0] - base_cell[0], cell[1] - base_cell[1]
                out.append((base_px[0] + dy * 70.0, base_px[1] + dx * 70.0))
        return out

    def _add_template_menu(self, menu: tk.Menu, gridbox: str | None,
                           cell: tuple[int, int], px: tuple[float, float]) -> None:
        from .templates import load_templates
        templates = load_templates()
        if not templates:
            return
        root = tk.Menu(menu, **self._menu_colors())
        for cat_key, tpls in templates.items():
            cat_menu = tk.Menu(root, **self._menu_colors())
            index_map: dict[int, list] = {}
            for i, (tpl_key, placements) in enumerate(tpls.items()):
                label = self.t(f"technologies.template.{cat_key}.{tpl_key}")
                cat_menu.add_command(
                    label=label,
                    command=lambda p=placements: self._insert_template(
                        gridbox, cell, px, p))
                index_map[i] = placements
            cat_menu.bind(
                "<<MenuSelect>>",
                lambda e, m=cat_menu, im=index_map, g=gridbox, c=cell, w=px:
                self._preview_template(m, im, g, c, w))
            root.add_cascade(label=self.t(f"technologies.template_cat.{cat_key}"),
                             menu=cat_menu)
        menu.add_cascade(label="🧩 " + self.t("technologies.add_template_here"),
                         menu=root)

    def _preview_template(self, cat_menu: tk.Menu, index_map: dict,
                          gridbox: str | None, cell: tuple[int, int],
                          px: tuple[float, float]) -> None:
        from .templates import template_cells
        try:
            active = cat_menu.index("active")
        except tk.TclError:
            active = None
        placements = index_map.get(active) if active is not None else None
        if not placements:
            self.canvas.clear_preview()
            return
        cells = template_cells(placements, cell)
        points = self._template_px(gridbox, cells, cell, px)
        anchor_pt = self._template_px(gridbox, [cell], cell, px)[0]
        self.canvas.preview_px(points, anchor=anchor_pt)

    def _insert_template(self, gridbox: str | None, cell: tuple[int, int],
                         px: tuple[float, float], placements: list) -> None:
        from .templates import anchor_of, template_cells
        if self._folder_id is None or not placements:
            return
        doc = self._target_doc()
        if doc is None:
            return
        doctrine = bool(self._folder_view is not None
                        and self._folder_view.definition.doctrine)
        cells = template_cells(placements, cell)
        taken = set(self.service.tech_index())
        id_map: dict[int, str] = {}
        n = 1
        for p in placements:
            while f"my_tech_{n}" in taken:
                n += 1
            tid = f"my_tech_{n}"
            taken.add(tid)
            id_map[p["id"]] = tid
            n += 1
        anchor = anchor_of(placements)
        base_year = 1936
        created: dict[int, Technology] = {}
        for p, pcell in zip(placements, cells):
            tech = self.service.add_tech(doc, id_map[p["id"]],
                                         folder=self._folder_id, cell=pcell,
                                         doctrine=doctrine)
            if "cost" in p:
                tech.research_cost = float(p["cost"])
            tech.start_year = base_year + int(p.get("year_offset", 0))
            created[p["id"]] = tech
        for p in placements:
            tech = created[p["id"]]
            # template "paths" list this placement's PREREQUISITES; in script the
            # `path` block lives on the parent (leads_to_tech = child)
            for edge in p.get("paths") or []:
                parent = created.get(edge.get("to"))
                if parent is not None:
                    parent.add_path(tech.id, edge.get("coeff", 1))
            xor = [id_map[x] for x in p.get("xor") or [] if x in id_map]
            if xor:
                tech.xor = xor
        # the anchor starts a new branch (nothing paths into it), so it needs its
        # own gridbox even when the click landed inside an existing one
        anchor_px = px
        view = self._folder_view
        if gridbox and view is not None and gridbox in view.gridboxes:
            anchor_px = view.gridboxes[gridbox].cell_to_px(cell)
        self._ensure_root_gridbox(id_map[anchor["id"]], anchor_px)
        self.canvas.clear_preview()
        self.mark_dirty([doc])
        self.refresh_canvas()
        self._validate()
        self.canvas.set_selection([id_map[anchor["id"]]], notify=True)

    def _add_unlink_menu(self, menu: tk.Menu, tech: Technology) -> None:
        links: list[tuple[str, str]] = []
        for path in tech.paths:
            links.append((LINK_PATH, path.leads_to_tech))
        for dep in tech.dependencies:
            links.append((LINK_DEP, dep))
        for other in tech.xor:
            links.append((LINK_XOR, other))
        if not links:
            return
        sub = tk.Menu(menu, **self._menu_colors())
        icons = {LINK_PATH: "→ ", LINK_DEP: "⇢ ", LINK_XOR: "⇄ "}
        for kind, other in links:
            sub.add_command(label=icons[kind] + other,
                            command=lambda k=kind, o=other: self._unlink(tech, k, o))
        menu.add_cascade(label="✂ " + self.t("technologies.remove_link"), menu=sub)

    # ------------------------------------------------------------------ actions
    def _copy_file_to_mod(self, ref: TechDocRef) -> None:
        new_ref = self.service.copy_to_mod(ref)
        self._docs.pop(ref.path, None)
        self._baselines.pop(ref.path, None)
        self._load_doc(new_ref)
        self.refresh_canvas()
        self._validate()

    def _vanilla_refs_for(self, folder_id: str) -> list[TechDocRef]:
        """Distinct vanilla files holding techs of this folder — the ones that
        must be copied into the mod before they can be edited."""
        seen: dict[Path, TechDocRef] = {}
        for ref, _tech in self.service.techs_in_folder(folder_id):
            if not self._editable(ref) and ref.path not in seen:
                seen[ref.path] = ref
        return list(seen.values())

    def _copy_folder_to_mod(self, folder_id: str) -> None:
        """Copy every vanilla file this folder's techs live in into the mod, so the
        whole folder becomes editable in one go (per-file override semantics)."""
        refs = self._vanilla_refs_for(folder_id)
        if not refs:
            return
        names = "\n".join(f"• {r.rel_file}" for r in refs[:12])
        if len(refs) > 12:
            names += f"\n… (+{len(refs) - 12})"
        if not messagebox.askyesno("ANKA", self.t(
                "technologies.confirm_copy_folder", folder=folder_id,
                count=len(refs), files=names)):
            return
        failed: list[str] = []
        for ref in refs:
            try:
                self._copy_file_to_mod(ref)
            except Exception as exc:                      # noqa: BLE001
                failed.append(f"{ref.rel_file}: {exc}")
        self._reload_folders()
        self._folders_list.selection_set(folder_id)
        self.open_folder(folder_id)
        if failed:
            messagebox.showerror("ANKA", self.t("technologies.err.save",
                                                error="\n".join(failed)))

    def _duplicate(self, doc: TechDocument, tech: Technology) -> None:
        taken = set(self.service.tech_index())
        new_id = tech.id + "_copy"
        while new_id in taken:
            new_id += "_copy"
        try:
            dup = self.service.duplicate_tech(doc, tech, new_id)
        except ValueError as exc:
            messagebox.showerror("ANKA", str(exc))
            return
        self.mark_dirty([doc])
        self.refresh_canvas()
        self._validate()
        self.canvas.set_selection([dup.id], notify=True)

    # -------------------------------------------------------- copy/paste/dup
    def copy_selection(self) -> None:
        """Ctrl+C: put the selected tech block(s) on the clipboard as PDX text."""
        self.inspector.flush_pending()
        snaps: list[str] = []
        for tid in self.canvas.selection:
            found = self._find(tid)
            if found is not None:
                from ...core.pdx import Block, Pair
                tech = found[2]
                snaps.append(dumps(Block([Pair(tech.id, tech.block)])).rstrip("\n"))
        if snaps:
            self.canvas.clipboard_clear()
            self.canvas.clipboard_append("\n".join(snaps))

    def paste_clipboard(self) -> None:
        """Ctrl+V: parse the clipboard as PDX tech block(s) and add them to the
        current folder with fresh unique ids, two rows below their source cell."""
        if self._folder_id is None:
            return
        try:
            text = self.canvas.clipboard_get()
        except tk.TclError:
            return
        if not text or not text.strip():
            return
        from ...core.pdx import Block
        from ...core.pdx import parse as pdx_parse
        try:
            parsed = pdx_parse(text, recover=False)
        except Exception:                                  # noqa: BLE001
            return
        pairs = [p for p in parsed.pairs() if isinstance(p.value, Block)]
        # a whole copied file may wrap techs in `technologies = { ... }`
        if len(pairs) == 1 and pairs[0].key.lower() == "technologies":
            pairs = [p for p in pairs[0].value.pairs()
                     if isinstance(p.value, Block) and not p.key.startswith("@")]
        if not pairs:
            return
        doc = self._target_doc()
        if doc is None:
            return
        created: list[str] = []
        for pair in pairs:
            tech = self.service.paste_tech(doc, pair, folder=self._folder_id)
            created.append(tech.id)
        self.mark_dirty([doc])
        self.refresh_canvas()
        self._validate()
        self.canvas.set_selection(created, notify=True)

    def duplicate_selection(self) -> None:
        """Ctrl+D: duplicate every selected (editable) tech in place."""
        created: list[str] = []
        touched: list[TechDocument] = []
        taken = set(self.service.tech_index())
        for tid in list(self.canvas.selection):
            found = self._find(tid)
            if found is None or not self._editable(found[0]):
                continue
            _ref, doc, tech = found
            new_id = tech.id + "_copy"
            while new_id in taken:
                new_id += "_copy"
            try:
                dup = self.service.duplicate_tech(doc, tech, new_id)
            except ValueError:
                continue
            taken.add(new_id)
            created.append(dup.id)
            if doc not in touched:
                touched.append(doc)
        if not created:
            return
        self.mark_dirty(touched)
        self.refresh_canvas()
        self._validate()
        self.canvas.set_selection(created, notify=True)

    # ---------------------------------------------------------- folder delete
    def _delete_selected_folder(self) -> None:
        sel = self._folders_list.selection()
        if sel:
            self._delete_folder(sel[0])

    def _delete_folder(self, folder_id: str) -> None:
        """Delete a mod-defined folder: its technology_tags entry, its GUI
        container/tab/items (mod-side .gui only) and every ``folder = {...}``
        assignment in editable tech documents."""
        fdef = self.service.folders().get(folder_id)
        if fdef is None:
            return
        if fdef.is_vanilla:
            messagebox.showerror("ANKA", self.t("technologies.err.vanilla_folder",
                                                folder=folder_id))
            return
        assigned = self.service.techs_in_folder(folder_id)
        if not messagebox.askyesno("ANKA", self.t(
                "technologies.confirm_delete_folder", folder=folder_id,
                count=len(assigned))):
            return
        try:
            touched = self.service.remove_folder_assignments(folder_id)
            self.service.remove_folder(folder_id)
        except Exception as exc:                           # noqa: BLE001
            messagebox.showerror("ANKA", self.t("technologies.err.save",
                                                error=str(exc)))
            return
        try:
            self.gui.remove_folder_gui(folder_id,
                                       doctrine=fdef.doctrine)
        except Exception:
            pass                     # tags entry is gone; GUI leftovers are inert
        # save straight through the service: some touched documents were never
        # opened in this session, so the editor's dirty tracking may not know them
        errors: list[str] = []
        for tdoc in touched:
            try:
                self.service.save(tdoc)
                self._dirty.discard(tdoc.ref.path)
                self._baselines[tdoc.ref.path] = dumps(tdoc.root)
            except Exception as exc:                       # noqa: BLE001
                errors.append(f"{tdoc.ref.rel_file}: {exc}")
        if errors:
            messagebox.showerror("ANKA", self.t("technologies.err.save",
                                                error="\n".join(errors)))
        if self._folder_id == folder_id:
            self._folder_id = None
            self._folder_view = None
            self._folder_label.configure(text="—")
            self.inspector.show(None)
            self.canvas.set_model(CanvasModel(), keep_view=False)
        self._reload_folders()

    def rename_tech(self, tech: Technology, new_id: str) -> None:
        found = self._find(tech.id)
        if found is None:
            return
        _ref, doc, _tech = found
        try:
            old = self.service.rename_tech(doc, tech, new_id)
        except ValueError as exc:
            messagebox.showerror("ANKA", str(exc))
            return
        self.service.rename_tech_loc(old, new_id)
        # a branch root's gridbox is named after it — follow the rename when the
        # .gui is mod-side (vanilla layouts stay untouched)
        renamed_gui: set[bool] = set()
        for fa in tech.folders:
            view = self._views.get(fa.name)
            if (view is not None and view.gui_ref is not None
                    and not view.gui_ref.is_vanilla
                    and self.gui.rename_gridbox(fa.name, old, new_id)):
                renamed_gui.add(view.definition.doctrine)
        for doctrine in renamed_gui:
            try:
                self.gui.save_gui(doctrine)
            except Exception:
                pass
        touched = [doc] + [d for _r, d in
                           (self._docs[p] for p in list(self._docs))
                           if d is not doc]
        self.mark_dirty(touched)
        self.refresh_canvas()
        self._validate()
        self.inspector.refresh()
        self.canvas.set_selection([new_id])

    def delete_tech(self, tech: Technology | None) -> None:
        if tech is None:
            return
        found = self._find(tech.id)
        if found is None or not self._editable(found[0]):
            return
        if not messagebox.askyesno("ANKA", self.t("technologies.confirm_delete",
                                                  name=tech.id)):
            return
        _ref, doc, _tech = found
        others = self.service.remove_tech(doc, tech)
        self.mark_dirty([doc] + others)
        self.inspector.show(None)
        self.refresh_canvas()
        self._validate()

    def _delete_selected(self, tids: list[str]) -> None:
        techs = []
        for tid in tids:
            found = self._find(tid)
            if found is not None and self._editable(found[0]):
                techs.append((found[1], found[2]))
        if not techs:
            return
        if len(techs) == 1:
            self.delete_tech(techs[0][1])
            return
        if not messagebox.askyesno("ANKA", self.t(
                "technologies.confirm_delete_many", count=len(techs))):
            return
        touched: list[TechDocument] = []
        for doc, tech in techs:
            touched += self.service.remove_tech(doc, tech)
            if doc not in touched:
                touched.append(doc)
        self.mark_dirty(touched)
        self.inspector.show(None)
        self.refresh_canvas()
        self._validate()

    def _new_folder(self) -> None:
        from .folder_dialogs import NewFolderDialog

        def done(folder_id: str) -> None:
            self._reload_folders()
            self._folders_list.selection_set(folder_id)
            self.open_folder(folder_id)

        NewFolderDialog(self.canvas, self, done)

    def _open_tags(self) -> None:
        if self._layout_loading:
            return
        from .tags_panel import TagsDialog
        TagsDialog(self.canvas, self)

    def _open_doctrines(self) -> None:
        from .doctrines_tab import DoctrinesDialog
        DoctrinesDialog(self.canvas, self)

    # ---------------------------------------------------------------- validation
    def _validate(self) -> None:
        from ...services.technology_service import Issue
        issues: list[Issue] = []
        if self._techs:
            sprite_exists = ((lambda s: self.interface.resolver().resolve(s) is not None)
                             if self.resolver_ready() else None)
            issues = self.service.validate(self._techs, language=self.loc_language,
                                           sprite_exists=sprite_exists)
        # GUI-level rules from the last layout pass
        view = self._folder_view
        assignment = getattr(self, "_assignment", None)
        if view is not None and self._folder_id is not None:
            if not view.has_gui and self._techs:
                issues.append(Issue("warning", "folder_no_gui", "",
                                    self._folder_id))
            if assignment is not None:
                for tid in assignment.missing_root:
                    issues.append(Issue("error", "no_gridbox", tid,
                                        f"{tid}_tree"))
                for tid, candidates in assignment.ambiguous.items():
                    issues.append(Issue("warning", "ambiguous_gridbox", tid,
                                        ", ".join(candidates)))
            cells: dict[tuple[str, tuple[int, int]], str] = {}
            for node in self.canvas.model.nodes:
                if not node.gridbox:
                    continue
                key = (node.gridbox, node.cell)
                if key in cells:
                    issues.append(Issue("warning", "cell_collision", node.tid,
                                        cells[key]))
                else:
                    cells[key] = node.tid

        self._issues_by_tech = {}
        self._problems.delete(*self._problems.get_children())
        errors = 0
        order = {"error": 0, "warning": 1, "info": 2}
        for i, issue in enumerate(sorted(issues,
                                         key=lambda x: order.get(x.severity, 3))):
            if issue.severity == "error":
                errors += 1
            msg = self.t(f"technologies.issue.{issue.code}", detail=issue.detail)
            if issue.tech_id:
                self._issues_by_tech.setdefault(issue.tech_id, msg)
            sev = {"error": "⛔", "warning": "⚠", "info": "ℹ"}.get(issue.severity, "⚠")
            self._problems.insert("", "end", iid=str(i),
                                  values=(sev, issue.tech_id, msg),
                                  tags=(issue.severity,))
        label = (f"⚠ {len(issues)}" if not errors
                 else f"⛔ {errors} · ⚠ {len(issues) - errors}")
        self._btn_problems.configure(text=label)

    def _jump_to_problem(self, _event=None) -> None:
        sel = self._problems.selection()
        if not sel:
            return
        tid = self._problems.item(sel[0], "values")[1]
        if tid:
            self.canvas.center_on(tid)
            self.canvas.set_selection([tid], notify=True)

    # ------------------------------------------------------------------ history
    def mark_dirty(self, docs: list[TechDocument]) -> None:
        if self._restoring:
            return
        entries: list[tuple[TechDocRef, str, str]] = []
        seen: set[Path] = set()
        for doc in docs:
            path = doc.ref.path
            if path in seen:
                continue
            seen.add(path)
            before = self._baselines.get(path)
            after = dumps(doc.root)
            if before is None:
                self._baselines[path] = after
                continue
            if after != before:
                entries.append((doc.ref, before, after))
                self._baselines[path] = after
                self._dirty.add(path)
        if entries:
            self._history.record(_SnapshotCommand(entries))
            self._update_history_buttons()

    def undo(self) -> bool:
        self.inspector.flush_pending()
        if self._history.can_undo():
            self._history.undo(self)
            self._update_history_buttons()
            return True
        return False

    def redo(self) -> bool:
        self.inspector.flush_pending()
        if self._history.can_redo():
            self._history.redo(self)
            self._update_history_buttons()
            return True
        return False

    def _restore_snapshot(self, entries: list[tuple[TechDocRef, str]]) -> None:
        self._restoring = True
        try:
            for ref, text in entries:
                doc = self.service.document_from_text(ref, text)
                self._docs[ref.path] = (ref, doc)
                self._baselines[ref.path] = text
                self._dirty.add(ref.path)
            self.inspector.show(None)
            self.refresh_canvas()
            self._validate()
        finally:
            self._restoring = False

    def _update_history_buttons(self) -> None:
        self._undo_btn.configure(
            state="normal" if self._history.can_undo() else "disabled")
        self._redo_btn.configure(
            state="normal" if self._history.can_redo() else "disabled")

    # ------------------------------------------------------------------ saving
    def _save(self) -> None:
        for path in list(self._dirty):
            entry = self._docs.get(path)
            if entry is None:
                self._dirty.discard(path)
                continue
            ref, doc = entry
            if ref.is_vanilla:
                self._dirty.discard(path)
                continue
            try:
                self.service.save(doc)
                self._dirty.discard(path)
            except Exception as exc:
                messagebox.showerror("ANKA",
                                     self.t("technologies.err.save", error=str(exc)))

    # owner protocol for shared dialogs/script editor ---------------------------
    @property
    def resolver(self):
        return self.interface.resolver()

    def loc_get(self, key: str, language: str) -> str:
        return self.service.loc_get(key, language) or ""

    def loc_set(self, key: str, language: str, text: str) -> None:
        self.service.loc_set(key, language, text)

    def import_icon(self, path, tech: Technology) -> str | None:
        """Convert an image into ``GFX_<id>_medium`` (DDS + sprite registration)."""
        try:
            dds, _gfx = self.context.icons.add_tech_icon(path, tech.id)
        except Exception as exc:
            messagebox.showerror("ANKA", self.t("technologies.err.icon",
                                                error=str(exc)))
            return None
        sprite = f"GFX_{tech.id}_medium"
        self.interface.resolver().add(sprite, dds)
        self.canvas.invalidate_icon(sprite)
        self.canvas.render()
        return sprite

    def icon_frames(self, sprite: str) -> int:
        """noOfFrames of a sprite (frame strips must be cropped for display).
        Falls back to 1 while the catalog is still warming."""
        if not self.resolver_ready():
            return 1
        asset = self.resolver.asset(sprite)
        return asset.frames if asset is not None else 1

    def recommended_technology_ids(self) -> set[str]:
        # Independent service instance: the gallery builds this on its worker.
        return set(TechnologyService(self.context).list_techs())

    def reuse_sprite(self, target: str, source: str, *, tab_folder: str = "") -> str | None:
        """Point `target` at `source`'s texture. The game looks a tech icon up by
        id (``GFX_<id>_medium``) and a tab by folder, so "picking" an existing
        sprite means re-registering the target to the same texture."""
        asset = self.resolver.asset(source)
        resolved = self.resolver.resolve(source)
        if asset is None or resolved is None:
            return None
        from ...services.recommended_icons import load_frame
        try:
            if tab_folder and asset.frames != 2:
                # Technology art is usually a single frame, while the tab GUI
                # displays two states. Generate a proper strip from the artwork.
                return self.import_tab_icon(load_frame(resolved, asset.frames, (120, 60)),
                                            tab_folder)
            if source != target:
                registry = self.context.icons.sprite_registry("technologies.gfx", target)
                registry.register(target, asset.texture, noOfFrames=asset.frames).save()
                self.resolver.add(target, resolved, frames=asset.frames, relative=asset.texture)
                self.interface.sprite_catalog().invalidate()
            if tab_folder:
                self.gui.set_tab_sprite(tab_folder, target)
        except Exception as exc:                          # noqa: BLE001
            messagebox.showerror("ANKA", self.t("technologies.err.icon",
                                                error=str(exc)))
            return None
        if self._tree_built:
            self.canvas.invalidate_icon(target)
            self.canvas.render()
        return target

    def import_tab_icon(self, path, folder_id: str) -> str | None:
        """Convert an image into the folder's ``GFX_<folder>_tab`` strip."""
        try:
            dds, _gfx = self.context.icons.add_tech_tab_icon(path, folder_id)
            sprite = f"GFX_{folder_id}_tab"
            self.interface.resolver().add(sprite, dds, frames=2)
            self.interface.sprite_catalog().invalidate()
            self.gui.set_tab_sprite(folder_id, sprite)
        except Exception as exc:                          # noqa: BLE001
            messagebox.showerror("ANKA", self.t("technologies.err.icon",
                                                error=str(exc)))
            return None
        return sprite

    def value_options(self, vtype: str) -> list[tuple[str, str]]:
        """(display, value) choices for typed script fields; cached per session."""
        if vtype == "event":
            from ...services.event_service import EventService
            if getattr(self, "_event_service", None) is None:
                self._event_service = EventService(self.context)
            return self._event_service.event_options()
        cached = getattr(self, "_value_options_cache", None)
        if cached is None:
            cached = self._value_options_cache = {}
        if vtype in cached:
            return cached[vtype]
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
        cached[vtype] = opts
        return opts

    def on_leave(self) -> None:
        if self._tree_built:
            self.inspector.flush_pending()
            self._save()
        if self._equipment_tab is not None:
            self._equipment_tab.save_all()
