"""How much the serf does without being told. Focused: what it was asked and nothing else. Independent: it also looks
after the base (refuels, restocks, repairs, keeps the labs busy) and a project works on whatever holds its goal back.
Added 27 Dec 2026: asked for a purple science factory, it built one and then spent hours on fruit, iron, generators and
the research queue. What code does by itself is switched off in code; what the planners decide, they're told."""
from __future__ import annotations

import re

COMMAND = re.compile(r"(?:(?:set|switch to|go|be|stay|use)\s+)?(?:mode\s+)?(?:to\s+)?"
                     r"(focus|focused|independent)(?:\s+mode)?\W*")
RESEARCH = re.compile(r"\b(research\w*|tech(s|nology|nologies)?)\b", re.I)

WORDS = {False: "focused: only what you ask, no side jobs", True: "independent: I also look after the base"}

PROJECT = """
FOCUSED MODE. {speaker} wants {name} to work on the goal and nothing else. This overrides everything above and any \
older note in the journal:
- Order only work on the thing the goal names: building it, connecting its inputs to what the base already supplies, \
taking its output away, and fixing or balancing its own machines.
- Everything else in the base is off limits, also when it's broken, starved or idle, and also when it limits the \
goal: mines, farms, smelting, power, fuel, other production lines, storage, labs, and any research. Making more of an \
input the base is short of counts as that too, unless the goal's own words ask for it.
- When something off limits holds the goal back, tell {speaker} once with say: what is missing, how much, and the job \
you'd suggest. Then carry on with the rest of the goal. Do that job only if {speaker} asks for it in chat; one yes \
covers that one job.
- When all of the goal's own work is built and works on the inputs it gets, finish with done=true, and list in the \
summary what the base must supply for the full rate. Don't look for more to do.
- When you can't go on without an answer, wait; you get your turn as soon as a player says something.
- In every order, name what to build or change and say to touch nothing else.
"""

PLAN = ("FOCUSED MODE: plan only what the order asks for, and what that build itself needs to work. Repair, refuel, "
        "extend or research nothing else, even if it's broken or limits the result: name it in one short say line and "
        "leave it to the player. The actor doesn't refuel or repair other things by itself now either.\n\n")


def may_research(texts, tech: str = "") -> bool:
    """Did the player's own words ask for research (or name this tech)?"""
    name = tech.replace("-", " ").strip().lower()
    return any(RESEARCH.search(t or "") or (name and name in (t or "").replace("-", " ").lower()) for t in texts)


def near_plan(plan: dict, at, reach: float = 4) -> bool:
    """Is this spot part of what the plan built (a step names a place within `reach` tiles of it)?"""
    def spots(v):
        if isinstance(v, dict):
            if isinstance(v.get("x"), (int, float)) and isinstance(v.get("y"), (int, float)):
                yield v["x"], v["y"]
            for w in v.values():
                yield from spots(w)
        elif isinstance(v, (list, tuple)):
            if len(v) == 2 and all(isinstance(n, (int, float)) for n in v):
                yield tuple(v)
            else:
                for w in v:
                    yield from spots(w)
    return any(abs(x - at[0]) <= reach and abs(y - at[1]) <= reach for x, y in spots(plan.get("steps") or []))
