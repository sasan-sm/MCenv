# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {
    "name": "MCenv", "author": "MCenv contributors <sasan.sm23@gmail.com>", "version": (1, 0, 0),
    "blender": (4, 2, 0), "location": "3D View > Sidebar > MCenv; Properties > World > MCenv",
    "description": "Independent Java world/OBJ import with Minecraft-inspired environment tools",
    "category": "Lighting",
}

from . import properties, engine, operators, ui, overlay, preferences, world_import


def register():
    properties.register()
    operators.register()
    ui.register()
    world_import.register()
    overlay.register()
    preferences.register()
    engine.register()


def unregister():
    world_import.unregister()
    overlay.unregister()
    preferences.unregister()
    engine.unregister()
    ui.unregister()
    operators.unregister()
    properties.unregister()
