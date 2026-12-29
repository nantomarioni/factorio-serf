-- Off-game smoke test of the serf mod's GUI (scripts/panel.lua: the left panel strip and the Serf tasks window).
-- GUI code can't run on the headless test servers (no players), so this runs it in plain Lua against stand-in GUI
-- elements that enforce the rules most likely to break in game: known element types, style properties that only
-- some elements have, drag targets, progressbar values. Any error, or a "window error" the panel prints, fails.
--
--     lua5.4 tests/gui_smoke.lua        (from the repo root)
package.path = "mod/factorio-serf/?.lua;" .. package.path

local FAILS = 0
local function check(name, cond, info)
  print((cond and "ok   " or "FAIL ") .. name .. ((not cond and info) and ("  (" .. tostring(info) .. ")") or ""))
  if not cond then FAILS = FAILS + 1 end
end

-- stand-in GUI elements -------------------------------------------------------------------------------------------
local TYPES = { frame = true, flow = true, label = true, button = true, ["sprite-button"] = true, line = true,
  ["scroll-pane"] = true, progressbar = true, ["empty-widget"] = true, textfield = true, table = true,
  checkbox = true, ["drop-down"] = true, ["text-box"] = true, radiobutton = true, camera = true }
local STYLE_ONLY = {  -- style property -> element types that have it (Factorio errors on the others)
  horizontal_spacing = { flow = true, table = true }, vertical_spacing = { flow = true, table = true },
  single_line = { label = true },
}
local DRAG_FROM = { flow = true, label = true, frame = true, ["empty-widget"] = true }

local function new_style(kind)
  return setmetatable({}, { __newindex = function(t, k, v)
    local only = STYLE_ONLY[k]
    if only and not only[kind] then error("style." .. k .. " doesn't exist on a " .. kind, 2) end
    rawset(t, k, v)
  end })
end

local Element = {}
local function new_element(spec, parent, root)
  if not TYPES[spec.type] then error("unknown element type " .. tostring(spec.type), 3) end
  if spec.type == "progressbar" and spec.value and (spec.value < 0 or spec.value > 1) then
    error("progressbar value out of range: " .. spec.value, 3)
  end
  if spec.type == "radiobutton" and type(spec.state) ~= "boolean" then error("a radiobutton needs a state", 3) end
  local e = { state = spec.state, position = spec.position, surface_index = spec.surface_index, zoom = spec.zoom, type = spec.type, name = spec.name, caption = spec.caption, value = spec.value, tooltip = spec.tooltip,
    text = spec.text, tags = spec.tags or {},
    valid = true, children = {}, parent = parent, root = root, _named = {} }
  e.style = new_style(spec.type)
  return setmetatable(e, Element)
end
Element.__index = function(e, k)
  if not rawget(e, "valid") then error("LuaGuiElement API call when LuaGuiElement was invalid.", 2) end
  -- methods are called with a dot in Factorio (e.add{...}, e.destroy()); a colon works too
  if Element[k] then return function(a, b) if a == e then return Element[k](e, b) end return Element[k](e, a) end end
  local named = rawget(e, "_named")
  if named and named[k] then return named[k] end
  return nil
end
Element.__newindex = function(e, k, v)
  if k == "drag_target" then
    if not DRAG_FROM[e.type] then error("drag_target can't be set on a " .. e.type, 2) end
    if not (v and v.parent and v.parent.is_screen) then error("drag_target must be a top-level screen element", 2) end
  elseif k == "auto_center" then
    if not (e.parent and e.parent.is_screen) then error("auto_center only on a screen element", 2) end
  end
  rawset(e, k, v)
end
function Element.add(e, spec)
  if not e.valid then error("add on an invalid element", 2) end
  if spec.name and e._named[spec.name] then error("duplicate child name " .. spec.name, 2) end
  local c = new_element(spec, e, e.root or e)
  table.insert(e.children, c)
  if spec.name then e._named[spec.name] = c end
  return c
end
-- A destroyed element and everything in it: as in Factorio, only .valid can still be read.
local function invalidate(e)
  for _, c in ipairs(e.children) do invalidate(c) end
  for k in pairs(e) do rawset(e, k, nil) end
  rawset(e, "valid", false)
end
function Element.clear(e)
  for _, c in ipairs(e.children) do invalidate(c) end
  e.children, e._named = {}, {}
end
function Element.destroy(e)
  local p = e.parent
  if p then
    for i, c in ipairs(p.children) do if c == e then table.remove(p.children, i) break end end
    if e.name then p._named[e.name] = nil end
  end
  invalidate(e)
end
function Element.focus() end
function Element.select_all() end
function Element.scroll_to_bottom(e) assert(e.type == "scroll-pane", "scroll on a " .. e.type) end
local function root(is_screen)
  local r = setmetatable({ type = "flow", valid = true, children = {}, _named = {}, is_screen = is_screen,
    style = new_style("flow") }, Element)
  return r
end

-- the game, as panel.lua uses it ----------------------------------------------------------------------------------
local printed = {}
local player = { index = 1, name = "otterplex", valid = true, connected = true,
  gui = { left = root(false), screen = root(true) }, shortcuts = {} }
function player.print(msg) printed[#printed + 1] = tostring(msg) end
function player.is_shortcut_available(name) return player.shortcuts[name] or false end
function player.set_shortcut_available(name, on) player.shortcuts[name] = on end
player.toggled = {}
function player.is_shortcut_toggled(name) return player.toggled[name] or false end
function player.set_shortcut_toggled(name, on) player.toggled[name] = on end

game = { tick = 0, connected_players = { player }, players = { player } }
function game.get_player(i) return i == 1 and player or nil end
storage = { agents = {} }
rendering = { draw_text = function(t) return { valid = true, text = t.text, color = t.color, destroy = function() end } end }

package.preload["scripts.agents"] = function() return { alive = function(a) return a.char ~= nil end } end
package.preload["scripts.jobs"] = function()
  return { describe = function(job) if not job then return nil end return { op = job.op, walking_to = job.to } end }
end
package.preload["scripts.link"] = function()
  return { online = function() return true end, push = function(_, ev) SENT = ev end, client_for_player = function() return "rcon" end, server_client = function() return "rcon" end, client_of = function() return "rcon" end }
end

local panel = require("scripts.panel")

local function serf(board, extra)
  local a = { name = "serf", color = { r = 0.94, g = 0.55, b = 0.24 }, char = { surface = "vulcanus", valid = true },
    state = "working", state_since = 0, board = board, board_tick = 0, queue = {} }
  for k, v in pairs(extra or {}) do a[k] = v end
  return a
end

local FULL = {
  thinking = false,
  now = { id = 4, text = '"make a clean grid of robot ports as ghosts"', status = "working", secs = 192 },
  plan = { order = 4, goal = "roboports ~48 apart", steps = {
    { text = "fetch 10 roboport", state = "ok" }, { text = "lay out 6 buildings", state = "ok" },
    { text = "power 23,-140", state = "run" }, { text = "build ghosts", state = "todo" } } },
  queue = { { id = 5, text = "dump stone in lava", by = "otterplex", notes = 1 } },
  recent = { { id = 3, text = "boulders", status = "failed" }, { id = 2, text = "rocks", status = "done" } },
}
local BOARDS = {
  { "a full board", FULL },
  { "no board yet", nil },
  { "an empty board", { queue = {}, recent = {} } },
  { "planning, no plan yet", { thinking = true, now = { id = 7, text = '"x"', status = "thinking", secs = 3 }, queue = {}, recent = {} } },
  { "needs the player", { now = { id = 8, text = '"y"', status = "working", secs = 9, needs = "ping where you want it" },
    plan = { order = 8, goal = "", steps = { { text = "a", state = "fail" } } }, queue = {}, recent = {} } },
  { "a plan for another order", { now = { id = 9, text = '"z"', status = "working", secs = 1 },
    plan = { order = 2, goal = "old", steps = { { text = "a", state = "ok" } } }, queue = {}, recent = {} } },
  { "odd states and missing text", { now = { id = 10, status = "working" },
    plan = { order = 10, steps = { { state = "weird" }, {} } }, queue = { {} }, recent = { {} } } },
}

local function run(name, fn)
  printed = {}
  local ok, err = pcall(fn)
  local werr = nil
  for _, p in ipairs(printed) do if p:find("window error") then werr = p end end
  check(name, ok and not werr, err or werr)
end

for _, case in ipairs(BOARDS) do
  storage.agents = { serf = serf(case[2]) }
  game.tick = game.tick + 30
  run("panel strip: " .. case[1], function() panel.refresh() end)
end

storage.agents = { serf = serf(FULL) }
run("panel: a panel from before the Ask button is replaced", function()
  if player.gui.left.factorio_serf_panel then player.gui.left.factorio_serf_panel.destroy() end
  player.gui.left:add { type = "frame", name = "factorio_serf_panel" }  -- the old shape: no buttons row
  panel.refresh()
  assert(player.gui.left.factorio_serf_panel.buttons, "old panel not rebuilt")
end)
storage.agents = { serf = serf(FULL, { away = true }) }
run("panel: an away serf shows nothing", function()
  panel.refresh()
  assert(not player.gui.left.factorio_serf_panel, "panel still shown")
end)

storage.agents = { serf = serf({ thinking = true, now = { id = 7, text = '"x"', status = "thinking", secs = 3 },
  queue = {}, recent = {} }, { state = "thinking", state_since = 0 }) }
run("panel: thinking keeps its seconds at the right edge, apart from the moving dots", function()
  local labels = {}
  local function walk(e) for _, c in ipairs(e.children) do if c.type == "label" then labels[#labels + 1] = c end walk(c) end end
  for _, t in ipairs({ 600, 630, 660 }) do
    game.tick = t
    if player.gui.left.factorio_serf_panel then player.gui.left.factorio_serf_panel.destroy() end
    panel.refresh()
    labels = {}
    walk(player.gui.left.factorio_serf_panel)
    local state, right
    for i, l in ipairs(labels) do
      if tostring(l.caption):find("thinking") then state, right = l, labels[i + 2] end
    end
    assert(state and not tostring(state.caption):find("%ds"), "seconds still in the state text: " .. tostring(state and state.caption))
    assert(right and tostring(right.caption):find(math.floor(t / 60) .. "s", 1, true), "no seconds at the right: "
      .. tostring(right and right.caption))
  end
end)

run("panel: one line, hidden, and back", function()
  storage.agents = { serf = serf(FULL) }
  panel.refresh()
  local function f() return player.gui.left.factorio_serf_panel end
  local function click(what)
    for _, c in ipairs(f().head.children) do
      if c.tags.serf_panel == what then return panel.on_click({ element = c, player_index = 1 }) end
    end
    error("no " .. what)
  end
  assert(player.toggled["factorio-serf-panel"], "its toolbar button isn't lit")
  click("small")
  assert(#f().body.children == 1 and not f().buttons.visible, "small")
  storage.asks = { [1] = { hidden = true, list = { {} } } }
  panel.refresh()
  assert(f().buttons.visible and f().buttons.answer and not f().buttons.ask.visible, "no Answer button when small")
  storage.asks = nil
  click("small")
  assert(#f().body.children > 1 and f().buttons.ask.visible, "back to all of it")
  click("hide")
  assert(not f() and not player.toggled["factorio-serf-panel"], "hide")
  panel.toggle(player)
  assert(f(), "back")
end)

run("note: a wiki answer opens in a window with a close button, and a new one replaces it", function()
  panel.show_note(player, "plastic bars", "1 coal + 20 petroleum gas -> 2 plastic, in a chemical plant")
  panel.show_note(player, "red science", "1 copper plate + 1 gear, 5 s")
  local f = player.gui.screen.factorio_serf_note
  assert(f, "no note window")
  local box, close
  local function walk(e) for _, c in ipairs(e.children) do
    if c.type == "text-box" then box = c end
    if c.name == "factorio_serf_note_close" then close = c end
    walk(c) end end
  walk(f)
  assert(box and box.text:find("copper plate") and box.read_only, "the text box doesn't hold the latest note")
  assert(close, "no close button")
  panel.on_click({ element = close, player_index = player.index })
  assert(not player.gui.screen.factorio_serf_note, "close didn't close it")
end)

run("watching: the map view follows, lets go when moved, the window keeps up with a new character", function()
  local util_was = package.loaded["scripts.util"]
  package.loaded["scripts.util"] = { fit = function(_, s) return s[1], s[2] end, size_buttons = function() end }
  defines = defines or { direction = {}, entity_status = {} }
  defines.controllers = { remote = 7, character = 1 }
  local function body(x) return { valid = true, position = { x = x, y = 0 }, surface = { index = 1 } } end
  local charted = 0
  local p = setmetatable({ index = 1, name = "otterplex", controller_type = 1, zoom = 1, force = { chart = function() charted = charted + 1 end },
    exit_remote_view = function() rawset(player, "left_view", true) end }, { __index = player })
  local real = game.get_player
  game.get_player = function() return p end
  storage.agents = { serf = serf(FULL) }
  local a = storage.agents.serf
  a.char = body(1)
  package.loaded["scripts.agents"].alive = function(x) return x.char ~= nil and x.char.valid end
  local view = require("scripts.view")
  view.toggle_follow(p)
  p.controller_type = 7
  assert(p.centered_on == a.char and storage.views[1].follow == "serf", "doesn't follow")
  a.char = body(2)
  game.tick = 600
  view.update(p, storage.views[1])
  assert(p.centered_on == a.char and charted == 1, "lost it on another planet, or no chart")
  p.centered_on = nil
  view.update(p, storage.views[1])
  assert(not storage.views[1].follow, "still follows after the map was moved")
  view.toggle_live(p)
  local f = player.gui.screen.factorio_serf_view
  assert(f and f.camera.position.x == 2, "no camera on it")
  a.char = nil
  view.update(p, storage.views[1])
  assert(f.status.caption == "not in the world right now", f.status.caption)
  a.char = body(3)
  view.update(p, storage.views[1])
  assert(f.camera.position.x == 3, "the camera stayed on the old one")
  view.on_click({ element = f.foot.closer, player_index = 1 })
  assert(f.camera.zoom == 0.8, "no zoom")
  view.toggle_live(p)
  assert(not player.gui.screen.factorio_serf_view and not storage.views[1].live, "the window stayed")
  game.get_player = real
  storage.agents = { serf = serf(FULL) }
  package.loaded["scripts.util"] = util_was
end)

run("blueprint library: folders, tags, names, versions, search", function()
  local util_was = package.loaded["scripts.util"]
  package.loaded["scripts.util"] = { fit = function(_, s) return s[1], s[2] end }
  package.loaded["scripts.sandbox"] = { info = function(s)
    if s == "bad" then error("that isn't a blueprint the game can read", 0) end
    return { label = "4 to 4", note = "#Bus #balancer Use when lanes are uneven", n = #s, by_name = { pipe = #s }, w = 1, h = 1, tiles = 0 }
  end }
  package.loaded["scripts.benchview"] = {}
  local library = require("scripts.library")
  local a = library.add("one", nil, "Main bus/Balancers/ 4 lanes", "otterplex")
  local b = library.add("two", nil, "Main bus / Balancers / 4 lanes", "otterplex")
  local c = library.add("three", "Alone", nil, "otterplex")
  assert(a.folder == "Main bus / Balancers / 4 lanes" and b.name == "4 to 4 (2)" and c.folder == "Generic", b.name)
  assert(table.concat(a.tags, " ") == "bus balancer" and a.notes == "Use when lanes are uneven", a.notes)
  assert(#library.find("Main bus", "") == 2 and #library.find("All", "#balancer alone") == 1 and #library.find("Deleted", "") == 0)
  assert(table.concat(storage.library.folders, "|"):find("Main bus / Balancers|", 1, true), "the folder between is missing")
  assert(not pcall(library.add, "bad", "x", nil, "otterplex") and #library.find("All", "") == 3, "a broken one went in")
  package.loaded["scripts.util"], package.loaded["scripts.library"] = util_was, nil
end)

run("test window: what a test found, in lines", function()
  local bench_was = package.loaded["scripts.benchview"]
  package.loaded["scripts.benchview"], package.loaded["scripts.bench"] = nil, {}
  local protos = prototypes
  prototypes = { item = {}, fluid = {}, recipe = {}, entity = {} }
  local lines = require("scripts.benchview").lines
  assert(#lines({}) == 1, "nothing has run yet")
  local t = table.concat(lines({ seconds = 60, running = true, steady = true, gives = { { name = "gear", per_min = 90, most = 180 } },
    brings = {}, machines = { { name = "gear", count = 2, percent = { working = 40, item_ingredient_shortage = 60 }, waits_for = "plate" } },
    dead = { { what = "inserter without power", count = 1, x = 1, y = 2 } }, notes = {} }), "\n")
  assert(t:find("90/min of 180 possible", 1, true) and t:find("40% working, 60% item ingredient shortage", 1, true), t)
  assert(t:find("1 inserter without power", 1, true), t)
  prototypes = protos
  package.loaded["scripts.benchview"], package.loaded["scripts.bench"] = bench_was, nil
end)

run("question box: opens, keeps what's typed, answers, and goes", function()
  package.loaded["scripts.util"] = { find_player = function() return player end, xy = function(p) return { p.x, p.y } end,
    fit = function(_, s) return s[1], s[2] end }
  package.preload["scripts.pick"] = function() return { target = function() end } end
  player.play_sound = function() end
  local ask = require("scripts.ask")
  local q = { id = "q1", player = "otterplex", title = "#4 farms", text = "Which one?", choices = { "left", "right" },
    places = { { x = 1, y = 2 } } }
  ask.api_questions({ agent = "serf", questions = { q } }, {})
  local f = player.gui.screen.factorio_serf_ask
  assert(f, "no box")
  f.input.field.text = "half a though"
  ask.api_questions({ agent = "serf", questions = { q } }, {})
  assert(player.gui.screen.factorio_serf_ask == f and f.input.field.text == "half a though", "drawn again while typing")
  ask.on_confirmed({ element = f.input.field, player_index = 1 })
  assert(SENT and SENT.type == "answer" and SENT.id == "q1" and SENT.text == "half a though", "no answer sent")
  assert(not player.gui.screen.factorio_serf_ask, "the box stayed")
end)

run("question box: several at once, one button for all the answers", function()
  package.loaded["scripts.util"] = { find_player = function() return player end, fit = function(_, s) return s[1], s[2] end }
  local ask = require("scripts.ask")
  local q = { id = "m1", player = "otterplex", title = "", intro = "Two things:", text = "flat", parts = {
    { short = "Copper", text = "Too little.", options = { { label = "Expand", note = "a new mine", recommended = true }, { label = "Accept the cap" } } },
    { short = "Water", text = "From where?", options = { { label = "West lake" } }, places = { { x = 1, y = 2 } } } } }
  ask.api_questions({ agent = "serf", questions = { q } }, {})
  local function f() return player.gui.screen.factorio_serf_ask end
  local function click(el) ask.on_click({ element = el, player_index = 1 }) end
  assert(f() and f().parts.part1.option1.radio.state and not f().parts.part1.option2.radio.state, "the recommended one isn't picked")
  SENT = nil
  click(f().foot.send)
  assert(not SENT and f().foot.missing.caption:find("Question 2"), "sent without an answer to the second")
  click(f().parts.part1.option2.radio)
  assert(f().parts.part1.option2.radio.state and not f().parts.part1.option1.radio.state, "two picked at once")
  f().parts.part2.other.field.text = "the river"
  ask.on_text({ element = f().parts.part2.other.field, player_index = 1 })
  assert(f().parts.part2.other.radio.state, "typing doesn't pick Other")
  ask.on_click({ element = { valid = true, tags = { serf_ask = "hide" } }, player_index = 1 })
  assert(not f(), "Later doesn't put it away")
  ask.api_questions({ agent = "serf", questions = { q } }, {})
  ask.show(player, "m1")
  assert(f().parts.part2.other.field.text == "the river" and f().parts.part1.option2.radio.state, "the answers so far are gone")
  click(f().foot.send)
  assert(SENT and SENT.text == "1. Copper: Accept the cap\n2. Water: the river", SENT and SENT.text)
  assert(not f(), "the box stayed")
end)

run("tasks window: new task, steps in place, unfold, question, talk", function()
  package.loaded["scripts.util"], package.preload["scripts.util"] = nil, nil
  defines = defines or { direction = {}, entity_status = {} }
  local tasks = require("scripts.tasks")
  player.position, player.surface = { x = 1, y = 2 }, { name = "gleba" }
  storage.agents = { serf = serf(FULL) }
  local function walk(e, out) out = out or {} for _, c in ipairs(e.children) do out[#out + 1] = c walk(c, out) end return out end
  local function win() return player.gui.screen.factorio_serf_tasks end
  local function find(what, caption)
    for _, c in ipairs(walk(win())) do
      if c.tags.serf_task == what and (not caption or tostring(c.caption):find(caption, 1, true)) then return c end
    end
  end
  local function click(what, caption) tasks.on_click({ element = assert(find(what, caption), "no " .. what), player_index = 1 }) end
  local function shows(s) for _, c in ipairs(walk(win())) do if tostring(c.caption):find(s, 1, true) then return c end end end
  tasks.toggle(player)
  assert(win(), "no window")
  win().body.main.input.field.text = "clean the farms"
  click("send")
  assert(SENT.type == "task" and SENT.act == "new" and SENT.text == "clean the farms" and SENT.agent == "serf", "no new task sent")
  assert(shows("clean the farms"), "a sent task isn't listed")
  local head = { label = "#4", title = "clean the farms", by = "otterplex", status = "working", created = 0, surface = "gleba",
    checked = "", note = "", quiet = true, question = false, ended = false, ref = SENT.ref }
  local r = tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 0, rev = 1, head = head,
    msgs = { n = 1, set = { { i = 1, v = { n = 1, who = "otterplex", text = "clean the farms" } } } },
    subs = { n = 2, set = { { i = 1, v = { title = "Remove towers", state = "run" } }, { i = 2, v = { title = "Plant", state = "todo" } } } },
    steps = { n = 2, set = { { i = 1, v = { sub = 1, text = "pick up a tower", state = "run", x = 3, y = 4 } },
      { i = 2, v = { sub = 2, text = "place", state = "todo" } } } } } } })
  assert(#r.resend == 0, "resend")
  assert(shows("#4  clean the farms"), "the new task isn't the one shown")
  local row = assert(find("fold", "Remove towers"), "no subtask")
  tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 1, rev = 2,
    subs = { n = 2, set = { { i = 1, v = { title = "Remove towers", state = "ok" } } } },
    steps = { n = 2, set = { { i = 1, v = { sub = 1, text = "pick up a tower", state = "ok", x = 3, y = 4, msg = "mined 1" } } } } } } })
  assert(row.valid and row.caption:find("done", 1, true), "the row was drawn again, or didn't change")
  click("fold", "Remove towers")
  assert(shows("pick up a tower") and shows("mined 1"), "unfolding shows no steps")
  assert(tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 7, rev = 8 } } }).resend[1] == "4", "no resend")
  local ask = require("scripts.ask")
  ask.api_questions({ agent = "serf", questions = { { id = "q9", task = "4", player = "otterplex", text = "Which?", choices = { "all", "one" } } } }, {})
  assert(not player.gui.screen.factorio_serf_ask, "the box opened over the window that shows it")
  tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 2, rev = 3, head = { status = "waiting", question = "q9" } } } })
  assert(shows("all"), "no choices in the window")
  win().body.main.input.field.text = "both"
  click("send")
  assert(SENT.type == "answer" and SENT.text == "both", "the answer didn't go out as one")
  tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 3, rev = 4, head = { status = "working", question = false } } } })
  win().body.main.input.field.text = "and the belts"
  click("send")
  assert(SENT.act == "say" and SENT.id == "4", "a line under a task")
  click("stop")
  assert(SENT.act == "stop", "stop")
  click("rename")
  local name = win().body.main.head.rename
  assert(name.visible and name.text == "clean the farms", "no field for the title")
  name.text = "Farm cleanup"
  tasks.on_confirmed({ element = name, player_index = 1 })
  assert(SENT.act == "rename" and SENT.text == "Farm cleanup" and shows("#4  Farm cleanup") and not win().body.main.head.rename.visible, "rename")
  win().body.main.input.field.text = "half a line"
  local was = win().body.main.subs.style.width
  player.display_resolution, player.display_scale = { width = 2560, height = 1440 }, 1
  click("size", "+")
  assert(win().body.main.subs.style.width > was and win().body.main.input.field.text == "half a line", "bigger, keeping the text")
  for _ = 1, 3 do click("size", "+") end
  assert(not find("size", "+").enabled, "+ goes on past the biggest")
  player.display_resolution = { width = 1280, height = 720 }
  tasks.toggle(player) tasks.toggle(player)
  assert(win().body.main.subs.style.width <= 970, "wider than the screen")
  local talk = win().body.main.talk.style.height
  click("split")
  assert(win().body.main.talk.style.height > talk, "more talk")
  win().body.main.input.field.text = ""
  click("close")
  assert(not win(), "close")
  tasks.api_tasks({ agent = "serf", ids = { "4" }, changes = { { id = "4", base = 4, rev = 5, head = { status = "done", checked = "works", ended = 9 } } } })
  assert(printed[#printed]:find("done", 1, true), "its end wasn't told in chat")
  tasks.toggle(player)
  assert(shows("checked in the game"), "how much done is worth")
  win().body.main.head.destroy()
  tasks.refresh()
  assert(win().body.main.head, "a window from an older version stays, with dead buttons")
  click("new")
  win().body.main.input.field.text = "first"
  click("send")
  win().body.main.input.field.text = "second"
  tasks.api_tasks({ agent = "serf", ids = { "5", "4" }, changes = { { id = "5", base = 0, rev = 1, head = { label = "#5",
    title = "first", status = "queued", created = 0, ref = SENT.ref } } } })
  click("send")
  assert(SENT.act == "new" and SENT.text == "second", "the next task went out under the one that just arrived")
end)

print(FAILS == 0 and "\nALL OK" or ("\n" .. FAILS .. " FAILED"))
os.exit(FAILS == 0 and 0 or 1)
