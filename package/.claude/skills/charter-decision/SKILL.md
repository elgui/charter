---
name: charter-decision
description: Record a design decision, a lesson, or a change request under the charter method. USE WHEN a choice is made that other code will depend on, when the user says "record the decision", "write that down", "this is out of scope", "the client wants something else", "change request", "lesson learned", OR when a gate refused an edit for a retired decision or an out-of-scope path.
---

# charter-decision

## A design decision

1. Copy `charter/templates/decision.md` to `charter/decisions/<slug>.md`. The slug is the id.
2. Fill `## Decision` (current state, one paragraph), `## Because` (the case: incident, measurement or constraint, with anchors) and `## Stops applying when`. Set `expires:` to a date or a condition. A date is exclusive, so the decision counts as expired from the start of that day, and it must be later than `date:`.
3. If files must cite it, set `binds:` to their globs and add `charter:<slug>` in a comment in each. If it can be checked by a command, set `check:`, once the code it guards exists. A check never seen failing proves nothing, so before the decision goes active, break the guarded code on scratch (another name for the call, the constant changed, the call deleted), run the check, see it fail, undo the break, and record it under `## Because` as `$ <break>; <check>` → exit <n>. A check over paths that do not exist can pass on their absence (`grep -s` hides the error, `!` turns it into a pass), and `charter check --all` warns about a decision whose `binds:` matches no file.
4. Status `proposed` when the owner must settle it (a commitment, as `.claude/rules/charter.md` § Decisions and memory lists them); `active` otherwise. While it is `proposed`, set `ask:` and `recommend:`, and with them `confidence:` (a whole percent from 1 to 99: your honest estimate that the recommendation is right), `unverified:` (what you did not check; "nothing" is almost never true) and `flips_if:` (what would change your pick). The owner reads them beside the recommendation. Never edit an active decision: write a new file with `supersedes: <old-id>` and tell the owner, who rules the old one with `charter rule <old-id> superseded --by <new-id>`; until then `charter check --all` warns that the relation is recorded on one side only. When the new decision replaces only part of the old one, which stays in force, write `amends: <old-id>` instead: both stay active and citable. Changing the `status`, `check:` or `binds:` of an existing decision is refused to an agent. Each decision needs its own id; a file that takes another's id is refused.
5. `python3 .charter/bin/charter decisions index`.

## A lesson

Same file, `kind: lesson`, `owner:` set. A lesson without the case that justified it is a warning in `charter check --memory`. Do not write project lessons into personal auto-memory.

## A change request

1. Copy `charter/templates/change.md` to `charter/changes/<slug>.md`, status `proposed`, `paths:` naming what it would touch. With a recommendation, state `confidence:`, `unverified:` and `flips_if:` as for a decision.
2. Say so to the owner in your final message. Only the owner sets `approved`, `approved_by` and `approved_on`; an agent's edit of those fields is refused. Until all three are set the paths stay refused by the scope gate.
