# SPDX-License-Identifier: GPL-3.0-or-later
"""1.2.5: readable nodes, emissive crossed foliage and water-filled plant cells.
Run with MCENV_TEST_CLIENT=/path/client.jar blender -b --threads 1 --python-exit-code 1 --python tests/blender_surfaces.py
"""

from pathlib import Path
import sys
import os
import tempfile
import importlib.util
import zipfile
from types import SimpleNamespace

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_surface_resources, png

spec = importlib.util.spec_from_file_location(
    "mcenv_surfaces_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from importlib import import_module

m = import_module(addon.__name__ + ".world_models")
wm = import_module(addon.__name__ + ".world_materials")
pd = import_module(addon.__name__ + ".preview_data")


def check(value, label):
    if not value:
        raise AssertionError(label)
    print("SURFACE PASS:", label, flush=True)


def water_faces(objects):
    return [
        p
        for obj in objects
        for p in obj.data.polygons
        if obj.data.materials[p.material_index].get("mcenv_block") == "minecraft:water"
    ]


with tempfile.TemporaryDirectory(prefix="mcenv_surfaces_") as temp:
    root = Path(temp)
    client = os.environ.get("MCENV_TEST_CLIENT") or str(
        create_surface_resources(root / "assets.zip")
    )
    scene = bpy.context.scene
    s = scene.mcenv_world
    s.resources = client
    s.texture_pack = ""
    s.center = True
    # Verify the requested simple node arrangement on a tinted grass top.
    resources = m.Resources(client)
    owner = SimpleNamespace(
        scene=scene,
        resources=resources,
        images=[],
        image_cache={},
        missing_textures=set(),
    )
    mat = bpy.data.materials.new("Layout regression")
    top_texture = (
        "minecraft:block/grass_block_top"
        if os.environ.get("MCENV_TEST_CLIENT")
        else "minecraft:block/stone"
    )
    if not os.environ.get("MCENV_TEST_CLIENT"):
        gray = bpy.data.images.new("Synthetic gray grass", width=2, height=2)
        gray.pixels[:] = [0.5, 0.5, 0.5, 1] * 4
        owner.image_cache[top_texture] = gray
    wm.prepare_material(owner, mat, top_texture, ("minecraft:grass_block", ()), True)
    nodes = list(mat.node_tree.nodes)
    check(
        len({tuple(n.location) for n in nodes}) == len(nodes),
        "No generated shader nodes share a location",
    )
    check(all(n.width >= 190 for n in nodes), "Readable default node widths")
    tex = next(n for n in nodes if n.type == "TEX_IMAGE")
    mix = next(n for n in nodes if n.type == "MIX")
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    output = next(n for n in nodes if n.type == "OUTPUT_MATERIAL")
    check(
        tex.location.x < mix.location.x < bsdf.location.x < output.location.x,
        "Texture -> multiply -> BSDF -> output flows left to right",
    )
    check(
        len(nodes) == 4 and not mix.inputs[7].is_linked,
        "Reference graph has four nodes and biome tint directly on Mix B",
    )

    fire = ("minecraft:firefly_bush", ())
    resolved = resources.faces(fire)
    check(
        len(resolved) == (4 if os.environ.get("MCENV_TEST_CLIENT") else 2),
        "Firefly bush keeps only one diffuse/emission composite per oriented plane",
    )
    check(
        all(m.surface_definition(face[2]).get("cull_backfaces") for face in resolved),
        "Crossed front/back pairs carry Cycles culling metadata",
    )
    firemat = bpy.data.materials.new("Firefly regression")
    wm.prepare_material(owner, firemat, resolved[0][2], fire, False)
    shader = next(n for n in firemat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    check(
        shader.inputs["Emission Color"].is_linked,
        "Glow texture has an actual emission connection",
    )
    check(shader.inputs["Alpha"].is_linked, "Composite bush alpha is connected")
    check(
        shader.inputs["Emission Strength"].default_value > 0,
        "JSON light_emission becomes nonzero shader emission",
    )
    refs = {
        n.image.get("mcenv_texture")
        for n in firemat.node_tree.nodes
        if n.type == "TEX_IMAGE"
    }
    check(
        refs
        == {"minecraft:block/firefly_bush", "minecraft:block/firefly_bush_emissive"},
        "Diffuse and glow texture identities both retained",
    )
    check(not owner.missing_textures, "No missing bush diffuse/glow images")
    check(
        len({tuple(n.location) for n in firemat.node_tree.nodes})
        == len(firemat.node_tree.nodes),
        "Complex glow and animation branches have distinct node locations",
    )
    resources.close()

    blocks = {(x, 0, z): "minecraft:water" for x in range(3) for z in range(3)}
    blocks[1, 0, 1] = "minecraft:seagrass"
    world = create_world(root / "underwater", blocks)
    s.folder = str(world)
    s.min_x = s.min_y = s.min_z = s.max_y = 0
    s.max_x = s.max_z = 2
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        run = addon.world_import.ImportSession(bpy.context)
        try:
            for _ in run.run():
                pass
            objects = list(run.collection.objects)
            check(
                len(water_faces(objects)) == 30,
                mode + ": continuous 3x1x3 water outer shell with no plant hole",
            )
            check(
                any(
                    mat.get("mcenv_block") == "minecraft:seagrass"
                    for obj in objects
                    for mat in obj.data.materials
                ),
                mode + ": plant keeps its own material",
            )
            if mode == "BLOCKS":
                check(
                    any(
                        obj.get("mcenv_host_block") == "minecraft:seagrass"
                        and obj["mcenv_block"] == "minecraft:water"
                        for obj in objects
                    ),
                    "Independent mode creates a separate water component at the plant position",
                )
            data = next(
                v
                for v in pd.preview_chunk(
                    run.reader, 0, 0, run.origin, 0, 0, 1000, run.resources
                )
                if v is not None
            )
            check(
                sum(record[1][0] == "minecraft:water" for record in data[2]) == 30,
                mode + ": preview and final importer agree on water visibility",
            )
            check(
                not run.missing_textures and not run.resources.missing,
                mode + ": water and plant assets resolve",
            )
        finally:
            run.close(rollback=True)

    # Keep one real import to test repeated preparation and swapping glow layers.
    s.mode = "TYPES"
    s.folder = str(create_world(root / "bush", {(0, 0, 0): "minecraft:firefly_bush"}))
    s.min_x = s.max_x = s.min_y = s.max_y = s.min_z = s.max_z = 0
    run = addon.world_import.ImportSession(bpy.context)
    for _ in run.run():
        pass
    bush = list(run.collection.objects)[0]
    run.close()
    s.material_scope = "WORLD"
    check(
        bpy.ops.mcenv.apply_world_materials() == {"FINISHED"},
        "Apply Materials preserves the new emission descriptor",
    )
    check(
        all(
            mat.node_tree.nodes.get("Principled BSDF")
            .inputs["Emission Color"]
            .is_linked
            for mat in bush.data.materials
        ),
        "Prepared bush still uses an emission texture",
    )
    pack = root / "glow_pack.zip"
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr("assets/minecraft/textures/block/firefly_bush_emissive.png", png())
    check(
        bpy.ops.mcenv.swap_texture_pack(filepath=str(pack)) == {"FINISHED"},
        "Partial glow-only pack swaps successfully with client fallback",
    )
    check(
        all(
            len([n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE"]) == 2
            for mat in bush.data.materials
        ),
        "Pack swap keeps both base and glow texture nodes",
    )
    s.texture_pack = ""
    check(
        bpy.ops.mcenv.apply_world_materials() == {"FINISHED"},
        "Return to client textures before visual regression",
    )

    if os.environ.get("MCENV_TEST_CLIENT"):
        # Render the actual crossed bush, not just an isolated alpha test plane.
        # The background is transparent: opaque pixels must contain lit foliage
        # rather than a solid black duplicate-plane silhouette.
        for obj in list(scene.objects):
            if obj != bush:
                bpy.data.objects.remove(obj, do_unlink=True)
        bpy.ops.object.camera_add(location=(0.5, -4, 0.5))
        camera = bpy.context.object
        camera.rotation_euler = (
            (Vector((0.5, -0.5, 0.5)) - camera.location)
            .to_track_quat("-Z", "Y")
            .to_euler()
        )
        camera.data.type = "ORTHO"
        camera.data.ortho_scale = 1.3
        scene.camera = camera
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = 16
        scene.render.resolution_x = scene.render.resolution_y = 64
        scene.render.resolution_percentage = 100
        scene.render.film_transparent = True
        scene.world.use_nodes = True
        scene.world.node_tree.nodes.get("Background").inputs["Color"].default_value = (
            1,
            1,
            1,
            1,
        )
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        target = (
            Path(os.environ.get("MCENV_SURFACE_ARTIFACTS", temp))
            / "firefly-bush-1.2.5.png"
        )
        scene.render.filepath = str(target)
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(str(target), check_existing=False)
        pixels = list(image.pixels)
        opaque = [
            pixels[i : i + 3] for i in range(0, len(pixels), 4) if pixels[i + 3] > 0.95
        ]
        check(len(opaque) > 50, "Real-bush render contains opaque foliage pixels")
        check(
            sum(max(px) for px in opaque) / len(opaque) > 0.15,
            "Actual firefly-bush foliage renders with color, not a black silhouette",
        )
        check(
            any(pixels[i] < 0.01 for i in range(3, len(pixels), 4)),
            "Real-bush render retains transparent cutouts",
        )
        bpy.data.images.remove(image)

        # A second visual fixture: water surrounds a central plant, rather than
        # enclosing a dry box where that plant's block used to be.
        bush.hide_render = True
        s.folder = str(world)
        s.min_x = s.min_y = s.min_z = s.max_y = 0
        s.max_x = s.max_z = 2
        wet = addon.world_import.ImportSession(bpy.context)
        for _ in wet.run():
            pass
        wet.close()
        camera.location = (4, -5, 4)
        camera.rotation_euler = (
            (Vector((1.5, -1.5, 0.5)) - camera.location)
            .to_track_quat("-Z", "Y")
            .to_euler()
        )
        camera.data.ortho_scale = 4.8
        scene.render.resolution_x = scene.render.resolution_y = 128
        scene.render.filepath = str(
            Path(os.environ.get("MCENV_SURFACE_ARTIFACTS", temp))
            / "underwater-1.2.5.png"
        )
        bpy.ops.render.render(write_still=True)
        check(
            len(water_faces(list(wet.collection.objects))) == 30,
            "Rendered underwater fixture still has no internal water/plant walls",
        )

    bpy.ops.wm.save_as_mainfile(filepath=str(root / "surface_roundtrip.blend"))
    bpy.ops.wm.open_mainfile(filepath=str(root / "surface_roundtrip.blend"))
    check(
        any(
            mat.get("mcenv_texture", "").startswith(m.SURFACE_PREFIX)
            for mat in bpy.data.materials
        ),
        "New surface metadata survives .blend round-trip",
    )
addon.unregister()
print("MCENV_SURFACES_ALL_PASSED", flush=True)
