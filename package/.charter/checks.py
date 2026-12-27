"""The gate logic. Pure functions over repository state; no hook I/O here.

Every check returns a list of Finding. `level` is "block" or "warn". Callers
(hooks, git hooks, CI) decide what a block means in their context. A check that
cannot run because of a broken artifact returns a Finding with gate="error" and
level="warn": gates fail open and the log shows it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import lib

# The default governance set; a project sets its own with `governance_files` in charter/config.json.
GOVERNANCE_FILES = ["CLAUDE.md", "AGENTS.md", "charter/scope.md"]
GOVERNANCE_GLOBS = [".claude/rules/*.md"]
DEFAULT_GOVERNANCE = GOVERNANCE_FILES + GOVERNANCE_GLOBS
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# An id ends in a letter or digit: `see charter:foo.` cites `foo`, not the unknown id `foo.`
# (3 of the decisions gate's first 7 blocks in tele-claude were that trailing period).
MARKER_RE = re.compile(r"charter:([a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)", re.I)
CHECKBOX_RE = re.compile(r"^\s*-\s*\[( |x|X)\]\s*(AC-\d+|[^\n]*)", re.M)
PROBE_RE = re.compile(r"^\s*-\s*\[[ xX]\]\s*(AC-\d+)?[^\n]*?probe:\s*`([^`\n]+)`", re.M)
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
FILELINE_RE = re.compile(r"(?<![\w/.~-])((?:~/|/)?(?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_.\-]+\.[A-Za-z0-9]+):(\d+)(?:-(\d+))?")
URL_RE = re.compile(r"https?://[^\s)>\]]+")
PATH_RE = re.compile(r"(?<![\w/:.~-])((?:~/|/)?(?:\.?[A-Za-z0-9_.\-]+/)+[A-Za-z0-9_.\-]*|[A-Za-z0-9_\-]+\.(?:md|py|json|jsonl|ya?ml|toml|txt|sh|ts|js|csv|html))(?![\w/])")
# a recorded run: a line (or list item) starting with `$ cmd`, or `$ cmd` in backticks anywhere
RUN_RE = re.compile(r"^\s*(?:[-*]\s+)?`?\$ \S[^\n]*|`\$ [^`\n]+`", re.M)
ISSUE_RE = re.compile(r"(?<![\w&/#])(?:[\w.-]+/[\w.-]+)?#\d+\b")
DONE_CLAIM_RE = re.compile(
    r"\b(done|complete[d]?|finished|implemented|fixed|resolved|shipped|all tests pass(?:ed|ing)?|ready to merge)\b"
    r"|✅|\[x\]", re.I)

# Files whose content decides what the gates enforce. Edit and Write on them are owner acts.
OWNER_ONLY_FILES = ["charter/scope.md", "charter/config.json", "charter/rails.md",
                    ".claude/settings.json", ".claude/settings.local.json", ".github/workflows/charter.yml"]
OWNER_ONLY_GLOBS = [lib.TOOL_DIR + "/**"]
# Written only by the CLI; a hand edit in a session is refused, a commit of the CLI's output is not.
CLI_ONLY_FILES = ["charter/ledger.jsonl"]


@dataclass
class Finding:
    gate: str            # scope | size | done | decisions | perimeter | memory | anchors | error
    level: str           # block | warn
    message: str
    path: str = ""
    override: str = ""   # what a person or agent can do to legitimately pass
    exit: int | None = None   # a probe finding: the probe's exit code, for the gate log row (0.4.23)

    def line(self) -> str:
        p = f" [{self.path}]" if self.path else ""
        o = f" Override: {self.override}" if self.override else ""
        return f"charter/{self.gate} {self.level}{p}: {self.message}{o}"


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    def add(self, *f: Finding) -> None:
        self.findings.extend(f)

    @property
    def blocks(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "block"]

    @property
    def warns(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warn"]


# ---------------------------------------------------------------- scope (R6)

def check_scope(root: Path, cfg: dict, relpaths: list[str]) -> list[Finding]:
    """Paths under an out-of-scope glob need an approved change request that covers them."""
    if cfg.get("track") != "client":
        return []
    sc = lib.scope(root)
    out: list[Finding] = []
    if not sc["exists"]:
        return [Finding("scope", "warn", "charter/scope.md is missing on the client track",
                        override="write charter/scope.md from the signed devis (template in charter/templates/scope.md)")]
    approved = lib.approved_changes(root)
    for rp in relpaths:
        for xid, item in sc["out"].items():
            if item["paths"] and lib.matches_any(rp, item["paths"]):
                covered = [cid for cid, c in approved.items() if lib.matches_any(rp, lib.as_list(c.get("paths")))]
                if covered:
                    break
                out.append(Finding("scope", "block",
                                   f"{rp} is under out-of-scope item {xid} ({item['title']}) and no approved change request covers it",
                                   path=rp,
                                   override="write charter/changes/<slug>.md (template in charter/templates/change.md); the owner sets status: approved"))
                break
    return out


def check_unit_scope(root: Path, cfg: dict, unit: dict) -> list[Finding]:
    """A unit on the client track must cite an existing scope item or an approved change."""
    if cfg.get("track") != "client":
        return []
    sc = lib.scope(root)
    if not sc["exists"]:
        return []
    status = str(unit.get("status", ""))
    if status in lib.as_list(cfg.get("done_statuses")) or status in lib.TERMINAL_STATUSES:
        return []
    cited = lib.as_list(unit.get("scope"))
    if not cited:
        return [Finding("scope", "warn", f"unit {unit['_id']} cites no scope item (scope: S<n> or a change id)", path=unit["_path"],
                        override="add `scope: <id>` naming an item in charter/scope.md or an approved change request")]
    approved = lib.approved_changes(root)
    known = set(sc["in"]) | set(approved)
    bad = [c for c in cited if c not in known]
    if bad:
        return [Finding("scope", "block", f"unit {unit['_id']} cites unknown scope id(s): {', '.join(bad)}", path=unit["_path"],
                        override="cite an existing in-scope item or an approved change request")]
    out: list[Finding] = []
    cited_paths = [p for c in cited for p in (sc["in"][c]["paths"] if c in sc["in"] else lib.as_list(approved[c].get("paths")))]
    for g in lib.as_list(unit.get("perimeter")):
        probe = g.replace("**", "x").replace("*", "x")   # a representative path for the glob
        for xid, item in sc["out"].items():
            if item["paths"] and lib.matches_any(probe, item["paths"]) and not any(lib.matches_any(probe, lib.as_list(c.get("paths"))) for c in approved.values()):
                out.append(Finding("scope", "warn", f"unit {unit['_id']} perimeter entry {g} falls under out-of-scope item {xid} ({item['title']})",
                                   path=unit["_path"], override="narrow `perimeter:`, or propose a change request for that path"))
        if cited_paths and not probe.startswith(lib.PERIMETER_EXEMPT) and not lib.matches_any(probe, cited_paths):
            out.append(Finding("scope", "warn", f"unit {unit['_id']} perimeter entry {g} is not covered by the paths of {', '.join(cited)}",
                               path=unit["_path"], override="cite the scope item that covers it, or narrow `perimeter:`"))
    return out


def check_scope_file(root: Path, cfg: dict) -> list[Finding]:
    """What in charter/scope.md makes the scope gate fail open."""
    if cfg.get("track") != "client":
        return []
    sc = lib.scope(root)
    return [Finding("scope", "warn", f"charter/scope.md: {p}", path="charter/scope.md",
                    override="fix charter/scope.md (template in charter/templates/scope.md)") for p in sc["problems"]] if sc["exists"] else []


# ---------------------------------------------------------------- size (R3)

def is_governance(cfg: dict, rp: str) -> bool:
    """Governance files carry the governance line limit and the byte budget. Decisions and change
    requests always do; the rest of the set is `governance_files`, today's list by default."""
    if rp.startswith("charter/decisions/") or rp.startswith("charter/changes/"):
        return True
    gov = cfg.get("governance_files")
    return lib.matches_any(rp, lib.as_list(gov) if gov is not None else DEFAULT_GOVERNANCE)


def _today() -> str:
    import datetime as _dt
    return _dt.date.today().isoformat()


def size_exceptions(cfg: dict, today: str | None = None) -> tuple[dict, dict, list[Finding]]:
    """(live, expired, problems) from `size_exceptions` in charter/config.json. An exception names one
    path, a budget in `lines` and/or `bytes`, `because:` and a dated `expires:`; without either of the
    last two it is ignored. Expiry is exclusive, as for decisions: on its `expires:` date it has stopped."""
    today = today or _today()
    live: dict = {}
    expired: dict = {}
    problems: list[Finding] = []
    raw = cfg.get("size_exceptions") or []
    if not isinstance(raw, list):
        return live, expired, [Finding("size", "warn", "size_exceptions in charter/config.json is not a list; ignored", path="charter/config.json")]
    for i, e in enumerate(raw):
        where = f"size_exceptions[{i}]"
        if not isinstance(e, dict) or not isinstance(e.get("path"), str) or not e.get("path"):
            problems.append(Finding("size", "warn", f"{where} names no `path`; ignored", path="charter/config.json"))
            continue
        rp = e["path"]
        missing = [k for k in ("because", "expires") if not str(e.get(k, "") or "").strip()]
        budget_ok = all(isinstance(e.get(k), int) and not isinstance(e.get(k), bool) and e.get(k) > 0 for k in ("lines", "bytes") if k in e) and ("lines" in e or "bytes" in e)
        if missing or not budget_ok:
            why = (f"no {' or '.join('`' + k + ':`' for k in missing)}" if missing else "") + \
                  ("" if budget_ok else ("; " if missing else "") + "no positive `lines` or `bytes` budget")
            problems.append(Finding("size", "warn", f"{where} ({rp}) has {why}; ignored, the default limit applies", path="charter/config.json",
                                    override="the owner adds `because:` (the case) and a dated `expires:` to the exception"))
            continue
        exp = str(e["expires"]).strip()
        if not DATE_RE.fullmatch(exp):
            problems.append(Finding("size", "warn", f"{where} ({rp}) expires on `{exp}`, not a date; ignored", path="charter/config.json"))
            continue
        if exp <= today:
            expired[rp] = exp
            problems.append(Finding("size", "warn", f"{where} ({rp}) expired on {exp}; the default limit applies again", path="charter/config.json",
                                    override="the owner renews it with a new `expires:`, or the file is split"))
            continue
        live[rp] = e
    return live, expired, problems


def check_size_exceptions(cfg: dict, today: str | None = None) -> list[Finding]:
    return size_exceptions(cfg, today)[2]


def exception_slack(root: Path, cfg: dict, today: str | None = None) -> list[dict]:
    """What the live `size_exceptions` no longer need, for the owner to paste at renewal (0.4.32, from the GSD Core
    watch, K3). An exception's budget is its file's size on the day it was granted times 1.25 and never moves after:
    in tele-claude, 44 exceptions carried 38,897 lines of slack and three files had shrunk under the default limit.
    charter/config.json is the owner's, so this reports and never rewrites:

    - `not_needed`: the file is at or under the limit that applies without the exception, or is gone;
    - `tighten`: the line budget is above max(limit, ceil(current x 1.25)), printed as `to`.
    Line budgets only; a binary file is skipped. Read by `charter config`, never at a commit and never a block."""
    out = []
    live, _, _ = size_exceptions(cfg, today)
    for rp, e in live.items():
        if "lines" not in e:
            continue
        budget = int(e["lines"])
        bare = size_budget_for(root, cfg, rp, today)
        row = {"path": rp, "lines": budget, "expires": e["expires"]}
        if bare is None:
            out.append({**row, "kind": "not_needed", "why": "the path is exempt from the size gate"})
            continue
        limits = cfg.get("limits") or {}
        default = int(limits.get("governance_lines", 400)) if is_governance(cfg, rp) else int(limits.get("file_lines", 800))
        try:
            text = (root / rp).read_text(encoding="utf-8", errors="replace")
        except OSError:
            out.append({**row, "kind": "not_needed", "current": None, "limit": default, "why": "the file is gone"})
            continue
        if lib.is_binary(text):
            continue
        cur = lib.line_count(text)
        if cur <= default:
            out.append({**row, "kind": "not_needed", "current": cur, "limit": default,
                        "why": f"the file is {cur} lines, within the {default}-line limit"})
            continue
        to = max(default, -(-cur * 5 // 4))
        if budget > to:
            out.append({**row, "kind": "tighten", "current": cur, "limit": default, "to": to})
    return out


def slack_line(s: dict) -> str:
    if s["kind"] == "not_needed":
        return f"size exception {s['path']}: not needed, {s['why']} (budget {s['lines']}, expires {s['expires']})"
    return (f"size exception {s['path']}: tighten to {s['to']} (budget {s['lines']}, file {s['current']} lines, "
            f"so {s['lines'] - s['to']} lines of slack; expires {s['expires']})")


@dataclass
class SizeBudget:
    lines: int
    bytes: int | None = None
    exception: dict | None = None
    expired_on: str = ""

    def label(self, unit: str) -> str:
        n = self.lines if unit == "line" else self.bytes
        if self.exception and (unit in ("line",) and "lines" in self.exception or unit == "byte" and "bytes" in self.exception):
            return f"the {n}-{unit} budget of its size exception (expires {self.exception['expires']})"
        tail = f" (its size exception expired on {self.expired_on})" if self.expired_on else ""
        return f"the {n}-{unit} limit{tail}"


# the installer's files outside .charter/ (OWNED in bin/charter-pkg; tests/test_chain_reliability.py keeps the two in
# step). Fixed paths, not the manifest: a manifest is a file a session can rewrite, and read from the tree it would not
# be the one a staged check judges; and not globs, which would exempt a project's own file named like one of these
# (cross-review, 2026-10-04)
PACKAGE_FILES = frozenset((
    ".claude/rules/charter.md", ".claude/skills/charter-unit/SKILL.md", ".claude/skills/charter-decision/SKILL.md",
    ".claude/skills/charter-progress/SKILL.md", ".claude/skills/charter-chain/SKILL.md", ".claude/commands/resume-chain.md",
    ".claude/agents/charter-reviewer.md",
    ".github/workflows/charter.yml", "charter/README.md", "charter/templates/scope.md", "charter/templates/decision.md",
    "charter/templates/change.md", "charter/templates/unit.md", "charter/templates/rails.md", "charter/templates/handoff.md",
    "charter/templates/owner.md"))


def size_budget_for(root: Path, cfg: dict, rp: str, today: str | None = None) -> SizeBudget | None:
    if lib.matches_any(rp, lib.as_list(cfg.get("exempt_from_size"))) or rp.startswith(lib.TOOL_DIR + "/") or rp in PACKAGE_FILES:
        # .charter/ and the installer's other files are the package's; the project cannot split them, an upgrade
        # replaces them (trial 2026-10-04: a 30-line limit refused the upgrade's own skill and handoff template)
        return None
    limits = cfg.get("limits") or {}
    if is_governance(cfg, rp):
        gb = limits.get("governance_bytes", 32768)
        b = SizeBudget(int(limits.get("governance_lines", 400)), int(gb) if gb else None)
    else:
        b = SizeBudget(int(limits.get("file_lines", 800)))
    live, expired, _ = size_exceptions(cfg, today)
    e = live.get(rp)
    if e:
        b.exception = e
        if "lines" in e:
            b.lines = int(e["lines"])
        if "bytes" in e:
            b.bytes = int(e["bytes"])
    elif rp in expired:
        b.expired_on = expired[rp]
    return b


def size_limit_for(root: Path, cfg: dict, rp: str) -> int | None:
    """The line limit for rp, an exception's budget included; None when rp is exempt."""
    b = size_budget_for(root, cfg, rp)
    return b.lines if b else None


def split_unit_for(root: Path, rp: str, cfg: dict | None = None) -> str | None:
    """Id of an open unit with kind: split that names rp in its perimeter. Only literal paths count:
    a glob would unfreeze every file under it."""
    closed = lib.as_list((cfg or {}).get("done_statuses") or ["done"]) + list(lib.TERMINAL_STATUSES)
    for uid, u in lib.taskets(root).items():
        if str(u.get("kind", "")) == "split" and str(u.get("status", "")) not in closed:
            if rp in [g for g in lib.as_list(u.get("perimeter")) if not any(c in g for c in "*?[")]:
                return uid
    return None


def check_size(root: Path, cfg: dict, rp: str, new_lines: int, old_lines: int,
               new_bytes: int | None = None, old_bytes: int = 0) -> list[Finding]:
    """A file over its line limit, or a governance file over its byte budget, is frozen for growth.
    A live named exception replaces the limit it names; an open split unit unfreezes the file.
    `limits.growth_slack_lines` (default 0) lets one change add that many lines to a non-governance
    file over its line limit, with a warning: in tele-claude, 66 files over 800 lines had no
    exception, so a one-line fix to any of them was refused (the size gate blocked 143 times in
    its first week there)."""
    b = size_budget_for(root, cfg, rp)
    if b is None:
        return []
    over = []
    if new_lines > b.lines and new_lines > old_lines:
        over.append(("line", new_lines, f"would grow to {new_lines} lines" if old_lines else f"is {new_lines} lines"))
    if b.bytes and new_bytes is not None and new_bytes > b.bytes and new_bytes > old_bytes:
        over.append(("byte", new_bytes, f"would grow to {new_bytes} bytes" if old_bytes else f"is {new_bytes} bytes"))
    if over:
        su = split_unit_for(root, rp, cfg)
        what = "; ".join(f"{v}, over {b.label(u)}" for u, n, v in over)
        if su:
            return [Finding("size", "warn", f"{rp} {what}; allowed because split unit {su} is open", path=rp)]
        slack = int((cfg.get("limits") or {}).get("growth_slack_lines", 0) or 0)
        if ([u for u, _, _ in over] == ["line"] and old_lines and new_lines - old_lines <= slack
                and not is_governance(cfg, rp)):
            return [Finding("size", "warn", f"{rp} {what}; allowed as {new_lines - old_lines} of the "
                                            f"{slack}-line growth slack. Plan a split", path=rp)]
        return [Finding("size", "block", f"{rp} {what}; the file is frozen for growth", path=rp,
                        override=f"move code out of it into a new file (shrinking is always allowed), or ask the owner to open a unit with `kind: split` and `perimeter: [{rp}]`, or to name it in `size_exceptions` with a budget, `because:` and `expires:`")]
    # Warn when a change CROSSES 80%, not on every change above it. An exception's budget is 1.25x
    # the file's size on the day it was granted, so 80% of it is that size: warning above 80% warned
    # on every line any exception file gained.
    if new_lines > int(b.lines * 0.8) >= old_lines:
        return [Finding("size", "warn", f"{rp} is at {new_lines} lines, {b.lines} is the limit; plan a split", path=rp)]
    if b.bytes and new_bytes is not None and new_bytes > int(b.bytes * 0.8) >= old_bytes:
        return [Finding("size", "warn", f"{rp} is at {new_bytes} bytes, {b.bytes} is the budget; plan a split", path=rp)]
    return []


# ---------------------------------------------------------------- done (R9)

def _resolves(root: Path, anchor_kind: str, value: str, extra: str = "", ref: str | None = None) -> bool:
    if anchor_kind == "sha":
        return lib.git(root, "cat-file", "-e", f"{value}^{{commit}}").returncode == 0
    if ref is not None and anchor_kind in ("fileline", "path") and not value.startswith(("/", "~/")):
        r = lib.git(root, "cat-file", "-t", f"{ref}:{value.rstrip('/')}")
        if r.returncode != 0:
            return False
        if anchor_kind == "path":
            return True
        if r.stdout.strip() != "blob":
            return False
        raw = blob(root, f"{ref}:{value}")
        lines = 0 if raw is None else raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))
        return raw is not None and 1 <= int(extra) <= max(1, lines)
    if anchor_kind == "fileline":
        p = _abs(root, value)
        if not _exists(p, file=True):
            return False
        n = int(extra)
        return 1 <= n <= max(1, lib.count_lines(p))
    if anchor_kind == "path":
        return _exists(_abs(root, value))
    if anchor_kind == "url":
        return True
    return False


DOC_DIR: Path | None = None   # set by the anchors command: paths may be relative to the document


def _exists(p: Path, file: bool = False) -> bool:
    """A path this user may not look at (under another user's home) does not resolve here; pathlib raises there."""
    try:
        return p.is_file() if file else p.exists()
    except OSError:
        return False


def _abs(root: Path, value: str) -> Path:
    """Repo-relative by default; `~/` and `/` paths resolve on this machine (a report written
    here is checked here; CI sees them as unresolved, which is the honest reading)."""
    if value.startswith("~/"):
        return Path(os.path.expanduser(value))
    if value.startswith("/"):
        return Path(value)
    if not _exists(root / value) and DOC_DIR is not None and _exists(DOC_DIR / value):
        return DOC_DIR / value
    return root / value


def classify_anchors(root: Path, text: str, ref: str | None = None) -> dict[str, list[str]]:
    """Anchors in a text by kind: sha, fileline, url, path and run resolve; bad do not."""
    k: dict[str, list[str]] = {"sha": [], "fileline": [], "url": [], "path": [], "run": [], "bad": []}
    for m in FILELINE_RE.finditer(text):
        (k["fileline"] if _resolves(root, "fileline", m.group(1), m.group(2), ref) else k["bad"]).append(f"{m.group(1)}:{m.group(2)}")
    # a hex run inside a path (a UUID directory, a hash-named file) is part of the path, not a commit
    for m in SHA_RE.finditer(re.sub(r"\S*/\S*", " ", text)):
        v = m.group(0)
        if re.fullmatch(r"\d+", v):
            # digits only: a number, unless git knows it as a commit (a short SHA is all digits ~4% of the time)
            if _resolves(root, "sha", v):
                k["sha"].append(v)
            continue
        (k["sha"] if _resolves(root, "sha", v) else k["bad"]).append(v)
    k["url"] = URL_RE.findall(text)
    stripped = URL_RE.sub(" ", FILELINE_RE.sub(" ", text))
    for m in PATH_RE.finditer(stripped):
        cand = m.group(1).rstrip("/.")
        if "*" in cand or not cand or cand.startswith("-"):
            continue
        if _resolves(root, "path", cand, ref=ref):
            k["path"].append(cand)
    k["run"] = [m.group(0).strip()[:60] for m in RUN_RE.finditer(text)]
    return k


def evidence_anchors(root: Path, text: str, ref: str | None = None) -> tuple[list[str], list[str]]:
    """(resolving, unresolved) anchors found in a text."""
    k = classify_anchors(root, text, ref)
    return k["fileline"] + k["sha"] + k["url"] + k["path"] + k["run"], k["bad"]


def check_unit_done(root: Path, cfg: dict, unit_text: str, path: str) -> list[Finding]:
    """Given the full text a tasket would have after an edit, refuse `done` without evidence."""
    fields, _, body = lib.split_frontmatter(unit_text)
    status = str(fields.get("status", ""))
    if status not in lib.as_list(cfg.get("done_statuses")):
        return []
    uid = str(fields.get("id") or Path(path).stem)
    # strict on purpose: a legacy tasket keeps its warning until it gains `## Acceptance`, even with `## Done When`
    if uid in lib.legacy_taskets(root) and not lib.section(body, "Acceptance"):
        return [Finding("done", "warn", f"legacy tasket {uid} set to {status} without acceptance criteria (listed in {lib.LEGACY_FILE})", path=path)]
    out: list[Finding] = []
    acc = lib.acceptance(body)
    boxes = CHECKBOX_RE.findall(acc)
    if not boxes:
        out.append(Finding("done", "block", "status is done but there is no `## Acceptance` checklist (`## Done When` counts too)", path=path,
                           override="add `## Acceptance` with `- [x] AC-n: ... — probe: <command>` lines, or keep the status open"))
    else:
        unchecked = [b for b in boxes if b[0] == " "]
        if unchecked:
            names = [b[1].strip()[:60] for b in unchecked]   # the AC id, else the line's text (0.4.15)
            named = ", ".join(names[:10]) + (f", +{len(names) - 10} more" if len(names) > 10 else "")
            out.append(Finding("done", "block", f"status is done but {len(unchecked)} acceptance box(es) are unchecked: {named}", path=path,
                               override="run each probe, check the box, and cite the run under `## Evidence`; or keep the status open"))
    k = classify_anchors(root, lib.section(body, "Evidence"))
    if not k["sha"] and not k["run"]:
        out.append(Finding("done", "block", "status is done but `## Evidence` names no commit that resolves and no `$ command` run; a path or a URL alone shows nothing ran", path=path,
                           override="add the commit SHA(s) and each probe as a `$ command` line with its result (`charter probe <unit>` prints them)"))
    if k["bad"]:
        out.append(Finding("done", "block", f"evidence anchors do not resolve: {', '.join(k['bad'][:5])}", path=path,
                           override="fix the anchors so they point at commits and lines that exist; a commit a squash or rebase merge "
                                    "removed resolves in CI once the pull-request heads are fetched (.github/workflows/charter.yml)"))
    if (cfg.get("review") or {}).get("required") and not review_lines(root, lib.section(body, "Evidence")):
        out.append(Finding("done", "block", "status is done but `## Evidence` has no `review:` line; this project requires an independent review before done", path=path,
                           override="add `- review: <reviewer and model> — <verdict> — <anchor>` naming where the verdict is (a PR comment URL, a commit, a `$ command` run)"))
    out.extend(check_decision_gates(root, fields, body, uid, path))
    return out


def _gate_problem(d: dict) -> str | None:
    """What makes an active decision's evidence gate unusable, in words; None when it is whole."""
    gp = [str(g) for g in lib.as_list(d.get("gate_paths")) if str(g).strip()]
    ev = str(d.get("gate_evidence") or "").strip()
    if gp and not ev:
        return "has `gate_paths:` but no `gate_evidence:`"
    if ev and not gp:
        return "has `gate_evidence:` but no `gate_paths:`, so it gates nothing"
    if ev:
        try:
            re.compile(ev)
        except (re.error, OverflowError, RecursionError, ValueError) as e:   # x{4294967295} raises OverflowError
            return f"has a `gate_evidence:` that is not a valid regular expression ({e})"
    return None


def decision_gates(root: Path, fields: dict) -> list[dict]:
    """The active decisions whose `gate_paths:` the unit's `perimeter:` touches (0.4.23).
    Each: {id, paths (the perimeter entries hit), evidence (the regex), read, waived, problem}.
    `problem` is set when the gate cannot be judged (no or an invalid `gate_evidence:`): the done gate
    then refuses, since a gate the owner meant to set fails closed rather than open."""
    per = lib.as_list(fields.get("perimeter"))
    if not per:
        return []
    waived = set(str(w) for w in lib.as_list(fields.get("waives")))
    out = []
    for did, d in lib.decisions(root).items():
        if str(d.get("status", "active")) != "active":
            continue
        gp = [str(g) for g in lib.as_list(d.get("gate_paths")) if str(g).strip()]
        if not gp:
            continue
        hit = [str(p) for p in per if any(lib.globs_overlap(str(p), g) for g in gp)]
        if hit:
            out.append({"id": did, "paths": hit, "evidence": str(d.get("gate_evidence") or "").strip(),
                        "read": [str(r) for r in lib.as_list(d.get("read")) if str(r).strip()],
                        "waived": did in waived, "problem": _gate_problem(d)})
    return out


def gate_line(g: dict) -> str:
    """One gate in words, for `charter unit start` and the session banner."""
    what = ("waived by this unit (a warning at done)" if g["waived"] else
            f"done is refused: the decision {g['problem']}" if g["problem"] else
            f"done needs `## Evidence` matching `{g['evidence']}`")
    read = f"; read {', '.join(g['read'])}" if g["read"] else ""
    return f"perimeter {', '.join(g['paths'][:3])} is gated by decision `{g['id']}`: {what}{read}"


def check_decision_gates(root: Path, fields: dict, body: str, uid: str, path: str) -> list[Finding]:
    """At done: a unit whose perimeter touches an active decision's `gate_paths:` needs `## Evidence`
    matching its `gate_evidence:`, or `waives:` naming the decision, which is a warning (0.4.23)."""
    out: list[Finding] = []
    evidence = lib.section(body, "Evidence")
    for g in decision_gates(root, fields):
        where = ", ".join(g["paths"][:3])
        if g["waived"]:
            out.append(Finding("done", "warn", f"unit {uid} waives decision `{g['id']}`'s evidence gate (perimeter {where})", path=path))
            continue
        how = f"follow {', '.join(g['read'])}" if g["read"] else f"see the decision `{g['id']}`"
        if g["problem"]:
            out.append(Finding("done", "block", f"perimeter {where} is gated by decision `{g['id']}`, which {g['problem']}", path=path,
                               override=f"the owner completes the decision's gate fields; or add `waives: [{g['id']}]` and say why in `## Log` (a warning)"))
        elif not re.search(g["evidence"], evidence):
            out.append(Finding("done", "block", f"perimeter {where} is gated by decision `{g['id']}`: `## Evidence` must match `{g['evidence']}`", path=path,
                               override=f"{how}, run it and cite the run under `## Evidence`; or add `waives: [{g['id']}]` and say why in `## Log` (a warning)"))
    return out


def check_decision_reads(root: Path, decs: dict[str, dict], paths: list[str] | None = None) -> list[Finding]:
    """An active decision's `read:` names docs every session is pointed at, and each must exist; its gate
    fields must make a whole gate (0.4.23). At commit (`paths` given) a problem blocks only when the
    commit touches the decision or the missing doc, and warns otherwise, so one decision's stale pointer
    does not stop unrelated commits; `charter check --all` and CI refuse it."""
    out: list[Finding] = []
    # Include removals even when a caller supplied only a subset of staged paths.
    gone = set(lib.git(root, "diff", "--cached", "--name-only", "--diff-filter=D").stdout.split()) if paths is not None else set()
    for did, d in decs.items():
        if str(d.get("status", "active")) != "active":
            continue
        dp = d.get("_path")
        for r in lib.as_list(d.get("read")):
            r = str(r).strip()
            # at commit the index is what lands, not the working tree; a directory is not a doc to read
            if not r or (blob(root, ":" + r) is not None if paths is not None else (root / r).is_file()):
                continue
            mine = paths is None or dp in paths or r in paths or r in gone
            out.append(Finding("decisions", "block" if mine else "warn", f"decision `{did}` points sessions at {r}, which does not exist", path=dp,
                               override=f"restore {r}, or change `read:` in {dp} (on an active decision, a superseding decision)"))
        problem = _gate_problem(d)
        if problem:
            mine = paths is None or dp in paths
            out.append(Finding("decisions", "block" if mine else "warn", f"decision `{did}` {problem}", path=dp,
                               override="the owner sets both `gate_paths:` and `gate_evidence:` (a Python regular expression), or neither"))
    return out


REVIEW_RE = re.compile(r"^\s*-?\s*review:\s*(\S.*)$", re.M | re.I)


def review_lines(root: Path, evidence: str) -> list[str]:
    """`review:` lines in `## Evidence` that carry an anchor which resolves."""
    return [m.group(1) for m in REVIEW_RE.finditer(evidence) if evidence_anchors(root, m.group(1))[0]]


def acceptance_items(body: str) -> list[str]:
    """Acceptance lines with the tick normalised, so ticking a box is not a change."""
    return [re.sub(r"\[[xX]\]", "[ ]", l.strip()) for l in lib.acceptance(body).split("\n") if CHECKBOX_RE.match(l)]


def _box_key(after_box: str) -> str:
    """The key `acceptance_boxes` gives a checkbox line: its AC id, else its text before the first ` — ` segment."""
    ac = re.match(r"(AC-\d+)\b", after_box)
    return ac.group(1) if ac else re.split(r"\s[—–]\s", after_box)[0].strip().lower()


def _names_key(line: str, key: str) -> bool:
    """A Log line names a criterion: its AC id as a whole word (AC-2 is not AC-20), or the text a line without an id is known by."""
    return bool(re.search(r"\b" + re.escape(key) + r"\b", line)) if re.fullmatch(r"AC-\d+", key) else key in line.lower()


# a date, or an ISO timestamp (`2026-11-09T12:00:00Z`, what `charter accept` writes): `T` is a word character, so
# `\b` alone refused the second (0.4.27, #52)
DATED_LOG_RE = re.compile(r"^\s*-\s*\d{4}-\d{2}-\d{2}(?:\b|T\d)")
WORDS_RECEIPT_RE = re.compile(r"owner accepted (AC-\d+)\b.*\[words sha256:([0-9a-f]{16})\]\s*$", re.M)


def words_hash(line: str) -> str:
    """The digest of an acceptance line's words as the owner accepted them, the box read as open: `charter accept`
    writes it into its receipt, so that a later reword of an accepted line shows (0.4.26)."""
    return hashlib.sha256(re.sub(r"\[[xX]\]", "[ ]", line.rstrip(), count=1).encode()).hexdigest()[:16]


def _lines_by_key(body: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for l in lib.acceptance(body).split("\n"):
        m = BOX_LINE_RE.match(l.rstrip("\n"))
        if m:
            out.setdefault(_box_key(m.group(2)), []).append(l.rstrip())
    return out


def _accepted_rewords(ob: str, nb: str) -> list[tuple[str, str]]:
    """(criterion, digest) for each line the owner accepted whose words this change alters: the receipt's digest
    matched the line before and does not after."""
    o, n = _lines_by_key(ob), _lines_by_key(nb)
    out = []
    for ac, h in dict.fromkeys(WORDS_RECEIPT_RE.findall(lib.section(nb, "Log"))):
        if any(words_hash(l) == h for l in o.get(ac, [])) and not any(words_hash(l) == h for l in n.get(ac, [])):
            out.append((ac, h))
    return out


def unit_history(root: Path, rp: str, limit: int = 200, ref: str = "HEAD") -> list[str]:
    """The texts of a unit committed up to `ref`, newest first, across renames, at most `limit`: one `git log` and one
    `git cat-file --batch`. A commit that deleted the file gives nothing. A copy is where the unit begins: `--follow`
    also follows copies, and a unit written by copying another is not that unit (0.4.27)."""
    r = lib.git(root, "-c", "core.quotePath=false", "log", "--follow", f"-n{limit}", "--format=%x01%H", "--name-status", ref, "--", rp)
    specs = []
    for chunk in r.stdout.split("\x01")[1:]:
        lines = [l for l in chunk.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        parts = lines[-1].split("\t")
        if parts[0].startswith("D"):
            continue
        specs.append(f"{lines[0]}:{parts[-1]}")
        if parts[0].startswith("C"):
            break
    return _blobs(root, specs)


def _blobs(root: Path, specs: list[str]) -> list[str]:
    """The texts `<commit>:<path>` names, in order, from one `git cat-file --batch`; a spec that names no blob gives
    nothing."""
    if not specs:
        return []
    p = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=("\n".join(specs) + "\n").encode(), capture_output=True)
    out, pos, data = [], 0, p.stdout
    while pos < len(data):
        nl = data.find(b"\n", pos)
        if nl < 0:
            break
        head = data[pos:nl].split()
        pos = nl + 1
        if len(head) != 3 or head[1] != b"blob":
            continue
        size = int(head[2])
        out.append(data[pos:pos + size].decode("utf-8", errors="replace"))
        pos += size + 1
    return out


def unit_histories(root: Path, paths: list[str], limit: int = 200, ref: str = "HEAD") -> dict[str, list[str]]:
    """What `unit_history` gives, for many units at once: one `git log` over the units directory and one
    `git cat-file --batch`, where `unit_history` runs both per unit (0.4.27; `charter owner` on 84 units went from about
    27 s to under a second on tele-claude). Renames inside the directory are followed (`-M`); a unit moved in from
    outside it starts at that move, where `--follow` would go further back. A path outside the directory is read by
    `unit_history`."""
    want = set(paths)
    out = {p: unit_history(root, p, limit, ref) for p in want if not p.startswith(lib.TASKETS_DIR + "/")}
    inside = want - set(out)
    if not inside:
        return out
    r = lib.git(root, "-c", "core.quotePath=false", "log", "-M", "--full-history", "--format=%x01%H", "--name-status", ref, "--", lib.TASKETS_DIR)
    alias: dict[str, str] = {}                 # a path at an older commit -> the unit it became
    specs: dict[str, list[str]] = {p: [] for p in inside}
    for chunk in r.stdout.split("\x01")[1:]:
        lines = chunk.splitlines()
        sha = lines[0].strip()
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) < 2 or parts[0].startswith("D"):
                continue                       # a deletion gives nothing, as in `unit_history`
            unit = alias.get(parts[-1], parts[-1])
            if unit in specs and len(specs[unit]) < limit:
                specs[unit].append(f"{sha}:{parts[-1]}")
            if parts[0].startswith("R") and len(parts) == 3:
                alias[parts[1]] = unit         # older commits name the unit by its previous path
    flat = [s for p in sorted(inside) for s in specs[p]]
    texts = iter(_blobs(root, flat))
    for p in sorted(inside):
        out[p] = [next(texts, "") for _ in specs[p]]
    return out


def _status(text: str) -> str:
    return str(lib.split_frontmatter(text)[0].get("status", ""))


def left_planning(root: Path, rp: str, ref: str = "HEAD") -> bool:
    """Whether the unit was ever committed in a status past planning, up to `ref` (0.4.26)."""
    return any(_status(t) not in lib.PLANNING_STATUSES for t in unit_history(root, rp, ref=ref))


def _baseline(history: list[str]) -> str | None:
    last = None
    for t in reversed(history):
        if _status(t) in lib.PLANNING_STATUSES:
            last = t
        else:
            return last or t
    return None


def planning_baseline(root: Path, rp: str) -> str | None:
    """The unit as work started against it: its last committed text in a planning status before it first left
    planning, or its first text when it was committed already started. None while it has never left planning."""
    return _baseline(unit_history(root, rp))


def _words_of(base: str | None) -> dict[str, str]:
    if base is None:
        return {}
    out = {}
    for k, ls in _lines_by_key(lib.split_frontmatter(base)[2]).items():
        if len(ls) == 1:
            out[k] = BOX_LINE_RE.match(ls[0]).group(2).rstrip()
    return out


def words_when_started(root: Path, rp: str) -> dict[str, str]:
    """Key -> the line after its box, as it stood when work started, for each key that had one line then."""
    return _words_of(planning_baseline(root, rp))


def words_when_started_many(root: Path, paths: list[str]) -> dict[str, dict[str, str]]:
    """`words_when_started` for each path, read from one history pass (`unit_histories`, 0.4.27)."""
    return {p: _words_of(_baseline(h)) for p, h in unit_histories(root, paths).items()}


def previous_words(started: dict[str, str], line: str) -> str | None:
    """The words a criterion had when work started, when its line now reads otherwise (the box aside)."""
    m = BOX_LINE_RE.match(line.rstrip("\n"))
    if not m:
        return None
    was = started.get(_box_key(m.group(2)))
    return was if was is not None and was != m.group(2).rstrip() else None


def check_acceptance_change(old_text: str, new_text: str, path: str, root: Path | None = None,
                            history_path: str | None = None, ref: str = "HEAD") -> list[Finding]:
    """Once a unit leaves planning, removing or rewriting an acceptance line needs a dated `## Log` line naming it
    (its AC id, or the text a line without an id is known by). With `root`, a unit committed past planning up to `ref`
    (the commit the old text comes from) stays past it: moving it back to `next` does not lift the rule (0.4.26).
    Rewording a line the owner accepted is reported."""
    if not old_text:
        return []
    of, _, ob = lib.split_frontmatter(old_text)
    _, _, nb = lib.split_frontmatter(new_text)
    new_items = acceptance_items(nb)
    changed = [i for i in acceptance_items(ob) if i not in new_items]
    if not changed:
        return []
    out = [Finding("done", "warn", f"{ac}'s words differ from those the owner accepted (sha256:{h}); the owner has not seen the new ones",
                   path=path, override="restore the accepted words, or ask the owner to accept the line again")
           for ac, h in _accepted_rewords(ob, nb)]
    if str(of.get("status", "")) in lib.PLANNING_STATUSES and (root is None or not left_planning(root, history_path or path, ref)):
        return out
    old_log = [l for l in lib.section(ob, "Log").splitlines() if l.strip()]
    new_log = [l for l in lib.section(nb, "Log").splitlines() if l.strip()]
    override = "append a dated `## Log` line saying which criterion changed and why, in the same edit"
    if len(new_log) <= len(old_log):
        return out + [Finding("done", "block", f"acceptance changed after work started ({changed[0][:80]}) with no new `## Log` line", path=path,
                              override=override)]
    added = list(new_log)
    for l in old_log:
        if l in added:
            added.remove(l)
    dated = [l for l in added if DATED_LOG_RE.match(l)]
    unnamed = [k for k in dict.fromkeys(_box_key(BOX_LINE_RE.match(i).group(2)) for i in changed)
               if not any(_names_key(l, k) for l in dated)]
    if unnamed:
        out.append(Finding("done", "block", f"acceptance changed after work started ({changed[0][:80]}) with no new dated `## Log` line naming "
                           + ", ".join(unnamed[:5]), path=path, override=override))
    return out


def _quotes_open(cmd: str) -> bool:
    """An apostrophe in a `# don't` comment closes nothing. The shell starts a comment only at the start of a word,
    while shlex starts one at any `#`, so a `#` inside a word is neutralised first; inside quotes shlex ignores it."""
    try:
        shlex.split(re.sub(r"(?<=\S)#", "_", cmd), comments=True)
        return False
    except ValueError:
        return True


def _unpaired_run(text: str) -> bool:
    """Markdown closes a run of n backticks only with the next run of exactly n, so `` ` `` holds a literal
    backtick. A run left without its partner and glued to the text before it is the probe's real end; one standing
    alone in prose, as in "write `` to start", is a literal."""
    runs = list(re.finditer(r"`+", text))
    i = 0
    while i < len(runs):
        n = len(runs[i].group(0))
        close = next((k for k in range(i + 1, len(runs)) if len(runs[k].group(0)) == n), None)
        if close is None:
            start = runs[i].start()
            if start and not text[start - 1].isspace():
                return True
            i += 1
            continue
        i = close + 1
    return False


def check_probe_cut(text: str, path: str) -> list[Finding]:
    """`PROBE_RE` stops at the first closing backtick, so a probe holding one runs as a shorter command. A cut leaves
    another backtick later on the line, and one of three signs: text glued to the closing backtick, a command whose
    quotes do not close, or a run of backticks left unpaired, one of them the probe's real end. A probe followed by
    a whole code span, as in `cmd` (see `x`), leaves every run paired and is whole."""
    _, _, body = lib.split_frontmatter(text)
    acc = lib.acceptance(body)
    out = []
    for i, m in enumerate(PROBE_RE.finditer(acc)):
        rest, cmd = acc[m.end():].split("\n", 1)[0], m.group(2)
        glued = rest[:1] and not rest[:1].isspace() and rest[:1] not in ".,;:)!?"
        if "`" in rest and (glued or _unpaired_run(rest) or _quotes_open(cmd)):
            out.append(Finding("done", "warn", f"{m.group(1) or f'line {i + 1}'}: its probe is cut at a backtick and runs only `{cmd.strip()}`",
                               path=path, override="write the probe without backticks; use $(...) for a command substitution"))
    return out


def unit_probes(text: str) -> list[tuple[str, str]]:
    """(criterion id, command) for each `probe: `cmd`` in a unit's acceptance checklist."""
    return [(ac, cmd) for ac, cmd, _ in _probe_lines(text)]


def run_probes(root: Path, text: str, path: str, timeout: int) -> tuple[list[Finding], list[str]]:
    """Run a unit's probes from the repository root. Returns findings and evidence lines."""
    return run_probes_recorded(root, text, path, timeout)[:2]


# A probe record keeps the end of each stream, at most this many lines and bytes, cut at a line (0.4.15). pytest -q
# ends with one `FAILED <test> - <error>` line per failing test, then the count; 20 lines hold that for a dozen
# failures. 2 KiB per stream keeps one probe's record under 4 KiB, half of what a chain handoff may hold (8 KiB,
# `MAX_BYTES` in .charter/chain.py), so the briefing that carries it stays readable.
TAIL_LINES, TAIL_BYTES = 20, 2048


def _tail(text: str) -> tuple[str, int]:
    """(the end of a stream within TAIL_LINES and TAIL_BYTES, cut at a line; how many lines the stream had).
    Blank lines at either end do not count; a single line longer than the cap keeps its end."""
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    kept, size = [], 0
    for line in reversed(lines[-TAIL_LINES:]):
        b = len(line.encode("utf-8")) + (1 if kept else 0)
        if size + b > TAIL_BYTES:
            if not kept:
                kept.append(line.encode("utf-8")[-TAIL_BYTES:].decode("utf-8", "ignore"))
            break
        kept.append(line)
        size += b
    return "\n".join(reversed(kept)), len(lines)


def _stream(v) -> str:
    """A stream a timeout left behind: bytes on POSIX even when text was asked for."""
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else (v or "")


_RUNNERS = {"uv": "run", "poetry": "run", "pipenv": "run", "pdm": "run", "hatch": "run", "rye": "run"}


def _runs_pytest(cmd: str) -> bool:
    """Whether some simple command in `cmd` runs pytest: `pytest`/`py.test` (any path) in the command's own position,
    after `VAR=x`, `env`, `timeout N` or a runner's `run`, or a Python with `-m pytest`. A word `pytest` among a
    command's arguments (`./check.py --format pytest`) is not pytest running."""
    import shlex
    for seg in re.split(r"&&|\|\||[;|&()\n]", cmd):
        try:
            w = shlex.split(seg)
        except ValueError:
            w = seg.split()
        while w and (re.fullmatch(r"\w+=\S*", w[0]) or w[0] in ("env", "nice", "time", "command", "exec")):
            w = w[1:]
        if w and w[0] == "timeout":
            w = [x for x in w[1:] if not x.startswith("-")][1:]
        if len(w) > 1 and _RUNNERS.get(Path(w[0]).name) == w[1]:
            w = w[2:]
        if not w:
            continue
        exe = Path(w[0]).name
        if exe in ("pytest", "py.test"):
            return True
        if exe.startswith("python") and ("-mpytest" in w or any(a == "-m" and b == "pytest" for a, b in zip(w, w[1:]))):
            return True
    return False


def probe_outcome(cmd: str, code: int) -> str:
    """`passed`, `failed` or `not-run` (0.4.23). Exit 126 and 127 (not executable, not found) mean the shell could not
    start the command; pytest's 4 (usage error, such as a test file or `-k`/`::` selection that does not exist) and 5
    (nothing collected) mean no test ran, when the command runs pytest. A deterministic rule on the exit code and the
    command's words; none of these proves the probe fails without the change."""
    if code == 0:
        return "passed"
    if code in (126, 127) or (code in (4, 5) and _runs_pytest(cmd)):
        return "not-run"
    return "failed"


def _probe_runner(root: Path, cfg: dict) -> list[str]:
    runner = list((cfg.get("probes") or {}).get("runner") or [])
    if runner and "/" in runner[0] and not Path(runner[0]).is_absolute():
        runner[0] = str(root / runner[0])
    return runner


# A probe runs in a session of its own, so that a timeout kills all it started (#35, 0.4.24). A caller that kills
# charter's process group, as tele-claude's checker does at its total timeout and after each run, then no longer reached
# the probe (0.4.27; elgui/charter#53; tests/test_checker_core.py::test_total_timeout_kills_the_probes_too there). Two
# halves close that: charter kills the probe's group whenever the probe ends, so nothing it backgrounded outlives it; and
# a watcher, in a session of its own and not the probe's parent, is told the group and kills it if charter dies first.
# It learns of charter's death from its stdin closing without `done`, so a SIGKILL of charter is seen too. The group is
# killed by number after charter is gone, so a number reused in that instant is a theoretical risk, as for any pgid.
PROBE_WATCHER = r"""
import os, signal, sys
line = sys.stdin.readline().strip()
rest = sys.stdin.read()
if line.isdigit() and not rest.startswith("done"):
    try:
        os.killpg(int(line), signal.SIGKILL)
    except OSError:
        pass
"""


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _watcher() -> subprocess.Popen | None:
    """The probe's watcher, started before the probe; None when it cannot start (the probe then runs unwatched)."""
    try:
        return subprocess.Popen([sys.executable, "-I", "-S", "-c", PROBE_WATCHER], stdin=subprocess.PIPE, text=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None


def _tell_watcher(watcher: subprocess.Popen | None, text: str, close: bool = False) -> None:
    if watcher is None:
        return
    try:
        watcher.stdin.write(text)
        watcher.stdin.flush()
        if close:
            watcher.stdin.close()
    except (OSError, ValueError):
        pass
    if close:
        try:
            watcher.wait(timeout=1)
        except subprocess.TimeoutExpired:
            watcher.kill()
            watcher.wait()


def _run_probe(root: Path, cmd: str, timeout: int, env: dict | None = None,
               runner: list[str] | None = None) -> subprocess.CompletedProcess:
    """A probe owns a process group: killed and reaped when it ends, on a timeout or on an interruption, with a bounded
    final drain, and killed by its watcher if charter ends first (0.4.27)."""
    if runner is None:
        cfg = lib.load_config(root)
        if cfg.get(lib.PROBLEMS):
            return subprocess.CompletedProcess(cmd, 127, "", "probe refused: correct charter/config.json first")
        runner = _probe_runner(root, cfg)
    command = [*runner, "/bin/sh", "-c", cmd] if runner else cmd
    watcher = _watcher()
    try:
        try:
            proc = subprocess.Popen(command, shell=not runner, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", errors="replace", env=env, start_new_session=True)
        except OSError as e:
            return subprocess.CompletedProcess(cmd, 127, "", f"probe runner could not start: {e}")
        _tell_watcher(watcher, f"{proc.pid}\n")
        with proc:
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_group(proc.pid)
                try:
                    out, err = proc.communicate(timeout=0.2)
                except subprocess.TimeoutExpired as e:
                    # A descendant may have left the group while keeping a pipe open.
                    out, err = _stream(e.output), _stream(e.stderr)
                    proc.stdout.close()
                    proc.stderr.close()
                    proc.wait()
                raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)
            except BaseException:
                _kill_group(proc.pid)
                proc.wait()
                raise
            _kill_group(proc.pid)          # what the probe left running in its group ends with it (0.4.27)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    finally:
        _tell_watcher(watcher, "done\n", close=True)


def probe_record(root: Path, ac: str, cmd: str, timeout: int) -> tuple[dict, str]:
    """Run one probe. (its record, the one-line tail the text line has always shown: the last line of stdout and
    stderr together, cut to 100 characters)."""
    t0 = time.monotonic()
    try:
        r = _run_probe(root, cmd, timeout)
        out, err, code = lib.redact_credentials(r.stdout), lib.redact_credentials(r.stderr), r.returncode
        outcome = probe_outcome(cmd, code)
        line = ((out + err).strip().splitlines() or [""])[-1][:100]
    except subprocess.TimeoutExpired as e:
        out, err, code, outcome = lib.redact_credentials(_stream(e.stdout)), lib.redact_credentials(_stream(e.stderr)), None, "timeout"
        line = f"timed out after {timeout} s"
    (out_tail, out_n), (err_tail, err_n) = _tail(out), _tail(err)
    return {"ac": ac, "command": lib.redact_credentials(cmd), "outcome": outcome, "exit": code, "duration_s": round(time.monotonic() - t0, 2),
            "stdout_tail": out_tail, "stderr_tail": err_tail, "stdout_lines": out_n, "stderr_lines": err_n}, line


def run_probes_recorded(root: Path, text: str, path: str, timeout: int) -> tuple[list[Finding], list[str], list[dict]]:
    """`run_probes` with each probe's record (0.4.15). The evidence lines are the ones 0.4.14 printed, byte for byte:
    tele-claude's checker parses them (`_PROBE_LINE`, services/checker/core.py:98 in tele-claude)."""
    out, lines, records = [], [], []
    probes = unit_probes(text)
    if not probes:
        out.append(Finding("probe", "block", f"{path} has no `probe:` command in `## Acceptance`, so nothing can be re-run", path=path,
                           override="name a command for each criterion: `- [ ] AC-1: ... — probe: `<command>``"))
    for ac, cmd in probes:
        rec, tail = probe_record(root, ac, cmd, timeout)
        records.append(rec)
        cmd = rec["command"]
        code = rec["exit"]
        lines.append(f"- `$ {cmd}` → " + (f"exit {code}" if code is not None else tail) + (f" ({tail})" if tail and code else ""))
        if code != 0:
            what = "could not run" if rec["outcome"] == "not-run" else "failed"
            out.append(Finding("probe", "block", f"{ac} probe {what}: `{cmd}` " + (f"exited {code}: {tail}" if code is not None else tail), path=path,
                               override="make the probe pass, or reopen the unit", exit=code))
    return out, lines, records


def failure_lines(records: list[dict]) -> list[str]:
    """Each failed probe with its stdout and stderr tails, for a person or the next session. Every tail line starts
    with `| ` after its indent, so no line of a probe's output reads as a probe line once stripped."""
    out = []
    for r in records:
        if r["outcome"] == "passed":
            continue
        how = "timed out" if r["outcome"] == "timeout" else f"exited {r['exit']}"
        what = "could not run" if r["outcome"] == "not-run" else "failed"
        out.append(f"{r['ac']} {what}: `{r['command']}` {how} after {r['duration_s']} s")
        for stream in ("stdout", "stderr"):
            tail, n = r[f"{stream}_tail"], r[f"{stream}_lines"]
            if not n:
                out.append(f"  {stream}: empty")
                continue
            kept = tail.splitlines()
            out.append(f"  {stream}, last {len(kept)} of {n} line(s):")
            out += [f"  | {l}" for l in kept]
    return out


def changed_since_base(root: Path, unit: dict, path: str) -> dict | None:
    """The paths changed between the unit's base (`unit_base`, the one the probes run at) and the working tree,
    untracked files included, split by the unit's `perimeter:`; with no perimeter every path is inside. Paths the
    perimeter gate exempts are left out. None when the unit has no base. In a checkout other sessions commit to,
    their work since the base is in it too."""
    base = unit_base(root, path)
    if not base:
        return None
    tracked = lib.git(root, "-c", "core.quotePath=false", "diff", "--name-only", "-z", base).stdout.split("\0")
    untracked = lib.git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0")
    paths = sorted({p for p in tracked + untracked if p and not p.startswith(lib.PERIMETER_EXEMPT)})
    per = lib.as_list(unit.get("perimeter"))
    inside = [p for p in paths if not per or lib.matches_any(p, per)]
    return {"base": base, "inside": inside, "outside": [p for p in paths if p not in inside]}


def changed_lines(changed: dict | None) -> list[str]:
    if changed is None:
        return ["changed since the unit's base: unknown (the commit that added the unit has no parent)"]
    out = changed["outside"]
    return [f"changed since {changed['base'][:10]}, the unit's base: {len(changed['inside'])} path(s) inside the perimeter, {len(out)} outside"
            + (": " + ", ".join(out[:10]) + (f", +{len(out) - 10} more" if len(out) > 10 else "") if out else "")]


def unit_base(root: Path, path: str) -> str | None:
    """The repository before the unit existed: the parent of the commit that added its file, HEAD
    when the file is not committed yet, None when that commit has no parent."""
    r = lib.git(root, "log", "--follow", "--diff-filter=A", "--format=%H", "--", path)
    added = [l for l in r.stdout.split() if l.strip()]
    if not added:
        return lib.git(root, "rev-parse", "--verify", "--quiet", "HEAD").stdout.strip() or None
    p = lib.git(root, "rev-parse", "--verify", "--quiet", f"{added[-1]}^")
    return p.stdout.strip() or None


NOT_RUN_OVERRIDE = ("commit the test file or fix the command so that it runs at the base and fails there, or mark a criterion that guards "
                    "existing behaviour `(guard)`; the unit's new tests run against the old code only in a later release")


def run_probes_at_base(root: Path, cfg: dict, text: str, path: str, timeout: int) -> list[Finding]:
    """A probe that already passes before the unit's work does not test it (method.md § Real tests, point 2).
    Runs each probe in a detached worktree at `unit_base`; a criterion marked `(guard)` protects
    existing behaviour and is expected to pass there. Untracked dependencies (node_modules, a venv)
    are absent from the worktree, so a probe that fails there for that reason is not reported. A probe that could not
    run there (`probe_outcome` says `not-run`, or it timed out) is reported: it does not show a failure either (0.4.23)."""
    probes = [(ac, cmd) for ac, cmd, line in _probe_lines(text) if "(guard)" not in line]
    base = unit_base(root, path) if probes else None
    if not base:
        return []
    # a git hook runs with GIT_INDEX_FILE (and may run with GIT_DIR) pointing at the main checkout;
    # inherited, they make `worktree add` and the probes in the worktree act on the wrong index
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCAL_ENV}
    tmp = Path(tempfile.mkdtemp(prefix="charter-base-"))
    wt = tmp / "base"
    try:
        r = subprocess.run(["git", "-C", str(root), "worktree", "add", "--detach", "--quiet", str(wt), base],
                           capture_output=True, encoding="utf-8", errors="replace", env=env)
        if r.returncode != 0:
            return [Finding("error", "warn", f"could not check out {base[:10]} to run {path}'s probes before the change: {r.stderr.strip()[:100]}", path=path)]
        level = "block" if (cfg.get("probes") or {}).get("base_must_fail") else "warn"
        out = []
        for ac, cmd in probes:
            try:
                code = _run_probe(wt, cmd, timeout, env, runner=_probe_runner(root, cfg)).returncode
            except subprocess.TimeoutExpired:
                cmd = lib.redact_credentials(cmd)
                out.append(Finding("probe", level, f"{ac} probe could not run at {base[:10]}: timed out after {timeout} s, so `{cmd}` does not show it fails without the change", path=path,
                                   override=NOT_RUN_OVERRIDE))
                continue
            cmd = lib.redact_credentials(cmd)
            if probe_outcome(cmd, code) == "not-run":
                out.append(Finding("probe", level, f"{ac} probe could not run at {base[:10]}: exit {code} (not-run), so `{cmd}` does not show it fails without the change", path=path,
                                   override=NOT_RUN_OVERRIDE, exit=code))
            elif code == 0:
                out.append(Finding("probe", level, f"{ac} probe already passes at {base[:10]}, before the unit's work: `{cmd}` does not test the change", path=path,
                                   override="make the probe exercise the new behaviour, or mark a criterion that guards existing behaviour `(guard)`"))
        return out
    finally:
        subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(wt)], capture_output=True, env=env)
        shutil.rmtree(tmp, ignore_errors=True)


_GIT_LOCAL_ENV = ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_PREFIX", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")


def _probe_lines(text: str) -> list[tuple[str, str, str]]:
    """(criterion id, command, whole line) for each probe, so a line's markers can be read."""
    _, _, body = lib.split_frontmatter(text)
    return [(m.group(1) or f"line {i + 1}", m.group(2).strip(), m.group(0)) for i, m in enumerate(PROBE_RE.finditer(lib.acceptance(body)))]


# ---------------------------------------------------------------- decisions (R1)

def decision_index(root: Path) -> dict[str, dict]:
    return lib.decisions(root)


def check_decisions_text(root: Path, decs: dict[str, dict], rp: str, text: str) -> list[Finding]:
    """Markers in `text` must reference active decisions; bound files must carry a marker."""
    out: list[Finding] = []
    cited = set(m.group(1) for m in MARKER_RE.finditer(text))
    for did in cited:
        d = decs.get(did)
        if d is None:
            out.append(Finding("decisions", "block", f"{rp} cites decision `{did}` which does not exist", path=rp,
                               override=f"create charter/decisions/{did}.md or fix the marker"))
        elif str(d.get("status")) in ("superseded", "retired"):
            succ = d.get("superseded_by") or "(none named)"
            out.append(Finding("decisions", "block", f"{rp} cites decision `{did}` which is {d.get('status')}; successor: {succ}", path=rp,
                               override=f"cite {succ} instead, or reopen the decision by a new record"))
    for did, d in decs.items():
        if str(d.get("status", "active")) != "active":
            continue
        binds = lib.as_list(d.get("binds"))
        if binds and lib.matches_any(rp, binds) and did not in cited:
            out.append(Finding("decisions", "warn", f"{rp} is bound by decision `{did}` ({d.get('title', '')}) but carries no `charter:{did}` marker", path=rp,
                               override=f"add a comment containing `charter:{did}` near the code that depends on it"))
    return out


def check_unit_id_stem(unit: dict) -> list[Finding]:
    """Warn when an open unit's `id:` is not its file stem. Charter finds either form, but tele-claude's
    supervised runs read `.taskets/<id>.md` only, so a launch is refused. A unit with no `id:` uses its stem."""
    path = str(unit.get("_path", ""))
    stem = Path(path).stem
    uid = str(unit.get("id") or "")
    if not path or not uid or uid == stem:
        return []
    return [Finding("units", "warn", f"unit file {path} has id `{uid}`, not its file stem `{stem}`; tele-claude's supervised runs read "
                                     f".taskets/<id>.md, so a run that names this unit is refused", path=path,
                    override=f"rename the file to {uid}.md (git mv); keep the id, which an active session, a chain "
                             f"or a group may already name")]


def check_unit_decisions(root: Path, decs: dict[str, dict], unit: dict) -> list[Finding]:
    """A unit's `decisions:` key names what it relies on; say when one is gone, no longer active, or, once the
    unit is past planning, not yet ruled. Naming a decision holds nothing: a checkpoint holds."""
    out = []
    for did in lib.as_list(unit.get("decisions")):
        d = decs.get(did)
        if d is None:
            out.append(Finding("decisions", "warn", f"unit {unit['_id']} relies on decision {did}, which does not exist", path=unit["_path"]))
        elif str(d.get("status", "active")) == "proposed" and str(unit.get("status", "")) not in (
                *lib.PLANNING_STATUSES, *lib.TERMINAL_STATUSES, *lib.as_list(lib.load_config(root).get("done_statuses"))):
            out.append(Finding("decisions", "warn", f"unit {unit['_id']} relies on decision {did}, which is still proposed: nothing holds the unit until the owner rules",
                               path=unit["_path"], override="wait for the ruling, or hold the unit on a checkpoint whose owner line tests it"))
        elif str(d.get("status", "active")) in ("superseded", "retired"):
            out.append(Finding("decisions", "warn", f"unit {unit['_id']} relies on decision {did}, which is {d.get('status')}; successor: {d.get('superseded_by') or '(none named)'}",
                               path=unit["_path"], override="re-read the unit against the successor and update `decisions:`"))
    return out


def duplicate_ids(root: Path) -> list[Finding]:
    """Two files claiming one decision or change id: the later file would silently replace the earlier."""
    out = []
    for kind, sub in (("decision", "decisions"), ("change request", "changes")):
        seen: dict[str, str] = {}
        d = lib.artifact_root(root) / lib.CHARTER_DIR / sub
        for p in sorted(d.glob("*.md")) if d.is_dir() else []:
            if p.name.lower() in ("readme.md", "index.md"):
                continue
            fields, _ = lib.read_md(p)
            i = str(fields.get("id") or p.stem)
            relp = f"{lib.CHARTER_DIR}/{sub}/{p.name}"
            if i in seen:
                out.append(Finding("decisions" if sub == "decisions" else "changes", "block",
                                   f"{kind} id `{i}` is claimed by both {seen[i]} and {relp}", path=relp,
                                   override="give the new file its own id; to replace a decision, supersede it"))
            else:
                seen[i] = relp
    return out


def id_collision(root: Path, rp: str, new_text: str) -> list[Finding]:
    """A decision or change file whose id another file already holds."""
    sub = "decisions" if rp.startswith(lib.CHARTER_DIR + "/decisions/") else "changes"
    new_id = str(lib.split_frontmatter(new_text)[0].get("id") or Path(rp).stem)
    held = (lib.decisions(root) if sub == "decisions" else lib.change_requests(root)).get(new_id)
    if held is not None and held["_path"] != rp:
        return [Finding("decisions" if sub == "decisions" else "changes", "block", f"id `{new_id}` is already held by {held['_path']}",
                        path=rp, override="give this file its own id; to replace a decision, supersede it")]
    return []


def check_vacuous_binds(decs: dict[str, dict], tracked: list[str]) -> list[Finding]:
    """An active decision whose `binds:` matches no tracked file guards nothing: no marker is asked for, its `check:`
    never runs at a commit, and a check over the missing files may pass on them (0.4.26, from a tele-claude decision
    whose four bound files were never built). A warning in `charter check --all`, not at each commit."""
    out = []
    for did, d in decs.items():
        binds = lib.as_list(d.get("binds"))
        if str(d.get("status", "active")) != "active" or not binds or any(lib.matches_any(p, binds) for p in tracked):
            continue
        out.append(Finding("decisions", "warn", f"decision `{did}` binds {', '.join(binds)}, which matches no file in the tree: "
                           "it guards nothing, and a `check:` over those paths can pass on files that are not there", path=d["_path"],
                           override="supersede it with `binds:` and `check:` that name the code as it is, written once that code exists"))
    return out


def one_sided_supersessions(decs: dict[str, dict], only: str | None = None) -> list[tuple[str, str]]:
    """(successor, predecessor) pairs where an active decision names in `supersedes:` a decision that is still active
    and that it does not list under `amends:`. `charter rule <old> superseded --by <new>` writes `superseded_by:` on the
    old one, and ruling the new one active writes nothing on the old, so the relation was recorded on one side only and
    nothing said so: in tele-claude two pairs of active decisions named each other one way (0.4.32, from the GSD Core
    watch, K1). `amends: <old>` records a partial amendment, which leaves both decisions active and cited."""
    out = []
    for did, d in decs.items():
        if only is not None and did != only:
            continue
        if only is None and str(d.get("status", "active")) != "active":
            continue
        amended = set(lib.as_list(d.get("amends")))
        for old in lib.as_list(d.get("supersedes")):
            o = decs.get(old)
            if (o is not None and old != did and old not in amended and str(o.get("status", "active")) == "active"
                    and did not in lib.as_list(o.get("superseded_by"))):
                out.append((did, old))
    return out


def supersession_message(new: str, old: str) -> tuple[str, str]:
    return (f"decision `{new}` supersedes `{old}`, which is still active: the relation is recorded on one side only, so "
            f"`{old}` is still cited, its `check:` still runs, and whatever waits on its supersession cannot tell",
            f"the owner runs `charter rule {old} superseded --by {new}`; or, when `{new}` replaces only part of `{old}`, "
            f"`{new}` records it as a partial amendment with `amends: {old}` (both stay active)")


def check_supersessions(decs: dict[str, dict]) -> list[Finding]:
    """A warning in `charter check --all` and CI for each `one_sided_supersessions` pair; not at a commit, where it
    would repeat at every one."""
    return [Finding("decisions", "warn", m, path=decs[new]["_path"], override=o)
            for new, old in one_sided_supersessions(decs) for m, o in [supersession_message(new, old)]]


STATED_MAX = 240   # characters of `unverified:` and `flips_if:`, as tele-claude's Owner Desk takes them


def stated_percent(value) -> int | None:
    """`confidence:` as a whole percent from 1 to 99, or None: nobody is certain, and a word is not a number."""
    text = str(value if value is not None else "").strip()
    return int(text) if re.fullmatch(r"[1-9][0-9]?", text) else None


def stated_text(value) -> str:
    """One line of printable text: an escape sequence in a proposal must not act on the owner's terminal."""
    return "".join(c for c in " ".join(str(value or "").split()) if c.isprintable())


def check_stated_confidence(records: dict[str, dict], rulings: tuple[str, ...]) -> list[Finding]:
    """A warning in `charter check --all` and CI when a proposed decision or change request states a confidence the
    owner's queue cannot show (0.4.33). An unstated confidence is not a finding."""
    out = []
    for rid, r in records.items():
        if str(r.get("status")) != "proposed":
            continue
        said = {k: stated_text(r.get(k)) for k in ("confidence", "unverified", "flips_if")}
        # judged on the values as written, as `owner.stated` reads them; `said` is what may be printed
        given, pick = str(r.get("confidence") or "").strip(), str(r.get("recommend") or "").strip().lower()
        why = None
        if given and stated_percent(given) is None:
            why = f"`confidence: {said['confidence'][:40]}` is not a whole percent from 1 to 99"
        elif given and pick not in rulings:
            why = f"`confidence:` says how sure `recommend:` is, and `recommend:` is not one of {', '.join(rulings)}"
        elif not given and (said["unverified"] or said["flips_if"]):
            why = "`unverified:` and `flips_if:` go with `confidence:`, and there is none"
        elif long := [k for k in ("unverified", "flips_if") if len(said[k]) > STATED_MAX]:
            why = f"`{long[0]}:` is over {STATED_MAX} characters and is cut in the owner's queue"
        if why:
            out.append(Finding("decisions", "warn", f"`{rid}`: {why}", path=r["_path"],
                               override="state it as `confidence: 75`, beside `recommend:`, or leave it empty"))
    return out


def run_decision_checks(root: Path, decs: dict[str, dict], only_bound_to: list[str] | None = None) -> list[Finding]:
    """Run each active decision's `check:` command. Non-zero exit = the decision is contradicted."""
    out: list[Finding] = []
    for did, d in decs.items():
        if str(d.get("status", "active")) != "active":
            continue
        cmd = d.get("check")
        if not cmd:
            continue
        if only_bound_to is not None:
            binds = lib.as_list(d.get("binds"))
            if not binds or not any(lib.matches_any(rp, binds) for rp in only_bound_to):
                continue
        try:
            r = subprocess.run(str(cmd), shell=True, cwd=str(root), capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        except subprocess.TimeoutExpired:
            out.append(Finding("decisions", "warn", f"decision `{did}` check timed out: {cmd}", path=d["_path"]))
            continue
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or [""]
            out.append(Finding("decisions", "block", f"decision `{did}` is contradicted: `{cmd}` exited {r.returncode} {tail[0][:120]}", path=d["_path"],
                               override=f"restore the invariant, or supersede the decision with a new record that names {did} in `supersedes:` and sets its status to superseded"))
    return out


# ---------------------------------------------------------------- perimeter (R4)

def check_perimeter(root: Path, cfg: dict, unit: dict | None, relpaths: list[str], at_commit: bool,
                    others: dict[str, str] | None = None) -> list[Finding]:
    """`others` maps a staged path to the session that edited it when the committing session did not
    (`edited_by_other_sessions`): such a path outside the perimeter is named as that session's, not as this unit's."""
    others = others or {}
    skip = lib.ignored(root, relpaths)   # a file git ignores is local scratch (a tool's journal), not the unit's work
    relpaths = [rp for rp in relpaths if rp not in skip]
    if unit is None:
        if relpaths:
            return [Finding("perimeter", "warn", "no active unit; edits are not attributed (`charter unit start <id>`)")]
        return []
    per = lib.as_list(unit.get("perimeter"))
    if not per:
        return []
    always = [lib.TASKETS_DIR + "/**", lib.CHARTER_DIR + "/**", lib.TOOL_DIR + "/**"]
    notes = lib.section(unit.get("_body", ""), "Outside perimeter")
    out: list[Finding] = []
    for rp in relpaths:
        if lib.matches_any(rp, per) or lib.matches_any(rp, always):
            continue
        if rp in notes or os.path.basename(rp) in notes:
            continue
        level = "block" if (at_commit and cfg.get("track") == "client") else "warn"
        if rp in others:
            out.append(Finding("perimeter", level, f"{rp} is staged, but session {others[rp]} has an edit record for it and this session's record does not list it; "
                               f"a plain `git commit` charges it to unit {unit['_id']}", path=rp,
                               override="commit only this session's paths, `git commit -m <message> -- <your paths>`, and leave the other "
                                        f"session's to it; or, if this work is the unit's, add `- {rp}: <why>` under `## Outside perimeter` in {unit['_path']}"))
            continue
        out.append(Finding("perimeter", level, f"{rp} is outside the perimeter of unit {unit['_id']} and has no note", path=rp,
                           override=f"add `- {rp}: <why>` under `## Outside perimeter` in {unit['_path']}, or widen `perimeter:`"))
    return out


def edited_by_other_sessions(root: Path, session: str | None, relpaths: list[str]) -> dict[str, str]:
    """{path: session id} for each path another live session's record lists as edited and this session's does not.
    The records are the hooks' `session-<id>.json` in this worktree's git directory, removed at SessionEnd; they list
    Edit, Write and NotebookEdit, not a file a Bash command changed. Empty outside a session. The index is the
    checkout's, so a plain `git commit` takes what any session staged (0.4.15)."""
    sid = lib.session_id(session)
    d = lib.local_state_dir(root)
    if not sid or not d.is_dir():
        return {}
    mine, theirs, want = set(), {}, set(relpaths)
    for f in sorted(d.glob("session-*.json")):
        other = f.name[len("session-"):-len(".json")]
        try:
            edited = json.loads(f.read_text(encoding="utf-8")).get("edited") or []
        except (OSError, ValueError, AttributeError):
            continue
        # a record the hooks did not write is read as listing nothing: a raise here would fail the gate open
        edited = {p for p in edited if isinstance(p, str)} if isinstance(edited, list) else set()
        if lib.session_id(other) == sid:
            mine = edited
            continue
        for rp in sorted(edited & want):
            theirs.setdefault(rp, other)
    return {rp: other for rp, other in theirs.items() if rp not in mine}


# ---------------------------------------------------------------- perimeter fit (0.4.15)

# a commit subject that says `unit <id>` (`(unit <id>)`, `(#105, unit <id>)`) names that unit; an id, one character or more, ends in a letter or digit
UNIT_TAG_RE = re.compile(r"\bunit\s+([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)")


def resolve_unit_tag(tag: str, ids) -> tuple[str | None, bool]:
    """(the unit a commit tag names, whether it was ambiguous). A tag is an id, or the start of exactly one id
    followed by `-` (tele-claude tags `unit 20261008-1730` for `20261008-1730-activity-ledger-...`)."""
    if tag in ids:
        return tag, False
    cands = [i for i in ids if i.startswith(tag + "-")]
    return (cands[0], False) if len(cands) == 1 else (None, len(cands) > 1)


def perimeter_fits(root: Path, units: dict[str, dict]) -> tuple[dict[str, dict], dict]:
    """How each unit's `perimeter:` fit the files its commits touched: ({unit id: fit}, counts over the history).
    One pass over the commits of HEAD, merges left out. A commit counts for a unit when its subject says `unit <id>`,
    the tag the charter-unit skill asks for (tele-claude's sessions wrote it before charter did); a subject that names two or more units counts for none, since its
    files cannot be shared out, and the body is not read, because a squash merge lists every unit it carries there
    (tele-claude b9f273d: 12 units, 107 files). Work committed under no tag, or under another unit's tag, is not seen.
    A report, never a gate (0.4.15)."""
    r = lib.git(root, "-c", "core.quotePath=false", "log", "--no-merges", "--format=%x1e%H%x1f%s%x1f", "--name-only", "HEAD")
    ids = set(units)
    paths_of: dict[str, set] = {uid: set() for uid in units}
    commits = dict.fromkeys(units, 0)
    seen = {"commits": 0, "untagged": 0, "ambiguous": 0, "several": 0}
    unavailable = r.returncode != 0
    shallow = lib.git(root, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    for rec in r.stdout.split("\x1e")[1:] if r.returncode == 0 else []:
        parts = rec.split("\x1f")
        if len(parts) < 3:
            continue
        seen["commits"] += 1
        named, unsure = set(), False
        for tag in UNIT_TAG_RE.findall(parts[1]):
            uid, amb = resolve_unit_tag(tag, ids)
            unsure |= amb
            if uid:
                named.add(uid)
        if len(named) != 1 or unsure:   # a tag two ids share names a second unit, whichever one it meant
            seen["several" if named else "ambiguous" if unsure else "untagged"] += 1
            continue
        uid = named.pop()
        commits[uid] += 1
        paths_of[uid] |= {p for p in parts[2].splitlines() if p.strip()}
    fits = {}
    for uid, u in units.items():
        per = lib.as_list(u.get("perimeter"))
        every = sorted(paths_of[uid])
        paths = [p for p in every if not p.startswith(lib.PERIMETER_EXEMPT)]   # the unit's own tasket is not its work
        outside = [p for p in paths if per and not lib.matches_any(p, per)]
        notes = lib.section(u.get("_body", ""), "Outside perimeter")
        fits[uid] = {"commits": commits[uid], "touched": paths, "outside": outside,
                     "outside_noted": [p for p in outside if p in notes or os.path.basename(p) in notes],
                     "entries": per, "untouched_entries": [e for e in per if not any(lib.matches_any(p, [e]) for p in every)]}
        if unavailable or shallow:
            fits[uid].update(history="unavailable" if unavailable else "shallow", history_commits=seen["commits"])
    if unavailable or shallow:
        seen["history"] = "unavailable" if unavailable else "shallow"
    return fits, seen


def _names(items: list[str], n: int = 10) -> str:
    return ", ".join(items[:n]) + (f", +{len(items) - n} more" if len(items) > n else "")


def fit_text(fit: dict, short: bool = False) -> str:
    """One unit's fit in words: `charter unit show <id>` (short=False) and a `charter synth` line (short=True)."""
    if fit.get("history") == "unavailable":
        return "history unavailable; no perimeter measurement"
    if fit.get("history") == "shallow":
        return (f"shallow clone: {fit['history_commits']} commit(s) read; missing commits are not measured; "
                + fit_text({k: v for k, v in fit.items() if k != "history"}, short))
    if not fit["commits"]:
        return "no commit message says `unit <id>` for this unit"
    s = (f"{fit['commits']} commit(s), {len(fit['touched'])} path(s)" if short
         else f"{fit['commits']} commit(s) name this unit, {len(fit['touched'])} path(s) touched")
    if not fit["entries"]:
        return s + "; no `perimeter:` declared"
    out, noted = fit["outside"], fit["outside_noted"]
    s += f"; {len(out)} outside the perimeter"
    if out:
        s += f" ({len(noted)} noted" + ("" if short else " under `## Outside perimeter`") + f"): {_names(out)}"
    s += f"; {len(fit['entries']) - len(fit['untouched_entries'])} of {len(fit['entries'])} perimeter entries touched"
    return s + (f"; untouched: {_names(fit['untouched_entries'])}" if fit["untouched_entries"] else "")


# ---------------------------------------------------------------- memory (R8)

def check_memory(root: Path, cfg: dict, today: str) -> list[Finding]:
    out: list[Finding] = []
    for did, d in lib.decisions(root).items():
        if str(d.get("status", "active")) != "active":
            continue
        if not lib.section(d.get("_body", ""), "Because") and not d.get("because"):
            out.append(Finding("memory", "warn", f"decision `{did}` records no case that justified it (`## Because`)", path=d["_path"]))
        exp = str(d.get("expires", "")).strip()
        dated = re.fullmatch(r"\d{4}-\d{2}-\d{2}", exp)
        if not exp:
            out.append(Finding("memory", "warn", f"decision `{did}` has no `expires:` (a date or a condition)", path=d["_path"]))
        elif dated and exp <= today:   # exclusive: a decision stops applying at the start of its `expires:` date
            out.append(Finding("memory", "warn", f"decision `{did}` expired on {exp}; renew it or retire it", path=d["_path"]))
        taken = str(d.get("date", "")).strip()
        if dated and re.fullmatch(r"\d{4}-\d{2}-\d{2}", taken) and exp <= taken:
            out.append(Finding("memory", "warn", f"decision `{did}` expires on {exp}, not later than its date {taken}", path=d["_path"]))
        if str(d.get("kind", "")) == "lesson" and not d.get("owner"):
            out.append(Finding("memory", "warn", f"lesson `{did}` has no owner", path=d["_path"]))
    return out


# ---------------------------------------------------------------- change requests (R7)

def check_changes(root: Path) -> list[Finding]:
    out: list[Finding] = []
    for cid, c in lib.change_requests(root).items():
        if str(c.get("status")) == "approved" and not (c.get("approved_by") and c.get("approved_on")):
            out.append(Finding("scope", "block", f"change request `{cid}` is approved without `approved_by:` and `approved_on:`; it unlocks nothing", path=c["_path"],
                               override="only the owner approves; record who and when"))
    return out


# ---------------------------------------------------------------- owner-only changes (R6, R7, R3)

def _fm(text: str | None) -> dict:
    return lib.split_frontmatter(text or "")[0]


# `— owner: do|check|decide` on an acceptance line: a line only the owner closes (owner.OWNER_SEG_RE names the kind)
OWNER_MARK_RE = lib.OWNER_SEGMENT_RE
BOX_LINE_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(.*)$")


def acceptance_boxes(text: str) -> list[tuple[int, str, bool, bool]]:
    """(offset in text, key, checked, marked for the owner) for each checkbox of a unit's acceptance section; the key
    is the line's AC id, else its text before the first ` — ` segment."""
    sec = lib.acceptance(lib.split_frontmatter(text or "")[2])
    base = (text or "").find(sec) if sec else -1
    out, pos = [], 0
    for l in sec.split("\n") if base >= 0 else []:
        m = BOX_LINE_RE.match(l.rstrip("\n"))
        if m:
            ac = re.match(r"(AC-\d+)\b", m.group(2))
            key = ac.group(1) if ac else re.split(r"\s[—–]\s", m.group(2))[0].strip().lower()
            out.append((base + pos, key, m.group(1) != " ", bool(OWNER_MARK_RE.search(l))))
        pos += len(l) + 1
    return out


def owner_line_changes(old: str | None, new: str | None) -> list[str]:
    """The owner's lines of a unit that this change closes: an open `— owner:` line that is ticked, unmarked or
    removed, and a line that arrives ticked with the mark. Counted per key, so a duplicate id hides nothing (cross-review,
    2026-10-04). Marking a line, and reopening one, stay free: a session marks what it waits on, and the owner closes it
    (0.4.9, after an agent ticked one in the wait trial). A line without an AC id is known by its text, so rewording
    it reads as closing it: give such a line an id."""
    def counts(text):
        c: dict[str, list[int]] = {}
        for _, k, checked, marked in acceptance_boxes(text or ""):
            if marked:
                c.setdefault(k, [0, 0])[1 if checked else 0] += 1
        return c
    o, n = counts(old), counts(new)
    return [k for k in dict.fromkeys(list(o) + list(n))
            if n.get(k, [0, 0])[1] > o.get(k, [0, 0])[1] or n.get(k, [0, 0])[0] < o.get(k, [0, 0])[0]]


# The files Claude Code reads settings from, by name, and reloads mid-session
# (https://code.claude.com/docs/en/settings, https://code.claude.com/docs/en/managed-settings):
# user and project `settings.json`, `settings.local.json` (in a worktree, the main checkout's, which
# is outside the worktree), `managed-settings.json`, and every `*.json` in `managed-settings.d/`.
SETTINGS_FILE_NAMES = ("settings.json", "settings.local.json", "managed-settings.json")


def reaches_the_session(rp: str) -> bool:
    """Whether an `env` block written to `rp` could reach the running session: anything inside the
    project (`rp` relative), and a Claude Code settings file anywhere, by name, through a link too.
    Other files outside the project, a scratchpad or /tmp, reach nothing."""
    if not Path(rp).is_absolute():
        return True
    try:
        paths = (Path(rp), Path(rp).resolve())
    except (OSError, RuntimeError):
        return True
    return any(p.name in SETTINGS_FILE_NAMES or (p.parent.name == "managed-settings.d" and p.suffix == ".json")
               for p in paths)


def owner_only_changes(rp: str, old: str | None, new: str | None, context: str = "edit",
                       done_statuses: list[str] | None = None) -> list[str]:
    """Why changing `rp` from `old` to `new` is the owner's act (empty when it is not). `context` is
    "edit" for a session's Edit or Write, "commit" for a commit or CI; the ledger is refused only in
    "edit", because the CLI writes it and an agent commits what the CLI wrote."""
    old, new = old or "", new or ""
    if old == new:
        return []
    why: list[str] = []
    if context == "edit" and "CHARTER_OWNER" in new and "CHARTER_OWNER" not in old and reaches_the_session(rp):
        # a settings file's `env` block reaches the hooks mid-session (settings reference, `env`)
        why.append("it sets CHARTER_OWNER, which switches the owner-only checks off")
    if rp in OWNER_ONLY_FILES or lib.matches_any(rp, OWNER_ONLY_GLOBS):
        why.append(f"{rp} decides what the gates enforce")
    elif rp == lib.LEGACY_FILE:
        def ids(t):
            return {x for x in (l.split("#", 1)[0].strip() for l in t.splitlines()) if x}
        added = sorted(ids(new) - ids(old))
        if added:   # removing an entry only strengthens the done gate
            why.append(f"adding {', '.join(added[:3])} to {rp} exempts them from the done gate")
    elif context == "edit" and rp in CLI_ONLY_FILES:
        why.append(f"{rp} is written by `charter ledger`, never by hand")
    elif rp.startswith(lib.CHARTER_DIR + "/changes/") and rp.endswith(".md"):
        o, n = _fm(old), _fm(new)
        for k in ("status", "approved_by", "approved_on"):
            if str(o.get(k) or "") != str(n.get(k) or "") and (old or n.get(k) not in (None, "", [], "proposed")):
                why.append(f"`{k}:` of a change request is set by the owner")
        if str(o.get("status")) == "approved" and lib.as_list(o.get("paths")) != lib.as_list(n.get("paths")):
            why.append("the paths of an approved change request are what the owner approved")
    elif rp.startswith(lib.CHARTER_DIR + "/decisions/") and rp.endswith(".md") and old:
        o, n = _fm(old), _fm(new)
        for k in ("status", "superseded_by"):
            if str(o.get(k) or "") != str(n.get(k) or ""):
                why.append(f"`{k}:` of an existing decision is changed by the owner; propose a successor instead")
        if str(o.get("status", "active")) == "active":
            for k in ("check", "binds", "gate_paths"):   # gate_paths since 0.4.23
                if lib.as_list(o.get(k)) != lib.as_list(n.get(k)):
                    why.append(f"`{k}:` of an active decision is what the gate enforces; supersede the decision instead")
            if str(o.get("gate_evidence") or "").strip() != str(n.get("gate_evidence") or "").strip():   # a regex: compared whole, not split on commas
                why.append("`gate_evidence:` of an active decision is what the gate enforces; supersede the decision instead")
    elif rp.startswith(lib.TASKETS_DIR + "/") and rp.endswith(".md"):
        lines = owner_line_changes(old, new)
        if lines:
            why.append(f"it closes {', '.join(lines[:4])}, marked `— owner:`: only the owner closes such a line "
                       "(`/resume-chain ok <note>` when a chain waits on it)")
        o, n = _fm(old), _fm(new)
        if str(n.get("kind", "")) == "split":
            was_split = str(o.get("kind", "")) == "split"
            closed = tuple(done_statuses or ["done"]) + lib.TERMINAL_STATUSES
            added = set(lib.as_list(n.get("perimeter"))) - set(lib.as_list(o.get("perimeter")))
            reopened = was_split and str(o.get("status", "")) in closed and str(n.get("status", "")) not in closed
            if not was_split or added or reopened:   # narrowing or closing a split unit is free
                why.append("a `kind: split` unit unfreezes files for the size gate; opening, widening or reopening one is the owner's act (R3)")
    return why


def may_be_owner_only(rp: str) -> bool:
    """Cheap pre-filter for `owner_only_changes` in commit context."""
    return (rp in OWNER_ONLY_FILES or rp == lib.LEGACY_FILE or lib.matches_any(rp, OWNER_ONLY_GLOBS)
            or rp.startswith((lib.CHARTER_DIR + "/changes/", lib.CHARTER_DIR + "/decisions/", lib.TASKETS_DIR + "/")))


OWNER_OVERRIDE = ("this is the owner's act: edit the file yourself, or start Claude Code with CHARTER_OWNER=1 "
                  "for an owner session; as an agent, propose it (a change request, a new decision) and say so")
# at commit the change is already made: the agent leaves it staged and hands the owner one command, not a new session
OWNER_COMMIT_OVERRIDE = ("the owner commits it: leave it staged, run `python3 .charter/bin/charter handover` "
                         "(where it says the owner's delegate takes it, wait with `--wait` first) "
                         "and give the owner the line it prints")


MANIFEST = lib.TOOL_DIR + "/manifest.json"


def blob(root: Path, spec: str) -> bytes | None:
    """The raw bytes of `git show <spec>` (`:path` for the index, `<rev>:path`), None when absent."""
    r = subprocess.run(["git", "-C", str(root), "show", spec], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def release_change(rp: str, read) -> bool:
    """True when `rp`, as `read` returns it (bytes, None when absent), is a package file exactly as the installer
    wrote it: its hash is the one the manifest at the same revision records, and for the manifest itself, every
    file it lists matches. That is an upgrade, which an agent commits. A hand edit of the engine does not match
    and stays the owner's; an edit that also rewrites the manifest is deliberate, and no gate in the tree it
    edits can stop it (docs/gates.md, What this cannot do)."""
    try:
        files = json.loads(read(MANIFEST) or b"").get("files") or {}
    except (ValueError, AttributeError):
        return False
    def sha(b):
        return hashlib.sha256(b).hexdigest() if b is not None else None
    if rp == MANIFEST:
        return bool(files) and all(sha(read(f)) == h for f, h in files.items())
    return rp in files and sha(read(rp)) == files[rp]


def owner_only_staged(root: Path, cfg: dict, paths: list[str]) -> dict[str, list[str]]:
    """The staged paths whose change is the owner's, with the reasons; an upgrade's package files are not."""
    out = {}
    def read(f):
        return blob(root, f":{f}")
    for rp in [p for p in paths if may_be_owner_only(p)]:
        why = owner_only_changes(rp, head_text(root, rp), staged_text(root, rp), "commit", lib.as_list(cfg.get("done_statuses")))
        if why and not release_change(rp, read):
            out[rp] = why
    return out


# ---------------------------------------------------------------- the kinds of an owner act (0.4.14)

# the kind word after `— owner:`: owner.OWNER_SEG_RE, repeated here because owner.py imports this module; a bare
# `owner:` is a check
OWNER_KIND_RE = lib.OWNER_SEGMENT_RE
SCOPE_FILE = lib.CHARTER_DIR + "/scope.md"
RAILS_FILE = lib.CHARTER_DIR + "/rails.md"
SETTINGS_FILE = ".claude/settings.json"


def _owner_lines_by_key(text: str) -> dict[str, list[tuple[bool, str, str]]]:
    """key -> [(checked, the line after its box, kind)] for each line of a unit's acceptance marked `— owner:`."""
    sec = lib.acceptance(lib.split_frontmatter(text or "")[2])
    out: dict[str, list[tuple[bool, str, str]]] = {}
    for l in (sec or "").split("\n"):
        m = BOX_LINE_RE.match(l.rstrip("\n"))
        mk = OWNER_KIND_RE.search(l) if m else None
        if not mk:
            continue
        ac = re.match(r"(AC-\d+)\b", m.group(2))
        key = ac.group(1) if ac else re.split(r"\s[—–]\s", m.group(2))[0].strip().lower()
        out.setdefault(key, []).append((m.group(1) != " ", m.group(2).rstrip(), (mk.group(1) or "check").lower()))
    return out


def owner_line_kinds(old: str | None, new: str | None) -> dict[str, str]:
    """For each owner line this change closes (`owner_line_changes`), its kind of act: `owner-check` when it is the one
    open `— owner: check` line of that key, now ticked, its words and probe unchanged; `structural` for every other
    close (a `do` or `decide` line, a removed, unmarked or reworded line, one that arrives ticked)."""
    o, n = _owner_lines_by_key(old or ""), _owner_lines_by_key(new or "")
    out = {}
    for k in owner_line_changes(old, new):
        ol, nl = o.get(k, []), n.get(k, [])
        ticked = len(ol) == 1 and len(nl) == 1 and not ol[0][0] and nl[0][0] and ol[0][1] == nl[0][1]
        out[k] = "owner-check" if ticked and ol[0][2] == "check" else "structural"
    return out


def settings_installer_exact(old: str | None, new: str | None, fragment: dict | None) -> bool:
    """Whether `new` is what the installer makes of `old`: the charter hooks of `fragment` merged in, nothing else."""
    if not isinstance(fragment, dict) or not isinstance(fragment.get("hooks"), dict):
        return False
    try:
        o = json.loads(old) if (old or "").strip() else {}
        n = json.loads(new or "")
    except ValueError:
        return False
    return isinstance(o, dict) and lib.merge_settings(o, fragment) == n


def owner_act_kinds(rp: str, old: str | None, new: str | None, context: str = "commit",
                    done_statuses: list[str] | None = None, fragment: dict | None = None) -> list[str]:
    """The kinds of owner act that changing `rp` from `old` to `new` is, for the delegate's level (lib.LEVEL_KINDS); empty
    when it is no owner act. `owner-check`: closing `— owner: check` lines; `upgrade`: a settings change exactly as the
    installer writes it, given the package's settings `fragment`; `rails` and `scope`: an edit of charter/rails.md or
    charter/scope.md. Everything else the owner-only check names is `structural`, which no level delegates. A ruling
    (`ruling`) is never an edit: the delegate writes it from a recorded ask (delegate.py)."""
    why = owner_only_changes(rp, old, new, context, done_statuses)
    if not why:
        return []
    old, new = old or "", new or ""
    if any("CHARTER_OWNER" in w for w in why):
        return ["structural"]
    if rp == SCOPE_FILE:
        return ["scope"]
    if rp == RAILS_FILE:
        return ["rails"]
    if rp == SETTINGS_FILE:
        return ["upgrade"] if settings_installer_exact(old, new, fragment) else ["structural"]
    if rp.startswith(lib.TASKETS_DIR + "/") and rp.endswith(".md"):
        kinds = set(owner_line_kinds(old, new).values())
        if any("kind: split" in w for w in why):
            kinds.add("structural")
        return sorted(kinds) or ["structural"]
    return ["structural"]


ENGINE_FRAGMENT = Path(__file__).resolve().parent / "settings-fragment.json"


def staged_fragment(root: Path) -> dict | None:
    """The settings fragment an upgrade's settings change is measured against: the one that ships with this engine, and
    only when the staged copy is that same file. A fragment the staged manifest vouches for is not enough, since an
    agent can write both (review of 2026-10-13, item 4). In a session the engine is the project's own, so the answer is
    advisory; the watcher runs the engine of its own charter checkout, which decides."""
    try:
        mine = ENGINE_FRAGMENT.read_bytes()
        frag = json.loads(mine)
    except (OSError, ValueError):
        return None
    if blob(root, f":{lib.SETTINGS_FRAGMENT}") != mine:
        return None
    return frag if isinstance(frag, dict) else None


def owner_kinds_staged(root: Path, cfg: dict, paths: list[str]) -> dict[str, list[str]]:
    """The staged paths whose change is the owner's (`owner_only_staged`), each with its kinds of owner act."""
    frag = staged_fragment(root)
    done = lib.as_list(cfg.get("done_statuses"))
    return {rp: owner_act_kinds(rp, head_text(root, rp), staged_text(root, rp), "commit", done, frag) or ["structural"]
            for rp in owner_only_staged(root, cfg, paths)}


def check_owner_only_staged(root: Path, cfg: dict, paths: list[str]) -> list[Finding]:
    """At commit: an owner-only change committed from inside Claude Code without CHARTER_OWNER=1 is refused.
    Outside Claude Code the committer cannot be told apart from the owner; CI checks the author."""
    out = []
    for rp, why in owner_only_staged(root, cfg, paths).items():
        if not lib.owner_session():
            level = "block" if lib.in_claude_code() else "warn"
            out.append(Finding("protected", level, f"{rp}: {'; '.join(why)}", path=rp, override=OWNER_COMMIT_OVERRIDE))
    return out


def check_owner_commits(root: Path, cfg: dict, base: str) -> list[Finding]:
    """In CI: every commit in base..HEAD that makes an owner-only change must be authored by `owner`.

    `owner` is read from the base's config, not the one under review: otherwise a change set could
    name its own author the owner and pass for everything else it changes. Only a base without a
    config (the install itself) falls back to the config under review."""
    at_base = lib.git(root, "show", f"{base}:{lib.CHARTER_DIR}/config.json")
    try:
        owner = json.loads(at_base.stdout).get("owner") if at_base.returncode == 0 else cfg.get("owner")
    except (json.JSONDecodeError, AttributeError):
        owner = cfg.get("owner")
    owners = [o.strip().lower() for o in lib.as_list(owner)]
    log = lib.git(root, "log", "--format=%H%x00%an%x00%ae", f"{base}..HEAD")
    if log.returncode != 0:
        return []
    out, unattributed = [], []
    done = lib.as_list(cfg.get("done_statuses"))

    def show(rev, rp):
        r = lib.git(root, "show", f"{rev}:{rp}")
        return r.stdout if r.returncode == 0 else ""

    for line in log.stdout.splitlines():
        sha, name, email = (line.split("\0") + ["", ""])[:3]
        parents = lib.git(root, "rev-list", "--parents", "-n", "1", sha).stdout.split()[1:]
        names = lib.git(root, "diff-tree", "--no-commit-id", "--name-only", "-r",
                        *(["-m"] if len(parents) > 1 else ["--root"]), sha).stdout.splitlines()
        mb = lib.git(root, "merge-base", "--octopus", *parents).stdout.strip() if len(parents) > 1 else ""
        for rp in sorted(set(p for p in names if may_be_owner_only(p))):
            new = show(sha, rp)
            olds = [show(p, rp) for p in parents] or [""]
            if len(parents) <= 1:
                why = owner_only_changes(rp, olds[0], new, "commit", done)
            elif all(new != o for o in olds):
                why = owner_only_changes(rp, olds[0], new, "commit", done)   # content no parent had
            else:
                # the merge keeps one side; it answers for any other side whose own change it drops
                # (a side that changed the file since the merge base), not for what it carries over
                at_base = show(mb, rp) if mb else None
                why = next((w for o in olds if o != new and o != at_base
                            for w in [owner_only_changes(rp, o, new, "commit", done)] if w), [])
            if not why or release_change(rp, lambda f, rev=sha: blob(root, f"{rev}:{f}")):
                continue
            if not owners:
                unattributed.append(f"{sha[:10]} {rp}")
            elif name.strip().lower() not in owners and email.strip().lower() not in owners:
                out.append(Finding("protected", "block", f"commit {sha[:10]} by {name} <{email}> changes {rp}, which is the owner's: {'; '.join(why)}",
                                   path=rp, override="the owner makes this change in their own commit (the `owner` key in charter/config.json names them)"))
    if unattributed:
        out.append(Finding("protected", "warn", f"charter/config.json names no owner, so {len(unattributed)} owner-only change(s) are unattributed: {', '.join(unattributed[:3])}",
                           path="charter/config.json", override="set `owner` to the git author name or email of the person who signs"))
    return out


def check_manifest(root: Path) -> list[Finding]:
    """The installed tooling must match the hashes the installer recorded in .charter/manifest.json."""
    mp = root / lib.TOOL_DIR / "manifest.json"
    if not mp.exists():
        return []
    try:
        files = json.loads(mp.read_text()).get("files", {})
    except json.JSONDecodeError:
        return [Finding("protected", "block", ".charter/manifest.json is not valid JSON", path=".charter/manifest.json")]
    out = []
    for rp, h in files.items():
        p = root / rp
        cur = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
        if cur == h:
            continue
        gate_code = rp.startswith(lib.TOOL_DIR + "/")
        out.append(Finding("protected", "block" if gate_code else "warn",
                           f"{rp} {'is missing' if cur is None else 'differs from the hash in .charter/manifest.json'}", path=rp,
                           override="restore it with `charter-pkg upgrade --force`; an intended change is the owner's commit, with the new hash in the manifest"))
    return out


# ---------------------------------------------------------------- anchors (R10)

@dataclass
class AnchorReport:
    claims: int = 0
    anchored: int = 0
    admitted: int = 0
    unanchored: list[tuple[int, str]] = field(default_factory=list)
    unresolved: list[tuple[int, str]] = field(default_factory=list)
    missing: list[tuple[int, str]] = field(default_factory=list)   # a report only: it does not change `ok`

    @property
    def ok(self) -> bool:
        return not self.unanchored and not self.unresolved


# The admitted markers, by evidence class (docs/method.md § Evidence classes): reported is `reported in`,
# `operator report` (also tcv2's `operator_report`), `claimed by`, `outside this repository` and the
# scratch locations; inference is `inference`, `unverified`, `not verified`, `estimate` and `to be confirmed`.
ADMIT_RE = re.compile(r"\((?:unverified|reported in[^)]*|operator[ _-]report[^)]*|inference[^)]*|not verified|estimate[^)]*|to be confirmed|claim(?:ed)? by[^)]*|(?:in|on|from) the (?:test bed|clone|scratchpad|upstream clone)[^)]*|outside this repository[^)]*)\)", re.I)
EVIDENCE_REF_RE = re.compile(r"\bE-\d+\b")
# a backticked path: a slash, and a file extension or a trailing slash, so `origin/main` and `and/or` are not paths
CITED_PATH_RE = re.compile(r"`((?:~/|/)?[\w.~-]+(?:/[\w.~-]+)*(?:/|/[\w.~-]*\.[A-Za-z0-9]+))`")
NUMBER_RE = re.compile(r"[\d.]+")   # a last part made of digits and dots: a ratio `1/2.0`, a branch `release/0.4.22`


def _is_dir(root: Path, rel: str, ref: str | None = None) -> bool:
    """A file of that name is not the directory a path needs; a path this user may not look at is not here either."""
    if ref is not None and not rel.startswith(("/", "~/")):
        r = lib.git(root, "cat-file", "-t", f"{ref}:{rel}")
        return r.returncode == 0 and r.stdout.strip() == "tree"
    try:
        return _abs(root, rel).is_dir()
    except OSError:
        return False


def missing_dirs(root: Path, line: str, ref: str | None = None) -> list[str]:
    """Backticked paths in a line whose directory does not exist here. A file not yet written in an existing
    directory is not listed: a spec names the files its units will create."""
    out = []
    for m in CITED_PATH_RE.finditer(line):
        cand = m.group(1)
        if not cand.endswith("/") and NUMBER_RE.fullmatch(cand.rsplit("/", 1)[-1]):
            continue   # a directory, `x/2026/`, is still checked
        # the directory as written: `x/../docs` needs `x` to exist, so it is not normalised away
        d = cand.rstrip("/") if cand.endswith("/") else cand.rsplit("/", 1)[0]
        if d not in ("", ".", "~") and not _is_dir(root, d, ref):   # `~/.claude` is a file in the home directory
            out.append(cand)
    return out


def missing_roots(root: Path, missing: list[tuple[int, str]]) -> list[tuple[int, str, int, str]]:
    """Group missing paths by the shallowest directory that is not here: (first line, that directory, count,
    first path). One line per absent tree keeps the report readable where a document names many paths in it.
    A `./` part is dropped, so `./analysis/a.md` and `analysis/b.md` share one line; `..` is kept."""
    groups: dict[str, list] = {}
    for ln, cand in missing:
        parts = [p for p in cand.rstrip("/").split("/") if p != "."]
        top = next(("/".join(parts[:k]) for k in range(1, len(parts) + 1)
                    if "/".join(parts[:k]) not in ("", "~", "..") and not _is_dir(root, "/".join(parts[:k]))), cand)
        g = groups.setdefault(top.rstrip("/") + "/", [ln, 0, cand])
        g[1] += 1
    return [(ln, top, n, first) for top, (ln, n, first) in groups.items()]


def _anchors_in(root: Path, text: str, evidence_ids: set[str], issues: bool = False, ref: str | None = None) -> tuple[int, list[str]]:
    """Count anchors in text; return (count of resolving anchors, list of unresolved)."""
    ok, bad = evidence_anchors(root, text, ref)
    for m in EVIDENCE_REF_RE.finditer(text):
        (ok if m.group(0) in evidence_ids else bad).append(m.group(0))
    if issues:   # a pull request's `#123` / `owner/repo#123` points at an issue the reader can open
        ok.extend(ISSUE_RE.findall(text))
    return len(ok), bad


# a link reference definition, CommonMark's one-line form: up to three spaces, `[label]:`, a destination, an optional title
REF_DEF_RE = re.compile(r"""^ {0,3}\[((?:\\.|[^\[\]\\])+)\]:[ \t]*(<[^<>]*>|[^\s<]\S*)(?:[ \t]+(?:"[^"]*"|'[^']*'|\([^()]*\)))?[ \t]*$""")
# `[text][label]`, `[label][]` or `[label]`; group 3 marks an inline link, `[text](...)`
REF_USE_RE = re.compile(r"(?<!\\)\[((?:\\.|[^\[\]\\])*)\](?:\[((?:\\.|[^\[\]\\])*)\]|(\())?")
# a task list item's box, `- [ ]` or `1. [x]`: a checkbox, never a link
TASK_BOX_RE = re.compile(r"^((?:[-*+]|\d+[.)])[ \t]+)\[[ xX]\](?=\s|$)")
FENCE_RE = re.compile(r"(`{3,}|~{3,})(.*)")
BACKTICKS_RE = re.compile(r"`+")


def _ref_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def _comment_open_after(line: str, open_: bool) -> bool:
    """Whether an HTML comment is still open at the end of line, given whether one was open at its start."""
    pos = 0
    while True:
        j = line.find("-->" if open_ else "<!--", pos)
        if j < 0:
            return open_
        pos, open_ = j + (3 if open_ else 4), not open_


def _without_code_spans(text: str) -> str:
    """text with each code span replaced by a space: a run of backticks closes at the next run of the same length.
    One pass over the runs, so a line of many unmatched runs costs linear time, not quadratic as a regex would."""
    runs = [(m.start(), m.end()) for m in BACKTICKS_RE.finditer(text)]
    by_len: dict[int, list[int]] = {}
    for k, (a, b) in enumerate(runs):
        by_len.setdefault(b - a, []).append(k)
    cursor = dict.fromkeys(by_len, 0)
    out, pos, k = [], 0, 0
    while k < len(runs):
        n = runs[k][1] - runs[k][0]
        same = by_len[n]
        while cursor[n] < len(same) and same[cursor[n]] <= k:
            cursor[n] += 1
        if cursor[n] == len(same):   # no closing run: these backticks are literal
            k += 1
            continue
        close = same[cursor[n]]
        out += [text[pos:runs[k][0]], " "]
        pos, k = runs[close][1], close + 1
    return "".join(out) + text[pos:]


def reference_definitions(lines: list[str]) -> dict[str, str]:
    """Label to destination for every definition outside fenced code; the first definition of a label wins. A fence
    closes, as in CommonMark, only on a run of its own character at least as long, so a ``` inside ```` stays code."""
    out: dict[str, str] = {}
    fence = ""   # the open fence's marker: only a run of the same character, at least as long, closes it
    in_comment = False   # a definition inside an HTML comment is not rendered, so it cites nothing a reader sees
    for line in lines:
        # a `<!--` quoted in a code span opens nothing
        if in_comment or (not fence and "<!--" in _without_code_spans(line)):
            in_comment = _comment_open_after(line if in_comment else _without_code_spans(line), in_comment)
            continue
        f = FENCE_RE.match(line.strip())
        if f and not fence:
            fence = f.group(1)
            continue
        if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) and not f.group(2).strip():
            fence = ""
            continue
        m = None if fence else REF_DEF_RE.match(line)
        if m and _ref_label(m.group(1)):   # a label needs a character other than a space
            out.setdefault(_ref_label(m.group(1)), m.group(2))
    return out


def referenced_destinations(text: str, definitions: dict[str, str]) -> list[str]:
    """The destinations of the reference links used in text. A label with no definition adds nothing."""
    out: dict[str, None] = {}
    for m in REF_USE_RE.finditer(_without_code_spans(text)):
        if m.group(3):
            continue
        dest = definitions.get(_ref_label(m.group(2) or m.group(1)))
        if dest:
            out[dest] = None
    return list(out)


def check_anchors(root: Path, text: str, min_len: int = 40, issues: bool = False, ref: str | None = None) -> AnchorReport:
    rep = AnchorReport()
    lines = text.splitlines()
    # evidence index ids defined in the document: lines starting with "- E-<n>" or "| E-<n>"
    evidence_ids = set()
    for line in lines:
        m = re.match(r"^\s*(?:[-*]|\|)\s*(E-\d+)\b", line)
        if m:
            evidence_ids.add(m.group(1))
    definitions = reference_definitions(lines)
    in_code, in_opinion = False, False
    para: list[tuple[int, str]] = []

    def flush():
        if not para:
            return
        joined = " ".join(t for _, t in para)
        first = para[0][0]
        is_claim = len(joined) >= min_len or re.search(r"\d", joined)
        if not is_claim:
            para.clear()
            return
        rep.claims += 1
        # a reference link anchors what the same destination would inline, `[text](destination)`
        prose = " ".join(TASK_BOX_RE.sub(r"\1", t) for _, t in para if not REF_DEF_RE.match(t))
        linked = "".join(f" ({d})" for d in referenced_destinations(prose, definitions))
        n_ok, bad = _anchors_in(root, joined + linked, evidence_ids, issues, ref)
        admitted = ADMIT_RE.search(joined) is not None
        if bad and not admitted:
            rep.unresolved.append((first, ", ".join(bad[:4])))
        if admitted:
            rep.admitted += 1
        elif n_ok:
            rep.anchored += 1
        else:
            rep.unanchored.append((first, joined[:90]))
        para.clear()

    for i, raw in enumerate(lines, 1):
        s = raw.strip()
        if s.startswith("```") or s.startswith("~~~"):
            if not in_code and s.startswith("```") and i < len(lines) and lines[i].strip().startswith("$ "):
                pass
            in_code = not in_code
            flush()
            continue
        if in_code:
            continue
        rep.missing.extend((i, p) for p in missing_dirs(root, s, ref))
        if "<!-- charter: opinion -->" in s:
            in_opinion = True; flush(); continue
        if "<!-- charter: /opinion -->" in s:
            in_opinion = False; flush(); continue
        if in_opinion or s.startswith("<!--") or s.startswith("#") or not s:
            flush(); continue
        if re.match(r"^\|?\s*:?-{2,}", s):   # table separator
            flush(); continue
        if s.startswith("|") and i < len(lines) and re.match(r"^\|?\s*:?-{2,}", lines[i].strip()):
            flush(); continue            # table header row
        if s.startswith("|") or s.startswith("- ") or s.startswith("* ") or re.match(r"^\d+\.\s", s):
            flush()
            para.append((i, s))
            flush()
            continue
        para.append((i, s))
    flush()
    return rep


# ---------------------------------------------------------------- staged / tree helpers

def usable_base(root: Path, base: str | None) -> str | None:
    """The commit the change set is measured from: `base`, else HEAD~1. None when it is not in this
    clone: an all-zero SHA (a push that created the branch), a SHA a force-push removed, or a root commit."""
    ref = base or "HEAD~1"
    if re.fullmatch(r"0+", ref):
        return None
    r = lib.git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if r.returncode != 0 or not r.stdout.strip():
        return None
    mb = lib.git(root, "merge-base", r.stdout.strip(), "HEAD")   # a PR base may have moved on since the branch
    return mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else r.stdout.strip()


def fallback_base(root: Path) -> tuple[str | None, str]:
    """Where to measure from when the given base is unusable (0.4.17): the merge base with the main line when that is
    behind HEAD; HEAD~1 when HEAD is on the main line but the checked-out branch is another one (a branch reset to
    main); (None, "") otherwise. The main line is looked up on the remote first: a CI runner building another branch
    has origin/main but no local main. A push to the main line itself, a detached HEAD, or no main line in the clone
    gets (None, ""): a force push to main may have rewritten more than its last commit."""
    head = lib.git(root, "rev-parse", "HEAD").stdout.strip()
    r = lib.git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    refs = ([r.stdout.strip()] if r.returncode == 0 and r.stdout.strip() else []) + ["origin/main", "origin/master", "main", "master"]
    lines = []
    for ref in dict.fromkeys(refs):
        if lib.git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
            continue
        lines.append(ref.removeprefix("origin/"))
        mb = lib.git(root, "merge-base", ref, "HEAD").stdout.strip()
        if mb and mb != head:
            return mb, f"the merge base with {ref}"
    branch = lib.git(root, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if not lines or not branch or branch in lines:
        return None, ""
    b = usable_base(root, None)
    return (b, "HEAD~1") if b else (None, "")


def changed_paths(root: Path, base: str | None) -> list[str] | None:
    """Paths changed from the merge base of `base` (default HEAD~1) and HEAD; None when the base is
    unusable, and the caller then checks every tracked path."""
    b = usable_base(root, base)
    if b is None:
        return None
    # Disable rename detection so both the removed source and added destination are judged.
    r = lib.git(root, "diff", "--name-only", "--no-renames", "--diff-filter=ACMRTD", b, "HEAD")
    if r.returncode != 0:
        return None
    return [p for p in r.stdout.splitlines() if p.strip()]


def base_text(root: Path, base: str, rp: str) -> str | None:
    """`rp` as it was at `base`, None when it did not exist there."""
    r = lib.git(root, "show", f"{base}:{rp}")
    return r.stdout if r.returncode == 0 else None


def unstaged_paths(root: Path) -> list[str]:
    """Tracked files whose working-tree content differs from the index."""
    r = lib.git(root, "diff", "--name-only")
    return [p for p in r.stdout.splitlines() if p.strip()]


def rename_sources(root: Path, base: str | None = None) -> dict[str, str]:
    """{new path: old path} for each file the change set renames: the index against HEAD when `base`
    is None, else `base` against HEAD. A `git mv` of a 4,955-line file into docs/history was measured
    as a new 4,955-line file and refused; before the move it was that size under its old name."""
    args = ["diff", "--name-status", "-M", "--diff-filter=R", "-z"] + (["--cached"] if base is None else [base, "HEAD"])
    r = lib.git(root, *args)
    if r.returncode != 0:
        return {}
    t = r.stdout.split("\0")
    out = {}
    i = 0
    while i + 2 < len(t):
        if t[i].startswith("R"):
            out[t[i + 2]] = t[i + 1]
            i += 3
        else:
            i += 2
    return out


def staged_paths(root: Path) -> list[str]:
    r = lib.git(root, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACMRTD")
    return [p for p in r.stdout.splitlines() if p.strip()]


def staged_text(root: Path, rp: str) -> str:
    r = lib.git(root, "show", f":{rp}")
    return r.stdout if r.returncode == 0 else ""


def head_text(root: Path, rp: str) -> str:
    r = lib.git(root, "show", f"HEAD:{rp}")
    return r.stdout if r.returncode == 0 else ""
