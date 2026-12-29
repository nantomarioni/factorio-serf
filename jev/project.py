"""Projects: goals bigger than one plan ("automate green science", "get us to oil", "launch a rocket"). The serf runs
them itself. A manager (Opus, one short session per turn, with a journal as its memory) looks at the world, gives the
serf its next order, any size it thinks will work, which runs through the same paths a player's order takes, reads
how it went, and repeats until the goal is met, a player stops it, or it gives up. Players can still give orders
while a project runs; theirs go first. Started by the planner (start_project) or by an order that plainly is one
("beat the game", "launch a rocket", "project: ...")."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from . import mode, plans, progress, questions, rules
from .game import awake, play_sleep, played
from .thinker import TOOLS

MODEL = "claude-opus-5-6"
LOOK_TOOLS = ("area", "find", "recipe", "free_space", "me", "production", "diagnose", "techs", "rates", "audit",
              "pipes", "network", "designs")
ORDER_LIMIT = 45 * 60  # one order that runs longer is stopped and reported as unfinished

# an order that is a project on its face, no planner turn needed to see it
OBVIOUS = re.compile(r"\bproject:|\b(beat the game|launch (a|the) rocket|win the game|take charge of|run the (whole )?"
                     r"base|build (up )?the (whole )?(base|factory))\b", re.I)

SYSTEM = """You run projects for {name}, a character in a Factorio 2.0 (Space Age) world with no enemies. {name} \
takes orders from chat and carries them out itself: it walks, mines, crafts and builds like a player. A player gave \
it a goal too big for one order. You turn that goal into orders, one at a time, and give them to {name}; you don't \
act in the world yourself. You look with your tools, note what to remember, and end each turn with give_order, \
wait, ask_player, or finish.

The goal: {goal}
(from {speaker})

What {name} does well on its own, fast and with no planning: machines making one product off a belt that's already \
there ("make gears off the belt at [gps]", "4 furnaces smelting the ore belt at [gps], plates into chests"), \
belting items from a belt end to a machine or chest, setting up a mine on an ore patch and belting the ore to a \
place, fixing broken things ("no gears coming out of [gps], fix it"), copying a build it just made to other places, \
swapping belts or assemblers for better ones, and research ("research automation 2"). Bigger orders go to its own \
planner (Opus too), which handles multi-part builds: "build a smelting column for the iron patch at [gps] and belt \
the plates to [gps]", "set up oil processing at [gps]". It uses what's in chests and what it can craft, and mines \
and smelts by hand when it has to (slow: a few hundred plates by hand take many minutes).

How to run it:
- Success is the goal met by a base that keeps running without help. Measure it with the progress line in each \
report (and production, diagnose, area), not with what {name} says.
- Give the largest orders {name} can finish on its own. Start with ones you're confident about; grow them as they \
succeed. When one fails, look at why (area, diagnose) and break it down or change approach. Don't repeat a failed \
order unchanged.
{build}- {name} hand-crafts every building it places unless chests hold them, and a big craft keeps it busy for minutes. \
Once there's power and electronic circuits, have it build the two mall blocks (mall-logistics, mall-buildings) fed by \
belts; it takes from their chests from then on.
- Name places with [gps=x,y] tags; pick them with free_space and area. Keep the base compact enough to walk.
- Fluids: in Factorio 2.0 a pipeline segment longer than 320 tiles fills up but nothing comes out of its far end. \
Oil farther than ~300 tiles needs a powered pump at least every 300 tiles along the pipe (each pump starts a new \
segment), or refining at the field with the products belted back. When a fluid line is dry, call pipes on the \
starved machine: it walks the line and names the break; have that mended rather than a new line laid.
- Each turn: look as much as you need (a few tool calls), note anything worth remembering (the plan, where things \
are, what failed and why), then end with exactly one of give_order, wait, ask_player or finish. {name} works on an order until \
it's done or failed; then you get the next turn.
- {name} standing still is lost time. Only wait when there is truly nothing else to order: while a new build fills or \
research runs, give the next order the goal needs (somewhere else in the base), and check the earlier build in a later \
turn's report. Players see the reason you give for a wait in chat.
- Players may also give {name} orders or say things; they're in the report. Players come first: fit your plan \
around what they ask.
- When a run of orders got a sub-goal done cleanly, save it with save_playbook so later projects can reuse it.
- finish when the goal is met (done=true), or when you've tried the ways you can think of and it can't be done from \
here (done=false, say what's in the way).

Milestones, for reference: {milestones}
"""

# how the manager is told to build: "player" (rates first, one base plan, ahead of demand, no hand-feeding;
# docs/BUILD-LIKE-A-PLAYER.md) or "classic" (the rocket runs of 22 October), for comparing the two
BUILD = {"player": """- Build like a good player. Your score is unattended science per minute: the science the labs keep getting while \
{name} stands still. Each report has the base's health (audit): machines working, what the rest lack, chests filled \
by hand. A base that only runs while {name} carries things isn't done.
  - Pick the rate first: a science target (say 30 a minute of each pack you make; raise it later), and size every \
chain with the rates tool at margin 1.25 (smelting, mining, oil and power too). Give orders with their rate and \
their supply: "build red science for 30/min at [gps], fed by belt from the iron and copper lines at [gps]".
  - Keep one base plan, decided early and kept in your notes: smelting near the ore, a main bus of plates (iron, \
copper; later steel, circuits, plastic) running one way from the smelting, production rows beside the bus with room \
between them, oil and the rocket in areas set aside. New builds go where the plan says, never into whatever gap is \
free.
  - Order of play, like a good player's first hours: bootstrap fast (burner drills and furnaces), power right at the \
water (boilers and engines by the offshore pump; poles carry the power, a long water pipe doesn't), red science \
running within the first hour, then electric smelting columns. Lay the bus once two smelting columns are electric, \
and from then on build off the bus. Planning never holds back the first science. (w10: the player-style manager put \
power 140 tiles from the water and laid its bus before red science; the other manager had green science first.)
  - {name} has bus tools; name them in orders. "lay bus main at [gps] flowing south, taps on the east side, lanes \
iron-plate, iron-plate, copper-plate, copper-plate, then 4 spare, 100 long" lays it (spare lanes are for steel, \
circuits, plastic later); "feed bus lane 0 from the iron smelting line at [gps]" fills a lane; "tap the copper and \
iron lanes at rows 10 and 14 and build green circuits for 30/min along them, then put the circuits onto the bus at \
row 30" is a production row. The report shows the bus: its lanes, heads, taps and free rows, and how full each \
lane is along its length. Everything takes from the bus and gives back to it: no belt from one machine group \
straight across the base to another. A base that already has straight plate lanes can make them its bus: lay the \
bus over them (belts already there running its way are kept).
  - Build ahead of demand: smelting and mining at about 1.5 times what the chains need, power at 1.5 times the \
load. Open new mines before patches run dry: the report shows the ore left under the drills and how long it lasts \
at their rate, and drills already on mined-out ground.
  - Feed everything by belt and pipe. No chest a person has to fill: if the audit lists chests filled by hand, \
replace each with a feed.
  - Oil: a pole line and pumpjacks, crude piped to the oil area, then the plastic-sulfur-basic block (basic oil \
processing, can't deadlock) for plastic and sulfur; add advanced processing and cracking only when you need \
lubricant or rocket fuel.
  - When a line is tangled, rebuild it to the plan rather than patching it again.
  - Research runs whenever labs and packs allow.
""",
         "classic": """- Build for throughput that lasts: mines belted to furnaces, fuel by belt or inserter rather than by hand, power that \
scales with what's built, research running whenever labs and packs allow.
"""}

OWN_TOOLS = [
    ("give_order", "Give the serf its next order (ends your turn). Phrase it as a player would in chat, with "
                   "[gps=x,y] places. It works on it until done or failed.",
     {"type": "object", "properties": {"text": {"type": "string"}, "why": {"type": "string"}}, "required": ["text"]}),
    ("wait", "Let the factory run some minutes without a new order (ends your turn): research to finish, packs to "
             "pile up. The serf stands still meanwhile, so only when no other order would help; a new build fills just "
             "as well while it works elsewhere.",
     {"type": "object", "properties": {"minutes": {"type": "number"},
                                       "why": {"type": "string", "description": "a few plain words for the players' "
                                               "chat: what you're waiting for, and why there's nothing else to do"}},
      "required": ["minutes", "why"]}),
    ("ask_player", "Ask the player something the project can't go on without (ends your turn). The project waits for "
                   "the answer as long as it takes, so give an order instead while there's useful work. "
                   + questions.HOW, questions.SCHEMA),
    ("note", "Write a line in the project journal (your memory between turns): the plan, where things are, what "
             "failed and why.",
     {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
    ("say", "Say a short line in game chat (progress for the players). Use it sparingly.",
     {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
    ("save_playbook", "Save a sequence of orders that worked for a sub-goal (e.g. 'bootstrap a fresh map', 'copper "
                      "smelting column'), written so it fits another world: places as descriptions, not coordinates. "
                      "Later projects see your playbooks. Only after the orders succeeded.",
     {"type": "object", "properties": {"name": {"type": "string"}, "when": {"type": "string", "description": "when "
                                       "to use it"}, "orders": {"type": "array", "items": {"type": "string"}},
                                       "result": {"type": "string", "description": "what it got you, how long"}},
      "required": ["name", "when", "orders"]}),
    ("finish", "End the project (ends your turn): done=true when the goal is met, false when it can't be done from "
               "here. summary: one or two lines for the player.",
     {"type": "object", "properties": {"done": {"type": "boolean"}, "summary": {"type": "string"}},
      "required": ["done", "summary"]}),
]


class Project:
    def __init__(self, actor, goal: str, speaker: str, workdir: Path, model: str = MODEL, effort: str | None = None,
                 deadline: float | None = None, style: str = "player", keep: Path | None = None):
        self.actor, self.goal, self.speaker = actor, goal.strip(), speaker
        self.style = style if style in BUILD else "player"
        self.health = ""
        self.workdir, self.model, self.effort, self.deadline = workdir, model, effort, deadline
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.journal_path = workdir / "journal.jsonl"
        self.log_path = workdir / "project.jsonl"
        self.status = "running"  # running | done | given_up | stopped | out_of_time
        self.summary = ""
        self.usd = 0.0
        self.turns = 0
        self.orders: list = []
        self.probes: list[dict] = []
        self.t0 = played(actor.g)  # time with the game standing still doesn't count
        self.keep = keep  # where the running project is written down, for a restart of the app
        self.given = 0  # orders given, those before a restart included
        self.running: dict | None = None  # the order it waits for now
        self.player_lines: list[str] = []  # the players' own words: what focused mode takes as asked for
        self.question: dict | None = None  # {id, text, choices, places}: the project waits for the player's answer
        self.plan: dict | None = None  # {text, only}: the plan the player agreed to before it started (jev/plans.py)
        self.task_id: str | None = None  # its task in the Tasks window (jev/tasks.py)
        self._nudged = asyncio.Event()  # ends a wait early
        self.heard: list[str] = []  # what players and the serf said, for the next report
        self.kept_research: list[str] = []  # techs the research keeper queued since the last report
        self.last: dict | None = None
        self._stop = asyncio.Event()
        self.task: asyncio.Task | None = None

    # ------------------------------------------------------------------ bookkeeping
    def _log(self, rec: dict) -> None:
        with open(self.log_path, "a") as f:
            f.write(json.dumps({"t": time.time(), **rec}, default=str) + "\n")

    def journal(self, n: int = 40) -> list[str]:
        if not self.journal_path.exists():
            return []
        lines = [json.loads(x) for x in self.journal_path.read_text().splitlines() if x.strip()]
        return [f"[{x['when']}] {x['text']}" for x in lines[-n:]]

    def hear(self, who: str, text: str) -> None:
        self.heard.append(time.strftime("%H:%M ") + f"{who}: {text[:1500]}")
        del self.heard[:-30]
        if who not in (self.actor.name, "(settings)"):
            self.player_lines = (self.player_lines + [text[:240]])[-20:]
            self.nudge()

    def answer(self, who: str, text: str, dropped: bool = False) -> None:
        q, self.question = self.question, None
        if q and dropped:
            self.hear("(settings)", f"{who} closed your question without answering (\"{q['text'][:300]}\"): do without it")
        elif q:
            self.hear(who, f"{text} (answering your question: \"{q['text'][:160]}\")")
        self.save()
        self.nudge()

    def nudge(self) -> None:
        self._nudged.set()

    @property
    def focused(self) -> bool:
        return not getattr(self.actor, "independent", True)

    def save(self) -> None:
        """Write the project down: it carries on after a restart of the app (an update used to end it)."""
        if not self.keep:
            return
        try:
            if not self.active:
                self.keep.unlink(missing_ok=True)
                return
            tmp = self.keep.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "goal": self.goal, "speaker": self.speaker, "saved": time.time(), "tick": getattr(self.actor.g, "tick", 0),
                "played": played(self.actor.g) - self.t0, "given": self.given, "turns": self.turns, "usd": self.usd,
                "last": self.last, "heard": self.heard, "question": self.question, "plan": self.plan, "task_id": self.task_id, "player_lines": self.player_lines, "running": self.running}, default=str))
            tmp.replace(self.keep)
        except OSError as e:
            self._log({"kind": "error", "where": "save", "error": repr(e)})

    @staticmethod
    def saved(path: Path | None) -> dict | None:
        try:
            d = json.loads(path.read_text()) if path else None
            return d if isinstance(d, dict) and d.get("goal") and d.get("speaker") else None
        except (OSError, ValueError):
            return None

    def resume(self, d: dict) -> None:
        self.t0 -= float(d.get("played") or 0)
        self.given, self.turns, self.usd = int(d.get("given") or 0), int(d.get("turns") or 0), float(d.get("usd") or 0)
        self.last, self.heard = d.get("last"), list(d.get("heard") or [])
        self.question, self.task_id = d.get("question"), d.get("task_id")
        self.player_lines, self.plan = list(d.get("player_lines") or []), d.get("plan")
        r = d.get("running")
        if r:
            self.last = {"text": r["text"], "mins": max(0.0, (float(d.get("played") or 0) - float(r.get("at") or 0)) / 60),
                         "outcome": "cut off by a restart of the app (not a failure: what it built so far stands, and "
                                    "planned buildings may still be there as ghosts; look, then give the rest of it again)",
                         "history": r.get("history") or []}

    def stop(self, why: str = "stopped") -> None:
        if self.status == "running":
            self.status, self.summary = "stopped", why
            self.save()
        self._stop.set()

    @property
    def active(self) -> bool:
        return self.status == "running"

    # ------------------------------------------------------------------ the loop
    RESEARCH_EVERY = 180
    toward = "rocket-silo"  # the tech the research keeper steers toward

    async def _keep_research(self) -> None:
        """Labs never sit idle for want of a queued tech, as a player keeps the queue full: when nothing is being
        researched and the base has labs, queue the cheapest tech the packs it makes can pay for (by the mod's
        research op, not the character's job queue). p6's labs sat at "no research in progress" while its lines made
        30 packs a minute, and its unattended score was 0."""
        g = self.actor.g
        while self.active:
            await self._sleep(self.RESEARCH_EVERY)
            await awake(g, lambda: not self.active)
            if not self.active:
                break
            if getattr(self, "focused", False):  # the research queue is the players'
                continue
            try:
                p = await progress.probe(g)
                if not (p.get("ents") or {}).get("lab"):
                    continue
                packs = {k for k in progress.PACKS if (p.get("by_recipe") or {}).get(k)} or {"automation-science-pack"}
                t = await g.call("techs", agent=g.name, toward=self.toward)
                avail = t.get("available") or []
                cur = p.get("research")
                if cur:
                    # researching something the base's packs can pay for: fine. One they can't (it needs blue, and
                    # nothing makes blue) idles the labs as surely as an empty queue (p6, generation 2)
                    now = next((x for x in avail if x.get("name") == cur), None)
                    if not now or set(now.get("packs") or []) <= packs:
                        continue
                cands = [x for x in avail if x.get("units") and set(x.get("packs") or []) <= packs]
                # toward the goal first (the rocket silo's prerequisites), then the cheapest: p7's keeper spent its
                # packs on inserter capacity, lamps and explosives
                cands.sort(key=lambda x: (not x.get("toward"), x["units"] * len(x.get("packs") or []), x["name"]))
                for c in cands[:3]:
                    r = await g.call("research", tech=c["name"], **({"first": True} if cur else {}))
                    if r.get("ok", True) and not r.get("error"):
                        self.kept_research.append(c["name"])
                        self._log({"kind": "research_keeper", "tech": c["name"], "packs": sorted(packs)})
                        break
            except Exception as e:  # noqa: BLE001
                self._log({"kind": "error", "where": "research_keeper", "error": repr(e)})

    async def run(self) -> str:
        a = self.actor
        self._log({"kind": "start", "goal": self.goal, "speaker": self.speaker})
        self.save()
        keeper = asyncio.create_task(self._keep_research())
        try:
            while self.active:
                if self.deadline and time.time() >= self.deadline:
                    self.status, self.summary = "out_of_time", "ran out of time"
                    break
                await self._players_first()
                while self.active and self.question:  # asked before a restart, or just now
                    await self._sleep(1)
                await awake(a.g, lambda: not self.active)  # nobody connected: the game stands still, and so does this
                if not self.active:
                    break
                p = await self._probe()
                self.health = await self._audit() if self.style == "player" and not self.focused else ""
                self._nudged.clear()
                when = f"+{int((played(a.g) - self.t0) / 60)}m"
                try:
                    d = await self._decide(self._report(p), when)
                except Exception as e:  # noqa: BLE001
                    self._log({"kind": "error", "error": repr(e)})
                    if "usage limit" in repr(e).lower() or "session limit" in repr(e).lower():
                        # it lifts after a while: wait and try again rather than ending the project
                        self._log({"kind": "usage_limit"})
                        await self._sleep(600)
                        continue
                    await self._sleep(60)
                    continue
                self._log({"kind": "decision", **d})
                if d.get("finish"):
                    self.status = "done" if d.get("done") else "given_up"
                    self.summary = str(d.get("summary") or "")
                    break
                if d.get("ask"):
                    self.question = {"id": f"{a.name}-project-{int(time.time())}", **d["ask"]}
                    self.last = {"text": "(you asked the player a question)", "outcome": "see what they said", "mins": 0}
                    self.save()
                    await a._ask_aloud(self.question["text"], self)
                    continue
                if d.get("order"):
                    await self._run_order(d["order"])
                else:
                    mins = max(1.0, min(30.0, float(d.get("wait") or 5)))
                    why = " ".join(str(d.get("why") or "letting the factory run").split())  # else it looks stuck
                    await a.say(f"waiting {mins:.0f} min: {why}"[:250])
                    await play_sleep(a.g, mins * 60, lambda: not self.active or self._nudged.is_set())
                    self.last = {"text": f"(you waited {mins:.0f} min)", "outcome": "waited", "mins": mins}
                self.save()
        finally:
            keeper.cancel()
            p = await self._probe()
            self._log({"kind": "end", "status": self.status, "summary": self.summary, "turns": self.turns,
                       "usd": round(self.usd, 3), "orders": len(self.orders),
                       "level": p.get("level") if p else None})
        self.save()  # over: nothing to resume
        if self.status == "done":
            await a.tell_long(self.speaker, "project done", f"project done: {self.summary}")
        elif self.status == "given_up":
            await a.tell_long(self.speaker, "project stopped", f"I'm stopping the project: {self.summary}")
        return self.status

    async def _sleep(self, secs: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), max(0.0, secs))
        except asyncio.TimeoutError:
            pass

    async def _players_first(self) -> None:
        """Wait while the serf is busy with orders players gave it."""
        a = self.actor
        while self.active and any(o.status in ("new", "working", "thinking") for o in a.orders):
            await self._sleep(5)

    async def _probe(self) -> dict | None:
        try:
            p = await progress.probe(self.actor.g)
        except Exception as e:  # noqa: BLE001
            self._log({"kind": "probe_error", "error": repr(e)})
            return None
        self.probes.append(p)
        del self.probes[:-50]
        return p

    async def _audit(self) -> str:
        """The base's health for the report (jev/audit.py): machines working, what the rest lack, chests filled by
        hand, science reaching the labs; and the main bus as laid so far."""
        out = ""
        try:
            from . import audit as base_audit
            a = await self.actor.g.call("audit", timeout=60)
            self._log({"kind": "audit", **base_audit.numbers(a)})
            out = base_audit.words(a, groups=8)
        except Exception as e:  # noqa: BLE001
            self._log({"kind": "error", "where": "audit", "error": repr(e)})
        try:
            buses = await self.actor.runner.buses()
            for b in buses.values():
                out += "\nMain bus: " + b.describe()
                try:
                    out += "\n  Lanes now: " + "; ".join(await self.actor.runner.bus_flow(b))
                except Exception as e:  # noqa: BLE001
                    self._log({"kind": "error", "where": "bus_flow", "error": repr(e)})
        except Exception as e:  # noqa: BLE001
            self._log({"kind": "error", "where": "buses", "error": repr(e)})
        return out

    async def _run_order(self, text: str) -> None:
        a = self.actor
        text = text if text.lower().startswith(f"@{a.name}") else f"@{a.name} {text}"
        ts = played(a.g)
        o = await a.add_order(text, "project")
        o.project = self
        self.orders.append(o)
        self.given += 1
        self.running = {"text": text, "at": ts - self.t0, "history": []}
        self.save()
        self._log({"kind": "order", "order": o.id, "text": text, "playbook": o.playbook})
        started = None  # the limit counts from when the order starts, not its time in the queue (30 Oct: an order
        # cancelled after 13.7 min of its own, 31 of them spent behind another)
        while o.status in ("new", "working", "thinking") and self.active:
            if started is None and o.status != "new":
                started = played(a.g)
            if started is not None and played(a.g) - started >= ORDER_LIMIT:
                break
            await self._sleep(5)
            hist = [h[:400] for h in o.history[-2:]]
            if hist != self.running["history"]:
                self.running["history"] = hist
                self.save()
        if o.status in ("new", "working", "thinking"):
            o.status = "cancelled"
            await a.g.cancel("project moved on")
            outcome = (f"not finished after {(played(a.g) - (started or ts)) / 60:.0f} min (stopped)" if self.active
                       else "stopped by a player")
            if a.thinker:
                a.thinker.drop(o.id)
        else:
            outcome = o.status
            if getattr(o, "asked", None):
                outcome += f", but {a.name} asked: \"{o.asked[:400]}\" (answer it in your next order)"
        self.last = {"text": text, "outcome": outcome, "mins": (played(a.g) - ts) / 60,
                     "history": [h[:400] for h in o.history[-2:]]}
        self._log({"kind": "order_end", "order": o.id, **self.last})
        self.running = None
        self.save()

    STUCK_H = 2.0

    def _stuck(self, p: dict) -> str:
        """How long the world has been at its current milestone, across sessions (kept in the project's folder).
        After STUCK_H hours, a nudge: c1 spent 5 h at purple and p2 hours at blue patching the same blockers, while
        block builds on clean ground succeeded 28 times in 38."""
        path = self.workdir / "level.json"
        try:
            st = json.loads(path.read_text())
        except (OSError, ValueError):
            st = {}
        lv = p.get("level")
        g = getattr(getattr(self, "actor", None), "g", None)
        now, key = (g.tick / 60, "since_play") if getattr(g, "tick", 0) else (time.time(), "since")  # play, not wall time
        if st.get("level") != lv or key not in st:
            st = {"level": lv, key: now}
            try:
                path.write_text(json.dumps(st))
            except OSError:
                pass
            return ""
        hours = (now - float(st[key])) / 3600
        if hours < self.STUCK_H:
            return ""
        return (f"The world has been at milestone {lv} for {hours:.1f} hours. If the same blockers keep coming back, "
                "stop patching them: build the missing chain fresh on clean ground from the library blocks, fed by "
                "its own belts (fresh blocks have worked far more often than repairs of tangled old lines).")

    def _by_hand(self) -> str:
        """What the serf keeps running by hand: chests it tops up and burners it refuels. Each is a line that isn't
        automated yet, which the probe can't tell from one that is (p2 hand-filled a brick chest 4 times in an hour)."""
        a = self.actor
        out = []
        for c in getattr(a, "stocked", [])[:10]:
            if c.get("topped"):
                out.append(f"- {c['item']} into the chest at [gps={c['x']:.0f},{c['y']:.0f}]: topped up {c['topped']} "
                           f"times so far ({c.get('moved', 0)} {c['item']})")
        nf = len(getattr(a, "fuelled", []))
        if nf >= 3:
            out.append(f"- {nf} burners (drills, furnaces, boilers) it refuels by hand when they run low")
        if not out:
            return ""
        return ("Kept going by hand (the serf does these itself between orders; each is something not automated "
                "yet, worth replacing with a belt or inserter feed when it matters):\n" + "\n".join(out))

    def _report(self, p: dict | None) -> str:
        mins = (played(self.actor.g) - self.t0) / 60
        lines = [f"The project has run {mins:.0f} min; orders given: {self.given}."]
        if self.deadline:
            lines[0] += (f" This session ends in {(self.deadline - time.time()) / 60:.0f} min; the world is saved then "
                         "and you carry on in the next one with your journal, so don't finish the project because "
                         "time is short.")
        if p:
            r = progress.rates(self.probes[-2], p) if len(self.probes) >= 2 else None
            lines.append("State of the world:\n" + progress.summary(p, r))
            stuck = "" if getattr(self, "focused", False) else self._stuck(p)
            if stuck:
                lines.append(stuck)
        if self.last:
            s = f"Your last order: \"{self.last['text']}\" -> {self.last['outcome']} after {self.last['mins']:.0f} min."
            if self.last.get("history") and self.last["outcome"] != "done":
                s += "\nWhat went wrong along the way: " + " | ".join(self.last["history"])
            lines.append(s)
        if getattr(self, "health", ""):
            lines.append("The base's health (audit):\n" + self.health)
        hand = "" if getattr(self, "focused", False) else self._by_hand()
        if hand:
            lines.append(hand)
        if self.kept_research:
            lines.append("The research queue ran dry, so research was queued automatically: " +
                         ", ".join(self.kept_research[-6:]) + ". Queue longer research toward the goal to steer it.")
            self.kept_research.clear()
        if self.heard:
            lines.append("Said in chat lately:\n" + "\n".join(self.heard[-15:]))
            self.heard.clear()
        return "\n\n".join(lines)

    async def _decide(self, report: str, when: str) -> dict:
        from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock,
                                      create_sdk_mcp_server, query, tool)
        result: dict = {}
        look = self.actor._thinker_tools()
        schemas = {n: (d, s) for n, d, s in TOOLS if n in LOOK_TOOLS}

        def make(n):
            async def handler(args):
                t0 = time.time()
                try:
                    if result:
                        out = "your turn already ended; stop here"
                    elif n == "give_order":
                        result["order"], result["why"] = str(args.get("text", "")).strip(), args.get("why", "")
                        out = "sent; your turn ends here"
                    elif n == "wait":
                        result["wait"], result["why"] = float(args.get("minutes", 5)), args.get("why", "")
                        out = "ok; your turn ends here"
                    elif n == "ask_player":
                        q = questions.make(args)
                        if q:
                            result["ask"] = q
                        out = "asked; your turn ends here" if q else "rejected: no question"
                    elif n == "finish":
                        result["finish"], result["done"] = True, bool(args.get("done"))
                        result["summary"] = str(args.get("summary", ""))
                        out = "ok; the project ends here"
                    elif n == "note":
                        with open(self.journal_path, "a") as f:
                            f.write(json.dumps({"when": when, "goal": self.goal[:80],
                                                "text": str(args.get("text", ""))[:1000]}) + "\n")
                        out = "noted"
                    elif n == "say":
                        await self.actor.tell_long(self.speaker, "about the project", str(args.get("text", "")))
                        out = "said"
                    elif n == "save_playbook":
                        from .library import save_playbook
                        out = save_playbook(args.get("name", ""), args.get("when", ""), args.get("orders") or [],
                                            args.get("result", ""))
                    else:
                        out = await look[n](args)
                except Exception as e:  # noqa: BLE001
                    out = f"error: {e!r}"
                self._log({"kind": "tool", "tool": n, "args": args, "out": str(out)[:3000],
                           "secs": round(time.time() - t0, 2)})
                return {"content": [{"type": "text", "text": str(out)}]}
            return handler

        sdk_tools = [tool(n, d, s)(make(n)) for n, (d, s) in schemas.items()]
        sdk_tools += [tool(n, d, s)(make(n)) for n, d, s in OWN_TOOLS]
        server = create_sdk_mcp_server("world", tools=sdk_tools)
        system = SYSTEM.format(name=self.actor.name, goal=self.goal, speaker=self.speaker,
                               build=BUILD[self.style].format(name=self.actor.name),
                               milestones="; ".join(f"{lv} {nm}" for lv, nm, _ in progress.MILESTONES))
        try:
            from . import blueprints as bp
            names = sorted(bp.names()) if hasattr(bp, "names") else []
        except Exception:  # noqa: BLE001
            names = []
        if names:
            system += ("\nThe serf's planner has game-tested blocks it builds exactly (so an order that one of them covers, "
                       "fed by belts or pipes, is a safe size): " + ", ".join(names) + ".\n")
        ds = await self.actor.library() if hasattr(self.actor, "library") else []
        layout = self.actor.layouts.of(getattr(self.actor.g, "surface", None) or "nauvis") if hasattr(self.actor, "layouts") else None
        if layout:
            from .layouts import ALL
            system += f"\nThe base's layout: {ALL[layout][0]}: {ALL[layout][1]}\n"
        ds = [d for d in ds if not d.get("proposal")]
        if ds:
            from . import designs as dz
            about = self.goal + " " + (self.plan["text"] if self.plan else "")
            show = sorted(ds, key=lambda d: -dz.score(d, about))[:dz.SHOWN]
            system += ("\nThe player's blueprint library, which the serf builds exactly as drawn. Where a design does what a "
                       "stage needs, name it in the order (\"build library design #3 Red science ...\") instead of describing a "
                       "layout; a design from a folder for one kind of base is only for such a base. The designs tool searches "
                       "them all.\n" + "\n".join("- " + dz.line(d) for d in show) + "\n")
        rc = getattr(getattr(self.actor, "runner", None), "_reach", None)
        if rc and rc.words():
            system += (f"\nInserters here can be set to reach up to {rc.tiles} tiles (a mod), and the serf's planner does "
                       "that: don't ask for long-handed inserters, say which belt feeds what.\n")
        from .library import playbooks
        books = playbooks()
        if books:
            system += "\nPlaybooks saved by earlier projects (orders that worked; adapt places to this world):\n" + \
                "\n".join(f"- {n} (when: {b.get('when')}; got: {b.get('result') or '?'}): " + " | ".join(b["orders"])
                          for n, b in list(books.items())[-12:])
        if self.plan:
            system += plans.for_project(self.plan["text"], self.speaker, self.plan.get("only"), bool(self.plan.get("show")))
        system += "\n" + rules.prompt()
        if self.focused:
            system += mode.PROJECT.format(name=self.actor.name, speaker=self.speaker)
        kw = dict(system_prompt=system, mcp_servers={"world": server}, tools=[],
                  allowed_tools=[f"mcp__world__{t.name}" for t in sdk_tools], setting_sources=[], model=self.model,
                  cwd=str(self.workdir), max_turns=24)
        if self.effort:
            kw["effort"] = self.effort
        prompt = ("Project journal so far:\n" + ("\n".join(self.journal()) or "(empty)") + "\n\n" + report +
                  "\n\nYour turn: look as needed, note what to remember, then give_order, wait, ask_player or finish.")
        t0 = time.time()
        text = ""
        async for m in query(prompt=prompt, options=ClaudeAgentOptions(**kw)):
            if isinstance(m, AssistantMessage):
                text += "".join(b.text for b in m.content if isinstance(b, TextBlock))
            elif isinstance(m, ResultMessage):
                self.usd += float(m.total_cost_usd or 0)
        if "usage limit" in text.lower() or "hit your session limit" in text.lower():
            raise RuntimeError("usage limit: " + text[-200:])
        self.turns += 1
        self._log({"kind": "turn", "secs": round(time.time() - t0, 1), "result": result, "text": text[-2000:],
                   "usd_total": round(self.usd, 3)})
        return result or {"wait": 2.0, "why": "the turn ended without a decision"}
