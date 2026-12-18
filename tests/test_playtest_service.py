import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anka.config.settings import Settings
from anka.core.pdx import parse_file
from anka.domain.mod import Mod
from anka.services.mod_repository import ModRepository
from anka.services.playtest_service import PlaytestService, resolve_playset


class PlaytestTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = self.root / "Game Install"
        self.game.mkdir()
        self.exe = self.game / ("hoi4.exe" if sys.platform == "win32" else "hoi4")
        self.exe.touch()
        self.exe.chmod(0o755)
        self.service = PlaytestService(self.root / "ANKA Tests")

    def mod(self, key, name, deps=(), *, is_local=True):
        path = self.root / "content" / key
        path.mkdir(parents=True)
        return Mod(key, name, path, dependencies=list(deps), is_local=is_local)

    def test_playset_orders_dependencies_and_keeps_workspace_copy(self):
        mod = self.mod("work", "Workspace", ["Core"])
        stale = Mod("work", "Workspace", self.root / "outdated")
        core = self.mod("base", "Core", is_local=False)
        artwork = self.mod("art", "Artwork")
        patch_mod = self.mod("patch", "Patch", ["Workspace"], is_local=False)
        installed = [stale, core, artwork, patch_mod]
        self.assertEqual(resolve_playset(mod, ["art", "art", "work"], installed),
                         [artwork, core, mod])
        self.assertEqual(resolve_playset(mod, ["patch", "art"], installed),
                         [core, mod, patch_mod, artwork])
        with self.assertRaisesRegex(ValueError, "missing mods: gone"):
            resolve_playset(mod, ["gone"], installed)

    def test_checks_missing_ambiguous_and_circular_dependencies(self):
        mod = self.mod("work", "Workspace", ["Core"])
        core = self.mod("base", "Core")
        published = self.mod("published", "Core")
        with self.assertRaisesRegex(ValueError, 'missing mod "Core"'):
            resolve_playset(mod, [], [])
        with self.assertRaisesRegex(ValueError, "intended copy"):
            resolve_playset(mod, [], [core, published])
        self.assertEqual(resolve_playset(mod, ["base"], [core, published]), [core, mod])
        with self.assertRaisesRegex(ValueError, "Two enabled mods"):
            resolve_playset(mod, ["base", "published"], [core, published])
        core.dependencies = ["Workspace"]
        with self.assertRaisesRegex(ValueError, "Circular dependency"):
            resolve_playset(mod, [], [core])

    def test_playsets_persist_track_order_and_require_explicit_replace(self):
        self.service.save_playset(" Map Testing  ", ["1234", "local", "1234"])
        fresh = PlaytestService(self.service.storage)
        self.assertEqual(fresh.playsets(), {"Map Testing": ["1234", "local"]})
        with self.assertRaises(FileExistsError):
            fresh.save_playset("map testing", [])
        fresh.save_playset("map testing", ["2345"], replace=True)
        self.assertEqual(self.service.playsets(), {"map testing": ["2345"]})
        fresh.delete_playset("map testing")
        self.assertEqual(self.service.playsets(), {})

    def test_launch_uses_separate_userdir_and_live_mod_paths(self):
        work = self.mod("work", "Workspace", ["Extra"])
        desc = work.path / "descriptor.mod"
        original = b'name="Old Name"\npath="stale"\nuser_dir="real_saves"\nremote_file_id="42"\npicture="cover.png"\n'
        desc.write_bytes(original)
        work.replace_paths = ["history/states"]
        extra = self.mod("1234", "Extra", is_local=False)
        tags = extra.path / "common/country_tags/new.txt"
        tags.parent.mkdir(parents=True)
        tags.write_text('ACA = "countries/Chilean Antarctica.txt"\n', encoding="utf-8")
        normal = self.root / "Paradox Data"
        local_mods = normal / "mod"
        local_mods.mkdir(parents=True)
        real = normal / "dlc_load.json"
        real.write_bytes(b'{"enabled_mods":["mod/regular.mod"],"disabled_dlcs":["dlc/one.dlc"]}')
        order = resolve_playset(work, [], [extra])

        with patch("anka.services.playtest_service.subprocess.Popen") as spawn:
            spawn.return_value.poll.return_value = None
            plan = self.service.launch(self.game, order, country="ACA", debug=True, local_mods=local_mods)
            cmd = spawn.call_args.args[0]
            self.assertEqual(spawn.call_args.kwargs["cwd"], self.game)
            self.assertEqual(cmd[0], str(self.exe))
            self.assertIn(f"-userdir={plan.user_dir.as_posix()}", cmd)
            self.assertIn("-start_tag=ACA", cmd)
            self.assertIn("-start_speed=0", cmd)
            self.assertIn("-debug", cmd)
            with self.assertRaisesRegex(ValueError, "still running"):
                self.service.launch(self.game, order)
            spawn.assert_called_once()

        self.assertEqual(desc.read_bytes(), original)
        self.assertEqual(json.loads(real.read_bytes())["enabled_mods"], ["mod/regular.mod"])
        data = json.loads((plan.user_dir / "dlc_load.json").read_bytes())
        self.assertEqual(data["disabled_dlcs"], ["dlc/one.dlc"])
        self.assertEqual(data["enabled_mods"], ["mod/playset_0001.mod", "mod/playset_0002.mod"])
        registered = [parse_file(plan.user_dir / rel) for rel in data["enabled_mods"]]
        self.assertEqual([item.get_scalar("path") for item in registered],
                         [extra.path.as_posix(), work.path.as_posix()])
        self.assertEqual(registered[1].get_scalar("name"), "Workspace")
        self.assertEqual(registered[1].get_scalar("replace_path"), "history/states")
        self.assertEqual(registered[1].get_scalar("picture"), "cover.png")
        self.assertIsNone(registered[1].get_scalar("user_dir"))
        self.assertIsNone(registered[1].get_scalar("remote_file_id"))
        self.assertEqual(registered[1].get_block("dependencies").array_values(), ["Extra"])

    def test_menu_launch_accepts_only_existing_executable_and_direct_tags(self):
        work = self.mod("work", "Workspace")
        with self.assertRaisesRegex(ValueError, "not a country tag"):
            self.service.prepare(self.game, [work], country="ZZZ")
        self.assertFalse(self.service.storage.exists())
        plan = self.service.prepare(self.game, [work])
        self.assertFalse(any(arg.startswith("-start_tag=") for arg in plan.arguments))
        invalid_game = self.root / "Documents"
        with self.assertRaisesRegex(FileNotFoundError, "installation folder"):
            self.service.prepare(invalid_game, [work])

    def test_repository_supports_relative_launcher_descriptors_and_unset_sources(self):
        self.assertEqual(ModRepository(Settings()).list_mods(), [])
        home = self.root / "Documents"
        local = home / "mod"
        folder = local / "real_folder"
        folder.mkdir(parents=True)
        (local / "another_name.mod").write_text('name="Example"\npath="mod/real_folder"\n',
                                                encoding="utf-8")
        [mod] = ModRepository(Settings(local_mods_path=str(local))).list_mods()
        self.assertEqual(mod.path, folder)
        self.assertTrue(mod.is_local)
