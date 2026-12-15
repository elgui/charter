---
id: 20261215-0432-chain-gate-combined-shell-flags
title: The chain gate finds an owner act behind bash -lc, sh -uc and bash -c -l
status: done
priority: p2
created: 2026-12-15
updated: 2026-12-15
category: method
tags: [charter, release-0.4.32, bmad-method-v7-2026-12-13]
origin: bmad-method-v7-2026-12-13
perimeter: [package/.charter/hooks/chain_gate.py, tests/test_watch_picks_0_4_32.py]
decisions: []
kind: work
---

## Context

BMAD v7 watch K14: accept_act and delegate_act recursed into a shell's string only after a literal `-c` token. Brief: `docs/briefs/2026-12-14-bmad-v7-picks.md`. Released in 0.4.32 on branch `release/0.4.32-watch-picks`.

## Acceptance

- [x] AC-1: the brief's probe passes, and the same tests fail on the 0.4.31 package (803449d) — probe: `cd tests && python3 -B -m unittest test_watch_picks_0_4_32.ChainGateCombinedFlags`

## Evidence

- `tests/test_watch_picks_0_4_32.py` class `ChainGateCombinedFlags`: OK on the branch; run against the 0.4.31 package (package/ stashed), all 12 positive tests of the module fail and only the 6 silence checks pass (2026-12-15).

## Log

- 2026-12-15 filed and built by the 0.4.32 session
