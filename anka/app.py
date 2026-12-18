"""Application controller and single-window screen navigator.

ANKA uses one Tk root and swaps full-window *screens* (main menu, settings, mod list,
mod editor) rather than juggling Toplevels. The controller owns the shared services
(settings, translator, theme, mod repository) and injects them into each screen, so
screens stay thin and decoupled.
"""
from __future__ import annotations

import gc
import tkinter as tk
from pathlib import Path
from threading import Event
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from . import __app_name__
from .config.constants import Paths, VERSION
from .config.settings import SettingsService
from .domain.mod import Mod
from .services.mod_repository import ModRepository
from .services.playtest_service import PlaytestService
from .ui.i18n import Translator
from .ui.hotkeys import bind_ctrl
from .ui.theme import ThemeManager
from .ui.widgets.background_read import BackgroundRead
from .ui.widgets.dnd import create_root
from .ui.widgets.mousewheel import disable_form_wheel


class AnkaApp:
    MIN_SIZE = (1000, 680)

    def __init__(self):
        self.settings = SettingsService()
        self.translator = Translator(language=self.settings.current.language)
        self.repo = ModRepository(self.settings.current)
        self.playtest = PlaytestService()

        self.root = create_root()
        # Wheel over a dropdown/spinbox must not silently change its value; the
        # few convenient exceptions opt back in via enable_form_wheel().
        disable_form_wheel(self.root)
        self.root.title(f"{__app_name__} {VERSION}")
        self.root.minsize(*self.MIN_SIZE)
        self._center(*self.MIN_SIZE)      # sane restore-size before maximizing
        self._maximize()
        self._icon_ref = None
        self._load_icon()

        self.theme = ThemeManager(self.root)
        self.theme.apply(self.settings.current.theme)
        self.root.configure(bg=self.theme.palette.bg)

        self._current: ttk.Frame | None = None
        self.settings.subscribe(self._on_settings_changed)
        bind_ctrl(self.root, "s", lambda e: self._workspace_action("save_now", e))
        bind_ctrl(self.root, "z", lambda e: self._workspace_action("undo", e))
        bind_ctrl(self.root, "y", lambda e: self._workspace_action("redo", e))
        bind_ctrl(self.root, "z", lambda e: self._workspace_action("redo", e), shift=True)
        self.root.bind_all("<ButtonRelease-1>", self._workspace_activity, add=True)
        self.root.bind_all("<KeyRelease>", self._workspace_activity, add=True)

    def _workspace_action(self, action, event):
        if action in ("undo", "redo") and isinstance(event.widget, tk.Text):
            if event.widget.cget("state") != "disabled" and event.widget.tk.getboolean(
                    event.widget.cget("undo")):
                return None  # the script/text editor has its own undo
        callback = getattr(self._current, action, None)
        if callable(callback):
            callback()
            return "break"
        return None

    def _workspace_activity(self, _event):
        callback = getattr(self._current, "schedule_capture", None)
        if callable(callback):
            callback(immediate=_event.type == tk.EventType.ButtonRelease)

    # --- lifecycle -------------------------------------------------------
    def run(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # First launch (no settings.json yet): go straight to Settings so the user
        # configures the game / mod paths before anything else.
        if self.settings.is_first_run:
            self.show_settings(first_run=True)
        else:
            self.show_main_menu()
        self.root.mainloop()

    def _on_close(self) -> None:
        if self._current is not None:
            on_leave = getattr(self._current, "on_leave", None)
            if callable(on_leave):
                try:
                    if on_leave() is False:
                        return
                except Exception:
                    pass
        self.root.destroy()

    def _on_settings_changed(self, settings) -> None:
        # Re-apply look & language, refresh the repo's settings reference, rebuild.
        self.translator.set_language(settings.language, notify=False)
        self.theme.apply(settings.theme)
        self.root.configure(bg=self.theme.palette.bg)
        self.repo = ModRepository(settings)

    # --- navigation ------------------------------------------------------
    def _swap(self, screen: ttk.Frame) -> None:
        if self._current is not None:
            # Auto-save any pending edits before leaving the current screen.
            on_leave = getattr(self._current, "on_leave", None)
            if callable(on_leave):
                try:
                    if on_leave() is False:
                        screen.destroy()
                        return
                except Exception:
                    pass
            self._current.destroy()
            # Variable traces registered on the Tcl interpreter would otherwise
            # keep the destroyed screen (and its services/caches) alive forever;
            # sweep them and free the old screen's memory right away.
            from .ui.varcleanup import purge_orphan_variable_traces
            purge_orphan_variable_traces()
            gc.collect()
        self._current = screen
        screen.pack(fill="both", expand=True)

    def show_main_menu(self) -> None:
        from .ui.windows.main_menu import MainMenuScreen
        self._swap(MainMenuScreen(self.root, self))

    def show_settings(self, first_run: bool = False) -> None:
        from .ui.windows.settings import SettingsScreen
        self._swap(SettingsScreen(self.root, self, first_run=first_run))

    def show_mod_list(self) -> None:
        from .ui.windows.mod_list import ModListScreen
        self._swap(ModListScreen(self.root, self))

    def show_mod_editor(self, mod: Mod) -> None:
        from .ui.windows.mod_editor import ModEditorScreen

        loading = _LoadingScreen(self.root, self, mod.name)
        self._swap(loading)
        if self._current is not loading:
            return
        repo = self.repo
        game_path = Path(self.settings.current.game_path)
        stop = loading.stop

        def failed(exc):
            self.show_mod_list()
            messagebox.showerror(self.t("editor.loading", name=mod.name), str(exc), parent=self.root)

        def opened(prepared):
            try:
                screen = ModEditorScreen(self.root, self, mod, prepared=prepared)
            except Exception as exc:
                failed(exc)
                return
            self._swap(screen)
            screen.context.warm_sprites()
            self.settings.add_recent_mod(mod.id)

        BackgroundRead(loading, lambda: ModEditorScreen.prepare(mod, repo, game_path, stop=stop),
                       opened, failed)

    # --- helpers ---------------------------------------------------------
    @property
    def t(self) -> Translator:
        return self.translator

    @property
    def palette(self):
        return self.theme.palette

    def _maximize(self) -> None:
        """Start maximized ("zoomed" on Windows; X11 uses the -zoomed attribute)."""
        try:
            self.root.state("zoomed")
        except tk.TclError:
            try:
                self.root.attributes("-zoomed", True)
            except tk.TclError:
                pass                      # WM without maximize support: keep centered

    def _center(self, w: int, h: int) -> None:
        x = (self.root.winfo_screenwidth() - w) // 2
        y = (self.root.winfo_screenheight() - h) // 2
        self.root.geometry(f"{w}x{h}+{x}+{max(0, y - 20)}")

    def _load_icon(self) -> None:
        if Paths.LOGO_SMALL.exists():
            try:
                self._icon_ref = ImageTk.PhotoImage(Image.open(Paths.LOGO_SMALL))
                self.root.iconphoto(True, self._icon_ref)
            except Exception:
                pass


class _LoadingScreen(ttk.Frame):
    """Indicate background workspace preparation and cancel it if the app closes."""

    def __init__(self, master, app, mod_name: str):
        super().__init__(master, style="TFrame")
        self.stop = Event()
        box = ttk.Frame(self, style="Card.TFrame", padding=32)
        box.place(relx=0.5, rely=0.45, anchor="center")
        ttk.Label(box, text=app.t("editor.loading", name=mod_name),
                  style="Heading.TLabel").pack(pady=(0, 14))
        self._bar = ttk.Progressbar(box, mode="indeterminate", length=380)
        self._bar.pack()
        self._bar.start()
        ttk.Label(box, text=app.t("editor.loading_index"), style="CardMuted.TLabel").pack(pady=(10, 0))
        self.bind("<Destroy>", self._on_destroy)

    def _on_destroy(self, event) -> None:
        if event.widget is self:
            self.stop.set()
