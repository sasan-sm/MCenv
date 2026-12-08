# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender 4.2+ regressions for environment UI, tint context and surface import.
Run in Blender --background --threads 1 --python-exit-code 1 --python this.py,
or use matching bpy Python. Synthetic worlds/resources only.
"""

from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys
import tempfile

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_surface_resources

spec = importlib.util.spec_from_file_location(
    "mcenv_210_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
scene = bpy.context.scene
p = scene.mc_env
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("2.1 PASS:", label, flush=True)


class Layout:
    """Records the real draw functions, validating every RNA property access."""

    def __init__(self, events=None):
        self.events = [] if events is None else events

    def box(self):
        return Layout(self.events)

    def row(self, **kwargs):
        return Layout(self.events)

    def column(self, **kwargs):
        return Layout(self.events)

    def grid_flow(self, **kwargs):
        return Layout(self.events)

    def panel_prop(self, data, key):
        getattr(data, key)
        return Layout(self.events), Layout(self.events) if getattr(data, key) else None

    def panel(self, identifier, **kwargs):
        return Layout(self.events), Layout(self.events)

    def label(self, **kwargs):
        self.events.append(("label", kwargs.get("text")))

    def separator(self):
        pass

    def prop(self, data, key, **kwargs):
        getattr(data, key)
        self.events.append(("prop", key))

    def prop_decorator(self, data, key):
        getattr(data, key)

    def template_ID(self, data, key, **kwargs):
        getattr(data, key)

    def prop_search(self, data, key, *args, **kwargs):
        getattr(data, key)

    def operator(self, key, **kwargs):
        self.events.append(("op", key))
        return SimpleNamespace()


ctx = SimpleNamespace(scene=scene, view_layer=bpy.context.view_layer)
layout = Layout()
addon.ui.MCENV_PT_environment.draw(SimpleNamespace(layout=layout), ctx)
check(
    layout.events
    == [("label", "Minecraft-inspired environment"), ("op", "mcenv.create")],
    "Before Create Environment only introduction/create are drawn",
)
check(
    not hasattr(bpy.types, "MCENV_PT_texture_shaders"),
    "No standalone Sidebar shader/animation panel registered",
)
keys = set(p.bl_rna.properties.keys())
check(
    not keys.intersection(
        {"shader_profile", "biome_texture_mode", "block_texture_set"}
    ),
    "Removed settings are absent from RNA, not hidden",
)
check(
    [s[0] for s in addon.ui.SECTIONS].index("stars")
    == [s[0] for s in addon.ui.SECTIONS].index("cloud") + 1,
    "Stars header immediately follows Clouds",
)
check(
    not any(k.startswith("stars_") for k in addon.ui.section_fields(p, "sky")),
    "Star settings removed from Sky Background",
)
check(
    len(addon.ui.section_fields(p, "stars")) == 5,
    "All five star controls moved to Stars",
)
check(
    not (ROOT / "shader_passes.py").exists()
    and not (ROOT / "textures/block/bb").exists(),
    "Removed shader module and block alternatives physically absent",
)
check(
    not (ROOT / "textures/environment/bb").exists(),
    "Environment asset folder renamed physically",
)
for key in ("sun_texture_set", "moon_texture_set"):
    prop = p.bl_rna.properties[key]
    check(
        [item.name for item in prop.enum_items] == ["Main", "Bare Bones"],
        key + " contains exactly Main/Bare Bones",
    )
p.sun_texture_set = p.moon_texture_set = "BARE_BONES"
from importlib import import_module

assets = import_module(addon.__name__ + ".assets")
check(
    assets.sun_image(p).get("mcenv_asset") == "environment/Bare Bones/sun.png",
    "Bare Bones sun loads from renamed folder",
)
for phase in range(8):
    p.moon_phase = str(phase)
    check(
        "/Bare Bones/celestial/moon/" in assets.moon_image(p).get("mcenv_asset", ""),
        "Bare Bones lunar phase %d loads" % phase,
    )
p.clouds = p.fog = p.wind = False
p.stars_resolution = "1024"
p.stars_count = 10
check(bpy.ops.mcenv.create() == {"FINISHED"}, "Create Environment works after cleanup")
p.time = 0
check(
    scene.world.node_tree.nodes["Star strength"].inputs[1].default_value > 0,
    "Stars emit at night",
)
p.stars = False
check(
    scene.world.node_tree.nodes["Star strength"].inputs[1].default_value == 0,
    "Stars checkbox actually disables shader emission",
)
p.stars = True
check(
    scene.world.node_tree.nodes["Star strength"].inputs[1].default_value > 0
    and p.stars_count == 10,
    "Re-enable preserves star settings",
)
layout = Layout()
addon.ui.MCENV_PT_environment.draw(SimpleNamespace(layout=layout), ctx)
labels = [value for kind, value in layout.events if kind == "label"]
check(
    labels.count("Texture Shaders") == 1,
    "Texture tools use one native collapsible header, not duplicate labels",
)
ops = [value for kind, value in layout.events if kind == "op"]
check(
    "mcenv.tint_mode" in ops and "mcenv.restore_finish" in ops,
    "Texture tools available after environment creation",
)
check(
    not {"mcenv.build_reference_shaders", "mcenv.finish_materials"}.intersection(ops),
    "Removed operations never drawn",
)
# Capture section order through the same real section helper.
order = []
original_section = addon.ui.section


def record_section(layout, settings, key, *args):
    order.append(key)
    return original_section(layout, settings, key, *args)


addon.ui.section = record_section
addon.ui.MCENV_PT_environment.draw(SimpleNamespace(layout=Layout()), ctx)
addon.ui.section = original_section
check(
    order.index("shaders") + 1 == order.index("animate")
    and order.index("shaders") < order.index("tools"),
    "Texture Shaders immediately precedes Animate, outside Blender tools",
)

# Native material with driven tint; real Properties editor context has no
# selected_objects member. Both operators and draw must use the View Layer.
bpy.ops.object.select_all(action="DESELECT")
bpy.ops.mesh.primitive_plane_add()
obj = bpy.context.object
obj.name = "Tint context fixture"
image = bpy.data.images.new("oak_leaves.png", width=2, height=2)
image.pixels[:] = [0.5, 0.5, 0.5, 1] * 4


class Missing:
    def read(self, path):
        return None

    def json(self, path):
        return {}


owner = SimpleNamespace(
    scene=scene,
    resources=Missing(),
    image_cache={"minecraft:block/oak_leaves": image},
    images=[],
    missing_textures=set(),
)
mat = bpy.data.materials.new("oak_leaves")
wm = import_module(addon.__name__ + ".world_materials")
wm.prepare_material(
    owner, mat, "minecraft:block/oak_leaves", ("minecraft:oak_leaves", ()), True
)
obj.data.materials.append(mat)
properties = next(
    area for area in bpy.context.screen.areas if area.type == "PROPERTIES"
)
properties.spaces.active.context = "WORLD"
with bpy.context.temp_override(
    area=properties, selected_objects=[], object=None, active_object=None
):
    check(
        not bpy.context.selected_objects and bpy.context.object is None,
        "Regression uses World Properties with empty editor-local selection",
    )
    check(
        bpy.ops.mcenv.tint_mode(mode="ENABLE") == {"FINISHED"},
        "Add Color executes from World Properties",
    )
    copy = obj.active_material
    check(copy != mat, "Add Color uses a restorable selected-only copy")
    check(
        bpy.ops.mcenv.tint_mode(mode="MANUAL") == {"FINISHED"},
        "Manual Color executes from World Properties",
    )
    mix = copy.node_tree.nodes["Add Color"]
    check(
        len(copy.node_tree.animation_data.drivers) == 0,
        "Manual Color removes copied RGB drivers",
    )
    tint = addon.material_tools.mix_sockets(mix)[2]
    tint.default_value = (0.82, 0.16, 0.04, 1)
    p.biome = "DESERT"
    scene.frame_set(2)
    check(
        abs(tint.default_value[0] - 0.82) < 1e-6,
        "Manual tint survives biome and frame changes",
    )
    layout = Layout()
    addon.material_tools.draw(layout, bpy.context)
    check(
        ("prop", "default_value") in layout.events,
        "World Properties exposes active material tint color",
    )
    check(
        bpy.ops.mcenv.restore_finish() == {"FINISHED"} and obj.active_material == mat,
        "Restore works in World Properties and reinstates exact original",
    )
bpy.ops.mcenv.remove()

# Final import geometry, across a chunk seam, in all three grouping modes.
with tempfile.TemporaryDirectory(prefix="mcenv_210_") as temp:
    root = Path(temp)
    pack = create_surface_resources(root / "resources.zip")
    blocks = {
        (x, y, z): "minecraft:stone"
        for x in range(14, 18)
        for z in range(4)
        for y in range(-12, 1)
    }
    # Buried tunnel: floor/walls exposed to air, but not part of the exterior.
    for x in range(14, 18):
        blocks.pop((x, -7, 1))
        blocks.pop((x, -6, 1))
    # Surface ocean at two adjacent columns, complete to its bed.
    for x in (15, 16):
        for y in range(-4, 1):
            blocks[x, y, 2] = "minecraft:water"
    blocks[15, -2, 2] = "minecraft:seagrass"
    blocks[16, -1, 2] = "minecraft:kelp"
    # Tall decoration and elevated wooden building remain above the land.
    for y in range(1, 6):
        blocks[14, y, 0] = "minecraft:oak_log"
    blocks[14, 6, 0] = "minecraft:oak_leaves"
    blocks[17, 3, 0] = "minecraft:oak_planks"
    s = scene.mcenv_world
    s.folder = str(create_world(root / "world", blocks))
    s.resources = str(pack)
    s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z = (14, -12, 0, 17, 6, 3)
    s.environment = False
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        counts = {}
        for enabled in (False, True):
            s.surface_only = enabled
            session = addon.world_import.ImportSession(bpy.context)
            try:
                for _ in session.run():
                    pass
                counts[enabled] = (
                    session.blocks,
                    sum(len(o.data.polygons) for o in session.collection.objects),
                )
                check(
                    bool(session.collection.get("mcenv_surface_only")) == enabled,
                    mode + " stores surface-only provenance",
                )
                if enabled:
                    check(
                        session.skipped_blocks > 0
                        and not session.surface.keeps((15, -8, 1)),
                        mode + " discards underground tunnel cells",
                    )
                    check(
                        all(session.surface.keeps((15, y, 2)) for y in range(-5, 1)),
                        mode + " keeps water, aquatic plants and seabed",
                    )
                    check(
                        all(session.surface.keeps((14, y, 0)) for y in range(7)),
                        mode + " keeps tree/trunk above terrain",
                    )
                    check(
                        session.surface.keeps((17, 3, 0)),
                        mode + " keeps elevated structure",
                    )
                    water = [
                        m
                        for m in session.materials
                        if m.get("mcenv_block") == "minecraft:water"
                    ]
                    check(
                        bool(water), mode + " produces actual water material/geometry"
                    )
                    if mode == "BLOCKS":
                        xyz = {
                            tuple(o["mcenv_xyz"]) for o in session.collection.objects
                        }
                        check(
                            (15, -5, 2) in xyz
                            and (15, -2, 2) in xyz
                            and (15, -8, 1) not in xyz,
                            "Actual block objects match retained seabed and removed cave",
                        )
                    else:
                        check(
                            min(
                                v.co.z
                                for o in session.collection.objects
                                for v in o.data.vertices
                            )
                            > 0,
                            mode + " no deep cut-wall mesh survives",
                        )
            finally:
                session.close(rollback=True)
        check(
            counts[True][0] < counts[False][0],
            mode + " processes fewer blocks than normal import",
        )
        check(
            counts[True][1] < counts[False][1],
            mode + " generates fewer mesh faces than normal import",
        )
        print("2.1 METRICS:", mode, counts, flush=True)
    s.surface_only = False

addon.unregister()
check(not hasattr(bpy.types.Scene, "mc_env"), "Addon unregister cleans up properties")
print("MCENV_210_ALL_PASSED:", checks, flush=True)
