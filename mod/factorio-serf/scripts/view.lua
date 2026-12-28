-- Watching a serf at work. "Follow" locks the player's map view (remote view) onto it: their own character stays where
-- it is, and moving the map or leaving it lets go. "Live view" is a small window with a camera on it, to keep playing
-- next to. While someone watches, the ground around the serf is charted again every second: a character without a
-- player lifts no fog, and one that stands and builds away from a radar would soon be under it.
local agents = require("scripts.agents")
local panel = require("scripts.panel")
local util = require("scripts.util")

local view = {}
local NAME = "factorio_serf_view"
local SIZES = { { 280, 200 }, { 400, 280 }, { 560, 400 }, { 760, 540 }, { 1000, 720 } }
local ZOOMS = { 0.25, 0.4, 0.6, 0.8, 1.2, 1.8 }

-- follow, char: the serf the map view is on and its character then; live: the serf in the window
local function book_of(p)
  storage.views = storage.views or {}
  storage.views[p.index] = storage.views[p.index] or {}
  return storage.views[p.index]
end

local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f or nil
end

local function here(name)  -- the serf, when it's in the world now
  local a = name and storage.agents[name]
  return a and agents.alive(a) and a or nil
end

-- The serf meant: the one named, else the player's own, else the first there is.
local function pick(p, name)
  if name then return here(name) and name end
  local names = {}
  for n, a in pairs(storage.agents) do
    if here(n) then names[#names + 1] = (a.owner == p.name and "0" or "1") .. n end
  end
  table.sort(names)
  return names[1] and names[1]:sub(2)
end

local function nobody(p, name)
  p.print("[serf] " .. (name and (name .. " isn't") or "No serf is") .. " in the world right now.")
end

local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if not ok then panel.gui_error(p, err) end
end

local function in_map(p) return p.controller_type == defines.controllers.remote end

local function show_buttons(p)
  local row, b = p.gui.left.factorio_serf_panel, storage.views and storage.views[p.index] or {}
  row = row and row.watch
  if row then row.follow.caption = b.follow and "Stop following" or "Follow (Ctrl+Shift+L)" end
end
view.show_buttons = show_buttons

---------------------------------------------------------------------- the map view
local function lock(p, b, a)
  p.centered_on = a.char  -- (switches to the map view by itself)
  b.char = a.char
end

local function follow(p, name)
  name = pick(p, name) or nobody(p, name)
  if not name then return end
  local b, was_in_map = book_of(p), in_map(p)
  lock(p, b, storage.agents[name])
  b.follow = name
  if not was_in_map or p.zoom < 0.4 then p.zoom = 0.8 end  -- the world, not the map's squares
  show_buttons(p)
end

local function let_go(p, leave)
  local b = book_of(p)
  b.follow, b.char = nil, nil
  if leave and in_map(p) then p.exit_remote_view() end
  show_buttons(p)
end

function view.toggle_follow(p, name)
  safely(p, function()
    local b = book_of(p)
    if b.follow and (not name or name == b.follow) then let_go(p, true) else follow(p, name) end
  end)
end

---------------------------------------------------------------------- the window
local function close(p)
  local f, b = window(p), book_of(p)
  if f then
    b.location = f.location
    f.destroy()
  end
  b.live = nil
end

local function open(p, name)
  close(p)
  local a, b = storage.agents[name], book_of(p)
  b.live = name
  local width, height = util.fit(p, SIZES[b.size or 2], 40, 120)
  width = math.min(width, SIZES[b.size or 2][1])  -- (fit has a least size, meant for windows with text)
  height = math.min(height, SIZES[b.size or 2][2])
  local f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  bar.style.horizontal_spacing = 8
  bar.drag_target = f
  bar.add { type = "label", style = "frame_title", caption = name, ignored_by_interaction = true }
  local grip = bar.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  util.size_buttons(bar, b.size or 2, #SIZES, "serf_view")
  bar.add { type = "sprite-button", style = "frame_action_button", sprite = "utility/close", tooltip = "Close",
    tags = { serf_view = "close" } }
  local cam = f.add { type = "camera", name = "camera", position = a.char.position, surface_index = a.char.surface.index,
    zoom = ZOOMS[b.zoom or 3] }
  cam.style.width = width
  cam.style.height = height
  local status = f.add { type = "label", name = "status", caption = panel.state_words(a) }
  status.style.maximal_width = width
  local foot = f.add { type = "flow", name = "foot", direction = "horizontal" }
  foot.add { type = "button", name = "out", caption = "Zoom out", tags = { serf_view = "zoom", by = -1 } }
  foot.add { type = "button", name = "closer", caption = "Zoom in", tags = { serf_view = "zoom", by = 1 } }
  for _, x in pairs(foot.children) do x.style.minimal_width = 80 end
  if b.location then f.location = b.location else f.location = { x = 20, y = 420 } end
end

function view.toggle_live(p, name)
  safely(p, function()
    if window(p) and (not name or name == book_of(p).live) then return close(p) end
    name = pick(p, name) or nobody(p, name)
    if name then open(p, name) end
  end)
end

function view.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local what = el.tags.serf_view
  if not what then return end
  local by, p = el.tags.by, game.get_player(e.player_index)
  if what == "follow" then return view.toggle_follow(p) end
  if what == "live" then return view.toggle_live(p) end
  safely(p, function()
    local b = book_of(p)
    if what == "close" then
      close(p)
    elseif what == "size" then
      b.size = math.max(1, math.min(#SIZES, (b.size or 2) + by))
      if here(b.live) then open(p, b.live) end
    elseif what == "zoom" then
      b.zoom = math.max(1, math.min(#ZOOMS, (b.zoom or 3) + by))
      window(p).camera.zoom = ZOOMS[b.zoom]
    end
  end)
end

---------------------------------------------------------------------- keeping up
-- A serf that died, left or went to another planet comes back as another character: the view waits, and goes on there.
local function keep_up(p, b)
  if b.follow then
    local a = here(b.follow)
    if not in_map(p) then
      let_go(p)
    elseif a and a.char ~= b.char then
      lock(p, b, a)
    elseif a and p.centered_on ~= a.char then
      let_go(p)  -- the player moved the map: it's theirs again
    end
  end
  local f = b.live and window(p)
  if f then
    local a = here(b.live)
    local words = a and panel.state_words(a) or "not in the world right now"
    if f.status.caption ~= words then f.status.caption = words end
  end
end

-- Every tick, so that it moves as smoothly as the serf does. (A camera has an `entity` too, but nothing says that it
-- follows it, and its position doesn't.)
local function aim(p, b)
  local f, a = window(p), here(b.live)
  if not (f and a) then return end
  local s = a.char.surface.index
  if f.camera.surface_index ~= s then f.camera.surface_index = s end
  f.camera.position = a.char.position
end

local function chart(p, name, r)
  local a = here(name)
  if not a then return end
  local at = a.char.position
  p.force.chart(a.char.surface, { { at.x - r, at.y - r }, { at.x + r, at.y + r } })
end

function view.update(p, b)
  if b.live then safely(p, aim, p, b) end
  if game.tick % 10 ~= 0 then return end
  safely(p, keep_up, p, b)
  if game.tick % 60 == 0 then
    if b.follow then chart(p, b.follow, 96) end
    if b.live and b.live ~= b.follow then chart(p, b.live, 48) end
  end
end

function view.tick()
  if not storage.views then return end
  for index, b in pairs(storage.views) do
    if b.follow or b.live then
      local p = game.get_player(index)
      if p and p.connected then view.update(p, b) end
    end
  end
end

return view
