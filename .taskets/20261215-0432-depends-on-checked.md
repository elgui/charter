---
id: 20261215-0432-depends-on-checked
title: charter check --rails and next --json report unknown depends_on ids, cycles and later-rail dependencies
status: done
priority: p2
created: 2026-12-15
updated: 2026-12-15
category: method
tags: [charter, release-0.4.32, bmad-method-v7-2026-12-13]
origin: bmad-method-v7-2026-12-13
perimeter: [package/.charter/rails.py, package/.charter/bin/charter, tests/test_watch_picks_0_4_32.py]
decisions: []
kind: work
---

## Context

BMAD v7 watch K3: nothing in the package read `depends_on:`. Brief: `docs/briefs/2026-12-14-bmad-v7-picks.md`. Released in 0.4.32 on branch `release/0.4.32-watch-picks`.

## Acceptance

- [x] AC-1: the brief's probe passes, and the same tests fail on the 0.4.31 package (803449d) — probe: `cd tests && python3 -B -m unittest test_watch_picks_0_4_32.DependsOn`

## Evidence

- `tests/test_watch_picks_0_4_32.py` class `DependsOn`: OK on the branch; run against the 0.4.31 package (package/ stashed), all 12 positive tests of the module fail and only the 6 silence checks pass (2026-12-15).

## Log

- 2026-12-15 filed and built by the 0.4.32 session
