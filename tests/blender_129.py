# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender 4.2+ shader regressions; optional real MCprep comparison.

MCENV_MCPREP_SOURCE=/path/to/MCprep enables the pinned reference generator.
Run: blender -b -t 1 --factory-startup --python-exit-code 1 --python tests/blender_129.py
"""

from pathlib import Path
from types import SimpleNamespace
import importlib.util
import importlib
import json
import os
import sys
import tempfile
import bpy

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mcenv_129_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
wm = importlib.import_module(addon.__name__ + ".world_materials")
shaders = importlib.import_module(addon.__name__ + ".shaders")
scene = bpy.context.scene
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("1.2.9 PASS:", label, flush=True)


class MissingResources:
    def __init__(self):
        self.calls = 0

    def read(self, path):
        self.calls += 1
        return None

    def json(self, path):
        return {}


resources = MissingResources()
image = bpy.data.images.new("Synthetic grayscale RGBA", width=8, height=8, alpha=True)
pixels = []
for y in range(8):
    for x in range(8):
        gray = 0.35 + 0.05 * (x % 4)
        alpha = (0, 0.25, 0.75, 1)[x // 2]
        pixels.extend((gray, gray, gray, alpha))
image.pixels[:] = pixels
owner = SimpleNamespace(
    scene=scene,
    resources=resources,
    images=[],
    image_cache={"minecraft:block/grass_block_top": image},
    missing_textures=set(),
)


def material(name, tint=False, texture="minecraft:block/grass_block_top"):
    mat = bpy.data.materials.new(name)
    wm.prepare_material(owner, mat, texture, ("minecraft:" + name, ()), tint)
    return mat


check(
    scene.mc_env.material_saturation == 1, "Neutral reference saturation is the default"
)
mat = material("grass_block", True)
bsdf = mat.node_tree.nodes.get("Principled BSDF")
mix = mat.node_tree.nodes.get("Add Color")
tex = mat.node_tree.nodes.get("Diffuse Texture")
check(len(mat.node_tree.nodes) == 4, "Grayscale grass uses exactly four nodes")
check(
    mix.bl_idname == "ShaderNodeMix"
    and mix.data_type == "RGBA"
    and mix.blend_type == "MULTIPLY",
    "Modern Color Multiply matches reference",
)
check(
    not mix.clamp_result and mix.clamp_factor, "Factor clamped, RGB result not clamped"
)
check(
    mix.inputs[0].default_value == 1 and not mix.inputs[7].is_linked,
    "Tint B is an editable color socket, not an extra RGB node",
)
check(
    bsdf.inputs["Alpha"].links[0].from_socket == tex.outputs["Alpha"],
    "Texture alpha goes directly to Principled without a threshold",
)
check(
    len(mat.node_tree.animation_data.drivers) == 3,
    "Exactly three scene tint channels drive Mix B",
)
check(
    all("inputs[7]" in f.data_path for f in mat.node_tree.animation_data.drivers),
    "Tint drivers are on Mix B itself",
)
check(
    all(
        f.driver.variables[0].targets[0].id == scene
        for f in mat.node_tree.animation_data.drivers
    ),
    "Tint targets the owning scene only",
)
check(
    abs(bsdf.inputs["Roughness"].default_value - 0.7) < 1e-6
    and bsdf.inputs["Specular IOR Level"].default_value == 0,
    "Reference matte roughness/specular defaults",
)
check(
    tex.interpolation == "Closest" and image.colorspace_settings.name == "sRGB",
    "Nearest texture with unchanged sRGB interpretation",
)
scene.mc_env.material_saturation = 1.4
check(
    sum(bool(n.get("mcenv_color_finish")) for n in mat.node_tree.nodes) == 1,
    "Explicit saturation adds one shared finish",
)
addon.appearance.finish(scene, mat)
check(len(mat.node_tree.nodes) == 5, "Repeated non-neutral finish does not stack")
scene.mc_env.material_saturation = 1
check(
    len(mat.node_tree.nodes) == 4
    and bsdf.inputs["Base Color"].links[0].from_node == mix,
    "Returning to neutral removes the optional finish entirely",
)
# Live saturation must stay upstream of optional wire/border masks.
wiremat = mat.copy()
addon.wireframes.attach(
    wiremat, addon.wireframes.mask_group(scene.mcenv_wireframe), "UVMap"
)
scene.mc_env.material_saturation = 1.2
wire_node = next(n for n in wiremat.node_tree.nodes if n.get("mcenv_wire"))
check(
    sum(bool(n.get("mcenv_color_finish")) for n in wiremat.node_tree.nodes) == 1
    and wire_node.inputs["Color"].links[0].from_node.get("mcenv_color_finish"),
    "Live saturation stays before the wire mask without duplicate finishing",
)
scene.mc_env.material_saturation = 1
check(
    not any(n.get("mcenv_color_finish") for n in wiremat.node_tree.nodes)
    and wire_node.inputs["Color"].links[0].from_node.name == "Add Color",
    "Neutral saturation removes finishing from inside the border wrapper",
)
bpy.data.materials.remove(wiremat)
external = bpy.data.materials.new("Custom physical material")
external.use_nodes = True
external_shader = external.node_tree.nodes.get("Principled BSDF")
external_shader.inputs["Metallic"].default_value = 0.45
addon.appearance.finish(scene, external)
external_shader.inputs["Roughness"].default_value = 0.31
scene.mc_env.material_saturation = 1.1
check(
    abs(external_shader.inputs["Metallic"].default_value - 0.45) < 1e-6
    and abs(external_shader.inputs["Roughness"].default_value - 0.31) < 1e-6,
    "Saturation-only edits preserve later user physical settings",
)
scene.mc_env.material_saturation = 1
colored = bpy.data.images.new("Colored resource pack", width=2, height=2)
colored.pixels[:] = [0.8, 0.2, 0.05, 1] * 4
owner.image_cache["colored"] = colored
precolored = material("grass_block", True, "colored")
check(
    len(precolored.node_tree.nodes) == 4
    and precolored.node_tree.nodes["Add Color"].mute,
    "Precolored pack keeps the user-controllable tint muted (2.0 policy)",
)
for name, roughness, metallic in [
    ("gold_block", 0.2, 1),
    ("water", 0, 0),
    ("packed_ice", 0, 0),
    ("red_stained_glass", 0, 0),
    ("golden_carrot", 0.7, 0),
    ("spice", 0.7, 0),
]:
    node = material(name).node_tree.nodes.get("Principled BSDF")
    check(
        abs(node.inputs["Roughness"].default_value - roughness) < 1e-6
        and node.inputs["Metallic"].default_value == metallic,
        "Exact category defaults: " + name,
    )
glow = material("glowstone")
node = glow.node_tree.nodes.get("Principled BSDF")
check(
    node.inputs["Emission Color"].is_linked
    and node.inputs["Emission Strength"].default_value == 1,
    "Standard emissive blocks follow the reference emission path",
)
check(
    sum(n.type == "TEX_IMAGE" for n in glow.node_tree.nodes) == 1,
    "Emission reuses the diffuse texture sampler",
)
wm.load_image(owner, "missing")
wm.load_image(owner, "missing")
check(
    resources.calls == 1,
    "Missing images are negatively cached during one preparation session",
)
# Legacy opted-in strips remain discoverable after opening an older blend.
legacy = bpy.data.materials.new("Legacy atlas")
legacy.use_nodes = True
legacy.node_tree.nodes.new("ShaderNodeVectorMath")["mcenv_atlas"] = 4
addon.engine.migrate_atlas_tags()
check(
    legacy.get("mcenv_has_atlas"),
    "Legacy atlas animation migrates once on load/registration",
)


# A sentinel raises if the frame loop tries to inspect an unrelated shader.
class Unrelated:
    use_nodes = True

    def as_pointer(self):
        return 1234567

    def get(self, key):
        return None

    @property
    def node_tree(self):
        raise AssertionError("Unrelated nodes were scanned")


unrelated = Unrelated()
fake = SimpleNamespace(
    mc_env=SimpleNamespace(owner_id="test", animation_objects=[]),
    objects=[
        SimpleNamespace(
            modifiers=[], material_slots=[SimpleNamespace(material=unrelated)]
        )
        for _ in range(1000)
    ],
)
addon.engine.update_bound(fake, 0)
check(True, "Frame loop skips node trees of 1000 unrelated material slots")
# The render guard must work even when no MCenv environment exists.
scene.mc_env.enabled = False
addon.engine.render_begin(scene)
scene.mc_env.material_saturation = 1.6
check(
    len(mat.node_tree.nodes) == 4 and scene.render.use_lock_interface,
    "Shader edits defer during renders without an environment",
)
addon.engine.render_end(scene)
addon.engine.flush_pending()
check(len(mat.node_tree.nodes) == 5, "Deferred shader control flushes after render")
scene.mc_env.material_saturation = 1

# Compare actual CPU Cycles output, under identical lighting and color management.
source = os.environ.get("MCENV_MCPREP_SOURCE")
with tempfile.TemporaryDirectory(prefix="mcenv_129_") as temp:
    artifacts = Path(os.environ.get("MCENV_129_ARTIFACTS", temp))
    artifacts.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    bpy.ops.mesh.primitive_plane_add(size=2)
    obj = bpy.context.object
    obj.data.materials.append(mat)
    bpy.ops.object.camera_add(location=(0, 0, 3))
    camera = bpy.context.object
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 2.2
    scene.camera = camera
    scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs["Color"].default_value = (
        1,
        1,
        1,
        1,
    )
    scene.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 1
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    scene.cycles.seed = 19
    scene.render.resolution_x = scene.render.resolution_y = 64
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.view_settings.view_transform = "Standard"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    if source:
        sys.path.insert(0, source)
        from MCprep_addon.materials import generate
        from MCprep_addon.mcprep_ui import MCprepNodeProps

        bpy.utils.register_class(MCprepNodeProps)
        bpy.types.Node.mnp = bpy.props.PointerProperty(type=MCprepNodeProps)
        generate.env.json_data = json.loads(
            (
                Path(source) / "MCprep_addon/MCprep_resources/mcprep_data_update.json"
            ).read_text()
        )
        reference = bpy.data.materials.new("grass_block_top")
        options = SimpleNamespace(
            passes={"diffuse": image},
            use_reflections=True,
            only_solid=False,
            use_emission_nodes=False,
            use_emission=False,
        )
        check(
            generate.matgen_cycles_simple(reference, options) == 0,
            "Actual pinned MCprep simple generator executes successfully",
        )
        tint = shaders.mix_sockets(reference.node_tree.nodes["Add Color"])[
            2
        ].default_value[:3]
        scene.mc_env.biome = "CUSTOM"
        scene.mc_env.grass_color = tint
        scene.frame_set(2)
        check(
            all(abs(mix.inputs[7].default_value[i] - tint[i]) < 1e-6 for i in range(3)),
            "Native tint evaluates to the same RGB as the reference",
        )
    scene.render.filepath = str(artifacts / "MCenv-1.2.9.png")
    bpy.ops.render.render(write_still=True)
    result = bpy.data.images.load(scene.render.filepath, check_existing=False)
    native_pixels = list(result.pixels)
    check(
        any(0.05 < native_pixels[i] < 0.95 for i in range(3, len(native_pixels), 4)),
        "Actual render retains fractional texture alpha",
    )
    check(
        any(native_pixels[i] < 0.01 for i in range(3, len(native_pixels), 4)),
        "Actual render retains fully transparent cutouts",
    )
    if source:
        obj.data.materials[0] = reference
        scene.render.filepath = str(artifacts / "MCprep-reference.png")
        bpy.ops.render.render(write_still=True)
        reference_image = bpy.data.images.load(
            scene.render.filepath, check_existing=False
        )
        difference = max(
            abs(a - b) for a, b in zip(native_pixels, reference_image.pixels)
        )
        print("MCprep rendered RGBA max difference:", difference, flush=True)
        check(
            difference < 0.005,
            "Rendered RGBA matches actual MCprep within 0.005 per channel",
        )
        obj.data.materials[0] = mat
        del bpy.types.Node.mnp
        bpy.utils.unregister_class(MCprepNodeProps)
    else:
        print(
            "1.2.9 SKIP: optional actual MCprep comparison (set MCENV_MCPREP_SOURCE)",
            flush=True,
        )
    image.pack()
    target = artifacts / "MCenv-1.2.9-shader-demo.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(target))
    bpy.ops.wm.open_mainfile(filepath=str(target))
    restored = bpy.data.materials["grass_block"]
    check(
        len(restored.node_tree.nodes) == 4
        and len(restored.node_tree.animation_data.drivers) == 3,
        "Four-node shader and biome drivers survive .blend roundtrip",
    )
addon.unregister()
print(f"MCENV_129_ALL_PASSED: {checks} checks", flush=True)
