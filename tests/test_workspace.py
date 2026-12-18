import os
import subprocess
import tempfile
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event

from PIL import Image

from anka.config.settings import Settings
from anka.domain.mod import Mod, ModContext
from anka.services.country_diplomacy import CountryDiplomacy
from anka.services.country_service import CountryService
from anka.services.file_manager import FileManager, preview_image
from anka.services.mechanics_service import FOLDERS, MechanicsService, template
from anka.services.mod_repository import ModRepository
from anka.services.workspace_history import WorkspaceHistory


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.game = self.temp / "game"
        self.game.mkdir()
        self.mod = self.temp / "testmod"
        self.mod.mkdir()
        self.descriptor = self.temp / "testmod.mod"
        self.outer = b'\xef\xbb\xbfname="Test"\r\n# version="skip"\r\nversion = "1.0" # note\r\n'
        self.descriptor.write_bytes(self.outer)
        self.model = Mod("testmod", "Test", self.mod, self.descriptor)
        self.context = ModContext(self.model, self.game)

    def history(self):
        return WorkspaceHistory(self.mod, self.descriptor, storage=self.temp / "history")

    def test_undo_redo_persistent_checkpoint_and_binary(self):
        binary = self.mod / "icon.dds"
        binary.write_bytes(b"\x00\x01\xff")
        (self.mod / "empty").mkdir()
        history = self.history()
        history.checkpoint("Before import")
        binary.unlink()
        (self.mod / "empty").rmdir()
        (self.mod / "new").mkdir()
        (self.mod / "new" / "file.txt").write_text("new", encoding="utf-8")
        self.descriptor.write_bytes(b'name="After"\n')
        self.assertTrue(history.capture("Import"))
        self.assertFalse(history.capture("No changes"))
        self.assertEqual(history.step(-1), "Workspace opened")
        self.assertEqual(binary.read_bytes(), b"\x00\x01\xff")
        self.assertTrue((self.mod / "empty").is_dir())
        self.assertFalse((self.mod / "new").exists())
        self.assertEqual(self.descriptor.read_bytes(), self.outer)
        reopened = self.history()
        self.assertEqual(reopened.step(1), "Import")
        self.assertFalse(binary.exists())
        self.assertEqual(reopened.restore(0), "Before import")
        self.assertTrue(binary.exists())
        reopened.step(-1)
        self.assertFalse(binary.exists())

    def test_type_change_and_redo_branch(self):
        node = self.mod / "item"
        node.write_bytes(b"\x00")
        history = self.history()
        node.unlink()
        node.mkdir()
        (node / "child").write_bytes(b"\x01")
        history.capture()
        history.step(-1)
        self.assertEqual(node.read_bytes(), b"\x00")
        history.step(1)
        self.assertEqual((node / "child").read_bytes(), b"\x01")
        history.step(-1)
        node.write_bytes(b"Other branch")
        history.capture()
        self.assertFalse(history.can_redo)

    def test_opening_snapshot_reuses_blobs_and_detects_external_edits(self):
        paths = [self.mod / f"file_{i}.txt" for i in range(70)]
        for path in paths:
            path.write_bytes(b"before")
        initial = self.history()
        blobs = set(initial.blobs.iterdir())
        self.assertEqual(len(blobs), 2)  # Shared contents plus the launcher descriptor.

        reopened = self.history()
        self.assertFalse(reopened.can_undo)
        self.assertEqual(set(reopened.blobs.iterdir()), blobs)
        stamp = paths[0].stat()
        paths[0].write_bytes(b"edited")
        os.utime(paths[0], ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        reopened = self.history()
        self.assertTrue(reopened.can_undo)
        self.assertEqual(reopened.step(-1), "Workspace opened")
        self.assertEqual(paths[0].read_bytes(), b"before")

    def test_cancelled_opening_does_not_publish_snapshot(self):
        path = self.mod / "edited.txt"
        history = self.history()
        index_before = history.index.read_bytes()
        path.write_bytes(b"External edit")
        stop = Event()
        stop.set()
        with self.assertRaises(CancelledError):
            WorkspaceHistory(self.mod, self.descriptor, storage=self.temp / "history", stop=stop)
        self.assertEqual(history.index.read_bytes(), index_before)
        self.assertEqual(path.read_bytes(), b"External edit")

    def test_restore_protects_untracked_vcs_files(self):
        history = self.history()
        folder = self.mod / "created"
        folder.mkdir()
        (folder / "file").write_bytes(b"keep")
        (folder / ".git").mkdir()
        history.capture()
        with self.assertRaises(OSError):
            history.step(-1)
        self.assertEqual((folder / "file").read_bytes(), b"keep")
        self.assertTrue((folder / ".git").exists())

    def test_version_edit_preserves_format_and_updates_both_descriptors(self):
        internal = self.mod / "descriptor.mod"
        internal.write_bytes(b'name="Test"\nreplace_path="common/bop"\n')
        history = self.history()
        ModRepository(Settings()).save_versions(self.model, "2.5", "1.20.*")
        self.assertIn(b'# version="skip"\r\nversion = "2.5" # note\r\n', self.descriptor.read_bytes())
        self.assertIn(b'replace_path="common/bop"\n', internal.read_bytes())
        self.assertIn(b'supported_version = "1.20.*"', internal.read_bytes())
        history.step(-1)
        self.assertEqual(self.descriptor.read_bytes(), self.outer)
        self.assertNotIn(b"2.5", internal.read_bytes())

    def test_dds_tga_import_and_preview(self):
        directory = self.mod / "gfx"
        directory.mkdir()
        manager = FileManager(self.mod)
        for suffix in ("dds", "tga"):
            source = self.temp / f"My texture.{suffix}"
            Image.new("RGBA", (64, 32), (20, 40, 60, 120)).save(source)
            [(src, target)] = manager.imports(Path("gfx"), [source])
            manager.copy_file(src, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            image, detail = preview_image(target, (48, 48))
            self.assertEqual(image.size, (48, 24))
            self.assertIn("64 × 32", detail)
        with self.assertRaises(ValueError):
            manager.path("../not-the-mod")
        self.assertEqual(manager.imports(Path("gfx"), [directory / "My texture.dds"]), [])

    def test_links_are_not_followed(self):
        outside = self.temp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_bytes(b"keep")
        link = self.mod / "link"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError as exc:
            if os.name != "nt":
                self.skipTest(f"Creating symlinks is not allowed: {exc}")
            # Windows allows unprivileged directory junctions but not always
            # symbolic links, so exercise the same containment check on one.
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                    capture_output=True, check=False)
            if result.returncode:
                self.skipTest(f"Creating links and junctions is not allowed: {exc}")
        history = self.history()
        history.checkpoint("With link")
        self.assertFalse(history.can_undo)
        self.assertEqual(FileManager(self.mod).children(Path(".")), [])
        with self.assertRaises(ValueError):
            FileManager(self.mod).path("link/keep.txt")

    def test_mechanics_templates_layering_and_copy(self):
        for kind, folder in FOLDERS.items():
            svc = MechanicsService(self.context, kind)
            with self.subTest(kind=kind):
                vanilla = self.game / folder / "vanilla.txt"
                vanilla.parent.mkdir(parents=True)
                sample = template(kind, "example")
                vanilla.write_text(sample, encoding="utf-8")
                self.assertFalse(svc.files())
                source, = svc.files(True)
                self.assertFalse(source.editable)
                copied = svc.copy(source)
                self.assertEqual(copied.path.read_bytes(), vanilla.read_bytes())
                self.assertEqual(svc.ids(), ["example"])
                self.assertEqual(svc.validate(sample), [])
                with self.assertRaises(ValueError):
                    svc.create("example")
                with self.assertRaises(Exception):
                    svc.save(copied, "this = { } }")
                self.assertEqual(copied.path.read_text(encoding="utf-8"), sample)
        bop = MechanicsService(self.context, "balance_of_power")
        warnings = bop.validate("b = { side = { id = l range = { id = r min = 0.5 max = 0.1 } } }")
        self.assertTrue(any("min < max" in warning for warning in warnings))

    def test_mechanics_removes_single_definition_without_touching_its_neighbours(self):
        for kind, folder in FOLDERS.items():
            with self.subTest(kind=kind):
                service = MechanicsService(self.context, kind)
                original = self.mod / folder / "combined.txt"
                original.parent.mkdir(parents=True, exist_ok=True)
                source = template(kind, "first") + "# Keep this comment\n" + template(kind, "second")
                if kind == "bookmarks":
                    source = source.replace("\n}\n# Keep this comment\nbookmarks = {\n",
                                            "\n# Keep this comment\n")
                source = "\ufeff" + source.replace("\n", "\r\n")
                original.write_bytes(source.encode("utf-8"))
                [ref] = service.files()
                first, second = service.definition_entries(source)
                self.assertEqual((first.name, second.name), ("first", "second"))
                original.write_bytes(source.encode("utf-8") + b"# External edit\r\n")
                with self.assertRaisesRegex(ValueError, "changed on disk"):
                    service.remove_definition(ref, source, first)
                original.write_bytes(source.encode("utf-8"))
                service.remove_definition(ref, source, first)
                updated = original.read_bytes()
                self.assertIn(b"# Keep this comment\r\n", updated)
                self.assertIn(source[second.start:second.end].encode("utf-8"), updated)
                self.assertEqual(service.ids(), ["second"])

    def test_mechanics_deletes_only_mod_files_and_supports_undo(self):
        service = MechanicsService(self.context, "autonomy")
        base = self.game / service.folder / "base.txt"
        base.parent.mkdir(parents=True)
        base.write_text(template("autonomy", "base"), encoding="utf-8")
        [vanilla] = service.files(True)
        with self.assertRaisesRegex(ValueError, "current mod"):
            service.delete_file(vanilla)
        ref = service.copy(vanilla)
        history = self.history()
        service.delete_file(ref)
        self.assertTrue(base.is_file())
        self.assertFalse(ref.path.exists())
        self.assertEqual(service.files(True), [vanilla])
        history.step(-1)
        self.assertEqual(ref.path.read_bytes(), base.read_bytes())

    def test_country_assignments_preserve_nested_effects_and_comments(self):
        folder = self.game / "history/countries"
        folder.mkdir(parents=True)
        history = (b'# preserve all notes\r\ncapital=1\r\n'
                   b'if = { limit = { always = yes } set_autonomy = { target = COL '
                   b'autonomous_state = autonomy_colony } }\r\n'
                   b'set_autonomy = {\r\n\ttarget = CAN\r\n\tautonomous_state = autonomy_dominion\r\n'
                   b'\tend_wars = no # custom\r\n}\r\n')
        original = folder / "ENG - Britain.txt"
        original.write_bytes(history)
        edit = CountryDiplomacy(CountryService(self.context))
        rows, _ = edit.read("ENG")
        self.assertIsNone(rows[0].index)
        self.assertEqual(rows[0].values["autonomy_state"], "autonomy_colony")
        override = edit.set_effect("ENG", "Britain", "set_autonomy",
                                   {"target": "CAN", "autonomy_state": "new_level",
                                    "freedom_level": "0.4"}, rows[1].index)
        self.assertEqual(override.name, original.name)
        self.assertIn(b'end_wars = no # custom\r\n', override.read_bytes())
        self.assertIn(b'autonomous_state = new_level', override.read_bytes())
        self.assertIn(b'autonomous_state = autonomy_colony', override.read_bytes())
        self.assertEqual(original.read_bytes(), history)
        edit.set_effect("ENG", "Britain", "set_power_balance",
                        {"id": "balance", "left_side": "a", "right_side": "b", "set_value": "-0.3"})
        self.assertEqual(edit.read("ENG")[0][-1].values["set_value"], "-0.3")
        edit.set_setup("ENG", "Britain", set_convoys="35", starting_train_buffer="2")
        self.assertEqual(edit.read("ENG")[1]["set_convoys"], "35")
        edit.set_setup("ENG", "Britain", set_convoys="")
        self.assertEqual(edit.read("ENG")[1]["set_convoys"], "")
        with self.assertRaises(ValueError):
            edit.set_setup("ENG", "Britain", set_fuel_ratio="2.0")


if __name__ == "__main__":
    unittest.main()
