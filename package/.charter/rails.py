"""Rails: the road a project without a devis is allowed to be on.

`charter/rails.md` holds a table of the road's items (id, title, status, order). Every open unit
names one with `rail:`, or with a `roadmap:` link whose anchor is the item's id, or belongs to a
`group:` that an item's optional `groups` column claims. The check makes
off-road work visible at the moment it starts rather than in the next progress report:

- an open unit that names no rail, or only rails the file does not list, warns;
- with `rails.required` in the config, such a unit is refused when it is in the change set, so the
  backlog from before the rails never blocks an unrelated commit;
- an open unit whose only rails are closed (done, parked, dropped) warns.

Adding an item to the file is the recorded re-plan, and the file is owner-only
(checks.OWNER_ONLY_FILES). This is the client track's scope gate, with the roadmap as the scope set.
"""
from __future__ import annotations

from pathlib import Path

import lib
from checks import Finding

# Fixed, not configurable: the staged view (lib.index_view) copies only charter/ and .taskets/, and the
# owner-only list names this path, so a configured path elsewhere escaped both (review of 0.4.0).
FILE = "charter/rails.md"
STATUSES = ("todo", "next", "in-progress", "done", "parked", "dropped")
CLOSED = ("done", "parked", "dropped")
COLUMNS = ("id", "title", "status", "order")
OVERRIDE = ("add `rail: <id>` naming an open item of {file}; to start work the road does not name, "
            "the owner adds a rail item first (that is the recorded re-plan)")


def config(cfg: dict) -> dict:
    r = cfg.get("rails") or {}
    return {"file": FILE, "required": bool(r.get("required")),
            "keys": lib.as_list(r.get("keys")) or ["rail", "roadmap"]}


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse(text: str) -> tuple[dict[str, dict], list[str]]:
    """The first table whose header has the four columns; everything else in the file is prose."""
    items: dict[str, dict] = {}
    problems: list[str] = []
    header: list[str] | None = None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            if header is not None and items:
                break
            continue
        cells = [c.lower() for c in _cells(line)]
        if header is None:
            if all(c in cells for c in COLUMNS):
                header = cells
            continue
        if set(line.replace("|", "").strip()) <= set("-: "):
            continue   # the separator row
        row = dict(zip(header, _cells(line)))
        rid = row.get("id", "").strip().lower()
        if not rid:
            problems.append(f"line {n} has no id")
            continue
        if rid in items:
            problems.append(f"line {n} names {rid} twice")
            continue
        status = row.get("status", "").strip().lower()
        if status not in STATUSES:
            problems.append(f"line {n}: status `{status}` of {rid} is not one of {', '.join(STATUSES)}")
        try:
            order = int(row.get("order", "").strip())
        except ValueError:
            order = None
            problems.append(f"line {n}: order of {rid} is not an integer")
        groups = [g.strip() for g in row.get("groups", "").split(",") if g.strip()]
        items[rid] = {"title": row.get("title", ""), "status": status, "order": order, "line": n, "groups": groups}
    if header is None:
        problems.append("no table with the columns " + ", ".join(COLUMNS))
    return items, problems


def load(root: Path, cfg: dict) -> tuple[dict[str, dict], list[str]] | None:
    """The rails, or None when the project keeps none (the gate is then off)."""
    p = lib.artifact_root(root) / config(cfg)["file"]
    if not p.is_file():
        return None
    return parse(p.read_text(encoding="utf-8", errors="replace"))


def ordered(items: dict[str, dict]) -> list[tuple[str, dict]]:
    return sorted(items.items(), key=lambda kv: (kv[1]["order"] is None, kv[1]["order"] or 0, kv[1]["line"]))


def rail_ids(unit: dict, keys: list[str]) -> list[str]:
    """The rail ids a unit names: `rail: <id>`, or the anchor of `roadmap: <doc>#<id>`."""
    out = []
    for k in keys:
        for v in lib.as_list(unit.get(k)):
            v = str(v).strip()
            v = v.rsplit("#", 1)[1] if "#" in v else v
            v = v.strip().lower()
            if v and v not in out:
                out.append(v)
    return out


def rails_of(unit: dict, keys: list[str], items: dict[str, dict]) -> list[str]:
    """The rails a unit is on, in this order:

    1. the ids its first key (`rail:`) names, always, known or not;
    2. the ids the other keys (`roadmap:`) name, when at least one is a known rail: a roadmap anchor
       links a document section, and a section that is not a rail declares nothing;
    3. every rail whose optional `groups` column claims the unit's `group:` (globs);
    4. whatever the other keys named, so an unknown anchor is still reported.
    """
    declared = rail_ids(unit, keys[:1])
    if declared:
        return declared
    hints = rail_ids(unit, keys[1:])
    if any(h in items for h in hints):
        return [h for h in hints if h in items]
    group = str(unit.get("group") or "").strip()
    grouped = [rid for rid, it in items.items() if group and lib.matches_any(group, it.get("groups") or [])]
    return grouped or hints


def is_open(unit: dict, cfg: dict) -> bool:
    status = str(unit.get("status", "")).strip()
    return status not in lib.as_list(cfg.get("done_statuses")) and status not in lib.TERMINAL_STATUSES


def check(root: Path, cfg: dict, units: dict[str, dict], changed: set[str] | None, only_changed: bool = False) -> list[Finding]:
    """`only_changed` (at commit): judge only the units in the change set; the backlog is `--all`'s."""
    rc = config(cfg)
    loaded = load(root, cfg)
    if loaded is None:
        return []
    items, problems = loaded
    f = rc["file"]
    out = [Finding("rails", "warn", f"{f}: {p}", path=f, override=f"the owner fixes {f}") for p in problems]
    for uid, u in units.items():
        if not is_open(u, cfg) or (only_changed and (changed is None or u["_path"] not in changed)):
            continue
        level = "block" if rc["required"] and changed is not None and u["_path"] in changed else "warn"
        why = off_road(u, rc["keys"], items)
        if why is None:
            continue
        reason, closed = why
        if closed:
            out.append(Finding("rails", "warn", f"unit {uid} {reason}", path=u["_path"],
                               override=f"move the unit to an open rail, close the unit, or ask the owner to reopen {closed}"))
        else:
            out.append(Finding("rails", level, f"unit {uid} {reason}" + (f" from {f}" if reason == NO_RAIL else ""), path=u["_path"],
                               override=OVERRIDE.format(file=f)))
    return out


NO_RAIL = "names no rail"


def off_road(unit: dict, keys: list[str], items: dict[str, dict]) -> tuple[str, str | None] | None:
    """Why an open unit is off the road, or None when it is on it: (reason, the closed rail it is on, or None).
    `check` words its findings from it and `charter next --json` lists it (0.4.13)."""
    ids = rails_of(unit, keys, items)
    known = [i for i in ids if i in items]
    if not ids:
        return NO_RAIL, None
    if not known:
        return f"names unknown rail {', '.join(ids)}", None
    if all(items[i]["status"] in CLOSED for i in known):
        return f"is open, and its rail {known[0]} is {items[known[0]]['status']}", known[0]
    return None


def synth_lines(root: Path, cfg: dict, units: dict[str, dict], state_of) -> list[str]:
    """The Rails and Off-the-rails sections of the progress synthesis, or nothing without a rails file."""
    loaded = load(root, cfg)
    if loaded is None:
        return []
    items, _ = loaded
    rc = config(cfg)
    f = rc["file"]
    L = ["## Rails"]
    for rid, it in ordered(items):
        citing = [uid for uid, u in units.items() if rid in rails_of(u, rc["keys"], items)]
        summary = ", ".join(f"{uid} ({state_of(uid)})" for uid in citing) or "no unit cites it"
        L.append(f"- {rid} — {it['title']} [{it['status']}]: {summary} ({f})")
    if not items:
        L.append(f"- none ({f})")
    L += ["", "## Off the rails"]
    off = [(uid, u) for uid, u in units.items() if is_open(u, cfg) and not any(i in items for i in rails_of(u, rc["keys"], items))]
    L += [f"- {uid} — {u.get('title', '')} [{u.get('status')}] ({u['_path']})" for uid, u in off] or [f"- none ({f})"]
    return L + [""]


# ---------------------------------------------------------------- depends_on (0.4.32)
DEPENDS_KEY = "depends_on"


def _resolver(units: dict[str, dict]):
    """A unit is named by its id or by its file's stem, as `charter unit start` finds it."""
    stems = {Path(str(u.get("_path", ""))).stem: uid for uid, u in units.items()}
    return lambda ref: ref if ref in units else stems.get(ref)


def _rings(edges: dict[str, list[str]]) -> list[list[str]]:
    """One ring per strongly connected component of more than one unit (Tarjan, iterative): the shortest path from the
    component's smallest id back to it. Linear in the edges, so a large backlog costs nothing."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on, stack, comps = set(), [], []
    for root in sorted(edges):
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index[v] = low[v] = len(index)
                stack.append(v)
                on.add(v)
            nbrs = edges.get(v, [])
            if i < len(nbrs):
                work.append((v, i + 1))
                w = nbrs[i]
                if w not in index:
                    work.append((w, 0))
                elif w in on:
                    low[v] = min(low[v], index[w])
                continue
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    comps.append(set(comp))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
    rings = []
    for comp in comps:
        s = min(comp)
        prev, frontier = {s: None}, [s]
        while frontier and s not in [w for v in frontier for w in edges.get(v, [])]:
            nxt = []
            for v in frontier:
                for w in edges.get(v, []):
                    if w in comp and w not in prev:
                        prev[w] = v
                        nxt.append(w)
            frontier = nxt
        last = next(v for v in frontier if s in edges.get(v, []))
        ring = [last]
        while prev[ring[-1]] is not None:
            ring.append(prev[ring[-1]])
        rings.append(ring[::-1])
    return sorted(rings)


def dependency_problems(units: dict[str, dict], cfg: dict, items: dict[str, dict] | None = None,
                        keys: list[str] | None = None) -> list[dict]:
    """What is wrong with the open units' `depends_on:`, as records a tool reads (`charter next --json`) and
    `check_dependencies` words. Nothing in charter read the key before 0.4.32 (BMAD v7 watch, K3): in tele-claude a unit
    named its dependency by a short id that matched no unit, and a two-unit cycle was caught only by a reader.

    - `unknown`: an open unit names an id that is no unit's id or file stem; `hint` is the one unit whose id starts
      with it, when exactly one does;
    - `cycle`: open units that depend on each other in a ring (`cycle` lists them, the first again at the end), so
      none of them can start first;
    - `later_rail`: with rails, an open unit depends on an open unit whose rail comes later on the road.
    Warnings only: a gate that refuses on the road's structure is the owner's to add."""
    resolve = _resolver(units)
    open_ids = {uid for uid, u in units.items() if is_open(u, cfg)}
    out: list[dict] = []
    edges: dict[str, list[str]] = {}
    for uid in sorted(open_ids):
        u = units[uid]
        for ref in lib.as_list(u.get(DEPENDS_KEY)):
            ref = ref.strip()
            target = resolve(ref)
            if target is None:
                near = [x for x in units if x.startswith(ref)] if ref else []
                out.append({"kind": "unknown", "id": uid, "path": u["_path"], "depends_on": ref,
                            "hint": near[0] if len(near) == 1 else None})
            elif target in open_ids and target != uid:
                edges.setdefault(uid, []).append(target)
            elif target == uid:
                out.append({"kind": "cycle", "id": uid, "path": u["_path"], "cycle": [uid, uid]})
    for ring in _rings(edges):
        out.append({"kind": "cycle", "id": ring[0], "path": units[ring[0]]["_path"], "cycle": [*ring, ring[0]]})
    if items:
        keys = keys or config(cfg)["keys"]

        def first(uid):
            orders = [items[r]["order"] for r in rails_of(units[uid], keys, items)
                      if r in items and items[r]["status"] not in CLOSED and items[r]["order"] is not None]
            return min(orders) if orders else None
        for uid, deps in sorted(edges.items()):
            mine = first(uid)
            for dep in deps:
                theirs = first(dep)
                if mine is not None and theirs is not None and theirs > mine:
                    out.append({"kind": "later_rail", "id": uid, "path": units[uid]["_path"], "depends_on": dep,
                                "rail_order": mine, "dependency_rail_order": theirs})
    return out


def dependency_message(p: dict) -> tuple[str, str]:
    """(message, override) for one record of `dependency_problems`."""
    if p["kind"] == "unknown":
        hint = f"; did you mean {p['hint']}?" if p.get("hint") else ""
        return (f"unit {p['id']} depends on `{p['depends_on']}`, which is no unit's id or file stem{hint}",
                f"name the unit by its full id in `{DEPENDS_KEY}:`" + (f" ({p['hint']})" if p.get("hint") else ", or remove the entry"))
    if p["kind"] == "cycle":
        return (f"units {' -> '.join(p['cycle'])} depend on each other in a cycle, so none of them can start first",
                f"remove one `{DEPENDS_KEY}:` entry of the ring")
    return (f"unit {p['id']} depends on {p['depends_on']}, whose rail comes later on the road (order {p['dependency_rail_order']} "
            f"after {p['rail_order']})", f"move one of the two units to another rail, or drop the dependency")


def check_dependencies(root: Path, cfg: dict, units: dict[str, dict], changed: set[str] | None = None,
                       only_changed: bool = False) -> list[Finding]:
    """`charter check --rails` reports `dependency_problems` as warnings, with or without charter/rails.md. With
    `only_changed` (at commit), only the problems of a unit in the change set, so the backlog warns in `--all`."""
    loaded = load(root, cfg)
    items = loaded[0] if loaded is not None else None
    out = []
    for p in dependency_problems(units, cfg, items):
        members = p.get("cycle") or [p["id"]]
        if only_changed and not any(units[m]["_path"] in (changed or set()) for m in members):
            continue
        msg, override = dependency_message(p)
        out.append(Finding("rails", "warn", msg, path=p["path"], override=override))
    return out
