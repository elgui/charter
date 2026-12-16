---
id: 20261215-0432-size-exception-slack
title: charter config reports size exceptions that are not needed or could be tightened
status: done
priority: p2
created: 2026-12-15
updated: 2026-12-15
category: method
tags: [charter, release-0.4.32, gsd-core-2026-12-15]
origin: gsd-core-2026-12-15
perimeter: [package/.charter/checks.py, package/.charter/bin/charter, tests/test_watch_picks_0_4_32.py]
decisions: []
kind: work
---

## Context

GSD Core watch K3: an exception's budget is set once and never tightens. Brief: `docs/briefs/2026-12-15-gsd-core-picks.md`. Released in 0.4.32 on branch `release/0.4.32-watch-picks`.

## Acceptance

- [x] AC-1: the brief's probe passes, and the same tests fail on the 0.4.31 package (803449d) — probe: `cd tests && python3 -B -m unittest test_watch_picks_0_4_32.ExceptionSlack`

## Evidence

- `tests/test_watch_picks_0_4_32.py` class `ExceptionSlack`: OK on the branch; run against the 0.4.31 package (package/ stashed), all 12 positive tests of the module fail and only the 6 silence checks pass (2026-12-15).

## Log

- 2026-12-15 filed and built by the 0.4.32 session
