"""The advisor: answers a player's question about their own game ("why does my fruit line keep jamming?", "what should
I research next?", "how do I set up steel here?") from the live world, not from general knowledge.

It only looks. It has no plan, order or say tools, so a question never makes the serf do anything, and it runs next to
the planner in its own session: a question asked while the serf builds something doesn't wait for the build.
A question belongs to one of the player's chats (the mod's chat window). The session of the last chat used stays open;
going back to another one, or starting again after a restart, begins a new session with that chat's messages.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path

from . import gamestate as gs, plans, questions, rules

log = logging.getLogger("jev.advisor")

MODEL = "claude-opus-5-6"
OUT_MAX = 24000  # characters of one tool reply
WINDOW_MAX = 5800  # the mod's window takes 6000

SYSTEM = """You advise a Factorio 2.1 (Space Age) player about their own running game. They ask in game chat; your \
answer shows in a chat window next to their game. With each question you get the current situation, and \
you have read-only tools to look closer. You can't change anything in the game.

How to answer:
- Answer about THEIR base. Before you explain a problem, look at the place it happens (machines, then look) and name \
the actual cause you see: which machine, what it holds, what it lacks, how fresh it is. Before you suggest a build or \
a next step, check what they have researched, made and stored, and suggest what they can do now with that.
- Separate what you saw from what you infer. If the data doesn't show the cause, say what you checked and what would \
settle it. Don't tell them to go and check something you can look up yourself: look it up. Never invent numbers, positions or buildings. Readings are one moment: a machine that is starved right now \
may work a minute later, so compare with `flows` (1 min, 10 min, 1 h) before calling something broken.
- They have mods and version 2.1 numbers differ from what you remember. Take recipes, machine speeds, spoil times and \
fuel from `facts`, not from memory. The wiki is for mechanics; it is 2.0 era.
- Work out amounts: machines, belts, minutes. Show the short version of the sum.
- Don't push them past the game: suggest legitimate play only, no cheats or console commands.

Things that are easy to get wrong:
- spoiled percentages: 0 is fresh, 100 is spoiling now. What a machine makes inherits the staleness of its \
ingredients for most recipes, so old fruit gives old products.
- "used" in flows is what machines consumed; an item both unused and full on belts is backed up, not short.
- a biochamber burns nutrients as fuel: status no_fuel there means no nutrients, not coal.
- the player may be on another planet than the problem. Every tool takes a planet; default is the player's.

Planning a build together. When the player wants to plan something (often a plan they made in Helmod: read it with \
helmod), you work out with them everything that has to be settled before the AI helper builds it, so that building is \
only following the plan:
- First look: the Helmod plan or the rates, then whether the base can feed it (flows, diagnose, look), where the inputs \
run, where there's room (ground), spare power (network, situation), and whether machines and modules are researched and stored. \
Settle whatever you can see for yourself.
- Then ask the rest with ask_player, all of it in one call, your recommendation first. Don't write the questions into \
your answer. What may need settling: the target rate; each input the base makes too little of (expand it, or accept \
that it caps the factory for now); where each input is taken (main bus, another belt, a new site) and who goes first when \
it's short; what is made in the factory and what is taken ready-made; more than one belt's worth of an item; water and \
other fluids; where the product goes; what happens to side products, seeds, waste and spoilage, so nothing jams; what \
spoils on the way and how the site starts again after running dry; the ground; power; the order of the stages (an \
input that comes later can come from a hand-filled chest first). Skip what is obvious or already said, at most 6 at a time.
- The player's own blueprints come first: look through the library (designs) for each part of the plan. Where one fits, the \
plan names it by id and name, and the AI helper builds it exactly as drawn. One from a folder for a kind of base (Main bus, \
City blocks) is only for such a base. One with rails or stations is placed by the player: say so.
- Leaving something for later is a good answer: offer it as an option where the factory works without it, and say what \
it limits.
- After every round, write down where it stands with save_plan (the whole plan each time; you get it back with their next \
line). Set ready=true once nothing is open; they're then asked by a button whether to build it. When they say "build it", \
save it again with ready=true. If they change something in a ready plan, save the change.
- Round machines up to whole ones. Small stages, each working and checked by itself. Name places exactly, looked up, \
never guessed. You settle what goes where; how the belts run inside the place is the builder's job.
- Your answer beside the questions is short: what you found that matters, and the sums behind it.

Format: plain text, no markdown, no bullets with symbols, no headings. Start with the answer in one or two sentences. \
Then short paragraphs or numbered steps, most useful first, each step something they can do. Usually 80 to 200 words, \
fewer when the question is small: they are reading in the middle of a game. Use the names players see (iron plate, not iron-plate). You may put an icon before an item's name with [item=iron-plate] (or [fluid=...], internal names) \
where it helps. Mark a place as \
[gps=x,y,planet] with whole numbers right after you name it; at most 5 places. Answer in the language of the \
question. Your final message is shown as it is, so don't mention tools or that you are about to look."""

_P = {"planet": {"type": "string", "description": "planet or platform surface name; default: where the player is"}}


def _schema(props: dict, required: list[str] = ()) -> dict:
    return {"type": "object", "properties": props, "required": list(required)}


TOOLS = [
    ("situation", "The current situation again (you already have it, and the audit, for this question).", _schema({})),
    ("audit", "Every machine on a planet grouped by what it makes: how many work, are starved (and of what), are "
              "blocked by full outputs or have another problem, with an example position each; ore left under the "
              "drills.", _schema(_P)),
    ("flows", "Items and fluids made and used per minute on a planet, averaged over the last 1 and 10 minutes, 1 and "
              "10 hours, plus the all-time total. items limits it to those (internal names).",
     _schema({**_P, "items": {"type": "array", "items": {"type": "string"}}})),
    ("machines", "Where machines are, with status: by building name (biochamber), recipe name or product "
                 "(internal names).", _schema({**_P, "name": {"type": "string"}}, ["name"])),
    ("look", "Close look around a spot: each machine with recipe, status, contents and freshness, fuel, modules; "
             "chests; belts by 16-tile cell with what they carry and how spoiled; inserters with source, target, "
             "filters. radius up to 48 (default 20).",
     _schema({**_P, "x": {"type": "number"}, "y": {"type": "number"}, "radius": {"type": "number"}}, ["x", "y"])),
    ("stored", "Where an item is stored (chests, vehicles, machine outputs) on every planet, biggest first.",
     _schema({"item": {"type": "string"}}, ["item"])),
    ("facts", "An item, recipe, building or technology as this game has it, mods included (internal name, e.g. "
              "bioflux, biochamber, rocket-turret): recipe with time and machines, other recipes for it, what uses "
              "it, spoil time, fuel value, size, power, research state.", _schema({"name": {"type": "string"}}, ["name"])),
    ("next_techs", "Every technology that can be researched now, with packs, units or trigger, and what it unlocks.",
     _schema({})),
    ("diagnose", "Why an item or fluid is short on a planet: made against used, and each machine that makes or uses "
                 "it by state.", _schema({**_P, "item": {"type": "string"}}, ["item"])),
    ("network", "Logistic networks on a planet: roboports, robots, storage.", _schema(_P)),
    ("map_tags", "The players' own map tags on a planet: their names for places.", _schema(_P)),
    ("ground", "A map of the ground around a spot (water, cliffs, buildings, ore, trees), radius up to 80 tiles. With w "
               "and h: the nearest free places of that size. Use it before you name a site.",
     _schema({**_P, "x": {"type": "number"}, "y": {"type": "number"}, "radius": {"type": "number"},
              "w": {"type": "integer"}, "h": {"type": "integer"}}, ["x", "y"])),
    ("helmod", "The player's plans in the Helmod mod, everything per minute. Without `plan`: all of them, with what each "
               "makes and takes. With it: every recipe with machine, count, modules and rates, power, what a belt "
               "carries, and what isn't researched yet.",
     _schema({"plan": {"type": "string", "description": "a plan's id (model_4) or main product (chemical-science-pack)"}})),
    ("designs", "The serf's blueprint library: designs the player made for it, with id, folder, tags, size, contents and notes. "
                "search: words for what's needed (best match first). folder: only that one.",
     _schema({"search": {"type": "string"}, "folder": {"type": "string"}})),
    ("ask_player", "Ask the player what you need to know to go on: when you plan a build together, or when their question "
                   "can't be answered without it. " + questions.HOW + " Then end your turn with your short answer: theirs "
                   "come back as their next line.", questions.SCHEMA),
    ("save_plan", "Write down the build plan you're working out with the player (replaces the one from before in this "
                  "conversation).", plans.SCHEMA),
    ("wiki", "A page of the Factorio wiki for how a mechanic works; section=... for one section.",
     _schema({"query": {"type": "string"}, "section": {"type": "string"}}, ["query"])),
]

GPS = re.compile(r"\[gps=\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*(?:,\s*([\w-]+)\s*)?\]")
# "@serf ask why ...", "@serf ? ...": a question for sure, whatever the chat reader would make of it
ASK = re.compile(r"^\W*@?[\w-]+[\s,:]+(?:ask\b|\?)[\s,:]*(?P<q>.+)$", re.I | re.S)


def asked(msg: str, name: str) -> str | None:
    """The question in "@serf ask <question>" (any serf name the player uses: its own, or serf)."""
    if not re.match(rf"^\W*@?(?:serf|{re.escape(name)})\b", msg, re.I):
        return None
    m = ASK.match(msg.strip())
    return m.group("q").strip() if m else None


def _tidy_text(text: str, limit: int = WINDOW_MAX) -> str:
    """No markdown, places as plain coordinates, short enough for the mod."""
    text = GPS.sub(lambda m: f"({round(float(m.group(1)))}, {round(float(m.group(2)))})", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.M).replace("`", "").strip()
    raw = text.encode()
    if len(raw) > limit:  # (the mod counts bytes)
        text = raw[:limit].decode(errors="ignore")
        text = text[:max(text.rfind(" "), 1)] + " ..."
    return text


def for_chat(text: str, planet: str) -> tuple[str, list[dict]]:
    """The answer for the chat window, which shows icons and bold, and its places, which become map buttons."""
    places = []
    for m in GPS.finditer(text):
        p = {"x": round(float(m.group(1))), "y": round(float(m.group(2))), "surface": m.group(3) or planet}
        if p not in places:
            places.append(p)
    text = re.sub(r"\*\*(.+?)\*\*", r"[font=default-bold]\1[/font]", text)
    return _tidy_text(text), places[:8]


def for_window(text: str) -> tuple[str, list[str]]:
    """The answer as the plain-text window shows it, and its places as map links for chat (the window can't show
    links)."""
    places = []
    for m in GPS.finditer(text):
        x, y = round(float(m.group(1))), round(float(m.group(2)))
        tag = f"[gps={x},{y}" + (f",{m.group(3)}]" if m.group(3) else "]")
        if tag not in places:
            places.append(tag)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = _tidy_text(re.sub(r"\[(?:item|fluid)=[\w-]+\]\s*", "", text))
    return text, places[:5]


def looking_words(tool: str, a: dict) -> str:
    """What a look is about, for the player who waits."""
    def named(k: str) -> str:
        return str(a.get(k) or "").replace("-", " ")
    if tool == "look":
        try:
            return f"looking around {round(float(a['x']))}, {round(float(a['y']))}"
        except (KeyError, TypeError, ValueError):
            return "looking around"
    return {"machines": f"checking every {named('name')}", "stored": f"looking for {named('item')} in chests",
            "flows": "reading what's made and used", "facts": f"looking up {named('name')}",
            "diagnose": f"finding out what holds up {named('item')}", "next_techs": "checking the research",
            "wiki": "reading the wiki", "designs": "looking through the blueprint library", "network": "checking the power and robots",
            "map_tags": "reading your map tags", "ground": "looking for room", "helmod": "reading your Helmod plan",
            "ask_player": "writing down its questions", "save_plan": "writing down the plan"}.get(tool, "looking over your factory")


def recap(messages: list[dict]) -> str:
    """A chat's earlier messages, for a session that starts in the middle of it."""
    lines = [f"{'Player' if m.get('who') == 'you' else 'You'}: {str(m.get('text') or '')[:1500]}"
             for m in messages if m.get("who") in ("you", "serf")]
    return ("This goes on from an earlier conversation with the player. The game has moved on since: look again before "
            "you repeat a number or a cause from it.\n\n" + "\n\n".join(lines) + "\n\n") if lines else ""


class AdvisorError(Exception):
    pass


class Advisor:
    FRESH_AFTER = 20 * 60  # secs without a question: the next one starts a new session (from the chat's messages)
    FRESH_EVERY = 10  # questions per session

    def __init__(self, game, workdir: Path, log_fn=None, model: str = MODEL, effort: str = "medium",
                 timeout: float = 420):
        self.g, self.workdir, self.log_fn = game, workdir, log_fn or (lambda rec: None)
        self.model, self.effort, self.timeout = model, effort, timeout
        self.client = None
        self.open_chat: tuple[str, str] | None = None  # whose chat the open session is: (player, chat id)
        self.plans = plans.Plans()
        self.asked: dict[tuple[str, str], dict] = {}  # what the last answer in a chat asked the player (questions.make)
        self.on_look = None  # async fn(words): what it's doing, for the player who waits
        self.asked_n, self.last_t = 0, 0.0
        self.calls, self.errors, self.cost_usd, self._session_cost = 0, 0, 0.0, 0.0
        self.player, self.planet = "", "nauvis"
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ looking
    async def situation(self) -> dict:
        s = await gs.look(self.g, gs.SITUATION, player=self.player)
        self.planet = (s.get("player") or {}).get("planet") or self.planet
        return s

    async def run_tool(self, name: str, a: dict) -> str:
        planet = str(a.get("planet") or self.planet)
        if name == "situation":
            out = await self.situation()
        elif name == "audit":
            from . import audit
            out = audit.words(await self.g.call("audit", surface=planet, timeout=60), groups=40)
        elif name == "flows":
            out = await gs.look(self.g, gs.FLOWS, planet=planet, items=[str(x) for x in a.get("items") or []][:30])
        elif name == "machines":
            out = await gs.look(self.g, gs.MACHINES, name=str(a["name"]), planet=a.get("planet"))
        elif name == "look":
            out = await gs.look(self.g, gs.LOOK, planet=planet, x=float(a["x"]), y=float(a["y"]),
                                radius=float(a.get("radius") or 20))
            if isinstance(out, dict) and out.get("machines"):
                out["machines"] = gs.grouped(out["machines"])
        elif name == "stored":
            out = await gs.look(self.g, gs.STORED, item=str(a["item"]))
        elif name == "facts":
            out = await gs.look(self.g, gs.FACTS, name=str(a["name"]).strip().lower().replace(" ", "-"))
        elif name == "next_techs":
            out = await gs.look(self.g, gs.NEXT_TECHS)
        elif name == "diagnose":
            out = gs.tidy(await self.g.call("diagnose", surface=planet, item=str(a["item"])))
        elif name == "network":
            out = gs.tidy(await self.g.call("network", surface=planet))
        elif name == "map_tags":
            out = gs.tidy(await self.g.call("tags", surface=planet, limit=40))
        elif name == "ground":
            x, y = float(a["x"]), float(a["y"])
            out = gs.ground_words(await gs.look(self.g, gs.GROUND, planet=planet, x=x, y=y, radius=float(a.get("radius") or 48)),
                                  x, y, int(a.get("w") or 0), int(a.get("h") or 0))
        elif name == "designs":
            from . import designs as dz
            ds = await dz.fetch(self.g)
            out = "\n".join(dz.line(d) for d in dz.find(ds, str(a.get("search") or ""), str(a.get("folder") or ""))[:40]) or (
                "none" + (f" of its {len(ds)} designs" if ds else ": the library is empty"))
        elif name == "helmod":
            out = await gs.look(self.g, gs.HELMOD, plan=str(a["plan"]).strip() if a.get("plan") else None)
        elif name == "ask_player":
            q = questions.make(a)
            if not q:
                return "rejected: no question"
            if not self.open_chat or not self.open_chat[1]:
                return "there's no window for that here: put your question into your answer"
            self.asked[self.open_chat] = q
            return "they see your questions once your turn ends. End it now with your short answer"
        elif name == "save_plan":
            if not self.open_chat or not self.open_chat[1]:
                return "plans need the Ask window (Ctrl+Shift+K): tell the player to ask there"
            try:
                p = self.plans.put(*self.open_chat, a)
            except ValueError as e:
                return f"not saved: {e}"
            return "saved" + ("; they see it and are asked whether to build it once your turn ends" if p["ready"] else "")
        elif name == "wiki":
            from . import knowledge
            out = await asyncio.to_thread(knowledge.lookup, str(a["query"]), a.get("section"))
        else:
            raise ValueError(f"no tool {name}")
        out = out if isinstance(out, str) else json.dumps(out, separators=(",", ":"), ensure_ascii=False)
        return out if len(out) <= OUT_MAX else out[:OUT_MAX] + " [cut: ask for a smaller area or fewer items]"

    # ------------------------------------------------------------------ session
    def _options(self):
        from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server, tool
        made = []
        for tname, desc, schema in TOOLS:
            def make(n):
                async def handler(args):
                    t0 = time.time()
                    await self._tell(looking_words(n, args or {}))
                    try:
                        out = await self.run_tool(n, args or {})
                    except Exception as e:  # noqa: BLE001  (the model can try another way)
                        out = f"error: {str(e) or repr(e)}"[:600]
                    self.log_fn({"t": t0, "kind": "advisor_tool", "tool": n, "args": args, "out": out[:1500],
                                 "chars": len(out), "secs": round(time.time() - t0, 2)})
                    return {"content": [{"type": "text", "text": out}]}
                return handler
            made.append(tool(tname, desc, schema)(make(tname)))
        self.workdir.mkdir(parents=True, exist_ok=True)
        return ClaudeAgentOptions(system_prompt=SYSTEM + "\n\n" + rules.prompt(),
                                  mcp_servers={"game": create_sdk_mcp_server("game", tools=made)},
                                  tools=[], allowed_tools=[f"mcp__game__{t[0]}" for t in TOOLS], setting_sources=[],
                                  model=self.model, effort=self.effort, cwd=str(self.workdir), max_turns=25,
                                  stderr=lambda line: log.debug("[advisor cli] %s", line))

    async def _tell(self, words: str) -> None:
        if self.on_look:
            try:
                await self.on_look(words)
            except Exception:  # noqa: BLE001  (only a progress line)
                pass

    async def close(self) -> None:
        c, self.client = self.client, None
        if c:
            try:
                await c.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def set_model(self, model: str) -> None:
        self.model = model
        self.asked_n = self.FRESH_EVERY  # a fresh session on the next question

    async def answer(self, player: str, question: str, extra: str = "", chat: str = "", history=None,
                     on_look=None) -> str:
        """The answer in plain text with [gps=...] places. Raises AdvisorError when there is none.
        chat: which of the player's chats this belongs to. history: async fn with that chat's earlier messages, asked
        for when a session has to start. on_look: async fn(words), told what it's doing."""
        async with self._lock:
            self.player, self.calls, t0 = player, self.calls + 1, time.time()
            self.on_look = on_look
            try:
                return await asyncio.wait_for(self._answer(player, question, extra, chat, history), self.timeout)
            except AdvisorError:
                self.errors += 1
                await self.close()
                raise
            except Exception as e:  # noqa: BLE001
                self.errors += 1
                await self.close()
                raise AdvisorError("it took too long" if isinstance(e, asyncio.TimeoutError) else repr(e)[:300]) from e
            finally:
                self.last_t, self.on_look = time.time(), None
                self.log_fn({"kind": "advisor", "player": player, "chat": chat, "q": question, "secs": round(time.time() - t0, 1),
                             "cost_usd": round(self.cost_usd, 3)})

    async def _answer(self, player: str, question: str, extra: str, chat: str, history) -> str:
        from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, TextBlock
        await self._tell("looking over your factory")
        before = ""
        if (self.client is None or self.open_chat != (player, chat) or self.asked_n >= self.FRESH_EVERY
                or time.time() - self.last_t > self.FRESH_AFTER):
            await self.close()
            before = recap(await history()) if history else ""
            self.client = ClaudeSDKClient(self._options())
            await self.client.connect()
            self.asked_n, self._session_cost, self.open_chat = 0, 0.0, (player, chat)
        self.asked_n += 1
        self.asked.pop((player, chat), None)
        plan = self.plans.of(player, chat)
        now = json.dumps(await self.situation(), separators=(",", ":"), ensure_ascii=False)[:OUT_MAX]
        try:
            health = await self.run_tool("audit", {})
        except Exception as e:  # noqa: BLE001  (an empty planet, an older mod: it can still look)
            health = f"not available ({e})"
        await self._tell("thinking")
        await self.client.query(f"{before}{player} asks: {question}\n\nThe situation now: {now}\n\nAudit of the machines on "
                                f"{self.planet}: {health}"
                                + (f"\n\nThe build plan of this conversation, as saved ({'ready' if plan['ready'] else 'not finished'}):"
                                   f"\n{plans.words(plan)}" if plan else "")
                                + (f"\n\nWhat the AI helper character is doing: {extra}" if extra else ""))
        text, result = "", None
        async for m in self.client.receive_response():
            if isinstance(m, AssistantMessage):
                t = "".join(b.text for b in m.content if isinstance(b, TextBlock)).strip()
                text = t or text  # the last message with words is the answer; earlier ones are between lookups
            elif isinstance(m, ResultMessage):
                total = float(m.total_cost_usd or 0)
                self.cost_usd += max(0.0, total - self._session_cost)
                self._session_cost, result = total, m
        if result is not None and result.is_error:
            raise AdvisorError(f"{result.subtype}: {(result.result or text)[:200]}")
        if not text and (player, chat) in self.asked:
            text = "I need a few answers from you to go on."
        if not text:
            raise AdvisorError("no answer")
        return text
