# SPDX-License-Identifier: GPL-3.0-or-later
"""2.2.3 headless Blender RNA, geometry, shader layout and lighting tests.
Run: python tests/run_bpy.py tests/blender_223.py
Fixtures are synthetic; no user world or Minecraft client is required.
"""

from pathlib import Path
from types import SimpleNamespace
import importlib.util
import importlib
import sys
import tempfile
import tomllib
import zipfile

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_surface_resources

spec = importlib.util.spec_from_file_location(
    "mcenv_223_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
layout = importlib.import_module(spec.name + ".node_layout")
wm = importlib.import_module(spec.name + ".world_materials")
models = importlib.import_module(spec.name + ".world_models")
scene = bpy.context.scene
p = scene.mc_env
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("2.2.3 PASS:", label, flush=True)


def close(a, b):
    return all(abs(x - y) < 1e-5 for x, y in zip(a, b))


def sync():
    addon.engine.sync(scene)
    assert not addon.engine._ERRORS, addon.engine._ERRORS


def no_overlap(nodes):
    nodes = [n for n in nodes if n.type != "FRAME"]
    for i, a in enumerate(nodes):
        for b in nodes[i + 1 :]:
            if a.parent != b.parent:
                continue
            ax, ay = a.location
            bx, by = b.location
            if (
                ax < bx + b.width + 50
                and bx < ax + a.width + 50
                and ay > by - layout.node_height(b) - 50
                and by > ay - layout.node_height(a) - 50
            ):
                return False
    return True


check(addon.bl_info["version"] >= (1, 0, 9), "Addon version includes 2.2.3")
check(
    tomllib.loads((ROOT / "blender_manifest.toml").read_text())["version"]
    == ".".join(map(str, addon.bl_info["version"])),
    "Manifest version matches bl_info",
)
p.clouds = p.fog = p.wind = p.ground = False
p.stars_count = 20
check(bpy.ops.mcenv.create() == {"FINISHED"}, "Environment created without errors")
t = scene.world.node_tree
for section, _, _ in layout.WORLD_SECTIONS:
    check(t.nodes.get("MCenv Layout " + section) is not None, "World frame: " + section)
check(
    all(n.parent for n in t.nodes if n.type != "FRAME"),
    "All owned World nodes belong to visual groups",
)
check(no_overlap(t.nodes), "World nodes have conservative nonoverlapping bounds")
check(
    all(n.label for n in t.nodes if n.type == "FRAME"),
    "World groups include visible comment labels",
)
# Color edits and animation must never undo a user's hand layout.
t.nodes["Star blend"].location.y -= 150
saved = tuple(t.nodes["Star blend"].location)
scene.frame_set(2)
sync()
check(
    tuple(t.nodes["Star blend"].location) == saved,
    "Unchanged topology preserves manual node locations",
)

check(addon.ui.SECTIONS[0][1] == "Environment Lighting", "Lighting panel renamed")
check(
    addon.ui.section_fields(p, "sun")[-1] == "sky_light_strength",
    "Sky Light Strength is the last lighting control",
)
check(
    p.sky_light_strength == 0,
    "New illumination defaults to zero for old scene compatibility",
)
check(
    t.nodes["Sky illumination"].inputs["Color"].links[0].from_node
    == t.nodes["Base sky"],
    "Sky illumination uses actual background before celestial sprites",
)
check(
    t.nodes["Camera sky / ambient"].inputs[1].links[0].from_node
    == t.nodes["Ambient + sky light"],
    "Non-camera rays receive ambient plus sky light",
)
check(
    t.nodes["Camera sky / ambient"].inputs[2].links[0].from_node
    == t.nodes["Visible sky"],
    "Camera background remains independent",
)

p.dimension = "NETHER"
p.biome = "CRIMSON_FOREST"
sync()
check(
    close(
        addon.engine.dimension_fog(p),
        addon.engine.rgb(addon.engine.NETHER_FOG.get(p.biome, "330808")),
    ),
    "Nether retains biome sky by default",
)
p.nether_sky = (0.3, 0.04, 0.01)
p.nether_ambient = (0.13, 0.06, 0.02)
p.sky_light_strength = 40
sync()
check(
    p.nether_sky_override
    and close(t.nodes["Base sky"].inputs[1].default_value[:3], p.nether_sky),
    "Editing Nether swatch changes Nether sky",
)
check(
    close(t.nodes["Ambient"].inputs[0].default_value[:3], p.nether_ambient),
    "Nether ambient swatch controls illumination",
)
check(
    t.nodes["Sky illumination"].inputs["Strength"].default_value == 40,
    "Large sky-light multiplier is not clamped",
)
night_sky = tuple(t.nodes["Base sky"].inputs[1].default_value)
p.time = 1
sync()
check(
    close(t.nodes["Base sky"].inputs[1].default_value, night_sky),
    "Nether has no day/night sky cycle",
)
p.nether_sky_override = False
sync()
check(
    not close(t.nodes["Base sky"].inputs[1].default_value[:3], p.nether_sky),
    "Nether custom toggle restores biome color",
)

p.dimension = "END"
p.end_sky = (0.06, 0.015, 0.14)
p.end_ambient = (0.15, 0.11, 0.3)
sync()
check(
    close(t.nodes["End sky tint"].inputs[2].default_value[:3], p.end_sky),
    "End sky swatch tints directional texture",
)
check(
    close(t.nodes["Ambient"].inputs[0].default_value[:3], p.end_ambient),
    "End ambient is independent",
)
end_color = tuple(t.nodes["End sky tint"].inputs[2].default_value)
p.nether_sky = (0.8, 0.01, 0.01)
p.nether_ambient = (0.7, 0.1, 0.1)
p.time = 14
sync()
check(
    close(t.nodes["End sky tint"].inputs[2].default_value, end_color),
    "Nether settings do not affect End",
)
check(
    close(t.nodes["Ambient"].inputs[0].default_value[:3], p.end_ambient),
    "End ambient not affected by Nether or day/night",
)
check(no_overlap(t.nodes), "Lazily added End nodes are also arranged")

p.dimension = "OVERWORLD"
p.biome_atmosphere = False
p.twilight = False
p.time = 12
sync()
check(
    close(t.nodes["Base sky"].inputs[1].default_value[:3], p.day_sky),
    "Overworld still uses its own day colors",
)
image = bpy.data.images.new("223 Custom background", width=4, height=2)
image.pixels[:] = [0.2, 0.3, 0.4, 1] * 8
p.background_image = image
p.sky_mode = "CUSTOM"
sync()
check(
    t.nodes["Base sky"].inputs[1].is_linked,
    "Custom background feeds same sky illumination path",
)
p.sky_mode = "MINECRAFT"
sync()


# Final cloud occupancy -> shell, regardless of random/custom generation mode.
def shell_check(mesh):
    bounds = [tuple(round(v, 5) for v in vertex.co) for vertex in mesh.vertices]
    # An internal interface would appear twice at identical corner positions.
    faces = [tuple(sorted(bounds[i] for i in poly.vertices)) for poly in mesh.polygons]
    return len(faces) == len(set(faces))


p.cloud_blocks = 0
p.cloud_size = 137.3  # Noninteger cell size also exercises rounding.
p.cloud_thickness = 3.7
p.cloud_mode = "FADED"
p.cloud_coverage = 1
p.cloud_image = None
sync()
cloud = addon.engine.owned(scene, "Clouds")
check(
    len(cloud.data.polygons) == 2 * 32 * 32 + 4 * 32,
    "Faded full cloud field contains only exterior shell",
)
check(shell_check(cloud.data), "Faded cloud mesh has no duplicate internal interfaces")
for mode in ("NORMAL", "FADED"):
    p.cloud_mode = mode
    for coverage, seed in ((0.2, 3), (0.7, 11), (0.95, 7)):
        p.cloud_coverage = coverage
        p.cloud_seed = seed
        sync()
        check(
            shell_check(cloud.data),
            f"No internal faces: {mode}, coverage={coverage}, seed={seed}",
        )
mask = bpy.data.images.new("223 cloud mask", width=4, height=4)
mask.pixels[:] = [
    c
    for y in range(4)
    for x in range(4)
    for c in ((1, 1, 1, 1) if x < 3 and y < 2 else (0, 0, 0, 0))
]
p.cloud_image = mask
p.cloud_mode = "FADED"
sync()
check(
    shell_check(cloud.data) and len(cloud.data.polygons) > 0,
    "Custom cloud texture removes only connected-cell interfaces",
)
p.cloud_thickness = 0
sync()
check(
    all(abs(poly.normal.z) > 0.99 for poly in cloud.data.polygons),
    "Zero thickness remains flat",
)
p.cloud_thickness = 3.7
p.cloud_image = None

# Native materials, tint insertions, finish insertions/removal and duplicates.
with tempfile.TemporaryDirectory(prefix="mcenv_223_") as folder:
    folder = Path(folder)
    client = create_surface_resources(folder / "assets.zip")
    resources = models.Resources(str(client))
    owner = SimpleNamespace(
        scene=scene,
        resources=resources,
        images=[],
        image_cache={},
        missing_textures=set(),
    )
    mat = bpy.data.materials.new("223 native grass")
    gray = bpy.data.images.new("223 gray grass", width=2, height=2)
    gray.pixels[:] = [0.5, 0.5, 0.5, 1] * 4
    owner.image_cache["minecraft:block/stone"] = gray
    wm.prepare_material(
        owner, mat, "minecraft:block/stone", ("minecraft:grass_block", ()), True
    )
    check(
        no_overlap(mat.node_tree.nodes),
        "Native texture/tint/BSDF/output layout has no overlaps",
    )
    p.material_saturation = 0.6
    addon.appearance.finish(scene, mat)
    check(no_overlap(mat.node_tree.nodes), "Inserted saturation stage is arranged")
    p.material_saturation = 1
    addon.appearance.finish(scene, mat)
    check(no_overlap(mat.node_tree.nodes), "Removing saturation stage rearranges graph")

    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    external = bpy.data.materials.new("oak_leaves")
    external.use_nodes = True
    tex = external.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = gray
    external.node_tree.links.new(
        tex.outputs["Color"],
        external.node_tree.nodes["Principled BSDF"].inputs["Base Color"],
    )
    obj.data.materials.append(external)
    check(
        bpy.ops.mcenv.tint_mode(mode="ENABLE") == {"FINISHED"},
        "Add Color operator creates selected-object tint copy",
    )
    bound = obj.active_material
    check(
        bound != external and no_overlap(bound.node_tree.nodes),
        "Add Color leaves source intact and arranges copy",
    )
    for _ in range(3):
        bpy.ops.mcenv.tint_mode(mode="MANUAL")
    check(
        len([n for n in bound.node_tree.nodes if n.get("mcenv_tint")]) == 1,
        "Repeated Add Color / Manual never stacks duplicate tints",
    )
    check(
        no_overlap(bound.node_tree.nodes), "Repeated tint edits remain neatly laid out"
    )

    # OBJ import path arranges even when pixel sharpening is disabled.
    (folder / "test.mtl").write_text("newmtl stone\nKd 0.5 0.5 0.5\n")
    (folder / "test.obj").write_text(
        "mtllib test.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nusemtl stone\nf 1 2 3\n"
    )
    check(
        bpy.ops.mcenv.import_world_obj(filepath=str(folder / "test.obj"), nearest=False)
        == {"FINISHED"},
        "OBJ import succeeds",
    )
    imported = [o for o in scene.objects if o.get("mcenv_import_source") == "OBJ"]
    check(
        all(
            no_overlap(m.node_tree.nodes)
            for o in imported
            for m in o.data.materials
            if m and m.use_nodes
        ),
        "OBJ materials receive shared layout",
    )
    resources.close()

    # A real NBT region + partial snow JSON exercises the entire import path.
    import json

    faces = {d: {"texture": "#all", "cullface": d} for d in models.DIRECTIONS}
    with zipfile.ZipFile(client, "a") as archive:
        for name, payload in {
            "blockstates/snow": {"variants": {"": {"model": "block/test_snow"}}},
            "models/block/test_snow": {
                "textures": {"all": "block/stone"},
                "elements": [{"from": [0, 0, 0], "to": [16, 2, 16], "faces": faces}],
            },
        }.items():
            archive.writestr("assets/minecraft/" + name + ".json", json.dumps(payload))
    blocks = {
        (x, y, z): "minecraft:stone"
        for x in range(5)
        for z in range(5)
        for y in range(3 if x < 2 else 4)
    }
    blocks.update(
        {
            (x, 3 if x < 2 else 4, z): "minecraft:snow"
            for x in range(5)
            for z in range(5)
        }
    )
    s = scene.mcenv_world
    s.folder = str(create_world(folder / "snow_world", blocks))
    s.resources = str(client)
    s.dimension = "OVERWORLD"
    s.surface_only = True
    s.environment = False
    s.center = False
    s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z = (0, 0, 0, 4, 6, 4)
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        for visible in (False, True):
            s.mode, s.visible_faces_only = mode, visible
            session = addon.world_import.ImportSession(bpy.context)
            try:
                for _ in session.run():
                    pass
                check(
                    session.surface.keeps((3, 3, 2))
                    and session.surface.keeps((1, 2, 2)),
                    f"{mode}, visible={visible}: snow support survives full importer",
                )
                check(
                    not session.surface.keeps((3, 1, 2)),
                    f"{mode}, visible={visible}: deep terrain remains filtered",
                )
                # Minecraft west cliff face at x=2,y=3,z=2 -> Blender x=2,z=3,y=-2.
                cliff = []
                for ob in session.collection.objects:
                    for poly in ob.data.polygons:
                        center = poly.center + ob.location
                        if (
                            abs(center.x - 2) < 1e-5
                            and abs(center.z - 3.5) < 1e-5
                            and abs(center.y + 2.5) < 1e-5
                            and poly.normal.x < -0.99
                        ):
                            cliff.append(poly)
                check(
                    bool(cliff),
                    f"{mode}, visible={visible}: actual cliff side beside thin snow is present",
                )
            finally:
                session.close(rollback=True)

    # Reordered JSON must preserve an explicit disabled override.
    p.nether_sky_override = p.end_sky_override = False
    preset = addon.operators.preset_data(p)
    preset["settings"] = dict(sorted(preset["settings"].items(), reverse=True))
    preset_path = folder / "preset.json"
    preset_path.write_text(json.dumps(preset))
    check(
        bpy.ops.mcenv.import_preset(filepath=str(preset_path)) == {"FINISHED"},
        "New settings survive reordered preset import",
    )
    check(
        not p.nether_sky_override and not p.end_sky_override,
        "Preset booleans are restored after color callbacks regardless of key order",
    )

    # CPU Cycles renders prove energy reaches a diffuse surface, not just a
    # socket. Camera pixels remain unchanged while non-camera rays get brighter.
    for ob in scene.objects:
        ob.hide_render = True
    p.dimension = "NETHER"
    p.nether_sky = (0.12, 0.025, 0.008)
    p.ambient_strength = 0
    p.fog = p.clouds = p.ground = False
    bpy.ops.mesh.primitive_plane_add(size=200)
    plane = bpy.context.object
    plane.hide_render = False
    diffuse = bpy.data.materials.new("223 Render diffuse")
    diffuse.use_nodes = True
    diffuse.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (
        0.6,
        0.6,
        0.6,
        1,
    )
    diffuse.node_tree.nodes["Principled BSDF"].inputs[
        "Specular IOR Level"
    ].default_value = 0
    plane.data.materials.append(diffuse)
    bpy.ops.object.camera_add(location=(0, 0, 5))
    camera = bpy.context.object
    scene.camera = camera
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 1
    scene.render.resolution_x = scene.render.resolution_y = 16
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_mode = "RGBA"

    def pixel_render(label):
        scene.render.filepath = str(folder / (label + ".exr"))
        bpy.ops.render.render(write_still=True)
        im = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixel = tuple(im.pixels[4 * (8 * 16 + 8) : 4 * (8 * 16 + 8) + 3])
        bpy.data.images.remove(im)
        return pixel

    p.sky_light_strength = 0
    sync()
    dark = pixel_render("dark")
    p.sky_light_strength = 12
    sync()
    bright = pixel_render("bright")
    check(
        sum(bright) > sum(dark) + 0.05,
        "Cycles: sky strength increases actual diffuse surface brightness",
    )
    check(
        bright[0] > bright[1] > bright[2],
        "Cycles: additional illumination retains warm Nether sky hue",
    )
    plane.hide_render = True
    p.sky_light_strength = 0
    sync()
    background_a = pixel_render("background_a")
    p.sky_light_strength = 80
    sync()
    background_b = pixel_render("background_b")
    check(
        close(background_a, background_b),
        "Cycles: changing sky illumination leaves camera background unchanged",
    )

check(not addon.engine._ERRORS, "No swallowed environment sync errors")
addon.unregister()
addon.register()
addon.unregister()
check(
    not hasattr(bpy.types.Scene, "mc_env"),
    "Register/unregister cleans all properties and handlers",
)
print("MCENV_223_ALL_PASSED:", checks, "Blender", bpy.app.version_string, flush=True)
