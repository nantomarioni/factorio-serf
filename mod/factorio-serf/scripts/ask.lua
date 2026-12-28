-- "Your serf needs you": a question the serf can't go on without, in a box that stays on the screen until the player
-- answers (28 Dec 2026: it asked in chat for a map ping, gave up after two minutes, and the player couldn't tell what
-- it wanted). Choices are buttons, places can be shown on the map or picked from it. The app sends the whole list of
-- its open questions (API.questions) whenever that changes; an answer goes back as an "answer" event.
local link = require("scripts.link")
local panel = require("scripts.panel")
local pick = require("scripts.pick")
local util = require("scripts.util")

local ask = {}
local NAME = "factorio_serf_ask"
local DIM = "0.65,0.65,0.65"

local function dim(s) return "[color=" .. DIM .. "]" .. s .. "[/color]" end

local function book_of(p)
  storage.asks = storage.asks or {}
  storage.asks[p.index] = storage.asks[p.index] or { list = {} }  -- list: oldest first; hidden: the box is put away
  return storage.asks[p.index]
end

local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f or nil
end

local function act(what, extra)
  local t = { serf_ask = what }
  for k, v in pairs(extra or {}) do t[k] = v end
  return t
end

local function keep(p, b)  -- what was typed and where the box stood
  local f = window(p)
  if not f then return end
  b.location = f.location
  if b.list[1] and f.tags.id == b.list[1].id then b.list[1].draft = f.input.field.text end
end

local function wrapped(parent, caption)
  local l = parent.add { type = "label", caption = caption }
  l.style.single_line = false
  l.style.maximal_width = 440
  return l
end

local function shown(b)
  local ids = {}
  for _, q in ipairs(b.hidden and {} or b.list) do ids[#ids + 1] = q.id end
  return table.concat(ids, "|")
end

local function draw(p)
  local b = book_of(p)
  keep(p, b)
  b.drawn = shown(b)
  local f = window(p)
  if f then f.destroy() end
  local q = b.list[1]
  if not q or b.hidden then return end
  f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical", tags = { id = q.id } }
  local bar = f.add { type = "flow", direction = "horizontal" }
  bar.style.horizontal_spacing = 8
  bar.drag_target = f
  bar.add { type = "label", style = "frame_title", caption = "Your serf needs an answer"
    .. (#b.list > 1 and (" (1 of " .. #b.list .. ")") or ""), ignored_by_interaction = true }
  local grip = bar.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  bar.add { type = "button", caption = "Later", tags = act("hide"),
    tooltip = "Put this away. The serf keeps waiting: the Answer button on its panel (or /serf answer) brings it back" }
  if q.title ~= "" then wrapped(f, dim(q.title)) end
  local text = wrapped(f, q.text)
  text.style.top_margin = 4
  text.style.bottom_margin = 4
  if #q.places > 0 then
    wrapped(f, dim("Show on the map:"))
    local row = f.add { type = "table", column_count = 3 }
    for _, pl in ipairs(q.places) do
      row.add { type = "button", caption = (pl.label ~= "" and (pl.label .. "  ") or "") .. pl.x .. ", " .. pl.y,
        tags = act("map", { x = pl.x, y = pl.y, surface = pl.surface }) }
    end
  end
  if #q.choices > 0 then
    wrapped(f, dim("Choose an answer:"))
    local col = f.add { type = "flow", direction = "vertical" }
    for i, c in ipairs(q.choices) do
      local btn = col.add { type = "button", caption = c, tooltip = c, tags = act("choose", { id = q.id, i = i }) }
      btn.style.horizontally_stretchable = true
      btn.style.maximal_width = 440
    end
  end
  wrapped(f, dim(#q.choices > 0 and "Or write your own:" or "Your answer:"))
  local input = f.add { type = "flow", name = "input", direction = "horizontal" }
  local field = input.add { type = "textfield", name = "field", text = q.draft or "", tags = act("field"),
    tooltip = "Enter sends it" }
  field.style.width = 350
  input.add { type = "button", caption = "Send", tags = act("send", { id = q.id }) }.style.width = 80
  local foot = f.add { type = "flow", direction = "horizontal" }
  foot.add { type = "button", caption = "Pick on map", tags = act("pick"),
    tooltip = "Click places in the world or on the map: each one goes into your answer. Q when you're done" }
  foot.add { type = "button", caption = "Never mind", tags = act("drop", { id = q.id }),
    tooltip = "Close the question without an answer: the serf leaves the rest of that job" }
  if b.location then f.location = b.location else f.auto_center = true end
end

local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if not ok then panel.gui_error(p, err) end
end

function ask.find(p, id)
  for _, q in ipairs(book_of(p).list) do if q.id == id then return q end end
end

-- True when it went out.
local function answer(p, id, text, dropped)
  local b = book_of(p)
  for i, q in ipairs(b.list) do
    if q.id == id then
      if not link.online(q.client) then
        p.print("[serf] The serf's app isn't running right now. Your question stays here; try again in a minute.")
        return
      end
      link.push("event", { type = "answer", id = id, player = p.name, text = text, dropped = dropped, tick = game.tick },
        q.client)
      keep(p, b)
      table.remove(b.list, i)
      draw(p)
      return true
    end
  end
end
ask.answer = answer

local function send(p, id)
  local f = window(p)
  local text = f and f.input.field.text or ""
  if not text:find("%S") then return end
  answer(p, id or f.tags.id, text)
end

local function add_place(p, tag)
  local b = book_of(p)
  local q = b.list[1]
  if not q then return end
  keep(p, b)
  q.draft = ((q.draft or "") .. " " .. tag):gsub("^ ", "")
  local f = window(p)
  if f then
    f.input.field.text = q.draft
  else
    b.hidden = nil
    draw(p)
  end
end
pick.target("ask", function(p, tag) safely(p, add_place, p, tag) end)

function ask.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local t = el.tags
  if not t.serf_ask then return end
  local p = game.get_player(e.player_index)
  safely(p, function()
    local b = book_of(p)
    if t.serf_ask == "hide" then
      b.hidden = true
      draw(p)
    elseif t.serf_ask == "show" then
      ask.show(p)
    elseif t.serf_ask == "map" then
      util.show_place(p, t)
    elseif t.serf_ask == "pick" then
      pick.start(p, "ask")
    elseif t.serf_ask == "send" then
      send(p, t.id)
    elseif t.serf_ask == "drop" then
      answer(p, t.id, "", true)
    elseif t.serf_ask == "choose" then
      for _, q in ipairs(b.list) do if q.id == t.id then return answer(p, t.id, q.choices[t.i]) end end
    end
  end)
end

function ask.on_confirmed(e)
  local el = e.element
  if el and el.valid and el.tags.serf_ask == "field" then
    local p = game.get_player(e.player_index)
    safely(p, send, p)
  end
end

function ask.show(p)
  local b = book_of(p)
  b.hidden = nil
  if #b.list == 0 then return p.print("[serf] No question is waiting for you.") end
  safely(p, draw, p)
end

-- A map ping (a chat line that is only a [gps] tag) while a question is open goes into the answer too.
function ask.on_ping(p, message)
  local b = storage.asks and storage.asks[p.index]
  if not (b and b.list[1]) then return end
  local x, y, rest = message:match("^%s*%[gps=(%-?[%d.]+),(%-?[%d.]+)([^%]]*)%]%s*$")
  if not x then return end
  safely(p, add_place, p, string.format("[gps=%s,%s%s]", x, y, rest))
end

-- questions = every question this serf has open now: { id, player, title, text, choices = {..}, places = {{x,y,surface,label}} }
function ask.api_questions(req, ctx)
  local from, now = tostring(req.agent or ""), {}
  for _, q in ipairs(type(req.questions) == "table" and req.questions or {}) do
    local p = ctx.udp and game.get_player(ctx.player_index) or util.find_player(tostring(q.player or ""))
    if p then
      local places, choices = {}, {}
      for _, pl in ipairs(type(q.places) == "table" and q.places or {}) do
        local x, y = tonumber(pl.x), tonumber(pl.y)
        if x and y and #places < 12 then
          places[#places + 1] = { x = x, y = y, surface = tostring(pl.surface or "nauvis"), label = tostring(pl.label or "") }
        end
      end
      for _, c in ipairs(type(q.choices) == "table" and q.choices or {}) do
        if #choices < 6 then choices[#choices + 1] = tostring(c) end
      end
      now[p.index] = now[p.index] or {}
      table.insert(now[p.index], { id = tostring(q.id), agent = from, client = ctx.client, title = tostring(q.title or ""),
        task = tostring(q.task or ""),
        text = tostring(q.text or ""):sub(1, 3000), choices = choices, places = places })
    end
  end
  storage.asks = storage.asks or {}
  for index in pairs(now) do storage.asks[index] = storage.asks[index] or { list = {} } end
  for index, b in pairs(storage.asks) do
    local p = game.get_player(index)
    if p then
      safely(p, keep, p, b)
      local old, list = {}, {}
      for _, q in ipairs(b.list) do
        old[q.id] = q
        if q.agent ~= from then list[#list + 1] = q end
      end
      for _, q in ipairs(now[index] or {}) do
        if old[q.id] then
          q.draft = old[q.id].draft
        else  -- a new one shows itself, and can be heard
          -- (not over the Tasks window when that shows it already)
          local ui, w = storage.task_ui and storage.task_ui[index], p.gui.screen.factorio_serf_tasks
          b.hidden = w and ui and q.task ~= "" and ui.current == from .. "/" .. q.task or nil
          pcall(p.play_sound, { path = "utility/console_message" })
        end
        list[#list + 1] = q
      end
      b.list = list
      -- (drawn again only when it changed: that would take the cursor out of the field while the player types)
      if shown(b) ~= b.drawn then safely(p, draw, p) end
    end
  end
  return {}
end

return ask
