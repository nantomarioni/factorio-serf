"""How a base is laid out, one choice per planet: it decides where a new factory goes, where its inputs come from and
which folder of the blueprint library fits. Set by the player ("@serf layout main bus") or by the serf after asking
once; kept per world (29 Dec 2026: the player wanted the serf to know the usual layouts and to choose per base, not
anew for every task)."""
from __future__ import annotations

import json
import re
from pathlib import Path

ALL = {
    "starter": ("Starter base", "what the first hours need, close together. New machines go right beside what feeds them, in short "
                "rows. Keep it small and easy to pull down: no long belts, nothing sized for later, and leave a clear strip of ground "
                "on one side for the base that replaces it."),
    "main bus": ("Main bus", "parallel belts of raw items (plates, circuits only if the bus already carries them) run one way through "
                 "the base, in groups of lanes with free columns between. Every factory stands to the side of the bus, at right "
                 "angles to it, takes its inputs off with splitters (tap) and makes the rest itself. Leave the ground ahead of the "
                 "bus's end free, and 2 to 4 free rows between factories. Only what many factories need goes back onto the bus."),
    "independent": ("Independent sites", "every product has a site of its own, near its ore or fruit where that helps, with its own smelting and its "
                    "own way in for raw items. Sites share nothing but power and the belts or trains that bring raw items. Leave room "
                    "around each to double it."),
    "city block": ("City blocks", "the map is a grid of equal tiles with rails or roads around each. One factory per tile (or a "
                   "few whole tiles side by side), entirely inside it: nothing of it, belts and poles included, may touch or cross the "
                   "rails. Items come and go only through that tile's stations. Ask for the tile size and which tile when you can't "
                   "see it. Rails, signals and stations are the player's to place."),
}
WORDS = {"starter base": "starter", "bus": "main bus", "mainbus": "main bus", "independent site": "independent",
         "independent sites": "independent", "sites": "independent", "city blocks": "city block", "cityblock": "city block",
         "blocks": "city block", "rail grid": "city block"}
FOLDER = {"main bus": "main bus", "city blocks": "city block", "city block": "city block", "starter base": "starter", "starter": "starter",
          "independent sites": "independent", "independent": "independent"}
COMMAND = re.compile(r"(?:set\s+(?:the\s+)?|use\s+(?:the\s+)?)?(?:base\s+)?layout(?:\s*[:=]|\s+is|\s+to)?\s*(.*?)\W*", re.I | re.S)


def name_of(text: str) -> str | None:
    t = " ".join(str(text or "").lower().replace("-", " ").split())
    t = WORDS.get(t, t)
    return t if t in ALL else None


def fits(folder: str, layout: str | None) -> bool:
    """May a design from this folder be used in a base laid out so? (A folder that isn't about one layout always fits.)"""
    kind = FOLDER.get(folder.split(" / ")[0].strip().lower())
    return kind is None or layout is None or kind == layout


class Layouts:
    def __init__(self, path: Path | None = None):
        self.path, self.by = path, {}

    def load(self) -> None:
        try:
            d = json.loads(self.path.read_text()) if self.path else {}
            self.by = {str(k): v for k, v in d.items() if v in ALL} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.by = {}

    def of(self, planet: str) -> str | None:
        return self.by.get(planet)

    def put(self, planet: str, layout: str | None) -> None:
        if layout:
            self.by[planet] = layout
        else:
            self.by.pop(planet, None)
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.by, indent=1))
            tmp.replace(self.path)

    def command(self, text: str, planet: str) -> str | None:
        """"layout", "layout main bus", "layout none": does it and returns the reply; None when the line is something else."""
        m = COMMAND.fullmatch(re.sub(r"^\s*@\S+[\s,:]*", "", text).strip())
        if not m:
            return None
        what = m.group(1).strip()
        names = ", ".join(ALL)
        if not what or what == "?":
            now = self.of(planet)
            return (f"{planet}'s base: " + (ALL[now][0].lower() if now else "no layout set, I'll ask when it matters")
                    + f". To change it: layout {names}, or none")
        if what.lower() in ("none", "off", "no"):
            self.put(planet, None)
            return f"ok, no fixed layout on {planet}"
        n = name_of(what)
        if not n:  # ("layout the new factory over there" is an order)
            return None
        self.put(planet, n)
        return f"ok, {planet}'s base is laid out as: {ALL[n][0].lower()}. It holds for everything I build there from now on"

    def prompt(self, planet: str) -> str:
        n = self.of(planet)
        if n:
            return (f"LAYOUT OF THE BASE ON {planet.upper()}: {ALL[n][0]}. It holds for every factory built there: {ALL[n][1]} Repairs and "
                    "changes to what stands stay as they are.\n\n")
        return (f"The base on {planet} has no layout set. It only matters when this order builds a whole new factory or production "
                "site. Then: if the player's words or the agreed plan name one, or a registered bus stands there, record it with "
                "set_layout and say so in a short line (they change it with \"layout ...\"). If not, ask once with ask_player which one "
                "this base follows (starter, main bus, independent sites, city blocks), your pick first, and record the answer. A few "
                "belts side by side aren't a main bus: never record a guess. For anything else say nothing about it.\n\n")
