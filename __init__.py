# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {
    "name": "MCenv", "author": "MCenv contributors <sasan.sm23@gmail.com>", "version": (1, 0, 7),
    "blender": (4, 2, 0), "location": "3D View > Sidebar > MCenv; Properties > World > MCenv",
    "description": "Independent Java world/OBJ import with Minecraft-inspired environment tools",
    "category": "Lighting",
}

from . import properties, engine, operators, ui, overlay, preferences, world_import, world_preview, appearance, wireframes


def register():
    properties.register()
    operators.register()
    appearance.register()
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
    appearance.unregister()
    operators.unregister()
    properties.unregister()
