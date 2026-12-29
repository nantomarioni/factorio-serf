"""Build plans the player and the Ask window work out together, before anything is built: what comes from where, what
goes where, what's left for later. A finished one becomes a project that builds it stage by stage (28 Dec 2026: most of
what went wrong in the first factories was decided in the middle of building them)."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

KEEP = 30

_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string", "description": "e.g. 'Utility science, 60/min'"},
    "goal": {"type": "string", "description": "what it makes, how much per minute, and where that goes"},
    "planet": {"type": "string"},
    "place": {"type": "string", "description": "the ground it stands on, with [gps=x,y,planet] corners, and where belts "
                                               "and pipes come in and go out"},
    "takes": {**_LIST, "description": "each input: item, amount per minute, the exact place it's taken from, and how"},
    "gives": {**_LIST, "description": "each product and side product: item, amount per minute, where it goes"},
    "power": {"type": "string", "description": "how much it needs, and where from"},
    "stages": {"type": "array", "description": "in the order they're built; each one works and can be checked before the "
               "next starts", "items": {"type": "object", "properties": {
                   "title": {"type": "string"},
                   "build": {"type": "string", "description": "machines with counts, recipes and modules (whole numbers)"},
                   "check": {"type": "string", "description": "what must be true in the game for it to be done"}},
                   "required": ["title", "build", "check"]}},
    "decisions": {**_LIST, "description": "what the player settled, one line each"},
    "later": {**_LIST, "description": "what is left for later on purpose, and what it limits until then"},
    "ready": {"type": "boolean", "description": "true only when nothing is open any more: the player is then asked whether "
                                                "to build it"}},
    "required": ["title", "goal", "stages"]}


def words(p: dict) -> str:
    out = [f"PLAN: {p['title']}", p["goal"]]
    if p.get("place"):
        out.append(f"Place: {p['place']}")
    for k, name in (("takes", "Takes"), ("gives", "Gives")):
        if p.get(k):
            out += [f"{name}:"] + [f"- {x}" for x in p[k]]
    if p.get("power"):
        out.append(f"Power: {p['power']}")
    for i, s in enumerate(p["stages"], 1):
        out += [f"Stage {i}: {s['title']}", f"  Build: {s['build']}", f"  Done when: {s['check']}"]
    for k, name in (("decisions", "Decided"), ("later", "Left for later")):
        if p.get(k):
            out += [f"{name}:"] + [f"- {x}" for x in p[k]]
    return "\n".join(out)


def pages(text: str, most: int) -> list[str]:
    """The text in pieces of at most `most` bytes, cut between lines: a window's message has a limit."""
    out = [""]
    for line in text.split("\n"):
        if out[-1] and len((out[-1] + "\n" + line).encode()) > most:
            out.append("")
        out[-1] += ("\n" if out[-1] else "") + line
    return out


def for_project(plan: str, speaker: str, only: bool, show: bool = False) -> str:
    """For the project manager."""
    return (f"\nTHE AGREED PLAN. {speaker} worked this out before anything was built, and it settles what is built, where "
            "every input comes from and where everything goes. It goes before your own ideas above.\n"
            "- Build its stages in order, one at a time. A stage is done when its check holds in the game; look before you "
            "start the next. One order may cover a stage, or a part of a big one.\n"
            "- Put the plan's places, counts and sources into your orders as they are.\n"
            "- Don't reopen what was decided. What's left for later is a known limit: don't work on it, don't ask about it, "
            "and don't count it as a problem.\n"
            f"- When something can't be built as planned, ask {speaker} with ask_player, with the ways out as options. "
            "Don't pick another design yourself. How belts run inside the planned place is up to you.\n"
            + (f"- {speaker} WANTS TO SEE EACH STAGE BEFORE IT'S BUILT. For a stage that builds machines, first give the order "
               "\"Show first, don't build: <the stage>\": the serf works the layout out, tests it in its sandbox and tells you the "
               f"proposal's design id and place. Then ask {speaker} with ask_player and design=that id: \"Build it\" (recommended) or what "
               "to change. Only after a yes order \"Build library design #<id> with its middle at x,y, facing <direction>, and connect "
               "it\". They may have changed it by hand in the sandbox: it's built as it is there.\n" if show else "")
            + ("- Build ONLY STAGE 1. When its check holds, finish with done=true and say that the next stages wait.\n" if only
               else "") + "\n" + plan + "\n")


def for_order(plan: str) -> str:
    """For the planner of one of its orders."""
    return ("This order is one piece of a plan the player agreed to. The plan is here so your piece fits the rest: do what "
            "the order asks and nothing else of it.\n<plan>\n" + plan + "\n</plan>\n\n")


class Plans:
    """The plans by the chat they were made in, kept in one file per world."""

    def __init__(self, path: Path | None = None):
        self.path, self.by = path, {}

    def load(self) -> None:
        try:
            d = json.loads(self.path.read_text()) if self.path else {}
            self.by = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.by = {}

    def save(self) -> None:
        for k in sorted(self.by, key=lambda k: self.by[k].get("t", 0))[:-KEEP]:
            del self.by[k]
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.by, indent=1))
            tmp.replace(self.path)

    def of(self, player: str, chat: str) -> dict | None:
        return self.by.get(f"{player}/{chat}")

    def put(self, player: str, chat: str, args: dict) -> dict:
        """Raises ValueError with what's wrong."""
        def text(v, n=1200):
            t = " ".join(str(v or "").split())
            if len(t) > n:  # (cut off, it would be built from half a sentence)
                raise ValueError(f"too long, {len(t)} characters and at most {n}: \"{t[:60]}...\"")
            return t

        def lines(v):
            return [t for x in (v if isinstance(v, list) else []) if (t := text(x, 600))][:25]
        stages = [{k: re.sub(r"^(?:stage\s*)?\d+\s*[.:)]\s*", "", text(s.get(k), 200), flags=re.I) if k == "title" else text(s.get(k), 1800) for k in ("title", "build", "check")} for s in args.get("stages") or []
                  if isinstance(s, dict)][:12]
        if not text(args.get("title")) or not text(args.get("goal")):
            raise ValueError("a plan needs a title and a goal")
        if not stages or not all(all(s.values()) for s in stages):
            raise ValueError("a plan needs stages, each with title, build and check")
        p = {"title": text(args["title"], 90), "goal": text(args["goal"]), "planet": text(args.get("planet"), 60),
             "place": text(args.get("place")), "power": text(args.get("power")), "stages": stages,
             **{k: lines(args.get(k)) for k in ("takes", "gives", "decisions", "later")},
             "ready": args.get("ready") is True, "t": time.time()}
        self.by[f"{player}/{chat}"] = p
        self.save()
        return p
