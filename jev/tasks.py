"""The player's view of each order: one task with the conversation about it, its subtasks, every step that was run and
what came of it, and whether the result was checked in the game. Shown in the mod's Tasks window (scripts/tasks.lua).

The actor reports here as it works (msg, plan, step, checks); sync() sends the mod what changed since the last time.
A project is one task too: each order it gives is a subtask.
"""
from __future__ import annotations

import contextvars
import json
import re
import time
from pathlib import Path

from .advisor import for_chat

# the order the running code works for: what the serf says meanwhile belongs to that task
WORKING_ON: contextvars.ContextVar = contextvars.ContextVar("working_on", default=None)

KEEP, MAX_MSGS, MAX_STEPS = 25, 40, 150  # tasks kept; messages and steps per task
STATUS = {"new": "queued", "reading": "queued", "thinking": "planning", "working": "working", "asking": "waiting",
          "done": "done", "failed": "failed", "cancelled": "stopped"}
OVER = ("done", "failed", "stopped")
CHECK = "Check the result"


def title_of(text: str, n: int = 90) -> str:
    t = re.sub(r"\[gps=(-?\d+)(?:\.\d+)?,(-?\d+)(?:\.\d+)?[^\]]*\]", r"\1,\2", re.sub(r"@\S+\s*", "", text))
    t = re.sub(r"\s+", " ", t).strip(" ,.")
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "..."


def check_words(e: dict) -> str:
    """An expect entry, for the player."""
    near = e.get("near") or [e.get("x"), e.get("y")]
    at = f" near {near[0]:g}, {near[1]:g}" if all(isinstance(v, (int, float)) for v in near[:2]) and len(near) > 1 else ""
    c = e.get("check")
    return {
        "working": f"{e.get('count', 1)} {e.get('recipe') or 'machines'} running{at}",
        "built": f"everything planned is built{at}",
        "has_item": f"{e.get('count', 1)} {e.get('item')} in the building{at}",
        "powered": f"power for everything{at}",
        "rate": f"{e.get('per_min')} {e.get('item')} a minute{at}",
        "belt_carries": f"{e.get('item')} on the belt{at}",
        "fluid_reaches": f"{e.get('fluid')} reaches the machine{at}",
    }.get(c, f"{c}{at}")


class Tasks:
    def __init__(self, actor):
        self.a = actor
        self.by: dict[str, dict] = {}  # id -> task, oldest first
        self.path: Path | None = None
        self.off = False  # the mod has no Tasks window (before 0.7.0)
        self._sent: dict[str, dict] = {}  # id -> what the mod has: {rev, head, msgs, subs, steps}
        self._ids: list | None = None
        self._saved, self._saved_t = "", 0.0

    # ------------------------------------------------------------------ records
    def _new(self, tid: str, label: str, text: str, by: str) -> dict:
        t = {"id": tid, "label": label, "title": title_of(text), "text": text, "by": by, "status": "queued",
             "created": self.tick(), "surface": getattr(self.a.g, "surface", None) or "nauvis",
             "msgs": [], "subs": [], "steps": [], "n": 0}
        self.by[tid] = t
        return t

    def tick(self) -> int:
        return int(getattr(self.a.g, "tick", 0) or 0)

    def of(self, o) -> dict | None:
        """The task an order belongs to: its own, or its project's."""
        pr = getattr(o, "project", None)
        if pr is not None:
            return self.of_project(pr)
        t = self.by.get(str(o.id))
        if t is None:
            t = self._new(str(o.id), f"#{o.id}", o.text, o.speaker)
            if o.speaker not in (self.a.name, "planner", "project"):
                self._add(t, o.speaker, o.text)
        return t

    def of_project(self, pr) -> dict:
        tid = getattr(pr, "task_id", None)
        if not tid:
            tid = pr.task_id = f"p{int(time.time())}"
        t = self.by.get(tid)
        if t is None:
            t = self._new(tid, "Project", pr.goal, pr.speaker)
            self._add(t, pr.speaker, pr.goal)
        t["project"] = True
        return t

    def _add(self, t: dict, who: str, text: str) -> None:
        text, places = for_chat(str(text), t["surface"])
        t["n"] += 1
        t["msgs"].append({"n": t["n"], "who": who, "text": text[:2500], "places": places})
        del t["msgs"][:-MAX_MSGS]

    def msg(self, o, who: str, text: str) -> None:
        t = self.of(o) if o is not None else None
        if t and str(text).strip():
            self._add(t, who, text)

    def quiet(self, o) -> bool:
        """Given in the window: talked about there, not in the game's chat."""
        t = self.by.get(str(getattr(o, "id", ""))) if getattr(o, "project", None) is None else self.of(o)
        return bool(t and t.get("quiet") and not self.off)

    # ------------------------------------------------------------------ steps
    def plan(self, o, plan: dict, words: list[str]) -> None:
        """A plan starts: its steps go under their subtasks (a step's "part"), which go on from earlier plans of the same
        name; what an earlier plan still had to do is dropped."""
        t, oid = self.of(o), o.id
        t["steps"] = [s for s in t["steps"] if not (s["order"] == oid and s["state"] in ("todo", "run"))]
        # the check comes back, last, when this plan is through
        t["steps"] = [s for s in t["steps"] if not (s["order"] == oid and s["title"] == CHECK)]
        whole = title_of(o.text) if t.get("project") else None  # in a project, the order is the subtask
        part = whole or title_of(str(plan.get("goal") or "")) or t["title"]
        attempt = 1 + max([s["plan"] for s in t["steps"] if s["order"] == oid], default=0)
        for i, (st, w) in enumerate(zip(plan.get("steps") or [], words)):
            if st.get("part") and not whole:
                part = title_of(str(st["part"]), 70)
            step = {"order": oid, "plan": attempt, "i": i, "title": part, "text": w, "state": "todo"}
            xy = [st.get("x"), st.get("y")]
            if all(isinstance(v, (int, float)) for v in xy):
                step["x"], step["y"] = xy
            t["steps"].append(step)
        if len(t["steps"]) > MAX_STEPS:
            del t["steps"][:len(t["steps"]) - MAX_STEPS]

    def step(self, o, i: int, state: str, msg: str | None = None, secs: float = 0) -> None:
        t = self.of(o)
        s = next((s for s in reversed(t["steps"]) if s["order"] == o.id and s["i"] == i and s["title"] != CHECK), None)
        if not s:
            return
        s["state"] = state
        if state == "run":
            s["tries"] = s.get("tries", 0) + 1
        else:
            s["msg"], s["secs"] = str(msg or "")[:240], round(s.get("secs", 0) + secs, 1)

    def checks(self, o, results: list[tuple[dict, bool, str]]) -> None:
        """What the checks of a plan found: a subtask of its own, and what "done" is worth."""
        t = self.of(o)
        t["steps"] = [s for s in t["steps"] if not (s["order"] == o.id and s["title"] == CHECK)]
        for i, (e, ok, msg) in enumerate(results):
            s = {"order": o.id, "plan": 0, "i": i, "title": CHECK, "text": check_words(e), "state": "ok" if ok else "fail",
                 "msg": "" if ok else str(msg)[:240]}
            near = e.get("near") or [e.get("x"), e.get("y")]
            if len(near) > 1 and all(isinstance(v, (int, float)) for v in near[:2]):
                s["x"], s["y"] = near[0], near[1]
            t["steps"].append(s)
        good = [e.get("check") for e, ok, _ in results if ok]
        t["checked"] = ("" if len(good) < len(results) or not good else
                        "built" if set(good) == {"built"} else "works")
        t["checked_parts"] = [title_of(str(e["part"]), 70) for e, ok, _ in results if ok and e.get("part")]

    def _subs(self, t: dict) -> list[dict]:
        """The subtasks in the order they came up, with their state from the steps of the latest plan each was in."""
        titles = list(dict.fromkeys(s["title"] for s in t["steps"] if s["title"] != CHECK))
        if any(s["title"] == CHECK for s in t["steps"]):
            titles.append(CHECK)
        newest: dict = {}
        for s in t["steps"]:
            newest[s["order"]] = max(newest.get(s["order"], 0), s["plan"])
        out = []
        for name in titles:
            mine = [s for s in t["steps"] if s["title"] == name]
            last = max(s["plan"] for s in mine if s["order"] == mine[-1]["order"])
            now = [s["state"] for s in mine if s["order"] == mine[-1]["order"] and s["plan"] == last]
            if "run" in now or ("todo" in now and "ok" in now):
                state = "run" if t["status"] not in OVER else "todo"
            elif "todo" in now:
                state = "todo"
            elif now[-1] == "fail" or ("fail" in now and name == CHECK):
                state = "old" if (name != CHECK and (t["status"] == "done" or last < newest[mine[-1]["order"]])) else "fail"
            else:
                state = "ok"
            sub = {"title": name, "state": state}
            if name in t.get("checked_parts", []) and state == "ok":
                sub["checked"] = True
            out.append(sub)
        return out

    # ------------------------------------------------------------------ to the mod
    def refresh(self) -> None:
        """Every order has its task, with the state it's in now."""
        a, live = self.a, set()
        for o in a.orders:
            if getattr(o, "project", None) is not None:
                continue
            t = self.of(o)
            live.add(t["id"])
            if t.get("project"):
                continue  # it became a project: that's what goes on
            self._state(t, STATUS.get(o.status, "queued"))
            t["question"] = o.question["id"] if o.status == "asking" and o.question else None
            t["note"] = o.fail_reason if o.status == "failed" else ""
        for pr in {self.of_project(p)["id"]: p for p in a.projects}.values():  # (one tried again: its last run)
            t = self.of_project(pr)
            live.add(t["id"])
            q = getattr(pr, "question", None)
            cur = next((o for o in reversed(pr.orders) if o.status in ("working", "thinking", "new")), None)
            self._state(t, ("waiting" if q else STATUS[cur.status] if cur and cur.status != "new" else "planning") if pr.active
                        else {"done": "done", "stopped": "stopped"}.get(pr.status, "failed"))
            t["question"] = q["id"] if pr.active and q else None
        for t in self.by.values():
            if t["id"] not in live and t["status"] not in OVER:  # from before a restart, and not taken up again
                self._state(t, "stopped")
                t["question"] = None
        if a.current and a.current.status in ("working", "thinking"):
            t = self.of(a.current)
            t.setdefault("started", self.tick())
        over = [i for i, t in self.by.items() if t["status"] in OVER]
        for i in over[:max(0, len(self.by) - KEEP)]:
            del self.by[i]

    def _state(self, t: dict, status: str) -> None:
        if status == t["status"]:
            return
        if status in OVER:
            t["ended"] = self.tick()
        elif t["status"] in OVER:  # opened again
            t.pop("ended", None)
            t.pop("started", None)
            t["checked"] = ""
        t["status"] = status

    def _wire(self, t: dict) -> dict:
        subs = self._subs(t)
        at = {s["title"]: i + 1 for i, s in enumerate(subs)}
        head = {k: t[k] for k in ("label", "title", "by", "status", "created", "surface")}
        head |= {"checked": t.get("checked") or "", "note": (t.get("note") or "")[:160], "quiet": bool(t.get("quiet")),
                 "question": t.get("question") or False, "ended": t.get("ended") or False}
        if t.get("started"):
            head["started"] = t["started"]
        if t.get("ref"):
            head["ref"] = t["ref"]
        steps = [{"sub": at[s["title"]], **{k: s[k] for k in ("text", "state", "msg", "secs", "tries", "x", "y") if s.get(k) not in
                                             (None, "")}} for s in t["steps"]]
        return {"head": head, "msgs": [dict(m) for m in t["msgs"]], "subs": subs, "steps": steps}

    @staticmethod
    def _diff(old: list, new: list) -> dict | None:
        if old == new:
            return None
        return {"n": len(new), "set": [{"i": i + 1, "v": v} for i, v in enumerate(new) if i >= len(old) or old[i] != v]}

    async def sync(self) -> None:
        self.refresh()
        self.save()
        if self.off:
            return
        # what's on now first, then what came last
        ids = sorted(self.by, key=lambda i: (self.by[i]["status"] in OVER, -list(self.by).index(i)))
        for i in ids:
            await self._send(i, ids)
            if self.off:
                return
        if ids != self._ids:  # (one went, or the order changed)
            await self._call(ids, [])

    async def _send(self, i: str, ids: list, again: bool = True) -> None:
        w, had = self._wire(self.by[i]), self._sent.get(i)
        c: dict = {"id": i, "base": had["rev"] if had else 0}
        for k in ("msgs", "subs", "steps"):
            d = self._diff(had[k] if had else [], w[k])
            if d:
                c[k] = d
        if not had or had["head"] != w["head"]:
            c["head"] = w["head"]
        if had and len(c) == 2:
            return
        c["rev"] = c["base"] + 1
        r = await self._call(ids, [c])
        if r is None:
            return
        if i in [str(x) for x in (r.get("resend") or [])]:  # an older save was loaded
            self._sent.pop(i, None)
            if again:
                await self._send(i, ids, False)
            return
        self._sent[i] = {"rev": c["rev"], **w}

    async def _call(self, ids: list, changes: list) -> dict | None:
        try:
            r = await self.a.g.call("tasks", agent=self.a.name, ids=ids, changes=changes)
            self._ids = list(ids)
            return r if isinstance(r, dict) else {}
        except Exception as e:  # noqa: BLE001
            if "unknown op" in str(e):
                self.off = True
            self.a.log({"kind": "error", "where": "tasks", "error": repr(e)[:200]})
            return None

    # ------------------------------------------------------------------ over a restart of the app
    def save(self) -> None:
        if not self.path or time.time() - self._saved_t < 5:
            return
        self._saved_t = time.time()
        s = json.dumps({"tick": self.tick(), "tasks": list(self.by.values())}, default=str)
        if s == self._saved:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(s)
            tmp.replace(self.path)
            self._saved = s
        except OSError as e:
            self.a.log({"kind": "error", "where": "tasks save", "error": repr(e)})

    def load(self) -> None:
        try:
            if self.path and self.path.exists():
                d = json.loads(self.path.read_text())
                for t in d.get("tasks") or []:
                    if t["created"] <= self.tick() + 3600:  # (not those of a game that went on without this save)
                        self.by[t["id"]] = t
                # a step that ran when the app stopped didn't finish
                for t in self.by.values():
                    for s in t["steps"]:
                        if s["state"] == "run":
                            s["state"], s["msg"] = "fail", "cut off by a restart of the serf's app"
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.a.log({"kind": "error", "where": "tasks load", "error": repr(e)})

    def report(self, t: dict) -> str:
        """A task in words, for the model that answers a question about it."""
        out = [f"Task {t['label']} from {t['by']}: \"{t['text'][:800]}\". Status: {t['status']}"
               + (f" ({t['checked'] or 'not checked in the game'})" if t["status"] == "done" else "")]
        for m in t["msgs"][-8:]:
            out.append(f"{m['who']}: {m['text'][:300]}")
        subs = self._subs(t)
        for s in subs:
            out.append(f"Subtask \"{s['title']}\": {s['state']}")
            for st in [x for x in t["steps"] if x["title"] == s["title"]][-25:]:
                out.append(f"  [{st['state']}] {st['text'][:100]}" + (f" -> {st['msg'][:140]}" if st.get("msg") else ""))
        return "\n".join(out)[:7000]
