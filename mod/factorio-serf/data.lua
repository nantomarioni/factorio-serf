-- "Teach serf": hold a blueprint or blueprint book and click this (or press the key) to put it in your serf's
-- design library.
data:extend {
  {
    type = "custom-input",
    name = "factorio-serf-teach",
    key_sequence = "CONTROL + SHIFT + T",
    consuming = "none",
    action = "lua",
  },
  {
    type = "shortcut",
    name = "factorio-serf-teach",
    order = "z[serf]",
    action = "lua",
    associated_control_input = "factorio-serf-teach",
    icon = "__base__/graphics/icons/blueprint.png",
    icon_size = 64,
    small_icon = "__base__/graphics/icons/blueprint.png",
    small_icon_size = 64,
  },
  -- "Serf tasks": the window with what each serf is doing, its plan's steps and its queue
  {
    type = "custom-input",
    name = "factorio-serf-tasks",
    key_sequence = "CONTROL + SHIFT + J",
    consuming = "none",
    action = "lua",
  },
  -- "Pick on map" in the serf's windows (scripts/pick.lua): click a place, its coordinates go into the text
  {
    type = "selection-tool",
    name = "factorio-serf-pick",
    icon = "__base__/graphics/icons/signal/signal-map-marker.png",
    icon_size = 64,
    flags = { "only-in-cursor", "spawnable", "not-stackable" },
    hidden = true,
    stack_size = 1,
    select = { border_color = { 1, 0.7, 0.2 }, cursor_box_type = "copy", mode = { "nothing" } },
    alt_select = { border_color = { 1, 0.7, 0.2 }, cursor_box_type = "copy", mode = { "nothing" } },
  },
  -- The chat window: questions about the player's own game (scripts/chat.lua)
  {
    type = "custom-input",
    name = "factorio-serf-chat",
    key_sequence = "CONTROL + SHIFT + K",
    consuming = "none",
    action = "lua",
  },
  {
    type = "shortcut",
    name = "factorio-serf-chat",
    order = "z[serf]-b",
    action = "lua",
    associated_control_input = "factorio-serf-chat",
    icon = "__base__/graphics/icons/signal/signal-question-mark.png",
    icon_size = 64,
    small_icon = "__base__/graphics/icons/signal/signal-question-mark.png",
    small_icon_size = 64,
  },
}
