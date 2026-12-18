import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock

from anka.domain.mod import Mod, ModContext
from anka.editors.startup_dialogs import FeaturedCountriesDialog, StartupArtDialog
from anka.editors.startup_preview import StartupPreview
from anka.ui.theme import ThemeManager
from anka.ui.windows.mod_editor import ModEditorScreen


class StartupUiTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        errors = []
        self.root.report_callback_exception = lambda _type, error, _trace: errors.append(error)

        def cleanup():
            self.root.destroy()
            self.assertEqual(errors, [])

        self.addCleanup(cleanup)

    def test_footer_keeps_full_height_and_buttons_open_the_expected_dialogs(self):
        self.root.tk.call("tk", "scaling", 2.7)
        palette = ThemeManager(self.root).apply("dark")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        mod = Path(temp.name)
        bookmarks = mod / "common/bookmarks"
        bookmarks.mkdir(parents=True)
        (bookmarks / "start.txt").write_text(
            "bookmarks = { bookmark = { name = START date = 1936.1.1.12 } }", encoding="utf-8")
        editor = SimpleNamespace(context=ModContext(Mod("test", "test", mod), mod / "game"),
                                 palette=palette, t=lambda key: key, loc_get=lambda *_: "")
        preview = StartupPreview(self.root, editor)
        preview.geometry("840x600")
        self.root.update()

        for button in (preview.edit_countries, preview.art, preview.close_button):
            self.assertTrue(button.winfo_viewable(), button.cget("text"))
            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight(), button.cget("text"))
        for button, kind in ((preview.edit_countries, FeaturedCountriesDialog),
                             (preview.art, StartupArtDialog)):
            button.invoke()
            self.root.update()
            dialog, = [child for child in preview.winfo_children() if isinstance(child, kind)]
            dialog.destroy()
            self.assertIs(preview.grab_current(), preview)
        self.root.bind_all("<MouseWheel>", lambda _event: None)
        prior_binding = self.root.bind_all("<MouseWheel>").strip()
        inspector_canvas = preview.grid_picker.master.master
        inspector_canvas.event_generate("<Enter>")
        self.assertNotEqual(self.root.bind_all("<MouseWheel>").strip(), prior_binding)
        preview.close_button.invoke()
        self.assertFalse(preview.winfo_exists())
        self.assertEqual(self.root.bind_all("<MouseWheel>").strip(), prior_binding)

    def test_workspace_defers_history_actions_while_native_popdown_owns_grab(self):
        # Only initialize the frame; this test exercises the real Tk grab with
        # stubbed history so it doesn't need a game installation or a workspace.
        workspace = ModEditorScreen.__new__(ModEditorScreen)
        ttk.Frame.__init__(workspace, self.root)
        workspace.pack()
        workspace.history = Mock()
        workspace._busy = False
        workspace._modules = {}
        workspace._active = None
        workspace._capture = Mock()
        workspace._flush_active = Mock(return_value=True)
        combo = ttk.Combobox(workspace, values=("One", "Two"), state="readonly")
        combo.pack()
        self.root.update()
        self.root.tk.call("ttk::combobox::Post", combo._w)
        self.root.update()
        try:
            grab = self.root.tk.call("grab", "current", workspace._w)
            self.assertTrue(str(grab).endswith(".popdown"), grab)
            workspace._capture_idle()
            workspace._autosave()
            workspace.after_cancel(workspace._autosave_job)
            workspace.undo()
            workspace._capture.assert_not_called()
            workspace._flush_active.assert_not_called()
            workspace.history.step.assert_not_called()
        finally:
            self.root.tk.call("ttk::combobox::Unpost", combo._w)
        workspace._capture_idle()
        workspace._capture.assert_called_once_with("Workspace edits")
