# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import engine


def status_lines(layout, message):
    """Wrap help/status text without clipping it to a fixed character slice."""
    import textwrap

    region = getattr(bpy.context, "region", None)
    width = getattr(region, "width", 320)
    scale = max(0.5, bpy.context.preferences.system.ui_scale)
    columns = max(18, int(width / (7.5 * scale)) - 5)
    for line in textwrap.wrap(str(message), width=columns) or [""]:
        layout.label(text=line)


# Environment sections in the World Properties editor.
def section_fields(p, section):
    if section == "sun":
        return [
            "sun_angle",
            "sun_strength",
            "ambient_strength",
            "moon_angle",
            "night_strength",
            "sky_light_strength",
        ]
    if section == "sky":
        if p.sky_mode == "CUSTOM":
            return [
                "sky_mode",
                "background_image",
                "background_type",
                "background_stretch"
                if p.background_type == "IMAGE"
                else "background_rotation",
                "twilight",
            ]
        return [
            "sky_mode",
            "sun_texture_set",
            "sun_image",
            "sun_tilt",
            "sun_scale",
            "moon_texture_set",
            "moon_image",
            "moon_phase",
            "moon_tilt",
            "moon_scale",
            "twilight",
        ]
    if section == "stars":
        return [
            "stars_resolution",
            "stars_count",
            "stars_size",
            "stars_size_random",
            "stars_strength",
        ]
    if section == "cloud":
        return [
            "cloud_mode",
            "cloud_image",
            "cloud_speed",
            "cloud_offset",
            "cloud_height",
            "cloud_size",
            "cloud_blocks",
            "cloud_thickness",
            "cloud_coverage",
            "cloud_seed",
        ]
    if section == "ground":
        return ["ground_follow_biome", "ground_image"]
    if section == "fog":
        return (
            ["fog_sky", "fog_custom"]
            + (["fog_color"] if p.fog_custom else [])
            + ["fog_custom_object"]
            + (["fog_object_color"] if p.fog_custom_object else [])
            + ["fog_distance", "fog_size", "fog_height"]
        )
    if section == "wind":
        return [
            "wind_speed",
            "wind_strength",
            "wind_direction",
            "wind_directional_speed",
            "wind_directional_strength",
        ]
    return []


BIOME_FIELDS = [
    "grass_color",
    "foliage_color",
    "dry_foliage_color",
    "water_color",
    "oak_color",
    "spruce_color",
    "birch_color",
    "jungle_color",
    "acacia_color",
    "dark_oak_color",
    "mangrove_color",
]
SECTIONS = [
    ("sun", "Environment Lighting", None),
    ("sky", "Sky Background", None),
    ("colors", "Scene Colors", None),
    ("cloud", "Clouds", "clouds"),
    ("stars", "Stars", "stars"),
    ("ground", "Ground", "ground"),
    ("fog", "Fog", "fog"),
]


def field(layout, p, key):
    prop = p.bl_rna.properties[key]
    if prop.type == "POINTER":
        col = layout.column()
        row = col.row(align=True)
        row.template_ID(p, key, text=prop.name)
        op = row.operator("mcenv.load_image", text="", icon="FILE_FOLDER")
        op.property_name = key
        if not getattr(p, key):
            if key == "sun_image":
                col.label(
                    text="Default: "
                    + ("Bare Bones" if p.sun_texture_set == "BARE_BONES" else "Main")
                    + " sun.png",
                    icon="TEXTURE",
                )
            elif key == "moon_image":
                col.label(
                    text="Default: "
                    + ("Bare Bones" if p.moon_texture_set == "BARE_BONES" else "Main")
                    + " moon phase",
                    icon="TEXTURE",
                )
            elif key == "ground_image":
                col.label(text="Default: main/grass_block_top.png", icon="TEXTURE")
    elif key in {
        "ground_follow_biome",
        "twilight",
        "biome_atmosphere",
        "fog_sky",
        "fog_custom",
        "fog_custom_object",
    }:
        row = layout.row(align=True)
        row.use_property_split = False
        row.alignment = "LEFT"
        row.prop(p, key)
    else:
        layout.prop(p, key)


def section(layout, p, key, title, toggle=None):
    header, body = layout.panel_prop(p, "fold_" + key)
    header.use_property_split = False
    header.use_property_decorate = False
    if toggle:
        header.prop(p, toggle, text="")
    header.label(text=title)
    if body is None:
        return None
    body.use_property_split = True
    body.use_property_decorate = True
    body.enabled = not toggle or getattr(p, toggle)
    if key in {"cloud", "stars"}:
        body.enabled = body.enabled and p.dimension == "OVERWORLD"
    col = body.column()
    for name in section_fields(p, key):
        target = col.column()
        if key == "sun" and name not in {"ambient_strength", "sky_light_strength"}:
            target.enabled = p.dimension == "OVERWORLD"
        field(target, p, name)
    if key == "colors":
        overworld = col.column()
        overworld.enabled = p.dimension == "OVERWORLD"
        overworld.label(text="Overworld / Day")
        color_grid(
            overworld, p, ["day_sky", "day_clouds", "day_sunlight", "day_ambient"]
        )
        overworld.separator()
        overworld.label(text="Overworld / Night")
        color_grid(
            overworld, p, ["night_sky", "night_clouds", "night_stars", "night_ambient"]
        )
        for dimension, prefix, title in (
            ("NETHER", "nether", "Nether"),
            ("END", "end", "End"),
        ):
            col.separator()
            group = col.column()
            group.enabled = p.dimension == dimension
            group.label(text=title)
            # The checkbox restores the biome/pack default; editing the swatch
            # activates custom color automatically, without a hidden override.
            row = group.row(align=True)
            row.prop(p, prefix + "_sky")
            row.prop(p, prefix + "_sky_override", text="", icon="COLOR")
            group.prop(p, prefix + "_ambient")
    return body


def color_grid(layout, p, keys):
    col = layout.column()
    for key in keys:
        col.prop(p, key)


def animate_section(layout, scene):
    p = scene.mc_env
    body = section(layout, p, "animate", "Animate", "animate")
    if body is None:
        return
    col = body.column()
    col.enabled = p.animate
    # Native English labels and left-aligned checkbox before its text (LTR).
    for key in ("preview_day_cycle", "texture_animate"):
        row = col.row(align=True)
        row.use_property_split = False
        row.alignment = "LEFT"
        row.prop(p, key)
        if key == "preview_day_cycle" and p.preview_day_cycle:
            col.prop(p, "cycle_frames")
        if key == "texture_animate":
            sub = col.column(align=True)
            sub.enabled = p.texture_animate
            sub.prop(p, "texture_fps")
            sub.operator(
                "mcenv.bind_atlas", text="Detect Selected .mcmeta", icon="TEXTURE"
            )
            op = sub.operator("mcenv.bind_atlas", text="Force Selected Vertical Strips")
            op.force_strips = True
            sub.label(text="Native imports animate automatically.")
    col.separator()
    col.label(text="Objects", icon="OUTLINER_OB_MESH")
    col.prop_search(p, "animation_candidate", scene, "objects", text="Object")
    row = col.row(align=True)
    row.operator("mcenv.animation_add", text="Add", icon="ADD")
    row.operator("mcenv.animation_add", text="Add Selected").use_selected = True
    for index, item in enumerate(p.animation_objects):
        box = col.box()
        box.use_property_split = False
        row = box.row(align=True)
        row.prop(item, "enabled", text="")
        row.label(
            text=item.object.name if item.object else "Missing object",
            icon="MESH_DATA" if item.object else "ERROR",
        )
        row.operator("mcenv.animation_remove", text="", icon="X").index = index
        settings = box.column(align=True)
        settings.enabled = item.enabled and item.object is not None
        settings.prop(item, "mode", text="Motion")
        settings.prop(item, "influence")
    col.label(text="Motion follows the Wind settings below.", icon="INFO")
    if not p.wind:
        col.label(text="Enable Wind to move listed objects.", icon="INFO")


class MCENV_PT_environment(bpy.types.Panel):
    bl_label = "MCenv"
    bl_idname = "MCENV_PT_environment"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "world"
    bl_order = 1001

    @classmethod
    def poll(cls, context):
        return context.scene is not None

    def draw_header(self, context):
        self.layout.label(text="", icon="WORLD")

    def draw(self, context):
        layout = self.layout
        p = context.scene.mc_env
        layout.use_property_split = True
        layout.use_property_decorate = True
        if not p.enabled:
            layout.label(text="Minecraft-inspired environment")
            layout.operator("mcenv.create", icon="WORLD")
            return
        err = engine._ERRORS.get(context.scene.as_pointer())
        if err:
            box = layout.box()
            box.alert = True
            box.label(text=err, icon="ERROR")
        # Icon opens the circular dial (right-click it for Add to Quick Favorites;
        # a static label keeps stored favorites from showing stale values) and the
        # native field beside it is drag-editable, wrapping around the day.
        for key, operator, icon in [
            ("time", "mcenv.time_dial", "TIME"),
            ("rotation", "mcenv.rotation_dial", "DRIVER_ROTATIONAL_DIFFERENCE"),
        ]:
            row = layout.row(align=True)
            row.operator_context = "INVOKE_DEFAULT"
            row.operator(operator, text=key.title(), icon=icon)
            row.prop(p, key, text="")
        for key, title, toggle in SECTIONS:
            section(layout, p, key, title, toggle)
        header, box = layout.panel("mcenv_environment_biomes", default_closed=False)
        header.label(text="Biomes / Dimensions", icon="WORLD")
        if box is not None:
            draw_biomes(box, p)
        body = section(layout, p, "shaders", "Texture Shaders")
        if body is not None:
            from .material_tools import draw as draw_material_tools

            draw_material_tools(body, context)
        animate_section(layout, context.scene)
        section(layout, p, "wind", "Wind", "wind")
        body = section(layout, p, "tools", "Blender Tools")
        if body is not None:
            draw_tools(body, context.scene)


def draw_biomes(box, p):
    box.prop(p, "dimension")
    box.prop(p, "biome")
    if p.dimension == "END":
        box.prop(p, "end_texture_set")
    if p.biome == "CUSTOM":
        color_grid(box, p, BIOME_FIELDS)
    else:
        box.operator("mcenv.custom_biome", icon="COLOR")
    box.prop(p, "biome_scope")
    box.operator("mcenv.detect_biome", icon="MATERIAL")
    box.operator("mcenv.restore_biome", icon="LOOP_BACK")
    box.label(text="Native world imports already include MCenv tints.", icon="INFO")
    box.label(text="Bound materials follow biome changes automatically.")
    box.label(text="OBJ / MCprep materials can be bound with Detect.")
    field(box, p, "biome_atmosphere")


def draw_tools(layout, scene):
    from .wireframes import draw as draw_wireframes

    draw_wireframes(layout, scene)
    col = layout.column()
    col.operator("mcenv.bind_wind", icon="MOD_WAVE")
    col.operator("mcenv.remove_wind")
    layout.separator()
    row = layout.row(align=True)
    row.operator("mcenv.import_preset", text="Import Preset")
    row.operator("mcenv.export_preset", text="Export Preset")
    layout.label(text="Images are stored in .blend, not presets.", icon="INFO")
    layout.separator()
    layout.operator("mcenv.reset", icon="LOOP_BACK")
    layout.operator("mcenv.remove", icon="TRASH")


def register():
    bpy.utils.register_class(MCENV_PT_environment)


def unregister():
    bpy.utils.unregister_class(MCENV_PT_environment)
