"""The actor: one character, driven by code + Jev, with Opus (the thinker) asynchronous.

Loops:
  chat   every player line -> Jev triage (for me? new job / more info / question / stop / chatter; which playbook)
  work   one order at a time: fast playbook if one fits (fix, deliver), else ask the thinker for a plan; run the
         plan's steps (code), recover from failed steps (Jev picks: retry / get items / skip / replan), verify the
         goal (code checks, Jev when the goal is only words), report in chat. A plan that doesn't reach its goal goes
         back to the thinker with a report.
The thinker never blocks the chat loop, and the work loop only waits on it when it has nothing else to do.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from . import craft, decide, mode, plans, questions, quickbuild, rules
from .project import OBVIOUS, Project
from .fastpaths import FastPaths
from .game import Game, play_sleep
from .lint import lint, plan_points
from .layouts import Layouts
from .steps import Runner, describe, expand, parse_missing, plan_needs, resolve_refs, step_end
from .advisor import Advisor, asked, for_chat, for_window
from .chat_reader import ChatDecision, ChatReader, ChatReaderError
from .tasks import WORKING_ON, Tasks, title_of
from .thinker import Request, Thinker
from .quick_reader import QuickReader
from .world import CHESTS, World, fmt_xy, items_words

log = logging.getLogger("jev.actor")

GPS = re.compile(r"\[gps=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)(?:,[^\]]*)?\]")
def fail_reason(report: str) -> str:
    """The line of a failed try's report that says what went wrong, for chat (live test: the first line was the
    "Steps done:" heading)."""
    lines = [x.strip() for x in report.splitlines() if x.strip()]
    for pre in ("Expectations not met:", "Error:", "Failed at step"):
        for x in lines:
            if x.startswith(pre):
                return x[len(pre):].strip(" :")[:160] if pre != "Failed at step" else x[:160]
    rest = [x for x in lines if not x.endswith(":") and not re.match(r"^\d+\.", x) and not x.startswith("Look at")]
    return rest[0][:160] if rest else "the checks never passed"


def brief(t: str, n: int = 90, name: str = "serf") -> str:
    """An order's words for a chat line, in quotes: no @names, not its own name or "okay" in front, the first sentence,
    cut (live test: "working on: serf after you're done make a clean grid..." read like the serf giving orders)."""
    t = re.sub(r"@\S+", "", t).strip()
    t = re.sub(rf"^(?:(?:ok(?:ay)?|hey|yo|btw|so)\W+)*(?:{re.escape(name)}\W+)?", "", t, flags=re.I).strip()
    t = re.split(r"[?.!]", t)[0].strip()
    return '"' + (t[:n].rstrip() + ("..." if len(t) > n else "")) + '"'


PING = re.compile(r"\s*(\[gps=[^\]]*\]\s*)+")  # a chat line that is only map tags: a ping (Ctrl+Alt+click on the map)
PAIR = re.compile(r"([\w-]+): \[gps=(-?[\d.]+),(-?[\d.]+)\] to \[gps=(-?[\d.]+),(-?[\d.]+)\]")
RAW = {"iron-ore", "copper-ore", "coal", "stone", "wood", "uranium-ore"}


@dataclass
class Order:
    id: int
    text: str
    speaker: str
    playbook: str
    points: list[tuple[float, float]]
    t: float = field(default_factory=time.time)
    status: str = "new"  # new | working | thinking | done | failed | cancelled
    notes: list[str] = field(default_factory=list)
    plans: int = 0
    escalated: bool = False  # its replans are thought through at max effort
    misses: int = 0  # plans that ran to the end but whose checks failed (step failures don't count)
    plan_errors: int = 0  # planner turns for it that ended in an error with no plan
    history: list[str] = field(default_factory=list)
    speaker_at: tuple | None = None
    interrupt: str | None = None  # a player correction that should stop the running plan
    watch_what: list | None = None  # trouble the planner wants watched for after it's done
    next_plan: dict | None = None  # a revised plan that arrived while the old one was running
    queued_plans: list = field(default_factory=list)  # next parts of a big order (plans submitted with more=true)
    running_more: bool = False  # the plan running now is a part with more to come
    parts_asked: int = 0  # times the thinker was asked for a next part after ending its turn without one
    limit_waits: int = 0  # times the order waited for the planner's usage limit to lift
    rate_asks: int = 0  # times a "done" plan was sent back because the base doesn't make the rate the order names
    quick: bool = False  # built by the actor's quick-build path (no planner)
    belt_len: float = 0  # the longest new belt any of its plans laid (items need time to travel it)
    built_pts: list = field(default_factory=list)  # where its plans built (for "two more just like it")
    copy_of: "Order | None" = None  # for a copy order: the order whose build is the unit it copied
    built: list = field(default_factory=list)  # layout entries of what this order built (scans before and after)
    multi: bool = False  # several jobs in one message: the planner sorts them out, not the quick paths
    reopened: int = 0  # times a player said it isn't done after it finished
    fail_reason: str = ""  # why it gave up, in a line (said, and given when asked what it couldn't finish)
    first: int = 0  # the player put it in front of the queue (the highest runs next)
    parked: bool = False  # its last run ended in a question
    todo_id: int | None = None  # its task in Todo List (jev/todo_bridge.py)
    todo_rank: int = 0  # the task's place in that list (orders from tasks run in list order, after chat orders)
    ended_t: float = 0.0
    quick_plan: dict | None = None  # the plan a fast path ran (re-checked when it's reopened)
    project: "Project | None" = None  # the project that gave this order (jev/project.py)
    question: dict | None = None  # {id, text, choices, places}: status "asking", it waits for the player's answer
    asked: str | None = None  # a question the serf asked while on it: the order is done only in part
    resumed_by_answer: bool = False  # it goes on after the player answered its question
    acked: str = ""  # what it said when it took the order: "now" (it starts at once) or "queued" (it waited)

    @property
    def focus(self):
        return self.points[0] if self.points else None


FLUID_NAMES = {"water", "steam", "crude-oil", "petroleum-gas", "light-oil", "heavy-oil", "lubricant", "sulfuric-acid"}
BUILD_OPS = ("ghosts", "block", "design", "stamp", "place", "build_ghosts", "route", "row", "connect", "merge_lanes",
             "bus", "tap", "bus_in", "feed", "supply")


# "ping the spot": it wants one. Not "standing next to your ping with 7 seeds" (that parked a finished order)
PING_ME = re.compile(r"(?<!your )(?<!the )(?<!last )(?<!my )(?<!map )(?<!a )\bping (?!me\b)", re.I)

RUNNING = re.compile(r"assembling-machine|furnace|drill|agricultural-tower|biochamber|chemical-plant|refinery|"
                     r"electromagnetic-plant|cryogenic-plant|foundry|crusher|centrifuge|\blab\b|pumpjack|boiler|engine|turbine")


def unchecked(plan: dict) -> bool:
    """A plan that puts up things that should run, whose checks say nothing about whether they do."""
    if plan.get("more") or any(isinstance(e, dict) and e.get("check") in ("working", "has_item", "belt_carries", "rate",
                                                                         "fluid_reaches") for e in plan.get("expect") or []):
        return False
    return any(st.get("do") in ("block", "design", "stamp", "row", "supply") or
               (st.get("do") == "place" and RUNNING.search(str(st.get("name")))) for st in plan.get("steps") or [])


def fixed_words(fixed: list[str]) -> str:
    """'refuelled the furnace at 1,2; refuelled the furnace at 3,4; ...' -> 'refuelled the furnace at 1,2 (and 3
    more like it)': the same fix on several machines is one line in chat."""
    out: dict = {}
    for t in dict.fromkeys(fixed):
        key = re.sub(r"-?\d+(\.\d+)?,-?\d+(\.\d+)?", "#", t)
        out.setdefault(key, []).append(t)
    return "; ".join(v[0] + (f" (and {len(v) - 1} more like it)" if len(v) > 1 else "") for v in out.values())


# short names players use: --model / "@serf use sonnet" (jev/cli.py takes the same)
MODELS = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5",
          "fable": "claude-fable-5-1"}


STILL_AT = (120, 600)  # seconds into planning a player's order when it says it's still on it


def short_text(text: str, n: int = 60) -> str:
    """An order's words for a chat line: no @names or [gps] tags, cut at a word."""
    t = re.sub(r"\s+", " ", re.sub(r"@\S+|\[gps=[^\]]*\]", "", text)).strip(" ,.")
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "..."


def short_model(model: str) -> str:
    return next((k for k, v in MODELS.items() if v == model), model)


class Actor(FastPaths):
    independent = False  # focused unless a player says otherwise (jev/mode.py)
    layouts, designs = Layouts(), []  # (each actor gets its own; these are for one made without __init__)

    def __init__(self, game: Game, jev: QuickReader, workdir: Path, name: str = "serf", think: bool = True,
                 thinker_effort: str | None = None):
        self.g, self.jev, self.name = game, jev, name
        self.workdir = workdir
        self.log_path = workdir / "actor.jsonl"
        # hooks: a player's new order (before any work on it) and an order's end (jev/capture.py uses both)
        self.on_new_order: Callable[[Order], Awaitable[None]] | None = None
        self.on_order_end: Callable[[Order, float], Awaitable[None]] | None = None
        # a player's "!" line: a note for whoever develops the serf, not for the serf (jev/capture.py saves the world
        # and the recent log with it)
        self.on_flag: Callable[[str, str, dict], Awaitable[str | None]] | None = None
        self.stopped_t = 0.0  # a player's last "stop"
        self.pings: dict[str, tuple[float, float, str | None, float]] = {}  # player -> their last map ping (x, y, surface, t)
        self.tasks = Tasks(self)  # the player's Tasks window
        self.boxes = True  # the mod can show questions in a box (0.6.0)
        self._boxes_sent = None
        self.asked_ping: tuple[float, int] | None = None  # (when, order id): it asked for a ping for that order
        self.runner = Runner(game, self.log)
        self.layouts = Layouts()
        self.designs: list[dict] = []  # the player's blueprint library (jev/designs.py), as of the last plan
        self.orders: list[Order] = []
        self.current: Order | None = None
        self.wake = asyncio.Event()
        self.next_id = 1
        self.last_said: str | None = None
        self.recipes: dict = {}
        self.items: list[str] = []
        self._plan_waiters: dict[int, asyncio.Future] = {}
        self.think_enabled = think
        self.prefetch = True
        self.quick_build = True
        self.review_quick = True  # the planner looks over what the quick paths built, when it's free
        self.thinker = Thinker(name, self._thinker_tools(), self._on_plan, workdir / "thinker", self.log,
                               effort=thinker_effort, lint_fn=self._lint) if think else None
        # Opus reads each chat line (what it's for, what to do, the reply); without Opus, plain rules
        self.chat_reader = ChatReader(name) if think else None
        # Answers questions about the player's own game by looking at it; needs the mod's eval op, so RCON only
        self.advisor = Advisor(game, workdir / "advisor", self.log) if think and hasattr(
            getattr(game, "crew", None), "rcon") else None
        self._advice: set[asyncio.Task] = set()
        self.heard: list[tuple[float, str, str]] = []  # the chat so far (time, who, line), its own lines too
        # A player's own app (g.you set) takes orders from that player only, unless shared: in multiplayer each player
        # brings their own serf on their own Claude login, and every app hears every line.
        self.share = False
        self._told_not_mine: set[str] = set()
        self.last_said_t = 0.0
        self.metrics = {"orders": 0, "fast_path": 0, "plans": 0, "steps_ok": 0, "steps_failed": 0,
                        "recoveries": {}, "verified": 0, "unverified": 0, "chat_lines": 0}
        self._tasks: list[asyncio.Task] = []
        self.watches: list[dict] = []  # areas this character built: kept running while it's idle
        self.stocked: list[dict] = []  # chests a plan filled by hand: refilled when they run low
        self.watch_every = 45.0
        self.busy_since: float | None = None
        self.idle_secs = 0.0
        self._idle_mark = time.time()
        self.project: Project | None = None
        self.projects: list[Project] = []
        self.project_dir = Path(os.environ.get("JEV_PROJECT_DIR") or workdir / "project")
        self.project_effort: str | None = None
        self.project_deadline: float | None = None  # a bench run's end: projects stop there
        self.allow_projects = True  # off when someone else already runs the big picture (a bench strategist)
        self.fuelled: list = []
        self.state_path: Path | None = None  # where the keepers' lists are kept between sessions (a bench campaign)
        # the open orders, kept across a restart of this app (live testing restarts it for each fix: the queue and the
        # running order were lost every time)
        self.orders_path: Path | None = None
        self.project_file: Path | None = None  # the running project, the same way
        self.asks_path: Path | None = None  # the Ask window's open questions, the same way
        self.chat_asks: list[dict] = []  # {id, player, chat, build, + questions.make}: build = "shall I build this plan?"
        self.chat_busy: list[list[str]] = []  # [player, question, chat] it's answering now: taken up again after a restart
        self.mode_path: Path | None = None  # focused or independent, the same way
        self._orders_saved = None

    # ------------------------------------------------------------------ logging / chat
    def log(self, rec: dict) -> None:
        rec.setdefault("t", time.time())
        self.workdir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    async def starting(self, o: Order, what: str = "") -> None:
        """The line when it starts on a player's order. Not again right after its reply on taking it (live test
        10-30: 'these random "on it" messages are wack'); an order that waited in the queue says which one it is."""
        if o.speaker in (self.name, "planner") or o.project is not None:
            return
        if o.acked == "now":
            return
        if o.acked == "queued":
            await self.say(f"starting on {o.speaker}'s order: {what or short_text(o.text)}")
        else:
            await self.say(f"on it: {what}" if what else "on it")
        o.acked = "now"

    async def reply_to(self, player: str, text: str) -> None:
        """Privately when the game lets it (a player's own app reaches only its own player; a server's app anyone),
        else in chat to them."""
        owner = getattr(self.g, "you", None)
        if owner is None or player == owner:
            await self.tell(player, text)
        else:
            await self.say(f"@{player} {text}")

    async def tell(self, player: str, text: str) -> None:
        """A line only `player` sees (the mod's tell op; over UDP only the app's own player)."""
        self.log({"kind": "tell", "to": player, "text": text})
        try:
            await self.g.call("tell", player=player, text=text)
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "tell", "error": repr(e)[:200]})

    async def _todo_add(self, speaker: str, msg: str, d: ChatDecision) -> None:
        """"@serf put the oil outpost on the todo list": a task in Todo List, for the serf if the line says so (it then
        becomes its order through the bridge). The user, 25 Oct: "I would want the serf to be able to make todo list
        entries even if you ask it in the chat"."""
        text = re.sub(r"@\S+\s*", "", msg).strip()
        title = d.todo_title or short_text(text, 60)
        who = self.name if d.todo_assign == "me" else (speaker if d.todo_assign == "speaker" else None)
        try:
            if who == self.name:
                await self.g.call("todo", fn="add_assignee", args=[self.name], timeout=15)
            await self.g.call("todo", fn="add_task", args=[{"title": title, "task": text, "assignee": who,
                                                            "created_by": speaker}], timeout=15)
        except Exception as e:  # noqa: BLE001  (no Todo-List, or one without the interface)
            self.log({"kind": "error", "where": "todo add", "error": repr(e)[:200]})
            await self.reply_to(speaker, "couldn't put it on the todo list: this game's Todo List has no way for the "
                                         "serf to add tasks yet")
            return
        self.log({"kind": "todo_add", "speaker": speaker, "title": title, "assignee": who})
        await self.say(d.reply or (f"on the todo list: {title}" + (" (mine)" if who == self.name else "")))

    async def _wiki(self, speaker: str, msg: str) -> None:
        """A general game question: looked up (this game's recipes, the Factorio wiki) and answered to the asker only."""
        from .wiki import answer
        q = re.sub(r"@\S+", "", msg).strip()
        owner = getattr(self.g, "you", None)
        # a window for the player's own question (mod 0.4.1: a longer answer they can scroll and copy); chat lines
        # for anyone else (a player's own app can't open a window for another player) or an older mod
        window = (owner is None or speaker == owner) and getattr(self, "mod_version", (0,)) >= (0, 4, 1)
        try:
            out = await answer(q, self.jev.model, long=window)
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "wiki", "error": repr(e)[:200]})
            out, window = ["couldn't look that up just now"], False
        self.log({"kind": "wiki", "speaker": speaker, "q": msg, "a": out, "window": window})
        if window:
            try:
                await self.g.call("note", player=speaker, title=f"{self.name}: {short_text(q, 50)}", text="\n\n".join(out))
                return
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "wiki note", "error": repr(e)[:200]})
        for line in out[:4]:
            await self.reply_to(speaker, line)

    def _advise(self, speaker: str, question: str, chat: str = "") -> None:
        """Look into a question on the side: chat, orders and builds go on meanwhile. `chat`: the conversation in the
        chat window it was typed in; a question from the game's chat has none yet."""
        t = asyncio.create_task(self._advice_for(speaker, question, chat))
        self._advice.add(t)
        t.add_done_callback(self._advice.discard)

    async def _advice_for(self, speaker: str, question: str, chat: str = "") -> None:
        if not chat and getattr(self, "mod_version", (0,)) >= (0, 5, 0):
            try:
                chat = (await self.g.call("chat_ask", player=speaker, text=question))["chat"]
            except Exception as e:  # noqa: BLE001  (the player left)
                self.log({"kind": "error", "where": "chat window", "error": repr(e)[:200]})
        if not chat:
            await self.reply_to(speaker, "looking at your game, the answer opens in a window")

        t0 = time.time()

        mine = [speaker, question, chat]
        if chat:
            self.chat_busy.append(mine)
            self._save_asks()
        try:
            await self._advice_in(speaker, question, chat, t0)
        finally:
            if mine in self.chat_busy and not asyncio.current_task().cancelling():
                self.chat_busy.remove(mine)
                self._save_asks()

    async def _advice_in(self, speaker: str, question: str, chat: str, t0: float) -> None:
        async def history() -> list[dict]:
            m = (await self.g.call("chat_get", player=speaker, chat=chat)).get("messages") or []
            return m[:-1] if m and m[-1].get("who") == "you" else m  # (the last one is this question)

        async def looking(words: str) -> None:
            await self.g.call("chat_status", player=speaker, chat=chat, text=words)

        try:
            doing = "" if self.g.away else (self._orders_words() + self._plan_words())[:2000]
            still = next((x for x in self.chat_asks if (x["player"], x["chat"]) == (speaker, chat)), None)
            if still:
                doing += ("\nYour questions from before this line are still open in the box on the player's screen; they stay "
                          "until answered, unless you call ask_player again, which replaces them all:\n" + still["text"])
            raw = await self.advisor.answer(speaker, question, doing, chat, history if chat else None,
                                            looking if chat else None)
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "advisor", "error": str(e)[:300]})
            await self._answered(speaker, chat, f"couldn't answer that: {str(e)[:150]}", error=True)
            return
        self.log({"kind": "advice", "speaker": speaker, "chat": chat, "q": question, "a": raw})
        self._heard(self.name, f"(answered {speaker} in a window) {for_window(raw)[0][:300]}")
        if chat:
            text, places = for_chat(raw, self.advisor.planet)
            await self._answered(speaker, chat, text, places)
            await self._after_advice(speaker, chat, t0)
            return
        text, places = for_window(raw)
        try:
            await self.g.call("note", player=speaker, title=f"{self.name}: {short_text(question, 50)}", text=text)
        except Exception as e:  # noqa: BLE001  (a mod before 0.4.1, or the player left)
            self.log({"kind": "error", "where": "advice window", "error": repr(e)[:200]})
            for line in [x for x in text.splitlines() if x.strip()][:8]:
                await self.reply_to(speaker, line[:290])
        if places:
            await self.reply_to(speaker, "on the map: " + " ".join(places))

    async def _after_advice(self, speaker: str, chat: str, since: float) -> None:
        """What the answer left for the player: its questions, or a finished plan to look over and start."""
        q = self.advisor.asked.pop((speaker, chat), None)
        plan = self.advisor.plans.of(speaker, chat)
        if q:
            self._ask_from_chat(speaker, chat, q)
        elif plan and plan["ready"] and plan["t"] >= since:
            for page in plans.pages(plans.words(plan), 5000):
                text, places = for_chat(page, plan.get("planet") or self.advisor.planet)
                await self._answered(speaker, chat, text, places)
            notes = ("Each stage is checked in the game before the next one starts",
                     "It works each one out and tests it there; you look, change what you like by hand, and say go",
                     "It stops there, so you can look at it first", "Write \"build it\" in that chat whenever you want it")
            self._ask_from_chat(speaker, chat, questions.make({"questions": [{
                "question": f"The plan \"{plan['title']}\" is ready: it's in the Ask window. Shall I build it?",
                "options": [{"label": b, "note": n, "recommended": i == 0}
                            for i, (b, n) in enumerate(zip(self.BUILD, notes))]}]}), build=True)

    async def _answered(self, speaker: str, chat: str, text: str, places: list | None = None, error: bool = False) -> None:
        """Into the chat window; without one (an older mod, or the chat is gone after loading a save), a line of chat."""
        if chat:
            try:
                await self.g.call("chat_reply", player=speaker, chat=chat, text=text, places=places or [], error=error)
                return
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "chat window", "error": repr(e)[:200]})
        await self.reply_to(speaker, text[:290])

    async def _asked_in_window(self, ev: dict) -> None:
        speaker, q, chat = str(ev.get("player") or ""), str(ev.get("text") or ""), str(ev.get("chat") or "")
        if not getattr(self, "advisor", None):
            await self._answered(speaker, chat, "this serf runs on your own computer, and only a server's serf can "
                                                "look at the whole game to answer questions", error=True)
            return
        self._heard(speaker, q)
        self._advise(speaker, q, chat)

    def set_model(self, model: str) -> None:
        """The planner's and the chat reader's model (each player picks: they pay for it)."""
        if self.thinker:
            self.thinker.set_model(model)
        if self.chat_reader:
            self.chat_reader.model = model
            self.chat_reader.lines = self.chat_reader.FRESH_EVERY  # a fresh session on the next line
        if getattr(self, "advisor", None):
            self.advisor.set_model(model)

    def settings_words(self) -> str:
        if not self.thinker:
            return f"{mode.WORDS[self.independent]}; no planner; quick reads {short_model(self.jev.model)}"
        return (f"{mode.WORDS[self.independent]}; planning with {short_model(self.thinker.model)} at {self.thinker.effort or 'default'} effort, quick "
                f"reads with {short_model(self.jev.model)}")

    def set_mode(self, independent: bool) -> None:
        self.independent = independent
        self.log({"kind": "mode", "independent": independent})
        if self.mode_path:
            try:
                self.mode_path.write_text(json.dumps({"independent": independent}))
            except OSError as e:
                self.log({"kind": "error", "where": "set_mode", "error": repr(e)})
        if not independent:  # what it started on its own stops; what a player asked for carries on
            for o in self.orders:
                if o.speaker == self.name and o.status in ("new", "working", "thinking"):
                    o.status = "cancelled"
        if self.project and self.project.active:
            self.project.hear("(settings)", f"the serf's mode is now {mode.WORDS[independent]}")
            self.project.nudge()

    def _research_refused(self, o: Order, st: dict) -> str | None:
        """Focused: no plan touches the research queue unless a player's words asked for it."""
        if self.independent or st.get("do") not in ("research", "wait_research"):
            return None
        pr = o.project
        said = [pr.goal, *pr.player_lines] if pr else [o.text, *(str(n) for n in o.notes or [])]
        if mode.may_research(said, str(st.get("tech") or "")):
            return None
        return ("focused mode: nobody asked for research, so the queue stays as it is. Leave research out of the plan; if "
                f"the build can't work without it, tell the player (they can say \"@{self.name} research "
                f"{st.get('tech') or '...'}\")")

    def planet(self) -> str:
        return getattr(getattr(self, "g", None), "surface", None) or "nauvis"

    def _standing(self, text: str) -> str | None:
        """A line that sets how it works from now on (a rule, the base's layout): the reply, or None for anything else."""
        return rules.command(text) or self.layouts.command(text, self.planet())

    async def _settings_command(self, msg: str) -> bool:
        """The owner's "@serf set effort high" / "@serf use sonnet" / "@serf settings": changed at once, no model
        call. False when the line is something else."""
        text = re.sub(r"@\S+", "", msg).strip().lower()
        if len(text) > 40:
            return False
        m = mode.COMMAND.fullmatch(text)
        if m:
            self.set_mode(m.group(1) == "independent")
            await self.say(f"ok, {mode.WORDS[self.independent]}")
            return True
        m = re.fullmatch(r"(?:set\s+)?(?:thinking\s+)?effort\s+(?:to\s+)?(low|medium|high|max)\W*", text)
        if m and self.thinker:
            self.thinker.effort = m.group(1)
            await self.say(f"ok: {self.settings_words()}")
            return True
        m = re.fullmatch(r"(?:use|switch to|set\s+model(?:\s+to)?)\s+(opus|sonnet|haiku|fable)\W*", text)
        if m:
            self.set_model(MODELS[m.group(1)])
            await self.say(f"ok: {self.settings_words()}")
            return True
        m = re.fullmatch(r"(?:use|set\s+quick(?:\s+model)?(?:\s+to)?)\s+(opus|sonnet|haiku|fable)\s+for\s+quick(?:\s+reads)?\W*|"
                         r"set\s+quick\s+(?:model\s+)?(?:to\s+)?(opus|sonnet|haiku|fable)\W*", text)
        if m:
            self.jev.model = MODELS[m.group(1) or m.group(2)]
            await self.say(f"ok: {self.settings_words()}")
            return True
        if re.fullmatch(r"(?:show\s+)?settings\W*", text):
            await self.say(f"{self.settings_words()}. Change: @serf focus|independent, @serf set effort "
                           "low|medium|high|max, @serf use opus|sonnet|haiku, @serf remember: <a rule>, @serf rules")
            return True
        return False

    # ------------------------------------------------------------------ questions to the player
    def _park(self, o: Order, q: dict) -> None:
        """The order waits for the player's answer, however long that takes, and other orders go on meanwhile."""
        self.next_question = getattr(self, "next_question", 0) + 1
        o.question = {"id": f"{self.name}-{o.id}-{int(time.time())}-{self.next_question}", **(q if q.get("parts") else questions.make(q) or {"text": "", "choices": [], "places": []})}
        o.status = "asking"
        self.log({"kind": "question", "order": o.id, **o.question})

    def open_questions(self) -> list[dict]:
        """What it waits for an answer to: its orders' questions and the project's, for the box on the screen."""
        surface = self.planet()
        out = [{**o.question, "task": self.tasks.of(o)["id"], "player": o.speaker, "title": f"#{o.id} {brief(o.text, 90)}"}
               for o in self.orders if o.status == "asking" and o.question]
        pr = self.project
        if pr and pr.active and getattr(pr, "question", None):
            out.append({**pr.question, "task": self.tasks.of_project(pr)["id"], "player": pr.speaker, "title": f"project: {brief(pr.goal, 90)}"})
        out += [{**{k: v for k, v in q.items() if k not in ("chat", "build")}, "task": ""} for q in self.chat_asks]
        return [questions.with_surface(q, surface) for q in out]

    # -- the Ask window's: questions while a build is planned, and whether to build it
    BUILD = ("Build it, one stage at a time", "Show me each stage in the sandbox before building it", "Build only stage 1",
             "Not now: keep the plan")

    def _ask_from_chat(self, speaker: str, chat: str, q: dict, build: bool = False) -> None:
        self.chat_asks = [x for x in self.chat_asks if (x["player"], x["chat"]) != (speaker, chat)]
        self.next_question = getattr(self, "next_question", 0) + 1
        self.chat_asks.append({**q, "id": f"{self.name}-ask-{int(time.time())}-{self.next_question}", "player": speaker,
                               "chat": chat, "build": build, "title": "From your chat with the serf"})
        self._save_asks()

    def _save_asks(self) -> None:
        if self.asks_path:
            try:
                self.asks_path.write_text(json.dumps({"asks": self.chat_asks, "busy": self.chat_busy}))
            except OSError as e:
                self.log({"kind": "error", "where": "save_asks", "error": repr(e)})

    def load_asks(self) -> None:
        try:
            d = json.loads(self.asks_path.read_text()) if self.asks_path else {}
            self.chat_asks, self.chat_busy = list(d.get("asks") or []), list(d.get("busy") or [])
        except (OSError, ValueError, AttributeError):
            self.chat_asks, self.chat_busy = [], []

    def resume_advice(self) -> None:
        """Lines it was still answering when the app stopped: their chats wait for it."""
        busy, self.chat_busy = self.chat_busy, []
        for player, question, chat in busy:
            self._advise(player, question, chat)

    async def _chat_answered(self, q: dict, speaker: str, text: str, dropped: bool) -> None:
        self.chat_asks.remove(q)
        self._save_asks()
        self.log({"kind": "answer", "chat": q["chat"], "text": text, "dropped": dropped})
        if dropped or (q["build"] and text == self.BUILD[3]):
            return  # (the plan stays with its conversation)
        plan = self.advisor.plans.of(speaker, q["chat"]) if getattr(self, "advisor", None) else None
        if q["build"] and plan and text in self.BUILD:
            await self._answered(speaker, q["chat"], self._build_plan(speaker, plan, only=text == self.BUILD[2],
                                                                            show=text == self.BUILD[1]))
            return
        try:
            chat = (await self.g.call("chat_ask", player=speaker, chat=q["chat"], text=text))["chat"]
        except Exception as e:  # noqa: BLE001  (still answering another line of that chat, or the player left)
            self.log({"kind": "error", "where": "chat answers", "error": repr(e)[:200]})
            self._ask_from_chat(speaker, q["chat"], {k: v for k, v in q.items() if k not in ("id", "player", "chat", "build", "title")}, q["build"])
            await self.reply_to(speaker, "I couldn't take your answers just now: please send them again")
            return
        self._advise(speaker, text, chat)

    def _build_plan(self, speaker: str, plan: dict, only: bool, show: bool = False) -> str:
        """The plan as a task of its own, run by a project manager who keeps to it. Returns what the player is told."""
        if self.project and self.project.active:
            return (f"I'm still on \"{brief(self.project.goal, 80)}\", and I can only run one big task at a time. Stop it in the "
                    "Tasks window or let it finish, then write \"build it\" here. The plan is saved.")
        goal = f"Build the plan \"{plan['title']}\"" + (", only stage 1" if only else "")
        o = Order(self.next_id, goal, speaker, "plan", [])
        self.next_id += 1
        self.tasks.of(o)["quiet"] = True
        r = self.start_project(goal, speaker, order=o)
        if not r.startswith("project started"):
            self.tasks.by.pop(str(o.id), None)
            return f"I couldn't start it: {r}"
        o.status = "done"  # (its task goes on as the project)
        self.orders.append(o)
        self.project.plan = {"text": plans.words(plan), "only": only, "show": show}
        self.project.save()
        for page in plans.pages(plans.words(plan), 2400):
            self.tasks._add(self.tasks.of(o), self.name, page)
        return "Started: it's in the Tasks window (Ctrl+Shift+J). I'll keep to the plan and ask there if something doesn't fit."

    async def _sync_boxes(self) -> None:
        qs = self.open_questions()
        key = json.dumps(qs, sort_keys=True)
        if not self.boxes or key == self._boxes_sent:
            return
        try:
            await self.g.call("questions", agent=self.name, questions=qs)
            self._boxes_sent = key
        except Exception as e:  # noqa: BLE001
            if "unknown op" in str(e):  # a mod before 0.6.0: the question is in chat, and answered there
                self.boxes = False
            self.log({"kind": "error", "where": "questions", "error": repr(e)[:200]})

    async def _ask_aloud(self, text: str, project: Project | None = None) -> None:
        order = WORKING_ON.get()
        t = self.tasks.of_project(project) if project else self.tasks.of(order) if order else None
        if t:
            self.tasks._add(t, self.name, text)
        self.last_said, self.last_said_t = text, time.time()
        self._heard(self.name, text)
        self.log({"kind": "say", "text": text, "question": True})
        if t and t.get("quiet") and not self.tasks.off:
            return  # (the box opens, or the window shows it)
        flat = " ".join(text.split())  # (the box has it whole)
        await self.g.say(f"I need an answer from you: {brief(flat, 160)} (in the box on your screen, or here with "
                         f"@{self.name} ...)" if self.boxes
                         else f"{text[:440]} (answer with @{self.name} ...)")

    async def answered(self, speaker: str, text: str, qid: str | None = None, order: Order | None = None,
                       dropped: bool = False) -> bool:
        """The player's answer, from the box or from chat: the job goes on with it (dropped: they closed the question)."""
        pr = self.project
        if order is None and pr and pr.active and getattr(pr, "question", None) and qid in (None, pr.question["id"]):
            self.log({"kind": "answer", "project": True, "text": text, "dropped": dropped})
            self.tasks._add(self.tasks.of_project(pr), speaker, text or "(never mind)")
            pr.answer(speaker, text, dropped)
            return True
        cq = next((x for x in self.chat_asks if x["id"] == qid), None) if order is None else None
        if cq:
            await self._chat_answered(cq, speaker, text, dropped)
            return True
        o = order or next((x for x in self.orders if x.question and x.question["id"] == qid), None)
        if not o or o.status != "asking":
            return False
        q, o.question, o.asked = o.question, None, None
        self.log({"kind": "answer", "order": o.id, "text": text, "dropped": dropped})
        self.tasks.msg(o, speaker, text or "(never mind)")
        if dropped:
            o.status, o.ended_t = "done", time.time()
            return True
        o.notes.append(f"(you asked: \"{q['text']}\") {speaker} answered: \"{text}\"")
        o.points.extend((float(a), float(b)) for a, b in GPS.findall(text))
        # a fresh go with the answer, at the session's own effort
        o.status, o.misses, o.escalated, o.resumed_by_answer = "new", 0, False, True
        self.wake.set()
        return True

    async def tell_long(self, speaker: str, title: str, text: str) -> None:
        """A project's words: said in chat; what doesn't fit goes whole into a window (28 Dec 2026: "project done: ..."
        was cut off just before what the base still lacked)."""
        if not self.tasks.off and self.project:
            t = self.tasks.of_project(self.project)
            self.tasks._add(t, self.name, text)
            if not t.get("quiet"):
                await self.g.say(text if len(text) <= 300 else text[:240].rsplit(" ", 1)[0] + " ... (the rest is in Tasks, "
                                                                                              "Ctrl+Shift+J)")
            self.last_said, self.last_said_t = text, time.time()
            self._heard(self.name, text)
            self.log({"kind": "say", "text": text})
            return
        if len(text) <= 300:
            return await self.say(text)
        cut = text[:260].rsplit(". ", 1)[0] if ". " in text[:260] else text[:260].rsplit(" ", 1)[0]
        try:
            await self.g.call("note", player=speaker, title=f"{self.name}: {title}"[:80], text=text)
            await self.say(cut.rstrip(".") + " ... (the rest is in the window)")
        except Exception as e:  # noqa: BLE001  (the player left, or an older mod)
            self.log({"kind": "error", "where": "note window", "error": repr(e)[:200]})
            for i in range(0, min(len(text), 1350), 450):
                await self.say(text[i:i + 450])

    async def say(self, text: str, order: "Order | None" = None) -> None:
        """Said in chat, and in the task it's about (order, else the one being worked on); a task given in the Tasks
        window is only talked about there."""
        order = order or WORKING_ON.get()
        self.tasks.msg(order, self.name, text)
        self.last_said, self.last_said_t = text, time.time()
        self._heard(self.name, text)
        self.log({"kind": "say", "text": text})
        if "ping" in text.lower() and self.current:
            self.asked_ping = (time.time(), self.current.id)  # "ping where you want it": the next ping is for this order
        if ("?" in text or PING_ME.search(text)) and self.current and self.current.status in ("working", "thinking"):
            # a question while on an order: the order is done only in part, whatever its checks say (c1: "Want me to
            # divert adv circuits to the PU build?" ended a three-part order as "done", and the player saw nothing)
            self.current.asked = text
        if self.project and self.project.active:
            self.project.hear(self.name, text)
        if order is None or not self.tasks.quiet(order):
            await self.g.say(text)

    # ------------------------------------------------------------------ orders and projects
    async def add_order(self, msg: str, speaker: str, made: Callable[[Order], None] | None = None) -> Order:
        """An order that didn't come through chat (a project's, a Todo List task, one from the Tasks window): read for its
        playbook the same way. made(order): called at once, before that."""
        o = None
        if made:
            o = Order(self.next_id, msg, speaker, "plan", [(float(a), float(b)) for a, b in GPS.findall(msg)])
            o.status = "reading"
            self.next_id += 1
            self.orders.append(o)
            made(o)
        d = await self._read_chat(speaker, msg, True, assigned=True)
        playbook, multi = d.playbook, d.multi
        if o:
            o.playbook, o.multi = playbook, multi
            if o.status == "reading":  # (not stopped meanwhile)
                o.status = "new"
        else:
            o = Order(self.next_id, msg, speaker, playbook, [(float(a), float(b)) for a, b in GPS.findall(msg)])
            o.multi = multi
            self.next_id += 1
            self.orders.append(o)
        self.metrics["orders"] += 1
        self.log({"kind": "chat", "speaker": speaker, "msg": msg, "for_me": True, "action": "new_job",
                  "playbook": playbook, "multi": multi, "reader": d.reader, "assigned": True})
        self.wake.set()
        return o

    def world_age(self, d: dict, limit: float) -> bool:
        """Is what was saved in d still about this world now: at most `limit` seconds of play ago (the game's own
        clock: a night with the server empty doesn't count), and not from a later game (a new world, an old save)?"""
        tick = getattr(self.g, "tick", 0)
        if d.get("tick") and tick:
            return -4 * 3600 <= (tick - d["tick"]) / 60 <= limit
        return time.time() - float(d.get("saved") or 0) <= limit

    def resume_project(self) -> Project | None:
        """The project that was running when the app last stopped (an update, a new pod), carried on."""
        d = Project.saved(self.project_file)
        if not d or not self.thinker or not self.allow_projects or not self.world_age(d, 1e9):
            return None
        if self.project and self.project.active:
            return None
        self.log({"kind": "project_resume", "goal": d["goal"], "speaker": d["speaker"]})
        self.start_project(d["goal"], d["speaker"], resumed=d)
        return self.project

    def start_project(self, goal: str, speaker: str, resumed: dict | None = None, order: "Order | None" = None) -> str:
        if self.project and self.project.active:
            return f"a project is already running ({self.project.goal[:120]}); it carries on"
        if not self.thinker:
            return "no planner, so no projects"
        if not self.allow_projects:
            return "refused: projects are off here; plan it as an order (in parts with more=true if it's big)"
        self.project = Project(self, goal, speaker, self.project_dir, effort=self.project_effort,
                               deadline=self.project_deadline, style=getattr(self, "project_style", "player"),
                               keep=self.project_file)
        if resumed:
            self.project.resume(resumed)
        elif order is not None and order.project is None:  # the player's task goes on as this project
            self.project.task_id = self.tasks.of(order)["id"]
        self.tasks.of_project(self.project)
        self.projects.append(self.project)
        self.project.task = asyncio.create_task(self._run_project(self.project))
        self.log({"kind": "project_start", "goal": goal, "speaker": speaker})
        return "project started: it runs as a series of orders from now on"

    async def _run_project(self, pr: Project) -> None:
        WORKING_ON.set(None)  # (started from inside an order: that one ends here)
        try:
            st = await pr.run()
        except Exception as e:  # noqa: BLE001
            log.exception("project failed")
            self.log({"kind": "error", "where": "project", "error": repr(e)})
            pr.status = "given_up"
            pr.save()  # not resumed after a restart: it would crash again
            st = "crashed"
        self.log({"kind": "project_end", "goal": pr.goal, "status": st, "summary": pr.summary, "turns": pr.turns,
                  "usd": round(pr.usd, 3), "orders": len(pr.orders)})

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        # a save keeps the character's job queue: jobs a previous session queued (and nobody waits for) would hold up
        # everything this one does (p1 after a resume: its first action waited 10 min behind an old fetch)
        await self.g.cancel("a new session starts")
        rec = await self.g.call("recipes", agent=self.name, detail=True)
        self.recipes = rec.get("recipes") if isinstance(rec, dict) else {}
        self.runner.recipes = self.recipes
        self.items = (await self.g.call("query", what="items")).get("items") or []
        try:  # steps the game's serf mod can't do yet (the app goes live before the mod: live testing)
            ver = str((await self.g.call("ping")).get("version") or "0")
            self.mod_version = tuple(int(x) for x in ver.split(".")[:3])
            self.boxes = self.mod_version >= (0, 6, 0)
            self.tasks.off = self.mod_version < (0, 7, 0)
            if not self.boxes:
                self.mod_limits = "The landfill step doesn't work in this game yet (its serf mod is older)."
            if self.mod_version < (0, 3, 4):
                self.mod_limits = (f"This game runs serf mod {ver}: the sweep step and the map_tags tool don't work "
                                   "in it yet (mine rocks by hand; ask players what places are for).")
        except Exception:  # noqa: BLE001
            pass
        await self.runner.reach_now()
        if self.thinker:
            await self.thinker.start()
        self.load_state()
        self.load_mode()
        self.tasks.load()
        resumed = self.load_orders()
        self._tasks = [asyncio.create_task(self._chat_loop()), asyncio.create_task(self._work_loop()),
                       asyncio.create_task(self._watch_loop()), asyncio.create_task(self._event_loop()),
                       asyncio.create_task(self._board_loop())]
        from .todo_bridge import TodoBridge
        self.todo = TodoBridge(self)  # does nothing unless the game has Todo List with its remote interface
        self._tasks.append(asyncio.create_task(self.todo.loop()))
        if any(o.status == "new" for o in resumed):  # (one that waits for an answer goes on waiting)
            self.wake.set()
            await self.say("back after an update; picking up " + ", ".join(f"#{o.id} {brief(o.text, 40)}"
                                                                         for o in resumed if o.status == "new")[:200])
        kept = self.resume_project()
        if kept:
            await self.say(f"back after an update; carrying on with the project: {brief(kept.goal, 120)}")
        self.resume_advice()
        self.log({"kind": "start", "recipes": len(self.recipes), "items": len(self.items),
                  "kept": {"fuelled": len(self.fuelled), "stocked": len(self.stocked), "watches": len(self.watches)}})

    def save_state(self) -> None:
        """What the keepers look after (burners it fuels, chests it restocks, areas it watches), for the next session
        in the same world: without it a new session's keepers know nothing about the base."""
        if not self.state_path:
            return
        try:
            self.state_path.write_text(json.dumps({"fuelled": [list(x) for x in self.fuelled], "stocked": self.stocked,
                                                   "watches": self.watches}, default=str))
        except OSError as e:
            self.log({"kind": "error", "where": "save_state", "error": repr(e)})

    def save_orders(self) -> None:
        if not self.orders_path:
            return
        keep = [{"id": o.id, "text": o.text, "speaker": o.speaker, "playbook": o.playbook,
                 "points": [list(p) for p in o.points], "notes": o.notes, "t": o.t, "status": o.status,
                 "history": [h[:600] for h in o.history[-2:]], "todo_id": o.todo_id, "todo_rank": o.todo_rank,
                 "speaker_at": list(o.speaker_at) if o.speaker_at else None, "question": o.question}
                for o in self.orders if o.status in ("new", "reading", "working", "thinking", "asking") and not o.project]
        d = {"next_id": self.next_id, "saved": time.time(), "tick": getattr(self.g, "tick", 0), "orders": keep}
        key = json.dumps({**d, "saved": 0, "tick": 0}, sort_keys=True, default=str)
        if key == self._orders_saved:
            return
        try:
            self.orders_path.write_text(json.dumps(d, indent=1, default=str))
            self._orders_saved = key
        except OSError as e:
            self.log({"kind": "error", "where": "save_orders", "error": repr(e)})

    def load_orders(self, max_age: float = 4 * 3600) -> list:
        """The orders that were open when the app last stopped, queued again (a running one starts over: what it built
        is still there)."""
        if not self.orders_path or not self.orders_path.exists():
            return []
        try:
            d = json.loads(self.orders_path.read_text())
        except (OSError, ValueError) as e:
            self.log({"kind": "error", "where": "load_orders", "error": repr(e)})
            return []
        # (a question waits for its answer however long that takes)
        fresh = self.world_age(d, max_age)
        out = []
        for x in d.get("orders") or []:
            if not fresh and not (x.get("question") and x.get("status") == "asking" and self.world_age(d, 1e9)):
                continue
            try:
                o = Order(int(x["id"]), str(x["text"]), str(x["speaker"]), str(x.get("playbook") or "plan"),
                          [tuple(p) for p in x.get("points") or []], t=float(x.get("t") or time.time()))
            except (KeyError, TypeError, ValueError):
                continue
            o.notes = list(x.get("notes") or [])
            if x.get("todo_id") is not None:
                o.todo_id, o.todo_rank = int(x["todo_id"]), int(x.get("todo_rank") or 0)
            if x.get("speaker_at"):
                o.speaker_at = tuple(x["speaker_at"])
            if x.get("status") in ("working", "thinking"):
                o.notes.append("(the serf restarted while on this order: what it built for it is still there)")
            if x.get("history"):  # what the last tries found (live test: a resumed order retried what had just failed)
                o.history = list(x["history"])
                o.notes.append("(before the restart: " + str(x["history"][-1])[:500] + ")")
            if x.get("status") == "asking" and x.get("question"):
                o.status, o.question = "asking", dict(x["question"])
            out.append(o)
        self.orders.extend(out)
        self.next_id = max(self.next_id, int(d.get("next_id") or 1), *(o.id + 1 for o in out))
        self.log({"kind": "resumed", "orders": [o.id for o in out]})
        return out

    def load_mode(self) -> None:
        try:
            if self.mode_path and self.mode_path.exists():
                self.independent = bool(json.loads(self.mode_path.read_text()).get("independent"))
        except (OSError, ValueError, AttributeError) as e:
            self.log({"kind": "error", "where": "load_mode", "error": repr(e)})

    def load_state(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            d = json.loads(self.state_path.read_text())
            self.fuelled = [tuple(x) for x in d.get("fuelled") or []][-40:]
            self.stocked = list(d.get("stocked") or [])[-10:]
            self.watches = [dict(w, at=tuple(w["at"])) for w in d.get("watches") or []][-12:]
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.log({"kind": "error", "where": "load_state", "error": repr(e)})

    async def stop(self) -> None:
        self.save_state()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except BaseException:
                pass
        if self.thinker:
            await self.thinker.stop()
        if self.chat_reader:
            await self.chat_reader.close()
        for t in list(self._advice):
            t.cancel()
        if getattr(self, "advisor", None):
            await self.advisor.close()

    def _set_busy(self, busy: bool) -> None:
        now = time.time()
        if busy and self.busy_since is None:
            self.idle_secs += now - self._idle_mark
            self.busy_since = now
        elif not busy and self.busy_since is not None:
            self.busy_since = None
            self._idle_mark = now

    async def _event_loop(self) -> None:
        """The mod's events for this character: a player sent it away (/serf leave: its jobs were cancelled and its
        items put away) or called it back (/serf join)."""
        while True:
            ev = await self.g.events.get()
            if ev.get("type") == "learn":  # Teach serf: for whichever serf this app runs
                try:
                    await self._learn(ev)
                except Exception as e:  # noqa: BLE001
                    self.log({"kind": "error", "where": "learn", "error": repr(e)})
                continue
            if ev.get("type") == "answer":  # from the question box
                if not await self.answered(str(ev.get("player") or ""), str(ev.get("text") or ""), str(ev.get("id")),
                                           dropped=bool(ev.get("dropped"))):
                    self.log({"kind": "answer_lost", "id": ev.get("id"), "text": ev.get("text")})
                continue
            if ev.get("type") == "task":  # from the Tasks window
                t = asyncio.create_task(self._task_event(ev))  # (a line is read by a model: the next event doesn't wait)
                self._advice.add(t)
                t.add_done_callback(self._advice.discard)
                continue
            if ev.get("type") == "ask":  # typed in the chat window
                try:
                    await self._asked_in_window(ev)
                except Exception as e:  # noqa: BLE001
                    self.log({"kind": "error", "where": "ask", "error": repr(e)})
                continue
            if ev.get("agent") != self.name:
                continue
            if ev.get("type") == "left":
                self.g.away = True
                for o in self.orders:
                    if o.status in ("new", "reading", "working", "thinking", "asking"):
                        o.status = "cancelled"
                if self.project and self.project.active:
                    self.project.stop("the serf left the game")
                self.log({"kind": "left"})
            elif ev.get("type") == "joined":
                self.g.away, self._told_away = False, False
                self.log({"kind": "joined", "position": ev.get("position")})
                await self.say("back. What's next?")

    # ------------------------------------------------------------------ chat
    async def _chat_loop(self) -> None:
        while True:
            c = await self.g.chat.get()
            try:
                await self._on_chat(c)
            except Exception as e:  # noqa: BLE001
                log.exception("chat handling failed")
                self.log({"kind": "error", "where": "chat", "error": repr(e)})

    def _heard(self, who: str, text: str) -> None:
        self.heard.append((time.time(), who, text))
        del self.heard[:-30]

    async def _on_chat(self, c: dict) -> None:
        speaker, msg = str(c.get("player") or "?"), str(c.get("message") or "")
        if speaker == self.name or not msg.strip():
            return
        owner = getattr(self.g, "you", None)  # (stand-ins for the game in tests have none)
        mine = not owner or speaker == owner
        if msg.lstrip().startswith("!"):
            if mine:  # (another player's "!" is theirs and the server's to save)
                await self._flag(speaker, msg.lstrip()[1:].strip())
            return
        named = f"@{self.name}".lower() in msg.lower() or bool(re.match(rf"^\W*{re.escape(self.name)}\b", msg, re.I))
        if not mine:
            # Someone else's line: context only, never a model call (each app would pay for every line in the game).
            self._heard(speaker, msg)
            if named and not self.share:
                if speaker not in self._told_not_mine:
                    self._told_not_mine.add(speaker)
                    # in chat: a player's own app can only reach its own player privately
                    await self.say(f"@{speaker} I'm {owner}'s serf, so I take orders from {owner}. Bring your own: "
                                   "github.com/stirby/factorio-serf")
                return
            if not (self.share and (named or "@all" in msg.lower())):
                return
        called = named or bool(re.search(r"@serf\b", msg, re.I))
        r = self._standing(msg) if called and mine else None  # (whoever may give it orders: a server's serf has no owner)
        if r:
            self.log({"kind": "rules", "text": msg, "reply": r})
            await self.say(r)
            return
        if mine and owner and called and await self._settings_command(msg):
            return
        q = asked(msg, self.name) if getattr(self, "advisor", None) and mine else None
        if q:  # a question for sure: no need to have the line read first, and it works while the serf is away
            self._heard(speaker, msg)
            self._advise(speaker, q)
            return
        if self.g.away:
            if f"@{self.name}".lower() in msg.lower() and not getattr(self, "_told_away", False):
                self._told_away = True
                await self.say("I'm away right now: /serf join brings me back")
            return
        if PING.fullmatch(msg):
            await self._ping(speaker, msg)
            return
        self.metrics["chat_lines"] += 1
        if self.project and self.project.active:
            self.project.hear(speaker, msg)
        explicit = named or "@all" in msg.lower() or bool(owner and mine and re.search(r"@serf\b", msg, re.I))
        if re.fullmatch(rf"\W*@?{re.escape(self.name)}\W*", msg, re.I):
            # just its name (live test: "@serf" and "serf" got no answer at all)
            self._heard(speaker, msg)
            await self.say("yes? what do you need?")
            return
        d = await self._read_chat(speaker, msg, explicit)
        self._heard(speaker, msg)
        self.log({"kind": "chat", "speaker": speaker, "msg": msg, "for_me": d.for_me, "action": d.action,
                  "order": d.order, "playbook": d.playbook, "multi": d.multi, "reply": d.reply, "why": d.why,
                  "reader": d.reader})
        if not (d.for_me or explicit):
            return
        doing = self.current if self.current and self.current.status in ("working", "thinking") else None
        act, target = d.action, (self.order_by_id(d.order) if d.order is not None else None)
        ended = ("done", "failed", "cancelled")
        # an id that doesn't fit the action: go by what the orders are now
        if act == "add_to_queued" and not (target and target.status == "new"):
            act = "change_running" if doing and target is doing else "new_job"
        if act in ("change_running", "note_running") and not doing:
            act = "reopen" if target and target.status in ended else ("new_job" if act == "change_running" else "answer")
        if act == "reopen" and target and target.status == "asking":
            await self.answered(speaker, msg, order=target)
            if d.reply:
                await self.say(d.reply, target)
            return
        if act == "reopen" and not (target and target.status in ended):
            act = "new_job"
        pr = self.project
        if act == "answer" and d.to_project and pr and pr.active and getattr(pr, "question", None):
            await self.answered(speaker, msg)
            if d.reply:
                await self.say(d.reply)
            return
        if act == "new_job":
            await self._chat_order(c, speaker, msg, d, doing)
        elif act == "add_to_queued":
            # more about the job they queued, not another job (live test: three lines about one build became three
            # orders, run one after another)
            target.notes.append(f"{speaker}: {msg}")
            self.tasks.msg(target, speaker, msg)
            self.log({"kind": "added_to_queued", "order": target.id})
            await self.say(d.reply or f"got it, adding that to #{target.id} ({target.text[:40].rstrip()}...)", target)
        elif act in ("change_running", "note_running"):
            await self._change(doing, speaker, msg, act == "change_running")
            if d.reply:
                await self.say(d.reply, doing)
        elif act == "reopen":
            # "not done yet" or a correction after it ended, a stopped job too (live test: "JUST FINISH THE LOGISTICS
            # AUTOMATION I STATED HERE" right after a stop)
            self._reopen(target, speaker, msg)
            if d.reply:
                await self.say(d.reply, target)
        elif act == "stop":
            if doing:
                doing.status = "cancelled"
            # and what's queued (live test: "STOP QUEUEING" stopped the walk, and the same job queued three times ran next)
            self.stopped_t = time.time()
            dropped = [x for x in self.orders if x.status in ("new", "reading", "asking")]
            for x in dropped:
                x.status = "cancelled"
            if dropped:
                self.log({"kind": "dropped", "orders": [x.id for x in dropped]})
            await self.g.cancel("player said stop")
            if self.project and self.project.active:
                self.project.stop(f"stopped by {speaker}")
                await self.say("ok, stopped (the project too; its notes are kept)")
            else:
                await self.say(d.reply or "ok, stopped")
        elif act == "answer" and d.reply:
            await self.say(d.reply)
        elif act in ("wiki", "ask_planner") and getattr(self, "advisor", None):
            self._advise(speaker, re.sub(r"^\W*@\S+\s*", "", msg).strip() or msg)
        elif act == "wiki":
            await self._wiki(speaker, msg)
        elif act == "todo":
            await self._todo_add(speaker, msg, d)
        elif act in ("answer", "ask_planner") and self.thinker:
            if d.reply:
                await self.say(d.reply)
            # (no order id: its words-only answer once closed the order being worked on)
            self.thinker.ask(Request("question", f"{speaker} asked in chat: \"{msg}\"\n{await self._where_words()}"
                                     f"{self._orders_words()}{self._plan_words()}\n"
                                     "Answer briefly with the say tool (look first only if you need to; check facts "
                                     "like research and what's built before saying what's missing). Don't submit a "
                                     "plan unless they asked for work.", None))
        elif act in ("answer", "ask_planner") and explicit:
            await self.say("can't look into that right now (no planner): " + self._orders_words())

    async def _change(self, doing: Order, speaker: str, msg: str, replan: bool) -> None:
        """A player's words about the order it's on: a note, or a change of its plan."""
        doing.notes.append(f"{speaker}: {msg}")
        self.tasks.msg(doing, speaker, msg)
        doing.asked = None  # (if it had asked something, this is what they had to say)
        if self.thinker and doing.status == "thinking":
            self.thinker.ask(Request("report", f"The player added: \"{msg}\"", doing.id))
        elif doing.status == "working" and replan:
            self.log({"kind": "changes_plan", "order": doing.id})
            doing.interrupt = f"{speaker}: {msg}"
            await self.g.cancel("player changed the job")

    def _reopen(self, o: Order, speaker: str, msg: str, show: bool = True) -> None:
        o.notes.append(f"{speaker}: {msg}")
        if show:
            self.tasks.msg(o, speaker, msg)
        o.status = "new"
        o.reopened += 1
        o.misses, o.escalated = 0, False  # a fresh go, at the session's own effort
        o.fail_reason = ""
        self.log({"kind": "reopen", "order": o.id})
        self.wake.set()

    # ------------------------------------------------------------------ the Tasks window
    async def _task_event(self, ev: dict) -> None:
        try:
            await self._task_act(str(ev.get("act")), str(ev.get("player") or ""), ev)
        except Exception as e:  # noqa: BLE001
            log.exception("task event failed")
            self.log({"kind": "error", "where": "task event", "error": repr(e)})

    async def _task_act(self, act: str, speaker: str, ev: dict) -> None:
        if ev.get("agent") not in (None, self.name) or self.g.away:
            return
        text = str(ev.get("text") or "").strip()
        self.log({"kind": "task_event", "act": act, "player": speaker, "id": ev.get("id"), "text": text})
        if act == "new":
            return await self._task_new(speaker, text, ev)
        t = self.tasks.by.get(str(ev.get("id")))
        if not t:
            return
        if act == "rename":
            t["title"] = title_of(text) or t["title"]
            t["named"] = True
            return
        r = self._standing(text) if act == "say" else None
        if r:
            self.log({"kind": "rules", "text": text, "reply": r})
            self.tasks._add(t, speaker, text)
            self.tasks._add(t, self.name, r)
            return
        pr = self.project if self.project and getattr(self.project, "task_id", None) == t["id"] else None
        if t.get("project"):
            if act == "stop" and pr and pr.active:
                pr.stop(f"stopped by {speaker}")
                for o in pr.orders:
                    if o.status in ("new", "working", "thinking"):
                        await self.drop_order(o, "the project was stopped")
            elif act == "say" and pr and pr.active:
                self.tasks._add(t, speaker, text)
                pr.hear(speaker, text)
                cur = next((o for o in pr.orders if o.status in ("working", "thinking")), None)
                if cur:  # what it does right now may be what they mean
                    cur.notes.append(f"{speaker}: {text}")
            elif act in ("say", "again"):
                goal = t["text"] + (f". {speaker} adds: {text}" if text else "")
                self.tasks._add(t, speaker, text or "(try again)")
                if self.project and self.project.active:
                    self.tasks._add(t, self.name, "another project is running; stop that one first, or wait for it")
                    return
                self.project = None
                t["project"] = False
                self.start_project(goal, speaker)
                self.tasks.by.pop(self.project.task_id, None)
                self.project.task_id = t["id"]
                self.tasks.of_project(self.project)
            return
        o = self._order_of(t)
        ended = o.status in ("done", "failed", "cancelled")
        if act == "stop" and not ended:
            await self.drop_order(o, f"{speaker} stopped it")
        elif act == "first" and o.status == "new":
            o.first = max([x.first for x in self.orders]) + 1
        elif act == "again" and ended:
            self._reopen(o, speaker, "try again: it isn't right yet; look at what's there and do what's missing", show=False)
            self.tasks.msg(o, speaker, "(try again)")
        elif act == "say" and text:
            await self._task_say(o, speaker, text, ended)

    async def _task_new(self, speaker: str, text: str, ev: dict) -> None:
        if not text:
            return
        self._heard(speaker, text)

        def made(o: Order) -> None:
            t = self.tasks.of(o)
            t["quiet"], t["ref"] = True, ev.get("ref")
            t["surface"] = ev.get("surface") or t["surface"]
            sp = ev.get("position")
            if isinstance(sp, (list, tuple)) and len(sp) == 2:
                o.speaker_at = (float(sp[0]), float(sp[1]))
            o.acked = "now"  # the window shows that it has it
        r = self._standing(text)
        if r:  # not work: a rule for all work. Its task is done as it comes in, with the answer under it
            o = Order(self.next_id, text, speaker, "plan", [])
            self.next_id += 1
            self.orders.append(o)
            made(o)
            o.status = "done"
            self.tasks.msg(o, self.name, r)
            self.log({"kind": "rules", "text": text, "reply": r})
            return
        talk = ""
        if ev.get("chat"):  # made from an answer in the Ask window: that conversation is what it's about
            try:
                m = (await self.g.call("chat_get", player=speaker, chat=ev["chat"])).get("messages") or []
                talk = "\n".join(f"{'player' if x.get('who') == 'you' else 'you'}: {str(x.get('text'))[:2500]}" for x in m[-4:])
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "task from chat", "error": repr(e)[:200]})
        o = await self.add_order(text, speaker, made)
        if talk:
            o.notes.append(f"(this comes from a chat with the player about their game:\n{talk})")
        if self.on_new_order:
            try:
                await self.on_new_order(o)
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "on_new_order", "error": repr(e)})
        cur = self.current
        if cur and cur.speaker == self.name and cur.text.startswith("(noticed)") and cur.status in ("working", "thinking"):
            await self.drop_order(cur, "a player's order comes first")

    def _order_of(self, t: dict) -> Order:
        """A task's order; one from before a restart is put together again from the task."""
        o = self.order_by_id(int(t["id"]))
        if not o:
            o = Order(int(t["id"]), t["text"], t["by"], "plan", [(float(a), float(b)) for a, b in GPS.findall(t["text"])])
            o.status = {"done": "done", "failed": "failed"}.get(t["status"], "cancelled")
            o.history = [self.tasks.report(t)[-1500:]]
            self.orders.insert(0, o)
        return o

    async def _task_say(self, o: Order, speaker: str, text: str, ended: bool) -> None:
        """A line typed under a task: about that task, whatever else is going on."""
        self._heard(speaker, text)
        if o.status == "asking":
            await self.answered(speaker, text, order=o)
            return
        if o.status in ("new", "reading"):
            o.notes.append(f"{speaker}: {text}")
            o.points.extend((float(a), float(b)) for a, b in GPS.findall(text))
            self.tasks.msg(o, speaker, text)
            return
        d = await self._read_chat(speaker, f"@{self.name} (about #{o.id}, \"{title_of(o.text, 200)}\") {text}", True)
        self.log({"kind": "task_line", "order": o.id, "action": d.action, "reply": d.reply, "why": d.why, "reader": d.reader})
        ended = o.status in ("done", "failed", "cancelled")  # (it may have ended while the line was read)
        if d.action in ("answer", "ask_planner", "wiki") or (d.action == "none" and not d.reply):
            self.tasks.msg(o, speaker, text)
            if d.action == "answer" and d.reply:
                await self.say(d.reply, o)
            elif getattr(self, "advisor", None):
                try:
                    raw = await self.advisor.answer(speaker, text, "The question is about this task:\n"
                                                    + self.tasks.report(self.tasks.of(o)))
                    self.tasks.msg(o, self.name, raw)
                except Exception as e:  # noqa: BLE001
                    self.tasks.msg(o, self.name, f"couldn't look into that: {str(e)[:150]}")
            else:
                await self.say(d.reply or "can't look into that right now", o)
            return
        o.points.extend((float(a), float(b)) for a, b in GPS.findall(text))
        if d.action == "stop" and not ended:
            self.tasks.msg(o, speaker, text)
            await self.drop_order(o, f"{speaker} stopped it")
        elif ended:
            self._reopen(o, speaker, text)
        else:
            await self._change(o, speaker, text, d.action != "note_running")
        if d.reply:
            await self.say(d.reply, o)

    async def _chat_order(self, c: dict, speaker: str, msg: str, d: ChatDecision, doing) -> None:
        o = Order(self.next_id, msg, speaker, d.playbook, [(float(a), float(b)) for a, b in GPS.findall(msg)])
        o.multi = d.multi
        sp = c.get("position")
        if isinstance(sp, (list, tuple)) and len(sp) == 2:
            o.speaker_at = (float(sp[0]), float(sp[1]))
        self.next_id += 1
        self.orders.append(o)
        self.tasks.of(o)
        self.metrics["orders"] += 1
        if self.on_new_order:  # e.g. jev/capture.py: a save of the world as the player asked, before any work
            try:
                await self.on_new_order(o)
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "on_new_order", "error": repr(e)})
        if doing and doing.speaker == self.name and doing.text.startswith("(noticed)"):
            # something it noticed by itself waits for a player's order
            doing.status = "cancelled"
            self.log({"kind": "preempt", "order": doing.id, "by": o.id})
            await self.g.cancel("a player's order comes first")
        elif doing:
            waiting = sum(1 for x in self.orders if x.status == "new")
            await self.say(d.reply or ("got it, I'll do that next" if waiting <= 1 else f"got it, that's #{waiting} in "
                                                                                          "my queue"), o)
            o.acked = "queued"
        elif d.reply:
            await self.say(d.reply, o)
            o.acked = "now"
        self.wake.set()

    async def _read_chat(self, speaker: str, msg: str, explicit: bool, assigned: bool = False) -> ChatDecision:
        """Opus's decision on a chat line (or an assigned order's playbook); plain rules when Opus can't be asked:
        an @ is a job for the planner, a plain "stop" still stops."""
        if self.chat_reader:
            try:
                return await self.chat_reader.decide(await self._chat_situation(speaker, msg, explicit, assigned))
            except ChatReaderError as e:
                self.log({"kind": "error", "where": "chat reader", "error": str(e)})
        if not assigned and re.match(r"^\W*(@\S+\s*)?(stop|cancel|halt|wait)\b", msg.strip(), re.I):
            return ChatDecision(True, "stop", reader="rules")
        if explicit or assigned:
            return ChatDecision(True, "new_job", multi=assigned, reader="rules")
        return ChatDecision(False, "none", reader="rules")

    async def _chat_situation(self, speaker: str, msg: str, explicit: bool, assigned: bool = False) -> dict:
        """What the chat reader needs to place a line: the conversation, the running job and its step, the queue, what
        ended lately and why, where the serf is and what it carries."""
        now = time.time()
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        sit: dict = {"me": self.name, "speaker": speaker, "message": msg, "names_me": explicit,
                     "players_online": getattr(self.g, "players", None), "my_last_line": self.last_said,
                     "seconds_since_my_last_line": round(now - self.last_said_t) if self.last_said else None,
                     "recent_chat": [f"{now - t:.0f}s ago {who}: {text[:200]}" for t, who, text in self.heard[-12:]]}
        if assigned:
            sit["assigned"] = ("given through the Todo List or by a project, not said in chat: it is a new_job; pick "
                               "its playbook and multi")
        if cur:
            r = {"id": cur.id, "text": cur.text[:300], "status": "planning it" if cur.status == "thinking" else "working"}
            v = getattr(self, "view", None)
            if v and v.get("order") == cur.id and v.get("steps"):
                i = next((k for k, st in enumerate(v["states"]) if st in ("run", "fail")), None)
                if i is not None:
                    r["step"] = f"{i + 1} of {len(v['steps'])}: {v['steps'][i][:100]}"
                # the whole plan: "are you requesting pumpjacks?" was answered "no" from the order's words while the
                # plan's first step requested 27 (30 Oct)
                r["plan"] = {"goal": str(v.get("goal") or "")[:200],
                             "steps": [f"{k + 1}. [{st}] {t[:90]}" for k, (t, st) in
                                       enumerate(zip(v["steps"], v["states"]))][:20]}
            if cur.notes:
                r["notes"] = cur.notes[-3:]
            if getattr(cur, "asked", None):
                r["it_asked_the_player"] = cur.asked[:200]
            sit["running"] = r
        sit["queued"] = [{"id": x.id, "text": x.text[:200], "by": x.speaker, "secs_ago": round(now - x.t)}
                         for x in self.orders if x.status == "new"][:8]
        waits = [{"id": x.id, "job": x.text[:120], "question": x.question["text"][:400], "choices": x.question["choices"]}
                 for x in self.orders if x.status == "asking" and x.question]
        if waits:
            sit["waiting_for_answer"] = waits
        if self.project and self.project.active and getattr(self.project, "question", None):
            sit["project_question"] = self.project.question["text"][:400]
        sit["recent_ended"] = [{"id": x.id, "text": x.text[:200], "status": x.status, "why": x.fail_reason[:200],
                                "mins_ago": round((now - (x.ended_t or x.t)) / 60, 1)}
                               for x in reversed([x for x in self.orders if x.status in ("done", "failed",
                                                                                          "cancelled")][-5:])]
        if self.project and self.project.active:
            sit["project"] = self.project.goal[:200]
        try:
            me = await self.g.me()
            sit["where"] = (f"on {me.get('surface') or 'nauvis'} at [gps={me['position'][0]:.0f},"
                            f"{me['position'][1]:.0f}]")
            sit["carrying"] = items_words(me.get("inventory"), 10)
            if me.get("requests"):  # its own logistic requests (mod 0.4.1)
                sit["requesting_from_robots"] = items_words(me["requests"], 10)
        except Exception:  # noqa: BLE001
            pass
        return sit

    async def _tags_near(self, at, radius: float = 40) -> str:
        """The players' map tags near a spot: how they name purpose-built chests and machines (live test: rock loot went
        into two passive providers that fed the foundry belts)."""
        try:
            r = await self.g.call("tags", center=[float(at[0]), float(at[1])], radius=radius, limit=12)
        except Exception:  # noqa: BLE001  (a mod before 0.3.4)
            return ""
        tags = [t for t in r.get("tags") or [] if t.get("text") or t.get("icon")]
        if not tags:
            return ""
        return ("\nMap tags near there (players' names for places and chests; respect what they're for): "
                + "; ".join(f"\"{t.get('text') or t.get('icon')}\" at [gps={t['x']:g},{t['y']:g}]" for t in tags) + ".")

    async def _learn(self, ev: dict) -> None:
        """Teach serf (a player's blueprint or book: the toolbar button, Ctrl+Shift+T or /serf learn): each blueprint
        into the learned designs (jev/blueprints.py), which a stamp step builds by name (live test: nothing handled
        the event, so taught blueprints were dropped and the player found the serf "can't access game blueprints")."""
        from . import blueprints as bp
        got, bad = [], []
        for d in ev.get("designs") or []:
            name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(d.get("name") or "design")).strip("-")[:36] or "design"
            if bp.is_builtin(name):
                name += "-t"
            try:
                info = await self.g.call("blueprint_info", string=d["string"], timeout=30)
                note = f"taught by {ev.get('player')}" + (f" from the book {ev['book']}" if ev.get("book") else "")
                bp.save_learned(name, d["string"], info, note, {"by": ev.get("player"), "tick": ev.get("tick")})
                got.append(f"{name} ({info['size'][0]}x{info['size'][1]})")
            except Exception as e:  # noqa: BLE001
                bad.append(f"{name}: {e}"[:120])
        self.log({"kind": "learned", "player": ev.get("player"), "designs": got, "failed": bad})
        if got:
            await self.say(f"learned {len(got)}: " + ", ".join(got[:8]) + (" ..." if len(got) > 8 else "")
                           + ". Ask me to build one by name.")
        if bad:
            await self.say("couldn't learn " + "; ".join(bad[:3]))

    async def library(self) -> list[dict]:
        """The library as it is now (a player may have just edited it), copied outside the save too."""
        from . import designs as dz
        self.designs = await dz.fetch(self.g)
        try:
            n = await dz.backup(self.g, self.designs)
            if n:
                self.log({"kind": "library_backup", "designs": n})
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "library_backup", "error": repr(e)[:200]})
        return self.designs

    def _taught_words(self) -> str:
        """The blueprints players taught it, for the planner."""
        from . import blueprints as bp
        try:
            d = bp.learned_dir()
            ds = [json.loads(f.read_text()) for f in sorted(d.glob("*.json"))] if d.is_dir() else []
        except (OSError, ValueError):
            return ""
        if not ds:
            return ""
        return ("Blueprints players taught you (build one with {\"do\": \"stamp\", \"name\": N, \"x\": X, \"y\": Y}, "
                "X,Y = where its centre goes; it fetches or crafts what it needs): "
                + "; ".join(f"{x['name']} {x['size'][0]}x{x['size'][1]}" + (f" ({x['description'][:60]})"
                                                                         if x.get("description") else "")
                            for x in ds[:30]) + ".")

    async def _ping(self, speaker: str, msg: str) -> None:
        """A map ping (the player's chat line is only a [gps] tag): remembered as their last ping. It answers the
        serf's own "ping where you want it" (that order gets the spot, reopened if it had ended), and one right after
        the player's newest order belongs to it. Any other ping stays quiet: in multiplayer most pings are for people
        (live test: "the serf should be able to ask me 'ping where you want me to build that'")."""
        m = GPS.search(msg)
        x, y = float(m.group(1)), float(m.group(2))
        sm = re.search(r"\[gps=[^,\]]+,[^,\]]+,([^\]]+)\]", msg)
        now = time.time()
        self.pings[speaker] = (x, y, sm.group(1) if sm else None, now)
        self.log({"kind": "ping", "speaker": speaker, "at": [x, y], "surface": sm.group(1) if sm else None})
        o = next((q for q in self.orders if q.speaker == speaker and q.status == "asking"), None)
        if o:  # with the box, the mod put the ping into the answer; without it, the ping is the answer
            if not self.boxes:
                await self.answered(speaker, msg, order=o)
                await self.say(f"got it, [gps={x:g},{y:g}]")
            return
        if self.asked_ping and now - self.asked_ping[0] < 300:
            o = next((q for q in self.orders if q.id == self.asked_ping[1] and q.speaker == speaker), None)
        if o is None:
            o = next((q for q in reversed(self.orders) if q.speaker == speaker and q.status in ("new", "thinking", "working")
                      and now - q.t < 120), None)
        if o is None:
            return
        self.asked_ping = None
        note = f"{speaker} pinged [gps={x:g},{y:g}]"
        o.notes.append(note)
        o.points.append((x, y))
        self.log({"kind": "ping_for", "order": o.id, "status": o.status})
        if o.status in ("done", "failed", "cancelled"):
            o.status = "new"
            o.reopened += 1
            # the spot it asked for: a fresh go, not a "failed" replan at max (30 Oct: the player's first order got
            # its first real plan 19.5 min after the ping)
            o.misses, o.escalated = 0, False
            self.log({"kind": "reopen", "order": o.id})
            self.wake.set()
        elif o.status == "thinking" and self.thinker:
            self.thinker.ask(Request("report", f"{note}: the spot for this order", o.id))
        elif o.status == "working" and o is self.current:
            o.interrupt = note  # the running plan didn't have the spot: replan with it
        await self.say(f"got it, [gps={x:g},{y:g}]")

    def _ping_words(self) -> str:
        """Players' recent map pings, for the planner ("build it at my ping")."""
        now = time.time()
        recent = [f"{p} [gps={x:g},{y:g}]" + (f" on {sf}" if sf else "") + f" {now - t:.0f}s ago"
                  for p, (x, y, sf, t) in self.pings.items() if now - t < 900]
        return ("Players' last map pings: " + "; ".join(recent) + ".") if recent else ""

    def _next_order(self, queued: list | None = None):
        """What runs next: orders given in chat (and the serf's own), oldest first; then Todo List tasks in the list's
        order, so a player's sort arrows set what comes first."""
        q = [x for x in self.orders if x.status == "new"] if queued is None else queued
        ahead = max(q, key=lambda x: x.first, default=None)
        if ahead and ahead.first:
            return ahead
        chat = [x for x in q if x.todo_id is None]
        if chat:
            return chat[0]
        return min(q, key=lambda x: x.todo_rank) if q else None

    def queue_position(self, o, queued: list) -> int:
        order = sorted(queued, key=lambda x: (-x.first, x.todo_id is not None, x.todo_rank if x.todo_id is not None else 0,
                                              self.orders.index(x)))
        return order.index(o) + 1 if o in order else len(order) + 1

    def order_by_id(self, oid: int):
        return next((x for x in self.orders if x.id == oid), None)

    async def drop_order(self, o, why: str) -> None:
        was = o.status
        o.status = "cancelled"
        self.log({"kind": "dropped", "orders": [o.id], "why": why})
        if was in ("working", "thinking") and o is self.current:
            await self.g.cancel(why)

    async def _flag(self, speaker: str, note: str) -> None:
        """Live testing: "! that was wrong, I meant..." marks this moment for the developer. Logged with what the serf
        was doing; the hook (jev/capture.py) saves the world and the last minutes of the log; only the player who
        flagged sees the confirmation."""
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        ctx = {"current": {"id": cur.id, "text": cur.text, "status": cur.status} if cur else None,
               "last": [{"id": x.id, "text": x.text[:200], "status": x.status} for x in self.orders[-3:]],
               "queued": [x.id for x in self.orders if x.status == "new"]}
        self.log({"kind": "flag", "speaker": speaker, "note": note, **ctx})
        where = None
        if self.on_flag:
            try:
                where = await self.on_flag(speaker, note, ctx)
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "on_flag", "error": repr(e)})
        await self.tell(speaker, "flag saved" + (f" ({where})" if where else " in your serf's log"))

    @staticmethod
    def _planet_words(me: dict) -> str:
        """Which planet it's on and where it can hop (live test on Vulcanus: "teleport back to nauvis spawn" became a
        walk to Vulcanus's 0,0)."""
        sf = str(me.get("surface") or "nauvis")
        others = [x for x in (me.get("planets") or []) if x != sf]
        out = f"You're on {sf}: coordinates and 'spawn' are this planet's."
        if others:
            out += (f" A hop step takes you to the spawn of {', '.join(others)} (empty-handed: it stores what you "
                    "carry in chests first).")
        return out

    def _plan_words(self) -> str:
        """The plan it's running, step by step, for a question about what it's doing (30 Oct: "No, not pumpjacks"
        while its plan was requesting 27)."""
        v = getattr(self, "view", None)
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        if not (v and cur and v.get("order") == cur.id and v.get("steps")):
            return ""
        steps = "; ".join(f"{k + 1}. [{st}] {t[:80]}" for k, (t, st) in enumerate(zip(v["steps"], v["states"])))
        return f"\nThe plan you're running for #{cur.id} ({v.get('goal') or ''}): {steps[:1500]}"

    async def _others_words(self) -> str:
        """Other players' serfs in this world: where each is and what it's doing, so a plan stays out of their way
        (in multiplayer every player can bring one; 2026-11-01: "how are the serfs not going to collide")."""
        try:
            agents = (await self.g.call("list")).get("agents") or []
        except Exception:  # noqa: BLE001
            return ""
        out = []
        for a in agents if isinstance(agents, list) else []:
            if a.get("name") == self.name or not a.get("alive"):
                continue
            pos, job = a.get("position") or [0, 0], a.get("job") if isinstance(a.get("job"), dict) else {}
            doing = " ".join(str(x) for x in (job.get("op"), job.get("what")) if x) or "idle"
            if job.get("walking_to"):
                doing += f", walking to {fmt_xy(job['walking_to'])}"
            out.append(f"{a['name']}" + (f" ({a['owner']}'s)" if a.get("owner") else "") + f" at {fmt_xy(pos)}: "
                       + doing + (f", {a['queued']} queued" if a.get("queued") else ""))
        if not out:
            return ""
        return ("\n\nOther serfs here (other players' teammates): " + "; ".join(out[:6]) + ". Don't build over, mine, "
                "or take items from what they're working on; pick another spot or other chests if yours would cross "
                "theirs, and say so.")

    async def _where_words(self) -> str:
        try:
            return self._planet_words(await self.g.me()) + "\n"
        except Exception:  # noqa: BLE001
            return ""

    def _orders_words(self) -> str:
        """Its own orders, for answering about them (live test: "what is number 1 in your queue" got "nothing
        queued" while two were)."""
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        q = [x for x in self.orders if x.status == "new"]
        out = "Your orders: " + (f"working on #{cur.id} \"{cur.text[:160]}\" ({cur.status})" if cur else "none running")
        if q:
            out += "; queued: " + "; ".join(f"#{x.id} \"{x.text[:120]}\"" for x in q[:5])
        return out + "."

    # ------------------------------------------------------------------ work
    async def _work_loop(self) -> None:
        while True:
            o = self._next_order()
            if not o:
                self._set_busy(False)
                self.wake.clear()
                await self.wake.wait()
                continue
            self.current = o
            WORKING_ON.set(o)
            o.status, o.first = "working", 0
            self._set_busy(True)
            t0 = time.time()
            try:
                await self.runner.tidy()  # full pockets quietly break mining, taking and crafting
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "tidy", "error": repr(e)})
            if o.speaker not in (self.name, "project", "planner"):
                # following a player is a standing job: a new order comes first (live test: the next order's walk
                # waited behind it, and the serf stood still)
                try:
                    ls = (await self.g.call("list")).get("agents") or []  # {"agents": [...]}
                    me = next((x for x in ls if x.get("name") == self.name), {})
                    if (me.get("job") or {}).get("op") == "follow":
                        await self.g.cancel("a new order comes before following")
                except Exception as e:  # noqa: BLE001
                    self.log({"kind": "error", "where": "follow cancel", "error": repr(e)})
            o.parked = False
            pre = await self._mine_near(o)  # what the character had already built there
            self.runner.abort = lambda o=o: o.status == "cancelled"
            try:
                ok = await self._do_order(o)
                if (ok and o.asked and not o.parked and o.plans and not o.project and o.status != "cancelled"
                        and o.speaker not in (self.name, "project", "planner")):
                    # it asked in chat and ended there: the question stands until it's answered, not "done"
                    # (28 Dec 2026: "ping the 3 farms", then closed as done after two minutes)
                    self._park(o, {"text": o.asked})
                    o.parked = True
                if o.parked:
                    self.log({"kind": "order_waits", "order": o.id, "secs": round(time.time() - t0, 1)})
                    self.runner.abort = None
                    await self.g.status(text="")
                    if self.current is o:
                        self.current = None
                    WORKING_ON.set(None)
                    continue
                if o.status != "cancelled":
                    o.status = "done" if ok else "failed"
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.exception("order failed")
                self.log({"kind": "error", "where": "order", "error": repr(e)})
                o.status = "failed"
            finally:
                self.runner.abort = None
            self.log({"kind": "order_end", "order": o.id, "status": o.status, "secs": round(time.time() - t0, 1),
                      "plans": o.plans})
            if self.on_order_end:
                try:
                    await self.on_order_end(o, time.time() - t0)
                except Exception as e:  # noqa: BLE001
                    self.log({"kind": "error", "where": "on_order_end", "error": repr(e)})
            if o.status == "done" and pre is not None:  # exactly what this order built, for "two more like it"
                post = await self._mine_near(o, full=True)
                o.built = [e for u, e in (post or {}).items() if u not in pre]
            if (o.status == "done" and o.focus and o.speaker != self.name
                    and (o.plans > 0 or o.quick or o.playbook == "fix")):
                self._add_watch(o)
            if self.thinker and (o.plans >= 2 or (o.status == "failed" and o.plans >= 1)):
                self.thinker.ask(Request("lesson", f"Order {o.id} (\"{o.text}\") took {o.plans} plans and ended "
                                         f"{o.status}. What went wrong: " + " | ".join(h[:300] for h in o.history[-3:]) +
                                         "\nWrite ONE general rule (no coordinates, max 2 sentences) that would have "
                                         "made your first plan work, with save_lesson. Then end your turn. Don't submit "
                                         "a plan.", None))
            WORKING_ON.set(None)
            await self.g.status(text="")

    async def _do_order(self, o: Order) -> bool:
        self.log({"kind": "order", "order": o.id, "text": o.text, "playbook": o.playbook, "points": o.points})
        if o.next_plan and o.speaker == "planner":  # the planner's follow-up: run its plan
            return await self._planned(o, f"Your follow-up: {o.text}")
        if o.resumed_by_answer:
            o.resumed_by_answer = False
            return await self._planned(o, f"Order {o.id} from {o.speaker}, which waited for their answer to your question: "
                                          f"\"{o.text}\"\n{o.notes[-1]}\nWhat you did for it before still stands. Go on with it."
                                       + (" What happened before: " + " | ".join(h[:400] for h in o.history[-2:])
                                          if o.history else ""))
        if o.reopened == 1 and o.quick and o.quick_plan and o.quick_plan.get("expect") \
                and not self._says_what_is_wrong(o.notes[-1] if o.notes else ""):
            # "not done yet" after a fast path: first look again. If its checks still pass, it's running (maybe
            # just not for long yet), and the planner isn't needed. Said twice, it's something else the player
            # wants: the planner.
            ok, report = await self._verify(o, o.quick_plan)
            self.log({"kind": "recheck", "order": o.id, "ok": ok, "report": str(report)[:300]})
            if ok:
                await self.say(f"it's running: {o.quick_plan.get('goal', 'the build')}. Give it a few minutes")
                return True
            o.notes.append(f"(the actor's checks now: {report})")
        if o.reopened and o.quick:
            # it isn't done after a fast path built it: running that path again builds a second copy beside the first,
            # so the planner changes or extends what's there
            what = Counter(e["name"] for e in o.built if isinstance(e, dict) and e.get("name"))
            built = ", ".join(f"{n} {k}" for k, n in what.most_common(8)) or "nothing it could find afterwards"
            return await self._planned(o, f"Reopened order from {o.speaker}: \"{o.text}\"\n\nThe actor built it "
                                          f"itself ({built}) and said it was done; the player says it isn't. Change or "
                                          "extend what's there to do what they ask; don't build it all again.")
        if time.time() - getattr(self, "_recipes_t", 0) > 120:  # research unlocks recipes during a game
            try:
                rec = await self.g.call("recipes", agent=self.name, detail=True)
                if isinstance(rec, dict) and rec.get("recipes"):
                    self.recipes = rec["recipes"]
                    self.runner.recipes = self.recipes
                self._recipes_t = time.time()
            except Exception:  # noqa: BLE001
                pass
        await self.g.status(text="")  # the task line shows the order; steps fill this in
        if o.project is None and o.speaker != self.name and self.thinker and self.allow_projects \
                and OBVIOUS.search(o.text):
            goal = re.sub(r"@\S+\s*", "", o.text).strip()
            r = self.start_project(goal, o.speaker, order=o)
            await self.say("on it, as a project: I'll break it into jobs and keep you posted" if r.startswith("project")
                           else r)
            return True
        if o.playbook == "fix" and o.focus:
            await self.starting(o, "taking a look")
            wide = await decide.scope(self.jev, o.text)
            detailed = self._detailed(o.text)
            self.log({"kind": "scope", "order": o.id, "wide": round(wide, 3), "detailed": detailed})
            # an order that says what to do ("1) the coal belt at ... 2) ...") is the planner's after the point fix:
            # the wide sweep fixes whatever it finds and ignores what was asked (in the campaigns, 18 of 33 detailed
            # orders it closed came straight back as "still broken"; 1 of 23 that went point fix -> planner did)
            r = await (self._fix_wide(o) if wide >= 0.6 and not detailed else self._fix(o))
            if r is True:
                if o.speaker == self.name and o.text.startswith("(noticed) "):
                    await self.say(f"noticed and fixed: {o.text[len('(noticed) '):][:160]}")
                return True
            if o.speaker == self.name and isinstance(r, str) and r.startswith("I already did"):
                # a watch found it and it's fixed; what's left there it can't fix alone (p11: every refuelled burner
                # line closed "failed" because a starved furnace sat nearby): done, and keep watching the spot
                self.log({"kind": "watch_partial", "at": o.focus, "why": str(r)[:300]})
                return True
            if o.speaker == self.name:  # a watch found it: don't spend a plan on it, stop watching that spot
                self.watches = [w for w in self.watches if w["at"] != o.focus]
                self.log({"kind": "watch_drop", "at": o.focus, "why": str(r)[:300]})
                return False
            report = r or "I found no fault I could fix on my own."
            return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor's quick look: {report}")
        # only a plain "50 plates to that chest": a project's order to move stock between chests that also named "the 41
        # labs" was read as "bring 41 labs" (27 Dec 2026)
        if o.playbook == "deliver" and (o.focus or o.speaker != self.name) and not o.project and len(o.points) <= 1:
            r = await self._deliver(o)
            if r is True:
                return True
            # no items it could read ("steel from [gps] pls, 3 furnaces, into a chest" is a build): the other fast
            # paths get a look before the planner
            if r != "couldn't tell which items":
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried to "
                                              f"deliver it itself and couldn't: {r}")
        pairs = PAIR.findall(o.text)
        if len(pairs) >= 2:
            # an order that lists belt start/end pairs: the router lays them all, no planning needed
            await self.say(f"on it: routing {len(pairs)} belts")
            r = await self._route(o, pairs)
            if r is True:
                return True
            return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried the belt "
                                          f"router itself: {r}")
        # an order listing several jobs ("1) add 10 drills ... 2) swap the furnaces ...") is the planner's: a quick
        # path does the one thing it recognises and calls the whole order done (p2: two furnaces upgraded at the
        # first point, "done" in 28 s, the drills never added)
        if self._numbered(o.text):
            o.multi = True
        if (not o.multi and re.search(r"\b(upgrade|swap|replace|in place of|instead of)", o.text, re.I) and o.focus
                and self.quick_build):
            r = await self._quick_upgrade(o)
            if r is True or r is False:
                return r
            if isinstance(r, str):
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried the "
                                              f"swap itself and it didn't finish: {r}")
        if not o.multi and re.search(r"\b(research|tech|unlock)", o.text, re.I) and not o.points:
            r = await self._quick_research(o)
            if r:
                return True
        if not o.multi and o.points and self.quick_build:
            r = await self._quick_copy(o)
            if r is True or r is False:
                return r
            if isinstance(r, str):
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried to copy "
                                              f"the earlier build itself and it didn't work out: {r}\nWhat it built is "
                                              "still there.")
        if not o.multi and o.focus and self.quick_build:
            r = await self._quick_mine(o)
            if r is True or r is False:
                return r
            if isinstance(r, str):
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried to set up "
                                              f"the mine itself and it didn't work out: {r}\nWhat it built is still "
                                              "there.")
        if not o.multi and o.focus and self.quick_build:
            r = await self._quick(o)
            if r is True:
                return True
            if r is False:
                return False
            if isinstance(r, str):
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried a quick "
                                              f"build itself and it didn't work out: {r}\nWhat it built is still there.")
        if not o.multi and len(o.points) >= 2 and self.quick_build:
            r = await self._quick_belt(o)
            if r is True:
                return True
            if r is False:
                return False
            if isinstance(r, str):
                return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"\n\nThe actor tried to "
                                              f"belt it over itself and it didn't work out: {r}\nWhat it built is "
                                              "still there.")
        await self.starting(o)
        return await self._planned(o, f"New order from {o.speaker}: \"{o.text}\"")

    async def _route(self, o: Order, pairs) -> bool | str:
        step = {"do": "route", "pairs": [{"name": n, "from": [float(a), float(b)], "to": [float(c), float(d)]}
                                         for n, a, b, c, d in pairs]}
        # "You have 240 transport-belt, 220 underground-belt; ..." -> the kit (it may not be in the pocket yet)
        m = re.search(r"[Yy]ou have ([^;.]*\d[^;.]*)", o.text)
        if m:
            kit = {it: int(n) for n, it in re.findall(r"(\d+) ([a-z][a-z-]+)", m.group(1)) if "belt" in it}
            if kit:
                step["kit"] = kit
        r = await self.runner.run(step)
        self.log({"kind": "step", "order": o.id, "i": 0, "step": {"do": "route", "pairs": len(pairs)},
                  "ok": r.get("ok"), "msg": r.get("msg")})
        if not r.get("ok"):
            return str(r.get("msg"))
        self.metrics["fast_path"] += 1
        await self.say("belts are down, items should start flowing")
        return True

    # ------------------------------------------------------------------ watching what it built
    WATCH_KINDS = {"no_fuel", "output_full", "chest_full", "no_power", "boiler_fuel", "belt_reversed", "belt_gap"}
    HEAL_KINDS = {"no_fuel", "boiler_fuel", "no_power"}  # fixed without asking when a plan's checks fail

    def _add_watch(self, o: Order) -> None:
        conds = [c for c in (getattr(o, "watch_what", None) or []) if isinstance(c, str)][:5]
        for p in (o.points[:3] or [o.focus]):
            if any(abs(w["at"][0] - p[0]) < 8 and abs(w["at"][1] - p[1]) < 8 for w in self.watches):
                continue
            self.watches.append({"at": p, "radius": 16, "what": conds, "order": o.id, "t": time.time()})
        self.watches = self.watches[-12:]

    async def _watch_loop(self) -> None:
        """While idle: look at the areas it built; fix what code can see (fuel, full chests, power, belts)."""
        while True:
            await asyncio.sleep(self.watch_every)
            self.save_state()
            if self._busy() or self.g.away or self.g.empty or not self.independent:
                continue
            # chests a plan stocked by hand (e.g. coal for a boiler or plastic plant): top them up before they run dry
            for c in list(self.stocked):
                if self._busy():  # an order came in: it goes first (a round of restocks can take minutes)
                    break
                try:
                    w = await self.world((c["x"], c["y"]), 2)
                    e = w.at(c["x"], c["y"])
                    if not e or "chest" not in str(e.get("name")):  # gone, or rebuilt as something else (q6: a belt)
                        self.stocked.remove(c)
                        continue
                    have = (e.get("inv") or {}).get(c["item"], 0)
                    if have < c["count"] * 0.2:
                        # only what storage and pockets hold: not grabbed off the base's own belts, not crafted
                        st = await self.g.call("stored", agent=self.name, item=c["item"])
                        pocket = (await self.runner.refresh_inventory()).get(c["item"], 0)
                        n = min(c["count"] - have, int(st.get("in_storage_total") or 0) + pocket)
                        self.log({"kind": "restock", "chest": [c["x"], c["y"]], "item": c["item"], "have": have,
                                  "n": n})
                        if n < max(5, c["count"] * 0.1):
                            continue
                        await self.say(f"topping up {c['item']} in the chest at [gps={c['x']:.0f},{c['y']:.0f}]")
                        r = await self.runner.run({"do": "insert", "x": c["x"], "y": c["y"], "item": c["item"],
                                                   "count": n, "no_grab": True})
                        if r.get("ok"):
                            c["topped"] = c.get("topped", 0) + 1
                            c["moved"] = c.get("moved", 0) + n
                except Exception as ex:  # noqa: BLE001
                    self.log({"kind": "error", "where": "restock", "error": repr(ex)})
            if self._busy():
                continue
            try:
                await self.runner.tidy()
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "tidy", "error": repr(e)})
            if self._busy():
                continue
            await self._top_up_burners()
            if not self.watches or self._busy():
                continue
            try:
                for wt in list(self.watches):
                    if self._busy():
                        break
                    w = await self.world(wt["at"], wt["radius"])
                    # a machine whose output nothing takes is full by design (no output inserter): not a fault here
                    fl = [f for f in w.faults() if f["kind"] in self.WATCH_KINDS and f.get("fixes") and f.get("u")
                          and abs(f["at"][0] - wt["at"][0]) <= wt["radius"] and abs(f["at"][1] - wt["at"][1]) <= wt["radius"]
                          and not (f["kind"] == "output_full" and f["fixes"][0].get("do") == "take")
                          and not self._buffer(w, f)]
                    # the grid powering what it built running out of boiler fuel: keep the lights on (wherever the
                    # boilers are)
                    dark = [f for f in w.faults() if f["kind"] == "boiler_fuel" and f.get("boilers")]
                    if dark and not fl:
                        self.log({"kind": "watch_power", "at": wt["at"], "what": dark[0]["text"]})
                        await self.say(f"noticed: {dark[0]['text']}. refuelling them")
                        await self._refuel_grid(w, dark[0]["grid"])
                        continue
                    # (conditions in words the planner asked to watch for were judged by Jev: 5,926 asks in live play,
                    # never one alert, as it never saw coordinates. Only what code can see is watched now.)
                    found = fl[0]["text"] if fl else None
                    if found:
                        self.log({"kind": "watch_hit", "at": wt["at"], "what": found})
                        o = Order(self.next_id, f"(noticed) {found}", self.name, "fix", [wt["at"]])
                        self.next_id += 1
                        self.orders.append(o)
                        # said once it's fixed, not now (30 Oct: "noticed: ... fixing it", then the fix path dropped it)
                        self.wake.set()
                        break
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "watch", "error": repr(e)})

    # ------------------------------------------------------------------ thinker
    def _thinker_tools(self) -> dict:
        async def area(a):
            x, y = float(a["x"]), float(a["y"])
            r = int(min(64, max(6, int(a.get("radius", 20)))))
            w = await self.world((x, y), r)
            out = w.summary(coords=True)
            fl = w.faults()
            if fl:
                out["faults"] = [{"problem": f["text"], "fixes": [x.get("text") for x in f.get("fixes", [])]}
                                 for f in fl[:20]]
            out["center"] = fmt_xy((x, y))
            out["radius"] = r
            return json.dumps(out, separators=(",", ":"))

        async def find(a):
            name = a["name"]
            out = {}
            if name == "water":
                out = await self.g.call("find", agent=self.name, name="water", limit=int(a.get("limit", 3)))
            else:
                if name in self.items:
                    try:
                        out["stored"] = await self.g.call("stored", agent=self.name, item=name)
                    except Exception as e:  # noqa: BLE001
                        out["stored"] = repr(e)
                try:
                    far = 1024 if name in ("crude-oil", "uranium-ore") else 256  # oil is usually far out
                    out["world"] = await self.g.call("find", agent=self.name, name=name, limit=int(a.get("limit", 5)),
                                                     max_radius=int(min(1024, a.get("radius") or far)))
                except Exception as e:  # noqa: BLE001
                    out["world"] = str(e)
            return json.dumps(out, separators=(",", ":"))

        async def recipe(a):
            r = self.recipes.get(a["name"])
            if not r:
                close = [n for n in self.recipes if a["name"] in n][:10]
                return f"no enabled recipe {a['name']!r}" + (f"; similar: {close}" if close else "")
            return json.dumps({a["name"]: r})

        async def free_space(a):
            return json.dumps(await self.g.call("find_space", agent=self.name, w=int(a["w"]), h=int(a["h"]),
                                                x=float(a["x"]), y=float(a["y"])), separators=(",", ":"))

        async def me(a):
            m = await self.g.me()
            return json.dumps({k: m.get(k) for k in ("position", "inventory", "job", "crafting", "reach")},
                              separators=(",", ":"))

        async def say(a):
            req = self.thinker.current if self.thinker else None
            await self.say(str(a.get("text", "")), self.order_by_id(req.order_id) if req and req.order_id is not None else None)
            return "said"

        async def techs(a):
            t = await self.g.call("techs", agent=self.name)
            try:
                w = await self.g.call("world", agent=self.name)
                t = {"researching": w.get("research"), "queue": w.get("research_queue"), **t}
            except Exception:  # noqa: BLE001
                pass
            return json.dumps(t, separators=(",", ":"))[:8000]
        async def production(a):
            return json.dumps(await self.g.call("production", agent=self.name), separators=(",", ":"))[:6000]

        async def diagnose(a):
            return json.dumps(await self.g.call("diagnose", item=a.get("item", "iron-plate")),
                              separators=(",", ":"))[:8000]
        async def rates(a):
            from .ratios import solve, table
            targets = a.get("targets") if isinstance(a.get("targets"), dict) else {a.get("item"): a.get("per_min")}
            try:
                targets = {str(k): float(v) for k, v in targets.items() if k and v}
            except (TypeError, ValueError):
                targets = {}
            if not targets:
                return "rates needs item and per_min (or targets {item: per_min})"
            plan = solve(targets, assembler=a.get("assembler") or "assembling-machine-2",
                         furnace=a.get("furnace") or "steel-furnace", belt=a.get("belt") or "transport-belt")
            return table(plan, margin=float(a.get("margin") or 1.0))

        async def audit(a):
            from . import audit as base_audit
            return base_audit.words(await self.g.call("audit", timeout=60))

        async def pipes(a):
            from . import audit as base_audit
            kw = {"x": float(a["x"]), "y": float(a["y"])}
            if a.get("fluid"):
                kw["fluid"] = str(a["fluid"])
            r = await self.g.call("pipes", timeout=60, **kw)
            at = r.get("at") or {}
            out = [f"{at.get('n')} at [gps={at['p'][0]},{at['p'][1]}]" + (f" ({at['status']})" if at.get("status") not in (None, "working") else "")]
            gps = lambda q: f"[gps={q[0]},{q[1]}]"  # noqa: E731
            for net in r.get("lines") or []:
                port = net.get("port") or {}
                out.append(f"- port {port.get('index')} ({port.get('kind')}, {port.get('fluid') or 'no fluid set'}): "
                           + base_audit.line_words(net, ends=8, origin=port.get("kind")))
                if net.get("sources") or port.get("kind") == "output":
                    continue
                # nothing feeds this line: follow it past each break toward whatever should (b9: the first trace
                # stopped at a gap, and the second break further on took another call from the well's end)
                seen = {tuple(e["at"]) for e in net.get("ends") or []}
                frontier, hops = list(net.get("ends") or []), 0
                while frontier and hops < 3:
                    e = frontier.pop(0)
                    nxt = e.get("further") or e.get("next_to")
                    if not nxt or not nxt.get("p") or nxt.get("blocks") or tuple(nxt["p"]) in seen:
                        continue
                    seen.add(tuple(nxt["p"]))
                    try:
                        r2 = await self.g.call("pipes", x=float(nxt["p"][0]), y=float(nxt["p"][1]), timeout=60)
                    except Exception:  # noqa: BLE001
                        continue
                    n2 = next(iter(r2.get("lines") or []), None)
                    if not n2:
                        continue
                    hops += 1
                    out.append(f"  past the break at {gps(e['at'])}, the {nxt.get('n')} at {gps(nxt['p'])} is on: "
                               + base_audit.line_words(n2, ends=4))
                    if n2.get("sources") or (port.get("fluid") and n2.get("fluid") == port["fluid"]):
                        break  # reached the fluid: the break before this is the one to mend
                    seen |= {tuple(x["at"]) for x in n2.get("ends") or []}
                    frontier += list(n2.get("ends") or [])
            return "\n".join(out) if len(out) > 1 else out[0] + ": no fluid ports"

        async def start_project(a):
            cur = self.thinker.current if self.thinker else None
            o = next((x for x in self.orders if cur and x.id == cur.order_id), None)
            if o and o.project:
                return "refused: this order already comes from a project; plan it as an order (smaller, if need be)"
            return self.start_project(str(a.get("goal") or (o.text if o else "")), o.speaker if o else "a player", order=o)
        async def network(a):
            kw = {k: float(a[k]) for k in ("x", "y", "x1", "y1", "x2", "y2") if a.get(k) is not None}
            if isinstance(a.get("items"), list):
                kw["items"] = [str(x) for x in a["items"]][:20]
            return json.dumps(await self.g.call("network", agent=self.name, **kw), separators=(",", ":"))[:8000]

        async def map_tags(a):
            kw = {"limit": int(a.get("limit") or 40)}
            if a.get("x") is not None and a.get("y") is not None:
                kw.update(center=[float(a["x"]), float(a["y"])], radius=float(a.get("radius") or 60))
            try:
                return json.dumps(await self.g.call("tags", **kw), separators=(",", ":"))[:6000]
            except Exception as e:  # noqa: BLE001  (a mod before 0.3.4 has no tags op)
                return f"map tags aren't readable yet ({e}); ask the player what the place is for"

        async def designs(a):
            from . import designs as dz
            hits = dz.find(await self.library(), str(a.get("search") or ""), str(a.get("folder") or ""))
            if not hits:
                return "none" + (f" of the library's {len(self.designs)} designs" if self.designs else ": the library is empty")
            return "\n".join(dz.line(d) for d in hits[:40]) + (f"\n({len(hits) - 40} more)" if len(hits) > 40 else "")

        async def try_design(a):
            from . import designs as dz
            d = dz.pick(await self.library(), a.get("design"))
            if not d:
                return f"no design {a.get('design')!r} in the library"
            return dz.try_words(await self.g.call("library_try", id=d["id"], surface=self.g.surface or "nauvis", x=float(a["x"]),
                                                  y=float(a["y"]), direction=a.get("direction") or "north", timeout=60))

        async def suggest_design(a):
            x1, x2 = sorted((float(a["x1"]), float(a["x2"])))
            y1, y2 = sorted((float(a["y1"]), float(a["y2"])))
            if x2 - x1 > 128 or y2 - y1 > 128:
                return "too big: at most 128 by 128 tiles"
            r = await self.g.call("library_suggest", agent=self.name, surface=self.g.surface or "nauvis", x1=x1, y1=y1, x2=x2, y2=y2,
                                  name=str(a["name"]), notes=str(a.get("notes") or ""), tags=[str(t) for t in a.get("tags") or []])
            return f"in the library's Suggestions folder as {r['name']} ({r['n']} pieces); the player decides whether you'll use it"

        async def test_layout(a):
            from . import designs as dz
            req = {"agent": self.name, "surface": self.g.surface or "nauvis", "seconds": max(30, min(240, int(a.get("seconds") or 150)))}
            left = []
            if a.get("design"):
                d = dz.pick(await self.library(), a["design"])
                if not d:
                    return f"no design {a['design']!r} in the library"
                req["id"] = d["id"]
            else:
                ents, left, wrong = await self._layout_of(a.get("steps") or [])
                if wrong:
                    return "not tested: " + "; ".join(wrong[:6])
                if not ents:
                    return "nothing in those steps can be tested: it takes ghosts, place, block, stamp design, row, bus and tap steps"
                req.update(entities=ents, name=str(a.get("name") or "layout")[:60])
            brings = a.get("brings") if isinstance(a.get("brings"), dict) else {}
            if brings:
                req["items"] = {str(k): (v if isinstance(v, list) else [v, v])[:2] for k, v in brings.items()}
            r = await self.g.call("bench_start", timeout=60, **req)
            missing, seen, same, t0 = r.get("missing"), -1, 0, time.time()
            try:
                while time.time() - t0 < req["seconds"] + 60:
                    await asyncio.sleep(4)
                    r = await self.g.call("bench_report", agent=self.name, timeout=30)
                    same = same + 1 if r.get("seconds") == seen else 0
                    seen = r.get("seconds")
                    if not r.get("running") or (r.get("steady") and seen >= 65) or same >= 8:
                        break
            finally:
                r = await self.g.call("bench_report", agent=self.name, done=True, timeout=30)
            out = dz.test_words({**r, "missing": missing})
            if same >= 8:
                out = "The game stood still (nobody is playing), so the test was cut short.\n" + out
            if left:
                out += "\nNot part of the test: " + ", ".join(left) + "."
            return out + ("\nWhat it brought in was taken from the recipes. If a belt carries something else there, test again with brings."
                          if not brings else "")

        async def propose_design(a):
            from . import designs as dz
            req = {"agent": self.name, "surface": self.g.surface or "nauvis", "name": str(a["name"])[:60], "notes": str(a.get("notes") or "")}
            ents, left, wrong = await self._layout_of(a.get("steps") or [])
            if wrong or not ents:
                return "not saved: " + ("; ".join(wrong[:6]) or "nothing in those steps can be drawn")
            r = await self.g.call("library_propose", entities=ents, timeout=60, **req)
            # its middle, as a stamp step wants it: the spot where every piece lands where it was drawn
            x1, y1, x2, y2 = dz.outline(dz.as_pieces(ents))
            mid = ((x1 + x2) / 2, (y1 + y2) / 2)
            t = await self.g.call("library_try", id=r["id"], surface=req["surface"], x=mid[0], y=mid[1], timeout=60)
            ps = list(t.get("pieces") or [])
            if ps:
                mid = (mid[0] + min(e["x"] for e in ents) - min(p["x"] for p in ps), mid[1] + min(e["y"] for e in ents) - min(p["y"] for p in ps))
            bad = list(r.get("missing") or [])
            return (f"in the library as design #{r['id']} {r['name']} (folder Proposals), {r['n']} pieces. To build it where you drew it: "
                    f"{{\"do\": \"stamp\", \"design\": {r['id']}, \"x\": {mid[0]:g}, \"y\": {mid[1]:g}}}."
                    + (f" Couldn't be drawn: {'; '.join(bad[:6])}." if bad else "")
                    + (f" Not in it: {', '.join(left)}." if left else "") + f" Now ask_player with design={r['id']}.")

        async def set_layout(a):
            from . import layouts
            n = layouts.name_of(a.get("layout"))
            if not n:
                return "unknown: " + ", ".join(layouts.ALL)
            planet = self.g.surface or "nauvis"
            self.layouts.put(planet, n)
            return f"recorded for {planet}. {layouts.ALL[n][1]}"

        return {"test_layout": test_layout, "propose_design": propose_design, "set_layout": set_layout, "designs": designs, "try_design": try_design, "suggest_design": suggest_design, "area": area, "find": find, "recipe": recipe, "free_space": free_space, "me": me, "say": say,
                "techs": techs, "production": production, "diagnose": diagnose, "start_project": start_project,
                "rates": rates, "audit": audit, "pipes": pipes, "map_tags": map_tags, "network": network}

    async def _bus_steps_as_ghosts(self, steps: list[dict]) -> list[dict]:
        """For the plan checker: bus, tap and bus_in steps as the entities they lay (worked out from the buses in
        the game), so a row along a tap's belt isn't flagged as having no belt."""
        if not any(st.get("do") in ("bus", "tap", "bus_in") for st in steps) and \
                not any("end:" in json.dumps(st) for st in steps):
            return steps
        from .busgen import DIRS, OPP, Bus
        try:
            buses = await self.runner.buses()
        except Exception:  # noqa: BLE001
            return steps
        out = []
        ends: dict[int, list] = {}
        for n, st in enumerate(steps, start=1):
            st, _ = resolve_refs(st, ends)
            d = st.get("do")
            try:
                if d == "bus":
                    b = buses.get(st.get("name") or "main") or Bus(
                        name=st.get("name") or "main", x=float(st["x"]), y=float(st["y"]), direction=st["direction"],
                        side=st["side"], lanes=[str(x) for x in st["lanes"]], length=int(st["length"]))
                    buses[b.name] = b
                    out.append({"do": "ghosts", "entities": b.lay()})
                    continue
                if d in ("tap", "bus_in"):
                    name = st.get("bus") or (next(iter(buses)) if len(buses) == 1 else None)
                    b = buses[name]
                    a = self.runner._bus_row(b, st.get("at"))
                    if d == "tap":
                        i = b.lane_index(st.get("lane"))
                        tb = b.mirrored() if st.get("side") in ("opposite", OPP.get(b.side)) else b
                        ents, ex, _ = tb.tap(2 * b.pairs - 1 - i if tb is not b else i, a)
                        nx, ny = DIRS[tb.side]
                        run = max(1, int(st.get("run", 3)))
                        ents += [{"name": "transport-belt", "x": ex["x"] + nx * k, "y": ex["y"] + ny * k,
                                  "direction": tb.side} for k in range(run)]
                        ends[n] = [ex["x"] + nx * (run - 1), ex["y"] + ny * (run - 1)]
                    else:
                        try:
                            i = b.lane_index(st.get("item") or st.get("lane"))
                        except ValueError:
                            i = b.lanes.index("spare")
                        ents, _ = b.merge(i, a)
                    out.append({"do": "ghosts", "entities": [e for e in ents if e["name"] != "splitter"]})
                    continue
            except (KeyError, ValueError, TypeError, StopIteration):
                pass
            out.append(st)
        return out

    async def _lint(self, plan: dict) -> list[str]:
        out = await self._lint_steps(plan)
        if unchecked(plan):
            out.append("nothing checks that what this builds runs: the player would hear \"done\" while it may stand idle "
                       "(two of three farms had no seeds). Add expect entries (working, has_item, belt_carries, rate) for "
                       "what the player wanted from it, or resubmit with force=true if it can't run yet or was asked for "
                       "only as buildings")
        return out

    async def _lint_steps(self, plan: dict) -> list[str]:
        steps, own, wrong = await self._stamps_as_ghosts(plan.get("steps") or [])
        if wrong:
            return wrong
        plan = dict(plan, steps=await self._bus_steps_as_ghosts(steps))
        pts = plan_points(plan.get("steps") or [])
        if not pts:
            return []
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        r = int(min(96, max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 8))
        w = await self.world((cx, cy), r)
        on_belts = {i for ln in w.lines for i in (ln.items or {})}
        recipes = self.recipes
        waits = [st.get("tech") for st in plan.get("steps") or [] if st.get("do") == "wait_research" and st.get("tech")]
        if waits:
            # what a tech the plan waits for unlocks is usable after that step (electric drills once researched)
            recipes = dict(self.recipes)
            for t in waits[:4]:
                try:
                    q = await self.g.call("query", what="tech", name=t)
                    recipes.update(q.get("unlocks") or {})
                except Exception:  # noqa: BLE001
                    pass
        have, reach = await self.available(on_belts), await self.runner.reach_now()
        out = lint(plan.get("steps") or [], w, have, recipes, reach)
        out += await self._detours(plan.get("steps") or [], own, w)
        if own:  # a library design is built as the player drew it: what the checker says of it alone isn't up for change
            asis = set(lint(own, w, have, recipes, reach))
            out = [x for x in out if x not in asis]
        return out

    async def _detours(self, steps: list[dict], own: list[dict], w) -> list[str]:
        """Belts the plan draws tile by tile with turns nobody needs (library designs are the player's: not looked at)."""
        from . import designs as dz
        ents = [e for st in steps if st.get("do") == "ghosts" and not any(st is x for x in own) for e in expand(st.get("entities") or [])]
        try:
            return dz.detours(dz.as_pieces(ents), {t for t, u in w.tile.items() if w.ents[u]["n"] not in dz.BELTS}) if ents else []
        except (KeyError, TypeError, ValueError):
            return []

    async def _layout_of(self, steps: list[dict]) -> tuple[list[dict], list[str], list[str]]:
        """What a plan's steps would lay, piece by piece with its place: the pieces, which steps aren't in it, what's wrong."""
        from . import blueprints as bp
        from .library import place_design
        from .rowgen import DIRS as RD, extend_input, row_entities
        steps = [st for st in steps if isinstance(st, dict) and st.get("do")]
        steps, own, wrong = await self._stamps_as_ghosts(steps)
        wrong = [x for x in wrong if "BLOCKED" not in x]  # (what stands there now isn't on the bench)
        steps = await self._bus_steps_as_ghosts(steps)
        out: list[dict] = []
        left: list[str] = []
        for n, st in enumerate(steps, start=1):
            d = st.get("do")
            try:
                if d == "ghosts":
                    out += expand(st.get("entities") or [])
                elif d == "place":
                    out.append({k: st[k] for k in ("name", "x", "y", "direction", "recipe", "pickup", "drop", "type") if st.get(k) is not None})
                elif d == "block":
                    out += bp.stamp_entities(st["name"], float(st["x"]), float(st["y"]), st.get("rotation", 0), st.get("anchor"))
                elif d == "design":
                    out += place_design(st.get("name", ""), st["x"], st["y"]) or []
                elif d == "row" and isinstance(st.get("belt"), (list, tuple)):
                    t = (int(float(st["belt"][0]) // 1), int(float(st["belt"][1]) // 1))
                    b = next((e for e in out if "belt" in e["name"] and (int(e["x"] // 1), int(e["y"] // 1)) == t), None)
                    way = b.get("direction") if b else None
                    if not way:
                        e = (await self.world((t[0], t[1]), 6)).at(t[0] + 0.5, t[1] + 0.5) or {}
                        way = e.get("d")
                        if way in RD:  # the belt that stands there feeds it: its last tiles come along
                            out.append({"name": e.get("n") if "belt" in str(e.get("n")) else "transport-belt", "x": t[0] + 0.5, "y": t[1] + 0.5,
                                        "direction": way})
                    if way not in RD:
                        wrong.append(f"step {n} row: no belt at {st['belt'][0]},{st['belt'][1]}")
                        continue
                    side = st.get("side") or next(x for x in RD if RD[x][0] * RD[way][0] + RD[x][1] * RD[way][1] == 0)
                    ents, info = row_entities((t[0] + 0.5, t[1] + 0.5), way, side, st.get("machine", "assembling-machine-1"), st.get("recipe"),
                                              int(st.get("count", 1)), bool(st.get("second_belt")), st.get("output", "chest"),
                                              st.get("inserter", "inserter"), int(st.get("offset", 0)))
                    have = {(int(e["x"] // 1), int(e["y"] // 1)): e for e in out + ents}
                    out += ents + extend_input((t[0] + 0.5, t[1] + 0.5), way, int(info.get("length", 0)) + int(st.get("offset", 0)),
                                               lambda x, y: ({"t": q["name"], "d": q.get("direction")} if (q := have.get((int(x // 1), int(y // 1)))) else None))
                elif d not in ("say", "tag", "wait", "fetch", "craft", "request", "clear", "mine_at", "power", "follow", "move"):
                    left.append(f"step {n} ({describe(st)})"[:90])
            except (KeyError, TypeError, ValueError, StopIteration) as e:
                wrong.append(f"step {n} {d}: {e}")
        have, clean = set(), []
        for e in out:  # (steps may lay the same tile twice)
            k = (e["name"], float(e["x"]), float(e["y"]))
            if k not in have:
                have.add(k)
                clean.append({**e, "x": float(e["x"]), "y": float(e["y"])})
        fitted, bad = (await self.runner.reach_now()).fit_all(clean)
        ents = [{**{k: v for k, v in e.items() if k in ("name", "x", "y", "direction", "recipe", "type")}, **(e.get("_set") or {})} for e in fitted]
        return ents, left, wrong + bad

    async def _stamps_as_ghosts(self, steps: list[dict]) -> tuple[list[dict], list[dict], list[str]]:
        """For the plan checker: each library design as the pieces it lays, those alone, and what's wrong with its spot."""
        from . import designs as dz
        if not any(st.get("do") == "stamp" and not st.get("string") for st in steps):
            return steps, [], []
        ds = await self.library()
        cleared = any(st.get("do") in ("clear", "mine_at", "landfill") for st in steps)  # (its spot may be made free first)
        out, own, wrong = [], [], []
        for n, st in enumerate(steps, start=1):
            d = dz.of_step(ds, st)
            if not d:
                if st.get("do") == "stamp" and st.get("design"):
                    wrong.append(f"step {n}: no design {st['design']!r} in the library")
                out.append(st)
                continue
            if dz.has_rails(d):
                wrong.append(f"step {n}: {d['name']} has rails, so only the player places it: tell them where")
                continue
            t = await self.g.call("library_try", id=d["id"], surface=self.g.surface or "nauvis", x=float(st["x"]), y=float(st["y"]),
                                  direction=st.get("direction") or "north", timeout=60)
            if t.get("locked") or (t.get("blocked") and not cleared):
                wrong.append(f"step {n}: " + "\n".join(x for x in dz.try_words(t).split("\n") if x.startswith(("#", "BLOCKED", "NOT "))))
            g = {"do": "ghosts", "entities": dz.as_entities(list(t.get("pieces") or []))}
            out.append(g)
            own.append(g)
        return out, own, wrong

    async def available(self, extra: set[str] | None = None) -> set[str]:
        """Items the character can get: in storage, inventory or on nearby belts, or hand-craftable from those."""
        stock = {k for k, n in await self.materials() if n > 0} | set(extra or ())
        me = await self.g.me()
        stock |= {k for k, n in (me.get("inventory") or {}).items() if n > 0}
        hand = {"crafting", "advanced-crafting", "electronics", "pressing", "crafting-with-fluid-or-metallurgy"}
        memo: dict[str, bool] = {}

        def ok(item: str, depth: int = 0) -> bool:
            if item in stock:
                return True
            if item in memo:
                return memo[item]
            memo[item] = False
            r = self.recipes.get(item)
            if not r or depth > 4 or (r.get("category") or "crafting") not in hand:
                return False
            memo[item] = all(ok(i, depth + 1) for i in (r.get("ingredients") or {}))
            return memo[item]
        return {i for i in set(self.items) if ok(i)}

    async def _on_plan(self, plan: dict, req: Request | None) -> None:
        oid = req.order_id if req else None
        self.log({"kind": "plan", "order": oid, "plan": plan})
        fut = self._plan_waiters.pop(oid, None) if oid is not None else None
        if fut and not fut.done():
            fut.set_result(plan)
        elif (oid is not None and self.current and self.current.id == oid and self.current.running_more
              and not plan.get("no_plan")):
            # the next part of a big order, designed while the previous part was being built
            self.current.queued_plans.append(plan)
            self.log({"kind": "plan_queued", "order": oid, "parts_waiting": len(self.current.queued_plans)})
        elif (oid is not None and not plan.get("no_plan") and plan.get("steps") and
              (done := next((x for x in self.orders if x.id == oid and x.status in ("done", "failed")), None))):
            if done.status == "failed":
                # a plan that came after the order gave up: ask, don't start it unasked (30 Oct: two such late plans
                # became orders nobody had asked for, and one pushed a project's order out)
                done.next_plan = plan
                self.log({"kind": "late_plan", "order": oid})
                await self.say(f"found a way to do #{oid} {brief(done.text, 50)} after all: say \"try #{oid} again\" "
                               "and I'll do it")
                return
            # the planner's review of something the actor did by itself found a problem: a follow-up order
            # titled as its own work (live test: "(the planner's follow-up to order 3)" read as a second agent)
            fo = Order(self.next_id, f"fixing up #{oid} ({short_text(done.text, 40)}): {plan.get('goal') or ''}"[:300],
                       "planner", "plan", list(done.points))
            fo.next_plan = plan
            self.next_id += 1
            self.orders.append(fo)
            self.log({"kind": "followup", "order": fo.id, "of": oid})
            self.wake.set()
        elif (oid is not None and self.current and self.current.id == oid and self.current.status == "working"
              and not plan.get("no_plan") and plan.get("steps")):
            # the planner revised the plan (e.g. after a correction) while the old one runs: switch at the next step
            self.current.next_plan = plan
            self.current.interrupt = "the planner revised the plan"
            self.log({"kind": "plan_swap", "order": oid})
            await self.g.cancel("plan revised")

    async def _prefetch(self, o: Order) -> None:
        """While the thinker plans a new order: head for the site (the plan's first steps start there anyway). (A
        kit Jev guessed used to be fetched first: none of 20 guesses in live play saved a trip.)"""
        try:
            if o.focus and o.status == "thinking":
                me = await self.g.me()
                pos = me.get("position") or (0, 0)
                if abs(pos[0] - o.focus[0]) + abs(pos[1] - o.focus[1]) > 20:
                    await self.g.act([{"op": "move", "x": o.focus[0], "y": o.focus[1], "radius": 6}])
                    self.log({"kind": "walk_ahead", "order": o.id, "to": o.focus})
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "walk_ahead", "error": repr(e)})

    async def _wait_next_part(self, o: Order, timeout: float = 900) -> dict | None:
        """Wait for the next part of a big order without sending a new request (the thinker is still on it)."""
        fut = asyncio.get_running_loop().create_future()
        self._plan_waiters[o.id] = fut
        t0 = time.time()
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(fut), 20)
            except asyncio.TimeoutError:
                still = self.thinker and self.thinker.busy and self.thinker.current and \
                    self.thinker.current.order_id == o.id
                if not still or time.time() - t0 > timeout or o.status == "cancelled":
                    self._plan_waiters.pop(o.id, None)
                    return None

    async def _wait_out_limit(self, o: Order) -> bool:
        """Out of capacity is not an answer: the order waits, still "thinking" so a manager waiting on it waits too,
        until the planner's usage limit lifts. False if it was cancelled meanwhile. b16 at 22:03: with the order
        failed at once, each reopen failed within a second for 20 minutes, and the managers took the failures for
        bad orders and broke sound ones up."""
        st = self.thinker.stats
        until = st.lifts_at or st.limited_at + 600
        o.limit_waits += 1
        o.status = "thinking"
        self.log({"kind": "limit_wait", "order": o.id, "until": round(until)})
        if not getattr(self, "_told_limit", False):
            self._told_limit = True
            await self.say(f"my planner is out of capacity until about {time.strftime('%H:%M', time.localtime(until))}"
                           f"; order {o.id} waits until then")
        while time.time() < until:
            if o.status == "cancelled":
                return False
            await asyncio.sleep(min(30.0, max(1.0, until - time.time())))
        st.usage_limited = False
        self._told_limit = False
        return o.status != "cancelled"

    async def _ask_plan(self, o: Order, text: str, timeout: float = 600, effort: str | None = None) -> dict | None:
        if not self.thinker:
            return None
        if self.thinker.stats.usage_limited and not await self._wait_out_limit(o):
            return None
        fut = asyncio.get_running_loop().create_future()
        self._plan_waiters[o.id] = fut
        o.status = "thinking"
        text = rules.prompt() + self.layouts.prompt(self.planet()) + (plans.for_order(o.project.plan["text"]) if o.project and getattr(o.project, "plan", None) else "") + ("" if self.independent else mode.PLAN) + text
        self.thinker.ask(Request("order" if o.plans == 0 else "report", text, o.id, effort=effort))
        if o.plans == 0 and self.prefetch:
            self._prefetching = asyncio.create_task(self._prefetch(o))
        t0 = time.time()
        plan = None
        told = 0
        # a player's own order hears how it's going (a project's or the planner's own orders don't: 30 Oct, 7 of 7
        # "still working out the layout" lines were for orders the player never gave)
        mine = o.speaker not in (self.name, "planner", "project") and o.project is None
        while True:
            try:
                plan = await asyncio.wait_for(asyncio.shield(fut), 10)
                break
            except asyncio.TimeoutError:
                waited = time.time() - t0
                if mine and told < len(STILL_AT) and waited >= STILL_AT[told]:
                    told += 1
                    await self.say(f"still planning #{o.id} {brief(o.text, 50)} ({waited / 60:.0f} min so far)"
                                   + ("; say stop to drop it" if told > 1 else ""))
                # keep waiting while the thinker is still on this order (puzzles take long), up to 20 minutes
                still = self.thinker.busy and self.thinker.current and self.thinker.current.order_id == o.id
                queued = any(r.order_id == o.id for r in list(self.thinker.queue._queue))
                if waited > (1200 if (still or queued) else timeout) or o.status == "cancelled":
                    self._plan_waiters.pop(o.id, None)
                    self.thinker.drop(o.id)  # don't let it run on for an order nobody waits for
                    if o.status != "cancelled":
                        o.history.append(f"the planner took over {waited / 60:.0f} min without a plan, so it was "
                                         "stopped")
                    break
        if o.status == "thinking":
            o.status = "working"
        return plan

    def _order_context(self, o: Order) -> str:
        parts = [self.mod_limits] if getattr(self, "mod_limits", "") else []
        rc = getattr(self.runner, "_reach", None)
        if rc and rc.words():
            parts.append(rc.words())
        if o.focus:
            parts.append(f"The order points at {fmt_xy(o.focus)}" + (f" (and {', '.join(fmt_xy(p) for p in o.points[1:])})"
                                                                     if len(o.points) > 1 else "") + ".")
        if o.speaker_at:
            parts.append(f"{o.speaker} is standing at {fmt_xy(o.speaker_at)}.")
        if o.notes:
            parts.append("The player also said: " + " | ".join(o.notes))
        if self._ping_words():
            parts.append(self._ping_words())
        if self._taught_words():
            parts.append(self._taught_words())
        if self.designs:
            from .designs import prompt
            parts.append("\n" + prompt(self.designs, o.text, self.layouts.of(self.planet())) + "\n")
        for st in self.runner.stashes:  # what a hop left behind, and where
            what = ", ".join(f"{n} {i}" for i, n in list(st["items"].items())[:8])
            parts.append(f"You left {st['total']} items ({what}) in chests on {st['surface']} at "
                         + " ".join(f"[gps={c[0]:g},{c[1]:g}]" for c in st["at"]) + " when you hopped; they're "
                         "there, not in your pocket (robots don't take from plain chests).")
        if self.runner.boxed_in:  # it can't walk: every walk in a plan fails until it's out (30 Oct: 2 h, 7 plans)
            parts.append(f"Before anything else: {self.runner.boxed_in}.")
        if o.project:
            parts.append(f"This order comes from your own project (goal: {o.project.goal[:200]}). Nobody will answer "
                         "questions about it: decide yourself. Don't start another project for it. (An order that says to show first is the "
                         "exception: ask_player with the design goes back to the project, which shows it.)")
        return " ".join(parts)

    async def _planned(self, o: Order, intro: str) -> bool:
        """Thinker plans, actor runs, code/Jev verify; failures and misses go back to the thinker (up to 4 plans)."""
        await self.library()
        text = intro + "\n" + self._order_context(o)
        text += await self._others_words()
        if o.focus:
            text += await self._tags_near(o.focus)
        if o.focus:
            # the area around each point the order names (far-apart ones get their own summary), so the thinker can
            # usually plan without a look of its own
            pts = []
            for p in o.points:
                if all(abs(p[0] - q[0]) > 24 or abs(p[1] - q[1]) > 24 for q in pts):
                    pts.append(p)
            pts = pts[:3]
            budget = 12000 if len(pts) == 1 else 7000
            for p in pts:
                try:
                    w = await self.world(p, 20 if len(pts) == 1 else 15)
                    sm = w.summary(coords=True)
                    fl = w.faults()
                    if fl:
                        sm["faults"] = [f["text"] for f in fl[:12]]
                    text += (f"\n\nArea around {fmt_xy(p)} (radius {20 if len(pts) == 1 else 15}):\n" +
                             json.dumps(sm, separators=(",", ":"))[:budget])
                except Exception as e:  # noqa: BLE001
                    text += f"\n(area read at {fmt_xy(p)} failed: {e!r})"
        try:
            buses = await self.runner.buses()
            for b in buses.values():
                text += "\n\nMain bus (tap, bus_in): " + b.describe()
                try:
                    text += "\n  Lanes now: " + "; ".join(await self.runner.bus_flow(b))
                except Exception:  # noqa: BLE001  (a server whose mod predates belt_items)
                    pass
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "buses", "error": repr(e)})
        me = await self.g.me()
        text += (f"\n\nThe character is at {fmt_xy(me.get('position') or (0, 0))}, carrying "
                 f"{items_words(me.get('inventory'), 12)}. {self._planet_words(me)}")
        try:
            mats = await self.materials()
            if mats:
                text += "\nIn storage chests (fetchable): " + ", ".join(f"{n} {k}" for k, n in mats[:40])
            # what a plan can actually get: storage + machine outputs + pockets, crafting what's missing
            stock = dict((await self.g.call("query", what="materials", outputs=True)).get("materials") or {})
            for k, v in (me.get("inventory") or {}).items():
                stock[k] = stock.get(k, 0) + v
            cs = craft.summary(stock, self.recipes)
            if cs:
                text += ("\nBuildings the character can get right now (storage, machine outputs and pockets, "
                         "hand-crafting what's missing; more only by mining ore and smelting): " +
                         ", ".join(f"{'200+' if n >= 200 else n} {i}" for i, n in cs) +
                         ". Size the plan to these.")
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "materials", "error": repr(e)})
        # up to 4 plans that get nowhere; a plan that got several steps done before failing (a big order built in
        # parts) doesn't use one up, within 10 plans in all
        first_text = text
        wasted, total, ok_before = 0, 0, self.metrics["steps_ok"]
        free = False  # the last ask went unanswered for want of capacity: asking again doesn't use a plan up
        while wasted < 4 and total < 10:
            if not free:
                total += 1
                if total > 1:
                    if self.metrics["steps_ok"] - ok_before < 3:
                        wasted += 1
                        if wasted >= 4:
                            break
                    ok_before = self.metrics["steps_ok"]
            free = False
            if o.status == "cancelled":
                return False
            asked_at = time.time()
            if o.next_plan:
                plan, o.next_plan = o.next_plan, None
            else:
                effort = None
                if o.misses >= 2 and self.thinker and (self.thinker.effort or "high") != "max":
                    # Two plans ran and still missed: the next one is thought through harder. Not after a step that
                    # failed (no path, stuck, short of items: a corrected step fixes those), nor after a first miss:
                    # every replan at max cost the 30 Oct session 215 of its 313 order-minutes (median 9 min each,
                    # 25 Oct's at the session's own effort: 15 s). The session restarts at the new effort, so it gets
                    # the order as it was first given too.
                    effort = "max"
                    if not o.escalated:
                        o.escalated = True
                        self.log({"kind": "effort_up", "order": o.id, "effort": effort, "plans": o.plans})
                        text += ("\n\nYour session restarted with more thinking effort, so here is the order as it "
                                 "was first given:\n" + first_text)
                plan = await self._ask_plan(o, text, effort=effort)
            o.plans += 1
            parts_expect: list = []
            part_failed = False
            while plan and plan.get("more") and not plan.get("no_plan"):
                # a part of a big order: build it now; the thinker is designing the next part meanwhile
                o.running_more = True
                if plan.get("say"):
                    await self.say(plan["say"])
                ok_part, rep_part = await self._run_plan(o, plan)
                parts_expect += [e for e in (plan.get("expect") or []) if isinstance(e, dict)]
                if not ok_part or o.status == "cancelled":
                    o.running_more = False
                    part_failed, report = True, rep_part
                    break
                if o.queued_plans:
                    plan = o.queued_plans.pop(0)
                else:
                    plan = await self._wait_next_part(o)
                o.running_more = bool(plan and plan.get("more"))
                if plan is None and o.parts_asked < 4 and o.status != "cancelled":
                    # the thinker ended its turn without the next part: ask for it now that this one is done (a part
                    # can need research or a build finished before the rest can be designed; p11's planner did an
                    # order's research part, didn't mark it as a part, and the order closed with nothing built)
                    o.parts_asked += 1
                    plan = await self._ask_plan(o, (
                        f"A part of your plan for order {o.id} (\"{o.text}\") is done: {str(rep_part)[:600]}\n"
                        "Submit the next part (more=true if yet more follows it), or, if everything the order asks "
                        "is now done, submit a plan with no steps and a done_text."))
                    if plan and not plan.get("steps") and not plan.get("no_plan"):
                        plan = {"goal": o.text, "steps": [], "expect": parts_expect, "_parts_only": True,
                                "done_text": plan.get("done_text")}
                    o.running_more = bool(plan and plan.get("more"))
                if plan is None:
                    # the thinker ended without a last part: verify what the parts promised
                    plan = {"goal": o.text, "steps": [], "expect": parts_expect, "_parts_only": True}
            o.running_more = False
            if part_failed:
                if o.status == "cancelled":
                    return False
                o.history.append(report)
                # later parts were designed assuming this one worked: drop them, the corrected plan says what's left
                dropped = [str(q.get("goal") or "")[:100] for q in o.queued_plans]
                o.queued_plans.clear()
                text = (f"Part of your plan for order {o.id} (\"{o.text}\") failed.\n{report}\nSubmit a corrected "
                        "plan for what's still needed (what was built is still there)." +
                        (f" The {len(dropped)} later part(s) you had queued were dropped, not run: "
                         + "; ".join(dropped) + ". Include whatever of them is still needed." if dropped else ""))
                continue
            if plan and plan.get("ask"):
                if o.project:  # its project's manager answers, or asks the player itself
                    o.asked = str(plan["ask"].get("text") or "")
                    return True
                self._park(o, plan["ask"])
                o.parked = True
                await self._ask_aloud(o.question["text"])
                return True
            if parts_expect:
                plan = {**plan, "expect": list(plan.get("expect") or []) + parts_expect}
            if plan and plan.get("_parts_only"):
                verified, vreport = await self._verify(o, plan)
                if verified:
                    gap = await self._order_rate_gap(o)
                    if gap:
                        o.history.append(gap)
                        text = gap
                        continue
                    await self.say(plan.get("done_text") or "done")
                    return True
                o.history.append(vreport)
                o.misses += 1
                text = (f"Your plan for order {o.id} (\"{o.text}\") didn't get there.\n{vreport}\n"
                        "Submit a corrected plan (only the steps still needed).")
                continue
            self.metrics["plans"] += 1
            if not plan:
                if o.status == "cancelled":  # whoever cancelled it says so ("sorry, I'm stuck" was said for these too)
                    return False
                if not (self.thinker and self.thinker.stats.usage_limited):
                    break  # said below: which order, and why
                return False
            if plan.get("no_plan") and plan.get("limited"):
                # out of capacity, not an answer (p11's order closed "done" on "You've hit your session limit"): ask
                # again once the limit lifts (_ask_plan waits for it)
                o.plans -= 1
                if o.limit_waits >= 12:
                    await self.say("my planner stays out of capacity; I'll have to leave this one")
                    return False
                plan, free = None, True
                continue
            if plan.get("no_plan") and plan.get("error"):
                o.plan_errors += 1
                why = "ran out of planning steps" if "max_turns" in str(plan["error"]) else "my planner hit an error"
                if o.plan_errors >= 2:
                    o.history.append(f"no plan: {why} twice")
                    break
                await self.say(f"couldn't work out #{o.id} {brief(o.text, 50)} yet ({why}); trying a simpler way")
                text = (f"Your last turn for order {o.id} (\"{o.text}\") ended without a plan ({plan['error']}). Look "
                        "at no more than you need (a few tool calls), then submit the simplest plan that does it.")
                plan = None
                continue
            if plan.get("no_plan") and not (plan.get("text") or "").strip() and not o.asked \
                    and self.last_said_t < asked_at:  # (an answer through the say tool counts)
                # no plan and not a word: nothing was answered (an empty no-plan once closed a build order "done")
                o.history.append("the planner ended its turn without a plan or an answer")
                break
            if plan.get("no_plan"):
                # answered in words only (e.g. a question) -- nothing to run
                return True
            if plan.get("say"):
                await self.say(plan["say"])
            if plan.get("watch"):
                o.watch_what = [str(x) for x in plan["watch"]][:5]
            if not plan.get("steps"):
                # nothing to do in the world (an answer, an acknowledgement): done
                if plan.get("done_text"):
                    await self.say(plan["done_text"])
                return True
            ok, report = await self._run_plan(o, plan)
            if o.status == "cancelled":
                return False
            if ok:
                verified, vreport = await self._verify(o, plan)
                if verified:
                    gap = await self._order_rate_gap(o)
                    if gap:
                        o.history.append(gap)
                        text = gap
                        continue
                    self.metrics["verified"] += 1
                    await self.say(plan.get("done_text") or "done")
                    return True
                self.metrics["unverified"] += 1
                o.misses += 1
                report = vreport
            o.history.append(report)
            text = (f"Your plan for order {o.id} (\"{o.text}\") didn't get there.\n{report}\n"
                    "Look at the area again if you need to, then submit a corrected plan (only the steps still "
                    "needed; what was built is still there).")
        # which order and why (live test: "I couldn't finish that one, sorry" after 17 minutes; the player had to ask
        # "which one could you not finish?" and got told what it was doing next)
        reason = fail_reason(o.history[-1] if o.history else "")
        o.fail_reason, o.ended_t = reason, time.time()
        await self.say(f"couldn't finish #{o.id} {brief(o.text, 50)} after {o.plans} tries: {reason}. "
                       "Want me to keep at it, or leave it?")
        return False

    # ------------------------------------------------------------------ running plans
    def _step_state(self, o: Order, i: int, state: str) -> None:
        v = getattr(self, "view", None)
        if v and v.get("order") == o.id and i < len(v["states"]):
            v["states"][i] = state

    def _title(self, o: Order, n: int) -> str:
        """An order in short: the title the player gave its task, else its own words."""
        t = self.tasks.by.get(str(o.id)) or {}
        return t["title"] if t.get("named") else brief(o.text, n)

    def _board(self) -> dict:
        """What the Serf tasks window shows (the mod's board op): the order it's on with its plan's steps, the queue,
        what finished lately (live test: "I want to see the full list" of what it's doing)."""
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        b: dict = {"thinking": bool(self.thinker and self.thinker.busy),
                   "queue": [{"id": o.id, "text": o.text[:140], "by": o.speaker, "notes": len(o.notes)}
                             for o in sorted((x for x in self.orders if x.status == "new"),
                                             key=lambda x: self.queue_position(x, [y for y in self.orders
                                                                                   if y.status == "new"]))][:15],
                   "recent": [{"id": o.id, "text": o.text[:100], "status": o.status}
                              for o in reversed(self.orders) if o.status in ("done", "failed", "cancelled")][:6]}
        asks = [{"id": o.id, "text": o.question["text"][:200]} for o in self.orders if o.status == "asking" and o.question]
        if self.project and self.project.active and getattr(self.project, "question", None):
            asks.append({"id": "project", "text": self.project.question["text"][:200]})
        if asks:
            b["asks"] = asks
        if cur:
            b["now"] = {"id": cur.id, "text": self._title(cur, 150), "status": cur.status, "secs": int(time.time() - cur.t)}
            if cur.asked:  # it asked the player something on this order
                b["now"]["needs"] = cur.asked[:160]
            v = getattr(self, "view", None)
            if v and v.get("order") == cur.id:
                b["plan"] = {"order": cur.id, "goal": v.get("goal") or "",
                             "steps": [{"text": t, "state": st} for t, st in zip(v["steps"], v["states"])]}
        return b

    def _panel_state(self) -> tuple[str, str]:
        """(state, task) for the mod's panel: the app never told it (live test: the panel said "waiting for orders"
        while the serf replanned an order; the state was a leftover in the save)."""
        cur = self.current if self.current and self.current.status in ("working", "thinking") else None
        if cur:
            return ("thinking" if cur.status == "thinking" else "working"), f"#{cur.id} {self._title(cur, 70)}"
        if self.thinker and self.thinker.busy:
            return "thinking", ""
        return "waiting", ""

    async def _board_loop(self) -> None:
        last = None
        last_state = None
        while True:
            await asyncio.sleep(1)
            self.save_orders()
            if self.g.empty:
                continue
            try:
                await self.tasks.sync()
            except Exception as e:  # noqa: BLE001
                self.log({"kind": "error", "where": "tasks sync", "error": repr(e)[:300]})
            await self._sync_boxes()
            st = self._panel_state()
            if st != last_state:
                try:
                    await self.g.status(state=st[0], task=st[1])
                    last_state = st
                except Exception:  # noqa: BLE001
                    pass
            b = self._board()
            key = json.dumps({**b, "now": {k: v for k, v in (b.get("now") or {}).items() if k != "secs"}},
                             sort_keys=True)
            if key == last:
                continue
            try:
                await self.g.call("board", agent=self.name, board=b)
                last = key
            except Exception as e:  # noqa: BLE001  (a mod before 0.3.4 has no board op: try again later)
                self.log({"kind": "error", "where": "board", "error": repr(e)[:200]})
                await asyncio.sleep(60)

    async def _stop_prefetch(self) -> None:
        """The plan is here: the guesswork fetching stops, with its jobs (live test: a prefetch's grab walked the
        character off while the plan's insert walked it to a chest, and the insert failed)."""
        t = getattr(self, "_prefetching", None)
        self._prefetching = None
        if t and not t.done():
            t.cancel()
            try:
                await self.g.cancel("the plan is ready: prefetch stops")
            except Exception:  # noqa: BLE001
                pass
            self.log({"kind": "prefetch_stopped"})

    async def _run_plan(self, o: Order, plan: dict) -> tuple[bool, str]:
        await self._stop_prefetch()
        steps = plan.get("steps") or []
        self.view = {"order": o.id, "goal": str(plan.get("goal") or "")[:200],
                     "steps": [describe(st)[:120] for st in steps], "states": ["todo"] * len(steps)}
        self.tasks.plan(o, plan, self.view["steps"])
        try:
            o.built_pts += plan_points([st for st in steps if st.get("do") in BUILD_OPS])
        except Exception:  # noqa: BLE001
            pass
        # waits at the end of a plan with checks are there to let things start up: the checker polls through that
        # time instead and stops as soon as everything is met (blind end waits were 22% of all run time)
        tail = len(steps)
        while tail > 0 and steps[tail - 1].get("do") == "wait":
            tail -= 1
        if tail < len(steps) and tail > 0 and any(isinstance(e, dict) for e in plan.get("expect") or []):
            plan["_end_wait"] = sum(float(st.get("seconds") or 0) for st in steps[tail:])
            steps = steps[:tail]
        done = []
        goal = plan.get("goal") or o.text
        need = (await self.runner.reach_now()).needs(plan_needs(steps, pole=await self.runner.pick_pole(8), designs=self.designs))
        if need:
            await self.g.status(text="getting materials")
            fails = await self.runner.stock(need)
            if fails:
                self.log({"kind": "stock_short", "order": o.id, "fails": fails})
        ends: dict[int, list] = {}  # step number -> the end tile it reported ("end:N" in later steps)
        for i, st in enumerate(steps):
            if o.status == "cancelled":
                return False, "cancelled"
            st, missing_refs = resolve_refs(st, ends)
            if missing_refs:
                return False, (f"step {i + 1} ({describe(st)}) uses the end of step {missing_refs[0]}, which reported "
                               "no end (only tap and row with output=belt do). Steps done so far:\n" +
                               "\n".join(done[-15:]))
            if o.interrupt:
                note, o.interrupt = o.interrupt, None
                await self.say("ok, changing it")
                return False, (f"The player changed the job while it was running ({len(done)} steps done): "
                               f"\"{note}\". Steps done so far:\n" + "\n".join(done[-15:]))
            await self._keep_lights_on(o)
            tries, last_fail = 0, ""
            # fuel the rest of the plan's refuel steps will hand out, so one coal run covers them all
            self.runner.fuel_ahead = sum(int(x.get("count", 20)) for x in steps[i:] if x.get("do") == "refuel")
            while True:
                tries += 1
                await self.g.status(text=f"{describe(st)[:80]}")
                self._step_state(o, i, "run")
                self.tasks.step(o, i, "run")
                t_step = time.time()
                no = self._research_refused(o, st)
                if no:
                    r = {"ok": False, "msg": no}
                elif st.get("do") == "say":  # (through say(): a question asked by a plan counts as one)
                    await self.say(str(st.get("text") or ""))
                    r = {"ok": True, "msg": "said"}
                else:
                    r = await self.runner.run(st)
                secs = time.time() - t_step
                self.log({"kind": "step", "order": o.id, "i": i, "step": st, "ok": r.get("ok"), "msg": r.get("msg")})
                self._step_state(o, i, "ok" if r.get("ok") else "fail")
                self.tasks.step(o, i, "ok" if r.get("ok") else "fail", r.get("msg"), secs)
                if r.get("ok"):
                    self.metrics["steps_ok"] += 1
                    done.append(f"{i + 1}. {describe(st)}: ok ({str(r.get('msg'))[:120]})")
                    if step_end(r):
                        ends[i + 1] = step_end(r)
                    if st.get("do") == "refuel" and st.get("x") is not None:
                        self._remember_fuelled(float(st["x"]), float(st["y"]))
                    if st.get("do") == "insert" and "chest" in str(r.get("msg")) and int(st.get("count") or 0) >= 20:
                        key = (float(st["x"]), float(st["y"]), st["item"])
                        self.stocked = [c for c in self.stocked if (c["x"], c["y"], c["item"]) != key]
                        self.stocked.append({"x": key[0], "y": key[1], "item": key[2], "count": int(st["count"])})
                        self.stocked = self.stocked[-10:]
                    break
                self.metrics["steps_failed"] += 1
                msg = str(r.get("msg") or "failed")
                missing = r.get("missing") or parse_missing(msg)
                if r.get("unobtainable"):
                    missing = {}
                choice_, conf = await self._recovery(goal, st, msg, tries, missing, secs, last_fail)
                last_fail = msg
                self.metrics["recoveries"][choice_] = self.metrics["recoveries"].get(choice_, 0) + 1
                self.log({"kind": "recovery", "order": o.id, "i": i, "choice": choice_, "conf": round(conf, 3),
                          "msg": msg})
                if o.status == "cancelled":
                    return False, "cancelled"
                if choice_ == "retry" and tries < 3:
                    await asyncio.sleep(1)
                    continue
                if choice_ == "get_items" and missing and tries < 3:
                    for item, n in missing.items():
                        # storage, then belts, then crafting (ingredients fetched or mined), then mining raw items
                        have = (await self.runner.refresh_inventory()).get(item, 0)
                        r2 = await self.runner.ensure(item, have + max(1, int(n)))
                        if not r2.get("ok") and item in RAW:
                            # by the item: wood comes only from trees that drop it (the mine step checks)
                            await self.runner.run({"do": "mine", "name": item, "count": max(10, int(n))})
                    continue
                if choice_ == "skip":
                    done.append(f"{i + 1}. {describe(st)}: FAILED ({msg[:160]}) - skipped")
                    break
                rest = steps[i + 1:]
                report = ("Steps done:\n" + "\n".join(done[-15:]) +
                          f"\nFailed at step {i + 1}: {json.dumps(st)}\nError: {msg}" +
                          (f"\n{len(rest)} steps were not run yet." if rest else ""))
                return False, report
        if o.interrupt:  # a correction that came during the last step still counts
            note, o.interrupt = o.interrupt, None
            await self.say("ok, changing it")
            return False, (f"The player changed the job while it was running (all {len(done)} steps had run): "
                           f"\"{note}\". Steps done:\n" + "\n".join(done[-15:]))
        return True, "all steps ran:\n" + "\n".join(done[-20:])

    async def _recovery(self, goal: str, st: dict, msg: str, tries: int, missing: dict, secs: float = 0.0,
                        last_fail: str = "") -> tuple[str, float]:
        """What to do after a failed step, by code rules on the facts read off the message. (Jev used to choose: it
        picked replan 25 times in 26 in live play, the code default, so the rules do it now.)"""
        if tries >= 3:
            return "replan", 1.0
        f = decide.failure_facts(msg)
        if f["already_done"] or f["thing_to_remove_is_gone"]:
            return "skip", 1.0
        if f["blocked_only_by_the_character"]:
            return "retry", 1.0
        if f["timed_out"]:
            # A short hiccup is worth one more go. A step that ran over a minute, or got stuck where the last try did,
            # needs a different step: on 30 Oct 15 unchanged retries failed again (32 min), one 420 s connect three
            # times in a row.
            stuck_at = re.search(r"stuck at (-?[\d.]+),\s*(-?[\d.]+)", msg)
            same_spot = bool(stuck_at and stuck_at.group(0) in last_fail)
            if secs < 60 and not same_spot and tries < 2:
                return "retry", 1.0
            return "replan", 1.0
        if missing and not f["item_exists_nowhere"]:
            return "get_items", 1.0
        return "replan", 1.0

    # ------------------------------------------------------------------ verifying
    async def _verify(self, o: Order, plan: dict) -> tuple[bool, str]:
        """Machine checks from the plan's expect list (a build gets a `built` check by itself). Waits up to ~60 s
        for things to start running. A plan with no checks at all is done once its steps ran. (Jev used to judge
        those from the goal's words: it said "not met" all 15 times in live play, and each one cost a replan.)"""
        exp = [e for e in (plan.get("expect") or []) if isinstance(e, dict)]
        if not exp and all(st.get("do") in ("say", "wait", "research", "follow", "hop", "move", "upgrade", "clear", "purge",
                                            "sweep", "tag", "landfill")
                           for st in plan.get("steps") or []):
            # an acknowledgement or a research queue, or a step that reports exactly what it did (a move: live test,
            # "hop to vulcanus, walk to the player" got a second plan only to say it was there)
            return True, "nothing more to check"
        # a pipe laid to a machine's inlet for a fluid: done when that fluid arrives there, not when the pipe stands
        for st in plan.get("steps") or []:
            if st.get("do") == "connect" and st.get("to_fluid") and isinstance(st.get("to"), (list, tuple)) and not any(
                    x.get("check") == "fluid_reaches" and x.get("fluid") == st["to_fluid"] for x in exp):
                exp.append({"check": "fluid_reaches", "x": float(st["to"][0]), "y": float(st["to"][1]),
                            "fluid": st["to_fluid"]})
        builds = [st for st in plan.get("steps") or [] if st.get("do") in ("ghosts", "block", "design", "stamp",
                                                                            "place", "build_ghosts", "route")]
        if builds and not any(e.get("check") == "built" for e in exp):
            from .lint import plan_points
            pts = plan_points(builds)
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                exp.append({"check": "built", "x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2,
                            "radius": max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 2})
        if not exp:
            return True, "all steps ran (the plan had no checks)"
        last = ""
        # a plan that already waited has given things time to start: don't wait as long again
        end_wait = float(plan.get("_end_wait") or 0)  # trailing waits the checker polls through instead
        waited = sum(float(st.get("seconds") or 0) for st in plan.get("steps") or [] if st.get("do") == "wait")
        waited -= end_wait
        rounds = 2 if waited >= 30 else 8
        if any(x.get("check") == "rate" for x in exp):
            rounds = max(rounds, 16)  # a rate is measured over at least 45 s
        if end_wait:
            rounds = max(rounds, min(40, int(end_wait / 6) + 2))
        # items need time to travel a long new belt (a yellow belt moves 1.875 tiles/s): wait that long too
        def xy(v):  # a tile, or None for an "end:N" reference (known only when the plan runs)
            return v if isinstance(v, (list, tuple)) and len(v) == 2 else None
        belt = sum(abs(float(xy(st["to"])[0]) - float(xy(st["from"])[0])) +
                   abs(float(xy(st["to"])[1]) - float(xy(st["from"])[1]))
                   for st in plan.get("steps") or [] if st.get("do") == "connect" and "belt" in str(st.get("item"))
                   and xy(st.get("from")) and xy(st.get("to")))
        o.belt_len = max(o.belt_len, belt)
        if any(e.get("check") in ("belt_carries", "has_item") for e in exp):
            belt = max(belt, o.belt_len)  # a fix plan for an order with a long belt still waits for the items
        if belt > 60:
            rounds = max(rounds, min(40, 4 + int((belt / 1.875 - waited) / 6)))
        for k in range(rounds):
            await play_sleep(self.g, 6 if k else 4, lambda: o.status == "cancelled")
            results = [(e, *await self._check(e)) for e in exp]
            self.tasks.checks(o, results)
            bad = [msg for _, ok, msg in results if not ok]
            if not bad:
                return True, "all expectations met"
            last = "Expectations not met: " + "; ".join(bad)
            if any(e.get("check") == "built" for e, ok, _ in results if not ok):
                break  # missing buildings won't appear by waiting
        center = o.focus or tuple((await self.g.me()).get("position") or (0, 0))
        try:
            w = await self.world(center, 20)
            fl = w.faults()
            heal = [f for f in fl if f["kind"] in self.HEAL_KINDS and f.get("fixes")
                    and (self.independent or (f["kind"] != "boiler_fuel" and mode.near_plan(plan, f["at"])))]
            if heal and not plan.get("_healed"):
                # faults code can fix by itself (fuel, power) get fixed before the planner hears about it
                plan["_healed"] = True
                done = []
                # machines without power next to each other: one power step over all of them
                unpowered = [f for f in heal if f["kind"] == "no_power"]
                if len(unpowered) > 1:
                    xs, ys = [f["at"][0] for f in unpowered], [f["at"][1] for f in unpowered]
                    heal = [f for f in heal if f["kind"] != "no_power"] + [{
                        "kind": "no_power", "text": f"{len(unpowered)} machines without power",
                        "fixes": [{"do": "power", "x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2,
                                   "radius": max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + 3,
                                   "done": f"connected {len(unpowered)} machines to the grid"}]}]
                for f in heal[:6]:
                    fx = f["fixes"][0]
                    if fx.get("do") == "refuel_boilers":
                        r = {"ok": await self._refuel_grid(w, f.get("grid"))}
                    else:
                        r = await self.runner.run({k: v for k, v in fx.items() if k not in ("text", "done")})
                    self.log({"kind": "heal", "order": o.id, "fault": f["text"], "ok": r.get("ok")})
                    if r.get("ok"):
                        done.append(fx.get("done") or fx.get("text"))
                if done:
                    ok2, rep2 = await self._verify(o, plan)
                    note = "The actor fixed by itself before checking again: " + "; ".join(done) + "."
                    return ok2, (rep2 if ok2 else f"{note}\n{rep2}")
            if fl:
                last += "\nProblems the actor sees there now: " + "; ".join(f["text"] for f in fl[:10])
        except Exception as ex:  # noqa: BLE001
            self.log({"kind": "error", "where": "verify faults", "error": repr(ex)})
        return False, last

    RATE_WORDS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:a|an|per|/)\s*(?:minute|min)\b", re.I)

    async def _order_rate_gap(self, o: Order) -> str | None:
        """When the order names a product and a rate ("yellow science for 15 a minute") and the plan said it was
        finished, the base has to make at least half that rate (it ramps up; the planner can answer with a wait).
        b12: a planner marked processing units alone as the whole yellow science order. Up to 3 times an order."""
        if o.rate_asks >= 3:
            return None
        m = self.RATE_WORDS.search(o.text or "")
        if not m:
            return None
        want = float(m.group(1))
        names = quickbuild.products_named(o.text, [r for r in self.recipes if not r.endswith("-barrel")])
        packs = [n for n in names if n.endswith("-science-pack")]
        item = packs[0] if len(packs) == 1 else (names[0] if len(names) == 1 else None)
        if not item or want <= 0:
            return None
        try:
            prod = await self.g.call("production", agent=self.name, limit=1000)  # all items: a pack can rank low
            made = float((prod.get("per_minute_produced") or {}).get(item, 0))
        except Exception:  # noqa: BLE001
            return None
        self.log({"kind": "rate_gate", "order": o.id, "item": item, "want": want, "made": made})
        if made >= 0.5 * want:
            return None
        o.rate_asks += 1
        return (f"Your plan for order {o.id} (\"{o.text}\") finished and its checks passed, but the order asks for "
                f"{item} at {want:g} a minute and the base makes {made:g} a minute now. Submit what's still missing for "
                "that rate (more=true while more follows); if what's built will reach it on its own, submit a plan "
                "with just a wait step long enough for it to ramp up." +
                ("" if self.independent else " If it's built and only short of what the base supplies, don't build more "
                 "supply: say in one line what is short and by how much, and submit just a wait step."))

    async def _check(self, e: dict) -> tuple[bool, str]:
        c = e.get("check")
        try:
            if c == "working":
                near = e.get("near") or [e.get("x"), e.get("y")]
                r = float(e.get("radius", 12))
                w = await self.world(tuple(near), int(r) + 3)
                ms = [m for m in w.of_type("assembling-machine", "furnace", "lab", "mining-drill", "boiler", "generator",
                                           "agricultural-tower", "rocket-silo")
                      if abs(m["x"] - near[0]) <= r and abs(m["y"] - near[1]) <= r
                      and (not e.get("recipe") or m.get("r") == e["recipe"] or m.get("n") == e["recipe"])]
                n_ok = sum(1 for m in ms if m.get("s") in ("working", "full_output") or (
                    # a farm waits most of the time: for plants to grow, or for room to plant. Without seeds it's stuck
                    m["t"] == "agricultural-tower" and str(m.get("s")).startswith(("waiting_for_plants", "no_spot"))))
                need = int(e.get("count", 1))
                if n_ok >= need:
                    return True, ""
                states = ", ".join(sorted({f"{m['n']} {w.label.get(m['u'])}: {m.get('s')}" for m in ms})[:8])
                # which ingredient the starved ones lack (campaign replans kept guessing: q6, q10 and p9's
                # advanced-circuit rows said only "item_ingredient_shortage")
                short: dict[str, int] = {}
                for m in ms:
                    if m.get("s") != "item_ingredient_shortage" or not m.get("r"):
                        continue
                    ings = (self.recipes.get(m["r"]) or {}).get("ingredients") or {}
                    have = m.get("inp") or {}
                    for it, amt in (ings.items() if isinstance(ings, dict) else []):
                        if it in FLUID_NAMES:
                            continue
                        n_need = amt if isinstance(amt, (int, float)) else 1
                        if (have.get(it, 0) if isinstance(have, dict) else 0) < n_need:
                            short[it] = short.get(it, 0) + 1
                lack = ("; short of " + ", ".join(f"{it} in {n}" for it, n in sorted(short.items(), key=lambda kv: -kv[1])[:4])
                        if short else "")
                return False, (f"{n_ok}/{need} {e.get('recipe') or 'machines'} working near {fmt_xy(near)} "
                               f"({states or 'none found'}{lack})")
            if c == "built":
                p = (float(e["x"]), float(e["y"]))
                sc = await self.g.scan(center=p, radius=int(float(e.get("radius", 10))) + 1)
                left = [x for x in (sc.get("ents") or []) if x.get("ghost")]
                if not left:
                    return True, ""
                kinds = {}
                for x in left:
                    kinds[x["n"]] = kinds.get(x["n"], 0) + 1
                return False, f"{len(left)} planned buildings still unbuilt near {fmt_xy(p)}: {items_words(kinds, 5)}"
            if c == "has_item":
                w = await self.world((e["x"], e["y"]), 3)
                ent = w.at(e["x"], e["y"])
                if not ent:
                    return False, f"nothing at {e['x']},{e['y']}"
                have = sum((ent.get(k) or {}).get(e["item"], 0) for k in ("inv", "out", "inp", "fuel"))
                if have >= int(e.get("count", 1)):
                    return True, ""
                return False, f"{ent['n']} at {e['x']},{e['y']} holds {have} {e['item']} (want {e.get('count', 1)})"
            if c == "powered":
                near = e.get("near") or [e.get("x"), e.get("y")]
                r = float(e.get("radius", 8))
                w = await self.world(tuple(near), int(r) + 3)
                bad = [m for m in w.near(near, r) if m.get("pw")]
                return (not bad), ("" if not bad else f"{len(bad)} machines without power near {fmt_xy(near)}")
            if c == "rate":
                # a block's sustained output: crafts finished by the machines making the item within radius,
                # counted between two looks at least 45 s apart (the first look only starts the clock)
                from .ratios import RECIPES
                near = e.get("near") or [e.get("x"), e.get("y")]
                r = float(e.get("radius", 12))
                item, want = e["item"], float(e.get("per_min") or 0)
                w = await self.world(tuple(near), int(r) + 3)
                made = 0.0
                for m in w.of_type("assembling-machine", "furnace", "rocket-silo"):
                    if abs(m["x"] - near[0]) > r or abs(m["y"] - near[1]) > r or m.get("pf") is None:
                        continue
                    rec = RECIPES.get(m.get("r") or "")
                    per = sum(p["amount"] for p in (rec or {}).get("products", []) if p["name"] == item)
                    made += per * m["pf"]
                key = (item, round(near[0]), round(near[1]))
                marks = self.__dict__.setdefault("_rate_marks", {})
                t0, m0 = marks.get(key, (None, None))
                now = time.time()
                if t0 is None or now - t0 > 900 or made < m0:
                    marks[key] = (now, made)
                    return False, f"measuring {item} output near {fmt_xy(near)} (needs about a minute)"
                if now - t0 < 45:
                    return False, f"measuring {item} output near {fmt_xy(near)} ({now - t0:.0f} s so far)"
                rate = (made - m0) / (now - t0) * 60
                if rate >= 0.85 * want:
                    return True, ""
                return False, f"{item} near {fmt_xy(near)}: {rate:.1f}/min, want {want:g}/min"
            if c == "fluid_reaches":
                # the machine at x,y gets the fluid at an inlet (p1: "petroleum pipe order 'done' in 3 m but false:
                # plastic plants still no petroleum")
                w = await self.world((e["x"], e["y"]), 4)
                ent = w.at(e["x"], e["y"])
                if not ent:
                    return False, f"nothing at {e['x']},{e['y']}"
                fin = ent.get("fin")
                if fin is None:
                    return True, ""  # no inlet data for this kind of building: don't block on it
                fl = e["fluid"]
                if any((b.get("have") == fl or b.get("want") == fl) and (b.get("amt") or 0) > 0 for b in fin):
                    return True, ""
                inlet = next((b for b in fin if b.get("want") == fl), None)
                pipes = ", ".join(inlet.get("pipes") or []) if inlet else ""
                return False, (f"no {fl} reaches the {ent['n']} at {fmt_xy((ent['x'], ent['y']))} yet"
                               + (f" (the pipes at its {fl} inlet carry {pipes})" if pipes else
                                  " (its inlet's pipes are empty: the source isn't flowing or the line doesn't reach it)"))
            if c == "belt_carries":
                w = await self.world((e["x"], e["y"]), 4)
                ent = w.at(e["x"], e["y"])
                ln = w.line_of.get(ent["u"]) if ent else None
                if ln and e["item"] in ln.items:
                    return True, ""
                return False, f"belt at {e['x']},{e['y']} carries {items_words(ln.items if ln else None, 3)}"
        except Exception as ex:  # noqa: BLE001
            return False, f"check {c} failed: {ex!r}"
        return True, ""  # unknown checks don't block

    # ------------------------------------------------------------------ fast playbooks
    @staticmethod
    def _stopped(w: World) -> set[int]:
        return {m["u"] for m in w.of_type("assembling-machine", "furnace", "lab", "mining-drill", "boiler")
                if m.get("s") not in ("working", "full_output", "normal", None)}

    async def _settled(self, o: Order, watch: set[int], secs: float = 50) -> tuple[bool, World]:
        """Poll until none of the watched machines is stopped (they got going), or time runs out."""
        t0 = time.time()
        while True:
            w = await self.world(o.focus, 18)
            still = self._stopped(w) & watch
            if not still:
                return True, w
            if time.time() - t0 > secs:
                return False, w
            await asyncio.sleep(5)

    async def _fix(self, o: Order):
        """Find faults near the point; Jev picks the one the player means; run its fix; wait for the stopped
        machines to start; up to 6 rounds. Returns True, or a report for the thinker."""
        fixed = []
        w = await self.world(o.focus, 18)
        watch = self._stopped(w)
        # products the order names ("no gears coming out"): a machine there set to something else is a fault too
        # (and in what the player said after: "still no gears" names the product the order didn't)
        wanted = quickbuild.products_named(" ".join([o.text] + o.notes),
                                           [r for r in self.recipes if not r.endswith("-barrel")])
        fixed_keys: set = set()
        for rnd in range(6):
            if o.status == "cancelled":
                return False
            if rnd:
                w = await self.world(o.focus, 18)
            allf = w.wanted_faults(wanted) + w.faults()
            await self._look_past_edge(w, allf)
            fl = [f for f in allf if f.get("fixes")]
            if not fl:
                # nothing wrong here: the cause may be up or down the line ("no gears" when the ore belt feeding the
                # furnaces has a gap 20 tiles away). Look wider, at what's linked to this spot by belts and inserters.
                wide, traced = await self._traced_faults(o.focus)
                if traced:
                    self.log({"kind": "fix_traced", "order": o.id, "faults": [f["text"] for f in traced][:8]})
                    w, allf, fl = wide, traced, traced
            if not allf and not (self._stopped(w) & watch):
                if fixed:
                    await self.say(fixed_words(fixed))
                    return True
                return "no faults found near the point and nothing there is stopped (the cause may be elsewhere)"
            if not fl:
                pre = f"I already did: {'; '.join(fixed)}. " if fixed else ""
                return pre + "Problems I see but can't fix by myself: " + "; ".join(f["text"] for f in allf[:8])
            # faults of the same kind are one option ("4 furnaces: output full"): they're usually one problem, and
            # picking one of four identical faults only splits Jev's confidence
            groups: dict = {}
            for f in fl:
                groups.setdefault(f["kind"], []).append(f)
            opts = []
            for kind, mem in groups.items():
                text = mem[0]["text"] if len(mem) == 1 else f"{len(mem)} of these: {mem[0]['text']}"
                opts.append({"text": text, "members": mem})
            idx, conf, p_any, p_all = await decide.fault(self.jev, o.text, opts)
            self.log({"kind": "fault_pick", "order": o.id, "faults": [x["text"] for x in opts], "pick": idx,
                      "conf": round(conf, 3), "p_any": round(p_any, 3), "p_all": round(p_all, 3)})
            if idx is None or idx >= len(opts) or (conf < 0.4 and p_any < 0.5):
                return "unsure which fault is meant: " + "; ".join(x["text"] for x in opts[:6])
            m0 = opts[idx]["members"][0]
            key = (m0["kind"], m0.get("grid") if m0["kind"] == "boiler_fuel" else (m0.get("u") or m0["text"]))
            if key in fixed_keys:
                # fixed once already and back within a minute: whatever supplies it doesn't keep up, and fixing it
                # again by hand only loops
                pre = f"I did: {fixed_words(fixed)}. " if fixed else ""
                return (pre + f"'{m0['text']}' keeps coming back after I fix it by hand: its supply doesn't keep up "
                        "and needs a lasting fix")
            fixed_keys.add(key)
            # "get it all running": every fault code can fix there in this round, the one Jev picked first
            # (a recipe change only when it's the one picked: it rests on reading the order, not on what's broken)
            extra = [g for i, g in enumerate(opts) if i != idx and g["members"][0]["kind"] != "wanted_recipe"] \
                if p_all >= 0.7 else []
            if opts[idx]["members"][0]["kind"] == "no_fuel" and not rnd:
                # the same line's other burners are usually out too, past the edge of the view: fuel them in this round
                _, traced = await self._traced_faults(o.focus)
                have = {m.get("u") for m in opts[idx]["members"]}
                more = [t for t in traced if t["kind"] == "no_fuel" and t.get("u") not in have]
                if more:
                    self.log({"kind": "fix_traced", "order": o.id, "faults": [t["text"] for t in more][:8]})
                    opts[idx]["members"] = opts[idx]["members"] + more
            r, f, fx = {"ok": True}, None, None
            for f in opts[idx]["members"] + [m for g in extra for m in g["members"]]:
                main = f in opts[idx]["members"]
                fx = f["fixes"][0]
                step = {k: v for k, v in fx.items() if k != "text"}
                if fx.get("do") == "refuel_boilers":
                    ok = await self._refuel_grid(w, f.get("grid"))
                    r = {"ok": ok, "msg": "refuelled boilers" if ok else "couldn't refuel boilers"}
                else:
                    await self.g.status(text=fx.get("text", "")[:80])
                    r = await self.runner.run(step)
                    if r.get("ok") and fx.get("then_power"):  # a new generator has to touch the grid too
                        r = await self.runner.run({"do": "power", "x": fx["x"], "y": fx["y"], "radius": 3})
                    if r.get("ok") and fx.get("then_purge"):  # the old product left on its belt
                        r = await self.runner.run({"do": "purge", **fx["then_purge"]})
                    if r.get("ok") and fx.get("then_refuel"):  # a new burner inserter needs a few coal to start
                        r = await self.runner.run({"do": "refuel", "x": fx["x"], "y": fx["y"], "count": 5})
                self.log({"kind": "fix", "order": o.id, "fault": f["text"], "fix": fx, "ok": r.get("ok"),
                          "msg": r.get("msg")})
                if not r.get("ok") and main:
                    return f"tried to fix '{f['text']}' by '{fx.get('text')}' and it failed: {r.get('msg')}"
                if r.get("ok"):
                    fixed.append(fx.get("done") or fx.get("text"))
                    if fx.get("do") == "refuel":
                        self._remember_fuelled(float(fx["x"]), float(fx["y"]))
            self.metrics["fast_path"] += 1
            # let it run: success when the machines that were stopped got going
            ok, w2 = await self._settled(o, watch or self._stopped(w))
            if ok and not [f for f in w2.faults() if f.get("fixes")]:
                await self.say(fixed_words(fixed))
                return True
        w = await self.world(o.focus, 18)
        return (f"I did: {'; '.join(fixed)}, but problems remain: " + "; ".join(f["text"] for f in w.faults()[:8]))

    async def _traced_faults(self, at, near: float = 12, reach: int = 40) -> tuple[World, list[dict]]:
        """Fixable faults within `reach` of the point on things linked by belts and inserters to what stands within
        `near` of it."""
        w = await self.world(at, reach)
        seeds = {e["u"] for e in w.near(at, near) if e["t"] != "electric-pole"}
        linked = w.connected(seeds)
        pos = [(w.ents[u]["x"], w.ents[u]["y"]) for u in linked]
        out = []
        for f in w.faults():
            if not f.get("fixes"):
                continue
            if f.get("u") in linked or (f.get("at") and not f.get("u") and any(
                    abs(f["at"][0] - x) <= 1.5 and abs(f["at"][1] - y) <= 1.5 for x, y in pos)):
                out.append(f)
        return w, out

    async def _look_past_edge(self, w: World, faults: list[dict]) -> None:
        """A machine stopped with its output full, whose output inserter drops into something outside the area
        looked at: look there, and if it's a full chest, emptying it is the fix."""
        for f in faults:
            if f["kind"] != "output_full" or f.get("fixes"):
                continue
            for i in w.takers.get(f.get("u"), []):
                ins = w.ents.get(i) or {}
                dp = ins.get("dp")
                if not dp or (ins.get("dpu") in w.ents):
                    continue
                try:
                    near = await self.world((dp[0], dp[1]), 3)
                except Exception:  # noqa: BLE001
                    continue
                c = near.at(dp[0], dp[1])
                if c and c.get("t") in CHESTS and not c.get("free"):
                    f["fixes"] = [{"do": "empty_chest", "x": c["x"], "y": c["y"],
                                   "text": f"empty the full chest at {fmt_xy((c['x'], c['y']))}",
                                   "done": f"made room in the full chest at {fmt_xy((c['x'], c['y']))}"}]
                    f["text"] += f" (the chest it fills, at {fmt_xy((c['x'], c['y']))}, is full)"
                    break

    async def _wide_faults(self, center, reach: int = 160) -> list[tuple[dict, World]]:
        """Faults over a wide area: a grid of scans around center (each radius 64), de-duplicated."""
        out, seen = [], set()
        step = 120
        offs = [k * step for k in range(-(reach // step), reach // step + 1)]
        for dx in offs:
            for dy in offs:
                w = await self.world((center[0] + dx, center[1] + dy), 64)
                for f in w.faults():
                    key = (f["kind"], f.get("u"), tuple(f.get("at") or ()))
                    if key in seen or not f.get("fixes") or self._buffer(w, f):
                        continue
                    seen.add(key)
                    out.append((f, w))
        return out

    async def _fix_wide(self, o: Order):
        """Many sites: find every fixable fault in a wide area and fix them nearest-first, twice over."""
        fixed, failed = [], []
        for rnd in range(3):
            found = await self._wide_faults(o.focus)
            self.log({"kind": "wide_faults", "order": o.id, "round": rnd, "n": len(found),
                      "faults": [f["text"] for f, _ in found][:40]})
            if not found:
                break
            me = await self.g.me()
            pos = tuple(me.get("position") or o.focus)
            todo = list(found)
            while todo:
                todo.sort(key=lambda fw: (fw[0]["at"][0] - pos[0]) ** 2 + (fw[0]["at"][1] - pos[1]) ** 2)
                f, w = todo.pop(0)
                fx = f["fixes"][0]
                step = {k: v for k, v in fx.items() if k != "text"}
                if fx.get("do") == "refuel_boilers":
                    ok = await self._refuel_grid(w, f.get("grid"))
                    r = {"ok": ok, "msg": ""}
                else:
                    await self.g.status(text=fx.get("text", "")[:80])
                    r = await self.runner.run(step)
                    if r.get("ok") and fx.get("then_power"):  # a new generator has to touch the grid too
                        r = await self.runner.run({"do": "power", "x": fx["x"], "y": fx["y"], "radius": 3})
                    if r.get("ok") and fx.get("then_purge"):  # the old product left on its belt
                        r = await self.runner.run({"do": "purge", **fx["then_purge"]})
                    if r.get("ok") and fx.get("then_refuel"):  # a new burner inserter needs a few coal to start
                        r = await self.runner.run({"do": "refuel", "x": fx["x"], "y": fx["y"], "count": 5})
                self.log({"kind": "fix", "order": o.id, "fault": f["text"], "fix": fx, "ok": r.get("ok"),
                          "msg": r.get("msg")})
                (fixed if r.get("ok") else failed).append(fx.get("done") or fx.get("text"))
                if r.get("ok") and fx.get("do") == "refuel":
                    self._remember_fuelled(float(fx["x"]), float(fx["y"]))
                pos = tuple(f.get("at") or pos)
                self.metrics["fast_path"] += 1
            await asyncio.sleep(10)
        left = await self._wide_faults(o.focus)
        if not left and fixed:
            await self.say(f"fixed {len(fixed)} things: " + fixed_words(fixed))
            return True
        return (f"I fixed {len(fixed)} things ({'; '.join(fixed[:8])}); failed: {'; '.join(failed[:5]) or 'none'}. "
                f"Still broken: " + "; ".join(f["text"] for f, _ in left[:10]))

    @staticmethod
    def _numbered(text: str) -> bool:
        """A numbered list of at least two items: "1) ... 2) ..." or "(1) ... (2) ..." or "1. ... 2. ..."."""
        text = GPS.sub("", text)
        return bool(re.search(r"(^|\s)\(?1[).]\s", text) and re.search(r"(^|\s)\(?2[).]\s", text))

    @staticmethod
    def _detailed(text: str) -> bool:
        """An order that spells out what to do: a numbered list, or more than 40 words besides gps tags."""
        text = GPS.sub("", text)
        return bool(re.search(r"(^|\s)\(?[1-9]\)\s", text)) or len(re.findall(r"[a-zA-Z']+", text)) > 40

    @staticmethod
    def _says_what_is_wrong(note: str) -> bool:
        """'not done yet' says only that; 'not done yet: drills on grid is 0, needs 2' says what's wrong, and the
        order's own checks passing again doesn't answer it (the regression check's x-outpost: "it's running", twice)."""
        text = re.sub(r"^[^:]*?:\s*", "", note, count=1) if ": " in note else note  # drop "speaker: "
        text = re.sub(r"@\S+", "", text)
        return bool(GPS.search(text) or re.search(r"\d", text) or len(re.findall(r"[a-zA-Z']+", text)) > 6)

    def _busy(self) -> bool:
        return any(x.status in ("new", "working", "thinking") for x in self.orders)

    @staticmethod
    def _buffer(w: World, f: dict) -> bool:
        """A full chest that's a store doing its job, not a fault: ore, coal or stone at a mine (the drills just pause),
        or products at the end of a line that no inserter takes from (the machines pause until someone uses them).
        Emptying either only fills the serf's pockets: in the campaigns 489 of 791 'empty the full chest' fixes
        failed on full pockets, and the rest bought a few minutes of plates nobody used. A player can still ask for
        it at a spot (the point fix), and the planner has the step."""
        if f["kind"] == "chest_full":
            e = w.ents.get(f.get("u")) or {}
        elif f["kind"] == "output_full" and f.get("fixes") and f["fixes"][0].get("do") == "empty_chest":
            e = w.at(f["fixes"][0]["x"], f["fixes"][0]["y"]) or {}
        else:
            return False
        inv = e.get("inv") or {}
        return bool(inv) and (all(k in RAW for k in inv) or not w.takers.get(e.get("u")))

    def _remember_fuelled(self, x: float, y: float) -> None:
        """A burner the actor fuelled by hand: it will run dry again, so it's kept topped up (_top_up_burners)."""
        if not any(abs(x - a) < 1 and abs(y - b) < 1 for a, b in self.fuelled):
            self.fuelled = (self.fuelled + [(x, y)])[-40:]

    async def _top_up_burners(self, limit: int = 8) -> None:
        """Refuel the burners it fuelled before once one is nearly out (under 5), before they stop. At most once a
        minute. Every burner under 15 goes in the same round, with coal for all of them fetched in one trip and
        visited nearest first (on a fresh map the coal and the iron drills are often 100+ tiles apart)."""
        if time.time() - getattr(self, "_topup_t", 0) < 55:
            return
        self._topup_t = time.time()
        levels = []
        for x, y in list(getattr(self, "fuelled", []))[:40]:
            try:
                w = await self.world((x, y), 2)
                e = w.at(x, y)
                if not e or "fuel" not in e:
                    self.fuelled.remove((x, y))
                    continue
                levels.append((x, y, sum((e.get("fuel") or {}).values()), e.get("n")))
            except Exception as ex:  # noqa: BLE001
                self.log({"kind": "error", "where": "top_up", "error": repr(ex)})
        if not any(n < 5 for _, _, n, _ in levels):
            return
        batch = [q for q in levels if q[2] < 15]
        me = await self.g.me()
        at = tuple(me.get("position") or (0, 0))
        route = []
        while batch and len(route) < limit:
            q = min(batch, key=lambda q: math.hypot(q[0] - at[0], q[1] - at[1]))
            batch.remove(q)
            route.append(q)
            at = (q[0], q[1])
        self.log({"kind": "top_up", "n": len(route), "at": [[q[0], q[1]] for q in route]})
        for i, (x, y, _, name) in enumerate(route):
            if self._busy():
                break
            try:
                step = {"do": "refuel", "x": x, "y": y}
                if i == 0:
                    step["stock"] = min(200, 20 * len(route))
                await self.runner.run(step)
            except Exception as ex:  # noqa: BLE001
                self.log({"kind": "error", "where": "top_up", "error": repr(ex)})

    async def _keep_lights_on(self, o: Order) -> None:
        """Between the steps of a plan, once a minute: refuel the low boilers of the grid where the order is. A
        hand-fed base otherwise goes dark in the middle of a long order, and every blackout costs a replan."""
        if not self.independent or not o.focus or time.time() - getattr(self, "_lights_t", 0) < 60:
            return
        self._lights_t = time.time()
        try:
            w = await self.world(o.focus, 12)
            for g in list(w.grids.values()):
                if g.get("boilers_low_fuel"):
                    self.log({"kind": "keep_power", "order": o.id, "grid": g["id"], "low": g["boilers_low_fuel"]})
                    await self._refuel_grid(w, g["id"])
            await self._top_up_burners()
        except Exception as e:  # noqa: BLE001
            self.log({"kind": "error", "where": "keep_power", "error": repr(e)})

    async def _refuel_grid(self, w: World, grid_id) -> bool:
        """Fill the grid's boilers that are low (the scan says where, even outside the area looked at). A boiler at
        full load burns ~0.45 coal/s, so they get a full stack (50), not the usual 20."""
        g = w.grids.get(grid_id) or {}
        at = [tuple(b) for b in g.get("boilers_low_at") or []]
        if not at:
            at = [(e["x"], e["y"]) for e in w.of_type("boiler") if sum((e.get("fuel") or {}).values()) < 5]
        ok = True
        for x, y in at:
            r = await self.runner.run({"do": "refuel", "x": x, "y": y, "count": 50, "stock": 50 * len(at)})
            ok = ok and bool(r.get("ok"))
        return ok

    def parse_items(self, text: str) -> list[tuple[str, int]]:
        """'20 inserters and 50 transport belts' -> [(inserter, 20), (transport-belt, 50)]."""
        out = []
        t = re.sub(r"\[gps=[^\]]*\]", " ", text.lower())
        for m in re.finditer(r"(\d+)\s*x?\s+([a-z][a-z \-]{1,40})", t):
            n = int(m.group(1))
            words = re.split(r"[\s\-]+", m.group(2).strip())
            best = None
            for k in range(min(4, len(words)), 0, -1):
                cand = "-".join(words[:k])
                for v in (cand, cand.rstrip("s"), re.sub(r"ies$", "y", cand), re.sub(r"es$", "", cand)):
                    if v in self.items:
                        best = v
                        break
                if best:
                    break
            if best:
                out.append((best, n))
        return out

    async def _deliver(self, o: Order):
        items = self.parse_items(o.text)
        if not items:
            return "couldn't tell which items"
        if not o.focus:  # "bring me 50 plates": to the player who asked
            await self.say("on it: " + ", ".join(f"{n} {i}" for i, n in items))
            for item, n in items:
                got = await self.runner.ensure(item, n)
                if not got.get("ok"):
                    return f"couldn't get {n} {item}: {got.get('msg')}"
                r = await self.runner._act({"op": "insert", "player": o.speaker, "item": item, "count": n}, timeout=180)
                self.log({"kind": "deliver", "order": o.id, "item": item, "n": n, "ok": r.get("ok"), "msg": r.get("msg")})
                if not r.get("ok"):
                    return f"handing {n} {item} to {o.speaker} failed: {r.get('msg')}"
            self.metrics["fast_path"] += 1
            await self.say("there you go")
            return True
        x, y = o.focus
        w = await self.world((x, y), 3)
        target = w.at(x, y) or next(iter(w.near((x, y), 1.5, types={"container", "logistic-container"})), None)
        if not target:
            return f"no chest at {x},{y}"
        await self.say("on it: " + ", ".join(f"{n} {i}" for i, n in items))
        for item, n in items:
            r = await self.runner.run({"do": "insert", "x": target["x"], "y": target["y"], "item": item, "count": n})
            self.log({"kind": "deliver", "order": o.id, "item": item, "n": n, "ok": r.get("ok"), "msg": r.get("msg")})
            if not r.get("ok"):
                return f"delivering {n} {item} failed: {r.get('msg')}"
            ins = int(r.get("inserted") or 0)
            if ins < n:
                more = await self.runner.run({"do": "insert", "x": target["x"], "y": target["y"], "item": item,
                                              "count": n - ins})
                if not more.get("ok"):
                    return f"only got {ins} of {n} {item} in: {more.get('msg')}"
        self.metrics["fast_path"] += 1
        await self.say("done, they're in the chest")
        return True

    # ------------------------------------------------------------------ reading the world
    async def materials(self) -> list[tuple[str, int]]:
        """Items in the force's storage chests (not endless ones), biggest first."""
        t = (await self.g.call("query", what="materials")).get("materials") or {}
        return sorted(((k, int(v)) for k, v in t.items()), key=lambda kv: -kv[1]) if isinstance(t, dict) else []

    async def world(self, center, radius: int = 20) -> World:
        sc = await self.g.scan(center=center, radius=radius)
        return World(sc, self.recipes)
