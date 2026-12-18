import tempfile
import unittest
from pathlib import Path

from lark.exceptions import UnexpectedInput

from anka.domain.mod import Mod, ModContext
from anka.services.idea_service import IdeaService


class IdeaCodeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.mod = root / "mod"
        self.game = root / "game"
        self.service = IdeaService(ModContext(Mod("test", "Test", self.mod), self.game))
        self.path = self.mod / "common/ideas/ideas.txt"
        self.path.parent.mkdir(parents=True)
        self.source = (
            b"# Keep the header\r\nideas = {\r\n"
            b"\tcountry = {\r\n"
            b"\t\tmy_spirit = {\r\n"
            b"\t\t\t# Keep this comment\r\n"
            b"\t\t\tremoval_cost = -1\r\n"
            b"\t\t}\r\n"
            b"\t\tanother_spirit = {} # Keep the adjacent idea\r\n"
            b"\t}\r\n}\r\n"
        )
        self.path.write_bytes(self.source)
        self.doc = self.service.load(self.service.list_docs()[0])
        self.idea = self.doc.find("my_spirit")
        self.code = self.service.idea_code(self.doc, self.idea)

    def test_updates_one_idea_without_reformatting_or_dropping_comments(self):
        self.assertIn("# Keep this comment", self.code)
        self.assertFalse(self.service.save_idea_code(self.doc, self.idea, self.code, self.code))
        # An external edit to another idea should not prevent saving or be overwritten.
        external = self.source.replace(b"another_spirit = {}", b"another_spirit = { cost = 10 }")
        self.path.write_bytes(external)
        revised = self.code.replace("removal_cost = -1", "removal_cost = 25 # Test cost")
        self.assertTrue(self.service.save_idea_code(self.doc, self.idea, self.code, revised))
        self.assertEqual(self.path.read_bytes(), external.replace(b"removal_cost = -1",
                                                                  b"removal_cost = 25 # Test cost"))
        fresh = self.service.load(self.service.list_docs()[0])
        self.assertEqual(fresh.find("my_spirit").get_raw("removal_cost"), "25")
        self.assertEqual(self.service.idea_code(fresh, fresh.find("my_spirit")), revised)

    def test_rejects_invalid_or_conflicting_edits(self):
        with self.assertRaises(UnexpectedInput):
            self.service.save_idea_code(self.doc, self.idea, self.code, "my_spirit = {")
        for replacement in ("new_name = {}", self.code + "\ninserted = {}", "my_spirit < {}"):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "single"):
                self.service.save_idea_code(self.doc, self.idea, self.code, replacement)
        self.assertEqual(self.path.read_bytes(), self.source)
        newer = self.source.replace(b"removal_cost = -1", b"removal_cost = 5")
        self.path.write_bytes(newer)
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            self.service.save_idea_code(self.doc, self.idea, self.code, "my_spirit = {}")
        self.assertEqual(self.path.read_bytes(), newer)
