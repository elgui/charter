"""A unit whose `id:` is not its file stem draws a warning (never a block); tele-claude reads .taskets/<id>.md."""
import re
import sys
import unittest
from helpers import make_project, cleanup, charter, UNIT, PKG
sys.path.insert(0, str(PKG / ".charter"))
import checks


class IdStem(unittest.TestCase):
    def run_check(self, name, status="next"):
        root = make_project()
        self.addCleanup(cleanup, root)
        (root / ".taskets/u1.md").unlink(missing_ok=True)
        (root / ".taskets" / name).write_text(re.sub(r"^status: .*$", f"status: {status}", UNIT, flags=re.M))
        return charter(root, "check")

    def test_slugged_open_unit_warns_without_blocking(self):
        r = self.run_check("u1-some-slug.md")
        out = r.stdout + r.stderr
        self.assertIn("u1-some-slug.md", out)
        self.assertIn(".taskets/<id>.md", out)
        self.assertIn("tele-claude", out)
        self.assertEqual(r.returncode, 0, out)

    def test_id_equal_to_stem_does_not_warn(self):
        r = self.run_check("u1.md")
        self.assertNotIn("file stem", r.stdout + r.stderr)

    def test_done_unit_does_not_warn(self):
        r = self.run_check("u1-some-slug.md", status="done")
        self.assertNotIn("file stem", r.stdout + r.stderr)

    def test_function_levels(self):
        f = checks.check_unit_id_stem({"id": "a", "_path": ".taskets/a-b.md"})
        self.assertEqual([x.level for x in f], ["warn"])
        self.assertEqual(checks.check_unit_id_stem({"id": "a", "_path": ".taskets/a.md"}), [])
        self.assertEqual(checks.check_unit_id_stem({"_path": ".taskets/a-b.md"}), [])

    def test_remedy_keeps_the_id(self):
        # An active session, a chain or a group names the unit by its id: changing `id:` orphans them.
        f = checks.check_unit_id_stem({"id": "a", "_path": ".taskets/a-b.md"})[0]
        self.assertIn("rename the file to a.md", f.override)
        self.assertNotIn("set `id:", f.override)


if __name__ == "__main__":
    unittest.main()
