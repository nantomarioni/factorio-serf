-- The test bench: a design runs for real on a surface nobody plays on, and what it makes is measured. It belongs to a
-- force of its own that knows what the player's knows, so nothing it makes or uses counts for the real game. What the
-- belts, chests and pipes would bring comes from the script, what leaves is counted and taken away.
-- storage.benches[key] = { surface, str, name, ins, outs, ... } (key: "p<player index>" or a serf's name)
local sandbox = require("scripts.sandbox")
local util = require("scripts.util")

local bench = {}
local FORCE = "serf-bench"
local AT = { [0] = { 0, -1 }, [4] = { 1, 0 }, [8] = { 0, 1 }, [12] = { -1, 0 } }
local SIDE = { [0] = "north", [4] = "east", [8] = "south", [12] = "west" }
local BELTS = { "transport-belt", "underground-belt", "splitter" }
local TRANSPORT = { ["transport-belt"] = true, ["underground-belt"] = true, splitter = true }
local MAKERS = { ["assembling-machine"] = true, furnace = true, ["rocket-silo"] = true }
local LONGEST = 10 * 3600  -- ticks: a test nobody stops ends by itself
local EVERY = 300          -- a snapshot of the counts every 5 s
local WINDOW = 12          -- rates over the last 12 of them: a minute

function bench.of(key) return storage.benches and storage.benches[key] end

---------------------------------------------------------------------- its force
local function force_like(f)
  local b = game.forces[FORCE] or game.create_force(FORCE)
  for _, o in pairs { f, b } do o.set_friend(o == f and b or f, true) end
  b.share_chart = true
  for name, r in pairs(f.recipes) do
    local x = b.recipes[name]
    if x then
      if x.enabled ~= r.enabled then x.enabled = r.enabled end
      if x.productivity_bonus ~= r.productivity_bonus then x.productivity_bonus = r.productivity_bonus end
    end
  end
  for _, k in ipairs { "belt_stack_size_bonus", "inserter_stack_size_bonus", "bulk_inserter_capacity_bonus", "mining_drill_productivity_bonus" } do
    b[k] = f[k]
  end
  return b
end

---------------------------------------------------------------------- what the design is
local function tile(x, y) return math.floor(x) .. "," .. math.floor(y) end

local function tiles_of(e)
  local x, y = e.position.x, e.position.y
  if e.type ~= "splitter" then return { { math.floor(x), math.floor(y) } } end
  local dx, dy = 0.5, 0
  if e.direction % 8 == 4 then dx, dy = 0, 0.5 end
  return { { math.floor(x - dx), math.floor(y - dy) }, { math.floor(x + dx), math.floor(y + dy) } }
end

local function wants_of(e)  -- what a machine takes, in the order of its recipe
  local out = {}
  if e.type == "lab" then
    for _, n in ipairs(e.prototype.lab_inputs) do out[#out + 1] = n end
    return out
  end
  local r = MAKERS[e.type] and e.get_recipe()
  for _, i in pairs(r and r.ingredients or {}) do if i.type == "item" then out[#out + 1] = i.name end end
  return out
end

local function fuel_of(e)
  local b = e.burner
  if not b then return end
  if b.fuel_categories.chemical then return "coal" end
  for cat in pairs(b.fuel_categories) do
    for name in pairs(prototypes.get_item_filtered { { filter = "fuel-category", ["fuel-category"] = cat } }) do return name end
  end
end

local function makes_of(e)
  local out = {}
  local r = MAKERS[e.type] and e.get_recipe()
  for _, i in pairs(r and r.products or {}) do if i.type == "item" then out[i.name] = true end end
  return out
end

-- Its belts as lines, its inserters by what they join, what comes in where and what leaves.
local function study(b)
  local s, f = b.surface, b.force
  local belts, at, solid = {}, {}, {}
  for _, e in ipairs(s.find_entities_filtered { type = BELTS, force = f }) do
    belts[#belts + 1] = e
    for _, t in ipairs(tiles_of(e)) do at[t[1] .. "," .. t[2]] = #belts end
  end
  for _, e in pairs(s.find_entities_filtered { force = f }) do
    if MAKERS[e.type] or e.type == "lab" or e.type == "container" or e.type == "logistic-container" or e.type == "boiler"
        or e.type == "beacon" then
      local x = e.bounding_box
      for i = math.floor(x.left_top.x + 0.05), math.floor(x.right_bottom.x - 0.05) do
        for j = math.floor(x.left_top.y + 0.05), math.floor(x.right_bottom.y - 0.05) do solid[i .. "," .. j] = e end
      end
    end
  end
  local nxt, prev, fed, front = {}, {}, {}, {}
  for i in ipairs(belts) do nxt[i], prev[i] = {}, {} end
  local function link(i, j, t)
    nxt[i][j], prev[j][i] = true, true
    fed[t] = true
  end
  for i, e in ipairs(belts) do
    local v = AT[e.direction]
    if e.type == "underground-belt" and e.belt_to_ground_type == "input" then
      local other = e.underground_belt_neighbour
      if other then local t = tiles_of(other)[1] link(i, at[t[1] .. "," .. t[2]], t[1] .. "," .. t[2]) end
    else
      for _, t in ipairs(tiles_of(e)) do
        local k = (t[1] + v[1]) .. "," .. (t[2] + v[2])
        local j = at[k]
        if j and (belts[j].direction - e.direction) % 16 ~= 8 then link(i, j, k) else front[#front + 1] = { i, t } end
      end
    end
  end
  local function reach(i, links)
    local seen, todo = { [i] = true }, { i }
    while #todo > 0 do
      for j in pairs(links[table.remove(todo)]) do if not seen[j] then seen[j] = true todo[#todo + 1] = j end end
    end
    return seen
  end
  local arms = {}
  for _, e in ipairs(s.find_entities_filtered { type = "inserter", force = f }) do
    local p, d = e.pickup_position, e.drop_position
    local only
    if e.use_filters then
      only = {}
      for i = 1, e.filter_slot_count do
        local x = e.get_filter(i)
        if x then only[type(x) == "string" and x or type(x.name) == "string" and x.name or x.name.name] = true end
      end
      if e.inserter_filter_mode == "blacklist" or not next(only) then only = nil end
    end
    arms[#arms + 1] = { from = at[tile(p.x, p.y)], to = at[tile(d.x, d.y)], src = solid[tile(p.x, p.y)], dst = solid[tile(d.x, d.y)], only = only }
  end
  local drops, picks, given, taken = {}, {}, {}, {}
  for _, a in ipairs(arms) do
    if a.to then drops[a.to] = true end
    if a.from then picks[a.from] = true end
    if a.dst then given[a.dst.unit_number] = true end
    if a.src then taken[a.src.unit_number] = true end
  end
  for _, e in ipairs(s.find_entities_filtered { type = "mining-drill", force = f }) do
    local j = at[tile(e.drop_position.x, e.drop_position.y)]
    if j then drops[j] = true end
  end
  local function meets(a, b2) for k in pairs(a) do if b2[k] then return true end end return false end

  b.ins, b.outs, b.chests, b.sinks = {}, {}, {}, {}
  for i, e in ipairs(belts) do
    if not (e.type == "underground-belt" and e.belt_to_ground_type == "output") and not next(prev[i]) and not drops[i] then
      local down = reach(i, nxt)
      if not meets(down, drops) or meets(down, picks) then
        -- what the machines along it want, less what the design itself puts there
        local want, seen, own = {}, {}, {}
        for _, a in ipairs(arms) do
          if a.to and down[a.to] and a.src then for n in pairs(makes_of(a.src)) do own[n] = true end end
        end
        for _, a in ipairs(arms) do
          if a.from and down[a.from] and a.dst then
            local list = wants_of(a.dst)
            for _, n in ipairs(list) do
              if not seen[n] and not own[n] and (not a.only or a.only[n]) then seen[n] = true want[#want + 1] = n end
            end
          end
        end
        for _, t in ipairs(tiles_of(e)) do
          if not fed[t[1] .. "," .. t[2]] then
            b.ins[#b.ins + 1] = { x = t[1] + 0.5, y = t[2] + 0.5, dir = e.direction, name = e.name, want = want, items = {}, n = 0 }
          end
        end
      end
    end
  end
  for _, x in ipairs(front) do
    local i, t, v = x[1], x[2], AT[belts[x[1]].direction]
    local k = (t[1] + v[1]) .. "," .. (t[2] + v[2])
    if not at[k] and not solid[k] then
      local up = reach(i, prev)
      if not meets(up, picks) or meets(up, drops) then
        b.outs[#b.outs + 1] = { x = t[1] + 0.5, y = t[2] + 0.5, dir = belts[i].direction, name = belts[i].name }
      end
    end
  end
  for _, e in ipairs(s.find_entities_filtered { type = { "container", "logistic-container" }, force = f }) do
    local u = e.unit_number
    if taken[u] and not given[u] then
      local want, seen = {}, {}
      for _, a in ipairs(arms) do
        if a.src == e then
          for _, n in ipairs(a.dst and wants_of(a.dst) or {}) do
            if not seen[n] and (not a.only or a.only[n]) then seen[n] = true want[#want + 1] = n end
          end
          for n in pairs(a.only or {}) do if not seen[n] then seen[n] = true want[#want + 1] = n end end
        end
      end
      b.ins[#b.ins + 1] = { chest = e, x = e.position.x, y = e.position.y, name = e.name, want = want, items = {}, n = 0 }
    elseif given[u] and not taken[u] then
      b.sinks[#b.sinks + 1] = { e = e, x = e.position.x, y = e.position.y }
    end
  end
  -- Which way in brings what: the item fewest others bring yet, two at most (one per lane). A way in left with nothing
  -- brings what its machines take most of.
  local brought = {}
  table.sort(b.ins, function(p, q)
    if #p.want ~= #q.want then return #p.want < #q.want end
    if p.y ~= q.y then return p.y < q.y end
    return p.x < q.x
  end)
  for _, w in ipairs(b.ins) do
    for _, n in ipairs(w.want) do
      if not brought[n] and #w.items < 2 then
        local elsewhere = 0
        for _, o in ipairs(b.ins) do if o ~= w and #o.items == 0 then for _, m in ipairs(o.want) do if m == n then elsewhere = elsewhere + 1 end end end end
        if #w.items == 0 or elsewhere == 0 then w.items[#w.items + 1] = n brought[n] = true end
      end
    end
  end
  for _, w in ipairs(b.ins) do
    if #w.items == 0 then w.items[1] = w.want[1] or (not w.chest and "iron-plate") or nil w.guess = #w.want == 0 end
    if not w.chest and #w.items == 1 then w.items[2] = w.items[1] end
  end
  table.sort(b.ins, function(p, q) if p.y ~= q.y then return p.y < q.y end return p.x < q.x end)
end

-- The fluids that must come from outside, and those that must go: one entry per pipe network (or loose machine).
local function pipes(b)
  local nets = {}
  local function net(key, e, i, seg)
    nets[key] = nets[key] or { e = e, i = i, seg = seg, need = {}, give = {} }
    return nets[key]
  end
  for _, e in ipairs(b.surface.find_entities_filtered { force = b.force }) do
    local r = MAKERS[e.type] and e.get_recipe()
    if e.type == "offshore-pump" then
      local ok, seg = pcall(e.get_fluid_segment_id, 1)
      local fl = e.get_fluid_source_fluid()
      if ok and seg and fl then net("s" .. seg, e, 1, true).give[type(fl) == "string" and fl or fl.name] = true end
    elseif (r or e.type == "boiler" or e.type == "generator") and e.fluids_count > 0 then
      local list = { input = {}, output = {} }
      for _, x in pairs(r and r.ingredients or {}) do if x.type == "fluid" then list.input[#list.input + 1] = x.name end end
      for _, x in pairs(r and r.products or {}) do if x.type == "fluid" then list.output[#list.output + 1] = x.name end end
      for i = 1, e.fluids_count do
        local ok, conns = pcall(e.get_fluid_box_pipe_connections, i)
        local okp, proto = pcall(e.get_fluid_box_prototype, i)
        if okp and proto and not proto.object_name then proto = proto[1] end
        if ok and okp and proto then
          local way = proto.production_type
          local okf, flt = pcall(e.get_fluid_filter, i)
          flt = okf and flt and (type(flt) == "string" and flt or type(flt.name) == "string" and flt.name or flt.name.name)
          local fluid = flt or (proto.filter and proto.filter.name) or (list[way] and table.remove(list[way], 1))
          if fluid and (way == "input" or way == "output" or way == "input-output") then
            local where
            for _, c in pairs(conns) do
              if c.target then
                local o, k = c.target, c.target_fluidbox_index or 1
                local okn, seg = pcall(o.get_fluid_segment_id, k)
                if okn and seg then where = net("s" .. seg, o, k, true)
                else
                  local a, z = e.unit_number .. ":" .. i, o.unit_number .. ":" .. k
                  where = net(a < z and a .. "=" .. z or z .. "=" .. a, e, i)
                end
                break
              end
            end
            where = where or net("e" .. e.unit_number .. ":" .. i, e, i)
            if way == "output" then where.give[fluid] = true else where.need[fluid] = true end
          end
        end
      end
    end
  end
  b.pipes = {}
  for _, x in pairs(nets) do
    local need, give = next(x.need), next(x.give)
    if need and not x.give[need] then
      b.pipes[#b.pipes + 1] = { e = x.e, i = x.i, seg = x.seg, fluid = need, way = "in", x = x.e.position.x, y = x.e.position.y, n = 0 }
    elseif give and not x.need[give] and x.e.type ~= "offshore-pump" then
      b.pipes[#b.pipes + 1] = { e = x.e, i = x.i, seg = x.seg, fluid = give, way = "out", x = x.e.position.x, y = x.e.position.y, n = 0 }
    end
  end
end

---------------------------------------------------------------------- setting it up
local function extent(b)
  local x1, y1, x2, y2
  for _, e in pairs(b.surface.find_entities_filtered { force = b.force }) do
    local q = e.bounding_box
    x1, y1 = math.min(x1 or 1e9, q.left_top.x), math.min(y1 or 1e9, q.left_top.y)
    x2, y2 = math.max(x2 or -1e9, q.right_bottom.x), math.max(y2 or -1e9, q.right_bottom.y)
  end
  return x1 or 0, y1 or 0, x2 or 0, y2 or 0
end

local function build(b)
  local s = b.surface
  sandbox.fresh(s, b.str, b.force, b.land)
  b.box = { extent(b) }
  study(b)
  pipes(b)
end

-- Puts a design on the bench: what comes in where is guessed from its recipes, and can be changed (bench.bring).
-- land: the ground it was drawn on (sandbox.land).
function bench.load(key, str, name, like, f, land)
  local i = sandbox.info(str)
  if i.n == 0 then error("there's nothing to test", 0) end
  if i.n > 4000 then error("that one is too big to test (" .. i.n .. " pieces)", 0) end
  for n in pairs(i.by_name) do
    if n:find("rail") or n == "train-stop" then error("a design with rails can't be tested: there are no trains here", 0) end
  end
  storage.benches = storage.benches or {}
  local b = { key = key, str = str, name = name, n = i.n, land = land, force = force_like(f), surface = sandbox.test_ground(key, like) }
  storage.benches[key] = b
  build(b)
  return b
end

function bench.bring(b, i, slot, item)
  local w = b.ins[i]
  if not w then error("there's no way in " .. tostring(i), 0) end
  if item and not prototypes.item[item] then error("there's no item " .. tostring(item), 0) end
  w.items[slot] = item
  w.guess = nil
end

local function power(b)
  local s, seen, hub = b.surface, {}, nil
  local COPPER = defines.wire_connector_id.pole_copper
  b.grids = 0
  for _, p in ipairs(s.find_entities_filtered { type = "electric-pole", force = b.force }) do
    if not seen[p.electric_network_id] then
      seen[p.electric_network_id] = true
      b.grids = b.grids + 1
      if not hub then
        local x, y = b.box[1] - 12, b.box[2] - 12
        local e = s.create_entity { name = "electric-energy-interface", position = { x, y }, force = b.force }
        e.electric_buffer_size, e.power_production = 1e10, 1e10
        hub = s.create_entity { name = "medium-electric-pole", position = { x + 2.5, y + 0.5 }, force = b.force, auto_connect = false }
        b.supply = { e, hub }
      end
    end
  end
  if not hub then return end
  -- one pole of each grid is joined to it (after counting: joining changes the ids)
  local first = {}
  for _, p in ipairs(s.find_entities_filtered { type = "electric-pole", force = b.force }) do
    if p ~= hub and not first[p.electric_network_id] then first[p.electric_network_id] = p end
  end
  for _, p in pairs(first) do
    p.get_wire_connector(COPPER, true).connect_to(hub.get_wire_connector(COPPER, true), false, defines.wire_origin.script)
  end
end

local function best_belt()
  local best, speed = "transport-belt", 0
  for name, p in pairs(prototypes.get_entity_filtered { { filter = "type", type = "transport-belt" } }) do
    if p.belt_speed > speed and not p.hidden then best, speed = name, p.belt_speed end
  end
  return best
end

local function extra_belt(b, name, x, y, dir)
  local new = { name = name, position = { x, y }, direction = dir, force = b.force }
  if b.surface.count_entities_filtered { area = { { x - 0.4, y - 0.4 }, { x + 0.4, y + 0.4 } } } > 0 then return end
  return b.surface.can_place_entity(new) and b.surface.create_entity(new) or nil
end

local function belt_at(b, w)
  return b.surface.find_entities_filtered { type = BELTS, position = { w.x, w.y }, radius = 0.6, force = b.force }[1]
end

local function start_fuel(e)
  local fuel = fuel_of(e)
  local inv = fuel and e.get_fuel_inventory()
  if inv then inv.insert { name = fuel, count = math.min(5, prototypes.item[fuel].stack_size) } return fuel end
end

function bench.start(b)
  local items = {}
  for i, w in ipairs(b.ins) do items[i] = { w.items[1], w.items[2] } end
  if b.started then
    build(b)  -- from clean ground
    for i, w in ipairs(b.ins) do if items[i] then w.items = items[i] w.guess = nil end end
  end
  b.started, b.stopped, b.brought, b.left, b.snaps, b.state, b.notes = game.tick, nil, {}, {}, {}, {}, {}
  b.draining, b.stuck, b.dead = nil, nil, nil
  for _, w in ipairs(b.ins) do w.got, w.side = nil, nil end
  power(b)
  local fast = best_belt()
  for _, w in ipairs(b.ins) do
    if not w.chest then
      local v = AT[w.dir]
      w.feed = extra_belt(b, fast, w.x - v[1], w.y - v[2], w.dir) or belt_at(b, w)
    end
  end
  for _, o in ipairs(b.outs) do
    local v = AT[o.dir]
    o.belt = extra_belt(b, (o.name:gsub("underground%-belt", "transport-belt"):gsub("splitter", "transport-belt")), o.x + v[1], o.y + v[2], o.dir)
    if not o.belt then o.belt = belt_at(b, o) end
  end
  if b.surface.count_entities_filtered { type = "mining-drill", force = b.force } > 0 and not b.land then b.notes.ore = "its drills stand on ore put there for the test" end
  for _, e in ipairs(b.surface.find_entities_filtered { force = b.force }) do
    pcall(function() e.disabled_by_script = false end)
    local ok, fuel = pcall(start_fuel, e)
    if ok and fuel then b.notes.fuel = "burning machines got a little " .. fuel .. " to start with" end
  end
end

local function loose(b)  -- what lies on its belts
  local n = 0
  for _, e in ipairs(b.surface.find_entities_filtered { type = BELTS, force = b.force }) do
    for i = 1, e.get_max_transport_line_index() do n = n + e.get_transport_line(i).get_item_count() end
  end
  return n
end

local function rest(b)  -- machines off
  b.draining = nil
  b.stuck = loose(b)
  for _, e in ipairs(b.surface.find_entities_filtered { force = b.force }) do pcall(function() e.disabled_by_script = true end) end
end

-- Nothing comes in any more and the results stand; what's in it still runs out.
function bench.stop(b)
  if not b or not b.started or b.stopped then return end
  b.stopped, b.draining = game.tick, game.tick
  for _, w in ipairs(b.ins) do if w.chest and w.chest.valid then w.chest.get_inventory(defines.inventory.chest).clear() end end
end

-- Everything out of it at once; the results stay.
function bench.wipe(b)
  if not b.started then return end
  if not b.stopped then b.stopped = game.tick end
  for _, e in ipairs(b.surface.find_entities_filtered { force = b.force }) do
    if TRANSPORT[e.type] then
      for i = 1, e.get_max_transport_line_index() do e.get_transport_line(i).clear() end
    elseif e.type == "inserter" then
      e.held_stack.clear()
    elseif MAKERS[e.type] then
      e.crafting_progress = 0
      for _, inv in pairs { e.get_inventory(defines.inventory.crafter_input) or false, e.get_output_inventory() or false } do if inv then inv.clear() end end
    elseif e.type == "container" or e.type == "logistic-container" then
      e.get_inventory(defines.inventory.chest).clear()
    elseif e.type == "lab" then
      e.get_inventory(defines.inventory.lab_input).clear()
    end
    pcall(e.clear_fluid_inside)
  end
  rest(b)
end

function bench.clear(key)
  local b = bench.of(key)
  if not b then return end
  if b.surface.valid then sandbox.fresh(b.surface) end
  storage.benches[key] = nil
end

---------------------------------------------------------------------- running
local function count(t, name, n) t[name] = (t[name] or 0) + n end

-- The same, for one way in or out: by item, and by side of the belt (1 left, 2 right).
local function tally(o, name, n, side)
  o.got, o.side = o.got or {}, o.side or { 0, 0 }
  count(o.got, name, n)
  if side then o.side[side] = o.side[side] + n end
end

local function look(b)  -- once a second: what each machine is doing
  local names = {}
  for k, v in pairs(defines.entity_status) do names[v] = k end
  for _, e in ipairs(b.surface.find_entities_filtered { type = { "assembling-machine", "furnace", "lab", "mining-drill", "rocket-silo", "agricultural-tower" }, force = b.force }) do
    local r = MAKERS[e.type] and e.get_recipe()
    local what = r and r.name or e.type
    local st = names[e.status] or "?"
    local x = b.state[what] or { machines = {}, by = {} }
    b.state[what] = x
    x.machines[e.unit_number] = true
    count(x.by, st, 1)
    -- which ingredient it waits for
    if st == "item_ingredient_shortage" or st == "fluid_ingredient_shortage" then
      x.short = x.short or {}
      for _, i in pairs(r and r.ingredients or {}) do
        local have = i.type == "fluid" and e.get_fluid_count(i.name) or e.get_inventory(defines.inventory.crafter_input).get_item_count(i.name)
        if have < i.amount then count(x.short, i.name, 1) end
      end
    end
  end
end

-- What stands without power or fuel, counted once the test runs a while.
local function dead(b)
  local out = {}
  for _, e in ipairs(b.surface.find_entities_filtered { force = b.force }) do
    local st = e.status
    if st == defines.entity_status.no_power or st == defines.entity_status.no_fuel then
      local k = e.name .. (st == defines.entity_status.no_power and " without power" or " without fuel")
      out[k] = out[k] or { n = 0, at = util.xy(e.position) }
      out[k].n = out[k].n + 1
    end
  end
  b.dead = out
end

local function feed(b)
  for _, w in ipairs(b.ins) do
    if w.chest then
      if game.tick % 60 == 0 and w.chest.valid then
        for i = 1, 2 do
          local n = w.items[i]
          if n then
            local short = prototypes.item[n].stack_size * 2 - w.chest.get_item_count(n)
            local put = short > 0 and w.chest.insert { name = n, count = short } or 0
            if put > 0 then
              count(b.brought, n, put)
              tally(w, n, put)
            end
          end
        end
      end
    elseif w.feed and w.feed.valid then
      for i = 1, 2 do
        local line = w.items[i] and w.feed.get_transport_line(i)
        if line and line.can_insert_at_back() and line.insert_at_back { name = w.items[i], count = 1 } then
          count(b.brought, w.items[i], 1)
          tally(w, w.items[i], 1, i)
        end
      end
    end
  end
end

-- What reaches an end is taken away, and counted while the test runs. Returns whether anything did.
local function empty(b)
  local counts, any = not b.stopped, false
  for _, o in ipairs(b.outs) do
    if o.belt and o.belt.valid then
      for i = 1, o.belt.get_max_transport_line_index() do
        local line = o.belt.get_transport_line(i)
        if line.get_item_count() > 0 then
          for _, x in pairs(line.get_contents()) do
            any = true
            if counts then
              count(b.left, x.name, x.count)
              tally(o, x.name, x.count, (i - 1) % 2 + 1)
            end
          end
          line.clear()
        end
      end
    end
  end
  if game.tick % 60 == 0 then
    for _, c in ipairs(b.sinks) do
      if c.e.valid then
        local inv = c.e.get_inventory(defines.inventory.chest)
        for _, x in pairs(inv.get_contents()) do
          any = true
          if counts then
            count(b.left, x.name, x.count)
            tally(c, x.name, x.count)
          end
        end
        inv.clear()
      end
    end
  end
  return any
end

local function flow(b)
  local counts = not b.stopped
  if game.tick % 5 == 0 then
    for _, p in ipairs(b.pipes) do
      if p.e.valid then
        if p.way == "in" then
          if not counts then goto next end
          local fl = { name = p.fluid, amount = 2000, temperature = prototypes.fluid[p.fluid].default_temperature < 100 and nil or prototypes.fluid[p.fluid].max_temperature }
          local ok, n = pcall(p.seg and p.e.add_fluid_segment_fluid or p.e.add_fluid, p.i, fl)
          if ok and type(n) == "number" then count(b.brought, p.fluid, n) end
        else
          local ok, n = pcall(p.seg and p.e.remove_fluid_segment_fluid or p.e.remove_fluid, p.i, 1e6)
          if ok then
            n = type(n) == "table" and n.amount or n
            if type(n) == "number" and counts then count(b.left, p.fluid, n) end
          end
        end
      end
      ::next::
    end
  end
end

local function ports(b)  -- every way in and out by a key: { key = its table }
  local out = {}
  for i, w in ipairs(b.ins) do out["i" .. i] = w end
  for i, o in ipairs(b.outs) do out["o" .. i] = o end
  for i, c in ipairs(b.sinks) do out["c" .. i] = c end
  return out
end

local function run(b)
  if b.stopped then
    if not b.draining then return end
    if empty(b) then b.draining = game.tick end
    flow(b)
    -- 5 quiet seconds: what's left won't come out by itself (two minutes at most)
    if game.tick - b.draining > 300 or game.tick - b.stopped > 7200 then rest(b) end
    return
  end
  feed(b)
  empty(b)
  flow(b)
  if game.tick % 60 == 0 then
    look(b)
    if (game.tick - b.started) > 240 then dead(b) end
  end
  if (game.tick - b.started) % EVERY == 0 then
    local snap = { t = game.tick, brought = {}, left = {}, ports = {} }
    for k, o in pairs(ports(b)) do
      local got = {}
      for n, c in pairs(o.got or {}) do got[n] = c end
      snap.ports[k] = { got = got, side = { o.side and o.side[1] or 0, o.side and o.side[2] or 0 } }
    end
    for k, v in pairs(b.brought) do snap.brought[k] = v end
    for k, v in pairs(b.left) do snap.left[k] = v end
    b.snaps[#b.snaps + 1] = snap
    if #b.snaps > WINDOW + 1 then table.remove(b.snaps, 1) end
  end
end

function bench.tick()
  for _, b in pairs(storage.benches or {}) do
    if b.started and (not b.stopped or b.draining) then
      if not b.surface.valid then storage.benches[b.key] = nil
      else
        run(b)
        if not b.stopped and game.tick - b.started > (b.most or LONGEST) then bench.stop(b) end
      end
    end
  end
end

---------------------------------------------------------------------- what came of it
-- What each recipe could make at most with the machines it has.
local function could(b)
  local out = {}
  for _, e in ipairs(b.surface.find_entities_filtered { type = { "assembling-machine", "furnace" }, force = b.force }) do
    local r = e.get_recipe()
    if r then
      for _, p in pairs(r.products) do
        local n = p.amount or ((p.amount_min or 0) + (p.amount_max or 0)) / 2
        n = n * (p.probability or 1) * (1 + e.productivity_bonus + (r.productivity_bonus or 0))
        out[p.name] = (out[p.name] or 0) + 3600 / 60 * e.crafting_speed / r.energy * n
      end
    end
  end
  return out
end

local function list_of(t, make)
  local out = {}
  for k, v in pairs(t) do out[#out + 1] = make(k, v) end
  table.sort(out, function(p, q)
    if (p.per_min or 0) ~= (q.per_min or 0) then return (p.per_min or 0) > (q.per_min or 0) end
    return p.name < q.name
  end)
  return out
end

-- Where the pieces are in the world, seen from the bench: for a layout given with its places.
function bench.place(b, list, bad)
  local out = {}
  for _, t in ipairs(bad) do out[t] = true end
  local x1, y1, x2, y2 = 1e9, 1e9, 1e9, 1e9
  for _, e in ipairs(list) do
    if not out[tostring(e.name) .. " at " .. e.x .. "," .. e.y] then x1, y1 = math.min(x1, e.x), math.min(y1, e.y) end
  end
  for _, e in pairs(b.surface.find_entities_filtered { force = b.force }) do x2, y2 = math.min(x2, e.position.x), math.min(y2, e.position.y) end
  b.shift = { math.floor(x1 - x2 + 0.5), math.floor(y1 - y2 + 0.5) }
end

function bench.report(b)
  local ways = {}
  for i, w in ipairs(b.ins) do
    ways[i] = { n = i, x = w.x, y = w.y, running = w.dir and SIDE[w.dir], chest = w.chest and true or nil, items = { w.items[1] or false, w.items[2] or false },
      wants = w.want, guess = w.guess }
  end
  local fluids = {}
  for i, p in ipairs(b.pipes) do fluids[i] = { fluid = p.fluid, way = p.way, x = p.x, y = p.y, connected = p.seg or false } end
  local out = { name = b.name, n = b.n, ins = ways, fluids = fluids, shift = b.shift, running = b.started ~= nil and not b.stopped }
  if not b.started then return out end
  local first, last = b.snaps[1], b.snaps[#b.snaps]
  local mid = b.snaps[math.max(1, math.floor(#b.snaps / 2) + 1)]
  out.draining, out.stuck = b.draining and loose(b) or nil, b.stuck
  out.seconds = math.floor(((b.stopped or game.tick) - b.started) / 60)
  local span = first and (last.t - first.t) / 3600 or 0
  local function rates(what)
    return list_of(b[what], function(k, v)
      local d = span > 0 and (last[what][k] or 0) - (first[what][k] or 0) or 0
      return { name = k, total = math.floor(v + 0.5), per_min = span > 0 and math.floor(d / span * 10 + 0.5) / 10 or 0 }
    end)
  end
  -- one way in or out: per minute by item, and per side of its belt
  local function per(o, k)
    local list, sides = {}, nil
    local a, z = first and first.ports[k], last and last.ports[k]
    local function rate(p, q) return span > 0 and math.floor((p - q) / span * 10 + 0.5) / 10 or 0 end
    for n in pairs(o.got or {}) do list[#list + 1] = { name = n, per_min = rate(z and z.got[n] or 0, a and a.got[n] or 0) } end
    table.sort(list, function(p, q) if p.per_min ~= q.per_min then return p.per_min > q.per_min end return p.name < q.name end)
    if o.side and a and z then sides = { rate(z.side[1], a.side[1]), rate(z.side[2], a.side[2]) } end
    return list, sides
  end
  for i, w in ipairs(b.ins) do ways[i].rates, ways[i].sides = per(w, "i" .. i) end
  out.brings, out.gives = rates("brought"), rates("left")
  local most = could(b)
  for _, g in ipairs(out.gives) do g.most = most[g.name] and math.floor(most[g.name] * 10 + 0.5) / 10 or nil end
  -- steady: the older and the newer half of the window say the same
  out.steady = #b.snaps > WINDOW and mid ~= nil
  for k in pairs(out.steady and last.left or {}) do
    local a = ((mid.left[k] or 0) - (first.left[k] or 0)) / math.max(1, mid.t - first.t)
    local z = ((last.left[k] or 0) - (mid.left[k] or 0)) / math.max(1, last.t - mid.t)
    if math.abs(a - z) > 0.1 * math.max(a, z) and math.abs(a - z) * 3600 > 3 then out.steady = false end
  end
  out.machines = list_of(b.state, function(k, x)
    local total, by = 0, {}
    for _, c in pairs(x.by) do total = total + c end
    for st, c in pairs(x.by) do by[st] = math.floor(100 * c / total + 0.5) end
    local short, sn
    for n, c in pairs(x.short or {}) do if not sn or c > sn then short, sn = n, c end end
    return { name = k, count = table_size(x.machines), percent = by, waits_for = short }
  end)
  out.outs = {}
  for i, o in ipairs(b.outs) do
    local list, sides = per(o, "o" .. i)
    out.outs[i] = { n = i, x = o.x, y = o.y, running = SIDE[o.dir], rates = list, sides = o.name and sides }
  end
  for i, c in ipairs(b.sinks) do
    out.outs[#out.outs + 1] = { n = #b.outs + i, x = c.x, y = c.y, chest = true, rates = (per(c, "c" .. i)) }
  end
  out.notes = {}
  for _, n in pairs(b.notes) do out.notes[#out.notes + 1] = n end
  if (b.grids or 0) > 1 then out.notes[#out.notes + 1] = "its poles make " .. b.grids .. " separate grids; all got power here" end
  out.dead = {}
  for k, x in pairs(b.dead or {}) do out.dead[#out.dead + 1] = { what = k, count = x.n, x = x.at[1], y = x.at[2] } end
  return out
end

return bench
