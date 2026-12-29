"""The serf's blueprint library (the mod's scripts/library.lua): designs the player made or approved, in folders and
with tags. The planner sees a short list of what fits the order, tries one out at a spot (every piece where it would
stand, where its belts begin and end, what's in the way) and builds it exactly as drawn with a stamp step."""
from __future__ import annotations

import json
import re
import time

from .library import lib_dir

SHOWN = 30
BELTS = {"transport-belt", "underground-belt", "splitter"}
VEC = {0: (0, -1), 4: (1, 0), 8: (0, 1), 12: (-1, 0)}
SIDE = {0: "north", 4: "east", 8: "south", 12: "west"}
# trains: what goes where is the player's layout, and the serf has never been tried with rails
RAILS = re.compile(r"rail|^train-stop$|locomotive|wagon")

HOW = ("The player's blueprint library. These designs come first: when one does what's needed, build it instead of a built-in "
       "block or a layout of your own, exactly as drawn (never change it; connect to its ends). Choose by what its name, tags "
       "and notes say it's for, and by its folder: a design from a folder for one kind of base (Main bus, City blocks) is only "
       "for a base laid out that way. try_design shows where its belts begin and end at a spot and what's in the way: use it "
       "before the step {\"do\": \"stamp\", \"design\": ID, \"x\": X, \"y\": Y, \"direction\": D} (X,Y = its middle), which also "
       "puts its modules in. If none fits, go on as usual; don't stretch one to a job it isn't for. Name the design you use "
       "in your say line.")


def kind(name: str) -> str | None:
    for k in ("underground-belt", "splitter", "transport-belt"):
        if name.endswith(k):
            return k
    return None


def has_rails(d: dict) -> bool:
    return any(RAILS.search(n) for n in d.get("by_name") or {})


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]{3,}", text.lower())} - {"the", "and", "for", "with", "from", "build"}


def score(d: dict, about: str) -> int:
    """How much of what's asked for a design speaks of: its name and tags count most."""
    want = _words(about)
    tags, by = d.get("tags") or [], d.get("by_name") or {}
    if not isinstance(tags, list):
        tags = []
    return (4 * len(want & _words(d["name"] + " " + " ".join(tags))) + 2 * len(want & _words(d["folder"] + " " + (d.get("notes") or "")))
            + len(want & _words(" ".join(by))))


def line(d: dict) -> str:
    by = d.get("by_name") if isinstance(d.get("by_name"), dict) else {}
    tags = d.get("tags") if isinstance(d.get("tags"), list) else []
    top = ", ".join(f"{n} {k}" for k, n in sorted(by.items(), key=lambda kv: -kv[1])[:5])
    return (f"#{d['id']} {d['name']} [{d['folder']}]" + (" #" + " #".join(tags) if tags else "") + f", {d['w']}x{d['h']}: {top}"
            + (f". {d['notes'][:200]}" if d.get("notes") else "")
            + (" (has rails: only the player places this one; say so and where)" if has_rails(d) else ""))


async def fetch(g) -> list[dict]:
    """The designs in the game's library; none with a mod from before it."""
    try:
        ds = (await g.call("library", timeout=20)).get("designs") or []
    except Exception:  # noqa: BLE001  (an older mod, or no answer now: it plans without them)
        return []
    return list(ds) if isinstance(ds, list) else []


def find(ds: list[dict], search: str = "", folder: str = "") -> list[dict]:
    f = folder.strip().lower()
    hits = [d for d in ds if not f or d["folder"].lower() == f or d["folder"].lower().startswith(f + " / ")]
    hits = [d for d in hits if not d.get("proposal") or f]
    if search.strip():
        hits = sorted((d for d in hits if score(d, search)), key=lambda d: -score(d, search))
    return hits


def pick(ds: list[dict], which) -> dict | None:
    """A design by its id (5, "5", "#5") or its name."""
    w = str(which or "").strip().lstrip("#")
    if re.fullmatch(r"\d+(\.0)?", w):
        return next((d for d in ds if int(d["id"]) == int(float(w))), None)
    hits = [d for d in ds if d["name"].lower() == w.lower()]
    return hits[0] if len(hits) == 1 else None


def of_step(ds: list[dict], s: dict) -> dict | None:
    """The library's design a step builds."""
    return pick(ds, s.get("design") or s.get("name")) if s.get("do") == "stamp" and not s.get("string") else None


def prompt(ds: list[dict], about: str, layout: str | None = None) -> str:
    """For the order message: every design in a small library, the likeliest of a big one."""
    from .layouts import fits
    ds = [d for d in ds if not d.get("proposal") and fits(d["folder"], layout)]
    if not ds:
        return ""
    show = ds
    if len(ds) > SHOWN:
        show = sorted(ds, key=lambda d: -score(d, about))[:SHOWN]
    more = len(ds) - len(show)
    return HOW + "\n" + "\n".join("- " + line(d) for d in show) + (
        f"\n({more} more: the designs tool searches them)" if more else "")


# ---------------------------------------------------------------------------- a design at a spot
def _tiles(p: dict) -> list[tuple[int, int]]:
    x, y = p["x"], p["y"]
    if kind(p["name"]) == "splitter":
        dx, dy = (0.5, 0) if p["dir"] in (0, 8) else (0, 0.5)
        return [(int((x - dx) // 1), int((y - dy) // 1)), (int((x + dx) // 1), int((y + dy) // 1))]
    return [(int(x // 1), int(y // 1))]


def ends(pieces: list[dict]) -> dict:
    """Where its belt lines come in and go out: {"in": [(x, y, direction)], "out": [...], "last": [...]}, tile centres. A line that
    starts where the design's own inserters fill it is no way in; one that only feeds its machines ends at a last tile."""
    belts = [p for p in pieces if kind(p["name"])]
    at = {t: i for i, p in enumerate(belts) for t in _tiles(p)}
    nxt: dict[int, set[int]] = {i: set() for i in range(len(belts))}
    fed: dict[tuple[int, int], bool] = {}
    front: list[tuple[int, tuple[int, int]]] = []
    for i, p in enumerate(belts):
        vx, vy = VEC.get(p["dir"], (0, 0))
        if p.get("io") == "input":  # its other end: the nearest exit ahead, of the same kind and way
            for n in range(1, 12):
                j = at.get((_tiles(p)[0][0] + vx * n, _tiles(p)[0][1] + vy * n))
                if j is not None and belts[j]["name"] == p["name"] and belts[j].get("io") == "output" and belts[j]["dir"] == p["dir"]:
                    nxt[i].add(j)
                    fed[_tiles(belts[j])[0]] = True
                    break
            continue
        for tx, ty in _tiles(p):
            j = at.get((tx + vx, ty + vy))
            if j is not None and j != i and (belts[j]["dir"] - p["dir"]) % 16 != 8:
                nxt[i].add(j)
                fed[(tx + vx, ty + vy)] = True
            else:
                front.append((i, (tx, ty)))
    prev: dict[int, set[int]] = {i: set() for i in nxt}
    for i, js in nxt.items():
        for j in js:
            prev[j].add(i)

    def reach(i, links):
        seen, todo = {i}, [i]
        while todo:
            for j in links[todo.pop()]:
                if j not in seen:
                    seen.add(j)
                    todo.append(j)
        return seen

    drops, picks = set(), set()
    for p in pieces:
        for key, into in (("drop", drops), ("pick", picks)):
            if p.get(key):
                j = at.get((int(p[key][0] // 1), int(p[key][1] // 1)))
                if j is not None:
                    into.add(j)
    machines = {(int(x), int(y)) for p in pieces if p.get("recipe") for x in range(int(p["x"] - 1.5), int(p["x"] + 1.5))
                for y in range(int(p["y"] - 1.5), int(p["y"] + 1.5))}
    out = {"in": [], "out": [], "last": []}
    for i, p in enumerate(belts):
        if p.get("io") == "output":
            continue
        vx, vy = VEC.get(p["dir"], (0, 0))
        for tx, ty in _tiles(p):
            # (a splitter with one side fed doesn't need the other)
            if fed.get((tx, ty)) or prev[i]:
                continue
            down = reach(i, nxt)
            if down & drops and not down & picks:
                continue  # its own product's line
            if i in drops:
                continue
            out["in"].append((tx + 0.5, ty + 0.5, SIDE.get(p["dir"], "?")))
    for i, (tx, ty) in front:
        vx, vy = VEC.get(belts[i]["dir"], (0, 0))
        if (tx + vx, ty + vy) in machines or (tx + vx, ty + vy) in at:
            continue
        up = reach(i, prev)
        if up & picks and not up & drops:
            out["last"].append((tx + 0.5, ty + 0.5, SIDE.get(belts[i]["dir"], "?")))  # it ends at its last machine
            continue
        out["out"].append((tx + 0.5, ty + 0.5, SIDE.get(belts[i]["dir"], "?")))
    return out


def as_entities(pieces: list[dict]) -> list[dict]:
    """The pieces as a ghosts step has them, for the plan checker."""
    out = []
    for p in pieces:
        e = {"name": p["name"], "x": p["x"], "y": p["y"], "direction": SIDE.get(p.get("dir", 0), "north")}
        if p.get("recipe"):
            e["recipe"] = p["recipe"]
        if p.get("io"):
            e["type"] = p["io"]
        out.append(e)
    return out


def box(pieces: list[dict]) -> tuple[float, float, float, float]:
    xs, ys = [p["x"] for p in pieces], [p["y"] for p in pieces]
    return min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2


def try_words(t: dict) -> str:
    """What the planner reads about a design at a spot."""
    ps = list(t.get("pieces") or [])
    if not ps:
        return "nothing of it could be placed there"
    x1, y1, x2, y2 = box(ps)
    e = ends(ps)
    say = lambda l: ", ".join(f"[{x:g},{y:g}] running {d}" for x, y, d in l) or "none"  # noqa: E731
    out = [f"#{t['id']} {t['name']}: {len(ps)} pieces between about {x1:g},{y1:g} and {x2:g},{y2:g}.",
           f"Belts to feed (first tile of each line that comes in): {say(e['in'])}.",
           f"Belts that leave (last tile): {say(e['out'])}."]
    if e["last"]:
        out.append(f"Belts that end after feeding its machines (nothing to connect; the last tile, if one should go on): {say(e['last'])}.")
    pipes = [p for p in ps if p["name"] in ("pipe", "pipe-to-ground", "offshore-pump")]
    if pipes:
        out.append("Pipes at: " + " ".join(f"{p['x']:g},{p['y']:g}" for p in pipes[:40]) + (" ..." if len(pipes) > 40 else "") + ".")
    poles = [p for p in ps if "pole" in p["name"] or p["name"] == "substation"]
    out.append("Power: join the grid at one of its poles, e.g. " + ", ".join(f"[{p['x']:g},{p['y']:g}]" for p in poles[:3]) + "."
               if poles else "It has no poles.")
    made = sorted({p["recipe"] for p in ps if p.get("recipe")})
    if made:
        out.append("Recipes: " + ", ".join(made) + ".")
    if t.get("locked"):
        out.append("NOT RESEARCHED yet, so it can't be built now: " + ", ".join(t["locked"]) + ".")
    bad = list(t.get("blocked") or [])
    if len(ps) < int(t.get("n") or 0):
        out.append(f"{int(t['n']) - len(ps)} of its pieces couldn't be tried out (an offshore pump needs a shore).")
    if t.get("standing"):
        out.append(f"{t['standing']} of its pieces stand there already.")
    if t.get("planned"):
        out.append(f"{t['planned']} more are planned there (ghosts of it): the same stamp step builds them.")
    swaps = list(t.get("replaces") or [])
    if swaps:
        out.append("REPLACES what stands there (the stamp step swaps it by itself, don't pick anything up first; make sure that line still runs where it should): " + "; ".join(
            f"{b['by']} at {b['x']:g},{b['y']:g} becomes {b['name']}" for b in swaps[:12]) + (f"; {len(swaps) - 12} more" if len(swaps) > 12 else "") + ".")
    out.append(("BLOCKED there, so it can't be built at this spot: " + "; ".join(
        f"{b['name']} at {b['x']:g},{b['y']:g} by {b['by']}" for b in bad[:8]) + (f"; {len(bad) - 8} more" if len(bad) > 8 else "") + ".")
        if bad else "The spot is clear (trees and rocks are cleared while building).")
    if len(ps) <= 70:
        out.append("Pieces: " + " ".join(f"{p['name']}@{p['x']:g},{p['y']:g}" + (f"/{SIDE[p['dir']][0]}" if p.get("dir") in SIDE and p["dir"] else "")
                                          for p in ps if not kind(p["name"])))
    return "\n".join(out)


# ---------------------------------------------------------------------------- a copy outside the save
async def backup(g, ds: list[dict]) -> int:
    """The library lives in the save: what changed since the last copy is copied next to the serf's own library."""
    p = lib_dir() / "designs_backup.json"
    try:
        have = json.loads(p.read_text())
    except (OSError, ValueError):
        have = {}
    n = 0
    for d in ds:
        k = str(d["id"])
        old = have.get(k)
        if old and all(old.get(f) == d.get(f) for f in ("name", "folder", "tags", "notes", "version", "tick")):
            continue
        s = (await g.call("library_get", id=d["id"], timeout=30))["string"]
        have[k] = {**{f: d.get(f) for f in ("name", "folder", "tags", "notes", "version", "tick")}, "string": s, "saved": time.time()}
        n += 1
    if n:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(have, indent=1))
        tmp.replace(p)
    return n


def outline(pieces: list[dict]) -> tuple[float, float, float, float]:
    half = [((p.get("size") or ((3, 3) if p.get("recipe") else (1, 1)))) for p in pieces]
    return (min(p["x"] - s[0] / 2 for p, s in zip(pieces, half)), min(p["y"] - s[1] / 2 for p, s in zip(pieces, half)),
            max(p["x"] + s[0] / 2 for p, s in zip(pieces, half)), max(p["y"] + s[1] / 2 for p, s in zip(pieces, half)))


# ---------------------------------------------------------------------------- what a test found (scripts/bench.lua)
def test_words(r: dict) -> str:
    dx, dy = (r.get("shift") or [0, 0])[:2]
    at = lambda q: f"[{q['x'] + dx:g},{q['y'] + dy:g}]"  # noqa: E731
    lst = lambda v: v if isinstance(v, list) else []  # noqa: E731  (an empty table comes as {})
    out = [f"Tested {r.get('seconds', 0)} s" + ("" if r.get("steady") else " (not steady yet: rates may still change)") + "."]
    if lst(r.get("missing")):
        out.append("Couldn't be placed, so not in the test: " + "; ".join(lst(r["missing"])[:8]) + ".")
    for i in lst(r.get("ins")):
        items = lst(i.get("items"))
        what = "/".join(str(x or "nothing") for x in (items if i.get("chest") or len(set(map(str, items))) > 1 else items[:1]))
        out.append(f"In {i['n']} ({'chest' if i.get('chest') else 'belt running ' + str(i.get('running'))} at {at(i)}) brought {what}"
                   + (" (a guess: nothing along it says what it carries)" if i.get("guess") else "") + ".")
    for f in lst(r.get("fluids")):
        if f.get("way") == "in":
            out.append(f"{f['fluid']} came in at {at(f)}" + ("" if f.get("connected") else ", straight into the machine: no pipe joins it") + ".")
    gives = [f"{g['name']} {g['per_min']:g}/min" + (f" (its machines could do {g['most']:g})" if g.get("most") else "") for g in lst(r.get("gives"))]
    out.append("Came out: " + (", ".join(gives) or "nothing") + ".")
    if len(lst(r.get("outs"))) > 1:
        for o in lst(r["outs"]):
            side = lst(o.get("sides"))
            what = ", ".join(f"{x['name']} {x['per_min']:g}/min" for x in lst(o.get("rates"))) or "nothing"
            out.append(f"- out {o['n']} ({'chest' if o.get('chest') else 'belt running ' + str(o.get('running'))} at {at(o)}): {what}"
                       + (f" (left side {side[0]:g}, right side {side[1]:g})" if len(side) == 2 and any(side) else "") + ".")
    out.append("Went in: " + (", ".join(f"{g['name']} {g['per_min']:g}/min" for g in lst(r.get("brings"))) or "nothing") + ".")
    for m in lst(r.get("machines"))[:12]:
        pc = m.get("percent") or {}
        rest = sorted(((v, k) for k, v in pc.items() if k != "working" and v > 5), reverse=True)[:2]
        out.append(f"{m['name']}, {m['count']} machines: working {pc.get('working', 0)}%" + "".join(f", {k.replace('_', ' ')} {v}%" for v, k in rest)
                   + (f", short of {m['waits_for']}" if m.get("waits_for") and any("shortage" in k for _, k in rest) else "") + ".")
    for d in lst(r.get("dead")):
        out.append(f"PROBLEM: {d['count']} {d['what']}, e.g. at {at(d)}.")
    out += [f"Note: {n}." for n in lst(r.get("notes"))]
    return "\n".join(out)


# ---------------------------------------------------------------------------- belts that go a long way round
def detours(pieces: list[dict], taken: set[tuple[int, int]] | None = None) -> list[str]:
    """Stretches of belt with needless turns or tiles: between two spots where something uses the belt (an inserter, a
    side-load, a splitter, an end), a clearly straighter way over free ground was open. Only lines without undergrounds
    are looked at. pieces: as `ends` takes them (dir 0/4/8/12); taken: tiles something else stands on."""
    import heapq
    belts = {_tiles(p)[0]: p for p in pieces if kind(p["name"]) == "transport-belt"}
    full = set(taken or ())
    for p in pieces:
        w, h = (3, 3) if p.get("recipe") else p.get("size") or (1, 1)
        for i in range(int(w)):
            for j in range(int(h)):
                full.add((int((p["x"] - w / 2 + i + 0.01) // 1), int((p["y"] - h / 2 + j + 0.01) // 1)))
        if kind(p["name"]) == "splitter":
            full.update(_tiles(p))
    used = {(int(p[k][0] // 1), int(p[k][1] // 1)) for p in pieces for k in ("pick", "drop") if p.get(k)}
    before: dict[tuple, list] = {}
    for t, p in belts.items():
        v = VEC.get(p["dir"])
        if v:
            before.setdefault((t[0] + v[0], t[1] + v[1]), []).append(t)
    for p in pieces:  # what isn't a plain belt but runs into one
        if kind(p["name"]) in ("splitter", "underground-belt"):
            v = VEC.get(p["dir"], (0, 0))
            for t in _tiles(p):
                used.add((t[0] + v[0], t[1] + v[1]))

    def ahead(t):
        v = VEC.get(belts[t]["dir"], (0, 0))
        n = (t[0] + v[0], t[1] + v[1])
        return n if n in belts and (belts[n]["dir"] - belts[t]["dir"]) % 16 != 8 else None

    def stop(t):
        return t in used or len(before.get(t, [])) != 1 or ahead(t) is None

    out = []
    for s in belts:
        if not stop(s) or ahead(s) is None:
            continue
        path = [s]
        while (n := ahead(path[-1])) and n not in path:
            path.append(n)
            if stop(n):
                break
        if len(path) < 5:
            continue
        a, z = path[0], path[-1]
        turns = sum(1 for p, q in zip(path, path[1:]) if belts[p]["dir"] != belts[q]["dir"])
        if turns < 2:
            continue
        free = lambda t: t not in full or t in path  # noqa: E731, B023
        x1, x2 = min(p[0] for p in path) - 1, max(p[0] for p in path) + 1
        y1, y2 = min(p[1] for p in path) - 1, max(p[1] for p in path) + 1
        goal, d0 = belts[z]["dir"], belts[a]["dir"]
        heap, best, done = [(0, 0, 0, a, d0)], None, set()
        while heap:
            c, k, n, t, d = heapq.heappop(heap)
            if (t, d) in done:
                continue
            done.add((t, d))
            if t == z and d == goal:
                best = (k, n)
                break
            v = VEC[d]
            q = (t[0] + v[0], t[1] + v[1])
            if not (x1 <= q[0] <= x2 and y1 <= q[1] <= y2) or not free(q):
                continue
            for e in VEC:
                if (e - d) % 16 != 8:
                    heapq.heappush(heap, (c + 1 + 3 * (e != d), k + (e != d), n + 1, q, e))
        if best and (turns - best[0] >= 2 or len(path) - 1 - best[1] >= 6):
            out.append(f"the belt from [{a[0] + 0.5:g},{a[1] + 0.5:g}] to [{z[0] + 0.5:g},{z[1] + 0.5:g}] takes {len(path)} tiles and {turns} turns "
                       f"where {best[1] + 1} tiles and {best[0]} turn{'' if best[0] == 1 else 's'} would do: lay it straighter")
    return out


def as_pieces(ents: list[dict]) -> list[dict]:
    """A ghosts step's entries the way `ends` and `detours` take them."""
    back = {v: k for k, v in SIDE.items()}
    out = []
    for e in ents:
        p = {"name": e["name"], "x": float(e["x"]), "y": float(e["y"]), "dir": back.get(e.get("direction") or "north", 0)}
        if e.get("recipe"):
            p["recipe"] = e["recipe"]
        if e.get("type"):
            p["io"] = e["type"]
        if "inserter" in e["name"]:
            v = VEC[p["dir"]]
            far = 2 if e["name"].startswith("long") else 1
            p["pick"] = e.get("pickup") or [p["x"] + v[0] * far, p["y"] + v[1] * far]
            p["drop"] = e.get("drop") or [p["x"] - v[0] * far, p["y"] - v[1] * far]
        else:
            from .lint import size_of
            p["size"] = size_of(e["name"], e.get("direction"))
        out.append(p)
    return out
