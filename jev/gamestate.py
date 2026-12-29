"""Read-only looks at a live game for the advisor (jev/advisor.py), as Lua run through the mod's `eval` op.

The Lua lives here and not in the mod so that a new look ships with the app alone: every player of a server must have
the same mod version, but nobody else needs this app. `eval` works over RCON only (the app of a server you run).

Rules for a snippet: it never changes the game, it bounds what it scans and returns, and it takes its arguments from
`A` (never pasted into the code).
"""
from __future__ import annotations

import json

# Helpers every snippet can use. `pct` of a stack: 0 = just made, 100 = spoils now.
COMMON = r"""
local F = game.forces.player
local STATUS = {} for n, v in pairs(defines.entity_status) do STATUS[v] = n end
local function xy(p) return { math.floor(p.x + 0.5), math.floor(p.y + 0.5) } end
local function try(f, ...) local ok, v = pcall(f, ...) if ok then return v end end
local function top(t, n)
  local l = {}
  for k, v in pairs(t) do l[#l + 1] = { k, v } end
  table.sort(l, function(a, b) if a[2] ~= b[2] then return a[2] > b[2] end return a[1] < b[1] end)
  local o = {}
  for i = 1, math.min(#l, n) do o[l[i][1]] = l[i][2] end
  return o, math.max(0, #l - n)
end
local function add_stack(o, name, count, spoil)
  local r = o[name]
  if not r then r = { n = 0, w = 0, max = 0 } o[name] = r end
  r.n = r.n + count
  if spoil and spoil > 0 then
    r.w = r.w + spoil * count
    if spoil > r.max then r.max = spoil end
  end
end
-- { item = count } or { item = { n, avg_pct_spoiled, worst_pct_spoiled } }
local function flat(o)
  local out = {}
  for k, r in pairs(o) do
    if r.max > 0 then out[k] = { n = r.n, spoiled_avg = math.floor(100 * r.w / r.n), spoiled_worst = math.floor(100 * r.max) }
    else out[k] = r.n end
  end
  return out
end
local function add_inv(o, inv)
  if not inv then return end
  for i = 1, #inv do
    local st = inv[i]
    if st.valid_for_read then
      local name = st.name
      if st.quality and st.quality.name ~= "normal" then name = name .. " (" .. st.quality.name .. ")" end
      add_stack(o, name, st.count, try(function() return st.spoil_percent end))
    end
  end
end
local function inv_of(...) local o = {} for _, inv in pairs { ... } do add_inv(o, inv) end return flat(o) end
local function empty(t) return next(t) == nil end
-- the game's places: not the surfaces the mod's blueprint library draws on
local function SURFACES()
  local o = {}
  for _, s in pairs(game.surfaces) do if s.name:sub(1, 13) ~= "serf-sandbox-" then o[#o + 1] = s end end
  return o
end
"""

SITUATION = r"""
local out = { game_time = string.format("%dh%02dm", math.floor(game.tick / 216000), math.floor(game.tick / 3600) % 60) }
local cur = F.current_research
out.research = { current = cur and cur.name, progress_pct = cur and math.floor(F.research_progress * 100) }
local q, done = {}, {}
for _, t in pairs(F.research_queue or {}) do q[#q + 1] = t.name end
for n, t in pairs(F.technologies) do
  if t.researched then if not n:find("^qolinternal") then done[#done + 1] = n end
  elseif t.level > t.prototype.level then done[#done + 1] = n .. " (to level " .. (t.level - 1) .. ")" end
end
table.sort(done)
out.research.queue, out.research.done = q, done
local I = defines.inventory
local p = A.player and game.get_player(A.player)
local here
if p then
  here = p.physical_surface
  local c = p.character
  local d = { planet = here.name, at = xy(p.physical_position) }
  if p.surface ~= here or p.controller_type == defines.controllers.remote then
    d.looking_at = { planet = p.surface.name, at = xy(p.position) }
  end
  if c then
    d.health = math.floor(c.health) .. "/" .. math.floor(c.max_health)
    local o = {} add_inv(o, c.get_main_inventory())
    local n = {} for k, r in pairs(o) do n[k] = r.n end
    d.inventory = top(n, 60)
    d.free_slots = c.get_main_inventory().count_empty_stacks()
    d.guns = inv_of(c.get_inventory(I.character_guns))
    d.ammo = inv_of(c.get_inventory(I.character_ammo))
    local a = c.get_inventory(I.character_armor)
    if a and a[1].valid_for_read then
      local eq = {}
      for _, e in pairs(c.grid and c.grid.equipment or {}) do eq[e.name] = (eq[e.name] or 0) + 1 end
      d.armor, d.equipment = a[1].name, eq
    end
  end
  if p.vehicle then d.vehicle = p.vehicle.name end
  local s = p.selected or (p.opened_gui_type == defines.gui_type.entity and p.opened)
  if s and s.valid then d.pointing_at = { name = s.name, at = xy(s.position), planet = s.surface.name } end
  out.player = d
end
out.planets = {}
local SKIP = { ["transport-belt"] = true, pipe = true, ["pipe-to-ground"] = true, character = true, ["entity-ghost"] = true,
  ["tile-ghost"] = true, ["straight-rail"] = true, ["curved-rail-a"] = true, ["curved-rail-b"] = true,
  ["half-diagonal-rail"] = true, ["underground-belt"] = true }
local FL = defines.flow_precision_index
for _, s in pairs(SURFACES()) do
  local ents = s.find_entities_filtered { force = F }
  if #ents > 0 or s == here then
    local d = { buildings = {}, turrets = nil }
    local kinds, stock, tur, dry, nets = {}, {}, {}, {}, {}
    for _, e in pairs(ents) do
      local t = e.type
      if not SKIP[t] then kinds[e.name] = (kinds[e.name] or 0) + 1 end
      if t == "container" or t == "logistic-container" or t == "cargo-landing-pad" or t == "space-platform-hub" then
        local inv = e.get_output_inventory()
        for _, it in pairs(inv and inv.get_contents() or {}) do stock[it.name] = (stock[it.name] or 0) + it.count end
      elseif t:find("turret", 1, true) then
        tur[e.name] = (tur[e.name] or 0) + 1
        local a = t == "ammo-turret" and e.get_inventory(I.turret_ammo)
        if a and a.is_empty() then dry[e.name] = (dry[e.name] or 0) + 1 end
      elseif t == "electric-pole" then
        local id = e.electric_network_id
        if id then local r = nets[id] or { poles = 0, pole = e } r.poles = r.poles + 1 nets[id] = r end
      end
    end
    d.buildings = top(kinds, 45)
    d.in_chests, d.more_kinds_in_chests = top(stock, 60)
    if not empty(tur) then d.turrets, d.turrets_without_ammo = tur, dry end
    -- the biggest power networks: made and wanted now
    local nl = {}
    for _, r in pairs(nets) do nl[#nl + 1] = r end
    table.sort(nl, function(a, b) return a.poles > b.poles end)
    d.power = {}
    for i = 1, math.min(#nl, 3) do
      local st = nl[i].pole.electric_network_statistics
      local made, used = 0, 0
      for n in pairs(st.output_counts) do made = made + st.get_flow_count { name = n, category = "output", precision_index = FL.five_seconds } end
      for n in pairs(st.input_counts) do used = used + st.get_flow_count { name = n, category = "input", precision_index = FL.five_seconds } end
      d.power[i] = { poles = nl[i].poles, near = xy(nl[i].pole.position), made_kw = math.floor(made * 60 / 1000), used_kw = math.floor(used * 60 / 1000) }
    end
    local pol = try(function() return s.pollutant_type and s.pollutant_type.name end)
    if pol then d.pollution = { kind = pol, total = math.floor(s.get_total_pollution()) } end
    if s.planet then
      d.enemy_evolution_pct = math.floor(100 * game.forces.enemy.get_evolution_factor(s))
      local from = (s == here and p.physical_position) or { x = 0, y = 0 }
      local near = try(s.find_nearest_enemy, { position = from, max_distance = 300, force = F })
      d.nearest_enemy = near and { name = near.name, at = xy(near.position),
        tiles_away = math.floor(math.sqrt((near.position.x - from.x) ^ 2 + (near.position.y - from.y) ^ 2)) } or "none within 300 tiles"
    end
    out.planets[s.name] = d
  end
end
return out
"""

# Flow per minute of items and fluids on one surface: now against the longer run.
FLOWS = r"""
local s = game.surfaces[A.planet] if not s then error("no planet or platform " .. tostring(A.planet), 0) end
local FL = defines.flow_precision_index
local spans = { { "min1", FL.one_minute }, { "min10", FL.ten_minutes }, { "hour1", FL.one_hour }, { "hour10", FL.ten_hours } }
local want
if A.items and #A.items > 0 then want = {} for _, n in pairs(A.items) do want[n] = true end end
local rows = {}
for _, st in pairs { F.get_item_production_statistics(s), F.get_fluid_production_statistics(s) } do
  for side, cat in pairs { made = "input", used = "output" } do
    for n, total in pairs(st[cat .. "_counts"]) do
      if not want or want[n] then
        local r = rows[n] or { item = n, weight = 0 }
        rows[n] = r
        local f = {}
        for _, sp in ipairs(spans) do f[sp[1]] = math.floor(10 * st.get_flow_count { name = n, category = cat, precision_index = sp[2] } + 0.5) / 10 end
        f.all_time = math.floor(total)
        r[side] = f
        r.weight = r.weight + f.min1 * 4 + f.min10 * 2 + f.hour1
      end
    end
  end
end
local l = {}
for _, r in pairs(rows) do l[#l + 1] = r end
table.sort(l, function(a, b) if a.weight ~= b.weight then return a.weight > b.weight end return a.item < b.item end)
local out = {}
for i = 1, math.min(#l, A.limit or 40) do l[i].weight = nil out[i] = l[i] end
return { per_minute = out, not_shown = math.max(0, #l - #out) }
"""

# Everything that matters around one spot: machines with contents and freshness, belts by what they carry.
LOOK = r"""
local s = game.surfaces[A.planet] if not s then error("no planet or platform " .. tostring(A.planet), 0) end
local r = math.min(A.radius or 20, 48)
local I = defines.inventory
local area = { { A.x - r, A.y - r }, { A.x + r, A.y + r } }
local out = { machines = {}, chests = {}, belts = {}, inserters = {}, other = {} }
local more = 0
local function modules(e)
  local m = e.get_module_inventory and e.get_module_inventory()
  local c = m and inv_of(m)
  return c and not empty(c) and c or nil
end
local belts, ins = {}, {}
for _, e in pairs(s.find_entities_filtered { area = area, force = F }) do
  local t, st = e.type, STATUS[try(function() return e.status end) or -1]
  if t == "assembling-machine" or t == "furnace" or t == "lab" or t == "rocket-silo" or t == "mining-drill" or t == "agricultural-tower"
      or t == "boiler" or t == "reactor" or t == "generator" then
    if #out.machines < 70 then
      local d = { name = e.name, at = xy(e.position), status = st }
      if t == "assembling-machine" or t == "furnace" or t == "rocket-silo" then
        local rc = try(function() return e.get_recipe() end)
        d.recipe = rc and rc.name
        if t == "furnace" and not rc then
          d.last_recipe = try(function() local v = e.previous_recipe return v and (v.name.name or v.name) end)
        end
        d.input = inv_of(e.get_inventory(I.crafter_input))
        d.output = inv_of(e.get_output_inventory())
        d.trash = inv_of(try(function() return e.get_inventory(I.crafter_trash) end))
        d.productivity_pct = math.floor(100 * (try(function() return e.productivity_bonus end) or 0))
        d.speed = math.floor(100 * (try(function() return e.crafting_speed end) or 0)) / 100
        d.crafted = e.products_finished
      elseif t == "lab" then d.input = inv_of(e.get_inventory(I.lab_input))
      elseif t == "mining-drill" then d.mining = e.mining_target and e.mining_target.name
      else d.contents = inv_of(try(function() return e.get_output_inventory() end)) end
      if e.burner then
        d.fuel = inv_of(e.get_fuel_inventory())
        if empty(d.fuel) then d.fuel = "none" end
        d.fuel_kinds = {}
        for c in pairs(e.burner.fuel_categories or {}) do d.fuel_kinds[#d.fuel_kinds + 1] = c end
      end
      local fl = try(function() return e.get_fluid_contents() end)
      if fl and not empty(fl) then d.fluids = {} for k, v in pairs(fl) do d.fluids[k] = math.floor(v) end end
      d.modules = modules(e)
      for _, k in pairs { "input", "output", "trash", "contents" } do if d[k] and empty(d[k]) then d[k] = nil end end
      if d.productivity_pct == 0 then d.productivity_pct = nil end
      out.machines[#out.machines + 1] = d
    else more = more + 1 end
  elseif t == "container" or t == "logistic-container" then
    if #out.chests < 30 then out.chests[#out.chests + 1] = { name = e.name, at = xy(e.position), holds = inv_of(e.get_output_inventory()) } end
  elseif t == "transport-belt" or t == "underground-belt" or t == "splitter" then
    local l1 = try(function() return e.get_transport_line(1) end)
    local id = l1 and try(function() return e.unit_number end)
    -- by 16-tile cell: where on the way the goods get old
    local key = math.floor(e.position.x / 16) .. "," .. math.floor(e.position.y / 16)
    local b = belts[key] or { at = xy(e.position), tiles = 0, kinds = {}, items = {} }
    belts[key] = b
    b.tiles, b.kinds[e.name] = b.tiles + 1, true
    for i = 1, (id and e.get_max_transport_line_index() or 0) do
      for _, it in pairs(e.get_transport_line(i).get_detailed_contents()) do
        local k = it.stack
        if k.valid_for_read then add_stack(b.items, k.name, k.count, try(function() return k.spoil_percent end)) end
      end
    end
  elseif t == "inserter" then
    local hold = e.held_stack.valid_for_read and e.held_stack.name or nil
    local filters = {}
    for i = 1, e.filter_slot_count do
      local f = try(function() return e.get_filter(i) end)
      if f then filters[#filters + 1] = type(f) == "table" and (f.name or "?") or f end
    end
    local pt, dt = e.pickup_target, e.drop_target
    local spoil = try(function() return e.inserter_spoil_priority end)
    local cb = try(function() return e.get_control_behavior() end)
    if #out.inserters < 90 then
      out.inserters[#out.inserters + 1] = { name = e.name, at = xy(e.position), status = st, holding = hold,
        filters = #filters > 0 and filters or nil, filter_mode = #filters > 0 and e.inserter_filter_mode or nil,
        takes_first = spoil and spoil ~= "none" and spoil or nil,
        circuit = cb and (cb.circuit_enable_disable or cb.connect_to_logistic_network) and "enabled by a condition" or nil,
        from = pt and (pt.name .. " " .. serpent.line(xy(pt.position))) or "ground", to = dt and (dt.name .. " " .. serpent.line(xy(dt.position))) or "ground" }
    end
  elseif t ~= "pipe" and t ~= "pipe-to-ground" and t ~= "character" then
    out.other[e.name] = (out.other[e.name] or 0) + 1
  end
end
for _, b in pairs(belts) do
  local k = {} for n in pairs(b.kinds) do k[#k + 1] = n end
  b.kinds, b.items = k, flat(b.items)
  out.belts[#out.belts + 1] = b
end
table.sort(out.belts, function(a, b) return a.tiles > b.tiles end)
for i = #out.belts, 31, -1 do out.belts[i] = nil end
if more > 0 then out.more_machines = more end
return out
"""

# Where the machines with one recipe (or of one kind) are, with their states: the way to a place to look at.
MACHINES = r"""
local out = {}
local w = A.name
for _, s in pairs(SURFACES()) do
  if not A.planet or s.name == A.planet then
    for _, e in pairs(s.find_entities_filtered { force = F, type = { "assembling-machine", "furnace", "lab", "mining-drill",
        "agricultural-tower", "rocket-silo", "boiler", "generator", "reactor", "roboport", "container", "logistic-container", "beacon" } }) do
      local rc = try(function() local v = e.get_recipe() return v and v.name end)
      local makes = rc == w or e.name == w
      if not makes and rc then
        for _, pr in pairs(prototypes.recipe[rc].products) do if pr.name == w then makes = true end end
      end
      if makes then
        local r = { planet = s.name, name = e.name, recipe = rc, at = xy(e.position), status = STATUS[try(function() return e.status end) or -1] }
        if #out < 60 then out[#out + 1] = r end
      end
    end
  end
end
return { found = out }
"""

STORED = r"""
local out = { places = {}, total = 0 }
local proto = prototypes.item[A.item]
if not proto then
  local like = {}
  for n in pairs(prototypes.item) do if n:find(A.item, 1, true) and #like < 15 then like[#like + 1] = n end end
  return { error = "no item with that name", similar = like }
end
for _, s in pairs(SURFACES()) do
  for _, e in pairs(s.find_entities_filtered { force = F, type = { "container", "logistic-container", "cargo-landing-pad",
      "space-platform-hub", "car", "cargo-wagon", "spider-vehicle", "assembling-machine", "furnace" } }) do
    local inv = try(function() return e.get_output_inventory() end)
    if e.type == "car" or e.type == "spider-vehicle" then inv = e.get_inventory(e.type == "car" and defines.inventory.car_trunk or defines.inventory.spider_trunk) end
    local n = inv and inv.get_item_count(A.item) or 0
    if n > 0 then
      out.total = out.total + n
      out.places[#out.places + 1] = { planet = s.name, name = e.name, at = xy(e.position), n = n }
    end
  end
end
table.sort(out.places, function(a, b) return a.n > b.n end)
for i = #out.places, 26, -1 do out.places[i] = nil end
return out
"""

# An item, recipe, building or technology as THIS game has it (mods and 2.1 changes included).
FACTS = r"""
local n, out = A.name, {}
local function parts(l)
  local o = {}
  for _, i in pairs(l or {}) do
    o[#o + 1] = { name = i.name, amount = i.amount or ((i.amount_min or 0) + (i.amount_max or 0)) / 2,
      probability = i.probability and i.probability < 1 and i.probability or nil }
  end
  return o
end
local function recipe(r)
  local cats, made = {}, {}
  for _, c in pairs(r.categories or { r.category }) do
    cats[#cats + 1] = c
    for m, e in pairs(prototypes.get_entity_filtered { { filter = "crafting-category", crafting_category = c } }) do
      if e.type ~= "character" and not e.hidden then made[m] = try(e.get_crafting_speed) or true end
    end
  end
  local cond = {}
  for _, c in pairs(try(function() return r.surface_conditions end) or {}) do cond[#cond + 1] = { property = c.property, min = c.min, max = c.max } end
  return { recipe = r.name, unlocked = F.recipes[r.name] and F.recipes[r.name].enabled or false, seconds = r.energy,
    needs = parts(r.ingredients), makes = parts(r.products), machines_and_speed = made, only_where = #cond > 0 and cond or nil }
end
local it = prototypes.item[n]
if it then
  local d = { stack = it.stack_size, places = it.place_result and it.place_result.name }
  local sp = try(function() return it.get_spoil_ticks() end)
  if sp and sp > 0 then
    d.spoils_after_minutes = math.floor(sp / 360) / 10
    d.spoils_into = try(function() return it.spoil_result and it.spoil_result.name end)
  end
  local fv = try(function() return it.fuel_value end)
  if fv and fv > 0 then
    d.fuel_mj = fv / 1e6
    d.fuel_kind = try(function() return it.fuel_category end) or try(function() return it.fuel_categories end)
  end
  out.item = d
end
local made_by, used_in = {}, {}
for rn, r in pairs(prototypes.recipe) do
  local hide = r.hidden or rn:find("recycling", 1, true) or rn:find("^empty%-.*barrel") or rn:find("barrel$")
  if rn == n then out.recipe = recipe(r) end
  if not hide then
    for _, p in pairs(r.products) do if p.name == n and rn ~= n and #made_by < 8 then made_by[#made_by + 1] = recipe(r) break end end
    for _, p in pairs(r.ingredients) do if p.name == n and #used_in < 40 then used_in[#used_in + 1] = rn break end end
  end
end
if #made_by > 0 then out.also_made_by = made_by end
if #used_in > 0 then out.used_in = used_in end
local e = prototypes.entity[n]
if e then
  local d = { kind = e.type, health = try(e.get_max_health), size = { e.tile_width, e.tile_height } }
  d.speed = try(e.get_crafting_speed) or try(function() return e.mining_speed end)
  d.module_slots = try(function() return e.module_inventory_size end)
  local u = try(e.get_max_energy_usage)
  if u and u > 0 then d.power_kw = math.floor(u * 60 / 1000) end
  if e.burner_prototype then
    d.fuel_kinds = {}
    for c in pairs(e.burner_prototype.fuel_categories) do d.fuel_kinds[#d.fuel_kinds + 1] = c end
  end
  out.building = d
end
local t = F.technologies[n]
if t then
  local pre, packs, gives = {}, {}, {}
  for pn, pt in pairs(t.prerequisites) do pre[pn] = pt.researched and "done" or "missing" end
  for _, i in pairs(t.research_unit_ingredients) do packs[i.name] = i.amount end
  for _, f in pairs(t.prototype.effects) do gives[#gives + 1] = f.recipe or f.type end
  out.technology = { researched = t.researched, needs = pre, packs_per_unit = packs, units = t.research_unit_count, unlocks = gives,
    trigger = try(function() return t.prototype.research_trigger and serpent.line(t.prototype.research_trigger, { comment = false }) end) }
end
if next(out) == nil then
  local like = {}
  for _, k in pairs { "item", "recipe", "entity", "technology", "fluid" } do
    for pn in pairs(prototypes[k]) do if pn:find(n, 1, true) and #like < 20 then like[#like + 1] = pn end end
  end
  return { error = "nothing with that internal name", similar = like }
end
return out
"""

NEXT_TECHS = r"""
local out = {}
for n, t in pairs(F.technologies) do
  if t.enabled and not t.researched then
    local ready = true
    for _, pre in pairs(t.prerequisites) do if not pre.researched then ready = false break end end
    if ready then
      local d = { units = t.research_unit_count, packs = {}, unlocks = {} }
      for _, i in pairs(t.research_unit_ingredients) do d.packs[#d.packs + 1] = i.name end
      for _, f in pairs(t.prototype.effects) do if f.recipe then d.unlocks[#d.unlocks + 1] = f.recipe end end
      local tr = try(function() return t.prototype.research_trigger end)
      if tr then d.packs, d.units, d.trigger = nil, nil, serpent.line(tr, { comment = false }) end
      out[n] = d
    end
  end
end
return out
"""

# Helmod's plans (the mod shares them over a remote interface). Its amounts are per `time` seconds and per block, and
# nested blocks multiply: count_deep has all of that in, so what comes out here is per minute for the whole plan.
HELMOD = r"""
if not remote.interfaces.helmod_interface then return { error = "Helmod isn't installed here" } end
local out = { plans = {} }
local function num(v) return tonumber(v) or 0 end
local function quality(v) return type(v) == "string" and v ~= "normal" and v or nil end
for id, m in pairs(remote.call("helmod_interface", "get_models")) do
  local per_min = 60 / math.max(num(m.time), 1)
  local root = m.block_root or {}
  local p = { id = tostring(id), owner = m.owner, makes = {}, takes = {}, recipes = {}, note = m.parameters and m.parameters.note,
    planet = m.location and m.location.name, power_mw = num(root.power_deep or root.power) / 1e6 }
  local n = num(root.count_deep) > 0 and num(root.count_deep) or 1
  for _, x in pairs(root.products or {}) do
    if num(x.amount) > 1e-6 then p.makes[x.name] = num(x.amount) * n * per_min end
  end
  for _, x in pairs(root.ingredients or {}) do
    if num(x.amount) > 1e-6 then p.takes[x.name] = num(x.amount) * n * per_min end
  end
  local function walk(block, depth)
    local kids = {}
    for _, c in pairs(block.children or {}) do kids[#kids + 1] = c end
    table.sort(kids, function(a, b) return num(a.index) < num(b.index) end)
    for _, c in ipairs(kids) do
      if c.children then
        if depth < 6 then walk(c, depth + 1) end
      elseif #p.recipes < 80 then
        local f = c.factory or {}
        local r = { recipe = c.name, kind = c.type ~= "recipe" and c.type or nil, machine = f.name, quality = quality(f.quality),
          machines = num(f.count_deep or f.count), power_mw = num(c.power_deep or c.power) / 1e6, modules = {}, beacons = {} }
        for _, x in pairs(f.modules or {}) do r.modules[tostring(x.name)] = num(x.amount) end
        for _, b in pairs(c.beacons or {}) do
          if num(b.count_deep or b.count) > 0 then r.beacons[tostring(b.name)] = num(b.count_deep or b.count) end
        end
        if A.plan and (tostring(id) == A.plan or root.name == A.plan) then
          local d = try(remote.call, "helmod_interface", "get_recipe", c)
          if d then
            r.makes, r.takes = {}, {}
            for _, x in pairs(d.products or {}) do r.makes[x.name] = num(x.count_deep) * per_min end
            for _, x in pairs(d.ingredients or {}) do r.takes[x.name] = num(x.count_deep) * per_min end
          end
        end
        p.recipes[#p.recipes + 1] = r
      end
    end
  end
  if A.plan and (tostring(id) == A.plan or root.name == A.plan) then
    walk(root, 0)
    out.plan = p
  else
    p.recipes = nil
  end
  out.plans[#out.plans + 1] = { id = p.id, owner = p.owner, main = root.name, makes = p.makes, takes = p.takes, planet = p.planet }
end
if A.plan then
  if not out.plan then return { error = "no plan " .. A.plan, plans = out.plans } end
  -- how much of an item one belt of each kind carries, to see what needs more than one
  local belts = {}
  for name, proto in pairs(prototypes.get_entity_filtered { { filter = "type", type = "transport-belt" } }) do
    belts[name] = proto.belt_speed * 480 * 60
  end
  -- machines and modules it calls for that can't be made yet
  local locked = {}
  local function need(name)
    if name and prototypes.item[name] and not locked[name] then
      local r = F.recipes[name]
      if r and not r.enabled then locked[name] = true end
    end
  end
  for _, r in ipairs(out.plan.recipes) do
    need(r.machine)
    for x in pairs(r.modules) do need(x) end
    local rec = F.recipes[r.recipe]
    if rec and not rec.enabled then locked["recipe " .. r.recipe] = true end
  end
  local l = {}
  for x in pairs(locked) do l[#l + 1] = x end
  return { plan = out.plan, items_per_min_on_a_full_belt = belts, not_researched_yet = #l > 0 and l or "nothing: all of it is researched", belt_stack_bonus = F.belt_stack_size_bonus }
end
return out
"""

# The ground around a spot as cells of 4x4 tiles, for finding room.
GROUND = r"""
local s = game.surfaces[A.planet]
if not s then return { error = "no surface " .. tostring(A.planet) } end
local C, R = 4, math.max(16, math.min(tonumber(A.radius) or 48, 80))
local x0, y0 = math.floor((A.x - R) / C) * C, math.floor((A.y - R) / C) * C
local n, rows = math.ceil(2 * R / C), {}
for j = 0, n - 1 do
  local row = {}
  for i = 0, n - 1 do
    local x, y = x0 + i * C, y0 + j * C
    local area = { { x, y }, { x + C, y + C } }
    local c = "."
    if not F.is_chunk_charted(s, { math.floor(x / 32), math.floor(y / 32) }) then c = "?"
    elseif s.count_tiles_filtered { area = area, collision_mask = "water_tile", limit = 1 } > 0 then c = "~"
    elseif s.count_entities_filtered { area = area, type = "cliff", limit = 1 } > 0 then c = "#"
    elseif s.count_entities_filtered { area = area, force = F } > s.count_entities_filtered { area = area, force = F,
      type = { "character", "logistic-robot", "construction-robot" } } then c = "B"
    elseif s.count_entities_filtered { area = area, type = "resource", limit = 1 } > 0 then c = "o"
    elseif s.count_entities_filtered { area = area, type = { "tree", "plant" }, limit = 1 } > 0 then c = "t" end
    row[#row + 1] = c
  end
  rows[#rows + 1] = table.concat(row)
end
return { x0 = x0, y0 = y0, cell = C, rows = rows }
"""


def ground_words(g: dict, x: float, y: float, w: int = 0, h: int = 0) -> str:
    """The map with its scale, and the nearest free w x h spots."""
    if g.get("error"):
        return g["error"]
    c, rows = g["cell"], g["rows"]
    out = [f"Each letter is {c}x{c} tiles; the first row starts at x={g['x0']}, y={g['y0']} (y grows downwards, to the south).",
           ". free   t trees (can be cleared)   B buildings or belts   ~ water   # cliff   o ore   ? not seen yet"]
    out += [f"{g['y0'] + i * c:>6} {r}" for i, r in enumerate(rows)]
    if w > 0 and h > 0:
        cw, ch, spots = -(-w // c), -(-h // c), []
        for j in range(len(rows) - ch + 1):
            for i in range(len(rows[0]) - cw + 1):
                if all(set(rows[j + k][i:i + cw]) <= {".", "t"} for k in range(ch)):
                    sx, sy = g["x0"] + i * c, g["y0"] + j * c
                    spots.append((abs(sx + w / 2 - x) + abs(sy + h / 2 - y), sx, sy))
        near: list[tuple] = []
        for s in sorted(spots):
            if all(abs(s[1] - n[1]) >= w / 2 or abs(s[2] - n[2]) >= h / 2 for n in near):
                near.append(s)
            if len(near) == 4:
                break
        out.append(f"Free for {w}x{h}: " + ("; ".join(f"x {a}..{a + w}, y {b}..{b + h}" for _, a, b in near) if near
                                            else "nowhere on this map"))
    return "\n".join(out)


def code(snippet: str, args: dict) -> str:
    """The Lua to run: the arguments as a JSON string literal, parsed in the game, so no argument can become code."""
    lit = json.dumps(args, ensure_ascii=True, separators=(",", ":"))
    lit = lit.replace("\\", "\\\\").replace("'", "\\'")
    return f"local A = helpers.json_to_table('{lit}')\n{COMMON}\n{snippet}"


def tidy(v):
    """Lua's empty tables and long floats made readable (a reply is JSON straight from the game)."""
    if isinstance(v, float):
        return int(v) if v.is_integer() else round(v, 2)
    if isinstance(v, dict):
        return {k: t for k, x in v.items() if (t := tidy(x)) not in ({}, [])}
    if isinstance(v, list):
        return [tidy(x) for x in v]
    return v


def grouped(machines: list[dict], keep: int = 3) -> list[dict]:
    """A column of 48 furnaces in the same state as 3 of them in full and the positions of the rest."""
    rows: dict[tuple, list[dict]] = {}
    for m in machines:
        rows.setdefault((m.get("name"), m.get("recipe") or m.get("last_recipe"), m.get("status")), []).append(m)
    out = []
    for ms in rows.values():
        if len(ms) <= keep + 2:
            out += ms
            continue
        out += ms[:keep]
        out.append({"same_as_above": len(ms) - keep, "at": [m["at"] for m in ms[keep:]]})
    return out


async def look(game, snippet: str, **args):
    return tidy(await game.eval(code(snippet, args)))
