"""0.4.32, four picks from two technology watches, one release.

From the BMAD-METHOD v7 watch (docs/briefs/2026-12-14-bmad-v7-picks.md):
- the chain gate finds the command string of `bash -lc`, `sh -uc`, `bash -c -l` and the like, not only after a bare `-c`;
- `depends_on:` is checked: an id that names no unit (with the prefix hint), a cycle, a dependency on a later rail.
From the GSD Core watch (docs/briefs/2026-12-15-gsd-core-picks.md):
- a supersession recorded on one side only is reported, `amends:` records a partial amendment, `charter rule` reminds,
  and the session banner says how many active decisions it left out;
- `charter config` reports the size exceptions that are no longer needed or could be tightened.
On the package at 803449d (0.4.31) the 12 tests that expect a finding fail; the 6 that check silence (a quoted
mention, a done unit, `amends:`, a commit) pass there too, as they should."""
import json
import sys
import unittest

from helpers import make_project, run_hook, charter, git, cleanup, UNIT, PKG

sys.path.insert(0, str(PKG / ".charter" / "hooks"))
sys.path.insert(0, str(PKG / ".charter"))
import chain_gate  # noqa: E402


def commit_all(root, msg):
    git(root, "add", "-A")
    return git(root, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", msg, check=False)


def unit(uid, *, status="next", depends_on=None, rail=None):
    text = UNIT.replace("id: u1", f"id: {uid}").replace("status: next", f"status: {status}")
    extra = (f"depends_on: [{', '.join(depends_on)}]\n" if depends_on is not None else "") + (f"rail: {rail}\n" if rail else "")
    return text.replace("kind: work\n", "kind: work\n" + extra)


def decision(did, *, status="active", supersedes="", amends="", superseded_by=""):
    return f"""---
id: {did}
title: Decision {did}
status: {status}
date: 2026-12-01
owner: Test Owner
kind: design
supersedes: {supersedes}
amends: {amends}
superseded_by: {superseded_by}
---

## Decision

{did}.

## Because

A test.
"""


class ChainGateCombinedFlags(unittest.TestCase):
    """BMAD v7 K14: an owner act run through a shell's combined short flag."""

    def test_the_briefs_probe(self):
        self.assertTrue(chain_gate.accept_act('bash -lc "charter accept x"'))
        self.assertTrue(chain_gate.delegate_act('sh -uc "charter delegate commit"'))

    def test_every_form_a_shell_reads_a_command_string_from(self):
        # each of these runs its string in bash or sh (checked by hand on 2026-12-15 with `echo`)
        for shell in ("bash -lc", "bash -ec", "bash -xc", "sh -uc", "bash -c -l", "bash -c --", "bash -lc --",
                      "bash --norc -c", "bash -o pipefail -c", "bash -eo pipefail -c", "sh -c -e", "bash -c"):
            self.assertTrue(chain_gate.accept_act(f"{shell} 'charter accept x'"), shell)
            self.assertTrue(chain_gate.delegate_act(f"{shell} 'charter delegate commit'"), shell)

    def test_a_quoted_mention_stays_allowed(self):
        for shell in ("bash -c", "bash -lc", "sh -uc -e"):
            self.assertFalse(chain_gate.accept_act(f"{shell} \"echo 'charter accept x'\""), shell)
            self.assertFalse(chain_gate.delegate_act(f"{shell} \"echo 'charter delegate commit'\""), shell)
        # a word after the command string is $0, not a command
        self.assertFalse(chain_gate.accept_act("bash -lc 'echo hi' 'charter accept x'"))

    def test_the_hook_denies_it(self):
        root = make_project()
        self.addCleanup(cleanup, root)
        code, out, stdout, stderr = run_hook(root, "chain_gate", {
            "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "tool_input": {"command": "bash -lc 'python3 .charter/bin/charter accept u1 AC-1 --expected abc'"}})
        self.assertEqual(out.get("hookSpecificOutput", {}).get("permissionDecision"), "deny", stdout + stderr)


class DependsOn(unittest.TestCase):
    """BMAD v7 K3: nothing read `depends_on:` before."""

    def setUp(self):
        self.root = make_project()
        self.addCleanup(cleanup, self.root)

    def put(self, uid, **kw):
        (self.root / ".taskets" / f"{uid}.md").write_text(unit(uid, **kw))

    def test_a_short_id_is_reported_with_the_full_one(self):
        self.put("20260927-1402-x")
        self.put("u-dep", depends_on=["20260927-1402"])
        commit_all(self.root, "a unit names its dependency by a short id")
        r = charter(self.root, "check", "--rails")
        lines = [l for l in r.stdout.splitlines() if "u-dep depends on" in l]
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertIn("charter/rails warn", lines[0])
        self.assertIn("`20260927-1402`", lines[0])
        self.assertIn("did you mean 20260927-1402-x?", lines[0])
        self.assertEqual(r.returncode, 0, r.stdout)   # a warning, never a refusal

    def test_a_unit_named_by_its_id_or_its_file_stem_is_found(self):
        self.put("dep-a")
        (self.root / ".taskets" / "long-file-name.md").write_text(unit("short-id"))
        self.put("u-dep", depends_on=["dep-a", "long-file-name", "short-id"])
        commit_all(self.root, "dependencies by id and by stem")
        r = charter(self.root, "check", "--rails")
        self.assertNotIn("depends on", r.stdout)

    def test_a_cycle_is_reported_once(self):
        self.put("c1", depends_on=["c2"])
        self.put("c2", depends_on=["c3"])
        self.put("c3", depends_on=["c1"])
        commit_all(self.root, "a three-unit cycle")
        r = charter(self.root, "check", "--rails")
        lines = [l for l in r.stdout.splitlines() if "cycle" in l]
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertIn("c1 -> c2 -> c3 -> c1", lines[0])

    def test_a_finished_unit_breaks_no_ring_and_raises_nothing(self):
        self.put("c1", depends_on=["c2"])
        self.put("c2", status="done", depends_on=["c1", "gone"])
        commit_all(self.root, "a done unit's dependencies are history")
        r = charter(self.root, "check", "--rails")
        self.assertNotIn("cycle", r.stdout)
        self.assertNotIn("`gone`", r.stdout)

    def test_a_dependency_on_a_later_rail(self):
        (self.root / "charter" / "rails.md").write_text(
            "| id | title | status | order |\n|---|---|---|---|\n| r1 | First | next | 1 |\n| r2 | Second | todo | 2 |\n")
        self.put("u1", rail="r1")
        self.put("early", rail="r1", depends_on=["late"])
        self.put("late", rail="r2")
        commit_all(self.root, "the road's order and a dependency against it")
        r = charter(self.root, "check", "--rails")
        lines = [l for l in r.stdout.splitlines() if "later on the road" in l]
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertIn("unit early depends on late", lines[0])

    def test_next_json_carries_them(self):
        self.put("20260927-1402-x")
        self.put("u-dep", depends_on=["20260927-1402"])
        self.put("c1", depends_on=["c2"])
        self.put("c2", depends_on=["c1"])
        commit_all(self.root, "both problems")
        r = charter(self.root, "next", "--json")
        deps = json.loads(r.stdout)["dependencies"]
        self.assertIn({"kind": "unknown", "id": "u-dep", "path": ".taskets/u-dep.md", "depends_on": "20260927-1402",
                       "hint": "20260927-1402-x"}, deps)
        self.assertIn({"kind": "cycle", "id": "c1", "path": ".taskets/c1.md", "cycle": ["c1", "c2", "c1"]}, deps)

    def test_a_commit_hears_only_about_its_own_units(self):
        self.put("u-dep", depends_on=["nothing-here"])
        commit_all(self.root, "a backlog problem")
        (self.root / "README.md").write_text("changed\n")
        git(self.root, "add", "README.md")
        self.assertNotIn("depends on", charter(self.root, "check", "--staged", "--rails").stdout)
        (self.root / ".taskets" / "u-dep.md").write_text(unit("u-dep", depends_on=["nothing-here", "still-nothing"]))
        git(self.root, "add", "-A")
        self.assertIn("depends on `still-nothing`", charter(self.root, "check", "--staged", "--rails").stdout)


class OneSidedSupersession(unittest.TestCase):
    """GSD Core K1: `supersedes:` written on the successor, nothing on the decision it names."""

    def setUp(self):
        self.root = make_project()
        self.addCleanup(cleanup, self.root)
        self.decs = self.root / "charter" / "decisions"

    def warnings(self):
        r = charter(self.root, "check", "--all", "--decisions")
        return [l for l in r.stdout.splitlines() if "supersedes `retry-limit`" in l]

    def test_an_active_successor_of_an_active_decision_warns_once(self):
        (self.decs / "new-limit.md").write_text(decision("new-limit", supersedes="retry-limit"))
        commit_all(self.root, "a successor, ruled on one side")
        lines = self.warnings()
        self.assertEqual(len(lines), 1)
        self.assertIn("charter/decisions warn [charter/decisions/new-limit.md]", lines[0])
        self.assertIn("charter rule retry-limit superseded --by new-limit", lines[0])
        self.assertIn("amends: retry-limit", lines[0])

    def test_amends_or_the_other_side_silences_it(self):
        (self.decs / "new-limit.md").write_text(decision("new-limit", supersedes="retry-limit", amends="retry-limit"))
        commit_all(self.root, "a partial amendment")
        self.assertEqual(self.warnings(), [])
        (self.decs / "new-limit.md").write_text(decision("new-limit", supersedes="retry-limit"))
        old = (self.decs / "retry-limit.md").read_text()
        (self.decs / "retry-limit.md").write_text(old.replace("status: active", "status: superseded\nsuperseded_by: new-limit"))
        commit_all(self.root, "both sides recorded")
        self.assertEqual(self.warnings(), [])

    def test_a_commit_is_not_told(self):
        (self.decs / "new-limit.md").write_text(decision("new-limit", supersedes="retry-limit"))
        git(self.root, "add", "-A")
        self.assertNotIn("supersedes `retry-limit`", charter(self.root, "check", "--staged").stdout)

    def test_ruling_the_successor_active_prints_the_reminder(self):
        (self.decs / "new-limit.md").write_text(decision("new-limit", status="proposed", supersedes="retry-limit"))
        commit_all(self.root, "a proposed successor")
        r = charter(self.root, "rule", "new-limit", "active")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("reminder: decision `new-limit` supersedes `retry-limit`", r.stdout)
        self.assertIn("charter rule retry-limit superseded --by new-limit", r.stdout)

    def test_the_banner_counts_what_it_left_out(self):
        for i in range(31):
            (self.decs / f"extra-{i:02d}.md").write_text(decision(f"extra-{i:02d}"))
        commit_all(self.root, "33 active decisions")
        code, out, stdout, stderr = run_hook(self.root, "session_start", {"hook_event_name": "SessionStart", "source": "startup"})
        self.assertIn("+2 more: charter/decisions/INDEX.md lists every decision", stdout, stderr)


class ExceptionSlack(unittest.TestCase):
    """GSD Core K3: a size exception's budget never tightens."""

    def setUp(self):
        self.root = make_project()
        self.addCleanup(cleanup, self.root)
        for name, n in (("shrunk.py", 700), ("grown.py", 2000), ("tight.py", 2000)):
            (self.root / "app" / name).write_text("x = 1\n" * n)
        cfgp = self.root / "charter" / "config.json"
        cfg = json.loads(cfgp.read_text())
        cfg["size_exceptions"] = [
            {"path": "app/shrunk.py", "lines": 2000, "because": "big once", "expires": "2099-01-01"},
            {"path": "app/grown.py", "lines": 3000, "because": "big", "expires": "2099-01-01"},
            {"path": "app/tight.py", "lines": 2500, "because": "big", "expires": "2099-01-01"},
            {"path": "app/gone.py", "lines": 1000, "because": "deleted since", "expires": "2099-01-01"}]
        cfgp.write_text(json.dumps(cfg, indent=2))
        commit_all(self.root, "exceptions granted long ago")

    def test_config_names_what_to_drop_and_what_to_tighten(self):
        r = charter(self.root, "config")
        self.assertEqual(r.returncode, 0, r.stdout)   # information, not a problem in the config
        self.assertRegex(r.stdout, r"size exception app/shrunk\.py: not needed, the file is 700 lines, within the 800-line limit")
        self.assertIn("size exception app/grown.py: tighten to 2500 (budget 3000, file 2000 lines", r.stdout)
        self.assertIn("size exception app/gone.py: not needed, the file is gone", r.stdout)
        self.assertNotIn("app/tight.py", r.stdout)

    def test_never_at_a_commit(self):
        (self.root / "app" / "grown.py").write_text("x = 1\n" * 2001)
        git(self.root, "add", "-A")
        self.assertNotIn("tighten", charter(self.root, "check", "--staged").stdout)


if __name__ == "__main__":
    unittest.main()
