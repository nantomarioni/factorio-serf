-- The serf's own blueprint library: apart from the player's (nothing goes in or comes out but by a click), in folders,
-- with tags. A design is changed by hand in the sandbox (scripts/sandbox.lua); every save keeps the version before it.
-- storage.library = { seq, folders = { path, ... }, list = { [id] = { id, name, folder, tags, notes, by, tick, w, h, n,
-- by_name, versions = { string, ... }, at } } }. A folder's path has " / " between its parts, like nested books.
local panel = require("scripts.panel")
local sandbox = require("scripts.sandbox")
local benchview = require("scripts.benchview")
local util = require("scripts.util")

local library = {}
-- (A child element can't be called name, tags, text and so on: the element's own fields go first.)
local NAME, BAR = "factorio_serf_library", "factorio_serf_drawing"
local ALL, BIN, IDEAS = "All", "Deleted", "Suggestions"  -- (IDEAS: the serf's own, which it only uses once a player has moved them)
local SHOWN = "Proposals"  -- what it wants to build, for the player to look at, change by hand and approve
local KEEP = 10  -- versions of a design

local function lib()
  storage.library = storage.library or { seq = 0, folders = { "Generic", "Main bus", "City blocks" }, list = {} }
  return storage.library
end

-- What a player looks at: folder, sel (a design's id), search; editing = { id or nil, moved, came }
local function ui_of(p)
  storage.library_ui = storage.library_ui or {}
  storage.library_ui[p.index] = storage.library_ui[p.index] or { folder = ALL, search = "" }
  return storage.library_ui[p.index]
end

local function window(p)
  local f = p.gui.screen[NAME]
  return f and f.valid and f or nil
end

local function safely(p, fn, ...)
  local ok, err = pcall(fn, ...)
  if ok then return true end
  if type(err) == "string" and not err:find("%.lua:%d+") then p.print("[serf] " .. err) else panel.gui_error(p, err) end
end

local function trim(s) return (tostring(s or ""):gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")) end
-- Text from a blueprint or a text box may hold [img=...] and the like: shown as written.
local function plain(s) return (tostring(s or ""):gsub("%[", "[​")) end

local function path_of(s)
  local parts = {}
  for x in tostring(s or ""):gmatch("[^/]+") do
    x = trim(x):sub(1, 40)
    if x ~= "" then parts[#parts + 1] = x end
  end
  return table.concat(parts, " / ", 1, math.min(#parts, 4))
end

---------------------------------------------------------------------- the designs
function library.current(d) return d.versions[d.at] end

local function measure(d)
  local i = sandbox.info(library.current(d))
  d.w, d.h, d.n, d.by_name, d.tiles = i.w, i.h, i.n, i.by_name, i.tiles
  return i
end

local function add_folder(path)
  path = path_of(path)
  if path == "" or path == ALL or path == BIN then return end
  local l, have, whole = lib(), {}, nil
  for _, f in ipairs(l.folders) do have[f] = true end
  for part in path:gmatch("[^/]+") do  -- the ones above it too
    whole = whole and (whole .. " / " .. trim(part)) or trim(part)
    if not have[whole] then l.folders[#l.folders + 1] = whole end
  end
  table.sort(l.folders)
  return path
end

-- A name no other design in that folder has.
local function free_name(name, folder, but)
  local taken = {}
  for _, d in pairs(lib().list) do if d ~= but and d.folder == folder then taken[d.name] = true end end
  name = trim(name):sub(1, 60)
  if name == "" then name = "Design" end
  local out, k = name, 2
  while taken[out] do out, k = name .. " (" .. k .. ")", k + 1 end
  return out
end

-- Tags are words with a #, anywhere in a blueprint's description; the rest of it are its notes.
local function tags_in(text)
  local tags, seen = {}, {}
  for t in tostring(text or ""):gmatch("#([%w_%-]+)") do
    t = t:lower()
    if not seen[t] then seen[t] = true tags[#tags + 1] = t end
  end
  return tags, trim(tostring(text or ""):gsub("#[%w_%-]+", ""))
end

local function tag_list(text)
  local tags, seen = {}, {}
  for t in tostring(text or ""):gmatch("[%w_%-]+") do
    t = t:lower()
    if not seen[t] then seen[t] = true tags[#tags + 1] = t end
  end
  return tags
end

function library.add(str, name, folder, by)
  local l = lib()
  local d = { versions = { str }, at = 1, by = by, tick = game.tick }
  local i = measure(d)  -- (stops here when it isn't a blueprint)
  if i.n == 0 and i.tiles == 0 then error("that blueprint is empty", 0) end
  l.seq = l.seq + 1
  d.id, d.folder = l.seq, add_folder(folder) or "Generic"
  d.name = free_name(name or i.label or "Design", d.folder)
  d.tags, d.notes = tags_in(i.note)
  l.list[d.id] = d
  return d
end

local function new_version(d, str)
  if str == library.current(d) then return false end
  d.versions[#d.versions + 1] = str
  if #d.versions > KEEP then table.remove(d.versions, 1) end
  d.at, d.tick = #d.versions, game.tick
  measure(d)
  return true
end

-- Every blueprint in a book, each into the folder of its book: { { string, name, folder }, ... }
local function flat(out, item, folder, read)
  if item.is_blueprint then
    if item.setup then out[#out + 1] = { string = item.string(), name = item.label, folder = folder } end
  elseif item.is_book then
    local sub = path_of((folder and folder .. " / " or "") .. (item.label or "Book"):gsub("/", "-"))
    for _, x in ipairs(item.inside()) do flat(out, read(x), sub, read) end
  end
end

local function from_stack(st)
  return { is_blueprint = st.is_blueprint, setup = st.is_blueprint and st.is_blueprint_setup(), label = st.label,
    string = function() return st.export_stack() end, is_book = st.is_blueprint_book, inside = function()
      local inv, l = st.get_inventory(defines.inventory.item_main), {}
      for i = 1, inv and #inv or 0 do if inv[i].valid_for_read then l[#l + 1] = inv[i] end end
      return l
    end }
end

local function from_record(r)
  return { is_blueprint = r.type == "blueprint" and not r.is_preview, setup = r.type == "blueprint" and not r.is_preview
    and r.is_blueprint_setup(), label = r.label, string = function() return r.export_record() end,
    is_book = r.type == "blueprint-book", inside = function()
      local l = {}
      for i = 1, r.contents_size do if r.contents[i] then l[#l + 1] = r.contents[i] end end
      return l
    end }
end

-- What the player holds, into the folder they look at.
local function import_held(p, folder)
  local out, cs, rec = {}, p.cursor_stack, p.cursor_record
  if cs and cs.valid_for_read and (cs.is_blueprint or cs.is_blueprint_book) then
    flat(out, from_stack(cs), folder, from_stack)
  elseif rec then
    -- (only their own computer has My blueprints: reading one on a server would desync the game)
    if game.is_multiplayer() and not rec.valid_for_write then
      error("Your own library is only on your computer, so I can't read from it. Click Draw a new one, place the blueprint "
        .. "there and save it, or put a copy of it in your inventory first.", 0)
    end
    if rec.is_preview then error("That blueprint is still loading; try again in a moment.", 0) end
    flat(out, from_record(rec), folder, from_record)
  end
  if #out == 0 then error("Hold a blueprint or a book first, then click Import.", 0) end
  return out
end

local function import_text(text, folder)
  local inv = game.create_inventory(1)
  local out = {}
  local ok, err = pcall(function()
    text = trim(text):gsub(" ", "")
    if inv[1].import_stack(text) == 1 or not inv[1].valid_for_read then error("That text isn't a blueprint or a book.", 0) end
    flat(out, from_stack(inv[1]), folder, from_stack)
  end)
  inv.destroy()
  if not ok then error(err, 0) end
  if #out == 0 then error("There's no blueprint in that text.", 0) end
  return out
end

local function same_name(name, folder)
  for _, d in pairs(lib().list) do
    if not d.deleted and d.name == trim(name):sub(1, 60) and (not folder or d.folder == folder) then return d end
  end
end

-- again: a design that's there under that name gets a new version instead of a double.
local function add_all(p, items, again)
  local ui, d, bad = ui_of(p), nil, 0
  for _, x in ipairs(items) do
    local ok, r = pcall(function()
      local old = again and x.name and same_name(x.name, x.folder and path_of(x.folder))
      if old then new_version(old, x.string) return old end
      return library.add(x.string, x.name, x.folder, p.name)
    end)
    if ok then d = r else bad = bad + 1 end
  end
  if d then
    ui.sel = d.id
    ui.folder = #items == 1 and d.folder or ALL
    ui.search = ""
  end
  p.print("[serf] Added " .. (#items - bad) .. " to serf's library." .. (bad > 0 and (" " .. bad .. " couldn't be read.") or ""))
end

-- Teach serf (Ctrl+Shift+T, /serf learn [name] [text]): what's held or pasted goes in; the same name again replaces it.
function library.teach(p, name, text)
  safely(p, function()
    local items = text and import_text(text) or import_held(p)
    if name and #items == 1 then items[1].name = name end
    add_all(p, items, true)
    if window(p) then library.toggle(p) library.toggle(p) end
  end)
end

---------------------------------------------------------------------- the serf's side
-- What it may choose from: everything but its own ideas and what's deleted.
function library.api_list()
  local out = {}
  for _, d in pairs(lib().list) do
    if not d.deleted and d.folder ~= IDEAS and d.folder:sub(1, #IDEAS + 3) ~= IDEAS .. " / " then
      out[#out + 1] = { id = d.id, name = d.name, folder = d.folder, tags = d.tags, notes = d.notes, w = d.w, h = d.h, n = d.n,
        by_name = d.by_name, version = d.at, tick = d.tick, proposal = d.folder == SHOWN or nil }
    end
  end
  table.sort(out, function(a, b) return a.id < b.id end)
  return { designs = out }
end

function library.api_get(req)
  local d = lib().list[tonumber(req.id)]
  if not d or d.deleted then error("no design #" .. tostring(req.id) .. " in the library") end
  return { id = d.id, name = d.name, folder = d.folder, string = library.current(d), land = d.land }
end

-- A design at a spot of a planet: every piece where it would stand, and what's in the way there.
function library.api_try(req)
  local d = lib().list[tonumber(req.id)]
  if not d or d.deleted then error("no design #" .. tostring(req.id) .. " in the library") end
  local s, f = game.surfaces[req.surface], game.forces.player
  if not s then error("no planet " .. tostring(req.surface)) end
  local dir = util.parse_dir(req.direction)
  local list = sandbox.trial(library.current(d), f, s, req.x, req.y, dir)
  local blocked, replaces, standing, planned, locked = {}, {}, 0, 0, {}
  for _, e in ipairs(list) do
    if not s.is_chunk_generated { math.floor(e.x / 32), math.floor(e.y / 32) } then error("nobody has seen the ground there yet", 0) end
    local at = { e.x, e.y }
    local here = s.find_entities_filtered { name = e.name, position = at, radius = 0.2, force = f }[1]
    local ghost = not here and s.find_entities_filtered { ghost_name = e.name, position = at, radius = 0.2, force = f }[1]
    if here and (here.direction == e.dir or not here.supports_direction) then
      standing = standing + 1
    elseif ghost and (ghost.direction == e.dir or not ghost.supports_direction) then
      planned = planned + 1
    elseif not s.can_place_entity { name = e.name, position = at, direction = e.dir, force = f,
        build_check_type = defines.build_check_type.blueprint_ghost, forced = true }
        or (e.type == "mining-drill" and not util.drill_has_ore(s, prototypes.entity[e.name], at)) then
      local what, swaps = {}, true  -- (a splitter goes into a belt that stands: the game swaps them)
      for _, x in pairs(s.find_entities_filtered { area = { { e.box[1], e.box[2] }, { e.box[3], e.box[4] } }, limit = 3 }) do
        swaps = swaps and x.force == f and x.type ~= "entity-ghost" and util.same_family(prototypes.entity[e.name], x)
        if x.type ~= "character" then what[#what + 1] = x.type == "entity-ghost" and "a planned " .. x.ghost_name or x.name end
      end
      if e.type == "mining-drill" and #what == 0 then what[1] = "no ore under it" end
      local into = swaps and #what > 0 and replaces or blocked
      into[#into + 1] = { name = e.name, x = e.x, y = e.y, by = #what > 0 and table.concat(what, ", ") or s.get_tile(e.x, e.y).name }
    end
    for _, r in pairs { e.recipe or false, e.name } do
      if r and f.recipes[r] and not f.recipes[r].enabled then locked[r] = true end
    end
    e.box, e.type = nil, nil
  end
  local names = {}
  for r in pairs(locked) do names[#names + 1] = r end
  table.sort(names)
  return { id = d.id, name = d.name, n = d.n, pieces = list, blocked = blocked, replaces = replaces, standing = standing, planned = planned, locked = names }
end

-- What a robot would still put in (modules), around a spot: the serf does it by hand.
function library.api_wants(req)
  local s, out = game.surfaces[req.surface], {}
  local area = { { req.x1, req.y1 }, { req.x2, req.y2 } }
  for _, x in pairs(s.find_entities_filtered { type = "item-request-proxy", area = area }) do
    local e = x.proxy_target
    if e and e.force.name == "player" then
      for _, plan in pairs(x.insert_plan) do
        local n = 0
        for _, at in pairs(plan.items.in_inventory or {}) do n = n + (at.count or 1) end
        local name = type(plan.id) == "string" and plan.id or plan.id.name
        if type(name) ~= "string" then name = name.name end
        if n > 0 then out[#out + 1] = { x = e.position.x, y = e.position.y, item = name, count = n } end
      end
    end
  end
  return { wants = out }
end

-- A factory that stands, as an idea for the player to look at.
function library.api_suggest(req)
  local s = game.surfaces[req.surface]
  local str = sandbox.with_stack(nil, function(st)
    st.create_blueprint { surface = s, force = game.forces.player, area = { { req.x1, req.y1 }, { req.x2, req.y2 } },
      always_include_tiles = false, include_entities = true, include_modules = true }
    if not st.is_blueprint_setup() then error("nothing stands there") end
    return st.export_stack()
  end)
  local d = library.add(str, req.name, IDEAS, req.agent)
  d.tags, d.notes = tag_list(table.concat(req.tags or {}, " ")), trim(req.notes):sub(1, 2000)
  game.print("[serf] " .. tostring(req.agent) .. " suggests a design: " .. plain(d.name) .. ". It's in Suggestions (Ctrl+Shift+B); move it to another "
    .. "folder if serf should use it.")
  return { id = d.id, name = d.name, n = d.n }
end

-- What it wants to build, before it builds it. The same name again is a new version of that proposal.
function library.api_propose(req, str)
  local d = same_name(req.name, SHOWN)
  if d then new_version(d, str) else d = library.add(str, req.name, SHOWN, req.agent) end
  d.tags, d.notes, d.shown = {}, trim(req.notes):sub(1, 2000), d.at
  local old = library.find(SHOWN)
  table.sort(old, function(a, b) return a.tick < b.tick end)
  for i = 1, #old - 20 do old[i].deleted = true end
  return { id = d.id, name = d.name, n = d.n, w = d.w, h = d.h, version = d.at }
end

---------------------------------------------------------------------- the window
local function in_folder(d, folder)
  if d.deleted then return folder == BIN end
  return folder == ALL or d.folder == folder or d.folder:sub(1, #folder + 3) == folder .. " / "
end

local function matches(d, search)
  local hay = (d.name .. " " .. d.folder .. " #" .. table.concat(d.tags, " #") .. " " .. d.notes):lower()
  for w in search:lower():gmatch("%S+") do if not hay:find(w, 1, true) then return false end end
  return true
end

function library.find(folder, search)
  local out = {}
  for _, d in pairs(lib().list) do if in_folder(d, folder) and matches(d, search or "") then out[#out + 1] = d end end
  table.sort(out, function(a, b)
    if a.folder ~= b.folder then return a.folder < b.folder end
    if a.name ~= b.name then return a.name < b.name end
    return a.id < b.id
  end)
  return out
end

local function button(parent, caption, act, tooltip, extra)
  local t = extra or {}
  t.serf_lib = act
  return parent.add { type = "button", caption = caption, tooltip = tooltip, tags = t }
end

local function draw_folders(f, ui)
  local box = f.body.left.folders
  box.clear()
  local names = { ALL }
  for _, x in ipairs(lib().folders) do names[#names + 1] = x end
  if #library.find(BIN) > 0 then names[#names + 1] = BIN end
  for _, x in ipairs(names) do
    local depth, last = select(2, x:gsub(" / ", "")), x:match("([^/]+)$")
    local b = button(box, string.rep("    ", depth) .. trim(last) .. "  (" .. #library.find(x) .. ")", "folder", nil, { folder = x })
    b.style = "list_box_item"
    b.style.horizontally_stretchable = true
    b.toggled = x == ui.folder
  end
end

local function draw_list(f, ui)
  local box = f.body.middle.list
  box.clear()
  local found = library.find(ui.folder, ui.search)
  if #found == 0 then
    local l = box.add { type = "label", caption = ui.search ~= "" and "Nothing matches." or "Empty. Import a blueprint you hold, or draw a new one." }
    l.style.single_line = false
    l.style.maximal_width = 230
  end
  for _, d in ipairs(found) do
    local b = button(box, plain(d.name) .. "   [color=0.6,0.6,0.6]" .. d.w .. "x" .. d.h .. "[/color]", "pick",
      plain(d.folder .. (#d.tags > 0 and "\n#" .. table.concat(d.tags, " #") or "")), { id = d.id })
    b.style = "list_box_item"
    b.style.horizontally_stretchable = true
    b.toggled = d.id == ui.sel
  end
end

local function draw_design(p, f, ui)
  local box = f.body.right
  box.clear()
  local d = ui.sel and lib().list[ui.sel]
  if not d then
    local l = box.add { type = "label", caption = "Serf's blueprints, apart from yours.\n\nImport: hold a blueprint or a book and click it below. "
      .. "A book becomes a folder.\nEdit: change a design by hand in the sandbox and save it.\nUse: puts it in your hand to build with, without a copy "
      .. "in your own library." }
    l.style.single_line = false
    l.style.maximal_width = 380
    return
  end
  local pic = sandbox.picture(p, library.current(d), d, d.land)
  if pic then
    local cam = box.add { type = "camera", name = "camera", position = { pic.x, pic.y }, surface_index = pic.surface,
      zoom = math.max(0.08, math.min(1.5, 380 / 32 / (d.w + 2), 230 / 32 / (d.h + 2))) }
    cam.style.width = 380
    cam.style.height = 230
  else
    box.add { type = "label", caption = "(Too big for a picture: Edit shows it)" }
  end
  local g = box.add { type = "table", name = "fields", column_count = 2 }
  g.add { type = "label", caption = "Name" }
  local x = g.add { type = "textfield", name = "its_name", text = d.name }
  x.style.width = 300
  g.add { type = "label", caption = "Folder" }
  local folders, at = {}, 1
  for i, y in ipairs(lib().folders) do folders[i] = y if y == d.folder then at = i end end
  g.add { type = "drop-down", name = "its_folder", items = folders, selected_index = at }.style.width = 300
  g.add { type = "label", caption = "Tags", tooltip = "Words serf finds it by, for example: balancer red-belt" }
  g.add { type = "textfield", name = "its_tags", text = table.concat(d.tags, " ") }.style.width = 300
  g.add { type = "label", caption = "Notes", tooltip = "When to use it, what goes in and comes out" }
  local n = g.add { type = "text-box", name = "its_notes", text = d.notes }
  n.word_wrap = true
  n.style.width = 300
  n.style.height = 64
  local parts = {}
  for name, c in pairs(d.by_name) do parts[#parts + 1] = { name, c } end
  table.sort(parts, function(a, b)
    if a[2] ~= b[2] then return a[2] > b[2] end
    return a[1] < b[1]
  end)
  local words = {}
  for i = 1, math.min(#parts, 10) do words[i] = parts[i][2] .. " [entity=" .. parts[i][1] .. "]" end
  local l = box.add { type = "label", caption = d.w .. "x" .. d.h .. " tiles:  " .. table.concat(words, "  ") .. (#parts > 10 and "  ..." or "") }
  l.style.single_line = false
  l.style.maximal_width = 380
  local row = box.add { type = "flow", name = "acts", direction = "horizontal" }
  if d.deleted then
    button(row, "Put it back", "restore")
    button(row, "Delete for good", "purge", "This can't be undone")
    return
  end
  button(row, "Save details", "details", "The name, folder, tags and notes above")
  button(row, "Edit", "edit", "Change it by hand in the sandbox")
  button(row, "Test", "test", "Runs a copy of it for real and measures what comes out")
  button(row, "Use", "hold", "Takes it in your hand to build with, always the version shown here. It's gone when you let go (Q): no copy to keep up to date")
  button(row, "Delete", "delete", "Goes to the Deleted folder")
  for _, b in pairs(row.children) do b.style.minimal_width = 60 end
  if #d.versions > 1 then
    local v = box.add { type = "flow", name = "versions", direction = "horizontal" }
    button(v, "Older", "version", nil, { by = -1 }).enabled = d.at > 1
    v.add { type = "label", caption = "Version " .. d.at .. " of " .. #d.versions }
    button(v, "Newer", "version", nil, { by = 1 }).enabled = d.at < #d.versions
  end
end

local function draw(p)
  local f, ui = window(p), ui_of(p)
  if not f then return end
  draw_folders(f, ui)
  draw_list(f, ui)
  draw_design(p, f, ui)
end

local function close(p)
  local f, ui = window(p), ui_of(p)
  if not f then return end
  ui.location = f.location
  f.destroy()
  sandbox.picture(p)  -- its picture goes too
end

local function open(p)
  close(p)
  local ui = ui_of(p)
  local _, height = util.fit(p, { 1000, 520 }, 40, 200)
  local f = p.gui.screen.add { type = "frame", name = NAME, direction = "vertical" }
  local bar = f.add { type = "flow", direction = "horizontal" }
  bar.drag_target = f
  bar.style.horizontal_spacing = 8
  bar.add { type = "label", style = "frame_title", caption = "Serf's blueprints", ignored_by_interaction = true }
  local grip = bar.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  bar.add { type = "sprite-button", style = "frame_action_button", sprite = "utility/close", tooltip = "Close", tags = { serf_lib = "close" } }
  local body = f.add { type = "flow", name = "body", direction = "horizontal" }
  body.style.horizontal_spacing = 12
  local left = body.add { type = "flow", name = "left", direction = "vertical" }
  local box = left.add { type = "scroll-pane", name = "folders", horizontal_scroll_policy = "never" }
  box.style.width = 190
  box.style.height = height - 40
  local new = left.add { type = "flow", name = "new", direction = "horizontal" }
  new.add { type = "textfield", name = "field", tooltip = "A new folder. Use / for one inside another: Main bus / Branches",
    tags = { serf_lib = "new_folder" } }.style.width = 120
  button(new, "Add", "new_folder", "Add this folder").style.minimal_width = 50
  local middle = body.add { type = "flow", name = "middle", direction = "vertical" }
  middle.add { type = "textfield", name = "search", text = ui.search, tooltip = "Search names, tags, folders and notes",
    tags = { serf_lib = "search" } }.style.width = 250
  box = middle.add { type = "scroll-pane", name = "list", horizontal_scroll_policy = "never" }
  box.style.width = 250
  box.style.height = height - 40
  local right = body.add { type = "scroll-pane", name = "right", horizontal_scroll_policy = "never" }
  right.style.width = 410
  right.style.height = height
  local foot = f.add { type = "flow", name = "foot", direction = "horizontal" }
  button(foot, "Import what I hold", "import", "A blueprint or a whole book in your hand, into the folder that's open")
  button(foot, ui.editing and "Back to the sandbox" or "Draw a new one", "draw", "An empty sandbox: place blueprints or build by hand, then save it here")
  foot.add { type = "textfield", name = "paste", tooltip = "Or paste a blueprint's text here (from Export to string)", tags = { serf_lib = "text" } }.style.width = 220
  button(foot, "Add text", "text", "Add the pasted blueprint or book")
  draw(p)
  if ui.location then f.location = ui.location else f.auto_center = true end
end

function library.toggle(p)
  safely(p, function() if window(p) then close(p) else open(p) end end)
end

---------------------------------------------------------------------- drawing
local function draw_bar(p)
  local ui = ui_of(p)
  local e, old = ui.editing, p.gui.screen[BAR]
  if old then old.destroy() end
  if not e then return end
  local d = e.id and lib().list[e.id]
  local f = p.gui.screen.add { type = "frame", name = BAR, direction = "vertical" }
  local top = f.add { type = "flow", direction = "horizontal" }
  top.drag_target = f
  top.add { type = "label", style = "frame_title", caption = d and ("Editing: " .. plain(d.name)) or "Drawing a new design", ignored_by_interaction = true }
  local grip = top.add { type = "empty-widget", style = "draggable_space_header", ignored_by_interaction = true }
  grip.style.horizontally_stretchable = true
  grip.style.height = 24
  local row = f.add { type = "flow", name = "row", direction = "horizontal" }
  row.style.vertical_align = "center"
  row.add { type = "label", caption = "Item" }
  row.add { type = "choose-elem-button", name = "item", elem_type = "item", tooltip = "Pick anything to place; it's free here",
    elem_filters = { { filter = "place-result" } }, tags = { serf_lib = "item" } }
  if d then button(row, "Save", "save", "Replaces the design; the version before it is kept") end
  local n = row.add { type = "textfield", name = "new_name", text = d and d.name or "", tooltip = "The new design's name" }
  n.style.width = 160
  button(row, "Save as new", "save_new", "Saves it as another design")
  button(row, "Test", "test_drawing", "Runs a copy of what stands here for real and measures what comes out")
  button(row, "Start over", "reset", d and "Back to the saved design" or "Empty the sandbox")
  button(row, "Leave", "leave", "Back to your game. What's here stays until you edit something else")
  local l = f.add { type = "label", caption = "[color=0.7,0.7,0.7]Everything is free and stands at once. Machines are off here: nothing runs.[/color]" }
  l.style.font = "default-small"
  -- one piece for another
  ui.swap, ui.ground = ui.swap or {}, ui.ground or nil
  row = f.add { type = "flow", name = "swap", direction = "horizontal" }
  row.style.vertical_align = "center"
  row.add { type = "label", caption = "Change" }
  local PLACES = { { filter = "place-result" } }
  row.add { type = "choose-elem-button", name = "from", elem_type = "item", item = ui.swap.from, elem_filters = PLACES, tags = { serf_lib = "swap_from" },
    tooltip = "What to change. Empty: everything of the other one's kind" }
  row.add { type = "label", caption = "to" }
  row.add { type = "choose-elem-button", name = "to", elem_type = "item", item = ui.swap.to, elem_filters = PLACES, tags = { serf_lib = "swap_to" },
    tooltip = "What it becomes, up or down. A belt takes its undergrounds and splitters along" }
  button(row, "Everywhere", "swap_all", "In the whole design")
  button(row, "In an area", "swap_area", "Drag over the part to change")
  -- the ground
  row = f.add { type = "flow", name = "ground", direction = "horizontal" }
  row.style.vertical_align = "center"
  row.add { type = "label", caption = "Ground" }
  local g = ui.ground or {}
  row.add { type = "choose-elem-button", name = "ore", elem_type = "entity", entity = g.ore, elem_filters = { { filter = "type", type = "resource" } },
    tags = { serf_lib = "ground_ore" }, tooltip = "An ore or a well: choose it, then drag where it goes" }
  row.add { type = "choose-elem-button", name = "tile", elem_type = "tile", tile = g.tile, elem_filters = { { filter = "hidden", invert = true } },
    tags = { serf_lib = "ground_tile" }, tooltip = "Soil, water, concrete...: choose it, then drag where it goes" }
  button(row, "Brush", "brush", "Takes the last one in your hand again. Drag lays it, Shift+drag takes it away")
  button(row, "Eraser", "eraser", "Takes ore and ground away")
  row.add { type = "label", caption = "[color=0.7,0.7,0.7]Saved with the design, for its tests.[/color]" }.style.font = "default-small"
  f.location = ui.bar_location or { x = 420, y = 60 }
end

-- What of the design didn't make it into the sandbox, in words (nil: all there).
local function lost(p, str)
  local want = sandbox.info(str)
  local ok, now = pcall(function() return sandbox.info(sandbox.keep(p)) end)
  local by, out = ok and now.by_name or {}, {}
  for name, c in pairs(want.by_name) do
    if (by[name] or 0) < c then out[#out + 1] = (c - (by[name] or 0)) .. " [entity=" .. name .. "]" end
  end
  return #out > 0 and table.concat(out, ", ") or nil
end

local function start(p, d)
  local ui = ui_of(p)
  if d and d.n > 5000 then error("That one is too big to edit here (" .. d.n .. " pieces).", 0) end
  local str = d and library.current(d)
  local moved = sandbox.open(p, str, d and d.land)
  ui.editing = { id = d and d.id, moved = moved, from = str }
  local gone = str and lost(p, str)
  if gone then
    p.print("[serf] Not everything of it can stand in the sandbox: missing " .. gone .. ". Saving would leave those out.",
      { color = { 1, 0.65, 0.2 } })
  end
  close(p)
  draw_bar(p)
end

local function back(p)
  sandbox.enter(p)
  close(p)
  draw_bar(p)
end

local function save(p, as_new, name)
  local ui = ui_of(p)
  local e = ui.editing
  if not e then return end
  local d = e.id and lib().list[e.id]
  local str = sandbox.keep(p, e.from, e.moved)
  local land = sandbox.land(sandbox.of(p), p.force)
  if d and not as_new then
    local changed = new_version(d, str)
    changed = changed or helpers.table_to_json(land or {}) ~= helpers.table_to_json(d.land or {})
    d.land = land
    p.print("[serf] " .. (changed and ("Saved " .. plain(d.name) .. ", version " .. d.at .. ".") or "Nothing changed since the last save."))
  else
    name = trim(name)
    if name == "" then error("Give it a name first.", 0) end
    local folder = d and d.folder or (ui.folder ~= ALL and ui.folder ~= BIN and ui.folder) or "Generic"
    local made = library.add(str, name, folder, p.name)
    made.land = land
    if d then made.tags, made.notes = tag_list(table.concat(d.tags, " ")), d.notes end
    e.id = made.id
    p.print("[serf] Saved " .. plain(made.name) .. " in " .. plain(made.folder) .. ".")
  end
  ui.sel, e.from = e.id, str
  -- a grid's corner may have moved with the save: measured again from what's there
  local now = e.from and sandbox.offset(p, e.from)
  if now then e.moved = now end
  draw_bar(p)
end

---------------------------------------------------------------------- the brush: ground, and one piece for another
local BRUSH = "factorio-serf-brush"

local function take_brush(p, brush, words)
  if not sandbox.inside(p) then return end
  if not (p.clear_cursor() and p.cursor_stack and p.cursor_stack.set_stack { name = BRUSH }) then error("Your hand is full: empty it (Q) and try again.", 0) end
  ui_of(p).brush = brush
  p.create_local_flying_text { text = words, create_at_cursor = true }
end

local function placed(item)  -- the building an item places
  local i = item and prototypes.item[item]
  return i and i.place_result and i.place_result.name or nil
end

local function swap(p, area)
  local w = ui_of(p).swap or {}
  local did, far = sandbox.swap(sandbox.of(p), p.force, placed(w.from), placed(w.to), area)
  p.print("[serf] " .. (did == 0 and far == 0 and "Nothing there to change." or did .. " changed to [item=" .. w.to .. "] and its kind.")
    .. (far > 0 and " " .. far .. " underground pairs stay as they are: the new ones don't reach that far." or ""))
end

---------------------------------------------------------------------- clicks
local ACTS = {}
function ACTS.close(p) close(p) end
function ACTS.toggle(p) library.toggle(p) end
function ACTS.folder(p, ui, t) ui.folder = t.folder draw(p) end
function ACTS.pick(p, ui, t) ui.sel = t.id draw(p) end
function ACTS.new_folder(p, ui)
  local path = add_folder(window(p).body.left.new.field.text)
  if not path then error("Write the folder's name first.", 0) end
  window(p).body.left.new.field.text = ""
  ui.folder = path
  draw(p)
end
function ACTS.import(p, ui)
  local folder = ui.folder ~= ALL and ui.folder ~= BIN and ui.folder or nil
  add_all(p, import_held(p, folder))
  open(p)
end
function ACTS.text(p, ui)
  local folder = ui.folder ~= ALL and ui.folder ~= BIN and ui.folder or nil
  add_all(p, import_text(window(p).foot.paste.text, folder))
  open(p)
end
function ACTS.details(p, ui)
  local d, g = lib().list[ui.sel], window(p).body.right.fields
  local folder = lib().folders[g.its_folder.selected_index] or d.folder
  d.name = free_name(g.its_name.text, folder, d)
  if not in_folder({ folder = folder }, ui.folder) then ui.folder = folder end
  d.folder, d.tags, d.notes = folder, tag_list(g.its_tags.text), g.its_notes.text:sub(1, 2000)
  draw(p)
end
function ACTS.edit(p, ui) start(p, lib().list[ui.sel]) end
function ACTS.draw(p, ui) if ui.editing then back(p) else start(p) end end
function ACTS.hold(p, ui)
  local d = lib().list[ui.sel]
  if not p.clear_cursor() then error("Empty your hand first.", 0) end
  sandbox.with_stack(library.current(d), function(st)
    st.label = d.name
    st.blueprint_description = trim((#d.tags > 0 and "#" .. table.concat(d.tags, " #") .. " " or "") .. d.notes):sub(1, 500)
    p.cursor_stack.set_stack(st)
  end)
  p.cursor_stack_temporary = true
  close(p)
end
function ACTS.delete(p, ui) lib().list[ui.sel].deleted = true ui.sel = nil draw(p) end
function ACTS.restore(p, ui)
  local d = lib().list[ui.sel]
  d.deleted = nil
  d.folder = add_folder(d.folder) or "Generic"
  d.name = free_name(d.name, d.folder, d)
  ui.folder = d.folder
  draw(p)
end
function ACTS.purge(p, ui)
  local d = lib().list[ui.sel]
  if d and d.deleted then lib().list[ui.sel] = nil end
  ui.sel = nil
  if #library.find(BIN) == 0 then ui.folder = ALL end
  draw(p)
end
function ACTS.version(p, ui, t)
  local d = lib().list[ui.sel]
  d.at = math.max(1, math.min(#d.versions, d.at + t.by))
  measure(d)
  draw(p)
end
function ACTS.brush(p, ui)
  if not ui.ground then error("Choose an ore or a kind of ground first.", 0) end
  take_brush(p, { ground = ui.ground }, "Drag to lay it, Shift+drag to take it away. Q when you're done.")
end
function ACTS.eraser(p) take_brush(p, { erase = true }, "Drag over ore or ground to take it away. Q when you're done.") end
function ACTS.swap_all(p) swap(p) end
function ACTS.swap_area(p, ui)
  if not (ui.swap and ui.swap.to) then error("Choose what it should become.", 0) end
  take_brush(p, { swap = true }, "Drag over what should change. Q when you're done.")
end
function ACTS.save(p) save(p) end
function ACTS.save_new(p) save(p, true, p.gui.screen[BAR].row.new_name.text) end
function ACTS.reset(p, ui)
  local d = ui.editing and ui.editing.id and lib().list[ui.editing.id]
  start(p, d)
end
function ACTS.test(p, ui)
  local d = lib().list[ui.sel]
  benchview.open(p, library.current(d), d.name, "library", d.land)
  close(p)
end
function ACTS.test_drawing(p, ui)
  local d = ui.editing and ui.editing.id and lib().list[ui.editing.id]
  benchview.open(p, sandbox.keep(p), d and d.name or "your drawing", "sandbox", sandbox.land(sandbox.of(p), p.force))
  library.update(p)
end
benchview.back = function(p, from)
  if from == "sandbox" and ui_of(p).editing then return back(p) end
  p.exit_remote_view()
  open(p)
end
-- From a question's box: what the serf wants to build, open in the sandbox.
function library.show(p, id)
  safely(p, function()
    local d = lib().list[id]
    if not d or d.deleted then error("That design isn't in the library any more.", 0) end
    ui_of(p).sel = id
    start(p, d)
  end)
end
function ACTS.leave(p)
  sandbox.leave(p)
  library.update(p)
end

function library.on_click(e)
  local el = e.element
  if not (el and el.valid) then return end
  local t = el.tags
  local act = ACTS[t.serf_lib or ""]
  if not act or el.type == "textfield" then return end
  local p = game.get_player(e.player_index)
  local ui = ui_of(p)
  if ui.sel and not lib().list[ui.sel] then ui.sel = nil end  -- (another player deleted it)
  safely(p, act, p, ui, t)
end

function library.on_text(e)
  local el = e.element
  if not (el and el.valid and el.tags.serf_lib == "search") then return end
  local p = game.get_player(e.player_index)
  safely(p, function()
    local ui = ui_of(p)
    ui.search = el.text
    draw_list(window(p), ui)
  end)
end

function library.on_confirmed(e)
  local el = e.element
  if not (el and el.valid) then return end
  local what = el.tags.serf_lib
  if what ~= "new_folder" and what ~= "text" then return end
  local p = game.get_player(e.player_index)
  safely(p, ACTS[what], p, ui_of(p), {})
end

function library.on_elem(e)
  local el = e.element
  local what = el and el.valid and el.tags.serf_lib
  if not what then return end
  local p = game.get_player(e.player_index)
  safely(p, function()
    local ui = ui_of(p)
    if what == "swap_from" or what == "swap_to" then
      ui.swap = ui.swap or {}
      ui.swap[what:sub(6)] = el.elem_value
      return
    elseif what == "ground_ore" or what == "ground_tile" then
      local kind = what:sub(8)
      if not el.elem_value then ui.ground = nil return end
      ui.ground = { [kind] = el.elem_value }
      el.parent[kind == "ore" and "tile" or "ore"].elem_value = nil
      return ACTS.brush(p, ui)
    elseif what ~= "item" then
      return
    end
    if el.elem_value and sandbox.inside(p) and p.clear_cursor() then p.cursor_ghost = { name = el.elem_value } end
    el.elem_value = nil
  end)
end

function library.on_brush(e, away)
  if e.item ~= BRUSH then return end
  local p = game.get_player(e.player_index)
  local b = ui_of(p).brush
  if not b or e.surface ~= sandbox.of(p) then return end
  safely(p, function()
    if b.swap then
      if not away then swap(p, e.area) end
    else
      sandbox.paint(e.surface, e.area, b.ground, away or b.erase)
    end
  end)
end

---------------------------------------------------------------------- keeping up
-- The bar shows only in the sandbox: leaving it by the map's own ways hides it, and what was drawn stays.
function library.update(p)
  local ui = ui_of(p)
  local bar = p.gui.screen[BAR]
  local inside = ui.editing and sandbox.inside(p)
  if inside then
    if not bar then draw_bar(p) end
    sandbox.tick(p)
  elseif bar then
    ui.bar_location = bar.location
    bar.destroy()
  end
end

function library.tick()
  if not storage.library_ui or game.tick % 15 ~= 0 then return end
  for index, ui in pairs(storage.library_ui) do
    if ui.editing then
      local p = game.get_player(index)
      if p and p.connected then safely(p, library.update, p) end
    end
  end
end

return library
