# Brief for charter: two picks from the BMAD-METHOD v7 watch (2026-12-14)

Gui picked these on 2026-12-14 (take-6 on Owner Desk ask oa-hglw), from the tele-claude watch report
`/home/gui/Projects/tele-claude/docs/ext/bmad-method-v7-2026-12-13/README.md`. Both are small stdlib changes to the
charter package and can ship together as one release (0.4.32) on a branch. Nothing was written in the charter repository
from tele-claude. The session spawned in `/home/gui/Projects/charter` moves this brief to
`docs/briefs/2026-12-14-bmad-v7-picks.md`, files its units, and builds the release on a branch; releasing it and
upgrading installs stay Gui's.

Pins when filed: charter HEAD `803449d`, package `0.4.31`; tele-claude's install is `0.4.31`; BMAD-METHOD `466d3822`
(v7.2.1). The evidence below is copied from the watch, because this repository cannot resolve its E ids.

## K14: the chain gate misses combined short flags (high, S)

**What happens today.** `package/.charter/hooks/chain_gate.py` lines 100 and 124 (`accept_act` and `delegate_act`)
recurse into a shell's command string only when the literal token `-c` is present: `"-c" in rest`. A combined short
flag hides the command. Re-run on 2026-12-13 against the install in tele-claude (identical lines in the package at
`803449d`):

```
$ python3 -c 'import sys; sys.path.insert(0, ".charter/hooks"); import chain_gate; print({"bash -c accept": chain_gate.accept_act("bash -c \"charter accept foo\""), "bash -lc accept": chain_gate.accept_act("bash -lc \"charter accept foo\""), "bash -ec accept": chain_gate.accept_act("bash -ec \"charter accept foo\""), "bash -lc delegate": chain_gate.delegate_act("bash -lc \"charter delegate commit\""), "sh -uc delegate": chain_gate.delegate_act("sh -uc \"charter delegate commit\"")})'
{'bash -c accept': True, 'bash -lc accept': False, 'bash -ec accept': False, 'bash -lc delegate': False, 'sh -uc delegate': False}
```

So an agent can run an owner-only act (`charter accept`, `charter delegate commit`) through `bash -lc "…"` and the hook
lets it through.

**Smallest version.** Find the command-string flag as the first token before `--` that starts with a single `-` and
contains `c` (`-c`, `-lc`, `-ec`, `-uc`, `-xc`), and recurse into the token after it, in both functions. This is the
match BMAD v7 uses in `tools/hooks/checks/pre_tool.py` (`_CommandFlagParser`, MIT). Stay stdlib only; do not add
`tree-sitter-bash`.

**Probe (fails today, passes after):**
`python3 -c 'import sys; sys.path.insert(0, "package/.charter/hooks"); import chain_gate; assert chain_gate.accept_act("bash -lc \"charter accept x\"") and chain_gate.delegate_act("sh -uc \"charter delegate commit\"")'`

Keep the existing behaviour for a quoted mention: `bash -lc "echo 'charter accept x'"` must stay `False`, as
`bash -c "echo 'charter accept x'"` is today.

## K3: nothing checks `depends_on` (medium, S)

**What happens today.** The charter package has no reference to `depends_on` (`grep -rn depends_on package/.charter`
prints nothing at `803449d`). In tele-claude on 2026-12-13, out of 1,082 units, 209 carry `depends_on`; one open unit,
`.taskets/20260929-2000-codex-pi-deterministic-tool-gate.md:13`, named its dependency by a short id
(`20260927-1402`) that matches no unit id exactly; the full id is
`20260927-1402-d33-gg2-needs-you-codex-hooks-pi-extension`. tele-claude corrected that unit on 2026-12-14, so the probe
below uses a fixture instead of the live unit. A dependency cycle (`rc12` and `rc11`) was also caught only by a manual
review (tele-claude `charter/specs/r26-report-convention.md:149`). tele-claude's own road code already flags missing
dependencies (`services/charter_road.py:256-269`) and cycles inside its run builder
(`services/charter_road_plan.py:153-157`), but charter itself, which every project runs, does not.

**Smallest version.** A pure `check_dependencies(units, rails)` in the package (`rails.py` or `checks.py`), reported
by `charter check --rails` and in `charter next --json`, warning only, never refusing:
1. a `depends_on` id on an open unit that matches no unit, with the unique prefix match as a hint when there is one;
2. a cycle in `depends_on`;
3. an open unit that depends on a unit of a later rail (`dep_rail.order > unit_rail.order`), warning only. On
   2026-12-13 tele-claude had none, so this third check is the least valuable and may be dropped.

Warnings, not a gate, because a rule that refuses on road structure is the owner's to add.

**Probe (fails today, passes after):** a test in the package's suite that builds a scratch project with a unit whose
`depends_on` names `20260927-1402` while the only unit is `20260927-1402-x`, and asserts that `charter check --rails`
prints a warning naming both ids and the prefix hint, and that a two-unit cycle is reported.

## Not in this brief

The watch's other charter candidates were not picked: K2 (`charter trace`, after the spec recipe releases), K4
(append-only edit logs), K17 (recon firewall in the spec recipe), K6, K10 and K22. They stay in the report.
