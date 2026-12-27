---
id: 20261227-0350-a-proposal-states-its-confidence
title: A proposed decision or change request states how sure its recommendation is, and the owner's queue shows it
status: done
priority: p2
created: 2026-12-27
updated: 2026-12-27
category: method
tags: [charter, release-0.4.33]
origin: tele-claude, Gui 2026-12-27
perimeter: [package/.charter/checks.py, package/.charter/owner.py, package/.charter/bin/charter, package/.charter/lib.py, package/charter/templates/decision.md, package/charter/templates/change.md, package/.claude/skills/charter-decision/SKILL.md, tests/test_stated_confidence_0_4_33.py]
decisions: []
kind: work
---

## Context

The owner asked, in tele-claude on 2026-12-27, for a clear confidence on every suggested choice. 22 of the 33 decisions open on that desk were charter recommendations, and charter had no field for a confidence.

## Acceptance

- [x] AC-1: the queue carries the three fields, a value it cannot show is null and warned about, an unstated one is silent — probe: `cd tests && python3 -B -m unittest test_stated_confidence_0_4_33`
- [x] AC-2: the full suite passes

## Log

- 2026-12-27 filed and built by the 0.4.33 session
- 2026-12-27 an independent review (codex) found five things, all confirmed and fixed: a change request could hide a decision of the same id from the check, a recommendation of the wrong kind passed in silence, an escape sequence reached the terminal, the upgrade note promised words the text view does not print, and a test helper passed when the check had crashed

## Evidence

- `$ cd tests && python3 -B -m unittest test_stated_confidence_0_4_33` → exit 0; against the 0.4.32 package (7abd3d0) all 5 tests of the first version fail
- the 59 modules of the suite in `AGENTS.md`, run one process each, four at a time: all exit 0 (2026-12-27)
