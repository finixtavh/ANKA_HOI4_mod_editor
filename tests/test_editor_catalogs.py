import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image

from anka.core.gfx import SpriteAsset, SpriteRegistry, SpriteResolver
from anka.services.recommended_icons import catalog, load_frame, matches, texture_assets
from anka.ui.widgets.progressive_tree import ProgressiveTree


class IconCatalogTest(unittest.TestCase):
    def test_technology_tabs_prioritize_tabs_and_search_full_catalog(self):
        def asset(name, texture, frames=1):
            return SpriteAsset(name, Path(texture), texture, frames)

        entries = [asset(f"GFX_focus_{i}", f"gfx/interface/goals/{i}.dds") for i in range(500)]
        entries.extend((
            asset("GFX_industry_folder_tab", "gfx/interface/techtree/industry.dds", 2),
            asset("GFX_infantry_weapons_medium", "gfx/interface/technologies/rifle.dds"),
            asset("GFX_GER_rare_technology_medium", "gfx/arbitrary/far-away.dds"),
            asset("GFX_technology_shine", "gfx/interface/technologies/shine.dds"),
        ))
        indexed = catalog(entries, "tech_tab", technology_ids={"rare_technology"})
        all_recommended = matches(indexed, "", recommended=True)
        self.assertEqual([a.name for a in all_recommended], [
            "GFX_industry_folder_tab", "GFX_GER_rare_technology_medium", "GFX_infantry_weapons_medium"])
        self.assertEqual(matches(indexed, "far-away rare", recommended=True), all_recommended[1:2])
        self.assertEqual(matches(indexed, "focus_499", recommended=False)[0].name, "GFX_focus_499")

    def test_sprite_precedence_and_frame_override(self):
        with tempfile.TemporaryDirectory() as folder:
            game, dlc, mod = [Path(folder) / name for name in ("game", "dlc", "mod")]
            for root in (game, dlc, mod):
                (root / "interface").mkdir(parents=True)
                (root / "gfx").mkdir()
            source = game / "gfx/strip.tga"
            strip = Image.new("RGBA", (40, 18), "blue")
            strip.paste("red", (0, 0, 20, 18))
            strip.save(source)
            SpriteRegistry(dlc / "interface/graphics.gfx").register(
                "GFX_example", "gfx/strip.tga", noOfFrames=2).save()
            resolver = SpriteResolver([dlc, game, mod])
            self.assertEqual(resolver.resolve("GFX_example"), source)
            image = load_frame(source, resolver.asset("GFX_example").frames)
            self.assertEqual(image.size, (20, 18))
            self.assertEqual(image.getpixel((19, 0)), (255, 0, 0, 255))
            target_gfx = mod / "interface/test.gfx"
            SpriteRegistry(target_gfx).register("GFX_example", "gfx/strip.tga").save()
            SpriteRegistry(target_gfx).register("GFX_example", "gfx/strip.tga", noOfFrames=2).save()
            resolver = SpriteResolver([dlc, game, mod])
            self.assertEqual(resolver.asset("GFX_example").frames, 2)
            self.assertEqual(resolver.asset("GFX_example").path, mod / "gfx/strip.tga")

    def test_flags_use_mod_override_and_skip_other_sizes(self):
        with tempfile.TemporaryDirectory() as folder:
            game, mod = [Path(folder) / name for name in ("game", "mod")]
            for root in (game, mod):
                flags = root / "gfx/flags"
                (flags / "small").mkdir(parents=True)
                (flags / "TAG.tga").touch()
                (flags / "small/TAG.tga").touch()
            [flag] = texture_assets([game, mod], "gfx/flags")
            self.assertEqual(flag.path, mod / "gfx/flags/TAG.tga")


class ProgressiveTreeTest(unittest.TestCase):
    def test_rebuild_cancels_old_rows_and_reveals_a_late_selection(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No Tk display: {exc}")
        self.addCleanup(root.destroy)
        root.withdraw()
        tree = ProgressiveTree(root)
        tree.start_rows()
        tree.insert("", "end", iid="parent")
        for i in range(2000):
            tree.insert("parent", "end", iid=f"row:{i}")
        tree.finish_rows()
        self.assertLess(len(tree.get_children("parent")), 2000)
        tree.selection_set("row:1999")
        self.assertEqual(tree.selection(), ("row:1999",))
        tree.start_rows()
        tree.delete(*tree.get_children())
        tree.insert("", "end", iid="search-result:1999")
        tree.finish_rows()
        root.update()
        self.assertEqual(tree.get_children(), ("search-result:1999",))
