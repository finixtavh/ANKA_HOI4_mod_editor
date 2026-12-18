import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

from anka.core.localisation import LocFile
from anka.core.pdx import parse_file
from anka.domain.mod import Mod, ModContext
from anka.services.building_service import (
    BuildingDocRef,
    BuildingDocument,
    BuildingEntry,
    BuildingService,
)
from anka.services.workspace_paths import atomic_write

BASE_FILE = """
buildings = {
    bunker = {
        base_cost = 1000
        value = 0
        icon_frame = 4
        only_costal = yes
        level_cap = { province_max = 10 }
        state_modifiers = { local_manpower = 0.05 }
        custom_note = keep
    }
}
"""

EXTRA_FILE = """
buildings = {
    infrastructure = {
        base_cost = 3000
        value = 1
        icon_frame = 1
        level_cap = { state_max = 5 }
    }
    shared_depot = {
        base_cost = 1500
        icon_frame = 2
        level_cap = { state_max = 4 shares_slots = yes }
    }
}
"""

CUSTOM_FILE = """
buildings = {
    custom_plant = {
        base_cost = 2500
        icon_frame = 2
        level_cap = { state_max = 4 }
        custom_note = keep
    }
}
"""


class BuildingServiceDocumentsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.game, self.dep, self.mod = root / "game", root / "dep", root / "mod"
        self.mod.mkdir(parents=True)
        self.write(self.game, "common/buildings/00_base.txt", BASE_FILE)
        self.write(self.game, "common/buildings/00_extra.txt", EXTRA_FILE)
        self.write(self.dep, "common/buildings/dep.txt", """
buildings = {
    dep_building = { base_cost = 500 icon_frame = 1 level_cap = { state_max = 2 } }
    bunker = { base_cost = 900 icon_frame = 4 level_cap = { province_max = 8 } }
}
""")
        self.write(self.mod, "common/buildings/00_base.txt", """
buildings = {
    bunker = { base_cost = 1200 icon_frame = 4 only_costal = yes level_cap = { province_max = 12 } }
}
""")
        self.write(self.mod, "common/buildings/custom.txt", CUSTOM_FILE)
        self.context = ModContext(Mod("test", "Test", self.mod), self.game,
                                  [Mod("dep", "Dep", self.dep)])
        self.service = BuildingService(self.context)

    @staticmethod
    def write(root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_layer_listing_precedence_and_catalogue(self):
        refs = self.service.list_docs(True)
        pairs = [(r.rel_file, r.is_vanilla, r.edited) for r in refs]
        self.assertIn(("common/buildings/00_base.txt", False, True), pairs)
        self.assertIn(("common/buildings/custom.txt", False, False), pairs)
        self.assertIn(("common/buildings/dep.txt", True, False), pairs)
        # The edited mod overrides the base file with the same relative path.
        self.assertNotIn(("common/buildings/00_base.txt", True, False), pairs)
        # Dependency files are listed even without vanilla; pure game files aren't.
        no_vanilla = {r.rel_file: r.is_vanilla
                      for r in self.service.list_docs(include_vanilla=False)}
        self.assertEqual(no_vanilla, {
            "common/buildings/00_base.txt": False,
            "common/buildings/custom.txt": False,
            "common/buildings/dep.txt": True,
        })

        # Mod > dependency > base game, for both whole files and single entries.
        self.assertEqual(self.service.get("bunker").base_cost, 1200)
        self.assertEqual(self.service.get("bunker").max_level, 12)
        self.assertTrue(self.service.get("bunker").only_coastal)
        self.assertEqual(self.service.get("bunker").scope, "province")
        self.assertEqual(self.service.get("dep_building").base_cost, 500)
        self.assertEqual(self.service.get("infrastructure").max_level, 5)
        shared = self.service.get("shared_depot")
        self.assertEqual((shared.scope, shared.shares_slots), ("shared", True))
        self.assertIn("dep_building", {b.name for b in self.service.state_buildings()})
        self.assertNotIn("dep_building", {b.name for b in self.service.province_buildings()})
        self.assertEqual({b.name for b in self.service.province_buildings()},
                         {"bunker"})

        target = self.service.mod_target_doc()
        self.assertEqual(target.ref.rel_file, "common/buildings/00_base.txt")
        self.assertFalse(target.ref.is_vanilla)

    def test_edit_save_guards_copy_and_delete(self):
        mod_ref = next(r for r in self.service.list_docs(False)
                       if r.rel_file == "common/buildings/custom.txt")
        doc = self.service.load(mod_ref)
        entry = doc.find("custom_plant")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.other_keys(), ["custom_note"])
        self.assertEqual(entry.definition().base_cost, 2500)
        self.assertEqual(entry.icon_frame, 2)

        self.assertEqual(entry.set_scope("province"), None)
        entry.set_max_level(3)
        entry.set_only_coastal(True)
        entry.set_base_cost(3100)
        entry.set_value(2)
        entry.set_icon_frame(5)
        entry.add_modifier("state_modifiers", "local_manpower", "0.05")
        entry.add_modifier("country_modifiers", "political_power_factor", "0.01")
        country = entry.modifiers("country_modifiers")[0]
        entry.set_modifier_value(country, "0.02")
        self.service.save(doc)

        reloaded = BuildingService(self.context).load(mod_ref)
        again = reloaded.find("custom_plant")
        self.assertEqual(again.scope, "province")
        self.assertEqual(again.max_level, 3)
        self.assertTrue(again.only_coastal)
        self.assertEqual((again.base_cost, again.value, again.icon_frame),
                         (3100, 2, 5))
        self.assertEqual(again.modifiers("state_modifiers")[0].key, "local_manpower")
        self.assertEqual(again.modifiers("country_modifiers")[0].value.raw, "0.02")
        self.assertEqual(again.other_keys(), ["custom_note"])
        self.assertTrue(again.block.get_scalar("show_modifier") in ("yes", "true"))
        saved = parse_file(mod_ref.path).get_block("buildings").get_block("custom_plant")
        self.assertEqual(saved.get_block("state_modifiers").get_scalar("local_manpower"),
                         "0.05")
        self.assertEqual(saved.get_block("country_modifiers").get_block("modifiers")
                         .get_scalar("political_power_factor"), "0.02")
        self.assertEqual(saved.get_scalar("custom_note"), "keep")

        # Every setter rejects bad input rather than writing it.
        for call in (lambda: entry.set_scope("world"), lambda: entry.set_base_cost(0),
                     lambda: entry.set_value(-1), lambda: entry.set_max_level(0),
                     lambda: entry.set_icon_frame(0),
                     lambda: entry.add_modifier("state_modifiers", "bad-key", "1"),
                     lambda: entry.add_modifier("state_modifiers", "key", "nope"),
                     lambda: entry.add_modifier("state_modifiers", "key", "nan"),
                     lambda: entry.set_modifier_value(country, "nope"),
                     lambda: entry.modifiers("unknown")):
            with self.assertRaises(ValueError):
                call()

        vanilla_ref = next(r for r in self.service.list_docs(True)
                           if r.rel_file == "common/buildings/dep.txt")
        vanilla_doc = self.service.load(vanilla_ref)
        with self.assertRaises(PermissionError):
            self.service.save(vanilla_doc)
        with self.assertRaises(PermissionError):
            self.service.delete_file(vanilla_ref)

        copied = self.service.copy_to_mod(vanilla_ref)
        self.assertFalse(copied.is_vanilla)
        self.assertEqual(copied.path.read_bytes(), vanilla_ref.path.read_bytes())
        # The copied mod file now shadows the dependency file.
        refs = {r.rel_file: r for r in self.service.list_docs(True)}
        self.assertFalse(refs["common/buildings/dep.txt"].is_vanilla)

        mod_refs = [r for r in self.service.list_docs(False) if not r.is_vanilla]
        custom_ref = next(r for r in mod_refs
                          if r.rel_file == "common/buildings/custom.txt")
        self.service.delete_file(custom_ref)
        self.assertFalse(custom_ref.path.exists())
        self.assertIsNone(BuildingService(self.context).get("custom_plant"))
        # Removing the copied override exposes the dependency/lower layer again.
        self.service.delete_file(copied)
        dep_ref = next(r for r in self.service.list_docs(True)
                       if r.rel_file == "common/buildings/dep.txt")
        self.assertTrue(dep_ref.is_vanilla)

    def test_mod_target_generates_plain_unique_names_without_anka_prefix(self):
        empty_mod = Path(self.mod.parent / "empty")
        empty_mod.mkdir()
        context = ModContext(Mod("empty", "Empty", empty_mod), self.game)
        service = BuildingService(context)
        doc = service.mod_target_doc()
        self.assertFalse(doc.ref.is_vanilla)
        self.assertEqual(doc.ref.rel_file, "common/buildings/buildings.txt")
        self.assertNotIn("anka_", doc.ref.rel_file)
        self.assertEqual(doc.entries(), [])
        entry = service.add_entry(doc, "new_thing")
        service.save(doc)
        self.assertTrue(doc.ref.path.exists())
        self.assertIn(entry.name, service.buildings())

        # An existing target file is reused; generated neighbours stay plain too.
        again = BuildingService(context)
        target = again.mod_target_doc()
        self.assertEqual(target.ref.rel_file, doc.ref.rel_file)
        unique_rel = context.generated_rel("common/buildings/buildings.txt",
                                           unique=True)
        self.assertEqual(unique_rel, "common/buildings/buildings_2.txt")
        self.assertNotIn("anka_", unique_rel)

    def test_create_doc_validation_and_uniqueness(self):
        doc = self.service.create_doc("extra")
        self.assertEqual(doc.ref.rel_file, "common/buildings/extra.txt")
        self.assertEqual(doc.entries(), [])
        self.service.save(doc)
        self.assertTrue(doc.ref.path.exists())
        self.assertEqual(parse_file(doc.ref.path).get_block("buildings").items, [])
        for bad in ("", "  ", ".hidden", "../escape.txt", "a/b.txt", "bad name.txt"):
            with self.assertRaises(ValueError):
                self.service.create_doc(bad)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.create_doc("extra.txt")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.create_doc("EXTRA")

    def test_entry_crud_and_modifier_scripts(self):
        mod_ref = next(r for r in self.service.list_docs(False)
                       if r.rel_file == "common/buildings/custom.txt")
        doc = self.service.load(mod_ref)
        count = len(doc.entries())

        for bad_name in ("Bad-Name", "1leading", "", "has space"):
            with self.assertRaises(ValueError):
                self.service.add_entry(doc, bad_name)
        for kwargs in ({"scope": "world"}, {"base_cost": 0}, {"base_cost": True},
                       {"max_level": 0}, {"icon_frame": 0}, {"value": -1},
                       {"state_modifiers": "local_manpower = wrong"},
                       {"country_modifiers": 'political_power_factor = "0.1"'},
                       {"state_modifiers": "local-manpower = 0.1"}):
            with self.assertRaises(ValueError):
                self.service.add_entry(doc, "broken", **kwargs)
        self.assertEqual(len(doc.entries()), count)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.add_entry(doc, "custom_plant")

        entry = self.service.add_entry(
            doc, "test_tower", scope="shared", max_level=4, base_cost=1234,
            value=2, icon_frame=6, coastal=True,
            state_modifiers="local_manpower = 0.05\nstability_factor = 0.1",
            country_modifiers="political_power_factor = 0.01")
        self.assertEqual(entry.scope, "shared")
        self.assertEqual(entry.max_level, 4)
        self.assertTrue(entry.only_coastal)
        self.assertEqual(entry.base_cost, 1234)
        self.assertEqual(entry.value, 2)
        self.assertEqual(entry.icon_frame, 6)
        self.assertEqual(len(entry.modifiers("state_modifiers")), 2)
        self.assertEqual(entry.block.get_block("state_modifiers")
                         .get_scalar("local_manpower"), "0.05")
        self.assertEqual(entry.block.get_block("country_modifiers")
                         .get_block("modifiers")
                         .get_scalar("political_power_factor"), "0.01")
        self.assertEqual(entry.block.get_scalar("show_modifier"), "yes")
        self.assertIn("local_manpower", entry.modifier_script("state_modifiers"))

        entry.remove_modifier("country_modifiers",
                              entry.modifiers("country_modifiers")[0])
        self.assertIsNone(entry.block.get_block("country_modifiers"))
        self.assertEqual(entry.block.get_scalar("show_modifier"), "yes")
        entry.set_modifier_script("state_modifiers", "")
        self.assertEqual(entry.modifiers("state_modifiers"), [])
        self.assertIsNone(entry.block.get_block("state_modifiers"))
        self.assertIsNone(entry.block.get_ci("show_modifier"))
        with self.assertRaises(ValueError):
            entry.set_modifier_script("state_modifiers", "local_manpower = nope")
        self.assertEqual(entry.modifiers("state_modifiers"), [])

        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.rename_entry(doc, entry, "custom_plant")
        self.service.rename_entry(doc, entry, "renamed_tower")
        self.assertEqual(entry.name, "renamed_tower")
        self.assertIsNone(doc.find("test_tower"))

        clone = self.service.duplicate_entry(doc, entry, "renamed_tower_two")
        self.assertEqual(clone.base_cost, 1234)
        self.assertEqual(clone.scope, "shared")
        clone.set_base_cost(999)
        self.assertEqual(entry.base_cost, 1234)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.duplicate_entry(doc, entry, "renamed_tower")

        self.service.remove_entry(doc, entry)
        self.assertIsNone(doc.find("renamed_tower"))
        self.assertIsNotNone(doc.find("renamed_tower_two"))
        self.service.save(doc)
        fresh = BuildingService(self.context)
        self.assertIsNone(fresh.get("renamed_tower"))
        self.assertEqual(fresh.get("renamed_tower_two").base_cost, 999)
        self.assertEqual(fresh.get("custom_plant").base_cost, 2500)

    def test_validation_reports_expected_issue_codes(self):
        self.write(self.mod, "common/buildings/bad.txt", """
buildings = {
    Bad-Id = { base_cost = 100 icon_frame = 1 level_cap = { state_max = 2 } }
    dup_building = { base_cost = 10 icon_frame = 1 level_cap = { state_max = 2 } }
    no_cost = { value = 0 icon_frame = 1 level_cap = { state_max = 2 } }
    block_cost = { base_cost = { x = 1 } icon_frame = 1 level_cap = { state_max = 2 } }
    zero_cost = { base_cost = 0 icon_frame = 1 level_cap = { state_max = 2 } }
    bad_value = { base_cost = 10 value = -2 icon_frame = 1 level_cap = { state_max = 2 } }
    no_cap = { base_cost = 10 icon_frame = 1 }
    bad_level = { base_cost = 10 icon_frame = 1 level_cap = { state_max = 0 } }
    empty_cap = { base_cost = 10 icon_frame = 1 level_cap = { shares_slots = yes } }
    bad_icon = { base_cost = 10 icon_frame = 0 level_cap = { state_max = 2 } }
    bad_mod = { base_cost = 10 icon_frame = 1 level_cap = { state_max = 2 }
                state_modifiers = { local_manpower = nope } }
    unknown_mod = { base_cost = 10 icon_frame = 1 level_cap = { state_max = 2 }
                    state_modifiers = { mystery_modifier = 0.1 } }
}
""")
        self.write(self.mod, "common/buildings/dup.txt", """
buildings = {
    dup_building = { base_cost = 20 icon_frame = 1 level_cap = { state_max = 2 } }
}
""")
        service = BuildingService(self.context)
        refs = [r for r in service.list_docs(False)
                if not r.is_vanilla and r.rel_file in (
                    "common/buildings/bad.txt", "common/buildings/dup.txt")]
        docs = [service.load(r) for r in refs]
        issues = service.validate(docs, known_modifiers={"local_manpower"},
                                  loc_has=lambda key: key != "no_cap",
                                  language="english")
        by_code = {}
        for issue in issues:
            by_code.setdefault(issue.code, []).append(issue)

        def one(code, subject=None):
            matches = [i for i in by_code.get(code, [])
                       if subject is None or i.subject == subject]
            self.assertTrue(matches, f"missing {code} for {subject}")
            return matches[0]

        self.assertEqual(one("bad_id").severity, "error")
        duplicate = one("duplicate_id", "dup_building")
        self.assertEqual(duplicate.detail, "common/buildings/bad.txt")
        self.assertEqual(one("duplicate_id", "dup_building").rel_file,
                         "common/buildings/dup.txt")
        self.assertEqual((one("bad_cost", "no_cost").detail,
                          one("bad_cost", "no_cost").severity), ("missing", "error"))
        self.assertEqual(one("bad_cost", "block_cost").detail, "block")
        self.assertEqual(one("bad_cost", "zero_cost").detail, "0")
        self.assertEqual(one("bad_value", "bad_value").severity, "error")
        self.assertEqual(one("missing_level_cap", "no_cap").severity, "warning")
        self.assertEqual(one("missing_level_cap", "empty_cap").severity, "warning")
        self.assertIn("state_max = 0", one("bad_level", "bad_level").detail)
        self.assertEqual(one("bad_icon_frame", "bad_icon").severity, "warning")
        self.assertIn("state_modifiers.local_manpower = nope",
                      one("bad_modifier", "bad_mod").detail)
        self.assertEqual(one("unknown_modifier", "unknown_mod").detail,
                         "mystery_modifier")
        self.assertEqual(one("missing_loc", "no_cap").detail, "english")
        self.assertEqual({i.subject for i in by_code["missing_loc"]}, {"no_cap"})

        # A clean mod doc with known modifiers and full localisation is issue-free.
        clean_ref = next(r for r in service.list_docs(False)
                         if r.rel_file == "common/buildings/custom.txt")
        clean = service.load(clean_ref)
        self.assertEqual(service.validate([clean], known_modifiers=set(),
                                          loc_has=lambda key: True), [])

    def test_creator_rolls_back_loc_when_definition_write_fails(self):
        service = BuildingService(self.context)
        real_write = atomic_write

        def fail_definition(path, *, data):
            if str(path).endswith("rollback_test.txt"):
                raise OSError("disk full")
            real_write(path, data=data)

        with patch("anka.services.building_service.atomic_write", side_effect=fail_definition):
            with self.assertRaises(OSError):
                service.create("rollback_test", name="Rollback")
        self.assertFalse((self.mod / "common/buildings/rollback_test.txt").exists())
        self.assertFalse(
            (self.mod / "localisation/english/building_rollback_test_l_english.yml").exists())

    def test_creator_generated_names_are_unique_and_prefixed_safely(self):
        # An unrelated mod file already using the natural filename forces a
        # collision-free generated name, without any ``anka_`` prefix.
        self.write(self.mod, "common/buildings/test_tower.txt", "buildings = { }\n")
        service = BuildingService(self.context)
        result = service.create("test_tower", name="Test Tower")
        self.assertEqual(result.name, "test_tower")
        written = sorted(p.name for p in (self.mod / "common/buildings").glob("test_tower*"))
        self.assertEqual(written, ["test_tower.txt", "test_tower_2.txt"])
        self.assertFalse(any(name.startswith("anka_")
                             for name in written + [p.name for p in
                                                    (self.mod / "localisation/english")
                                                    .glob("building_test_tower*")]))


class BuildingsEditorRegistrationTest(unittest.TestCase):
    def test_editor_registered_after_map_with_locales(self):
        import anka.editors  # noqa: F401  (populates EditorRegistry)
        from anka.editors import EditorRegistry
        from anka.editors.buildings import BuildingsEditor
        from anka.ui.windows.mod_editor import _SECTIONS

        ids = [cls.id for cls in EditorRegistry.all()]
        self.assertIn("buildings", ids)
        self.assertLess(ids.index("map"), ids.index("buildings"))
        cls = next(cls for cls in EditorRegistry.all() if cls.id == "buildings")
        self.assertIs(cls, BuildingsEditor)
        self.assertEqual((cls.name_key, cls.desc_key, cls.order),
                         ("editors.buildings.name", "editors.buildings.desc", 111))
        world = next(ids for name, ids in _SECTIONS if name == "World")
        self.assertEqual(world[world.index("map") + 1], "buildings")

        locales = {}
        for code in ("en", "ru", "uk"):
            path = Path(__file__).resolve().parents[1] / "locales" / f"{code}.json"
            locales[code] = json.loads(path.read_text(encoding="utf-8"))
        required = {key for key in locales["en"]
                    if key.startswith("buildings.") or key.startswith("editors.buildings.")}
        self.assertGreater(len(required), 40)
        self.assertIn("buildings.issue.duplicate_id", required)
        self.assertIn("buildings.dialog.title", required)
        for code, data in locales.items():
            missing = sorted(key for key in required if key not in data)
            self.assertEqual(missing, [], f"missing {code} keys")


class _FakePrompt:
    last = None

    def __init__(self, master, editor, title, label, on_submit, **kwargs):
        _FakePrompt.last = self
        self.on_submit = on_submit
        self.kwargs = kwargs

    def submit(self, value):
        self.on_submit(value)


class BuildingsEditorUiTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.errors = []
        self.root.report_callback_exception = (
            lambda _type, error, _trace: self.errors.append(error))
        self.addCleanup(self._cleanup)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game, self.mod = Path(temp.name) / "game", Path(temp.name) / "mod"
        self.mod.mkdir(parents=True)
        self.write(self.game, "common/buildings/00_base.txt", BASE_FILE)
        self.write(self.mod, "common/buildings/custom.txt", CUSTOM_FILE)
        LocFile("english").set("custom_plant", "Custom Plant").set(
            "custom_plant_desc", "Grows things.").set(
            "custom_plant_plural", "Custom Plants").save(
            self.mod / "localisation/english/buildings_l_english.yml")
        self.context = ModContext(Mod("test", "Test", self.mod), self.game)
        self.changes = []
        self.editor = self.make_editor()
        self.host = ttk.Frame(self.root)
        self.host.pack(fill="both", expand=True)
        self.widget = self.editor.build(self.host)
        self.widget.pack(fill="both", expand=True)
        self.root.update()

    def _cleanup(self):
        try:
            self.root.destroy()
        finally:
            self.assertEqual(self.errors, [])

    @staticmethod
    def write(root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def make_editor(self):
        from anka.editors.base import EditorServices
        from anka.editors.buildings import BuildingsEditor
        from anka.ui.i18n import Translator
        from anka.ui.theme import ThemeManager

        theme = ThemeManager(self.root)
        theme.apply("dark")
        services = EditorServices(
            t=Translator("en"), theme=theme,
            settings=SimpleNamespace(current=SimpleNamespace(language="en")),
            record_change=self.changes.append)
        return BuildingsEditor(self.context, services)

    def test_tree_inspector_editing_actions_and_vanilla_copy(self):
        editor, tree = self.editor, self.editor._tree
        root_file = "f::common/buildings/custom.txt"
        entry_iid = "e::common/buildings/custom.txt::0"
        self.assertEqual(tree.get_children(""), (root_file,))
        self.assertEqual(tree.get_children(root_file), (entry_iid,))
        self.assertIn("Custom Plant", tree.item(entry_iid, "text"))

        tree.selection_set(entry_iid)
        editor._on_select()
        self.root.update()
        inspector = editor.inspector
        self.assertEqual(inspector.entry.name, "custom_plant")
        self.assertTrue(inspector._editable)
        self.assertFalse(editor._placeholder.winfo_ismapped())
        self.assertTrue(inspector.winfo_ismapped())
        self.assertEqual(inspector._name_var.get(), "Custom Plant")
        self.assertEqual(inspector._desc_text.get("1.0", "end-1c"), "Grows things.")
        self.assertEqual(inspector._num_vars["base_cost"].get(), "2500")
        self.assertEqual(inspector._num_vars["max_level"].get(), "4")
        self.assertEqual(inspector._scope.get(), editor.t("buildings.scope.state"))

        inspector._num_vars["base_cost"].set("3100")
        inspector.flush_pending()
        self.assertEqual(inspector.entry.base_cost, 3100)
        inspector._name_var.set("Renamed Plant")
        inspector.flush_pending()
        inspector._desc_text.insert("end-1c", " Updated")
        inspector._commit_desc()
        self.assertEqual(editor.loc_get("custom_plant", "english"), "Renamed Plant")
        self.assertEqual(editor.loc_get("custom_plant_desc", "english"),
                         "Grows things. Updated")
        loc_path = self.mod / "localisation/english/buildings_l_english.yml"
        self.assertTrue(loc_path.exists())
        self.assertNotIn("anka_", loc_path.name)

        inspector._scope.set(editor.t("buildings.scope.province"))
        inspector._commit_scope()
        self.assertEqual(inspector.entry.scope, "province")
        self.root.update()
        self.assertEqual(inspector._num_vars["max_level"].get(), "4")

        editor.save_all()
        self.assertEqual(editor._dirty, set())
        parsed = parse_file(self.mod / "common/buildings/custom.txt")
        block = parsed.get_block("buildings").get_block("custom_plant")
        self.assertEqual(block.get_scalar("base_cost"), "3100")
        self.assertEqual(block.get_block("level_cap").get_scalar("province_max"), "4")
        self.assertEqual(block.get_scalar("custom_note"), "keep")

        # New building entry in the selected mod file.
        with patch("anka.editors.buildings.editor.TextPromptDialog", _FakePrompt):
            editor._new_entry()
        self.assertIn("custom_plant", _FakePrompt.last.kwargs["taken"])
        _FakePrompt.last.submit("new_factory")
        self.root.update()
        self.assertEqual(tree.selection(), ("e::common/buildings/custom.txt::1",))
        self.assertEqual(inspector.entry.name, "new_factory")
        self.assertEqual(editor._dirty, set())
        self.assertIsNotNone(BuildingService(self.context).get("new_factory"))

        # New file.
        with patch("anka.editors.buildings.editor.TextPromptDialog", _FakePrompt):
            editor._new_file()
        _FakePrompt.last.submit("extra")
        self.root.update()
        self.assertEqual(tree.selection(), ("f::common/buildings/extra.txt",))
        self.assertTrue((self.mod / "common/buildings/extra.txt").exists())
        self.assertFalse(inspector.winfo_ismapped())

        # Guided custom-building dialog + editor refresh/selection.
        from anka.editors.buildings.dialogs import NewBuildingDialog
        created = []
        dialog = NewBuildingDialog(editor._grid_root, editor, created.append)
        dialog._fields["cost"].set("oops")
        dialog._submit()
        self.assertTrue(dialog.winfo_exists())
        self.assertTrue(dialog._error.cget("text"))
        dialog._fields["building_id"].set("solar_plant")
        dialog._fields["name"].set("Solar Plant")
        dialog._fields["description"].set("Clean power")
        dialog._fields["cost"].set("4200")
        dialog._fields["scope"].set(editor.t("buildings.scope.province"))
        dialog._modifiers["state_modifiers"].insert("1.0", "local_manpower = 0.05")
        dialog._submit()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].name, "solar_plant")
        self.assertEqual(created[0].scope, "province")
        self.assertFalse(dialog.winfo_exists())

        before = len(self.changes)
        editor._building_created(created[0])
        self.root.update()
        self.assertEqual(self.changes[before:], ["Created building solar_plant"])
        self.assertEqual(tree.selection(), ("e::common/buildings/solar_plant.txt::0",))
        self.assertEqual(inspector.entry.name, "solar_plant")
        self.assertEqual(editor.loc_get("solar_plant", "english"), "Solar Plant")
        definition = parse_file(self.mod / "common/buildings/solar_plant.txt")
        body = definition.get_block("buildings").get_block("solar_plant")
        self.assertEqual(body.get_scalar("base_cost"), "4200")
        self.assertEqual(body.get_block("level_cap").get_scalar("province_max"), "5")
        self.assertEqual(body.get_block("state_modifiers").get_scalar("local_manpower"),
                         "0.05")
        self.assertTrue((self.mod /
                         "localisation/english/building_solar_plant_l_english.yml").exists())

        # Rename carries mod-side localisation (name, description, plural).
        doc = inspector.doc
        editor.rename_entry(doc, inspector.entry, "solar_energy")
        self.root.update()
        self.assertEqual(inspector.entry.name, "solar_energy")
        self.assertEqual(editor.loc_get("solar_energy", "english"), "Solar Plant")
        self.assertEqual(editor.loc_get("solar_energy_desc", "english"), "Clean power")
        self.assertEqual(editor.loc_get("solar_energy_plural", "english"), "Solar Plant")
        self.assertEqual(editor.loc_get("solar_plant", "english"), "")
        editor.save_all()
        self.assertIsNotNone(BuildingService(self.context).get("solar_energy"))
        self.assertIsNone(BuildingService(self.context).get("solar_plant"))

        # Duplicate and delete.
        inspector = editor.inspector
        editor.duplicate_entry(inspector.doc, inspector.entry)
        self.root.update()
        self.assertEqual(inspector.entry.name, "solar_energy_copy")
        editor.save_all()
        self.assertIsNotNone(BuildingService(self.context).get("solar_energy_copy"))
        with patch("anka.editors.buildings.inspector.messagebox.askyesno",
                   return_value=True):
            editor.inspector._delete()
        self.root.update()
        editor.save_all()
        self.assertEqual(editor._dirty, set())
        self.assertIsNone(BuildingService(self.context).get("solar_energy_copy"))
        self.assertIsNotNone(BuildingService(self.context).get("solar_energy"))

        # Show base game files: read-only inspector with copy-to-mod.
        editor._vanilla.set(True)
        editor.reload_tree()
        self.root.update()
        vanilla_file = "f::common/buildings/00_base.txt"
        vanilla_entry = "e::common/buildings/00_base.txt::0"
        self.assertIn("vanilla", tree.item(vanilla_file, "tags"))
        self.assertIn("vanilla", tree.item(vanilla_entry, "tags"))
        tree.selection_set(vanilla_entry)
        editor._on_select()
        self.root.update()
        self.assertEqual(inspector.entry.name, "bunker")
        self.assertFalse(inspector._editable)
        for button in (inspector._rename_btn, inspector._dup_btn, inspector._delete_btn):
            self.assertIn("disabled", button.state())
        self.assertEqual(str(inspector._lang.cget("state")), "readonly")
        self.assertEqual(editor._copy_ref.rel_file, "common/buildings/00_base.txt")

        editor._copy_to_mod()
        self.root.update()
        copied = self.mod / "common/buildings/00_base.txt"
        self.assertEqual(copied.read_bytes(),
                         (self.game / "common/buildings/00_base.txt").read_bytes())
        self.assertIsNone(editor._copy_ref)
        self.assertEqual(tree.selection(), ("e::common/buildings/00_base.txt::0",))
        self.assertTrue(inspector._editable)
        self.assertEqual(inspector.entry.name, "bunker")
        self.assertEqual(inspector._num_vars["base_cost"].get(), "1000")

        # New entries refuse obviously invalid IDs via the dialog/service path.
        with self.assertRaises(ValueError):
            editor.service.add_entry(inspector.doc, "Bad-ID")


if __name__ == "__main__":
    unittest.main()
