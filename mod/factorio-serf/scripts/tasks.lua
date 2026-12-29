-- The Tasks window: a player gives their serf work, talks with it about each task, and sees its subtasks, every step
-- it took and what came of it (Ctrl+Shift+J, the panel's Tasks button or /serf tasks). The app owns the tasks
-- (jev/tasks.py) and sends what changed (API.tasks); a copy lives here, in the save, to draw from. What the player does
-- goes back as "task" events.
-- The lists update in place: a pane drawn again under the mouse loses the click and the place scrolled to.
local link = require("scripts.link")
local panel = require("scripts.panel")
local pick = require("scripts.pick")
local ask = require("scripts.ask")
local util = require("scripts.util")

local tasks = {}
local NAME = "factorio_serf_tasks"  -- (ask.lua knows it too)
local MAX_TEXT = 6000
local WAIT_NEW = 60 * 60  -- how long a task just sent stays on the list before the app has taken it

local C = { dim = "0.65,0.65,0.65", you = "1,0.8,0.45", good = "0.5,0.95,0.5", now = "1,0.85,0.3", bad = "1,0.45,0.4",
  think = "0.55,0.75,1", white = "1,1,1" }
local function color(c, s) return "[color=" .. C[c] .. "]" .. s .. "[/color]" end
local function bold(s) return "[font=default-bold]" .. s .. "[/font]" end

-- status -> word, color, still going on
local STATUS = {
  queued = { "queued", "dim", true }, planning = { "planning", "think", true }, working = { "working", "now", true },
  waiting = { "needs you", "you", true }, done = { "done", "good" }, failed = { "couldn't finish", "bad" },
  stopped = { "stopped", "dim" },
}
local MARK = { ok = { "done", "good" }, run = { "now", "now" }, fail = { "failed", "bad" }, todo = { "to do", "dim" },
  old = { "replanned", "dim" } }
local function mark(state)
  local m = MARK[state] or MARK.todo
  return color(m[2], "[" .. m[1] .. "]")
end

local function one_line(s) return (s:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")) end

local function clock(ticks)
  local s = math.max(0, math.floor(ticks / 60))
  if s < 60 then return s .. "s" end
  if s < 3600 then return math.floor(s / 60) .. "m " .. s % 60 .. "s" end
  return math.floor(s / 3600) .. "h " .. math.floor(s % 3600 / 60) .. "m"
end

---------------------------------------------------------------------- what's kept
local function ui_of(p)
  storage.task_ui = storage.task_ui or {}
  -- current: "agent/id" shown, nil = a new task; open: subtasks unfolded; new: tasks sent and not taken yet
  storage.task_ui[p.index] = storage.task_ui[p.index] or { open = {}, new = {}, seen = {} }
  return storage.task_ui[p.index]
end

local function book_of(agent)
  storage.tasks = storage.tasks or {}
  storage.tasks[agent] = storage.tasks[agent] or { ids = {}, by = {} }  -- ids: as the app lists them, newest first
  return storage.tasks[agent]
end

local function task_of(key)
  local agent, id = (key or ""):match("^(.-)/(.+)$")
  local b = agent and storage.tasks and storage.tasks[agent]
  return b and b.by[id], agent
end

-- The serf a player's new task goes to: one their own app or the server's drives.
local function commands(p, agent)
  local a = storage.agents[agent]
  local client = a and link.client_of(a)
  return client and (client == link.client_for_player(p.index) or client == link.server_client()) and client or nil
end

local function serf_for(p)
  local names = {}
  for name, a in pairs(storage.agents) do
    if commands(p, name) then names[#names + 1] = (a.owner == p.name and "0" or "1") .. name end
  end
  table.sort(names)
  return names[1] and names[1]:sub(2)
end

---------------------------------------------------------------------- the window
local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f.body and f.body.main.head and f or nil  -- (not the one older versions drew)
end

-- The window's size, which the player sets with - and +: its width, and the height its two panes share.
local SIZES = { { 480, 320 }, { 560, 400 }, { 700, 520 }, { 860, 680 }, { 1040, 840 } }
local SPLIT = { even = { 0.57, "talk", "More talk" }, talk = { 0.25, "steps", "More steps" }, steps = { 0.8, "even", "Even" } }
local function size_of(p, ui)
  local w, h = util.fit(p, SIZES[ui.size or 2], 310, 230)
  return w, h, SPLIT[ui.split or "even"]
end

local function act(what, extra)
  local t = { serf_task = what }
  for k, v in pairs(extra or {}) do t[k] = v end
  return t
end

-- Bring a pane in line with rows = { { key, type, caption, tooltip, tags, ... } }: captions change in place, new rows go
-- at the end, and only another order of rows draws it again. True when it has rows it didn't have.
local function build(pane, r, width)
  if r.type == "places" then
    local t = pane.add { type = "table", column_count = 4 }
    for _, pl in ipairs(r.places) do
      t.add { type = "button", caption = (pl.label and pl.label ~= "" and pl.label .. "  " or "") .. pl.x .. ", " .. pl.y,
        tooltip = "Show it on the map (" .. tostring(pl.surface) .. ")",
        tags = act("map", { x = pl.x, y = pl.y, surface = pl.surface }) }
    end
  elseif r.type == "button" then
    local b = pane.add { type = "button", style = r.style, caption = r.caption, tooltip = r.tooltip, tags = r.tags }
    if r.enabled == false then b.enabled = false end
    b.style.horizontally_stretchable = true
    b.style.maximal_width = width
    if r.indent then b.style.left_margin = r.indent end
  else
    local l = pane.add { type = "label", caption = r.caption, tooltip = r.tooltip }
    l.style.single_line = false
    l.style.maximal_width = width - (r.indent or 0)
    if r.indent then l.style.left_margin = r.indent end
    if r.top then l.style.top_margin = r.top end
  end
end

local function sync(pane, ui, what, rows, width)
  ui.drawn = ui.drawn or {}
  local had = ui.drawn[what] or {}
  local els = pane.children
  local same = #had == #els and #had <= #rows
  for i = 1, same and #had or 0 do if had[i] ~= rows[i].key then same = false break end end
  if not same then
    pane.clear()
    els = {}
  end
  local keys = {}
  for i, r in ipairs(rows) do
    keys[i] = r.key
    local el = els[i]
    if not el then
      build(pane, r, width)
    elseif r.type ~= "places" then
      if el.caption ~= r.caption then el.caption = r.caption end
      if r.type == "button" and el.enabled ~= (r.enabled ~= false) then el.enabled = r.enabled ~= false end
    end
  end
  ui.drawn[what] = keys
  return #rows > #els
end

local function status_words(t)
  local s = STATUS[t.status] or STATUS.queued
  local words = color(s[2], bold(s[1]))
  if t.status == "done" then
    words = words .. "  " .. (t.checked == "works" and color("good", "checked in the game")
      or t.checked == "built" and color("dim", "everything is built; nobody checked that it runs")
      or color("dim", "nobody checked the result"))
  end
  if t.note and t.note ~= "" then words = words .. "  " .. color("dim", t.note) end
  local from = t.started or t.created
  if from and t.status ~= "queued" then
    words = words .. color("dim", "  " .. clock((t.ended or game.tick) - from))
  end
  return words
end

local function list_rows(p, ui)
  local rows, agents = {}, {}
  for name in pairs(storage.tasks or {}) do if storage.agents[name] then agents[#agents + 1] = name end end
  table.sort(agents)
  for i, n in ipairs(ui.new) do
    rows[#rows + 1] = { key = "new" .. n.ref, type = "label", caption = color("dim", "[sending] " .. n.title), tooltip = n.title }
  end
  for _, name in ipairs(agents) do
    local b = storage.tasks[name]
    if #agents > 1 and #b.ids > 0 then rows[#rows + 1] = { key = "@" .. name, type = "label", caption = bold(name) } end
    for _, id in ipairs(b.ids) do
      local t, key = b.by[id], name .. "/" .. id
      if t then
        local s = STATUS[t.status] or STATUS.queued
        rows[#rows + 1] = { key = key, type = "button", style = "list_box_item", tags = act("open", { key = key }),
          caption = color(s[2], (ui.seen[key] or t.rev) < (t.said or 0) and "* " or "") .. color(s[2], "[" .. s[1] .. "]") .. " " .. t.title,
          tooltip = t.title, enabled = key ~= ui.current }
      end
    end
  end
  if #rows == 0 then rows[1] = { key = "none", type = "label", caption = color("dim", "No tasks yet") } end
  return rows
end

-- The subtasks, those unfolded with every step they took.
local function sub_rows(ui, key, t)
  local rows, open = {}, ui.open[key] or {}
  local of = {}
  for i, st in ipairs(t.steps) do
    of[st.sub] = of[st.sub] or {}
    table.insert(of[st.sub], { i, st })
  end
  for i, s in ipairs(t.subs) do
    local steps = of[i] or {}
    local ok = 0
    for _, x in ipairs(steps) do if x[2].state == "ok" then ok = ok + 1 end end
    local count = #steps > 0 and color("dim", "  " .. ok .. " of " .. #steps) or ""
    rows[#rows + 1] = { key = "sub" .. i .. (open[s.title] and "-" or "+"), type = "button", style = "list_box_item",
      caption = (open[s.title] and "- " or "+ ") .. mark(s.state) .. " " .. s.title .. count
        .. (s.checked and color("good", "  checked") or ""),
      tooltip = "Click to see every step", tags = act("fold", { title = s.title }) }
    if open[s.title] then
      if #steps == 0 then
        rows[#rows + 1] = { key = "sub" .. i .. "none", type = "label", indent = 24, caption = color("dim", "No steps yet") }
      end
      for _, x in ipairs(steps) do
        local st = x[2]
        local extra = {}
        if (st.tries or 1) > 1 then extra[#extra + 1] = st.tries .. " tries" end
        if (st.secs or 0) >= 1 then extra[#extra + 1] = math.floor(st.secs) .. "s" end
        local line = mark(st.state) .. " " .. st.text .. (#extra > 0 and color("dim", "  (" .. table.concat(extra, ", ") .. ")") or "")
        if st.x then
          rows[#rows + 1] = { key = "st" .. x[1] .. "b", type = "button", style = "list_box_item", indent = 20, caption = line,
            tooltip = "Show " .. st.x .. ", " .. st.y .. " on the map", tags = act("map", { x = st.x, y = st.y, surface = st.surface or t.surface }) }
        else
          rows[#rows + 1] = { key = "st" .. x[1], type = "label", indent = 24, caption = line }
        end
        if st.msg and st.msg ~= "" then
          rows[#rows + 1] = { key = "st" .. x[1] .. "m", type = "label", indent = 44,
            caption = "[font=default-small]" .. color(st.state == "fail" and "bad" or "dim", st.msg) .. "[/font]" }
        end
      end
    end
  end
  if #rows == 0 then
    rows[1] = { key = "none" .. t.status, type = "label", caption = color("dim", STATUS[t.status] and STATUS[t.status][3]
      and "The serf hasn't planned this yet." or "There were no steps to take.") }
  end
  return rows
end

local function talk_rows(p, t)
  local rows = {}
  for i, m in ipairs(t.msgs) do
    local who = m.who == p.name and "You" or m.who
    local mine = m.who ~= t.agent
    -- (n: the message's own number, so that dropping the oldest draws the pane again)
    rows[#rows + 1] = { key = "m" .. m.n, type = "label", top = 4,
      caption = mine and color("you", bold(who .. ":") .. " " .. m.text) or (bold(who .. ":") .. " " .. m.text) }
    if m.places and #m.places > 0 then rows[#rows + 1] = { key = "p" .. m.n, type = "places", places = m.places } end
  end
  local q = t.question and ask.find(p, t.question)
  if q then
    if #q.places > 0 then rows[#rows + 1] = { key = "qp" .. q.id, type = "places", places = q.places } end
    if #q.parts > 1 then
      rows[#rows + 1] = { key = "qa" .. q.id, type = "button", caption = "Answer its " .. #q.parts .. " questions",
        tooltip = "All of them in one window", tags = { serf_ask = "show", id = q.id } }
    end
    for i, c in ipairs(q.choices) do
      rows[#rows + 1] = { key = "q" .. q.id .. i, type = "button", caption = c, tooltip = c,
        tags = { serf_ask = "choose", id = q.id, i = i } }
    end
  end
  return rows
end

local function draw(p)
  local f = window(p)
  if not f then return end
  local ui = ui_of(p)
  local t = task_of(ui.current)
  if not t then ui.current = nil end
  sync(f.body.side.list, ui, "list", list_rows(p, ui), 230)
  local main = f.body.main
  local WIDTH = size_of(p, ui)
  local head = main.head
  if ui.renaming ~= ui.current then ui.renaming = nil end
  head.title.visible, head.rename.visible, head.save.visible = not ui.renaming, ui.renaming ~= nil, ui.renaming ~= nil
  if t then
    ui.seen[ui.current] = t.rev
    head.title.caption = bold(t.label .. "  " .. t.title)
    head.title.tooltip = t.title
    main.status.caption = status_words(t)
    sync(main.subs, ui, "subs", sub_rows(ui, ui.current, t), WIDTH - 30)
    if sync(main.talk, ui, "talk", talk_rows(p, t), WIDTH - 30) then main.talk.scroll_to_bottom() end
  else
    head.title.caption = bold("New task")
    head.title.tooltip = ""
    main.status.caption = ui.from_chat and color("think", "From your chat: " .. ui.from_chat.title)
      or color("dim", "Write what you want done. The serf plans it, does it and answers here.")
    sync(main.subs, ui, "subs", {
      { key = "h1", type = "label", caption = color("dim", "For example: build 10 more green circuit assemblers next to the ones I have.") },
      { key = "h2", type = "label", caption = color("dim", "Pick on map puts a place into your text. To only ask something, use the Ask window.") },
    }, WIDTH - 30)
    sync(main.talk, ui, "talk", {}, WIDTH - 30)
  end
  local on = t and STATUS[t.status] and STATUS[t.status][3]
  local row = main.buttons
  row.stop.visible = (on and true) or false
  row.first.visible = (t and t.status == "queued") or false
  row.again.visible = (t and not on) or false
  row.rename.visible = (t and not ui.renaming) or false
  row.split.visible = t ~= nil
  main.input.send.caption = t and (t.question and "Answer" or "Send") or "Start"
end

local function open(p)
  local f = window(p)
  if f then return f end
  if p.gui.screen[NAME] then p.gui.screen[NAME].destroy() end
  local ui = ui_of(p)
  ui.drawn, ui.renaming = {}, nil
  local WIDTH, height, split = size_of(p, ui)
  f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  bar.style.horizontal_spacing = 8
  bar.drag_target = f
  bar.add { type = "label", style = "frame_title", caption = "Serf tasks", ignored_by_interaction = true }
  local grip = bar.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  util.size_buttons(bar, ui.size or 2, #SIZES, "serf_task")
  bar.add { type = "sprite-button", style = "frame_action_button", sprite = "utility/close",
    tooltip = "Close (Ctrl+Shift+J)", tags = act("close") }

  local body = f.add { type = "flow", name = "body", direction = "horizontal" }
  body.style.horizontal_spacing = 10
  local side = body.add { type = "flow", name = "side", direction = "vertical" }
  side.style.width = 250
  side.add { type = "button", caption = "New task", tags = act("new") }.style.horizontally_stretchable = true
  local list = side.add { type = "scroll-pane", name = "list", horizontal_scroll_policy = "never" }
  list.style.height = height + 100
  list.style.horizontally_stretchable = true

  local main = body.add { type = "flow", name = "main", direction = "vertical" }
  local head = main.add { type = "flow", name = "head", direction = "horizontal" }
  local title = head.add { type = "label", name = "title", caption = "" }
  title.style.maximal_width = WIDTH
  head.add { type = "textfield", name = "rename", tags = act("title"), visible = false,
    tooltip = "Enter saves it" }.style.width = WIDTH - 90
  head.add { type = "button", name = "save", caption = "Save", tags = act("save"), visible = false }.style.width = 80
  main.add { type = "label", name = "status", caption = "" }.style.maximal_width = WIDTH
  local row = main.add { type = "flow", name = "buttons", direction = "horizontal" }
  row.add { type = "button", name = "stop", caption = "Stop", tags = act("stop"), tooltip = "Stop this task only; what's built stays" }
  row.add { type = "button", name = "first", caption = "Do this next", tags = act("first"),
    tooltip = "To the front of the queue; the task running now is finished first" }
  row.add { type = "button", name = "again", caption = "Try again", tags = act("again"),
    tooltip = "It isn't right yet: the serf looks again and does what's missing" }
  row.add { type = "button", name = "rename", caption = "Rename", tags = act("rename"), tooltip = "Another title for this task" }
  row.add { type = "button", name = "split", caption = split[3], tags = act("split"),
    tooltip = "How the window is shared between the steps and the conversation" }
  local subs = main.add { type = "scroll-pane", name = "subs", horizontal_scroll_policy = "never" }
  subs.style.width = WIDTH
  subs.style.height = math.floor(height * split[1])
  local talk = main.add { type = "scroll-pane", name = "talk", horizontal_scroll_policy = "never" }
  talk.style.width = WIDTH
  talk.style.height = height - math.floor(height * split[1])
  local input = main.add { type = "flow", name = "input", direction = "horizontal" }
  local field = input.add { type = "textfield", name = "field", text = ui.draft or "", tags = act("field"),
    tooltip = "Enter sends it" }
  field.style.width = WIDTH - 200
  input.add { type = "button", caption = "Pick on map", tags = act("pick"),
    tooltip = "Click places in the world or on the map: each one goes into your text. Q when you're done" }.style.width = 95
  input.add { type = "button", name = "send", caption = "Send", tags = act("send") }.style.width = 80
  if ui.location then f.location = ui.location else f.auto_center = true end
  field.focus()
  return f
end

local function close(p)
  local f = window(p)
  if not f then  -- (one an older version drew)
    if p.gui.screen[NAME] then p.gui.screen[NAME].destroy() end
    return
  end
  local ui = ui_of(p)
  ui.draft, ui.location = f.body.main.input.field.text, f.location
  f.destroy()
end

local function show(p)
  open(p)
  draw(p)
end

---------------------------------------------------------------------- the player's side
local function push(p, client, what, data)
  data.type, data.act, data.player, data.tick = "task", what, p.name, game.tick
  local at, s = util.at(p)
  data.position, data.surface = util.xy(at), s.name
  link.push("event", data, client)
end

local function send(p)
  local f = window(p)
  local field = f and f.body.main.input.field
  local text = field and one_line(field.text):sub(1, MAX_TEXT) or ""
  if text == "" then return end
  local ui = ui_of(p)
  local t, agent = task_of(ui.current)
  agent = agent or serf_for(p)
  local client = agent and commands(p, agent)
  if not (client and link.online(client)) then
    p.print("[serf] The serf's app isn't running, or this serf isn't yours. Your text stays here.")
    return
  end
  if t and t.question and ask.find(p, t.question) then
    if not ask.answer(p, t.question, text) then return end
  elseif t then
    push(p, client, "say", { agent = agent, id = t.id, text = text })
  else
    ui.seq = (ui.seq or 0) + 1
    local ref = p.index .. "-" .. game.tick .. "-" .. ui.seq
    ui.new[#ui.new + 1] = { ref = ref, title = text:sub(1, 60), tick = game.tick }
    push(p, client, "new", { agent = agent, ref = ref, text = text, chat = ui.from_chat and ui.from_chat.id })
    ui.from_chat, ui.follow = nil, ref
  end
  field.text = ""
  draw(p)
  field.focus()
end

pick.target("task", function(p, tag)
  local f, ui = window(p), ui_of(p)
  local text = ((f and f.body.main.input.field.text or ui.draft or "") .. " " .. tag):gsub("^ ", "")
  if f then f.body.main.input.field.text = text else ui.draft = text end
end)

-- The new title goes to the app, which owns the tasks; it shows here at once.
local function rename(p)
  local f, ui = window(p), ui_of(p)
  local t, agent = task_of(ui.current)
  local text = f and one_line(f.body.main.head.rename.text):sub(1, 90) or ""
  ui.renaming = nil
  if t and text ~= "" and text ~= t.title then
    local client = commands(p, agent)
    if client and link.online(client) then
      push(p, client, "rename", { agent = agent, id = t.id, text = text })
      t.title = text
    else
      p.print("[serf] The serf's app isn't running, or this serf isn't yours.")
    end
  end
  draw(p)
end

local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if not ok then panel.gui_error(p, err) end
end

function tasks.toggle(p)
  safely(p, function() if window(p) then close(p) else show(p) end end)
end

function tasks.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local t = el.tags
  if not t.serf_task then return end
  local p = game.get_player(e.player_index)
  safely(p, function()
    local ui, what = ui_of(p), t.serf_task
    if what == "toggle" then
      if window(p) then close(p) else show(p) end
    elseif what == "close" then
      close(p)
    elseif what == "size" or what == "split" then
      if what == "size" then ui.size = math.max(1, math.min(#SIZES, (ui.size or 2) + t.by))
      else ui.split = SPLIT[ui.split or "even"][2] end
      close(p)
      show(p)
    elseif what == "rename" and ui.current then
      local task = task_of(ui.current)
      ui.renaming = ui.current
      draw(p)
      local field = window(p).body.main.head.rename
      field.text = task and task.title or ""
      field.focus()
      field.select_all()
    elseif what == "save" then
      rename(p)
    elseif what == "send" then
      send(p)
    elseif what == "map" then
      util.show_place(p, t)
    elseif what == "pick" then
      pick.start(p, "task")
    elseif what == "new" or what == "open" then
      ui.current, ui.from_chat, ui.follow = t.key, nil, nil
      draw(p)
      window(p).body.main.input.field.focus()
    elseif what == "compose" then  -- from an answer in the Ask window
      ui.current, ui.from_chat = nil, { id = t.chat, title = t.title }
      show(p)
      local field = window(p).body.main.input.field
      if not field.text:find("%S") then field.text = "Do what you suggest there" end
      field.focus()
    elseif what == "fold" and ui.current then
      ui.open[ui.current] = ui.open[ui.current] or {}
      ui.open[ui.current][t.title] = not ui.open[ui.current][t.title] or nil
      draw(p)
    elseif ui.current then  -- stop, first, again
      local task, agent = task_of(ui.current)
      local client = task and commands(p, agent)
      if client and link.online(client) then
        push(p, client, what, { agent = agent, id = task.id })
      else
        p.print("[serf] The serf's app isn't running, or this serf isn't yours.")
      end
    end
  end)
end

function tasks.on_confirmed(e)
  local el = e.element
  if not (el and el.valid) then return end
  local fn = el.tags.serf_task == "field" and send or el.tags.serf_task == "title" and rename
  if not fn then return end
  local p = game.get_player(e.player_index)
  safely(p, fn, p)
end

-- Twice a second: the running clock, and tasks the app never took.
function tasks.refresh()
  for index, ui in pairs(storage.task_ui or {}) do
    local p = game.get_player(index)
    -- a window left open over an update of the mod: its buttons no longer fit this code
    if p and p.gui.screen[NAME] and not window(p) then safely(p, show, p) end
    if p and p.connected then
      local lost = false
      for i = #ui.new, 1, -1 do
        if game.tick - ui.new[i].tick > WAIT_NEW then
          p.print("[serf] The serf's app didn't take your task: " .. ui.new[i].title)
          table.remove(ui.new, i)
          lost = true
        end
      end
      local f = window(p)
      if f then
        safely(p, function()
          if lost then draw(p) end
          local t = task_of(ui.current)
          if t then f.body.main.status.caption = status_words(t) end
        end)
      end
    end
  end
end

---------------------------------------------------------------------- the app's side
local function clean_places(list)
  local out = {}
  for _, pl in ipairs(type(list) == "table" and list or {}) do
    local x, y = tonumber(pl.x), tonumber(pl.y)
    if x and y and #out < 8 then out[#out + 1] = { x = x, y = y, surface = tostring(pl.surface or "nauvis"), label = pl.label } end
  end
  return out
end

-- A list as the app sends it: { n = its length, set = { { i = index, v = item }, ... } }.
local function patch(list, d)
  if type(d) ~= "table" then return end
  for _, x in ipairs(d.set or {}) do list[x.i] = x.v end
  for i = #list, (d.n or 0) + 1, -1 do list[i] = nil end
end

-- ids = every task it has, as listed; changes = { { id, base, rev, head = {..}, msgs, subs, steps } }. base is the rev
-- the change starts from (0: the whole task). An older save doesn't have that one: "resend" names those.
function tasks.api_tasks(req)
  local agent = tostring(req.agent or "")
  local b, resend, news = book_of(agent), {}, {}
  if type(req.ids) == "table" then
    local keep = {}
    b.ids = {}
    for _, id in ipairs(req.ids) do b.ids[#b.ids + 1] = tostring(id) keep[tostring(id)] = true end
    for id in pairs(b.by) do if not keep[id] then b.by[id] = nil end end
  end
  for _, c in ipairs(type(req.changes) == "table" and req.changes or {}) do
    local id = tostring(c.id)
    local t = b.by[id]
    if c.base == 0 then
      t = { id = id, agent = agent, msgs = {}, subs = {}, steps = {}, rev = 0 }
      b.by[id] = t
    end
    if not t or t.rev ~= c.base then
      resend[#resend + 1] = id
    else
      local was = t.status
      for k, v in pairs(c.head or {}) do t[k] = v end
      if c.head and c.head.question == false then t.question = nil end
      if c.head and c.head.ended == false then t.ended = nil end
      for _, x in ipairs(c.msgs and c.msgs.set or {}) do
        x.v.places = clean_places(x.v.places)
        if x.v.who == agent and c.base ~= 0 then t.said = c.rev end
      end
      patch(t.msgs, c.msgs)
      patch(t.subs, c.subs)
      patch(t.steps, c.steps)
      t.rev = c.rev
      if t.ref then  -- a task sent from a window: show it there
        for index, ui in pairs(storage.task_ui or {}) do
          for i, n in ipairs(ui.new) do
            if n.ref == t.ref then
              table.remove(ui.new, i)
              -- (not when the player went on to something else, or writes the next one already: that text would go
              -- out under this task)
              local w = window(game.get_player(index))
              local typing = (w and w.body.main.input.field.text or ui.draft or ""):find("%S")
              if ui.follow == n.ref and not typing then ui.current = agent .. "/" .. id end
              break
            end
          end
        end
      end
      if was and was ~= t.status and not (STATUS[t.status] or {})[3] then news[#news + 1] = t end
    end
  end
  for index, ui in pairs(storage.task_ui or {}) do
    local p = game.get_player(index)
    if p then  -- (one who's away too: the window they left open is right when they're back)
      safely(p, draw, p)
      for _, t in ipairs(news) do
        -- one given in the window is only talked about there: say in chat that it ended
        if t.quiet and t.by == p.name and not (window(p) and ui.current == agent .. "/" .. t.id) then
          p.print("[serf] " .. t.label .. " " .. (STATUS[t.status] or STATUS.done)[1] .. ": " .. t.title .. "  (Ctrl+Shift+J)")
        end
      end
    end
  end
  return { resend = resend }
end

function tasks.redraw(p) safely(p, draw, p) end

return tasks
