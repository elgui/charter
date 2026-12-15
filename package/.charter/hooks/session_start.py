#!/usr/bin/env python3
"""SessionStart. Gives Claude the charter index, and the person a short summary (systemMessage): version, track, active unit with its
open criteria, active decisions, pending changes, ended sessions not yet folded into the ledger, recent gate activity (R5).
What waits on the owner and the fold backlog are in the summary too (0.4.18)."""
import json
import sys
sys.dont_write_bytecode = True
import datetime as dt

from _common import tree_for, read_session, write_session, head, lib, checks


def unfolded_sessions(root) -> int:
    """Ended sessions recorded in the git directory that `charter ledger fold` has not yet copied into charter/ledger.jsonl."""
    def ids(p):
        out = set()
        if p.exists():
            for line in p.read_text(errors="replace").splitlines():
                try:
                    out.add(json.loads(line).get("session"))
                except json.JSONDecodeError:
                    pass
        out.discard(None)
        return out
    return len(ids(lib.shared_state_dir(root) / "sessions.jsonl") - ids(root / lib.CHARTER_DIR / "ledger.jsonl"))


def main() -> int:
    data = lib.read_hook_input()
    try:
        root = tree_for(data)
        if not (root / lib.TOOL_DIR).is_dir():
            return 0
        cfg = lib.load_config(root)
        sid = data.get("session_id", "")
        cur = read_session(root, sid)   # the Stop gate compares HEAD against this to see a commit land
        cur["head"] = head(root)
        write_session(root, sid, cur)
        ver = (root / lib.CHARTER_DIR / "VERSION").read_text().strip() if (root / lib.CHARTER_DIR / "VERSION").exists() else "?"
        out = [f"charter {ver}, {lib.config_line(cfg)}. Rules: .claude/rules/charter.md. CLI: python3 .charter/bin/charter --help"]
        for m in cfg.get(lib.PROBLEMS, []):
            out.append(f"charter/config.json: {m}. Commits and CI are refused until the owner corrects it.")
        if lib.hooks_path(root) != lib.CHARTER_HOOKS_PATH and not lib.hook_wired_by(root):
            others = lib.other_hooks(root)
            if others:
                out.append(f"The charter git hook is not wired in this clone, which runs other git hooks ({', '.join(others[:4])}), "
                           "so commits are not gated until CI. `charter setup` would stop those hooks: add "
                           f"`python3 -B {lib.CHARTER_HOOK_COMMAND}` to their pre-commit (.charter/githooks/README.md), or tell the owner.")
            else:
                out.append("The charter git hook is not active in this clone, so commits are not gated until CI. "
                           "Run `python3 .charter/bin/charter setup` once (it sets core.hooksPath), or tell the owner.")
        if cfg.get("track") == "client" and not lib.as_list(cfg.get("owner")):
            out.append("charter/config.json names no owner, so CI cannot tell the owner's commits from anyone else's; "
                       "the owner sets `owner` to their git author name.")
        if lib.owner_session():
            out.append("Owner session (CHARTER_OWNER=1): owner-only files and fields may be edited.")
        units = lib.taskets(root)
        aid = lib.active_unit(root, sid)
        if aid and aid in units:
            u = units[aid]
            acc = lib.acceptance(u.get("_body", ""))
            boxes = checks.CHECKBOX_RE.findall(acc)
            open_n = sum(1 for b in boxes if b[0] == " ")
            per = ", ".join(lib.as_list(u.get("perimeter"))) or "(none declared)"
            log = lib.section(u.get("_body", ""), "Log").splitlines()
            last = log[-1].strip() if log else "(no log line yet)"
            out.append(f"Active unit {aid}: {u.get('title', '')} [status {u.get('status')}] scope {u.get('scope', '(none)')}; "
                       f"{open_n}/{len(boxes)} acceptance criteria open; perimeter {per}; last log: {last}")
            for g in checks.decision_gates(root, u):   # say at the start what done will ask for (0.4.23)
                out.append(f"Active unit {aid}: " + checks.gate_line(g))
        else:
            out.append("No active unit. Start one with `python3 .charter/bin/charter unit start <tasket-id>` (edits are otherwise unattributed).")
        decs = [(k, v) for k, v in lib.decisions(root).items() if str(v.get("status", "active")) == "active"]
        if decs:
            out.append("Active decisions (cite with charter:<id> in code that depends on them):")
            for k, v in decs[:30]:
                read = [str(r) for r in lib.as_list(v.get("read")) if str(r).strip()]
                out.append(f"  - {k}: {v.get('title', '')}" + (f" [check: {v.get('check')}]" if v.get('check') else "")
                           + (f" [read: {', '.join(read)}]" if read else ""))
            if len(decs) > 30:   # the list stopped at 30 without a word before 0.4.32 (GSD Core watch, K1)
                out.append(f"  +{len(decs) - 30} more: charter/decisions/INDEX.md lists every decision (`charter decisions index` rewrites it)")
            reads = [(k, str(r).strip()) for k, v in decs for r in lib.as_list(v.get("read")) if str(r).strip()]
            if reads:   # a decision names the doc that says how to follow it; every session is pointed at it (0.4.23)
                out.append("Read before working here (named by active decisions): "
                           + "; ".join(f"{r} ({k})" for k, r in reads[:10]) + (f"; +{len(reads) - 10} more" if len(reads) > 10 else ""))
        props = [(k, v) for k, v in lib.decisions(root).items() if str(v.get("status")) == "proposed"]
        if props:
            out.append("Proposed decisions waiting on the owner: " + ", ".join(k for k, _ in props))
        chg = [(k, v) for k, v in lib.change_requests(root).items() if str(v.get("status")) == "proposed"]
        if chg:
            out.append("Change requests waiting on the owner: " + ", ".join(k for k, _ in chg))
        backlog = unfolded_sessions(root)
        if backlog:
            out.append(f"{backlog} ended session(s) not yet in the ledger: python3 .charter/bin/charter ledger fold")
        logp = lib.shared_state_dir(root) / "log.jsonl"
        if logp.exists():
            since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat()
            counts = {}
            for line in logp.read_text().splitlines()[-2000:]:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("ts", "") >= since:
                    key = f"{r.get('gate')}/{r.get('decision')}"
                    counts[key] = counts.get(key, 0) + 1
            if counts:
                out.append("Gate activity, last 7 days: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        # plain stdout reaches Claude only; `systemMessage` is what the person sees in the transcript
        # (https://code.claude.com/docs/en/hooks, SessionStart decision control)
        seen = [out[0]] + [l if len(l) <= 160 else l[:157] + "..." for l in out[1:]
                           if l.startswith(("charter/config.json", "The charter git hook", "Owner session", "Active unit", "No active unit",
                                           "Proposed decisions waiting", "Change requests waiting", "Read before working here"))
                           or "not yet in the ledger" in l]
        print(json.dumps({"systemMessage": "\n".join(seen),
                          "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(out)}}))
        return 0
    except Exception as e:
        print(f"charter session_start error: {e!r}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
