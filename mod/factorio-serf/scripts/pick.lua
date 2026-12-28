-- "Pick on map": a tool in the player's hand; each place they click, in the world or the map view, goes as a [gps] tag
-- into the text field of the window that asked for it. Q (clear cursor) puts the tool away.
local pick = {}
pick.TOOL = "factorio-serf-pick"
local into = {}  -- window -> function(player, text), the same on every peer: set while the scripts load

function pick.target(window, fn) into[window] = fn end

function pick.start(p, window)
  storage.picking = storage.picking or {}
  if not (p.clear_cursor() and p.cursor_stack and p.cursor_stack.set_stack { name = pick.TOOL }) then
    p.print("[serf] Your hand is full: empty it (Q) and try again.")
    return
  end
  storage.picking[p.index] = window
  p.create_local_flying_text { text = "Click a place. Q when you're done.", create_at_cursor = true }
end

function pick.tag(at, surface)
  return string.format("[gps=%d,%d,%s]", math.floor(at.x), math.floor(at.y), surface.name)
end

function pick.on_selected(e)
  if e.item ~= pick.TOOL then return end
  local p = game.get_player(e.player_index)
  local fn = into[(storage.picking or {})[e.player_index] or ""]
  if not fn then return end
  local at = e.cursor_position
  fn(p, pick.tag(at, e.surface))
  rendering.draw_circle { color = { 1, 0.7, 0.2 }, radius = 1.5, width = 4, target = at, surface = e.surface,
    players = { p }, time_to_live = 60 * 20 }
end

return pick
