---
id: 20270101-1950-the-delegate-asks-the-desk-before-it-merges
title: "The owner's delegate asks the owner's desk before it merges, and on a no the merge is the owner's with the delegate's verdict"
status: done
priority: p1
created: 2027-01-01
updated: 2027-01-02
done: 2027-01-02
category: feature
tags: [charter, delegate, merges]
origin: tele-claude unit 20261231-1501-od02-the-delegate-asks-the-desk-before-it-merges
project_root: /home/gui/Projects/charter
group: one-door-delegate
group_order: 1
order: 1
harness: claude
model: opus
effort: high
kind: work
decisions: []
perimeter: [bin/charter-delegate, tests/test_delegate_watcher.py, docs/design/owner-delegate.md, .taskets/20270101-1950-the-delegate-asks-the-desk-before-it-merges.md]
---

## Context

**Why.** Gui ruled on 31 December 2026 that whoever merges without him asks the Owner Desk first (tele-claude decision `one-door-for-merges`, readable at `/home/gui/Projects/tele-claude/charter/decisions/one-door-for-merges.md`). Where this unit and the ruling differ, the ruling wins: stop and ask. The desk can answer since tele-claude pull request #662. The delegate does not ask yet.

**The date.** From 18 January 2027 a client uses leCRM, and a merge into its main goes live by itself. This has to be live before that day.

**The question.** `owner autopilot may-land merge --root <checkout>`. Exit 0 is a yes and 3 is a no, with the reason on one line of output. Every other exit, a command that is missing and a time-out are no answer.

**Where the code is.** `handle` in `bin/charter-delegate`. Its last part, under `# a merge`, goes from the judge's yes straight to `gh pr merge`.

## What to build

1. **Ask last.** After the rules and the judge have said yes, and just before `gh pr merge`, ask the desk about this checkout. When the rules or the judge say no, hand back as today and do not ask the desk. A dry run may ask, since the question changes nothing, but it files and records nothing.
2. **Where the desk is** is a setting of the machine: `CHARTER_DELEGATE_DESK`, the path of the `owner` command. Without it nothing changes, because other machines have no desk. With it, a command that is missing or fails is no answer.
3. **On a no:**
   - File the merge as a named act: `owner ask do --act merge --pr <n> --checkout <checkout> --because L4 --title … --details …`. The details carry the judge's verdict and the desk's reason.
   - File once for one commit. The desk refuses a second filing and exits 1 with "it is on the desk already, as oa-…": that counts as filed.
   - Settle the request as `escalated`, with `--judge owner-desk`. See *The mark* below.
   - When the filing fails for another reason, the message to the owner's phone is the one of today.
4. **No answer** leaves the request for the next run, up to `PENDING_GRACE_S` (30 minutes), as for a pull request that is not ready. Then hand it back as in point 3, with "the desk gave no answer" as the reason. The judge is paid once for one head: while the request waits for the desk, a later run uses the verdict the judge already gave for that same head. A new head is judged again.
5. **The record** (`ledger.jsonl`) and the evening message say that it was the desk's no.

**The mark.** `charter delegate settle` takes any word for `--judge`, and `handover --merge <n> --wait` then prints "handed <id> back to the owner (escalated, judged by owner-desk): <reason>" and exits 3 (`wait` in `package/.charter/delegate.py`). Use exactly `owner-desk`. The road loop reads that word to tell the desk's no from a refusal of the change (unit `20270101-1951-the-road-loop-asks-the-desk-before-it-merges` in the skills repository). So `package/` does not change, and this is not a release.

## How to work

- The tests replace GitHub and the judge with stubs (`FAKE_GH`, `FAKE_CLAUDE`). Add a stub desk in the same way, and put the new tests in a class `DeskAnswers` of `tests/test_delegate_watcher.py`. No test may reach the real desk, so `Watcher.env` must leave `CHARTER_DELEGATE_DESK` empty by default.
- The module takes about 85 seconds.
- `docs/design/owner-delegate.md` § Merges gets the question, the setting and the mark.

## Anti-patterns

- DO NOT teach the delegate the desk's positions or dates: it asks, and reads yes or no.
- DO NOT let a missing answer pass as yes.
- DO NOT change what the delegate does with commits, rulings and upgrades.
- DO NOT edit the crontab and do not file anything on the real desk. The cron line of this server is a later act of the owner, prepared from the tele-claude unit.

## Acceptance

- [x] AC-1: a no of the desk stops the merge after the judge said yes, files one named act with both reasons, counts "on the desk already" as filed, and is settled as judged by `owner-desk` — probe: `cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no`
- [x] AC-2: no answer waits for the next run without paying the judge again for the same head, and is handed back after 30 minutes — probe: `cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no_answer`
- [x] AC-3: a yes merges as today — probe: `cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_yes`
- [x] AC-4: a machine without the setting is not changed — probe: `cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no_desk`
- [x] AC-5: (guard) the delegate's other tests pass — probe: `cd tests && printf '%s\n' test_delegate_watcher test_delegate_0_4_14 | xargs -n 1 -P 2 python3 -B -m unittest`
- [x] AC-6: the design document names the setting — probe: `grep -q CHARTER_DELEGATE_DESK docs/design/owner-delegate.md`

## Evidence

- AC-1 to AC-4, AC-6: each probe as written, exit 0 (2027-01-02, code of 18758a3)
- AC-5: 46 and 69 tests, OK, with `GIT_AUTHOR_*` and `GIT_COMMITTER_*` taken out of the environment. With the identity that an automated run sets there, `test_commit_is_the_delegates_with_the_owner_as_author` fails, and it fails the same way on the base d08b73e: it expects git's configured author
- against the desk's own code, by hand: `may_merge` on the real desk (read only) gave a yes for charter and leCRM, and no answer for a store it could not read. `file_merge` on a scratch store (`TELE_CLAUDE_ROOT=<scratch>`) filed one act, took the second filing as filed, and reported the refusal of a merged pull request. Nothing was filed on the real desk
- `$ PYTHONPATH=services python3 -m checker --workspace /home/gui/Projects/.worktrees/home_gui_Projects_charter/auto--one-door-delegate-20270102 --tasket 20270101-1950-the-delegate-asks-the-desk-before-it-merges --base-ref d08b73e85921c602d3e1c5ee10c6064616cbb0ae --author ga-20270102-c3189a@automator.invalid --branch auto/one-door-delegate-20270102 --probe-timeout 900 --total-timeout 3600 --exclude-prefix .automation-progress- --exclude-prefix automation-report- --supervisor-author close@automator.invalid` → pass (level 3)
- checker checker/4 passed HEAD 38c0c707dc1f3e91a3c55918abb97612ab3c5185; the step's commits: 18758a3fde3d, 38c0c707dc1f
- `$ cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no` → exit 0
- `$ cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no_answer` → exit 0
- `$ cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_yes` → exit 0
- `$ cd tests && python3 -B -m unittest test_delegate_watcher.DeskAnswers.test_no_desk` → exit 0
- `$ cd tests && printf '%s\n' test_delegate_watcher test_delegate_0_4_14 | xargs -n 1 -P 2 python3 -B -m unittest` → exit 0
- `$ grep -q CHARTER_DELEGATE_DESK docs/design/owner-delegate.md` → exit 0

## Log

- 2027-01-01: written from tele-claude unit `20261231-1501-od02`, so that a run can take it in the repository that holds the code (asked by Gui). The cron line and tele-claude's own texts stay in that unit.
- 2027-01-02: built. Two choices the text left open: the act names the project's main checkout, since a worktree that asked can be gone before the click; and when the act is filed, the phone message names it in place of the `gh pr merge` line.
- 2027-01-02: closed by automation run `ga-20270102-c3189a` (step 1): pass (level 3): commits 18758a3fde3d, 38c0c707dc1f.
