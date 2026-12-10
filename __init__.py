# SPDX-License-Identifier: GPL-3.0-or-later
VERSION = (1, 0, 9)

bl_info = {
    "name": "MCenv",
    "author": "MCenv contributors <sasan.sm23@gmail.com>",
    "version": VERSION,
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > MCenv; Properties > World > MCenv",
    "description": "Independent Java world/OBJ import with Minecraft-inspired environment tools",
    "category": "Lighting",
}

from . import (
    properties,
    engine,
    operators,
    ui,
    overlay,
    preferences,
    world_import,
    world_preview,
    appearance,
    wireframes,
    texture_animation,
    material_tools,
)


def register():
    properties.register()
    operators.register()
    appearance.register()
    material_tools.register()
    texture_animation.register()
    wireframes.register()
    ui.register()
    world_import.register()
    world_preview.register()
    overlay.register()
    preferences.register()
    engine.register()


def unregister():
    world_preview.unregister()
    world_import.unregister()
    overlay.unregister()
    preferences.unregister()
    engine.unregister()
    ui.unregister()
    wireframes.unregister()
    texture_animation.unregister()
    material_tools.unregister()
    appearance.unregister()
    operators.unregister()
    properties.unregister()
