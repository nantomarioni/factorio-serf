"""The game link: RCON calls to the mod, a poll loop that turns chat and job results into events, and helpers to run
one action and wait for its result."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .rcon import Crew, GameError, Rcon, RconError

log = logging.getLogger("jev.game")

# ops that read one surface and take it as `surface` (most default to nauvis): they get the character's own planet
# (live test on Vulcanus: "what's in storage" listed Nauvis's chests, so a prefetch went after drills Vulcanus didn't
# have)
SURFACE_OPS = {"query", "audit", "alerts", "vitals", "ghosts", "blockers", "diagnose", "copy", "paste", "order",
               "network", "find_space", "zone", "sources", "check", "belt_items", "progress", "calc", "tags"}


BURNERS = """
local s, out = storage.agents[A.agent].char.surface, {}
for i, p in ipairs(A.at) do
  local e = s.find_entities_filtered { type = "boiler", position = p, radius = 0.5 }[1]
  out[i] = not e or e.burner ~= nil
end
return out
"""


GPS = re.compile(r"\[gps=\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\]")  # [gps=x,y]: no planet named


def serf_name(asked: str | None, player: str, taken: set[str]) -> str:
    """The name for a new serf: what the player asked for, else "serf", else "<player>-serf" (then -2, -3...)."""
    if asked:
        return asked
    base = re.sub(r"[^\w-]", "", player) or "player"
    for n in ["serf", f"{base}-serf"] + [f"{base}-serf{i}" for i in range(2, 50)]:
        if n not in taken:
            return n
    return f"{base}-serf{int(time.time()) % 10000}"


def played(g) -> float:
    """Seconds of play so far: a clock that stands still while the game does (nobody connected). For limits on work
    in the game; the wall clock ran a project's 45-minute order out while its player was asleep."""
    f = getattr(g, "played", None)
    return f() if f else time.monotonic()


async def awake(g, stop=None) -> None:
    """Return once someone is connected (at once if they are, or when stop() says so)."""
    while getattr(g, "empty", False) and not (stop and stop()):
        await asyncio.sleep(1)


async def play_sleep(g, secs: float, stop=None) -> None:
    """Sleep `secs` of play."""
    end = played(g) + secs
    while not (stop and stop()):
        left = end - played(g)
        if left <= 0:
            return
        await asyncio.sleep(min(left, 2.0) if not getattr(g, "empty", False) else 1.0)


class Game:
    def __init__(self, crew: Crew, name: str = "serf", poll_secs: float = 0.25, idle_when_empty: bool = False):
        self.crew, self.name, self.poll_secs = crew, name, poll_secs
        # Nobody connected: a server that auto-pauses still runs a tick for each command it gets, so polling 4 times a
        # second kept an empty live world moving at ~4 ticks/s, biters included. With idle_when_empty the app polls
        # every 5 s and its board, todo and watch loops rest until someone joins.
        self.idle_when_empty = idle_when_empty
        self._empty_since: float | None = None
        self._paused = 0.0
        self.players: int | None = None
        self.chat: asyncio.Queue = asyncio.Queue()
        self.events: asyncio.Queue = asyncio.Queue()
        self._waiters: dict[int, asyncio.Future] = {}
        self._results: dict[int, dict] = {}  # results that arrived before anyone waited for them
        self._task: asyncio.Task | None = None
        self.tick = 0
        self.last_poll = 0.0
        self.away = False  # a player sent the character away (/serf leave); /serf join brings it back
        self.surface: str | None = None  # the character's planet, from its last self report or hop
        self._burns: dict = {}  # (surface, x, y) of a boiler the mod called low -> it burns fuel
        # a player's own app (UDP): that player's name and this app's client id ("p<index>"), from the first poll;
        # None over RCON, where the app may serve anyone
        self.you: str | None = None
        self.client: str | None = None

    @property
    def empty(self) -> bool:
        return self._empty_since is not None

    @empty.setter
    def empty(self, on: bool) -> None:
        now = time.monotonic()
        if on and self._empty_since is None:
            self._empty_since = now
        elif not on and self._empty_since is not None:
            self._paused += now - self._empty_since
            self._empty_since = None

    def played(self) -> float:
        now = time.monotonic()
        return now - self._paused - (now - self._empty_since if self._empty_since is not None else 0.0)

    @classmethod
    async def connect(cls, host: str, port: int, password: str, name: str = "serf") -> "Game":
        rcon = Rcon(host, port, password)
        await rcon.connect()
        return cls(Crew(rcon), name)

    async def call(self, op: str, timeout: float = 30, **kw):
        if op in SURFACE_OPS and "surface" not in kw and self.surface:
            kw["surface"] = self.surface
        r = await self.crew.call(op, timeout=timeout, **kw)
        if op == "hop" and isinstance(r, dict) and r.get("surface"):
            self.surface = r["surface"]
        return r

    async def start(self, spawn: bool = True, **spawn_args) -> None:
        """Spawn (or take over) the character. Over RCON pass client="rcon" (the default); over UDP the mod sets
        the client and owner from the packet, so pass nothing."""
        if spawn:
            await self.spawn(**spawn_args)
        d = await self.call("poll")  # start the feed now: no stale chat
        if isinstance(d, dict):
            self.you, self.client = d.get("you"), d.get("client")
            self.tick = d.get("tick", self.tick)
            self.empty = self.idle_when_empty and d.get("players") == 0
        self._task = asyncio.create_task(self._poll_loop())

    async def spawn(self, **spawn_args) -> None:
        args = {"client": "rcon", **spawn_args} if not hasattr(self.crew, "port") else dict(spawn_args)
        d = await self.call("spawn", name=self.name, **args)
        self.away = bool(isinstance(d, dict) and d.get("away"))
        if not self.away:
            try:
                await self.me()  # its planet, for the surface ops
            except Exception:  # noqa: BLE001
                pass

    async def pick_serf(self, wanted: str | None, on_wait=None, not_names=()) -> dict | None:
        """A player's own app: the serf to run. Theirs if they already have one in this world (taken over at once,
        the return is None); else it waits for the player's /serf add and returns that event. The name is the one they
        typed, else `wanted`, else "serf" while it's free, else "<player>-serf" (in multiplayer each player brings
        their own, and the mod refuses a name another player's serf has). Words in `not_names` (model names:
        "/serf add sonnet") aren't taken as a name."""
        agents = (await self.call("list")).get("agents") or []
        mine = [a for a in agents if a.get("client") == self.client]
        if wanted and any(a["name"] == wanted for a in mine) or (not wanted and mine):
            self.name = wanted or mine[0]["name"]
            return None
        if on_wait:
            on_wait()
        while True:
            ev = await self.events.get()
            if ev.get("type") != "add":
                continue
            taken = {a["name"] for a in (await self.call("list")).get("agents") or [] if a.get("client") != self.client}
            asked = ev.get("name") if ev.get("name") not in not_names else None
            self.name = serf_name(asked or wanted, self.you or ev.get("player") or "", taken)
            return ev

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
        try:
            await self.call("cancel", agent=self.name, reason="stopped")
        except Exception:
            pass

    async def _poll_loop(self) -> None:
        while True:
            try:
                d = await self.call("poll", timeout=15)
                self.last_poll = time.time()
                self.tick = d.get("tick", self.tick)
                self.empty = self.idle_when_empty and d.get("players") == 0  # a mod before this field: never empty
                self.players = d.get("players")  # players online (None from a mod before 0.3.5)
                for c in d.get("chat") or []:
                    await self.chat.put(c)
                for ev in d.get("events") or []:
                    await self.events.put(ev)
                for name, rs in (d.get("results") or {}).items():
                    if name != self.name:
                        continue
                    for r in rs:
                        data = r.pop("data", None)
                        if isinstance(data, dict):
                            for k, v in data.items():
                                r.setdefault(k, v)
                        jid = r.get("id")
                        fut = self._waiters.pop(jid, None)
                        if fut and not fut.done():
                            fut.set_result(r)
                        else:
                            self._results[jid] = r
            except asyncio.CancelledError:
                raise
            except (GameError, RconError, asyncio.TimeoutError) as e:
                log.warning("poll failed: %r", e)
                await asyncio.sleep(1)
            await asyncio.sleep(5.0 if self.empty else self.poll_secs)

    # ------------------------------------------------------------------ actions
    async def act(self, actions: list[dict], replace: bool = False) -> list[int]:
        d = await self.call("act", agent=self.name, actions=actions, replace=replace)
        return d.get("job_ids") or []

    async def wait_job(self, jid: int, timeout: float = 300) -> dict:
        if jid in self._results:
            return self._results.pop(jid)
        fut = asyncio.get_running_loop().create_future()
        self._waiters[jid] = fut
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self._waiters.pop(jid, None)
            return {"id": jid, "ok": False, "msg": f"timed out after {timeout:.0f}s", "timeout": True}

    QUEUE_WAIT = 600.0  # longest an action waits in the mod's queue behind other jobs before giving up
    CRAFT_CAP = 18 * 60.0  # a fetch or craft still crafting runs on past its timeout up to this (the mod stops jobs at 20 min)

    async def run(self, action: dict, timeout: float = 300, replace: bool = False,
                  queue_timeout: float | None = None) -> dict:
        """Queue one action and wait for its result: {ok, msg, ...}.

        The character does one job at a time and several tasks (the plan, keepers, restocks) queue into the same
        mod queue, so an action can wait behind another task's long job (p2: a restock insert waited 240 s behind a
        fetch hand-crafting 557 pipes and was reported as "timed out", though it never started). So `timeout` is how
        long the job may RUN; waiting in the queue counts separately, up to queue_timeout (default max(timeout, 10
        min)). Either way only this job is withdrawn, never the job of whoever is running ahead of it."""
        op = action.get("op")
        try:
            ids = await self.act([action], replace=replace)
        except GameError as e:
            return {"ok": False, "msg": str(e), "op": op}
        if not ids:
            return {"ok": False, "msg": "not queued", "op": op}
        jid = ids[0]
        try:
            return await self._wait_run(jid, op, timeout, queue_timeout)
        except asyncio.CancelledError:
            # our caller was stopped (an order cancelled, a task torn down): withdraw the job, or it runs on in the
            # mod with nobody waiting and everything queued behind it times out
            try:
                await asyncio.shield(self.cancel(f"{op}: its caller stopped", job=jid))
            except Exception:  # noqa: BLE001
                pass
            raise

    async def _wait_run(self, jid: int, op, timeout: float, queue_timeout: float | None) -> dict:
        qcap = queue_timeout if queue_timeout is not None else max(timeout, self.QUEUE_WAIT)
        t0 = self.played()
        ran = None  # how long the mod says our job has been running
        ahead: dict = {}
        last_craft = None  # the crafting queue at the last extension
        while True:
            r = await self.wait_job(jid, min(10.0, max(1.0, timeout)))
            if not r.get("timeout"):
                return r
            st = await self._job_state(jid)
            if st is None:  # couldn't ask; fall back to wall-clock time since queueing
                if self.played() - t0 > qcap + timeout:
                    break
                continue
            if st.get("running"):
                ran = st.get("secs", 0)
                craft = st.get("crafting")
                if ran >= timeout and op in ("fetch", "craft") and craft and craft != last_craft \
                        and ran < self.CRAFT_CAP:
                    # still hand-crafting, and getting on with it since the last look: a long craft isn't stuck
                    # (c1: 110 advanced circuits at 6 s each timed out at 300 s, five times in a row)
                    last_craft = craft
                    timeout = ran + 60
                elif ran >= timeout:
                    await self.cancel(f"{op} timed out", job=jid)
                    return {"id": jid, "ok": False, "op": op, "timeout": True,
                            "msg": f"timed out after {timeout:.0f}s"}
            else:
                ahead = st.get("ahead") or ahead
                if self.played() - t0 >= qcap:
                    await self.cancel(f"{op} waited too long in the queue", job=jid)
                    what = ahead.get("what") or ahead.get("op") or "other jobs"
                    behind = f"job {ahead.get('id')} ({what}, running {ahead.get('secs', '?')}s)" if ahead else what
                    return {"id": jid, "ok": False, "op": op, "timeout": True, "queued": True,
                            "msg": f"timed out after {qcap:.0f}s waiting in the queue: never started, the character was "
                                   f"busy with {behind}" + (f" and {st['queued'] - 1} more queued ahead"
                                                            if st.get("queued", 0) > 1 else "")}
        await self.cancel(f"{op} timed out", job=jid)
        return {"id": jid, "ok": False, "op": op, "timeout": True, "msg": f"timed out after {timeout:.0f}s"}

    async def _job_state(self, jid: int) -> dict | None:
        """Our job running ({running, secs}) or not yet ({ahead: the running job, queued: queue length}); None if the
        mod couldn't be asked."""
        try:
            me = await self.call("self", agent=self.name, timeout=15)
        except (GameError, RconError, asyncio.TimeoutError):
            return None
        job = me.get("job") or {}
        if job.get("id") == jid:
            return {"running": True, "secs": job.get("secs", 0), "crafting": me.get("crafting")}
        return {"running": False, "ahead": job, "queued": me.get("queued", 0)}

    async def cancel(self, reason: str = "replanned", job: int | None = None) -> None:
        """Cancel the character's running job and everything queued, or only `job` (by id)."""
        kw = {"job": job} if job is not None else {}
        try:
            await self.call("cancel", agent=self.name, reason=reason, **kw)
        except GameError:
            pass

    async def say(self, text: str) -> None:
        if self.surface and self.surface != "nauvis":
            # a map ping without a planet opens Nauvis (live test on Vulcanus: "the bot pings always show nauvis")
            text = GPS.sub(lambda m: f"[gps={m.group(1)},{m.group(2)},{self.surface}]", text)
        try:
            await self.call("say", agent=self.name, text=text[:500])
        except GameError as e:
            log.warning("say failed: %r", e)

    async def status(self, **kw) -> None:
        try:
            await self.call("status", agent=self.name, **kw)
        except GameError:
            pass

    # ------------------------------------------------------------------ reading
    async def me(self) -> dict:
        d = await self.call("self", agent=self.name)
        if isinstance(d, dict) and d.get("surface"):
            self.surface = d["surface"]
        return d

    async def scan(self, center=None, radius: int = 24, tiles: bool = False) -> dict:
        kw = {"radius": radius, "agent": self.name}
        if tiles:
            kw["tiles"] = True
        if center is not None:
            kw["center"] = list(center)
        sc = await self.call("scan", timeout=30, **kw)
        return await self._only_burning(sc) if isinstance(sc, dict) else sc

    async def _only_burning(self, sc: dict) -> dict:
        """Heat exchangers are boilers to the game, but burn nothing: the mod reports them as low on fuel, and the serf
        walked off with coal for them every minute (27 Dec 2026). Take them out of the low ones."""
        for g in sc.get("grids") or []:
            at = g.get("boilers_low_at") if isinstance(g, dict) else None
            if not at:
                continue
            new = [b for b in at if (self.surface, b[0], b[1]) not in self._burns]
            if new:
                names = {(e["x"], e["y"]): e.get("n") for e in sc.get("ents") or [] if e.get("t") == "boiler"}
                ask = []
                for b in new:
                    n = names.get((b[0], b[1]))
                    if n in ("boiler", "heat-exchanger"):
                        self._burns[(self.surface, b[0], b[1])] = n == "boiler"
                    else:
                        ask.append(b)
                if ask and hasattr(self.crew, "rcon"):  # out of view: ask the game (RCON only)
                    try:
                        from .gamestate import look
                        r = await look(self, BURNERS, agent=self.name, at=ask)
                        for b, burns in zip(ask, r):
                            self._burns[(self.surface, b[0], b[1])] = bool(burns)
                    except Exception as e:  # noqa: BLE001
                        log.warning("couldn't ask which boilers burn fuel: %r", e)
            keep = [b for b in at if self._burns.get((self.surface, b[0], b[1]), True)]
            if len(keep) < len(at):
                g["boilers_low_at"] = keep
                g["boilers_low_fuel"] = max(0, int(g.get("boilers_low_fuel") or 0) - (len(at) - len(keep))) if keep else 0
        return sc

    async def eval(self, code: str):
        return (await self.call("eval", code=code, timeout=60)).get("result")
