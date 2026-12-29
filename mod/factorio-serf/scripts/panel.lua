-- What each agent is doing right now, for every player: a top-left panel (state, task, latest thought) and a
-- short state line over the agent's head. The orchestrator pushes state (API.status); jobs come from the queue.
-- "idle" only shows when the model is out of usage: otherwise an agent is thinking or doing something.
local agents = require("scripts.agents")
local jobs = require("scripts.jobs")
local link = require("scripts.link")

local panel = {}
local NAME = "factorio_serf_panel"
local NOTE = "factorio_serf_note"

local C = {
  thinking = { 0.55, 0.75, 1 }, doing = { 0.5, 0.95, 0.5 }, warn = { 1, 0.65, 0.2 }, bad = { 1, 0.35, 0.3 },
  dim = { 0.7, 0.7, 0.7 }, thought = { 0.85, 0.85, 0.75 },
}

local VERB = {
  move = "walking", mine = "mining", craft = "crafting", place = "building", insert = "loading", take = "fetching",
  set_recipe = "setting a recipe", rotate = "rotating", research = "queuing research", wait = "waiting on a job",
  connect = "laying a line", follow = "following", come = "coming", fuel = "refueling", build_ghosts = "building",
  configure = "configuring", limit = "setting a limit", equip = "suiting up", pickup = "picking up",
}

local function hex(c) return string.format("%.2f,%.2f,%.2f", c[1] or c.r, c[2] or c.g, c[3] or c.b) end
local function color(c, s) return "[color=" .. hex(c) .. "]" .. s .. "[/color]" end

local function doing_words(a)
  local job = a.job and jobs.describe(a.job)
  if not job then return nil end
  local w = VERB[job.op] or job.op:gsub("_", " ")
  if job.walking_to then w = w .. " to " .. math.floor(job.walking_to[1]) .. "," .. math.floor(job.walking_to[2]) end
  local q = #(a.queue or {})
  if q > 0 then w = w .. " (+" .. q .. " queued)" end
  return w
end

-- Returns long text (panel), short text (over the head), color.
local function state_of(a)
  if not agents.alive(a) then return "dead, respawning", "respawning", C.bad end
  if not link.online(link.client_of(a)) or a.state == "offline" then
    return "offline: " .. (a.owner and (a.owner .. "'s serf app") or "the orchestrator") .. " isn't running", "offline", C.dim
  end
  local doing = doing_words(a)
  local secs = math.floor((game.tick - (a.state_since or game.tick)) / 60)
  local st, detail = a.state, a.state_detail or ""
  if st == "limit" then
    return "idle: out of Claude usage" .. (detail ~= "" and (" (" .. detail .. ")") or ""), "out of usage", C.bad
  elseif st == "paused" then
    return "paused: " .. detail, "paused", C.warn
  elseif st == "error" then
    return "retrying: " .. detail, "retrying", C.warn
  elseif st == "thinking" then
    -- the seconds come back apart, for the strip to show at its right edge (live test: "the seconds passed should be
    -- right justified", not pushed about by the dots)
    local dots = string.rep(".", 1 + math.floor(game.tick / 30) % 3)
    local t = "thinking" .. dots
    if doing then return doing .. "  +  " .. t, (doing:gsub(" %(.*", "")), C.doing, secs .. "s" end
    return t, t, C.thinking, secs .. "s"
  end
  if doing then return doing, doing:gsub(" %(.*", ""), C.doing end
  if st == "waiting" and a.board and #(a.board.asks or {}) > 0 then
    return "waiting for your answer", "needs an answer", C.warn
  end
  if st == "waiting" then
    return "waiting for orders" .. (a.owner and (" from " .. a.owner) or ""), "ready for orders", C.dim
  end
  return "deciding what's next", "...", C.thinking
end

function panel.state_words(a)
  local long, _, c = state_of(a)
  return color(c, long)
end

local function update_overhead(a, short, c)
  if not agents.alive(a) then return end
  if not (a.state_tag and a.state_tag.valid) then
    a.state_tag = rendering.draw_text {
      text = short, surface = a.char.surface, target = { entity = a.char, offset = { 0, -3.15 } },
      color = c, scale = 0.85, alignment = "center", vertical_alignment = "middle", use_rich_text = false,
    }
  elseif a.state_tag.text ~= short then
    a.state_tag.text = short
    a.state_tag.color = c
  end
end

-- Only an agent that's here and has its app connected gets a card, a state over its head and the Teach shortcut:
-- with none, the mod shows nothing.
local function shown(a)
  return not a.away and link.online(link.client_of(a)) and a.state ~= "offline"
end

function panel.refresh()
  storage.panel_hidden = storage.panel_hidden or {}
  storage.panel_small = storage.panel_small or {}
  local brand = storage.brand or { title = "Serfs" }
  local names = {}
  for name in pairs(storage.agents) do names[#names + 1] = name end
  table.sort(names)
  local cards = {}
  for _, name in ipairs(names) do
    local a = storage.agents[name]
    if not shown(a) then
      if a.state_tag and a.state_tag.valid then a.state_tag.destroy() end
      a.state_tag = nil
    else
      local _, short, c = state_of(a)
      update_overhead(a, short, c)
      cards[#cards + 1] = a
    end
  end
  for _, p in pairs(game.connected_players) do
    local ok, err = pcall(panel.draw_left, p, cards, brand)
    if not ok then panel.gui_error(p, err) end
  end
end

function panel.draw_left(p, cards, brand)
  do
    local on = #cards > 0
    for _, s in ipairs { "factorio-serf-teach", "factorio-serf-chat", "factorio-serf-tasks", "factorio-serf-panel",
      "factorio-serf-follow", "factorio-serf-live", "factorio-serf-library" } do
      if p.is_shortcut_available(s) ~= on then p.set_shortcut_available(s, on) end
    end
    local up = on and not storage.panel_hidden[p.index]
    if p.is_shortcut_toggled("factorio-serf-panel") ~= up then p.set_shortcut_toggled("factorio-serf-panel", up) end
    local f = p.gui.left[NAME]
    if #cards == 0 or storage.panel_hidden[p.index] then
      if f then f.destroy() end
    else
      if f and not (f.watch and f.watch.library) then f.destroy() f = nil end  -- a panel from an older version
      if not f then
        f = p.gui.left.add { type = "frame", name = NAME, direction = "vertical" }
        f.style.maximal_width = 440
        local head = f.add { type = "flow", name = "head", direction = "horizontal" }
        head.add { type = "label", name = "title", style = "frame_title" }
        head.add { type = "empty-widget", name = "pad" }.style.horizontally_stretchable = true
        head.add { type = "button", name = "small", style = "frame_action_button", tags = { serf_panel = "small" } }
        head.add { type = "sprite-button", style = "frame_action_button", sprite = "utility/close",
          tags = { serf_panel = "hide" }, tooltip = "Hide it (Ctrl+Shift+H or the toolbar button brings it back)" }
        f.add { type = "flow", name = "body", direction = "vertical" }
        local row = f.add { type = "flow", name = "buttons", direction = "horizontal" }
        row.add { type = "button", name = "ask", caption = "Ask (Ctrl+Shift+K)", tags = { serf_chat = "toggle" },
          tooltip = "A chat about your game: it looks at your factory and answers" }
        row.add { type = "button", name = "tasks", caption = "Tasks (Ctrl+Shift+J)", tags = { serf_task = "toggle" },
          tooltip = "Give your serf work, talk about it, and see each step it took" }
        local watch = f.add { type = "flow", name = "watch", direction = "horizontal" }
        watch.add { type = "button", name = "follow", tags = { serf_view = "follow" },
          caption = ((storage.views or {})[p.index] or {}).follow and "Stop following" or "Follow (Ctrl+Shift+L)",
          tooltip = "The map view goes along with your serf; your character stays where it is. Moving the map lets go" }
        watch.add { type = "button", name = "live", caption = "Live view", tags = { serf_view = "live" },
          tooltip = "A small window that shows your serf while you play on" }
        watch.add { type = "button", name = "library", caption = "Blueprints", tags = { serf_lib = "toggle" },
          tooltip = "Your serf's own blueprints, and a sandbox to edit them in (Ctrl+Shift+B)" }
      end
      local small = (storage.panel_small or {})[p.index] or false
      f.head.title.caption = brand.title
      f.head.small.caption = small and "+" or "-"
      f.head.small.tooltip = small and "Show all of it" or "Only one line per serf"
      -- here, not in the cards: those are drawn again twice a second, and a click could fall between two buttons
      local row, book = f.buttons, storage.asks and storage.asks[p.index]
      local waits = book and book.hidden and #book.list > 0
      if waits and not row.answer then
        row.add { type = "button", name = "answer", caption = "Answer", tags = { serf_ask = "show" },
          tooltip = "Your serf is waiting for an answer" }
      elseif row.answer and not waits then
        row.answer.destroy()
      end
      row.ask.visible, row.tasks.visible, f.watch.visible = not small, not small, not small
      row.visible = not small or (waits and true or false)
      local body = f.body
      body.clear()
      for i, a in ipairs(cards) do
        if small then
          local long, _, c = state_of(a)
          local l = body.add { type = "label", caption = color(a.color, "[font=default-bold]" .. a.name .. "[/font]") .. "  " .. color(c, long) }
          l.style.maximal_width = 300
        else
          if i > 1 then body.add { type = "line" } end
          panel.draw_strip(body, a)
        end
      end
    end
  end
end

-- The always-on strip for one serf (mockup C): name and state, the step it's on with a progress bar, its order, and
-- how many orders wait, need the player or failed lately. From the board its app sends (API.board).
function panel.draw_strip(parent, a)
  local long, _, c, clock = state_of(a)
  local b = a.board or {}
  local now, plan = b.now, b.plan
  local steps = (now and plan and plan.order == now.id and plan.steps) or {}
  local done, cur = 0, nil
  for i, st in ipairs(steps) do
    if st.state == "ok" then done = done + 1 end
    if not cur and (st.state == "run" or st.state == "fail") then cur = i end
  end
  local top = parent.add { type = "flow", direction = "horizontal" }
  top.style.horizontal_spacing = 8
  top.style.minimal_width = 380  -- as wide as the progress bar, so what sits at the right edge stays put
  top.add { type = "label", caption = color(a.color, "[font=default-bold]" .. a.name .. "[/font]") }
  local st = top.add { type = "label", caption = color(c, long) }
  st.style.maximal_width = 290
  local right = {}
  if #steps > 0 then right[#right + 1] = "step " .. (cur or done) .. " of " .. #steps end
  if clock then right[#right + 1] = clock end
  if #right > 0 then
    local pad = top.add { type = "label", caption = "" }
    pad.style.horizontally_stretchable = true
    top.add { type = "label", caption = "[font=default-small]" .. color(C.dim, table.concat(right, "   ")) .. "[/font]" }
  end
  if #steps > 0 then
    local bar = parent.add { type = "progressbar", value = done / #steps }
    bar.style.horizontally_stretchable = true
    bar.style.minimal_width = 380
  end
  if now then
    local l = parent.add { type = "label", caption = "[font=default-small]#" .. tostring(now.id) .. " " .. tostring(now.text or "") .. "[/font]" }
    l.style.single_line = false
    l.style.maximal_width = 420
  end
  local failed = 0
  for _, o in ipairs(b.recent or {}) do if o.status == "failed" then failed = failed + 1 end end
  local chips = {}
  if #(b.queue or {}) > 0 then chips[#chips + 1] = color(C.dim, #b.queue .. " queued") end
  if (now and now.needs) or #(b.asks or {}) > 0 then chips[#chips + 1] = color(C.thinking, "needs you") end
  if failed > 0 then chips[#chips + 1] = color(C.bad, failed .. " failed lately") end
  if #chips > 0 then parent.add { type = "label", caption = "[font=default-small]" .. table.concat(chips, "   ") .. "[/font]" } end
end

-- A GUI mistake (this code can't run on the headless test servers) shows once in chat instead of stopping the game.
function panel.gui_error(player, err)
  storage.gui_errors = storage.gui_errors or {}
  local key = tostring(err):sub(1, 200)
  if storage.gui_errors[key] then return end
  storage.gui_errors[key] = true
  if player and player.valid then player.print("[serf] window error (tell the developer): " .. key, { color = { 1, 0.4, 0.3 } }) end
end

function panel.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local p = game.get_player(e.player_index)
  local what = el.tags.serf_panel
  if what == "small" then
    storage.panel_small = storage.panel_small or {}
    storage.panel_small[p.index] = not storage.panel_small[p.index]
    return panel.refresh()
  elseif what == "hide" then
    p.print("[serf] Panel hidden. Ctrl+Shift+H or its toolbar button brings it back; your serf still asks when it needs you.")
    return panel.toggle(p)
  end
  local name = el.name  -- read once: closing a window destroys the button that was clicked
  if name == NOTE .. "_close" and p.gui.screen[NOTE] then p.gui.screen[NOTE].destroy() end
end

-- A window with something the serf looked up for this player (its in-game wiki): a title and text they can scroll,
-- select and copy (a read-only text box). A new note replaces the last one. The user, 30 Oct: a wiki that answers
-- in a window, not in the chat.
function panel.show_note(p, title, text)
  if p.gui.screen[NOTE] then p.gui.screen[NOTE].destroy() end
  local f = p.gui.screen.add { type = "frame", name = NOTE, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  local t = bar.add { type = "label", caption = "[font=default-bold]" .. title .. "[/font]" }
  t.drag_target = f
  local pad = bar.add { type = "label", caption = "" }
  pad.style.horizontally_stretchable = true
  pad.drag_target = f
  bar.add { type = "button", name = NOTE .. "_close", caption = "Close" }
  local box = f.add { type = "text-box", text = text }
  box.read_only = true
  box.word_wrap = true
  box.style.width = 480
  box.style.height = 320
  f.auto_center = true
end

function panel.toggle(player)
  storage.panel_hidden = storage.panel_hidden or {}
  storage.panel_hidden[player.index] = not storage.panel_hidden[player.index]
  panel.refresh()
end

return panel
