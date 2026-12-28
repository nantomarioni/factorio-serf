-- The chat window: a player asks about their own game and reads the answers in one place, with several conversations
-- side by side (open it with Ctrl+Shift+K, the toolbar button, the panel's Ask button or /serf chat). Questions go to
-- the serf app as "ask" events; it answers with API.chat_status (what it's checking) and API.chat_reply. The
-- conversations live here, in the save: the app reads them back (API.chat_get) when it has to pick one up again.
-- Asking never gives the serf an order.
local link = require("scripts.link")
local panel = require("scripts.panel")
local pick = require("scripts.pick")
local util = require("scripts.util")

local chat = {}
local NAME = "factorio_serf_chat"
local MAX_CHATS, MAX_MSGS, MAX_TEXT = 20, 60, 6000
local HISTORY = 12  -- messages the app gets back
local CONTINUE_TICKS = 20 * 60 * 60  -- a question typed in the game's chat goes on in the last conversation this long
local GIVE_UP_TICKS = 6 * 60 * 60  -- longer than the app's own limit for one question
local DIM, YOU, BAD = "0.65,0.65,0.65", "1,0.8,0.45", "1,0.45,0.4"

local function color(c, s) return "[color=" .. c .. "]" .. s .. "[/color]" end

-- At most n bytes, never cutting a UTF-8 character in two.
local function clip(s, n)
  if #s <= n then return s end
  while n > 0 do
    local b = s:byte(n + 1)
    if b < 0x80 or b >= 0xC0 then break end
    n = n - 1
  end
  return s:sub(1, n) .. "..."
end

local function one_line(s) return (s:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")) end

---------------------------------------------------------------------- conversations
local function book_of(p)
  storage.chats = storage.chats or {}
  local b = storage.chats[p.index]
  if not b then
    b = { seq = 0, list = {} }  -- list: newest first; current: the id shown; nil = a new, still empty conversation
    storage.chats[p.index] = b
  end
  return b
end

local function find(b, id)
  for i, c in ipairs(b.list) do if c.id == id then return c, i end end
end

local function add(c, who, text, places)
  c.msgs[#c.msgs + 1] = { who = who, text = clip(text, MAX_TEXT), places = places, tick = game.tick }
  if #c.msgs > MAX_MSGS then table.remove(c.msgs, 1) end
  c.tick = game.tick
end

local function to_top(b, c)
  local _, i = find(b, c.id)
  if i then table.remove(b.list, i) end
  table.insert(b.list, 1, c)
  -- the oldest goes, but never one that waits for an answer
  for k = #b.list, 1, -1 do
    if #b.list <= MAX_CHATS then break end
    if not b.list[k].busy then table.remove(b.list, k) end
  end
end

-- A question into the conversation `c` (nil: a new one), now waiting for `client`.
local function put_question(b, c, text, client)
  if not c then
    b.seq = b.seq + 1
    -- the tick keeps ids apart when an older save is loaded and goes on differently
    c = { id = game.tick .. "-" .. b.seq, title = clip(one_line(text), 40), msgs = {} }
  end
  add(c, "you", text)
  c.busy, c.status, c.since, c.client, c.unread = true, nil, game.tick, client, nil
  to_top(b, c)
  b.current = c.id
  return c
end

---------------------------------------------------------------------- the window
local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f or nil
end

-- The window's size, which the player sets with - and +: width and height of the conversation.
local SIZES = { { 440, 300 }, { 520, 400 }, { 680, 540 }, { 860, 700 }, { 1040, 860 } }
local function size_of(p, b) return util.fit(p, SIZES[b.size or 2], 240, 140) end

local function act(what, id, extra)
  local t = { serf_chat = what, id = id }
  for k, v in pairs(extra or {}) do t[k] = v end
  return t
end

local function status_words(c)
  local dots = string.rep(".", 1 + math.floor(game.tick / 30) % 3)
  return color(DIM, (c.status or "waiting for the serf") .. dots .. "  "
    .. math.floor((game.tick - (c.since or game.tick)) / 60) .. "s")
end

local function draw_list(p, f, b)
  local box = f.body.side.list
  box.clear()
  for _, c in ipairs(b.list) do
    local mark = c.busy and "... " or (c.unread and "* " or "")
    local btn = box.add { type = "button", style = "list_box_item", caption = mark .. c.title, tooltip = c.title,
      tags = act("open", c.id), enabled = c.id ~= b.current }
    btn.style.horizontally_stretchable = true
    btn.style.maximal_width = 170
  end
  if #b.list == 0 then box.add { type = "label", caption = color(DIM, "No chats yet") } end
end

local text_width = 480  -- set by each draw, right before it is used
local function text_label(parent, caption)
  local l = parent.add { type = "label", caption = caption }
  l.style.single_line = false
  l.style.maximal_width = text_width
  return l
end

local function draw_messages(p, f, b)
  local pane = f.body.main.scroll
  pane.clear()
  local c = b.current and find(b, b.current)
  if not c then
    text_label(pane, "Ask anything about your game. The serf looks at your factory, then answers here.")
    text_label(pane, color(DIM, "For example: why is my green science stuck? What should I research next? "
      .. "How many furnaces do I need for this?"))
    text_label(pane, color(DIM, "Or plan a build with it: \"let's plan my utility science from Helmod\". It reads your Helmod plan, "
      .. "asks what's still open, and hands the finished plan to the Tasks window."))
    text_label(pane, color(DIM, "It only looks: to give it work, use the Tasks window (Ctrl+Shift+J)."))
    return
  end
  c.unread = nil
  local last_question
  for _, m in ipairs(c.msgs) do
    if m.who == "you" then
      last_question = text_label(pane, "[font=default-bold]" .. color(YOU, "You:") .. "[/font] " .. color(YOU, m.text))
      last_question.style.top_margin = 6
    elseif m.who == "error" then
      text_label(pane, color(BAD, m.text))
    else
      text_label(pane, m.text)
      if m.places and #m.places > 0 then
        local row = pane.add { type = "table", column_count = 4 }
        for _, pl in ipairs(m.places) do
          row.add { type = "button", caption = pl.x .. ", " .. pl.y,
            tooltip = "Show it on the map (" .. tostring(pl.surface) .. ")",
            tags = act("map", c.id, { x = pl.x, y = pl.y, surface = pl.surface }) }
        end
      end
    end
  end
  local last = c.msgs[#c.msgs]
  if last and last.who == "serf" and not c.busy then
    pane.add { type = "button", caption = "Make this a task", tags = { serf_task = "compose", chat = c.id, title = c.title },
      tooltip = "Have the serf do what it suggests here" }.style.top_margin = 6
  end
  if c.busy then
    pane.add { type = "label", name = "status", caption = status_words(c) }
    pane.scroll_to_bottom()
  elseif last_question then
    pane.scroll_to_element(last_question, "top-third")  -- a long answer: from its start
  end
end

local function draw(p)
  local f = window(p)
  if not f then return end
  local b = book_of(p)
  text_width = size_of(p, b) - 40
  draw_messages(p, f, b)
  draw_list(p, f, b)
  local c = b.current and find(b, b.current)
  f.body.main.input.send.enabled = not (c and c.busy)
end

local function open(p)
  local f = window(p)
  if f then return f end
  local b = book_of(p)
  local width, height = size_of(p, b)
  f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  bar.style.horizontal_spacing = 8
  bar.drag_target = f
  bar.add { type = "label", style = "frame_title", caption = "Ask the serf", ignored_by_interaction = true }
  local grip = bar.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  util.size_buttons(bar, b.size or 2, #SIZES, "serf_chat")
  bar.add { type = "sprite-button", style = "frame_action_button", sprite = "utility/close",
    tooltip = "Close (Ctrl+Shift+K)", tags = act("close") }

  local body = f.add { type = "flow", name = "body", direction = "horizontal" }
  body.style.horizontal_spacing = 10
  local side = body.add { type = "flow", name = "side", direction = "vertical" }
  side.style.width = 190
  local new = side.add { type = "button", caption = "New chat", tags = act("new"),
    tooltip = "A new topic: it starts without what was said in the other chats" }
  new.style.horizontally_stretchable = true
  local list = side.add { type = "scroll-pane", name = "list", horizontal_scroll_policy = "never" }
  list.style.height = height
  list.style.horizontally_stretchable = true

  local main = body.add { type = "flow", name = "main", direction = "vertical" }
  local pane = main.add { type = "scroll-pane", name = "scroll", horizontal_scroll_policy = "never" }
  pane.style.width = width
  pane.style.height = height
  local input = main.add { type = "flow", name = "input", direction = "horizontal" }
  local field = input.add { type = "textfield", name = "field", text = b.draft or "", tags = act("field"),
    tooltip = "Enter sends it" }
  field.style.width = width - 190
  input.add { type = "button", caption = "Pick on map", tags = act("pick"),
    tooltip = "Click places in the world or on the map: each one goes into your message. Q when you're done" }.style.width = 95
  input.add { type = "button", name = "send", caption = "Send", tags = act("send") }.style.width = 80
  if b.location then f.location = b.location else f.auto_center = true end
  field.focus()
  return f
end

local function close(p)
  local f = window(p)
  if not f then return end
  local b = book_of(p)
  b.draft, b.location = f.body.main.input.field.text, f.location
  f.destroy()
end

local function show(p)
  open(p)
  draw(p)
end

---------------------------------------------------------------------- the player's side
local function send(p)
  local f = window(p)
  local field = f and f.body.main.input.field
  local text = field and one_line(field.text) or ""
  if text == "" then return end
  local b = book_of(p)
  local c = b.current and find(b, b.current)
  if c and c.busy then return end  -- its text stays in the field
  -- like Teach serf: the player's own app, else the server's
  local client = link.client_for_player(p.index) or link.server_client()
  if not client then
    p.print("[serf] The serf's app isn't running, so nobody can answer right now.")
    return
  end
  c = put_question(b, c, text, client)
  field.text = ""
  link.push("event", { type = "ask", player = p.name, chat = c.id, text = clip(text, MAX_TEXT), tick = game.tick }, client)
  draw(p)
  field.focus()
end

pick.target("chat", function(p, tag)
  local f, b = window(p), book_of(p)
  local text = ((f and f.body.main.input.field.text or b.draft or "") .. " " .. tag):gsub("^ ", "")
  if f then f.body.main.input.field.text = text else b.draft = text end
end)

-- A GUI mistake shows as one line of chat (panel.gui_error) instead of stopping the game for everyone.
local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if not ok then panel.gui_error(p, err) end
end

function chat.toggle(p)
  safely(p, function() if window(p) then close(p) else show(p) end end)
end

function chat.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local t = el.tags
  if not t.serf_chat then return end
  local p = game.get_player(e.player_index)
  safely(p, function()
    local b = book_of(p)
    if t.serf_chat == "toggle" then
      if window(p) then close(p) else show(p) end
    elseif t.serf_chat == "close" then
      close(p)
    elseif t.serf_chat == "size" then
      b.size = math.max(1, math.min(#SIZES, (b.size or 2) + t.by))
      close(p)
      show(p)
    elseif t.serf_chat == "send" then
      send(p)
    elseif t.serf_chat == "map" then
      util.show_place(p, t)
    elseif t.serf_chat == "pick" then
      pick.start(p, "chat")
    elseif t.serf_chat == "new" or (t.serf_chat == "open" and find(b, t.id)) then
      b.current = t.id  -- (none for a new chat)
      show(p)
      window(p).body.main.input.field.focus()
    end
  end)
end

function chat.on_confirmed(e)
  local el = e.element
  if not (el and el.valid and el.tags.serf_chat == "field") then return end
  local p = game.get_player(e.player_index)
  safely(p, send, p)
end

-- Twice a second: the running clock, and questions whose app went away.
function chat.refresh()
  for index, b in pairs(storage.chats or {}) do
    local p = game.get_player(index)
    local changed = false
    for _, c in ipairs(b.list) do
      if c.busy and (not link.online(c.client) or game.tick - c.since > GIVE_UP_TICKS) then
        c.busy = nil
        add(c, "error", "The serf's app went away before it answered. Ask again in a minute.")
        changed = true
      end
    end
    if p and p.connected and window(p) then
      safely(p, function()
        if changed then return draw(p) end
        local c = b.current and find(b, b.current)
        local l = window(p).body.main.scroll.status
        if c and c.busy and l then l.caption = status_words(c) end
      end)
    end
  end
end

---------------------------------------------------------------------- the app's side
local function player_of(req, ctx)
  local p = ctx.udp and game.get_player(ctx.player_index) or util.find_player(tostring(req.player or ""))
  if not p then error("no player " .. tostring(req.player), 0) end
  return p
end

local function chat_of(p, req)
  local c = find(book_of(p), req.chat)
  if not c then error("no chat " .. tostring(req.chat), 0) end
  return c
end

-- A question the player typed in the game's chat ("@serf ask ..."): it goes on in the conversation they had last, or
-- starts one, and the window opens.
function chat.api_ask(req, ctx)
  local p = player_of(req, ctx)
  local b = book_of(p)
  local c = req.chat and find(b, tostring(req.chat))
  if c and c.busy then error("still answering", 0) end
  -- (chat: the player's answers to what was asked in that conversation, a line each)
  local text = c and clip(tostring(req.text or ""), MAX_TEXT) or one_line(tostring(req.text or ""))
  if text == "" then error("an empty question", 0) end
  if c then
    put_question(b, c, text, ctx.client)
    if window(p) then safely(p, show, p) end
    return { chat = c.id }
  end
  c = b.current and find(b, b.current)
  if c and (c.busy or game.tick - c.tick > CONTINUE_TICKS) then c = nil end
  c = put_question(b, c, text, ctx.client)
  safely(p, show, p)
  return { chat = c.id }
end

-- The conversation so far, newest last.
function chat.api_get(req, ctx)
  local c = chat_of(player_of(req, ctx), req)
  local out = {}
  for i = math.max(1, #c.msgs - HISTORY + 1), #c.msgs do
    out[#out + 1] = { who = c.msgs[i].who, text = c.msgs[i].text }
  end
  return { title = c.title, messages = out }
end

function chat.api_status(req, ctx)
  local p = player_of(req, ctx)
  local c = chat_of(p, req)
  local last = c.msgs[#c.msgs]
  if not c.busy and last and last.who == "error" then  -- the app was gone for a moment, and answers after all
    table.remove(c.msgs)
    c.busy, c.since, c.client, c.unread = true, game.tick, ctx.client, nil
    safely(p, draw, p)
  end
  if c.busy then c.status = clip(one_line(tostring(req.text or "")), 80) end
  return {}
end

-- text; places = { { x, y, surface } }; error = true when it couldn't answer
function chat.api_reply(req, ctx)
  local p = player_of(req, ctx)
  local b, c = book_of(p), chat_of(p, req)
  local places = {}
  for _, pl in ipairs(type(req.places) == "table" and req.places or {}) do
    local x, y = tonumber(pl.x), tonumber(pl.y)
    if x and y and #places < 8 then
      places[#places + 1] = { x = math.floor(x + 0.5), y = math.floor(y + 0.5), surface = tostring(pl.surface or "nauvis") }
    end
  end
  c.busy, c.status = nil, nil
  add(c, req.error and "error" or "serf", tostring(req.text or ""), places)
  to_top(b, c)
  if not (window(p) and b.current == c.id) then
    c.unread = true
    if not window(p) then p.print("[serf] Your answer is in the chat window (Ctrl+Shift+K): " .. c.title) end
  end
  if window(p) then
    safely(p, function()
      if b.current == c.id then draw(p) else draw_list(p, window(p), b) end
    end)
  end
  return {}
end

return chat
