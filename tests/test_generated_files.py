import tempfile
import unittest
from pathlib import Path

from PIL import Image

from anka.core.generated_files import generated_path
from anka.core.gfx import SpriteRegistry
from anka.core.localisation import LocFile
from anka.domain.mod import Mod, ModContext
from anka.services._locutil import LocCatalog
from anka.services.event_service import EventService
from anka.services.mechanics_service import MechanicsService


class GeneratedFilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.mod = root / "mod"
        self.game = root / "game"
        self.dep = root / "dep"
        for folder in (self.mod, self.game, self.dep):
            folder.mkdir()
        self.ctx = ModContext(Mod("example", "Example", self.mod), self.game,
                              [Mod("dep", "Dependency", self.dep)])

    @staticmethod
    def write(root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_case_insensitive_collisions_and_existing_mod_file(self):
        self.write(self.game, "interface/Technologies.gfx", "vanilla")
        self.write(self.dep, "interface/technologies_2.gfx", "dependency")
        existing = self.write(self.mod, "interface/Technologies_3.gfx", "mod")
        self.assertEqual(self.ctx.generated_path("interface/technologies.gfx"), existing)
        self.assertEqual(self.ctx.generated_rel("interface/technologies.gfx", unique=True),
                         "interface/technologies_4.gfx")

    def test_localisation_suffix_keeps_language_marker(self):
        rel = "localisation/english/countries_l_english.yml"
        base = self.write(self.game, rel, 'l_english:\n BASE:0 "base"\n')
        catalog = LocCatalog(self.mod, self.game, "countries", "countries_l_{lang}.yml")
        target = catalog.set("NEW", "english", "new")
        self.assertEqual(target.name, "countries_2_l_english.yml")
        self.assertFalse((self.mod / rel).exists())
        self.assertEqual(LocFile.load(base).get("BASE"), "base")
        self.assertEqual(LocFile.load(target).get("NEW"), "new")

    def test_new_records_use_neutral_names_without_renaming_old_files(self):
        legacy = self.write(self.mod, "events/anka_events.txt", "add_namespace = existing\n")
        service = EventService(self.ctx)
        self.assertEqual(service.mod_target_doc("existing").ref.path, legacy)
        doc = service.mod_target_doc("new")
        self.assertEqual(doc.ref.path.name, "events.txt")
        service.create_event(doc, "new", "country_event")
        service.save(doc)
        self.assertTrue(doc.ref.path.exists())
        self.assertTrue(legacy.exists())
        svc = MechanicsService(self.ctx, "autonomy")
        collision = self.write(self.dep, "common/autonomous_states/autonomy_new.txt", "# reserved\n")
        self.assertEqual(svc.create("autonomy_new").path.name, "autonomy_new_2.txt")
        self.assertEqual(collision.read_text(encoding="utf-8"), "# reserved\n")

    def test_new_sprite_separate_from_vanilla_and_legacy_registry(self):
        vanilla = self.write(self.game, "interface/ideas.gfx", "spriteTypes = {}")
        legacy = SpriteRegistry(self.mod / "interface/anka_ideas.gfx")
        legacy.register("GFX_idea_existing", "gfx/old.dds").save()
        art = Image.new("RGBA", (20, 20))
        _, updated = self.ctx.icons.add_idea_icon(art, "existing")
        _, created = self.ctx.icons.add_idea_icon(art, "new")
        self.assertEqual(updated, legacy.path)
        self.assertEqual(created.name, "ideas_2.gfx")
        self.assertTrue(SpriteRegistry(created).has("GFX_idea_new"))
        self.assertFalse(SpriteRegistry(created).has("GFX_idea_existing"))
        self.assertEqual(vanilla.read_text(encoding="utf-8"), "spriteTypes = {}")

    def test_invalid_relative_path_rejected(self):
        with self.assertRaises(ValueError):
            generated_path(self.mod, "../outside.txt")
