"""The players' standing rules for how the serf builds and works ("@serf remember: branch off belts with splitters, never
inserters"). They go into every plan, every turn of a project and the Ask window's answers, and outrank what the models
would choose and the lessons they wrote themselves. Added 28 Dec 2026: a lesson of its own had it take items off belts
with inserters, and nothing the player said outlived the task it was said in.

SERF_RULES (a JSON list, from the server's config) comes first and can't be changed in the game; the players' own live in
the library's rules.json."""
from __future__ import annotations

import json
import os
import re

from .library import lib_dir

MOST, LONGEST = 30, 400
ADD = re.compile(r"(?:please\s+)?(?:remember|new rule|rule)\s*(?:this\s*[:,]|[:,]|that\b|to\b)\s*(.+)", re.I | re.S)
SHOW = re.compile(r"(?:show\s+|list\s+)?(?:me\s+)?(?:the\s+|my\s+|your\s+)?rules\W*", re.I)
FORGET = re.compile(r"(?:forget|remove|delete)\s+rule\s+#?(\d+)\W*", re.I)


def fixed() -> list[str]:
    try:
        r = json.loads(os.environ.get("SERF_RULES") or "[]")
        return [str(x).strip() for x in r if str(x).strip()] if isinstance(r, list) else []
    except ValueError:
        return []


def own() -> list[str]:
    try:
        return [str(x) for x in json.loads((lib_dir() / "rules.json").read_text())]
    except (OSError, ValueError, TypeError):
        return []


def _save(rules: list[str]) -> None:
    d = lib_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "rules.tmp"
    tmp.write_text(json.dumps(rules, indent=1))
    tmp.replace(d / "rules.json")


def words() -> str:
    rules = fixed() + own()
    return "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) if rules else "no rules yet"


def prompt() -> str:
    """For the models; empty without rules."""
    if not (fixed() or own()):
        return ""
    return ("THE PLAYER'S RULES. They hold for everything you plan, order or suggest, and outrank your own preference, "
            "your lessons and your playbooks. Only the player's own words in the task at hand go before them. If one can't "
            "be kept, say so before building:\n" + words() + "\n\n")


def command(text: str) -> str | None:
    """A line about the rules: does it, and returns the reply. None when the line is something else."""
    text = re.sub(r"^\s*@\S+[\s,:]*", "", text).strip()
    m = ADD.fullmatch(text)
    if m:
        rule = " ".join(m.group(1).split())
        if len(rule) > LONGEST:
            return f"that's too long for a rule ({len(rule)} characters, at most {LONGEST}): split it up"
        mine = own()
        if rule.lower() in (r.lower() for r in fixed() + mine):
            return "I have that rule already"
        if len(mine) >= MOST:
            return f"I keep at most {MOST} rules: \"forget rule <number>\" drops one"
        _save([*mine, rule])
        return f"ok, rule {len(fixed()) + len(mine) + 1} from now on: {rule}"
    m = FORGET.fullmatch(text)
    if m:
        i, mine = int(m.group(1)) - len(fixed()) - 1, own()
        if i < 0 and int(m.group(1)) > 0:
            return "that one is in the server's config, so it can't be changed here"
        if not 0 <= i < len(mine):
            return f"there's no rule {m.group(1)}"
        gone = mine.pop(i)
        _save(mine)
        return f"forgot: {gone}"
    if SHOW.fullmatch(text):
        return words() + ("" if own() or fixed() else ": write \"remember: ...\" to give me one")
    return None
