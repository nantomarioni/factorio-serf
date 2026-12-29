-- A place to draw a blueprint by hand: a lab-floored surface per player, seen in the map view (their character stays
-- where it is). What they place there stands at once, for nothing, and what they remove is gone at once.
-- Everything in it is switched off by script. It belongs to the player's own force (the blueprint tools only take
-- those), so a lab or a machine that ran there would research or make things for the real game out of thin air.
local util = require("scripts.util")

local sandbox = {}
local PREFIX = util.SANDBOX
local SIZE = 512
local SPOTS = 40  -- tiles between the previews' spots, on top of their size

-- A blueprint item to work with for as long as fn runs.
function sandbox.with_stack(str, fn)
  local inv = game.create_inventory(1)
  local st = inv[1]
  local ok, r = pcall(function()
    st.set_stack { name = "blueprint" }
    if str then
      if st.import_stack(str) == 1 then error("that isn't a blueprint the game can read", 0) end
      if not st.is_blueprint then error("that's a " .. st.name .. ", not a blueprint", 0) end
    end
    return fn(st)
  end)
  inv.destroy()
  if not ok then error(r, 0) end
  return r
end

-- The buildings' tiles: x1, y1, x2, y2, around their own coordinates.
local function box_of(list)
  local x1, y1, x2, y2
  for _, e in pairs(list or {}) do
    local proto = prototypes.entity[e.name]
    local w, h = proto and proto.tile_width / 2 or 0.5, proto and proto.tile_height / 2 or 0.5
    if (e.direction or 0) % 8 == 4 then w, h = h, w end
    x1, y1 = math.min(x1 or 1e9, e.position.x - w), math.min(y1 or 1e9, e.position.y - h)
    x2, y2 = math.max(x2 or -1e9, e.position.x + w), math.max(y2 or -1e9, e.position.y + h)
  end
  return x1 or 0, y1 or 0, x2 or 0, y2 or 0
end

-- What a blueprint string holds.
function sandbox.info(str)
  return sandbox.with_stack(str, function(st)
    local n, by = 0, {}
    local list = st.get_blueprint_entities() or {}
    for _, e in pairs(list) do
      n = n + 1
      by[e.name] = (by[e.name] or 0) + 1
    end
    local x1, y1, x2, y2 = box_of(list)
    return { label = st.label, note = st.blueprint_description, n = n, by_name = by,
      w = math.ceil(x2 - x1), h = math.ceil(y2 - y1), tiles = #(st.get_blueprint_tiles() or {}) }
  end)
end

local function surface(name, like)
  local s = game.surfaces[name]
  if s then return s end
  s = game.create_surface(name, { width = SIZE, height = SIZE, default_enable_all_autoplace_controls = false,
    property_expression_names = {}, peaceful_mode = true })
  s.generate_with_lab_tiles = true
  s.always_day = true
  s.show_clouds = false
  -- the planet's gravity, pressure and so on, for what may only stand there
  for prop in pairs(prototypes.surface_property) do pcall(function() s.set_property(prop, like.get_property(prop)) end) end
  for _, f in pairs(game.forces) do f.set_surface_hidden(s, true) end
  return s
end

local function ready(s, x, y)  -- the ground there, made now
  s.request_to_generate_chunks({ x, y }, 5)
  s.force_generate_chunk_requests()
end

local function off(e)
  if e and e.valid then pcall(function() e.disabled_by_script = true end) end
end

-- Modules (and the like) that come as a request for robots: put in.
local function fill(proxy)
  if not (proxy and proxy.valid) then return end
  local e = proxy.proxy_target
  for _, plan in pairs(proxy.insert_plan) do
    local id = plan.id
    for _, at in pairs(plan.items.in_inventory or {}) do
      local inv = e and e.get_inventory(at.inventory)
      if inv and at.stack < #inv then
        inv[at.stack + 1].set_stack { name = type(id) == "string" and id or id.name, quality = type(id) == "table" and id.quality or nil,
          count = at.count or 1 }
      end
    end
  end
  proxy.destroy()
end

-- The game leaves drills out of a blueprint where there's nothing to mine, and the floor has nothing: ore is laid over
-- the whole place first, and taken away again where no drill reaches. Returns what was laid.
local function ore_for(proto)
  local cats = proto.resource_categories or {}
  for _, name in ipairs { "iron-ore", "crude-oil" } do
    if prototypes.entity[name] and cats[prototypes.entity[name].resource_category] then return name end
  end
  for name, x in pairs(prototypes.get_entity_filtered { { filter = "type", type = "resource" } }) do
    if cats[x.resource_category] then return name end
  end
end

local function lay_ore(s, what, x1, y1, x2, y2)
  local out = {}
  for x = math.floor(x1), math.ceil(x2) do
    for y = math.floor(y1), math.ceil(y2) do
      if s.count_entities_filtered { type = "resource", position = { x + 0.5, y + 0.5 }, radius = 0.3 } == 0 then
        out[#out + 1] = s.create_entity { name = what, position = { x + 0.5, y + 0.5 }, amount = 1e6 }
      end
    end
  end
  return out
end

local function trim_ore(s, laid, ghosts)
  local keep = {}
  for _, g in pairs(ghosts) do
    if g.valid and g.type == "entity-ghost" and g.ghost_type == "mining-drill" then
      local r = g.ghost_prototype.get_mining_drill_radius() or 1
      for _, o in pairs(s.find_entities_filtered { type = "resource", area = { { g.position.x - r, g.position.y - r }, { g.position.x + r, g.position.y + r } } }) do
        keep[o.position.x .. "," .. o.position.y] = true
      end
    end
  end
  for _, o in pairs(laid) do if o.valid and not keep[o.position.x .. "," .. o.position.y] then o.destroy() end end
end

-- A patch of ore to draw a mining site on, around x, y.
function sandbox.patch(s, x, y) return #lay_ore(s, "iron-ore", x - 20, y - 20, x + 19, y + 19) end

-- Ghosts become buildings, marks to remove or upgrade are carried out. Again and again rather than on events: undo,
-- paste, upgrade planners and other mods all end in one of these three.
function sandbox.settle(s, area)
  local did = 0
  for _, e in pairs(s.find_entities_filtered { area = area, to_be_deconstructed = true }) do
    if e.valid then did = did + 1 e.destroy() end
  end
  for _, t in pairs(s.find_tiles_filtered { area = area, to_be_deconstructed = true }) do
    s.set_tiles { { name = t.hidden_tile or "lab-dark-1", position = t.position } }
  end
  for _, e in pairs(s.find_entities_filtered { area = area, to_be_upgraded = true }) do
    if e.valid then did = did + 1 off(e.apply_upgrade()) end
  end
  for _ = 1, 3 do  -- (a signal needs its rail first)
    local left = false
    for _, g in pairs(s.find_entities_filtered { area = area, type = { "tile-ghost", "entity-ghost" } }) do
      if g.valid then
        local tile = g.type == "tile-ghost"
        local hit, e, proxy = g.silent_revive { raise_revive = false }
        if hit then
          did = did + 1
          if not tile then off(e) end
          fill(proxy)
        else
          left = true
        end
      end
    end
    if not left then break end
  end
  for _, x in pairs(s.find_entities_filtered { area = area, type = "item-request-proxy" }) do fill(x) end
  return did
end

local function blank(s, area)
  for _, e in pairs(s.find_entities_filtered { area = area }) do if e.valid then e.destroy() end end
  for _, t in pairs(s.find_tiles_filtered { area = area, has_hidden_tile = true }) do
    s.set_tiles { { name = t.hidden_tile, position = t.position } }
  end
  for _, t in pairs(s.find_tiles_filtered { area = area, name = "water" }) do
    s.set_tiles { { name = (t.position.x + t.position.y) % 2 == 0 and "lab-dark-1" or "lab-dark-2", position = t.position } }
  end
end

local function far_free(s, tiles)
  for _, t in ipairs(tiles) do
    if s.count_entities_filtered { area = { { t.position[1] + 0.1, t.position[2] + 0.1 }, { t.position[1] + 0.9, t.position[2] + 0.9 } } } > 0 then return false end
  end
  return true
end

-- An offshore pump needs a bit of water, and the floor has none: on the side where the pump then fits.
local function shore(s, force, e, at)
  if s.count_entities_filtered { name = e.name, position = at, radius = 0.5 } > 0 or s.find_entities_filtered { ghost_name = e.name, position = at, radius = 0.5 }[1] then return end
  local x, y = math.floor(at.x), math.floor(at.y)
  local new = { name = e.name, position = at, direction = e.direction, force = force }
  for _, wide in ipairs { 0, 1 } do
    for _, v in ipairs { { 0, -1 }, { 1, 0 }, { 0, 1 }, { -1, 0 } } do
      local tiles, was = {}, {}
      for far = 0, 3 do
        for side = -wide, wide do
          local t = { x + v[1] * far + v[2] * side, y + v[2] * far + v[1] * side }
          if far > 0 or side == 0 then
            tiles[#tiles + 1] = { name = "water", position = t }
            was[#was + 1] = { name = s.get_tile(t[1], t[2]).name, position = t }
          end
        end
      end
      if far_free(s, tiles) then
        for from = 1, 0, -1 do  -- (the pump's own tile stays dry, if it can)
          local some = {}
          for i = 1 + from, #tiles do some[#some + 1] = tiles[i] end
          s.set_tiles(some)
          if s.can_place_entity(new) then return off(s.create_entity(new)) end
          s.set_tiles(was)
        end
      end
    end
  end
end

-- Builds the blueprint around x, y. Returns how far its own coordinates were moved.
local function put(s, force, str, x, y, dir, on_grid)
  return sandbox.with_stack(str, function(st)
    local list = st.get_blueprint_entities() or {}
    local tiles = st.get_blueprint_tiles() or {}
    if not on_grid then st.blueprint_snap_to_grid = nil end  -- in the middle, whatever its grid; keep() puts it back
    local laid, seen = {}, {}
    for _, e in pairs(list) do
      local proto = prototypes.entity[e.name]
      local what = proto.type == "mining-drill" and ore_for(proto)
      if what and not seen[what] then
        seen[what] = true
        local x1, y1, x2, y2 = box_of(list)
        local r = math.max(x2 - x1, y2 - y1) / 2 + 4
        if st.blueprint_absolute_snapping and st.blueprint_snap_to_grid then r = r + math.max(st.blueprint_snap_to_grid.x, st.blueprint_snap_to_grid.y) end
        for _, o in ipairs(lay_ore(s, what, x - r, y - r, x + r, y + r)) do laid[#laid + 1] = o end
      end
    end
    local ghosts = st.build_blueprint { surface = s, force = force, position = { x, y }, direction = dir, build_mode = defines.build_mode.forced,
      skip_fog_of_war = false, raise_built = false }
    if #laid > 0 then trim_ore(s, laid, ghosts) end
    local function corner(l)
      local a, b = 1e9, 1e9
      for _, e in pairs(l) do if e.valid ~= false then a, b = math.min(a, e.position.x), math.min(b, e.position.y) end end
      return a, b
    end
    if #list == 0 then return { dx = 0, dy = 0, only_tiles = #tiles > 0 } end
    local only = {}
    for _, g in pairs(ghosts) do if g.valid and g.type ~= "tile-ghost" then only[#only + 1] = g end end
    if #only == 0 then return { dx = 0, dy = 0 } end
    local gx, gy = corner(only)
    local bx, by = corner(list)
    local moved = { dx = gx - bx, dy = gy - by }
    for _, e in pairs((dir or 0) == 0 and list or {}) do
      if prototypes.entity[e.name].type == "offshore-pump" then
        shore(s, force, e, { x = e.position.x + moved.dx, y = e.position.y + moved.dy })
      end
    end
    return moved
  end)
end

---------------------------------------------------------------------- the player's own
function sandbox.name(p) return PREFIX .. p.index end
function sandbox.inside(p) return p.surface.name == sandbox.name(p) end

function sandbox.enter(p)
  local s = surface(sandbox.name(p), p.physical_surface)
  ready(s, 0, 0)
  p.force.chart(s, { { -128, -128 }, { 128, 128 } })
  p.set_controller { type = defines.controllers.remote, position = { 0, 0 }, surface = s }
  p.zoom = 1
  return s
end

-- Shows this blueprint (nil: nothing) in the sandbox, in place of what was there.
function sandbox.open(p, str)
  local s = surface(sandbox.name(p), p.physical_surface)
  ready(s, 0, 0)
  blank(s)
  local moved = { dx = 0, dy = 0 }
  if str then
    moved = put(s, p.force, str, 0, 0)
    sandbox.settle(s)
  end
  sandbox.enter(p)
  return moved
end

function sandbox.leave(p)
  if sandbox.inside(p) then p.exit_remote_view() end
end

-- What stands in the sandbox, as a blueprint string. like: the blueprint it was before, whose name, icons, notes and
-- grid it keeps; moved: what open() returned for that one.
function sandbox.keep(p, like, moved)
  local s = game.surfaces[sandbox.name(p)]
  if not s then error("there's no sandbox yet", 0) end
  sandbox.settle(s)
  local x1, y1, x2, y2
  local function take(b)
    x1, y1 = math.min(x1 or 1e9, b.left_top.x), math.min(y1 or 1e9, b.left_top.y)
    x2, y2 = math.max(x2 or -1e9, b.right_bottom.x), math.max(y2 or -1e9, b.right_bottom.y)
  end
  for _, e in pairs(s.find_entities_filtered { force = p.force }) do take(e.bounding_box) end
  for _, t in pairs(s.find_tiles_filtered { has_hidden_tile = true }) do
    take { left_top = t.position, right_bottom = { x = t.position.x + 1, y = t.position.y + 1 } }
  end
  if not x1 then error("the sandbox is empty", 0) end
  local old = like and sandbox.with_stack(like, function(st)
    return { label = st.label, note = st.blueprint_description, icons = st.preview_icons, snap = st.blueprint_snap_to_grid,
      absolute = st.blueprint_absolute_snapping, offset = st.blueprint_position_relative_to_grid }
  end) or {}
  return sandbox.with_stack(nil, function(st)
    local map = st.create_blueprint { surface = s, force = p.force, area = { { x1 - 1, y1 - 1 }, { x2 + 1, y2 + 1 } },
      always_include_tiles = true, include_entities = true, include_modules = true, include_station_names = true,
      include_trains = true, include_fuel = true }
    if not st.is_blueprint_setup() then error("there's nothing in the sandbox a blueprint can hold", 0) end
    if old.snap and moved then
      -- on its grid where it was: a design on a grid is placed by the grid's corner, not by its own middle
      local list, tiles, first = st.get_blueprint_entities() or {}, st.get_blueprint_tiles() or {}, nil
      for i, e in pairs(map) do if e.valid and list[i] then first = i break end end
      if first then
        local ax = map[first].position.x - moved.dx - list[first].position.x
        local ay = map[first].position.y - moved.dy - list[first].position.y
        for _, e in pairs(list) do e.position = { x = e.position.x + ax, y = e.position.y + ay } end
        for _, t in pairs(tiles) do t.position = { x = t.position.x + ax, y = t.position.y + ay } end
        st.set_blueprint_entities(list, false)
        if #tiles > 0 then st.set_blueprint_tiles(tiles) end
      end
      st.blueprint_snap_to_grid = old.snap
      st.blueprint_absolute_snapping = old.absolute or false
      if old.absolute and old.offset then st.blueprint_position_relative_to_grid = old.offset end
    end
    if old.label then st.label = old.label end
    if old.note then st.blueprint_description = old.note end
    if old.icons and #old.icons > 0 then pcall(function() st.preview_icons = old.icons end) end
    return st.export_stack()
  end)
end

-- While someone draws: every quarter second.
function sandbox.tick(p)
  local s = p.surface
  sandbox.settle(s)
  if game.tick % 60 == 0 then
    local at = p.position
    p.force.chart(s, { { at.x - 128, at.y - 96 }, { at.x + 128, at.y + 96 } })
  end
end

-- How far what stands in the sandbox is from the coordinates in this blueprint (just taken from it).
function sandbox.offset(p, str)
  local s = game.surfaces[sandbox.name(p)]
  return sandbox.with_stack(str, function(st)
    local bx, by, gx, gy = 1e9, 1e9, 1e9, 1e9
    for _, e in pairs(st.get_blueprint_entities() or {}) do bx, by = math.min(bx, e.position.x), math.min(by, e.position.y) end
    for _, e in pairs(s.find_entities_filtered { force = p.force }) do gx, gy = math.min(gx, e.position.x), math.min(gy, e.position.y) end
    if bx == 1e9 or gx == 1e9 then return { dx = 0, dy = 0 } end
    return { dx = gx - bx, dy = gy - by }
  end)
end

---------------------------------------------------------------------- the test bench's ground (scripts/bench.lua)
function sandbox.test_ground(key, like) return surface(PREFIX .. "test-" .. key .. "-" .. like.name, like) end

function sandbox.look_at(p, s, at, wide)
  p.force.chart(s, { { at[1] - 128, at[2] - 96 }, { at[1] + 128, at[2] + 96 } })
  p.set_controller { type = defines.controllers.remote, position = at, surface = s }
  p.zoom = math.max(0.3, math.min(1.5, 40 / math.max(1, wide)))
end

-- Clean ground, with this design on it (its machines off; nil: nothing).
function sandbox.fresh(s, str, force)
  ready(s, 0, 0)
  blank(s)
  if str then
    put(s, force, str, 0, 0)
    sandbox.settle(s)
  end
end

---------------------------------------------------------------------- pictures
-- The design as it looks, for a camera in the library's window: built on a surface nobody visits.
function sandbox.picture(p, str, info)
  local s = surface(PREFIX .. "pictures", p.physical_surface)
  local y = (p.index - 1) * (100 + SPOTS) - SIZE / 2 + 80
  if y > SIZE / 2 - 80 then y = 0 end
  ready(s, 0, y)
  blank(s, { { -SIZE / 2, y - 70 }, { SIZE / 2, y + 70 } })
  if str and info.h <= 130 and info.w <= 400 and info.n <= 3000 then
    put(s, p.force, str, 0, y)
    sandbox.settle(s, { { -SIZE / 2, y - 70 }, { SIZE / 2, y + 70 } })
    return { surface = s.index, x = 0, y = y }
  end
end

-- A layout given as { name, x, y, direction, recipe, type, pickup, drop }, as a blueprint string: laid as ghosts and
-- read back. kinds: each underground's end (jobs.pair_undergrounds). Returns what couldn't be laid too.
function sandbox.from_entities(list, kinds, force, like, label)
  local s = surface(PREFIX .. "trial-" .. like.name, like)
  ready(s, 0, 0)
  blank(s)
  local x1, y1 = 1e9, 1e9
  for _, e in ipairs(list) do x1, y1 = math.min(x1, e.x), math.min(y1, e.y) end
  local ox, oy = 2 * math.floor(x1 / 2) + 100, 2 * math.floor(y1 / 2) + 100
  local bad = {}
  for i, e in ipairs(list) do
    local item = prototypes.item[e.name or ""]
    local name = item and item.place_result and item.place_result.name or e.name
    local at = { x = e.x - ox, y = e.y - oy }
    local ok, g = pcall(s.create_entity, { name = "entity-ghost", inner_name = name, position = at, direction = util.parse_dir(e.direction),
      force = force, expires = false, type = kinds[i] })
    if ok and g then
      if e.recipe then pcall(function() g.set_recipe(e.recipe) end) end
      if e.pk then pcall(function()
        g.pickup_position = { at.x + e.pk[1], at.y + e.pk[2] }
        g.drop_position = { at.x + e.dp[1], at.y + e.dp[2] }
      end) end
    else
      bad[#bad + 1] = tostring(e.name) .. " at " .. e.x .. "," .. e.y
    end
  end
  local str = sandbox.with_stack(nil, function(st)
    st.create_blueprint { surface = s, force = force, area = { { -SIZE / 2, -SIZE / 2 }, { SIZE / 2, SIZE / 2 } }, include_entities = true }
    if not st.is_blueprint_setup() then error("nothing of that layout can stand", 0) end
    st.label = label or "Layout"
    return st.export_stack()
  end)
  blank(s)
  return str, bad
end

-- Where every piece of a design ends up when it's placed around x, y, turned to dir: worked out by placing it on a
-- surface nobody visits, a whole number of its grid steps away.
function sandbox.trial(str, force, like, x, y, dir)
  local s = surface(PREFIX .. "trial-" .. like.name, like)
  local grid = sandbox.with_stack(str, function(st) return st.blueprint_absolute_snapping and st.blueprint_snap_to_grid or nil end)
  local gx, gy = 2 * (grid and grid.x or 1), 2 * (grid and grid.y or 1)
  if gx > 200 or gy > 200 then error("its grid is too big to try out", 0) end
  local ox, oy = math.floor(x / gx) * gx, math.floor(y / gy) * gy
  ready(s, 0, 0)
  blank(s)
  put(s, force, str, x - ox, y - oy, dir, grid ~= nil)
  sandbox.settle(s)
  local out = {}
  for _, e in pairs(s.find_entities_filtered { force = force }) do
    local d = { name = e.name, type = e.type, x = e.position.x + ox, y = e.position.y + oy, dir = e.direction }
    pcall(function() local r = e.get_recipe() d.recipe = r and r.name end)
    if e.type == "underground-belt" then d.io = e.belt_to_ground_type end
    if e.type == "inserter" then
      d.pick = { e.pickup_position.x + ox, e.pickup_position.y + oy }
      d.drop = { e.drop_position.x + ox, e.drop_position.y + oy }
    end
    local b = e.bounding_box
    d.box = { b.left_top.x + ox, b.left_top.y + oy, b.right_bottom.x + ox, b.right_bottom.y + oy }
    out[#out + 1] = d
  end
  blank(s)
  return out
end

return sandbox
