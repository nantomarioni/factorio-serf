"""Inserters that reach further: with the mod "Bob's Adjustable Inserters" (bobinserters) a player can set where any
inserter takes from and drops, up to 3 tiles out, as far as its techs are researched. A fast inserter set to 2 tiles
does what a long-handed one does, twice as fast, so the serf builds that instead (the player's request, 27 Dec 2026).

Only what the player could set in that mod's window is used: the reach and the directions the techs allow. The
positions go onto the ghosts through the serf mod's `eval` op, so this needs RCON (a server's serf).
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

log = logging.getLogger("jev.reach")

DIRS = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
LONG = "long-handed-inserter"
INSERTERS = {"burner-inserter", "inserter", "fast-inserter", LONG, "bulk-inserter", "stack-inserter"}
FAR = 0.2  # past the middle of the drop tile: a belt's far lane, where the game's own inserters drop

READ = """
if not remote.interfaces.bobinserters then return { mod = false } end
local f = storage.agents[A.agent].char.force
local function t(n) return f.technologies[n] ~= nil and f.technologies[n].researched end
local set = {}
for _, n in pairs(A.names) do
  local p = prototypes.entity[n]
  if p and p.type == "inserter" and p.allow_custom_vectors then set[#set + 1] = n end
end
return { mod = true, long1 = t("bob-long-inserters-1"), long2 = t("bob-long-inserters-2"),
  more1 = t("bob-more-inserters-1"), more2 = t("bob-more-inserters-2"), names = set,
  fast = f.recipes["fast-inserter"] ~= nil and f.recipes["fast-inserter"].enabled }
"""

# Ghosts, and what this serf built; an inserter somebody else set up keeps its settings.
SET = """
local a = storage.agents[A.agent]
local s, n = a.char.surface, 0
for _, w in pairs(A.set) do
  local at = { x = w.x, y = w.y }
  local e = s.find_entity(w.name, at)
  if e and not (e.unit_number and storage.built_by[e.unit_number] == a.name) then e = nil end
  if not e then
    e = s.find_entities_filtered { ghost_name = w.name, position = at, radius = 0.4, force = a.char.force }[1]
  end
  if e then
    e.pickup_position = { w.x + w.pk[1], w.y + w.pk[2] }
    e.drop_position = { w.x + w.dp[1], w.y + w.dp[2] }
    n = n + 1
  end
end
return n
"""


def _tile(p) -> tuple[int, int]:
    return math.floor(float(p[0])), math.floor(float(p[1]))


def _sign(v: float) -> int:
    return (v > 0) - (v < 0)


def _facing(o: tuple[int, int]) -> str:
    """The side an offset lies on (the longer way for a diagonal)."""
    if abs(o[0]) > abs(o[1]):
        return "east" if o[0] > 0 else "west"
    return "south" if o[1] > 0 else "north"


@dataclass
class Reach:
    tiles: int = 1  # how far an adjustable inserter reaches (1: the mod isn't there, or nothing is researched)
    diagonal: bool = False
    anywhere: bool = False
    names: set = field(default_factory=set)  # the inserters that can be set
    fast: bool = False  # fast inserters can be made
    read_t: float = 0.0

    @property
    def on(self) -> bool:
        return self.tiles > 1 and "fast-inserter" in self.names

    def allows(self, o: tuple[int, int]) -> bool:
        ax, ay = abs(o[0]), abs(o[1])
        if not 0 < max(ax, ay) <= self.tiles:
            return False
        return ax == 0 or ay == 0 or self.anywhere or (self.diagonal and ax == ay)

    def words(self) -> str:
        """For the planner's order message."""
        if not self.on:
            return ""
        where = ("any tile" if self.anywhere else "a tile straight out or exactly diagonal" if self.diagonal
                 else "a tile straight out")
        return (f"Inserters here can be set to reach further (a mod): a fast-inserter or bulk-inserter takes from and drops "
                f"onto {where}, up to {self.tiles} away. In place and ghosts steps give both tiles, pickup=[x,y] and "
                "drop=[x,y] (and no direction). Never plan a long-handed-inserter: a fast-inserter with the same two tiles "
                "is twice as fast (the long ones in built-in blocks are swapped by themselves; to swap standing ones: "
                "upgrade into=fast-inserter only=long-handed-inserter, they keep their reach). Keep layouts simple: "
                "straight across, e.g. two input belts side by side along a row of machines, the near one taken with a "
                "normal inserter and the far one with pickup 2 tiles out.")

    def fit(self, e: dict) -> tuple[dict, str | None]:
        """A layout entry as it can be built: {name, x, y, direction, _set?}, where _set is its pickup and drop as offsets
        from its middle when the inserter's own aren't those; and what's wrong with it, if anything."""
        name = e.get("name")
        if not self.on or name not in INSERTERS:
            return e, None
        pk, dp = e.get("pickup"), e.get("drop")
        d = e.get("direction")
        native = 2 if name == LONG else 1
        at = _tile((e["x"], e["y"]))
        lane = None  # the exact spot in the drop tile, when a copied inserter has one
        if dp:
            lane = tuple(float(v) - math.floor(float(v)) - 0.5 for v in dp)
        if pk or dp:
            po = tuple(a - b for a, b in zip(_tile(pk), at)) if pk else None
            do = tuple(a - b for a, b in zip(_tile(dp), at)) if dp else None
            if not (po and do):  # one side named: the inserter's own reach that way (it may name a machine's middle)
                f = _facing(po or do)
                d = f if po else {"north": "south", "south": "north", "east": "west", "west": "east"}[f]
                po = (DIRS[d][0] * native, DIRS[d][1] * native)
                do = (-po[0], -po[1])
        elif d in DIRS:
            po = (DIRS[d][0] * native, DIRS[d][1] * native)
            do = (-po[0], -po[1])
        else:
            return e, None
        q = {k: v for k, v in e.items() if k not in ("pickup", "drop", "_set")}
        if name == LONG and self.fast:
            q["name"], native = "fast-inserter", 1
        q["direction"] = _facing(po)
        far = tuple(_sign(v) * FAR for v in do)
        exact = lane is not None and 0.05 < max(abs(lane[0]), abs(lane[1])) < 0.35 and \
            max(abs(lane[0] - far[0]), abs(lane[1] - far[1])) > 0.1
        if max(map(abs, po)) == native and 0 in po and do == (-po[0], -po[1]) and not exact:
            return q, None  # what this inserter does by itself
        if q["name"] not in self.names:
            return e, (f"{name} at {e['x']:g},{e['y']:g} can't take from {po[0]:+d},{po[1]:+d} and drop at "
                       f"{do[0]:+d},{do[1]:+d} (tiles from it): it moves straight across, {native} tile"
                       f"{'s' if native > 1 else ''} each way")
        bad = [o for o in (po, do) if not self.allows(o)]
        if bad:
            return e, (f"{name} at {e['x']:g},{e['y']:g} can't reach {bad[0][0]:+d},{bad[0][1]:+d} (tiles from it): with "
                       f"what's researched it's up to {self.tiles} tiles, "
                       + ("straight or exactly diagonal" if self.diagonal else "straight only"))
        off = lane if exact else far
        q["_set"] = {"pk": [float(po[0]), float(po[1])], "dp": [round(do[0] + off[0], 3), round(do[1] + off[1], 3)]}
        return q, None

    def fit_all(self, ents: list[dict]) -> tuple[list[dict], list[str]]:
        out, wrong = [], []
        for e in ents:
            q, w = self.fit(e)
            out.append(q)
            if w:
                wrong.append(w)
        return out, wrong

    def needs(self, need: dict) -> dict:
        """Items to stock, with the swap to fast inserters."""
        if self.on and self.fast and need.get(LONG):
            need = dict(need)
            need["fast-inserter"] = need.get("fast-inserter", 0) + need.pop(LONG)
        return need


def moved(e: dict, dx: float, dy: float) -> dict:
    """A layout entry shifted, with the tiles it names."""
    q = {**e, "x": float(e["x"]) + dx, "y": float(e["y"]) + dy}
    for k in ("pickup", "drop"):
        if isinstance(e.get(k), (list, tuple)):
            q[k] = [float(e[k][0]) + dx, float(e[k][1]) + dy]
    return q


async def read(game, old: Reach | None = None, every: float = 120) -> Reach:
    """What this game's inserters can do for the serf's force now (techs change it: read again every 2 minutes)."""
    if old and time.time() - old.read_t < every:
        return old
    if not hasattr(getattr(game, "crew", None), "rcon"):
        return Reach(read_t=time.time())
    try:
        from .gamestate import look
        d = await look(game, READ, agent=game.name, names=sorted(INSERTERS))
    except Exception as e:  # noqa: BLE001  (the serf is dead or away: keep what was known)
        log.warning("couldn't read the inserters' reach: %r", e)
        return old or Reach()
    if not d.get("mod"):
        return Reach(read_t=time.time())
    tiles = 3 if d.get("long2") else 2 if d.get("long1") else 1
    return Reach(tiles, bool(d.get("more1")), bool(d.get("more2")), set(d.get("names") or []), bool(d.get("fast")),
                 time.time())


async def apply(game, ents: list[dict]) -> int:
    """Set the fitted entries' pickup and drop on their ghosts (or on what the serf built there)."""
    todo = [{"name": e["name"], "x": e["x"], "y": e["y"], **e["_set"]} for e in ents if e.get("_set")]
    if not todo:
        return 0
    from .gamestate import look
    n = 0
    for i in range(0, len(todo), 60):
        n += int(await look(game, SET, agent=game.name, set=todo[i:i + 60]) or 0)
    return n
