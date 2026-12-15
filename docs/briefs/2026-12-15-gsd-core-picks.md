# Brief for charter: two picks from the gsd-core watch (2026-12-15)

Gui picked these on 2026-12-15 (take-6 on Owner Desk ask oa-6pr5), from the tele-claude watch report `docs/ext/gsd-core-2026-12-15/README.md`. Both are small stdlib warnings in the charter package; neither refuses anything. They can ship in the same release as the two bmad-v7 picks still waiting in `docs/ext/bmad-method-v7-2026-12-13/brief-charter.md` (K14, the chain gate's combined-flag bypass, and K3, `depends_on` validation). Nothing was written in the charter repository from tele-claude. The session spawned in `/home/gui/Projects/charter` moves this brief to `docs/briefs/2026-12-15-gsd-core-picks.md`, files its units and builds the release on a branch; releasing it and upgrading installs stay Gui's.

Pins when filed: charter HEAD `803449d` (outside this repository: /home/gui/Projects/charter), package 0.4.31, installed in tele-claude as 0.4.31; tele-claude HEAD `24645cba`; gsd-core `8e2a088f` (from the upstream clone), v1.25.0, MIT. The evidence below is copied from the watch, because the charter repository cannot resolve this report's E ids.

## K1: a supersession recorded on one side only (medium, S)

**What happens today.** `charter rule <id> superseded --by X` writes `superseded_by` on the decision being ruled, and ruling a successor `active` writes nothing to the decision it names in `supersedes:` (installed `.charter/owner.py:622-650`). No code reads `supersedes:` at all: `grep -rn supersedes .charter/ --include=*.py` finds only override text in `checks.py`. The second step, "the owner sets the old one to `superseded` with `superseded_by:`", is a manual instruction in the charter repository's `docs/gates.md:103` (outside this repository). In tele-claude, two pairs of active decisions name each other one way only (re-run 2026-12-15):

```
$ grep -nE '^(status|supersedes|superseded_by):' charter/decisions/{pi-primary-interactive-coding,harness-primacy-claude-unchanged,worker-guard-follows-the-launch-site,worker-guard-keys-on-automator-identity}.md
charter/decisions/harness-primacy-claude-unchanged.md:4:status: active
charter/decisions/harness-primacy-claude-unchanged.md:10:superseded_by:
charter/decisions/worker-guard-follows-the-launch-site.md:5:status: active
charter/decisions/worker-guard-follows-the-launch-site.md:17:supersedes: worker-guard-keys-on-automator-identity
charter/decisions/pi-primary-interactive-coding.md:4:status: active
charter/decisions/pi-primary-interactive-coding.md:8:supersedes: harness-primacy-claude-unchanged
charter/decisions/worker-guard-keys-on-automator-identity.md:4:status: active
charter/decisions/worker-guard-keys-on-automator-identity.md:12:superseded_by:
```

Both successors are **partial amendments**: pi-primary "supersedes the prohibition on global pi configuration only", and worker-guard-follows says everything else in its predecessor "is unchanged". So forcing `superseded_by` would be wrong: marking either predecessor superseded would make the decisions-text gate refuse every file citing it (98 files cite `harness-primacy-claude-unchanged`) and switch off its `check:`. A third decision, `antigravity-card-scoped-harness`, expires "when harness-primacy-claude-unchanged is superseded", which the one-sided record leaves undecidable.

The session banner makes it worse: `.charter/hooks/session_start.py:76` lists `decs[:30]` with no "+N more" line. tele-claude has 54 active decisions, so the banner shows `harness-primacy-claude-unchanged` (position 17) and hides `pi-primary-interactive-coding` (33) and both worker-guard decisions (52, 53).

GSD Core enforces the same relation in both directions in its ADR index generator (`scripts/gen-adr-index.cjs:18`, "Supersession is symmetric", and `:83` `RELATION_ASYMMETRIC`), but has no partial relation; ported literally it would push the owner into a wrong retirement.

**Smallest version.**
1. A warning in `charter check --all`, like `check_vacuous_binds`: an active decision A names `supersedes: B` while B is still active. The message offers both fixes: `charter rule B superseded --by A`, or record the relation as a partial amendment.
2. An optional `amends:` field that the decisions-text gate treats as both decisions live, so the warning stops for a deliberate partial replacement.
3. `charter rule A active` prints the same reminder when A names an active B.
4. The banner ends its decision list with "+N more (`charter decisions index`)" instead of stopping silently at 30.

**Probe (fails today, passes after):** a fixture test in the package's suite with an active A naming an active B in `supersedes:` asserts one warning, and none once B has `superseded_by: A` or A says `amends: B`. On tele-claude: `python3 .charter/bin/charter check --all 2>&1 | grep -c supersedes` prints 0 today and 2 after.

## K3: size-exception budgets never tighten (medium, S)

**What happens today.** An exception's budget is the file's size on the day it was granted times 1.25 (the charter repository's `bin/charter_survey.py:246,259`, outside this repository; confirmed against tele-claude's 2026-09-27 config). After that it never moves. The size check warns once when a change crosses 80 % of the budget (`.charter/checks.py:311-315`), and `check_size_exceptions` checks only `because`, `expires`, a positive budget and expiry (`checks.py:171-206`). Nothing reports a file that shrank, an exception no longer needed, or a budget far above its file. Re-run 2026-12-15 in tele-claude:

```
$ python3 -c "import json;c=json.load(open('charter/config.json'));ex=c['size_exceptions'];s=0;n=0
for e in ex:
  cur=sum(1 for _ in open(e['path']));s+=e['lines']-cur;n+=cur<=800
print(len(ex),s,n)"
44 38897 3
```

44 exceptions carry 38,897 lines of slack. Three files are now under the 800-line default and need no exception (`dashboard/src/components/SessionTasketPopover.tsx` 692 lines against 2,008; `dashboard/src/components/files/FileBrowser.tsx` 749 against 1,275; `dashboard/src/api/client.ts` 770 against 1,068). `services/http_server.py` shrank to 33,933 against 43,991 and can regrow 10,000 lines without a block. In the other direction, 26 frozen files have already spent their quarter since the grant, by up to 216 lines (for example `services/terminal_relay.py` 4,108 at grant, 4,324 now). 42 of the 44 exceptions expire on 2026-12-26, so their renewal is the moment this report helps.

GSD Core's ratchet fails on a stale allowlist entry and on a ceiling more than a grace above the high-water mark (`scripts/lib/allowlist-ratchet.cjs:58-81,117-138` upstream). Charter cannot auto-tighten, because `charter/config.json` is the owner's; it can only report.

**Smallest version.** A pure `check_exception_slack(root, cfg)` in `checks.py`, reported once per run in `charter owner` (or `charter config`), never on every commit and never as a block:
1. "not needed": a live exception whose file is at or under the default limit;
2. "tighten to N": a budget above max(limit, ceil(current × 1.25)), with N printed so the owner can paste it at renewal.

**Probe (fails today, passes after):** a fixture test with a scratch config whose exception budget is 2,000 for a 700-line file asserts "not needed", and one at 3,000 for a 2,000-line file asserts "tighten to 2500". On tele-claude: `python3 .charter/bin/charter config 2>&1 | grep -q 'SessionTasketPopover.tsx.*not needed'` fails today and passes after.

## Not in this brief

The watch's other charter rows were not picked: K2 (enforce the 0.4.26 fail-first rule for decision checks at `charter rule … active`, and catch a `! grep` over a missing path), K4 (a first ring for `charter-pkg fleet --upgrade`), K18 (refuse a subagent's Edit and Write from the hook payload) and K21 (size estimates beside ledger cost). They stay in the report.
