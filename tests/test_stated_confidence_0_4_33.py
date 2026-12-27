"""0.4.33: a proposal says how sure its recommendation is, and the owner's queue shows it.

tele-claude's Owner Desk showed 22 charter recommendations on 2026-12-27, none with a confidence: the record had no
field for one. The number is shown; it ranks nothing and gates nothing."""
import json
import unittest

from helpers import make_project, charter, cleanup

DECISION = """---
id: pick-db
title: Postgres for records
status: {status}
date: 2026-12-27
owner: Test Owner
kind: design
ask: Do records live in Postgres?
{extra}expires: 2027-12-01
---

## Decision

Postgres.

## Because

Tested.
"""
CHANGE = """---
id: extra
title: An export
status: proposed
date: 2026-12-27
paths: [app/export.py]
{extra}approved_by:
approved_on:
---

## What is asked

An export.
"""


class StatedConfidence(unittest.TestCase):
    def setUp(self):
        self.root = make_project()
        self.addCleanup(cleanup, self.root)

    def write(self, extra="", status="proposed", change=False):
        p = self.root / "charter" / ("changes/extra.md" if change else "decisions/pick-db.md")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text((CHANGE if change else DECISION).format(extra=extra, status=status), encoding="utf-8")

    def item(self, key="decision:pick-db"):
        r = charter(self.root, "owner", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return {i["key"]: i for i in json.loads(r.stdout)["items"]}[key]

    def said(self, key="decision:pick-db"):
        it = self.item(key)
        return it["confidence"], it["unverified"], it["flips_if"]

    def findings(self):
        r = charter(self.root, "check", "--all")
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("charter check: 0 blocking", out)      # it ran to its end, so silence means no finding
        return [l for l in out.splitlines() if "confidence:`" in l or "confidence: " in l]

    def test_the_queue_carries_what_the_proposal_states(self):
        self.write("recommend: active\nconfidence: 75\nunverified: The price of a replica.\nflips_if: Records stay under 1 GB.\n")
        self.assertEqual(self.said(), (75, "The price of a replica.", "Records stay under 1 GB."))
        self.assertEqual(self.item()["contract"], 1)
        text = charter(self.root, "owner").stdout
        self.assertIn("recommended: active, 75% sure (the proposer's own estimate)", text)
        self.assertIn("not checked: The price of a replica.", text)
        self.assertIn("would change it: Records stay under 1 GB.", text)
        self.assertEqual(self.findings(), [])

    def test_a_change_request_states_it_too(self):
        self.write("recommend: approved\nconfidence: 60\n", change=True)
        self.assertEqual(self.said("change:extra"), (60, None, None))
        self.assertEqual(self.findings(), [])
        self.write("recommend: active\nconfidence: 60\n", change=True)      # a decision's ruling, not a change's
        self.assertEqual(self.said("change:extra"), (None, None, None))
        self.assertEqual(len(self.findings()), 1)

    def test_a_change_request_with_the_same_id_hides_nothing(self):
        self.write("recommend: active\nconfidence: 100\n")
        p = self.root / "charter" / "changes" / "pick-db.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(CHANGE.format(extra="").replace("id: extra", "id: pick-db").replace("status: proposed", "status: rejected"), encoding="utf-8")
        self.assertEqual(len(self.findings()), 1)

    def test_an_escape_sequence_does_not_reach_the_terminal(self):
        self.write("recommend: active\nconfidence: 75\nunverified: The\x1b[2K price.\n")
        self.assertEqual(self.said()[1], "The[2K price.")
        self.assertNotIn("\x1b", charter(self.root, "owner").stdout)
        self.write("recommend: active\nconfidence: \x1b[1A9000\n")
        self.assertNotIn("\x1b", self.findings()[0])

    def test_an_unstated_confidence_is_null_and_no_finding(self):
        self.write("recommend: active\nconfidence:\nunverified:\nflips_if:\n")
        self.assertEqual(self.said(), (None, None, None))
        self.assertIn("recommended: active\n", charter(self.root, "owner").stdout)
        self.assertEqual(self.findings(), [])

    def test_what_the_queue_cannot_show_is_null_and_a_warning(self):
        for extra in ("recommend: active\nconfidence: 0\n", "recommend: active\nconfidence: 100\n",
                      "recommend: active\nconfidence: high\n", "recommend: active\nconfidence: 7.5\n", "confidence: 75\n",
                      "recommend: approved\nconfidence: 75\n",
                      "recommend: active\nconfidence: 7\x1b5\n", "recommend: act\x1bive\nconfidence: 75\n",   # the check reads what the queue reads
                      "recommend: active\nunverified: Something.\n"):
            with self.subTest(extra):
                self.write(extra)
                self.assertEqual(self.said(), (None, None, None))
                self.assertEqual(len(self.findings()), 1)

    def test_a_long_line_is_cut_and_a_ruled_decision_is_history(self):
        self.write("recommend: active\nconfidence: 75\nunverified: " + "x" * 300 + "\n")
        self.assertEqual(len(self.said()[1]), 240)
        self.assertEqual(len(self.findings()), 1)
        self.write("recommend: active\nconfidence: 100\n", status="active")
        self.assertEqual(self.findings(), [])


if __name__ == "__main__":
    unittest.main()
