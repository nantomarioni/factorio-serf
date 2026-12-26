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
