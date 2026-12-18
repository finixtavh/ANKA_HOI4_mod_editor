"""Browse and manage mod content with an in-editor image preview."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from ..services.file_manager import IMAGE_SUFFIXES, FileManager, preview_image
from ..ui.widgets.dnd import register_file_drop
from ..ui.widgets.progressive_tree import ProgressiveTree, progressive
from ..ui.widgets.tree_menu import bind_tree_delete
from .base import EditorModule, EditorRegistry

_TEXT = {".txt", ".gui", ".gfx", ".mod", ".yml", ".csv", ".json", ".lua", ".md", ".asset"}


@EditorRegistry.register
class FilesEditor(EditorModule):
    id = "files"
    name_key = "editors.files.name"
    desc_key = "editors.files.desc"
    order = 1

    def __init__(self, context, services):
        super().__init__(context, services)
        self.location = Path(".")

    def build(self, parent):
        self.root = ttk.Frame(parent)
        self.manager = FileManager(self.context.mod.path)
        bar = ttk.Frame(self.root, style="Card.TFrame", padding=8)
        bar.pack(fill="x")
        self.up = ttk.Button(bar, text="Up", command=lambda: self._go(self.location.parent))
        self.up.pack(side="left")
        self.breadcrumb = ttk.Frame(bar, style="Card.TFrame")
        self.breadcrumb.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(bar, text="Import files…", style="Accent.TButton",
                   command=self._browse).pack(side="right")
        ttk.Button(bar, text="New folder", command=self._new_folder).pack(side="right", padx=6)
        body = ttk.Panedwindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, pady=8)
        listing = ttk.Frame(body, padding=8, style="Card.TFrame")
        preview = ttk.Frame(body, padding=12, style="Card.TFrame")
        body.add(listing, weight=3)
        body.add(preview, weight=2)
        filters = ttk.Frame(listing, style="Card.TFrame")
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, text="Filter", style="CardMuted.TLabel").pack(side="left")
        self.query = tk.StringVar(master=self.root)
        ttk.Entry(filters, textvariable=self.query, width=12).pack(side="left", fill="x",
                                                                   expand=True, padx=6)
        ttk.Button(filters, text="Refresh", command=self._refresh).pack(side="right")
        self.query.trace_add("write", lambda *_: self._refresh())
        container = ttk.Frame(listing)
        container.pack(fill="both", expand=True)
        self.files = ProgressiveTree(container, columns=("type", "size"), selectmode="browse")
        self.files.heading("#0", text="Name")
        self.files.heading("type", text="Type")
        self.files.heading("size", text="Size")
        self.files.column("#0", width=220, minwidth=100)
        self.files.column("type", width=65, stretch=False)
        self.files.column("size", width=80, stretch=False, anchor="e")
        self.files.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(container, command=self.files.yview)
        scroll.pack(side="right", fill="y")
        self.files.configure(yscrollcommand=scroll.set)
        self.files.bind("<<TreeviewSelect>>", lambda _: self._show_preview())
        self.files.bind("<Double-1>", self._open_selection)
        self.files.bind("<Return>", self._open_selection)
        bind_tree_delete(self.files, self._delete, enabled=lambda row: row in self._entries)

        commands = ttk.Frame(listing, style="Card.TFrame")
        commands.pack(fill="x", pady=(6, 0))
        ttk.Button(commands, text="Rename", command=self._rename).pack(side="left")
        ttk.Button(commands, text="Delete", command=self._delete).pack(side="left", padx=6)
        ttk.Label(preview, text="Preview", style="Heading.TLabel").pack(anchor="w")
        self.details = ttk.Label(preview, style="CardMuted.TLabel", wraplength=320)
        self.details.pack(anchor="w", pady=(4, 8))
        self.canvas = tk.Canvas(preview, width=220, height=160, bd=0,
                                highlightthickness=0, bg=self.palette.surface_alt)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._queue_preview)
        self.text = tk.Text(preview, width=28, wrap="word", state="disabled", bd=0,
                            bg=self.palette.surface_alt, fg=self.palette.text, font=("Consolas", 10))
        self._image = None
        self._preview_timer = None
        self._entries = {}
        ttk.Label(self.root, text=("Drop files onto a folder row to copy them there, "
                                   "or onto empty space to copy into the current folder."
                                   if register_file_drop(self.files, self._drop, with_position=True)
                                   else "Use Import files to copy files into the current folder."),
                  style="Muted.TLabel").pack(anchor="w")
        if not self.manager.path(self.location).is_dir():
            self.location = Path(".")
        self._refresh()
        return self.root

    def on_show(self):
        self._refresh()

    def _go(self, location):
        self.location = location
        self.query.set("")

    @progressive("files")
    def _refresh(self, selected=None):
        try:
            entries = self.manager.children(self.location)
        except (OSError, ValueError):
            self.location = Path(".")
            try:
                entries = self.manager.children(self.location)
            except (OSError, ValueError) as exc:
                self.details.configure(text=str(exc))
                return
        self.up.configure(state="disabled" if self.location == Path(".") else "normal")
        for item in self.breadcrumb.winfo_children():
            item.destroy()
        # Keep long paths navigable without expanding the whole workspace window.
        crumbs = list(reversed(self.location.parents)) + [self.location]
        for i, part in enumerate(crumbs):
            if len(crumbs) > 4 and i not in (0, *range(len(crumbs) - 2, len(crumbs))):
                if i == 1:
                    ttk.Label(self.breadcrumb, text="… /", style="CardMuted.TLabel").pack(side="left")
                continue
            ttk.Button(self.breadcrumb, text=(part.name or "Mod root")[:22],
                       command=lambda p=part: self._go(p)).pack(side="left", padx=(0, 2))
        self.files.delete(*self.files.get_children())
        self._entries.clear()
        query = self.query.get().casefold()
        for i, (path, folder, size) in enumerate(entries):
            if query not in path.name.casefold():
                continue
            self._entries[str(i)] = (path, folder)
            self.files.insert("", "end", iid=str(i), text=path.name, values=(
                "Folder" if folder else path.suffix.lstrip(".").upper() or "File",
                "—" if folder else f"{size / 1024:,.1f} KB"))
            if path == selected:
                self.files.selection_set(str(i))
                self.files.see(str(i))
        self._show_preview()

    def _selected(self):
        selection = self.files.selection()
        return self._entries.get(selection[0]) if selection else None

    def _open_selection(self, _event=None):
        selected = self._selected()
        if selected and selected[1]:
            self._go(selected[0])

    def _queue_preview(self, _event):
        if self._preview_timer:
            self.canvas.after_cancel(self._preview_timer)
        self._preview_timer = self.canvas.after(110, self._show_preview)

    def _show_preview(self):
        if self._preview_timer:
            self.canvas.after_cancel(self._preview_timer)
            self._preview_timer = None
        self.canvas.delete("all")
        self._image = None
        self.text.pack_forget()
        if not self.canvas.winfo_manager():
            self.canvas.pack(fill="both", expand=True)
        selected = self._selected()
        if not selected:
            self.details.configure(text="Select a file to preview it.")
            return
        relative, folder = selected
        self.details.configure(text=relative.as_posix())
        if folder:
            return
        try:
            path = self.manager.path(relative)
            width = max(180, self.canvas.winfo_width())
            height = max(120, self.canvas.winfo_height())
            if path.suffix.lower() in IMAGE_SUFFIXES:
                image, info = preview_image(path, (min(width, 1200), min(height, 900)))
                self._image = ImageTk.PhotoImage(image, master=self.canvas)
                self.canvas.create_image(width // 2, height // 2, image=self._image)
                self.details.configure(text=f"{relative.name}\n{info}")
            elif path.suffix.lower() in _TEXT:
                with path.open("rb") as stream:
                    limit = 128 * 1024
                    data = stream.read(limit + 1)
                output = data[:limit].decode("utf-8-sig", errors="replace")
                if len(data) > limit:
                    output += "\n\n[Preview truncated]"
                self.canvas.pack_forget()
                self.text.configure(state="normal")
                self.text.delete("1.0", "end")
                self.text.insert("1.0", output)
                self.text.configure(state="disabled")
                self.text.pack(fill="both", expand=True)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            self.details.configure(text=f"Preview unavailable: {exc}")

    def _browse(self):
        paths = filedialog.askopenfilenames(parent=self.root, title="Import files")
        if paths:
            self._import(paths, self.location)

    def _drop(self, paths, _x, y):
        row = self._entries.get(self.files.identify_row(y))
        self._import(paths, row[0] if row and row[1] else self.location)

    def _import(self, paths, location):
        copied = 0
        try:
            plan = self.manager.imports(location, [Path(p) for p in paths])
            for source, target in plan:
                if target.exists() and not messagebox.askyesno(
                        "Replace file?", f"Replace {target.relative_to(self.manager.root)}?",
                        parent=self.root):
                    continue
                self.manager.copy_file(source, target)
                copied += 1
        except (OSError, ValueError) as exc:
            messagebox.showerror("Import files", str(exc), parent=self.root)
        if copied:
            self.services.record_change(f"Imported {copied} file(s)")
            self._go(location)

    def _new_folder(self):
        name = simpledialog.askstring("New folder", "Folder name:", parent=self.root)
        if name is not None:
            self._change("Folder created", lambda: self.manager.new_folder(self.location, name))

    def _rename(self):
        selected = self._selected()
        if selected:
            name = simpledialog.askstring("Rename", "New name:", initialvalue=selected[0].name,
                                          parent=self.root)
            if name is not None:
                self._change("Item renamed", lambda: self.manager.rename(selected[0], name))

    def _delete(self):
        selected = self._selected()
        if selected and messagebox.askyesno(
                "Delete item", f"Delete {selected[0]}?\nOnly empty folders can be deleted.",
                parent=self.root):
            self._change("Item deleted", lambda: self.manager.delete(selected[0]))

    def _change(self, label, action):
        try:
            selection = action()
        except (ValueError, OSError) as exc:
            messagebox.showerror("File Manager", str(exc), parent=self.root)
            return
        self.services.record_change(label)
        self._refresh(selection)
