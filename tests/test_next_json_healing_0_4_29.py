"""Charter 0.4.29: `charter next --json` prints what a tool that heals a road would otherwise derive again: the title,
status, state, group and closed rail of an off-road unit; why a done unit is not accepted; a rail's groups, line and a
status that trails its units; and the statuses charter does not read. The text `next` prints the near-misses of
those. Every test here fails on 0.4.28 except the ones marked (guard), which pin behaviour that must not change."""
import json
import unittest

from helpers import charter, cleanup, git, make_project
from test_next_0_4_4 import put, section, state_files, unit
from test_review_regressions import commit_all, set_config

RAILS = """# Rails

| id | title | status | order | groups |
|---|---|---|---|---|
| r0 | Closed, all finished | done | 5 | |
| started | Todo with work on it | todo | 10 | console, desk-* |
| accepted | Todo with one accepted unit | todo | 11 | |
| unacc | Todo with one unaccepted unit | todo | 12 | |
| quiet | Todo with nothing started | todo | 13 | |
| empty | Todo with no unit | todo | 14 | |
| allfin | Todo, all finished | todo | 15 | |
| closable | In progress, all finished | in-progress | 20 | |
| busy | In progress with work left | in-progress | 30 | |
| bare | Next with no unit | next | 40 | |
"""

HEADING = "Statuses charter does not read"
BOX = "- [x] AC-1: it works — probe: `true`"


class NextJsonHealing(unittest.TestCase):
    def setUp(self):
        self.root = make_project(track="prototype")
        (self.root / ".taskets" / "u1.md").unlink()
        commit_all(self.root, "no u1")
        self.sha = git(self.root, "rev-parse", "--short=12", "HEAD").stdout.strip()
        (self.root / "charter" / "rails.md").write_text(RAILS)

    def tearDown(self):
        cleanup(self.root)

    def put(self, uid, status="next", **keys):
        put(self.root, uid, unit(uid, status, **keys))

    def accepted(self, uid, **keys):
        self.put(uid, "done", boxes=BOX, evidence=f"- {self.sha}", **keys)

    def next(self):
        r = charter(self.root, "next", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def text(self, *args):
        r = charter(self.root, "next", *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_off_road_rows(self):
        self.put("none", "in-progress", group="stray")
        self.put("unknown", rail="r13-nowhere")
        self.put("closed", "blocked", rail="r0")
        commit_all(self.root, "units")
        rows = {o["id"]: o for o in self.next()["off_road"]}
        self.assertEqual(rows["none"], {"id": "none", "reason": "names no rail", "path": ".taskets/none.md",
                                        "title": "none title", "status": "in-progress", "state": "in-progress",
                                        "group": "stray", "closed_rail": None})
        self.assertEqual((rows["unknown"]["group"], rows["unknown"]["closed_rail"], rows["unknown"]["state"]),
                         (None, None, "open"))
        self.assertEqual((rows["closed"]["closed_rail"], rows["closed"]["status"], rows["closed"]["state"]),
                         ("r0", "blocked", "blocked"))

    def test_why_a_done_unit_is_not_accepted(self):
        self.put("openbox", "done", boxes="- [x] one\n- [ ] two\n- [ ] three", evidence=f"- {self.sha}", rail="busy")
        self.put("broken", "done", boxes=BOX, evidence=f"- {self.sha}\n- app/health.py:999", rail="busy")
        self.put("norun", "done", boxes=BOX, evidence="- app/health.py:2", rail="busy")
        self.put("nobox", "done", boxes="Nothing to tick.", evidence=f"- {self.sha}", rail="busy")
        commit_all(self.root, "units")
        rows = {d["id"]: d for d in self.next()["done_without_acceptance"]}
        self.assertEqual(set(rows["openbox"]), {"id", "title", "status", "path", "reason"})
        self.assertEqual({uid: d["reason"] for uid, d in rows.items()}, {
            "openbox": {"open_boxes": 2, "unresolved": [], "ran": True},
            "broken": {"open_boxes": 0, "unresolved": ["app/health.py:999"], "ran": True},
            "norun": {"open_boxes": 0, "unresolved": [], "ran": False},
            # no checklist at all: none of the three says so, and the unit's `boxes.total` of 0 does
            "nobox": {"open_boxes": 0, "unresolved": [], "ran": True}})

    def test_rail_groups_and_line(self):
        commit_all(self.root, "units")
        rails = {r["id"]: r for r in self.next()["rails"]}
        self.assertEqual(rails["started"]["groups"], ["console", "desk-*"])
        self.assertEqual(rails["quiet"]["groups"], [])
        lines = (self.root / "charter" / "rails.md").read_text().splitlines()
        for rid, r in rails.items():
            self.assertTrue(lines[r["line"] - 1].startswith(f"| {rid} |"), (rid, r["line"]))

    def test_a_rail_status_that_trails_its_units(self):
        self.accepted("c1", rail="r0")                                       # closed rail: nothing trails
        self.put("s1", "in-progress", group="console")                       # on `started` through its group
        self.put("s2", rail="started")
        self.accepted("a1", rail="accepted")
        self.put("a2", rail="accepted")
        self.put("n1", "done", rail="unacc")                                 # done, box open
        self.put("q1", rail="quiet")
        self.put("q2", "blocked", rail="quiet")
        self.put("q3", log="- 2026-12-07 looked at it", rail="quiet")        # logged is not started
        self.put("q4", "in_progress", rail="quiet")                          # a near-miss is not in-progress
        self.accepted("f1", rail="allfin")                                   # accepted and todo: finished wins
        self.put("f2", "superseded", rail="allfin")
        self.accepted("g1", rail="closable")
        self.put("g2", "parked", rail="closable")
        self.accepted("b1", rail="busy")
        self.put("b2", "in-progress", rail="busy")
        commit_all(self.root, "units")
        n = self.next()
        self.assertEqual({r["id"]: r["trails"] for r in n["rails"]}, {
            "r0": None, "started": "started", "accepted": "started", "unacc": "started", "quiet": None,
            "empty": None, "allfin": "finished", "closable": "finished", "busy": None, "bare": None})
        # on a rail that is neither todo nor closed, `finished` is exactly what the owner's queue asks to close;
        # a todo rail whose units are finished is reported here only, and the queue stays as it was
        q = json.loads(charter(self.root, "owner", "--json").stdout)["items"]
        self.assertEqual({i["key"] for i in q if i["key"].startswith("rail:")}, {"rail:closable"})

    def test_unread_statuses(self):
        for uid, status in [("snake", "in_progress"), ("caps", "In-Progress"), ("spaced", "in progress"),
                            ("shout", "NEXT"), ("donecap", "Done"), ("todo", "todo"), ("odd", "inprogress")]:
            self.put(uid, status, rail="busy")
        for uid, status in [("ok1", "next"), ("ok2", "later"), ("ok3", "now"), ("ok4", "blocked"),
                            ("ok5", "in-progress"), ("ok6", ""), ("ok7", "done"), ("ok8", "deferred")]:
            self.put(uid, status, rail="busy")
        commit_all(self.root, "units")
        rows = self.next()["unread_statuses"]
        self.assertTrue(all(set(x) == {"id", "status", "path", "near"} for x in rows))
        self.assertEqual({x["id"]: (x["status"], x["near"]) for x in rows}, {
            "snake": ("in_progress", "in-progress"), "caps": ("In-Progress", "in-progress"),
            "spaced": ("in progress", "in-progress"), "shout": ("NEXT", "next"), "donecap": ("Done", "done"),
            "todo": ("todo", None), "odd": ("inprogress", None)})
        self.assertEqual(next(x["path"] for x in rows if x["id"] == "snake"), ".taskets/snake.md")

    def test_unread_statuses_follow_done_statuses_and_need_no_road(self):
        (self.root / "charter" / "rails.md").unlink()
        set_config(self.root, done_statuses=["done", "signed-off"])
        self.accepted("plain", rail="busy")
        self.put("read", "signed-off")
        self.put("near", "Signed_Off")
        commit_all(self.root, "units")
        n = self.next()
        self.assertIsNone(n["rails"])
        self.assertEqual([(x["id"], x["near"]) for x in n["unread_statuses"]], [("near", "signed-off")])
        self.assertIn("`signed-off`", "\n".join(section(self.text(), HEADING)))

    def test_the_text_prints_near_misses_only(self):
        self.put("todo", "todo", rail="busy")
        self.put("fine", "in-progress", rail="busy")
        commit_all(self.root, "units")
        self.assertEqual(self.next()["unread_statuses"], [{"id": "todo", "status": "todo", "path": ".taskets/todo.md",
                                                           "near": None}])
        self.assertNotIn(HEADING, self.text())   # nothing new where no status is a near-miss
        for i in range(3):
            self.put(f"snake{i}", "in_progress", rail="busy")
        commit_all(self.root, "near-misses")
        lines = section(self.text(), HEADING)
        self.assertEqual(lines[0], "- snake0: `in_progress` is not read; did you mean `in-progress`? "
                                   "(.taskets/snake0.md)")
        self.assertEqual(len(lines), 3, lines)
        self.assertNotIn("todo", "\n".join(lines))
        self.assertEqual(section(self.text("--limit", "2"), HEADING)[-1], "- +1 more (`--limit`)")

    def test_next_writes_nothing(self):   # (guard)
        self.put("snake", "in_progress", rail="busy")
        self.put("broken", "done", rail="r0")
        commit_all(self.root, "units")
        before = state_files(self.root)
        self.next()
        self.text()
        self.assertEqual(state_files(self.root), before)


if __name__ == "__main__":
    unittest.main()
