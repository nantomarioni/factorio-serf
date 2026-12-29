"""Questions to the player, several in one go: each with ready answers (the recommended one first) and room for the
player's own. The mod's box stacks them and one button sends all the answers (28 Dec 2026: one question at a time meant
waiting for a model between each two)."""
from __future__ import annotations

MOST, MOST_OPTIONS = 6, 5

_PLACES = {"type": "array", "description": "places to show on the map", "items": {"type": "object", "properties": {
    "x": {"type": "number"}, "y": {"type": "number"}, "label": {"type": "string"}}, "required": ["x", "y"]}}

SCHEMA = {"type": "object", "properties": {
    "intro": {"type": "string", "description": "what all of them are about, in a line or two (optional)"},
    "questions": {"type": "array", "description": f"1 to {MOST}: everything you need to know now, in one go. Only questions "
                  "whose answers don't depend on each other; the rest can come after", "items": {
        "type": "object", "properties": {
            "short": {"type": "string", "description": "its subject in 1 to 4 words, e.g. 'Copper supply'"},
            "question": {"type": "string", "description": "what you found, what you need to know and why, in plain words"},
            "options": {"type": "array", "description": f"1 to {MOST_OPTIONS} complete answers, usually 2 or 3, the one you "
                        "recommend first. Don't add an 'other': the player always gets a field for their own answer",
                        "items": {"type": "object", "properties": {
                            "label": {"type": "string", "description": "the answer, a few words"},
                            "note": {"type": "string", "description": "what it means or costs, one short line"},
                            "recommended": {"type": "boolean", "description": "true on at most one: it's picked already"}},
                            "required": ["label"]}},
            "places": _PLACES}, "required": ["short", "question"]}},
    "design": {"type": "integer", "description": "a library design's id, when the question is about it: they get a button that opens it "
                                                    "in their sandbox"}},
    "required": ["questions"]}

HOW = ("They get a box on the screen with all your questions, a click per answer, a field for their own words, and the "
       "places to look at on the map. Write for someone who hasn't followed your work. Ask everything you need in this "
       "one call, and mark the option you'd take as recommended, so that agreeing with you is one click.")


def _places(v) -> list[dict]:
    return [p for p in v or [] if isinstance(p, dict) and "x" in p and "y" in p][:12] if isinstance(v, list) else []


def make(args: dict) -> dict | None:
    """What a model passed to ask_player, as the box takes it: {text, intro, parts, choices, places}; None when there's
    no question in it. text: all of it in words, for chat, for the models, and for a mod before 0.9.0."""
    qs = args.get("questions")
    if not isinstance(qs, list) or not qs:  # one question, the way it was asked before 0.9.0
        one = str(args.get("question") or args.get("text") or "").strip()
        qs = [{"question": one, "options": [{"label": c} for c in args.get("choices") or []], "places": args.get("places")}]
    parts = []
    for q in qs[:MOST]:
        if not isinstance(q, dict) or not str(q.get("question") or "").strip():
            continue
        options, picked = [], False
        for o in (q.get("options") or [])[:MOST_OPTIONS + 1]:
            o = o if isinstance(o, dict) else {"label": o}
            label = " ".join(str(o.get("label") or "").split())[:120]
            if not label:
                continue
            best = o.get("recommended") is True and not picked
            picked = picked or best
            options.append({"label": label, "note": " ".join(str(o.get("note") or "").split())[:200], "recommended": best})
        parts.append({"short": " ".join(str(q.get("short") or "").split())[:40], "text": str(q["question"]).strip()[:1200],
                      "options": options, "places": _places(q.get("places"))})
    if not parts:
        return None
    intro = str(args.get("intro") or "").strip()[:800]
    return {"text": words(intro, parts), "intro": intro, "parts": parts,
            "choices": [o["label"] for o in parts[0]["options"]] if len(parts) == 1 else [],
            "places": [p for x in parts for p in x["places"]][:12],
            **({"design": int(args["design"])} if str(args.get("design") or "").isdigit() else {})}


def words(intro: str, parts: list[dict]) -> str:
    if len(parts) == 1:
        return "\n".join(x for x in (intro, parts[0]["text"]) if x)
    lines = [intro] if intro else []
    for i, p in enumerate(parts, 1):
        opts = " / ".join(o["label"] + (" (recommended)" if o["recommended"] else "") for o in p["options"])
        lines.append(f"{i}. {p['short'] + ': ' if p['short'] else ''}{p['text']}" + (f" [{opts}]" if opts else ""))
    return "\n".join(lines)


def with_surface(q: dict, surface: str) -> dict:
    """Its places on this planet, where they don't name one."""
    def on(ps):
        return [{"surface": surface, **p} for p in ps]
    out = {**q, "places": on(q.get("places") or [])}
    if q.get("parts"):
        out["parts"] = [{**p, "places": on(p.get("places") or [])} for p in q["parts"]]
    return out
