import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anka.core.localisation import LocFile
from anka.core.pdx import parse_file
from anka.domain.mod import Mod, ModContext
from anka.services.building_service import BuildingService
from anka.services.map_zones import StrategicRegionService
from anka.services.province_transfer import apply_map_files, plan_transfer
from anka.services.state_service import StateService
from anka.services.workspace_paths import atomic_write


class MapEditingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = Path(temp.name) / "game"
        self.mod = Path(temp.name) / "mod"
        self.mod.mkdir()
        self.context = ModContext(Mod("test", "Test", self.mod), self.game)

    @staticmethod
    def write(root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def test_move_stages_state_and_region_changes_and_preserves_province_history(self):
        original = self.write(self.game, "history/states/1-Source.txt", """
state = {
    id = 1
    provinces = { 10 11 12 }
    history = {
        owner = CHL
        victory_points = { 10 5 12 1 }
        buildings = { infrastructure = 3 10 = { custom_tower = 2 } }
        1939.1.1 = { buildings = { 10 = { custom_tower = 3 } } }
    }
}
""")
        dest = self.write(self.mod, "history/states/2-Target.txt", """
state = {
    id = 2
    provinces = { 20 }
    history = {
        owner = ARG
        victory_points = { 20 3 }
        1939.1.1 = { buildings = { 20 = { bunker = 1 } } }
    }
}
""")
        self.write(self.game, "map/strategicregions/1.txt",
                   "strategic_region = {\n id = 1\n provinces = { 10 11 12 }\n}\n")
        self.write(self.game, "map/strategicregions/2.txt",
                   "strategic_region = {\n id = 2\n provinces = { 20 }\n}\n")
        old_dest, old_source = dest.read_bytes(), original.read_bytes()
        states, regions = StateService(self.context), StrategicRegionService(self.context)
        before, after, count, changed = plan_transfer(self.context, states, regions, [10, 11, 20], 2)
        self.assertEqual(count, 2)
        self.assertTrue(changed)
        self.assertEqual(dest.read_bytes(), old_dest)
        self.assertEqual(sum(data is None for data in before.values()), 3)
        with self.assertRaisesRegex(ValueError, "leave state #1 empty"):
            plan_transfer(self.context, states, regions, [10, 11, 12], 2)

        apply_map_files(self.context, after, expected=before)
        fresh = StateService(self.context)
        source = fresh.load(fresh.doc_ref_for(1)).state
        target = fresh.load(fresh.doc_ref_for(2)).state
        self.assertEqual(source.provinces, [12])
        self.assertEqual(source.victory_points, [(12, 1)])
        self.assertEqual(source.state_buildings, {"infrastructure": 3})
        self.assertEqual(target.provinces, [20, 10, 11])
        self.assertEqual(target.victory_points, [(20, 3), (10, 5)])
        self.assertEqual(target.province_buildings[10], {"custom_tower": 2})
        self.assertEqual(target.block.get_block("history").get_block("1939.1.1")
                         .get_block("buildings").get_block("10").get_scalar("custom_tower"), "3")
        self.assertEqual(StrategicRegionService(self.context).member_map(), {10: 2, 11: 2, 12: 1, 20: 2})
        self.assertEqual(original.read_bytes(), old_source)

        apply_map_files(self.context, before)
        self.assertEqual(dest.read_bytes(), old_dest)
        self.assertFalse((self.mod / "history/states/1-Source.txt").exists())
        self.assertFalse((self.mod / "map/strategicregions/1.txt").exists())

    def test_group_write_rejects_stale_files_and_rolls_back_on_error(self):
        first = self.write(self.mod, "first.txt", "before")
        second = self.mod / "second.txt"
        snapshot = {str(first): b"after", str(second): b"after"}
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            apply_map_files(self.context, snapshot, expected={str(first): b"stale", str(second): None})
        self.assertFalse(second.exists())

        def fail_on_second(path, *, data):
            if path == second:
                raise OSError("blocked")
            atomic_write(path, data=data)

        with patch("anka.services.province_transfer.atomic_write", side_effect=fail_on_second):
            with self.assertRaisesRegex(OSError, "blocked"):
                apply_map_files(self.context, snapshot)
        self.assertEqual(first.read_bytes(), b"before")

    def test_building_creator_writes_modifiers_and_refreshes_catalogue(self):
        self.write(self.game, "common/buildings/original.txt",
                   "buildings = { bunker = { level_cap = { province_max = 10 } } }")
        service = BuildingService(self.context)
        with self.assertRaisesRegex(ValueError, "already exists"):
            service.create("bunker", name="Duplicate")
        with self.assertRaisesRegex(ValueError, "modifier_id = number"):
            service.create("test_tower", name="Test", state_modifiers="local_manpower = wrong")
        self.assertFalse((self.mod / "common/buildings").exists())
        result = service.create("test_tower", name="Test Tower", description="UI test",
                                scope="province", max_level=3, coastal=True,
                                state_modifiers="local_manpower = 0.05",
                                country_modifiers="political_power_factor = 0.01")
        self.assertEqual((result.scope, result.max_level, result.only_coastal), ("province", 3, True))
        self.assertIn(result, service.province_buildings())
        definition = parse_file(self.mod / "common/buildings/test_tower.txt")
        block = definition.get_block("buildings").get_block("test_tower")
        self.assertEqual(block.get_block("state_modifiers").get_scalar("local_manpower"), "0.05")
        self.assertEqual(block.get_block("country_modifiers").get_block("modifiers")
                         .get_scalar("political_power_factor"), "0.01")
        loc = self.mod / "localisation/english/building_test_tower_l_english.yml"
        self.assertTrue(loc.read_bytes().startswith(b"\xef\xbb\xbf"))
        loaded = LocFile.load(loc)
        self.assertEqual(loaded.get("test_tower"), "Test Tower")
        self.assertEqual(loaded.get("test_tower_plural"), "Test Tower")
