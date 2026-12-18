import tempfile
import unittest
from pathlib import Path

from PIL import Image

from anka.core.pdx import parse_file
from anka.domain.mod import Mod, ModContext
from anka.services.startup_service import GUI_FILE, StartupService, normalize_date
from anka.services.workspace_history import WorkspaceHistory


BOOKMARKS = '''bookmarks = {
    bookmark = {
        name = EARLY
        date = 1936.1.1.12 # Keep this comment.
        default_country = FRA
        "FRA" = { ideology = democratic }
        ENG = { ideology = democratic }
        "FRA" = { available = { has_dlc = "Test" } }
        SPA = { minor = yes }
        "---" = { history = OTHER }
        effect = { randomize_weather = 99 }
    }
    bookmark = { name = LATE date = 1939.8.14.12 }
}
'''

LAYOUT = '''guiTypes = {
    containerWindowType = {
        name = "country_entry"
        buttonType = { name = "country" scale = 0.8 quadTextureSprite = GFX_test }
        iconType = { name = "flag" position = { x = 20 y = 40 } }
        instantTextBoxType = {
            name = "country_name"
            position = { x = 12 y = 16 } # Keep label.
            maxWidth = 60
        }
    }
    containerWindowType = {
        name = "gamesetup_interesting_countries_window"
        size = { width = 1225 height = 717 }
        containerWindowType = {
            name = "countries"
            position = { x = 15 y = 41 }
            size = { width = -15 height = 120 }
            gridBoxType = {
                name = "countries_grid"
                position = { x = 0 y = 0 }
                slotsize = { width = 150 height = 0 } # Keep grid.
                format = UPPER_LEFT
                max_slots_vertical = 1
            }
        }
    }
    containerWindowType = { name = "unrelated" }
}
'''


class StartupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.mod, self.game, self.dep = [folder / name for name in ("mod", "game", "dependency")]
        for path in (self.mod, self.game, self.dep):
            path.mkdir()
        self.context = ModContext(Mod("test", "test", self.mod), self.game,
                                  [Mod("dependency", "dependency", self.dep)])
        self.service = StartupService(self.context)
        self.history_root = folder / "snapshots"

    @staticmethod
    def write(root, rel, data):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_date_overrides_only_selected_bookmark_and_can_be_undone(self):
        rel = "common/bookmarks/scenarios.txt"
        blob = b"\xef\xbb\xbf" + BOOKMARKS.replace("\n", "\r\n").encode()
        original = self.write(self.game, rel, blob)
        history = WorkspaceHistory(self.mod, storage=self.history_root)
        early, late = self.service.bookmarks()
        path = self.service.set_date(early, "1932.02.29")
        self.assertEqual(path, self.mod / rel)
        self.assertEqual(path.read_bytes(), blob.replace(b"1936.1.1.12", b"1932.2.29.1"))
        self.assertEqual(original.read_bytes(), blob)
        self.assertEqual(self.service.bookmarks()[1].date, late.date)
        self.assertIsNone(self.service.set_date(early, "1932.2.29.1"))
        history.step(-1)
        self.assertFalse(path.exists())
        self.assertEqual(self.service.bookmarks()[0].date, "1936.1.1.12")

    def test_reorder_keeps_dlc_variants_and_effects(self):
        rel = "common/bookmarks/scenarios.txt"
        self.write(self.game, rel, BOOKMARKS.encode())
        original = self.service.bookmarks()[0]
        self.assertEqual([c.tag for c in original.countries], ["FRA", "ENG", "SPA", "---"])
        self.assertIsNone(self.service.reorder(original, "---", "FRA"))
        with self.assertRaisesRegex(ValueError, "same row type"):
            self.service.reorder(original, "SPA", "FRA")
        path = self.service.reorder(original, "ENG", "FRA")
        current = self.service.bookmarks()[0]
        self.assertEqual([c.tag for c in current.countries], ["ENG", "FRA", "SPA", "---"])
        root = parse_file(path).get_block("bookmarks").get_block("bookmark")
        self.assertEqual(len(root.get_all("FRA")), 2)
        self.assertEqual(root.get_block("effect").get_scalar("randomize_weather"), "99")
        self.service.set_default_country(current, "ENG")
        self.assertEqual(self.service.bookmarks()[0].default_country, "ENG")
        with self.assertRaises(ValueError):
            self.service.set_default_country(current, "---")

    def test_replace_featured_countries_with_mod_and_vanilla_tags(self):
        rel = "common/bookmarks/scenarios.txt"
        original = self.write(self.game, rel, BOOKMARKS.encode())
        self.write(self.game, "common/country_tags/vanilla.txt",
                   b'CHL = "countries/Chile.txt"\nARG = "countries/Argentina.txt"\n')
        self.write(self.game, "common/country_tags/antarctic.txt", b'OLD = "countries/Old.txt"\n')
        self.write(self.dep, "common/country_tags/antarctic.txt",
                   b'ACI = "countries/Chilean Antarctica.txt"\n')
        self.write(self.mod, "common/country_tags/mod.txt",
                   b'ARA = "countries/Argentine Antarctica.txt"\n')
        self.write(self.dep, "history/countries/ACI - Antarctica.txt",
                   b"set_politics = { ruling_party = neutrality }\n"
                   b"1937.1.1 = { set_politics = { ruling_party = fascism } }\n"
                   b"1935.1.1 = { set_politics = { ruling_party = democratic } }\n")
        early, late = self.service.bookmarks()
        self.assertEqual(set(self.service.country_catalog()), {"CHL", "ARG", "ACI", "ARA"})
        with self.assertRaisesRegex(ValueError, "Undefined country tags: OLD"):
            self.service.save_countries(early, ["OLD"], [])
        with self.assertRaisesRegex(ValueError, "one list"):
            self.service.save_countries(early, ["CHL"], ["CHL"])
        self.assertFalse((self.mod / rel).exists())

        path = self.service.save_countries(early, ["ARG", "CHL"], ["ARA", "ACI"])
        current, other = self.service.bookmarks()
        self.assertEqual(current.default_country, "ARG")
        self.assertEqual([c.tag for c in current.countries if not c.minor and c.tag != "---"],
                         ["ARG", "CHL"])
        self.assertEqual([c.tag for c in current.countries if c.minor], ["ARA", "ACI"])
        self.assertEqual(other.date, late.date)
        self.assertIn('"ACI" = { minor = yes ideology = democratic }', path.read_text())
        self.assertIn('sort_unplayed_first = no', path.read_text())
        self.assertIn('"---" = { history = OTHER }', path.read_text())
        self.assertIn('effect = { randomize_weather = 99 }', path.read_text())
        self.assertEqual(original.read_bytes(), BOOKMARKS.encode())
        self.assertIsNone(self.service.save_countries(current, ["ARG", "CHL"], ["ARA", "ACI"]))

    def test_cross_grid_movement_updates_all_variants_and_preserves_default(self):
        rel = "common/bookmarks/scenarios.txt"
        self.write(self.game, rel, BOOKMARKS.encode())
        bookmark = self.service.bookmarks()[0]
        path = self.service.move_country(bookmark, "FRA", minor=True, target="SPA", after=True)
        current = self.service.bookmarks()[0]
        self.assertEqual([c.tag for c in current.countries if c.minor], ["SPA", "FRA"])
        self.assertEqual(current.default_country, "FRA")
        root = parse_file(path).get_block("bookmarks").get_block("bookmark")
        variants = root.get_all("FRA")
        self.assertEqual([v.get_scalar("minor") for v in variants], ["yes", "yes"])
        self.assertEqual(variants[1].get_block("available").get_scalar("has_dlc"), "Test")
        self.service.move_country(current, "FRA", minor=False, target="ENG")
        root = parse_file(path).get_block("bookmarks").get_block("bookmark")
        self.assertTrue(all(v.get_scalar("minor") is None for v in root.get_all("FRA")))
        self.assertEqual([c.tag for c in self.service.bookmarks()[0].countries], ["FRA", "ENG", "SPA", "---"])

    def test_startup_art_import_and_undo(self):
        self.write(self.game, "common/bookmarks/scenarios.txt", BOOKMARKS.encode())
        gui = LAYOUT.replace("size = { width = 1225 height = 717 }",
                             'size = { width = 100 height = 60 }\n'
                             '        background = { spriteType = GFX_original } # Keep background')
        game = self.write(self.game, GUI_FILE, gui.encode())
        self.write(self.game, "interface/backgrounds.gfx",
                   b'spriteTypes = { spriteType = { name = "GFX_original" texturefile = "gfx/original.tga" } }')
        original_texture = self.game / "gfx/original.dds"
        original_texture.parent.mkdir()
        Image.new("RGBA", (100, 60), "blue").save(original_texture)
        self.assertEqual(self.context.sprites.resolve("GFX_original"), original_texture)
        image = self.mod.parent / "background.png"
        Image.new("RGBA", (100, 100), "green").save(image)
        history = WorkspaceHistory(self.mod, storage=self.history_root)

        path = self.service.save_art("countries", image=image)
        self.assertEqual(path, self.mod / GUI_FILE)
        name = self.service.layout().country_background
        self.assertEqual(name, "GFX_startup_country_background")
        self.assertIn(f'spriteType = "{name}"', path.read_text())
        self.assertIn("# Keep background", path.read_text())
        self.assertEqual(game.read_bytes(), gui.encode())
        texture = self.context.sprites.resolve(name)
        with Image.open(texture) as picture:
            self.assertEqual(picture.size, (100, 60))
        gfx = self.mod / "interface/startup_country_background.gfx"
        self.assertIn(name, gfx.read_text())
        self.assertIsNone(self.service.save_art("countries", sprite=name))
        history.step(-1)
        self.assertFalse(path.exists())
        self.assertFalse(gfx.exists())
        self.assertFalse(texture.exists())
        self.assertEqual(self.service.layout().country_background, "GFX_original")

        early, late = self.service.bookmarks()
        with self.assertRaisesRegex(ValueError, "existing sprite"):
            self.service.save_art("picture", sprite="GFX_missing", bookmark=early)
        self.service.save_art("picture", image=image, bookmark=early)
        current, other = self.service.bookmarks()
        self.assertEqual(current.picture, "GFX_startup_bookmark_art")
        self.assertEqual(other.picture, late.picture)
        with Image.open(self.context.sprites.resolve(current.picture)) as picture:
            self.assertEqual(picture.size, (180, 104))
        self.service.save_art("picture", sprite="GFX_original", bookmark=current)
        self.assertEqual(self.service.bookmarks()[0].picture, "GFX_original")

    def test_layout_moves_grid_and_scales_actual_template_preserving_comments(self):
        game = self.write(self.game, GUI_FILE, LAYOUT.encode())
        dependency = self.write(self.dep, GUI_FILE, LAYOUT.replace("scale = 0.8", "scale = 1").encode())
        before = self.service.layout().grids["major"]
        target = self.service.set_layout("major", x=-8, y=20, step_x=180, step_y=80,
                                         columns=4, rows=2, scale=1.25)
        self.assertEqual(target, self.mod / GUI_FILE)
        text = target.read_text(encoding="utf-8")
        self.assertIn("scale = 1.25", text)
        self.assertIn("position = { x = 25 y = 50 }", text)
        self.assertIn("maxWidth = 75", text)
        self.assertIn("# Keep grid.", text)
        self.assertIn("# Keep label.", text)
        self.assertIn('containerWindowType = { name = "unrelated" }', text)
        after = self.service.layout().grids["major"]
        self.assertEqual(after.width, round(before.width * 1.25))
        self.assertEqual(after.slots(6)[4:], [(7, 141), (187, 141)])
        self.assertEqual(game.read_bytes(), LAYOUT.encode())
        self.assertIn(b"scale = 1 ", dependency.read_bytes())
        self.service.set_layout("major", x=-8, y=20, step_x=180, step_y=80, columns=0, rows=0)
        automatic = self.service.layout().grids["major"]
        self.assertEqual((automatic.columns, automatic.rows), (0, 0))
        self.assertNotIn("max_slots_horizontal", target.read_text(encoding="utf-8"))

    def test_timeline_is_a_small_override_and_validates_bookmark_bounds(self):
        self.write(self.game, "common/bookmarks/scenarios.txt", BOOKMARKS.encode())
        game_defines = b'NDefines = { NGame = {\n    START_DATE = "1935.1.1.1",\n} }\n'
        base = self.write(self.game, "common/defines/00_defines.lua", game_defines)
        values = self.service.timeline()
        self.assertEqual(values["NGame.START_DATE"], "1935.1.1.1")
        self.assertEqual(self.service.earliest_date(), "1936.1.1.12")
        values["NGame.END_DATE"] = "1937.1.1.1"
        with self.assertRaisesRegex(ValueError, "inside the engine timeline"):
            self.service.save_timeline(values)
        values["NGame.END_DATE"] = "1950.1.1.1"
        target = self.service.save_timeline(values)
        self.assertEqual(target.read_text(encoding="utf-8"),
                         'NDefines.NGame.END_DATE = "1950.1.1.1"\n')
        self.assertEqual(self.service.timeline(), values)
        self.assertEqual(base.read_bytes(), game_defines)

    def test_invalid_dates_are_rejected(self):
        for value in ("1938.2.29", "1936.13.1", "1936.1.1.24", "1.1.1.1", "throw code"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_date(value)
