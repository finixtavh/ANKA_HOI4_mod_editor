"""The mod workspace: navigation, autosave, undo/redo, and checkpoint controls."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from ...domain.mod import Mod, ModContext
from ...editors import EditorRegistry, EditorServices
from ...services.workspace_history import WorkspaceHistory
from ..widgets.scrollable import ScrollableFrame

_SECTIONS = (
    ("Workspace", ("general", "files")),
    ("World", ("countries", "map", "buildings", "autonomy", "balance_of_power", "ideologies")),
    ("Gameplay", ("focuses", "events", "decisions", "ideas", "characters", "traits",
                  "technologies", "technology_sharing", "oob", "bookmarks", "game_rules")),
    ("Scripting and assets", ("on_actions", "dynamic_modifiers", "static_modifiers",
                             "scripted_loc", "interface", "localisation")),
)


class ModEditorScreen(ttk.Frame):
    AUTOSAVE_MS = 30_000

    def __init__(self, master, app, mod: Mod, *, prepared=None):
        super().__init__(master)
        self.app, self.mod = app, mod
        if prepared is None:
            prepared = self.prepare(mod, app.repo, Path(app.settings.current.game_path))
        context, self.history, self._history_error = prepared
        self._autosave_job = self._capture_job = None
        self._busy = False
        self._files_changed = False
        self._module_types = {cls.id: cls for cls in EditorRegistry.all()}
        self.services = EditorServices(t=app.t, theme=app.theme, settings=app.settings,
                                       record_change=self._record_change,
                                       open_playtest=self._open_playtest)
        self._init_modules(context)
        self._build()
        self._autosave_job = self.after(self.AUTOSAVE_MS, self._autosave)
        self.bind("<Destroy>", self._on_destroy, add=True)

    @staticmethod
    def prepare(mod: Mod, repo, game_path: Path, *, stop=None):
        """Resolve content layers and take the opening snapshot without touching Tk."""
        context = ModContext(mod, game_path, repo.resolve_dependencies(mod))
        try:
            history = WorkspaceHistory(mod.path, mod.descriptor_path, stop=stop)
        except (OSError, ValueError) as exc:
            return context, None, f"History unavailable: {exc}"
        return context, history, ""

    def _init_modules(self, context=None):
        self.context = context or ModContext(self.mod, Path(self.app.settings.current.game_path),
                                              self.app.repo.resolve_dependencies(self.mod))
        self._modules = {}
        self._active = None
        self._built = {}

    def _module(self, key):
        if key not in self._modules:
            self._modules[key] = self._module_types[key](self.context, self.services)
        return self._modules[key]

    def _build(self) -> None:
        t = self.app.t
        header = ttk.Frame(self, style="WorkspaceBar.TFrame", padding=(16, 10))
        header.pack(fill="x")
        ttk.Button(header, text="‹ " + t("common.back"),
                   command=self.app.show_mod_list).pack(side="left")
        identity = ttk.Frame(header, style="WorkspaceBar.TFrame")
        identity.pack(side="left", fill="x", expand=True, padx=14)
        ttk.Label(identity, text="MOD WORKSPACE", style="CardMuted.TLabel").pack(anchor="w")
        self._title = ttk.Label(identity, text=self.mod.name, style="Heading.TLabel", width=30)
        self._title.pack(anchor="w", fill="x")
        ttk.Button(header, text="Checkpoints", command=self._checkpoints,
                   state="normal" if self.history else "disabled").pack(side="right")
        ttk.Button(header, text="Save now", style="Accent.TButton",
                   command=self.save_now).pack(side="right", padx=(0, 6))
        self._redo_btn = ttk.Button(header, text="Redo", command=self.redo)
        self._redo_btn.pack(side="right", padx=(0, 6))
        self._undo_btn = ttk.Button(header, text="Undo", command=self.undo)
        self._undo_btn.pack(side="right", padx=(0, 6))
        ttk.Separator(self).pack(fill="x")

        body = ttk.Frame(self, padding=(12, 12, 12, 6))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        sidebar = ttk.Frame(body, style="Sidebar.TFrame", padding=8)
        sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(sidebar, text="EDITORS", style="CardMuted.TLabel").pack(anchor="w", padx=6)
        self._filter = tk.StringVar(master=self)
        ttk.Entry(sidebar, textvariable=self._filter, width=19).pack(fill="x", pady=(6, 8))
        launcher_row = ttk.Frame(sidebar, style="Sidebar.TFrame")
        launcher_row.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Separator(launcher_row).pack(fill="x", pady=(0, 5))
        self._launcher_btn = ttk.Button(launcher_row, text="Playtest Launcher…", style="Sidebar.TButton",
                                        command=self._open_playtest)
        self._launcher_btn.pack(fill="x")
        scroll = ScrollableFrame(sidebar, bg=self.app.palette.surface, autohide=True, width=173)
        scroll.pack(fill="both", expand=True)
        scroll.body.configure(style="Sidebar.TFrame")
        self._navigation = scroll.body
        self._filter.trace_add("write", lambda *_: self._fill_sidebar())

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        intro = ttk.Frame(right)
        intro.pack(fill="x", pady=(0, 8))
        self._section_title = ttk.Label(intro, style="Section.TLabel")
        self._section_title.pack(side="left")
        self._section_desc = ttk.Label(intro, style="Muted.TLabel", width=1)
        self._section_desc.pack(side="left", fill="x", expand=True, padx=12)
        ttk.Button(intro, text=t("editor.open_folder"),
                   command=self._open_mod_folder).pack(side="right")
        self._content = ttk.Frame(right)
        self._content.pack(fill="both", expand=True)
        self._content.rowconfigure(0, weight=1)
        self._content.columnconfigure(0, weight=1)
        footer = ttk.Frame(self, padding=(16, 2, 16, 8))
        footer.pack(fill="x")
        self._status = ttk.Label(footer, style="Muted.TLabel")
        self._status.pack(side="left")
        ttk.Label(footer, text="Ctrl+S  Save   ·   Ctrl+Z  Undo   ·   Ctrl+Y  Redo",
                  style="Muted.TLabel").pack(side="right")
        self._set_status(self._history_error or "Autosave on · every 30 seconds")
        if self._module_types:
            self._select(next(iter(self._module_types)))

    def _fill_sidebar(self) -> None:
        for item in self._navigation.winfo_children():
            item.destroy()
        query = self._filter.get().strip().casefold()
        grouped = {key for _, keys in _SECTIONS for key in keys}
        groups = _SECTIONS + (("Other", tuple(k for k in self._module_types if k not in grouped)),)
        self._buttons = {}
        for title, keys in groups:
            labels = [(self._module_types[k], self.app.t(self._module_types[k].name_key))
                      for k in keys if k in self._module_types]
            visible = [(module, label) for module, label in labels if query in label.casefold()]
            if not visible:
                continue
            ttk.Label(self._navigation, text=title.upper(), style="CardMuted.TLabel").pack(
                anchor="w", padx=6, pady=(9, 2))
            for module, label in visible:
                style = ("Selected.Sidebar.TButton" if module.id == self._active
                         else "Sidebar.TButton")
                label += "" if module.implemented else "  ·"
                btn = ttk.Button(self._navigation, text=label, style=style,
                                 command=lambda key=module.id: self._select(key))
                btn.pack(fill="x", pady=1)
                self._buttons[module.id] = btn
        if not self._buttons:
            ttk.Label(self._navigation, text="No matching editors",
                      style="CardMuted.TLabel").pack(anchor="w", padx=6)

    def _select(self, key: str) -> None:
        if self._active == key:
            return
        previous = self._active
        if previous is not None and not self._flush_active():
            return
        if self._files_changed and self._active == "files":
            self._reload_modules(key)
            return
        module = self._module(key)
        if key not in self._built:
            self._built[key] = module.build(self._content)
        if previous in self._built:
            self._built[previous].grid_remove()
        self._built[key].grid(row=0, column=0, sticky="nsew")
        self._active = key
        view = getattr(module, "on_show", None)
        if callable(view):
            view()
        self._section_title.configure(text=module.title)
        self._section_desc.configure(text=module.description)
        if getattr(self, "_buttons", None):
            for module_id, button in self._buttons.items():
                button.configure(style=("Selected.Sidebar.TButton" if module_id == key
                                        else "Sidebar.TButton"))
        else:
            self._fill_sidebar()
        if previous is not None:
            self.schedule_capture()

    def _reload_modules(self, key: str) -> None:
        # No on_leave here: these objects still hold pre-restore state.
        remember = getattr(self._modules.get(key), "workspace_view_state", None)
        state = remember() if key in self._built and callable(remember) else None
        location = (getattr(self._modules.get("files"), "location", None)
                    if key == "files" else None)
        for widget in self._built.values():
            widget.destroy()
        try:
            self.app.repo.reload_metadata(self.mod)
        except Exception as exc:
            messagebox.showwarning("Workspace", f"Could not reload the mod descriptor:\n{exc}",
                                   parent=self)
        self._files_changed = False
        self._init_modules()
        if location is not None:
            self._module("files").location = location
        self._title.configure(text=self.mod.name)
        self._select(key)
        restore_view = getattr(self._modules.get(key), "restore_workspace_view", None)
        if state is not None and callable(restore_view):
            restore_view(state)

    def _open_mod_folder(self) -> None:
        self._open_folder(self.mod.path)

    def _open_folder(self, path: Path) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except OSError as exc:
            messagebox.showerror("Workspace", str(exc), parent=self)

    def _open_playtest(self, country: str | None = None) -> None:
        from .playtest_launcher import PlaytestLauncher

        if not self._busy and not self._has_active_grab():
            try:
                PlaytestLauncher(self, country)
            except (OSError, ValueError) as exc:
                messagebox.showerror("Playtest Launcher", str(exc), parent=self)

    def _save_for_playtest(self) -> None:
        if not self._flush_active():
            raise ValueError("Save the current editor changes before launching.")
        if self.history and not self._capture("Saved before playtest"):
            raise ValueError("Could not record the workspace changes. Check the workspace status.")

    def _set_status(self, text: str) -> None:
        self._status.configure(text=text)
        # Undo must also be available before pending form changes reach disk.
        for btn, enabled in ((self._undo_btn, self.history),
                             (self._redo_btn, self.history and self.history.can_redo)):
            btn.configure(state="normal" if enabled else "disabled")

    def _flush_active(self) -> bool:
        hook = getattr(self._modules.get(self._active), "on_leave", None)
        if callable(hook):
            try:
                return hook() is not False
            except Exception as exc:
                messagebox.showerror("Could not save", str(exc), parent=self)
                return False
        return True

    def _cancel_job(self, key: str) -> None:
        job = getattr(self, key)
        if job is not None:
            self.after_cancel(job)
            setattr(self, key, None)

    def _on_destroy(self, event):
        if event.widget is self:
            self._cancel_job("_capture_job")
            self._cancel_job("_autosave_job")

    def _capture(self, label: str, *, notify=False) -> bool:
        self._cancel_job("_capture_job")
        if not self.history:
            return False
        try:
            if self.history.capture(label):
                self._set_status(f"{label} · {time.strftime('%H:%M:%S')}")
            return True
        except (OSError, ValueError) as exc:
            self._set_status(f"History error: {exc}")
            if notify:
                messagebox.showerror("Workspace history", str(exc), parent=self)
            return False

    def _record_change(self, label: str) -> None:
        if self._active == "files":
            self._files_changed = True
        if self._active == "general":
            self._title.configure(text=self.mod.name)
        self._capture(label, notify=True)

    def schedule_capture(self, *, immediate=False) -> None:
        if self.history and not self._busy:
            self._cancel_job("_capture_job")
            self._capture_job = (self.after_idle(self._capture_idle) if immediate
                                 else self.after(450, self._capture_idle))

    def _has_active_grab(self) -> bool:
        # Native Tk controls (notably Combobox popdowns) can own a grab without
        # having a Python widget. grab_current() would raise when resolving it.
        return bool(self.tk.call("grab", "current", self._w))

    def _capture_idle(self) -> None:
        self._capture_job = None
        if not self._busy and not self._has_active_grab():
            module = self._modules.get(self._active)
            self._capture(f"{module.title} edits" if module else "Workspace edits")

    def _autosave(self) -> None:
        self._autosave_job = None
        try:
            if not self._busy and not self._has_active_grab() and self._flush_active():
                self._capture("Autosave")
        finally:
            if self.winfo_exists():
                self._autosave_job = self.after(self.AUTOSAVE_MS, self._autosave)

    def save_now(self) -> None:
        if self._busy or not self._flush_active():
            return
        if self._capture("Saved", notify=True) or not self.history:
            suffix = "" if self.history else " · history unavailable"
            self._set_status(f"Saved · {time.strftime('%H:%M:%S')}{suffix}")

    def on_leave(self) -> bool:
        if self._busy or not self._flush_active():
            return False
        if self.history and not self._capture("Saved on exit"):
            return messagebox.askyesno("Workspace history",
                                       "History could not be updated. Leave the workspace anyway?",
                                       parent=self)
        return True

    def undo(self):
        self._step(-1)

    def redo(self):
        self._step(1)

    def _step(self, delta: int) -> None:
        if not self.history or self._busy or self._has_active_grab() or not self._flush_active():
            return
        self._cancel_job("_capture_job")
        self._busy = True
        try:
            label = self.history.step(delta)
            action = "Undo" if delta < 0 else "Redo"
            if label is not None:
                self._reload_modules(self._active or "general")
            self._set_status(f"{action} complete · {label}" if label else
                             f"Nothing to {action.lower()}")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Workspace history", str(exc), parent=self)
        finally:
            self._busy = False

    def _checkpoints(self) -> None:
        if not self.history:
            return
        dialog = tk.Toplevel(self)
        dialog.title("Workspace checkpoints")
        dialog.transient(self.winfo_toplevel())
        dialog.configure(bg=self.app.palette.bg)
        dialog.minsize(520, 300)
        outer = ttk.Frame(dialog, padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Workspace checkpoints", style="Section.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Named snapshots persist after closing ANKA. Restores can be undone.",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 8))
        listing = ttk.Frame(outer)
        listing.pack(fill="both", expand=True)
        table = ttk.Treeview(listing, columns=("name", "time"), show="headings", selectmode="browse")
        table.heading("name", text="Checkpoint")
        table.heading("time", text="Date")
        table.column("time", width=155, stretch=False)
        table.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(listing, command=table.yview)
        scroll.pack(side="right", fill="y")
        table.configure(yscrollcommand=scroll.set)
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(8, 0))

        def refresh():
            table.delete(*table.get_children())
            for i, (name, timestamp) in enumerate(self.history.checkpoints):
                table.insert("", "end", iid=str(i), values=(name, timestamp.replace("T", " ")))

        def create():
            label = simpledialog.askstring("New checkpoint", "Checkpoint name:", parent=dialog)
            if label is None or not self._flush_active():
                return
            try:
                self.history.checkpoint(label)
                refresh()
                self._set_status(f"Checkpoint saved · {label.strip()}")
            except (ValueError, OSError) as exc:
                messagebox.showerror("Checkpoint", str(exc), parent=dialog)

        def change(restore: bool):
            selection = table.selection()
            if not selection:
                return
            index = int(selection[0])
            label = self.history.checkpoints[index][0]
            question = (f"Restore “{label}”? Files added since this checkpoint may be removed."
                        if restore else f"Delete checkpoint “{label}”?")
            if not messagebox.askyesno("Checkpoint", question, parent=dialog):
                return
            if restore and not self._flush_active():
                return
            try:
                if restore:
                    self.history.restore(index)
                    dialog.destroy()
                    self._reload_modules(self._active or "general")
                    self._set_status(f"Checkpoint restored · {label}")
                else:
                    self.history.delete_checkpoint(index)
                    refresh()
            except (ValueError, OSError) as exc:
                messagebox.showerror("Checkpoint", str(exc), parent=dialog)

        ttk.Button(actions, text="New checkpoint", style="Accent.TButton",
                   command=create).pack(side="left")
        ttk.Button(actions, text="Restore", command=lambda: change(True)).pack(side="left", padx=6)
        ttk.Button(actions, text="Delete", command=lambda: change(False)).pack(side="left")
        ttk.Button(actions, text="Close", command=dialog.destroy).pack(side="right")
        refresh()
        dialog.wait_visibility()
        dialog.grab_set()
