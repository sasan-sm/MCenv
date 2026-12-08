# SPDX-License-Identifier: GPL-3.0-or-later
"""1.2.4 regressions: real grass/litter, material scope, pack fallbacks, render alpha.
Run: MCENV_TEST_CLIENT=/path/client.jar blender -b --threads 1 --python-exit-code 1 --python tests/blender_patch.py
"""

from pathlib import Path
import sys
import os
import tempfile
import importlib.util
import json
import zipfile
import struct
import zlib
from types import SimpleNamespace

import bpy
from mathutils import Quaternion, Vector
from math import radians

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_resources

spec = importlib.util.spec_from_file_location(
    "mcenv_patch_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from importlib import import_module

m = import_module(addon.__name__ + ".world_models")
wmat = import_module(addon.__name__ + ".world_materials")


def check(value, label):
    if not value:
        raise AssertionError(label)
    print("PATCH PASS:", label, flush=True)


def rgba_png(width, height, pixels):
    def chunk(kind, raw):
        return (
            struct.pack(">I", len(raw))
            + kind
            + raw
            + struct.pack(">I", zlib.crc32(kind + raw))
        )

    raw = b"".join(
        b"\0" + bytes(pixels[y * width * 4 : (y + 1) * width * 4])
        for y in range(height)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


s = bpy.context.scene.mcenv_world
with tempfile.TemporaryDirectory(prefix="mcenv_patch_") as temp:
    root = Path(temp)
    base = create_resources(root / "base.zip")
    s.folder = str(
        create_world(
            root / "world", {(0, 0, 0): "minecraft:stone", (2, 0, 0): "minecraft:stone"}
        )
    )
    s.resources = str(base)
    s.mode = "BLOCKS"
    s.min_x = s.min_y = s.min_z = s.max_y = s.max_z = 0
    s.max_x = 2
    session = addon.world_import.ImportSession(bpy.context)
    for _ in session.run():
        pass
    objs = list(session.collection.objects)
    session.close()
    old_mesh, old_mat = objs[1].data, objs[1].data.materials[0]
    for o in bpy.context.selected_objects:
        o.select_set(False)
    objs[0].select_set(True)
    s.material_scope = "SELECTED"
    check(
        bpy.ops.mcenv.apply_world_materials() == {"FINISHED"},
        "Apply Materials operator",
    )
    check(
        objs[1].data is old_mesh and objs[1].data.materials[0] is old_mat,
        "Unselected shared mesh and material untouched",
    )
    check(
        objs[0].data is not old_mesh, "Selected shared mesh copied before retexturing"
    )
    check(
        objs[0].data.materials[0].get("mcenv_texture") == "minecraft:block/stone",
        "Namespaced identity retained",
    )
    pack = root / "pack.zip"
    replacement = rgba_png(2, 2, [0, 0, 255, 255] * 4)
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr("assets/minecraft/textures/block/stone.png", replacement)
    check(
        bpy.ops.mcenv.swap_texture_pack(filepath=str(pack)) == {"FINISHED"},
        "Swap Texture Pack operator",
    )
    image = next(
        n.image
        for n in objs[0].data.materials[0].node_tree.nodes
        if n.type == "TEX_IMAGE"
    )
    check(
        image.packed_file and image["mcenv_texture"] == "minecraft:block/stone",
        "Swapped texture packed with source ID",
    )
    check(
        image.pixels[2] > 0.9 and image.pixels[0] < 0.1,
        "Texture pixels really changed, not just material names",
    )
    check(objs[1].data.materials[0] is old_mat, "Swap respects selected-only scope")
    before = objs[0].data.materials[0]
    with zipfile.ZipFile(root / "empty.zip", "w") as z:
        z.writestr("pack.mcmeta", "{}")
    s.resources = ""
    try:
        addon.world_import.apply_world_materials(bpy.context, str(root / "empty.zip"))
        raise AssertionError("Missing-source swap should fail")
    except ValueError:
        pass
    check(
        objs[0].data.materials[0] is before,
        "Failed pack swap leaves assigned materials intact",
    )
    s.resources = str(base)
    s.texture_pack = ""

    # Roll-free rotation: global Z has zero camera-local horizontal component.
    q = Quaternion((0, 0, 1), radians(35)) @ Quaternion((1, 0, 0), radians(55))
    check(
        abs((q.inverted() @ Vector((0, 0, 1))).x) < 1e-6,
        "Initial orbit has no horizon roll",
    )
    p = addon.world_preview.PreviewSession(
        bpy.context, addon.world_import.WorldReader(s.folder)
    )
    p.resources = m.Resources(base)
    space = SimpleNamespace(shading=SimpleNamespace())
    s.preview_shading = "SOLID"
    p.configure_shading(space)
    check(
        space.shading.type == "MATERIAL",
        "Legacy Fast Solid migrates to alpha-safe shading",
    )
    p.resources.close()

    real = os.environ.get("MCENV_TEST_CLIENT")
    if real:
        s.resources = real
        s.mode = "TYPES"
        s.material_scope = "WORLD"
        s.folder = str(
            create_world(
                root / "real",
                {
                    (0, 0, 0): "minecraft:grass_block",
                    (0, 1, 0): "minecraft:leaf_litter",
                    (2, 0, 0): "minecraft:oak_leaves",
                },
            )
        )
        s.min_x = s.min_y = s.min_z = 0
        s.max_x = 2
        s.max_y = 1
        s.max_z = 0
        run = addon.world_import.ImportSession(bpy.context)
        for _ in run.run():
            pass
        grass = next(
            o
            for o in run.collection.objects
            if o["mcenv_block"] == "minecraft:grass_block"
        )
        check(
            len(grass.data.polygons) == 6,
            "Real grass has six faces, no coplanar overlay surfaces",
        )
        sides = [
            mat
            for mat in grass.data.materials
            if mat["mcenv_texture"].startswith(m.LAYER_PREFIX)
        ]
        check(
            sides and len(m.texture_layers(sides[0]["mcenv_texture"])) == 2,
            "Real dirt and tinted grass combined in one material",
        )
        check(
            not run.missing_textures and not run.resources.missing,
            "Real grass, leaf litter and leaves resolve fully",
        )
        check(
            all(mat.use_backface_culling for mat in run.materials),
            "One visible side per explicitly modelled face",
        )
        run.close()
        check(
            bpy.ops.mcenv.apply_world_materials() == {"FINISHED"},
            "Composite material survives preparation",
        )
        check(
            bpy.ops.mcenv.swap_texture_pack(filepath=str(pack)) == {"FINISHED"},
            "Partial pack uses client fallback for grass and litter",
        )
        check(
            any(
                n.image["mcenv_texture"] == "minecraft:block/leaf_litter"
                for mat in bpy.data.materials
                if mat.get("mcenv_native") and mat.node_tree
                for n in mat.node_tree.nodes
                if n.type == "TEX_IMAGE"
            ),
            "Litter texture kept by namespace fallback",
        )

    # Render the real shader graph using small synthetic alpha textures.
    # A transparent overlay must not punch holes in opaque dirt; cutout alone
    # must contain both transparent and opaque pixels (not solid black).
    textures = root / "alpha.zip"
    with zipfile.ZipFile(textures, "w") as z:
        z.writestr(
            "assets/minecraft/textures/block/base.png",
            rgba_png(2, 2, [120, 60, 25, 255] * 4),
        )
        z.writestr(
            "assets/minecraft/textures/block/grass_block_side_overlay.png",
            rgba_png(2, 2, [0, 255, 0, 255, 0, 0, 0, 0] * 2),
        )
        z.writestr(
            "assets/minecraft/textures/block/strip.png",
            rgba_png(2, 4, [255, 0, 0, 255] * 4 + [0, 0, 255, 255] * 4),
        )
        z.writestr(
            "assets/minecraft/textures/block/strip.png.mcmeta",
            json.dumps({"animation": {"frames": [1, 0]}}),
        )
    owner = SimpleNamespace(
        scene=bpy.context.scene,
        resources=m.Resources(textures),
        images=[],
        image_cache={},
        missing_textures=set(),
    )
    composite = m.LAYER_PREFIX + json.dumps(
        [
            ["minecraft:block/base", False],
            ["minecraft:block/grass_block_side_overlay", True],
        ]
    )
    layered = bpy.data.materials.new("Alpha regression layered")
    wmat.prepare_material(
        owner, layered, composite, ("minecraft:grass_block", ()), True
    )
    cutout = bpy.data.materials.new("Alpha regression cutout")
    wmat.prepare_material(
        owner,
        cutout,
        "minecraft:block/grass_block_side_overlay",
        ("minecraft:leaf_litter", ()),
        True,
    )
    animated = bpy.data.materials.new("First frame regression")
    wmat.prepare_material(
        owner, animated, "minecraft:block/strip", ("minecraft:stone", ()), False
    )
    mapping = next(n for n in animated.node_tree.nodes if n.type == "VECT_MATH")
    check(
        abs(mapping.inputs[1].default_value[1] - 0.5) < 1e-6
        and abs(mapping.inputs[2].default_value[1]) < 1e-6,
        "Animation metadata selects requested first frame, not whole texture strip",
    )
    scene = bpy.context.scene
    for obj in list(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.ops.mesh.primitive_plane_add(size=2)
    plane = bpy.context.object
    plane.data.materials.append(layered)
    bpy.ops.object.camera_add(location=(0, 0, 3))
    camera = bpy.context.object
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 2.1
    scene.camera = camera
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.render.resolution_x = scene.render.resolution_y = 32
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.world.use_nodes = True
    scene.world.node_tree.nodes.get("Background").inputs[0].default_value = (1, 1, 1, 1)
    for label, mat in [("layered", layered), ("cutout", cutout)]:
        plane.data.materials[0] = mat
        scene.render.filepath = str(root / (label + ".png"))
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        alpha = [
            image.pixels[(y * 32 + x) * 4 + 3]
            for y in range(4, 28)
            for x in range(4, 28)
        ]
        if label == "layered":
            check(
                min(alpha) > 0.99, "Rendered grass overlay does not erase opaque dirt"
            )
        else:
            check(
                min(alpha) < 0.01 and max(alpha) > 0.99,
                "Rendered leaf-style cutouts are transparent, not black",
            )
        bpy.data.images.remove(image)
    owner.resources.close()
    # Last render uses cutout; explicitly retain the now-unused layered fixture.
    # Blender legitimately drops zero-user materials when saving/reloading.
    layered.use_fake_user = True
    bpy.ops.wm.save_as_mainfile(filepath=str(root / "patch_roundtrip.blend"))
    bpy.ops.wm.open_mainfile(filepath=str(root / "patch_roundtrip.blend"))
    check(
        any(
            mat.get("mcenv_texture", "").startswith(m.LAYER_PREFIX)
            for mat in bpy.data.materials
        ),
        "Composite source metadata survives .blend round-trip",
    )
addon.unregister()
print("MCENV_PATCH_ALL_PASSED", flush=True)
