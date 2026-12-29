-- The test bench's window: a design from the library or the sandbox runs for real where the player can watch it, with
-- what comes in on each belt to choose and what comes out per minute (scripts/bench.lua does the work).
local bench = require("scripts.bench")
local panel = require("scripts.panel")
local sandbox = require("scripts.sandbox")
local util = require("scripts.util")

local view = {}
local NAME = "factorio_serf_bench"
local ARROW = { north = "↑", east = "→", south = "↓", west = "←" }
view.back = nil  -- function(p, from): the library's, where "Back" goes

local function key_of(p) return "p" .. p.index end
local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f or nil
end

local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if ok then return true end
  if type(err) == "string" and not err:find("%.lua:%d+") then p.print("[serf] " .. err) else panel.gui_error(p, err) end
end

local function plain(s) return (tostring(s or ""):gsub("%[", "[​")) end
local function icon(name)
  if prototypes.item[name] then return "[item=" .. name .. "]" end
  if prototypes.fluid[name] then return "[fluid=" .. name .. "]" end
  if prototypes.recipe[name] then return "[recipe=" .. name .. "]" end
  if prototypes.entity[name] then return "[entity=" .. name .. "]" end
  return name
end
local function num(n) return ("%.10g"):format(n >= 100 and math.floor(n + 0.5) or math.floor(n * 10 + 0.5) / 10) end

-- One way in or out: what goes through it, and how it's spread over the belt's two sides.
function view.port(o)
  local l = {}
  for i, x in ipairs(o.rates or {}) do if i <= 4 then l[#l + 1] = icon(x.name) .. " " .. num(x.per_min) .. "/min" end end
  if #l == 0 then return "nothing" end
  local s = o.sides
  return table.concat(l, "  ") .. (s and s[1] + s[2] > 0 and ("  [color=0.7,0.7,0.7](left " .. num(s[1]) .. ", right " .. num(s[2]) .. ")[/color]") or "")
end

-- What a test found, as lines (the window's; the app writes its own from the same report).
function view.lines(r)
  local out = {}
  if not r.seconds then return { "Check what each belt or chest brings, then start." } end
  out[1] = (r.running and "Running" or "Stopped after") .. " " .. r.seconds .. " s" .. (r.running and (r.steady and ", steady" or ", still settling") or "")
    .. (r.draining and (". Running empty: " .. r.draining .. " items left on its belts") or (r.stuck or 0) > 0 and (". " .. r.stuck .. " items didn't come out") or "")
  local function rates(list, most)
    local l = {}
    for _, x in ipairs(list) do
      l[#l + 1] = icon(x.name) .. " " .. num(x.per_min) .. "/min" .. (most and x.most and x.most > 0 and (" of " .. num(x.most) .. " possible") or "")
    end
    return #l > 0 and table.concat(l, "   ") or "nothing yet"
  end
  out[#out + 1] = "[font=default-bold]Comes out:[/font] " .. rates(r.gives, true)
  out[#out + 1] = "[font=default-bold]Goes in:[/font] " .. rates(r.brings)
  if #(r.outs or {}) > 1 then
    for _, o in ipairs(r.outs) do out[#out + 1] = "   Out " .. o.n .. "  " .. (o.chest and "chest" or ARROW[o.running] or "") .. "  " .. view.port(o) end
  end
  for i, m in ipairs(r.machines) do
    if i > 8 then break end
    local why, most = nil, 0
    for st, c in pairs(m.percent) do if st ~= "working" and c > most then why, most = st, c end end
    out[#out + 1] = icon(m.name) .. " " .. m.count .. (m.count == 1 and " machine: " or " machines: ") .. (m.percent.working or 0) .. "% working"
      .. (why and most > 5 and (", " .. most .. "% " .. why:gsub("_", " ") .. (m.waits_for and why:find("shortage") and " " .. icon(m.waits_for) or "")) or "")
  end
  for _, d in ipairs(r.dead) do
    out[#out + 1] = "[color=1,0.5,0.3]" .. d.count .. " " .. d.what .. ", for example at " .. d.x .. ", " .. d.y .. "[/color]"
  end
  for _, n in ipairs(r.notes) do out[#out + 1] = "[color=0.7,0.7,0.7]Note: " .. n .. "[/color]" end
  return out
end

local function labels(p, b, on)
  for _, o in pairs(b.marks or {}) do if o.valid then o.destroy() end end
  b.marks = {}
  if not on then return end
  local function put(text, x, y, color)
    b.marks[#b.marks + 1] = rendering.draw_text { text = text, surface = b.surface, target = { x, y }, color = color, scale = 1.6,
      players = { p }, alignment = "center", vertical_alignment = "middle" }
  end
  for i, w in ipairs(b.ins) do put("In " .. i, w.x, w.y, { 0.4, 1, 0.4 }) end
  for i, o in ipairs(b.outs) do put("Out " .. i, o.x, o.y, { 1, 0.8, 0.3 }) end
  for i, c in ipairs(b.sinks) do put("Out " .. #b.outs + i, c.x, c.y, { 1, 0.8, 0.3 }) end
end

-- The labels on the ground say what goes through there too.
local function relabel(b, r)
  local k = 0
  for _, list in ipairs { { "In ", r.ins }, { "Out ", r.outs or {} } } do
    for i, o in ipairs(list[2]) do
      k = k + 1
      local m, sum = b.marks and b.marks[k], 0
      for _, x in ipairs(o.rates or {}) do sum = sum + x.per_min end
      if m and m.valid then m.text = list[1] .. i .. (r.seconds and "  " .. num(sum) .. "/min" or "") end
    end
  end
end

local function draw_results(p, b)
  local f = window(p)
  if not f then return end
  local r = bench.report(b)
  relabel(b, r)
  for i, w in ipairs(r.ins) do
    local l = f.ins and f.ins.grid["rate" .. i]
    if l then l.caption = r.seconds and view.port(w) or "" end
  end
  local box = f.results
  box.clear()
  for _, line in ipairs(view.lines(r)) do
    local l = box.add { type = "label", caption = line }
    l.style.single_line = false
    l.style.maximal_width = 430
  end
  f.acts.go.caption = r.running and "Stop" or (r.seconds and "Run again" or "Start")
  f.acts.wipe.enabled = r.seconds ~= nil
end

local function draw(p, b)
  local v = storage.bench_views[p.index]
  local f = window(p)
  if f then v.location = f.location f.destroy() end
  f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical" }
  local top = f.add { type = "flow", direction = "horizontal" }
  top.drag_target = f
  top.add { type = "label", style = "frame_title", caption = "Test: " .. plain(b.name), ignored_by_interaction = true }
  local grip = top.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  if #b.ins > 0 then
    f.add { type = "label", caption = "What comes in (a belt's left and right side):" }
    local pane = f.add { type = "scroll-pane", name = "ins", horizontal_scroll_policy = "never" }
    pane.style.maximal_height = 220
    local g = pane.add { type = "table", name = "grid", column_count = 5 }
    for i, w in ipairs(bench.report(b).ins) do
      g.add { type = "label", caption = "In " .. i .. "  " .. (w.chest and "chest" or ARROW[w.running] or "") .. (w.guess and "  [color=1,0.8,0.3](a guess)[/color]" or "") }
      for k = 1, 2 do
        g.add { type = "choose-elem-button", elem_type = "item", item = w.items[k] or nil, tags = { serf_bench = "item", i = i, k = k },
          tooltip = w.chest and "What the chest holds" or (k == 1 and "Left side of the belt" or "Right side of the belt") }
      end
      g.add { type = "button", caption = "Look", tags = { serf_bench = "look", x = w.x, y = w.y } }.style.minimal_width = 50
      g.add { type = "label", name = "rate" .. i, caption = "" }
    end
  end
  for _, x in ipairs(b.pipes) do
    if x.way == "in" then f.add { type = "label", caption = icon(x.fluid) .. " comes in by itself" .. (x.seg and "" or ", straight into the machine") } end
  end
  local acts = f.add { type = "flow", name = "acts", direction = "horizontal" }
  acts.add { type = "button", name = "go", caption = "Start", tags = { serf_bench = "go" },
    tooltip = "Stop: nothing more comes in, and what's in it runs out. The results stay" }
  acts.add { type = "button", name = "wipe", caption = "Empty it", tags = { serf_bench = "wipe" }, tooltip = "Stops, and takes everything out of it at once" }
  acts.add { type = "button", caption = "Back", tags = { serf_bench = "back" }, tooltip = "Ends the test" }
  f.add { type = "flow", name = "results", direction = "vertical" }
  local l = f.add { type = "label", caption = "[color=0.7,0.7,0.7]A copy, in real time. Nothing it makes or uses is real.[/color]" }
  l.style.font = "default-small"
  draw_results(p, b)
  f.location = v.location or { x = 60, y = 90 }
end

-- from: "library" or "sandbox"
-- land: the ground it stands on (sandbox.land)
function view.open(p, str, name, from, land)
  local b = bench.load(key_of(p), str, name, p.physical_surface, p.force, land)
  storage.bench_views = storage.bench_views or {}
  local old = storage.bench_views[p.index]
  storage.bench_views[p.index] = { from = from, location = old and old.location }
  sandbox.look_at(p, b.surface, { (b.box[1] + b.box[3]) / 2, (b.box[2] + b.box[4]) / 2 }, math.max(b.box[3] - b.box[1], b.box[4] - b.box[2]))
  labels(p, b, true)
  draw(p, b)
end

local function shut(p)
  local v, f = storage.bench_views and storage.bench_views[p.index], window(p)
  if f then
    if v then v.location = f.location end
    f.destroy()
  end
  local b = bench.of(key_of(p))
  if b then
    labels(p, b)
    bench.clear(key_of(p))
  end
  if v then v.from = nil end
end

local ACTS = {}
function ACTS.go(p, b)
  if b.started and not b.stopped then bench.stop(b) else
    bench.start(b)
    labels(p, b, true)
  end
  draw_results(p, b)
end
function ACTS.wipe(p, b)
  bench.wipe(b)
  draw_results(p, b)
end
function ACTS.look(p, b, t)
  if p.surface == b.surface then p.set_controller { type = defines.controllers.remote, position = { t.x, t.y }, surface = b.surface } end
end
function ACTS.back(p)
  local from = storage.bench_views[p.index].from
  shut(p)
  if view.back then view.back(p, from) end
end

function view.on_click(e)
  local el = e.element
  if not (el and el.valid and el.type == "button" and ACTS[el.tags.serf_bench or ""]) then return end
  local p = game.get_player(e.player_index)
  local b = bench.of(key_of(p))
  if not b then return shut(p) end
  safely(p, ACTS[el.tags.serf_bench], p, b, el.tags)
end

function view.on_elem(e)
  local el = e.element
  if not (el and el.valid and el.tags.serf_bench == "item") then return end
  local p = game.get_player(e.player_index)
  local b = bench.of(key_of(p))
  if b then safely(p, bench.bring, b, el.tags.i, el.tags.k, el.elem_value) end
end

-- Leaving by the map's own ways ends the test.
function view.tick()
  if not storage.bench_views or game.tick % 30 ~= 0 then return end
  for index, v in pairs(storage.bench_views) do
    local p = v.from and game.get_player(index)
    if p then
      local b = bench.of("p" .. index)
      if not b or not b.surface.valid or p.surface ~= b.surface then
        shut(p)
      elseif not p.connected then
        bench.stop(b)
      else
        local at = p.position
        p.force.chart(b.surface, { { at.x - 96, at.y - 64 }, { at.x + 96, at.y + 64 } })
        if b.started and (not b.stopped or b.draining or v.was) then
          v.was = not b.stopped or b.draining  -- (once more after the last item)
          safely(p, draw_results, p, b)
        end
      end
    end
  end
end

return view
