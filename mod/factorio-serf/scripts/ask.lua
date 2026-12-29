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
  for i = #storage.asks[p.index].list, 1, -1 do  -- (one kept by a version before 0.9.0: the app sends it again)
    if not storage.asks[p.index].list[i].parts then table.remove(storage.asks[p.index].list, i) end
  end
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
  local q = b.list[1]
  if not q or f.tags.id ~= q.id then return end
  if f.input then
    q.draft = f.input.field.text
  elseif f.parts then
    for i in ipairs(q.parts) do q.typed[i] = f.parts["part" .. i].other.field.text end
  end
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

local function place_buttons(parent, places)
  if #places == 0 then return end
  wrapped(parent, dim("Show on the map:"))
  local row = parent.add { type = "table", column_count = 3 }
  for _, pl in ipairs(places) do
    row.add { type = "button", caption = (pl.label ~= "" and (pl.label .. "  ") or "") .. pl.x .. ", " .. pl.y,
      tags = act("map", { x = pl.x, y = pl.y, surface = pl.surface }) }
  end
end

local function option_words(o) return o.label .. (o.recommended and "  (recommended)" or "") end

local function never_mind(foot, q)
  foot.add { type = "button", caption = "Never mind", tags = act("drop", { id = q.id }),
    tooltip = "Close this without an answer: the serf leaves the rest of that job" }
end

local function design_button(parent, q)
  if q.design then
    parent.add { type = "button", caption = "Look at the design in the sandbox", tags = act("design", { id = q.design }),
      tooltip = "Opens it there: test it, or change it by hand and save. The serf builds it as you leave it" }
  end
end

-- One question: a click on an option answers it.
local function draw_one(f, q)
  local part = q.parts[1]
  if q.intro ~= "" then wrapped(f, q.intro) end
  local text = wrapped(f, part.text)
  text.style.top_margin = 4
  text.style.bottom_margin = 4
  place_buttons(f, part.places)
  design_button(f, q)
  if #part.options > 0 then
    wrapped(f, dim("Choose an answer:"))
    local col = f.add { type = "flow", direction = "vertical" }
    for i, o in ipairs(part.options) do
      local btn = col.add { type = "button", caption = option_words(o), tooltip = o.label,
        tags = act("choose", { id = q.id, i = i }) }
      btn.style.horizontally_stretchable = true
      btn.style.maximal_width = 440
      if o.note ~= "" then wrapped(col, dim(o.note)) end
    end
  end
  wrapped(f, dim(#part.options > 0 and "Or write your own:" or "Your answer:"))
  local input = f.add { type = "flow", name = "input", direction = "horizontal" }
  local field = input.add { type = "textfield", name = "field", text = q.draft or "", tags = act("field"),
    tooltip = "Enter sends it" }
  field.style.width = 350
  input.add { type = "button", caption = "Send", tags = act("send", { id = q.id }) }.style.width = 80
  local foot = f.add { type = "flow", direction = "horizontal" }
  foot.add { type = "button", caption = "Pick on map", tags = act("pick"),
    tooltip = "Click places in the world or on the map: each one goes into your answer. Q when you're done" }
  never_mind(foot, q)
end

-- Several at once: each has its options (the recommended one is picked already) and "Other", and one button sends all
-- the answers. A pick: the option's number, 0 for Other, nil while there's none.
local function draw_many(p, f, q)
  local _, height = util.fit(p, { 480, 560 }, 60, 260)
  local pane = f.add { type = "scroll-pane", name = "parts", direction = "vertical", horizontal_scroll_policy = "never" }
  pane.style.width = 480
  pane.style.maximal_height = height
  if q.intro ~= "" then wrapped(pane, q.intro) end
  design_button(pane, q)
  for i, part in ipairs(q.parts) do
    local box = pane.add { type = "flow", name = "part" .. i, direction = "vertical" }
    box.style.top_margin = 10
    wrapped(box, "[font=default-bold]" .. i .. ". " .. (part.short ~= "" and part.short or "Question") .. "[/font]")
    wrapped(box, part.text)
    place_buttons(box, part.places)
    for k, o in ipairs(part.options) do
      local row = box.add { type = "flow", name = "option" .. k, direction = "horizontal" }
      row.add { type = "radiobutton", name = "radio", state = q.picks[i] == k, tags = act("pick_option", { part = i, i = k }) }
      local words = wrapped(row, option_words(o) .. (o.note ~= "" and ("\n" .. dim(o.note)) or ""))
      words.style.maximal_width = 420
      words.tags = act("pick_option", { part = i, i = k })
    end
    local other = box.add { type = "flow", name = "other", direction = "horizontal" }
    other.add { type = "radiobutton", name = "radio", caption = "Other:", state = q.picks[i] == 0,
      tags = act("pick_option", { part = i, i = 0 }) }
    other.add { type = "textfield", name = "field", text = q.typed[i] or "", tags = act("other", { part = i }),
      tooltip = "Your own answer" }.style.width = 270
    other.add { type = "button", caption = "Map", tags = act("pick", { part = i }),
      tooltip = "Click places in the world or on the map: each one goes into this answer. Q when you're done" }.style.width = 60
  end
  local foot = f.add { type = "flow", name = "foot", direction = "horizontal" }
  foot.add { type = "button", name = "send", caption = "Send all " .. #q.parts .. " answers", tags = act("send_all", { id = q.id }) }
  never_mind(foot, q)
  foot.add { type = "label", name = "missing", caption = "" }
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
  if #q.parts > 1 then draw_many(p, f, q) else draw_one(f, q) end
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

local function set_pick(p, part, i)
  local b, f = book_of(p), window(p)
  local q = b.list[1]
  if not (q and f and f.parts and q.parts[part]) then return end
  q.picks[part], q.at = i, part
  local box = f.parts["part" .. part]
  for k in ipairs(q.parts[part].options) do box["option" .. k].radio.state = k == i end
  box.other.radio.state = i == 0
  f.foot.missing.caption = ""
end

local function send_all(p, id)
  local b = book_of(p)
  local q = b.list[1]
  if not q or q.id ~= id then return end
  keep(p, b)
  local out = {}
  for i, part in ipairs(q.parts) do
    local o, typed = part.options[q.picks[i] or 0], q.typed[i] or ""
    local words = o and o.label or (q.picks[i] == 0 and typed:find("%S") and typed)
    if not words then
      window(p).foot.missing.caption = "[color=1,0.6,0.3]Question " .. i .. " has no answer yet[/color]"
      return
    end
    out[#out + 1] = i .. ". " .. (part.short ~= "" and part.short or part.text) .. ": " .. words
  end
  answer(p, id, table.concat(out, "\n"))
end

local function add_place(p, tag)
  local b = book_of(p)
  local q = b.list[1]
  if not q then return end
  keep(p, b)
  if #q.parts > 1 then
    local i = q.at or 1
    q.typed[i] = ((q.typed[i] or "") .. " " .. tag):gsub("^ ", "")
    local f = window(p)
    if f then
      f.parts["part" .. i].other.field.text = q.typed[i]
      set_pick(p, i, 0)
    else
      q.picks[i], b.hidden = 0, nil
      draw(p)
    end
    return
  end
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
      ask.show(p, t.id)
    elseif t.serf_ask == "pick_option" then
      set_pick(p, t.part, t.i)
    elseif t.serf_ask == "send_all" then
      send_all(p, t.id)
    elseif t.serf_ask == "map" then
      util.show_place(p, t)
    elseif t.serf_ask == "design" then
      ask.show_design(p, t.id)
    elseif t.serf_ask == "pick" then
      if t.part and b.list[1] then b.list[1].at = t.part end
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

-- Typing under "Other" picks it.
function ask.on_text(e)
  local el = e.element
  if el and el.valid and el.tags.serf_ask == "other" and el.text ~= "" then
    local p = game.get_player(e.player_index)
    safely(p, set_pick, p, el.tags.part, 0)
  end
end

function ask.show(p, id)
  local b = book_of(p)
  safely(p, keep, p, b)
  for i, q in ipairs(b.list) do
    if q.id == id then table.insert(b.list, 1, table.remove(b.list, i)) break end
  end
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

local function places_of(list)
  local places = {}
  for _, pl in ipairs(type(list) == "table" and list or {}) do
    local x, y = tonumber(pl.x), tonumber(pl.y)
    if x and y and #places < 12 then
      places[#places + 1] = { x = x, y = y, surface = tostring(pl.surface or "nauvis"), label = tostring(pl.label or "") }
    end
  end
  return places
end

-- One box: parts = { { text, short, options = { { label, note, recommended } }, places } }, and the picks to start with.
local function parts_of(q)
  local parts, picks = {}, {}
  for _, x in ipairs(type(q.parts) == "table" and q.parts or {}) do
    if #parts < 8 then
      local options = {}
      for _, o in ipairs(type(x.options) == "table" and x.options or {}) do
        if #options < 6 then
          options[#options + 1] = { label = tostring(o.label or ""), note = tostring(o.note or ""), recommended = o.recommended == true }
          if o.recommended == true and not picks[#parts + 1] then picks[#parts + 1] = #options end
        end
      end
      parts[#parts + 1] = { text = tostring(x.text or ""):sub(1, 1500), short = tostring(x.short or ""), options = options,
        places = places_of(x.places) }
    end
  end
  if #parts == 0 then  -- an app from before 0.9.0
    local options = {}
    for _, c in ipairs(type(q.choices) == "table" and q.choices or {}) do
      if #options < 6 then options[#options + 1] = { label = tostring(c), note = "" } end
    end
    parts[1] = { text = tostring(q.text or ""):sub(1, 3000), short = "", options = options, places = places_of(q.places) }
  end
  return parts, picks
end

-- questions = every question this serf has open now: { id, player, title, intro, parts } (parts_of has their shape)
function ask.api_questions(req, ctx)
  local from, now = tostring(req.agent or ""), {}
  for _, q in ipairs(type(req.questions) == "table" and req.questions or {}) do
    local p = ctx.udp and game.get_player(ctx.player_index) or util.find_player(tostring(q.player or ""))
    if p then
      local parts, picks = parts_of(q)
      local choices = {}
      if #parts == 1 then for i, o in ipairs(parts[1].options) do choices[i] = o.label end end
      now[p.index] = now[p.index] or {}
      table.insert(now[p.index], { id = tostring(q.id), agent = from, client = ctx.client, title = tostring(q.title or ""),
        task = tostring(q.task or ""), design = tonumber(q.design),
        intro = q.parts and tostring(q.intro or ""):sub(1, 1500) or "", parts = parts, picks = picks, typed = {},
        choices = choices, places = parts[1].places })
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
          local o = old[q.id]
          q.draft, q.at = o.draft, o.at
          if o.parts and #o.parts == #q.parts then q.picks, q.typed = o.picks, o.typed end
        else  -- a new one shows itself, and can be heard
          -- (not over the Tasks window when that shows it already)
          local ui, w = storage.task_ui and storage.task_ui[index], p.gui.screen.factorio_serf_tasks
          b.hidden = #q.parts == 1 and w and ui and q.task ~= "" and ui.current == from .. "/" .. q.task or nil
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
