# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Blender 4.2+: blender -b --factory-startup --python tests/blender_integration.py"""

from pathlib import Path
import sys
import tempfile
import importlib.util
import os
import json
from types import SimpleNamespace

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_resources, png

spec = importlib.util.spec_from_file_location(
    "mcenv_test_addon", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
ImportSession = addon.world_import.ImportSession


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print("PASS:", message)


def import_collections():
    return [c for c in bpy.data.collections if "mcenv_geometry" in c]


addon.register()
check(bpy.types.MCENV_PT_sidebar.bl_category == "MCenv", "N-sidebar registered")
check(
    bpy.context.scene.mcenv_world.mode == "TYPES",
    "Default groups by block ID and textures",
)
s = bpy.context.scene.mcenv_world
s.mode = "CHUNKS"  # Existing legacy chunk-mode regression coverage.

with tempfile.TemporaryDirectory(prefix="mcenv_test_") as temp:
    root = Path(temp)
    resources = create_resources(root / "resources.zip")
    blocks = {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:stone"}
    world = create_world(root / "saves" / "World", blocks)
    s.saves = str(root / "saves")
    check(bpy.ops.mcenv.scan_worlds() == {"FINISHED"}, "Scan saves")
    check(len(s.worlds) == 1, "Save metadata list")
    check(s.worlds[0].label == "Synthetic MCenv Test", "World name from level.dat")
    check(bpy.ops.mcenv.world_spawn() == {"FINISHED"}, "Spawn selection")
    s.min_x = s.min_y = s.min_z = 0
    s.max_x = 1
    s.max_y = s.max_z = 0
    s.resources = str(resources)
    check(bpy.ops.mcenv.import_world() == {"FINISHED"}, "Direct import without MCprep")
    collection = import_collections()[-1]
    obj = list(collection.objects)[0]
    check(len(collection.objects) == 1, "Combined scene groups per chunk")
    check(len(obj.data.polygons) == 10, "Adjacent cube internal faces culled")
    check(all(p.normal.length > 0.99 for p in obj.data.polygons), "Valid face normals")
    check(len(obj.data.uv_layers) == 1, "UV layer created")
    check(
        all(
            image.packed_file
            for image in bpy.data.images
            if image.name.startswith("stone")
        ),
        "Texture packed for portability",
    )
    optimized = collection

    s.mode = "BLOCKS"
    check(bpy.ops.mcenv.import_world() == {"FINISHED"}, "Independent block mode")
    separated = import_collections()[-1]
    # Collection sorting is name-based; select by metadata instead.
    separated = next(c for c in import_collections() if c["mcenv_geometry"] == "BLOCKS")
    objects = list(separated.objects)
    check(len(objects) == 2, "One object per block")
    check(objects[0].data is objects[1].data, "Meshes shared for memory efficiency")
    check(len(objects[0].data.polygons) == 6, "Each block retains all its faces")
    check(
        sorted(tuple(o["mcenv_xyz"]) for o in objects) == [(0, 0, 0), (1, 0, 0)],
        "Original coordinates preserved",
    )
    check(objects[0].location != objects[1].location, "Blocks individually positioned")

    # 26.3 palettes must import real Blender geometry, not just decode in Python.
    for form in ("strings", "modern", "mixed"):
        s.folder = str(
            create_world(
                root / ("palette_" + form), blocks, version=5009, palette_format=form
            )
        )
        for mode in ("CHUNKS", "BLOCKS"):
            s.mode = mode
            session = ImportSession(bpy.context)
            try:
                for _ in session.run():
                    pass
                check(
                    session.blocks == 2, "26.3 %s/%s reads both blocks" % (form, mode)
                )
                expected_faces = 10 if mode == "CHUNKS" else 12
                check(
                    sum(len(o.data.polygons) for o in session.collection.objects)
                    == expected_faces,
                    "26.3 %s/%s produces correct geometry" % (form, mode),
                )
                check(
                    all(
                        o.data.uv_layers and o.data.materials
                        for o in session.collection.objects
                    ),
                    "26.3 %s/%s retains UVs and materials" % (form, mode),
                )
            finally:
                session.close(rollback=True)

    # Boundary culling must work across chunk boundaries and close area cuts.
    s.folder = str(
        create_world(
            root / "boundary",
            {(15, 0, 0): "minecraft:stone", (16, 0, 0): "minecraft:stone"},
        )
    )
    s.mode = "CHUNKS"
    s.min_x = 15
    s.max_x = 16
    check(bpy.ops.mcenv.import_world() == {"FINISHED"}, "Cross-chunk direct import")
    boundary = next(c for c in import_collections() if c["mcenv_source"] == s.folder)
    check(len(boundary.objects) == 2, "Two chunk meshes")
    check(
        sum(len(o.data.polygons) for o in boundary.objects) == 10,
        "Hidden faces removed across chunks",
    )
    s.max_x = 15
    session = ImportSession(bpy.context)
    for _ in session.run():
        pass
    check(
        sum(len(o.data.polygons) for o in session.collection.objects) == 6,
        "Selection cut capped",
    )
    session.close(rollback=True)

    # Group by block ID + texture set across the WHOLE selection, not by chunk.
    s.folder = str(
        create_world(
            root / "grouped",
            {
                (0, 0, 0): "minecraft:stone",
                (16, 0, 0): "minecraft:stone",
                (1, 0, 0): "minecraft:grass_block",
            },
        )
    )
    s.mode = "TYPES"
    s.min_x = 0
    s.max_x = 16
    session = ImportSession(bpy.context)
    try:
        for _ in session.run():
            pass
        objs = list(session.collection.objects)
        check(len(objs) == 2, "Two block types, not two regional chunk meshes")
        by_id = {o["mcenv_block"]: o for o in objs}
        stone = by_id["minecraft:stone"]
        check(
            max(v.co.x for v in stone.data.vertices) > 16,
            "One stone object spans both chunks",
        )
        check(
            len(stone.data.polygons) == 11,
            "Stone group excludes grass and retains cross-boundary culling",
        )
        check(
            sum(len(o.data.polygons) for o in objs) == 16,
            "Grouped mesh retains all visible geometry",
        )
        check(
            all(o["mcenv_grouping"] == "BLOCK_ID_TEXTURES" for o in objs),
            "Grouping metadata preserved",
        )
        check(
            stone.data.materials[0] != by_id["minecraft:grass_block"].data.materials[0],
            "Different IDs/tint kinds are not conflated even with the same source image",
        )
        check(
            len(session.images) == 1,
            "Same image packed once across tinted and untinted materials",
        )
    finally:
        session.close(rollback=True)

    # Fair preview budget never stops after the first costly chunk.
    from importlib import import_module

    preview_data = import_module(addon.__name__ + ".preview_data")
    dense = {
        (x, y, z): "minecraft:stone"
        for x in range(16)
        for y in range(16)
        for z in range(16)
        if (x + y + z) % 2 == 0
    }
    dense[(32, 0, 0)] = "minecraft:stone"
    preview_world = create_world(root / "preview_budget", dense)
    s.preview_radius = 2
    s.preview_face_limit = 50000
    s.preview_x = s.preview_y = s.preview_z = 0
    reader = addon.world_import.WorldReader(preview_world)
    p = addon.world_preview.PreviewSession(bpy.context, reader)
    p.scene = bpy.data.scenes.new("Test bounded preview")
    for color in preview_data.COLORS:
        mat = bpy.data.materials.new("Test proxy color")
        mat.diffuse_color = color
        p.materials.append(mat)
    try:
        for _ in p.generate():
            pass
        check(
            p.loaded == 25, "All requested chunks attempted despite early face overflow"
        )
        check(
            p.proxy_chunks == [(0, 0)],
            "Over-budget chunk explicitly marked as surface-only proxy",
        )
        check(
            any(o.name.startswith("Preview 2,0") for o in p.objects),
            "Far chunk is not omitted",
        )
        check(
            p.faces <= s.preview_face_limit,
            "Total preview stays inside configured face budget",
        )
        check(
            "SURFACE PROXIES" in s.status, "Approximate LOD disclosed in preview status"
        )
    finally:
        p.close(False)
    s.preview_face_limit = 1000000

    # Real local client: default-state models, structured textures and packed images.
    if os.environ.get("MCENV_TEST_CLIENT"):
        real_blocks = {
            (i * 2, 0, 0): "minecraft:" + name
            for i, name in enumerate(
                (
                    "grass_block",
                    "oak_log",
                    "vine",
                    "glass",
                    "redstone_wire",
                    "heavy_core",
                )
            )
        }
        s.folder = str(
            create_world(
                root / "real_assets",
                real_blocks,
                version=5009,
                palette_format="strings",
            )
        )
        s.resources = os.environ["MCENV_TEST_CLIENT"]
        s.mode = "TYPES"
        s.min_x = s.min_y = s.min_z = 0
        s.max_x = 12
        s.max_y = s.max_z = 0
        session = ImportSession(bpy.context)
        try:
            for _ in session.run():
                pass
            check(
                not session.resources.missing,
                "Real 26.3 blocks resolve models without explicit properties",
            )
            check(
                not session.missing_textures,
                "No missing textures with real 26.3 assets",
            )
            check(
                all(
                    mat.node_tree.nodes.get("Principled BSDF")
                    .inputs["Base Color"]
                    .is_linked
                    for mat in session.materials
                ),
                "Every tested real material has its texture connected",
            )
            check(
                all(image.packed_file for image in session.images),
                "Real client images packed after extraction",
            )
        finally:
            session.close(rollback=True)
        s.resources = str(resources)

    # A cancelled/failed import never changes existing geometry.
    s.folder = str(world)
    s.min_x = 0
    s.max_x = 1
    s.mode = "BLOCKS"
    before = (
        len(bpy.data.objects),
        len(bpy.data.meshes),
        len(bpy.data.materials),
        len(bpy.data.images),
    )
    session = ImportSession(bpy.context)
    for _ in session.run():
        pass
    session.close(rollback=True)
    after = (
        len(bpy.data.objects),
        len(bpy.data.meshes),
        len(bpy.data.materials),
        len(bpy.data.images),
    )
    check(
        before == after, "Cancel rollback removes owned objects/meshes/materials/images"
    )

    # Exercise the modal Esc handler without a display/event-loop dependency.
    session = ImportSession(bpy.context)
    for _ in session.run():
        pass
    dummy = SimpleNamespace(_session=session, _timer=None, end=lambda context: None)
    result = addon.world_import.MCENV_OT_import_world.modal(
        dummy, bpy.context, SimpleNamespace(type="ESC")
    )
    check(result == {"CANCELLED"}, "Modal Esc cancellation path")
    check(
        before
        == (
            len(bpy.data.objects),
            len(bpy.data.meshes),
            len(bpy.data.materials),
            len(bpy.data.images),
        ),
        "Modal Esc rolls back partial import",
    )

    # Enforce an object limit after partial geometry was made.
    session = ImportSession(bpy.context)
    session.object_limit = 1
    try:
        for _ in session.run():
            pass
        raise AssertionError("Limit not enforced")
    except ValueError as exc:
        check("limit" in str(exc), "Object safety limit enforced")
    finally:
        session.close(rollback=True)
    check(
        before
        == (
            len(bpy.data.objects),
            len(bpy.data.meshes),
            len(bpy.data.materials),
            len(bpy.data.images),
        ),
        "Limit failure rollback",
    )

    # Surface extraction at a dense 16^3 volume should keep only its shell.
    dense = {
        (x, y, z): "minecraft:stone"
        for y in range(16)
        for z in range(16)
        for x in range(16)
    }
    s.folder = str(create_world(root / "dense", dense))
    s.mode = "CHUNKS"
    s.min_x = s.min_y = s.min_z = 0
    s.max_x = s.max_y = s.max_z = 15
    session = ImportSession(bpy.context)
    for _ in session.run():
        pass
    check(
        session.blocks == 4096 and session.faces == 1536,
        "Dense 4096-block volume extracts 1536 exterior faces",
    )
    session.close(rollback=True)
    s.folder = str(world)
    s.min_x = s.min_y = s.min_z = 0
    s.max_x = 1
    s.max_y = s.max_z = 0

    # Native OBJ importer, UV/MTL preservation and nearest texture setup.
    (root / "tile.png").write_bytes(png())
    (root / "tile.mtl").write_text("newmtl tile\nKd 1 1 1\nmap_Kd tile.png\n")
    (root / "sample.obj").write_text(
        "# Mineways synthetic test\nmtllib tile.mtl\no sample\nv 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nusemtl tile\nf 1/1 2/2 3/3 4/4\n"
    )
    check(
        bpy.ops.mcenv.import_world_obj(filepath=str(root / "sample.obj"))
        == {"FINISHED"},
        "Mineways-style OBJ import without MCprep",
    )
    obj = next(o for o in bpy.data.objects if o.get("mcenv_import_source") == "OBJ")
    check(
        len(obj.data.uv_layers) == 1 and len(obj.data.polygons) == 1,
        "OBJ topology and UV preserved",
    )
    check(obj.data.materials[0].node_tree is not None, "MTL material imported")
    check(
        all(
            n.interpolation == "Closest"
            for n in obj.data.materials[0].node_tree.nodes
            if n.type == "TEX_IMAGE"
        ),
        "OBJ pixel texture filtering",
    )

    # Coordinate-selected rotations must match in preview and all import modes.
    import zipfile

    random_pack = root / "variants.zip"
    with zipfile.ZipFile(random_pack, "w") as archive:
        archive.writestr(
            "assets/minecraft/blockstates/grass_block.json",
            json.dumps(
                {
                    "variants": {
                        "snowy=false": [
                            {"model": "minecraft:block/grass_block", "y": angle}
                            for angle in (0, 90, 180, 270)
                        ]
                    }
                }
            ),
        )
    random_world = create_world(
        root / "random_grass",
        {(x, 0, z): "minecraft:grass_block" for x in range(16) for z in range(16)},
    )
    s.folder = str(random_world)
    s.texture_pack = str(random_pack)
    s.min_x = s.min_y = s.min_z = s.max_y = 0
    s.max_x = s.max_z = 15

    def uv_signature(points, uvs):
        minx = min(p[0] for p in points)
        miny = min(p[1] for p in points)
        return tuple(
            sorted(
                (
                    round(p[0] - minx, 6),
                    round(p[1] - miny, 6),
                    round(uv[0], 6),
                    round(uv[1], 6),
                )
                for p, uv in zip(points, uvs)
            )
        )

    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        run = ImportSession(bpy.context)
        try:
            for _ in run.run():
                pass
            actual = {}
            for ob in run.collection.objects:
                for poly in ob.data.polygons:
                    if poly.normal.z < 0.99:
                        continue
                    points = [
                        tuple(
                            ob.data.vertices[vi].co[i] + ob.location[i]
                            for i in range(3)
                        )
                        for vi in poly.vertices
                    ]
                    uvs = [
                        tuple(ob.data.uv_layers[0].data[li].uv)
                        for li in poly.loop_indices
                    ]
                    actual[
                        round(min(p[0] for p in points)),
                        round(min(p[1] for p in points)),
                    ] = uv_signature(points, uvs)
            from importlib import import_module

            pd = import_module(addon.__name__ + ".preview_data")
            verts, faces, records, _ = next(
                v
                for v in pd.preview_chunk(
                    run.reader, 0, 0, run.origin, 0, 0, 2000, run.resources
                )
                if v is not None
            )
            preview = {}
            for face, record in zip(faces, records):
                points = [verts[vi] for vi in face]
                if not all(abs(p[2] - 1) < 1e-6 for p in points):
                    continue
                preview[
                    round(min(p[0] for p in points)), round(min(p[1] for p in points))
                ] = uv_signature(points, record[3])
            check(
                len(actual) == 256 and actual == preview,
                mode + ": exact preview/import UV agreement for 256 random grass tops",
            )
            check(
                len(set(actual.values())) == 4,
                mode + ": all four legal grass orientations present",
            )
            if mode == "BLOCKS":
                check(
                    len({ob.data.as_pointer() for ob in run.collection.objects}) == 4,
                    "Random independent blocks share four meshes, not one mesh per block",
                )
        finally:
            run.close(rollback=True)
    s.texture_pack = ""

    # Original environment remains operational with the new module enabled.
    check(bpy.ops.mcenv.create() == {"FINISHED"}, "Original environment creation")
    check(bpy.context.scene.mc_env.enabled, "Original environment enabled")
    s.folder = str(create_world(root / "grass", {(0, 0, 0): "minecraft:grass_block"}))
    s.min_x = s.max_x = s.min_y = s.max_y = s.min_z = s.max_z = 0
    s.resources = str(resources)
    s.mode = "CHUNKS"
    check(
        bpy.ops.mcenv.import_world() == {"FINISHED"}, "Tinted JSON block model import"
    )
    check(
        all(
            not any(
                n.get("MCPREP_saturate") and not n.mute for n in mat.node_tree.nodes
            )
            for c in import_collections()
            if c["mcenv_source"] == s.folder
            for obj in c.objects
            for mat in obj.data.materials
        ),
        "Already-colored fixture retains a muted tint stage without double-tinting (2.0 policy)",
    )
    p = bpy.context.scene.mc_env
    p.biome = "DESERT"
    expected = addon.engine.biome_color(p, "GRASS")
    check(
        all(abs(s.tint_grass[i] - expected[i]) < 1e-6 for i in range(3)),
        "Existing biome presets drive native tint colors",
    )
    p.biome = "CUSTOM"
    p.grass_color = (0.12, 0.23, 0.34)
    check(
        all(abs(s.tint_grass[i] - p.grass_color[i]) < 1e-6 for i in range(3)),
        "Custom biome colors drive native tints",
    )
    native = next(c for c in import_collections() if c["mcenv_source"] == s.folder)
    counts = addon.biome_materials.bind(bpy.context.scene, list(native.objects))
    check(
        counts["materials"] == 0, "Native materials protected from double biome binding"
    )

    # 1.2.6: finite render lifecycle, stable graph topology and memory budgets.
    scene = bpy.context.scene
    eng = addon.engine

    def graph_links():
        return tuple(
            sorted(
                (
                    l.from_node.name,
                    l.from_socket.identifier,
                    l.to_node.name,
                    l.to_socket.identifier,
                    l.as_pointer(),
                )
                for l in scene.world.node_tree.links
            )
        )

    eng.sync(scene)
    before = graph_links()
    for _ in range(10):
        eng.sync(scene)
    check(
        before == graph_links(),
        "Repeated environment sync preserves every shader link identity",
    )
    original_lock = scene.render.use_lock_interface
    old_strength = scene.world.node_tree.nodes["Ambient"].inputs[1].default_value
    eng.render_begin(scene)
    check(
        scene.render.use_lock_interface == original_lock
        and eng._RENDERING
        and scene.as_pointer() in eng._PENDING,
        "Render initialization guards state without touching scene RNA",
    )
    p.ambient_strength = 3
    check(
        scene.world.node_tree.nodes["Ambient"].inputs[1].default_value == old_strength,
        "Property callbacks defer shader mutation during rendering",
    )
    eng.render_end(scene)
    eng.flush_pending()
    check(
        scene.render.use_lock_interface == original_lock and not eng._RENDERING,
        "Render completion clears the guard on the main thread, no RNA writes",
    )
    check(
        scene.world.node_tree.nodes["Ambient"].inputs[1].default_value == 3,
        "Deferred ambient edit applied after render without clamping",
    )
    scene.render.use_lock_interface = True
    eng.render_begin(scene)
    eng.render_end(scene)
    eng.flush_pending()
    check(
        scene.render.use_lock_interface and not eng._RENDERING,
        "Existing enabled interface lock is retained and guard cleared",
    )
    scene.render.use_lock_interface = original_lock
    p.fog = True
    p.fog_distance = 0
    p.fog_size = 1
    fog = eng.owned(scene, "Fog")
    check(
        fog.scale.x <= 64.01 and fog.scale.y <= 64.01,
        "Dense local fog does not allocate a fixed 2048-wide cage",
    )
    check(
        eng.material(scene, "Fog").node_tree.nodes["Density"].inputs[1].default_value
        == 3,
        "Fog density preserves requested optical falloff, not a hidden quality clamp",
    )
    p.stars_resolution = "1024"
    check(
        tuple(eng.star_map(scene).size) == (1024, 512),
        "Low-memory star mask budget respected",
    )
    p.stars_resolution = "2048"
    check(
        tuple(eng.star_map(scene).size) == (2048, 1024),
        "Balanced star texture uses one quarter of original pixels",
    )
    test_mesh = bpy.data.meshes.new("Cloud surface test")
    eng.cube_geometry(test_mesh, [(0, 0, 0), (1, 0, 0)], cull_internal=True)
    check(len(test_mesh.polygons) == 10, "Solid cloud neighbors remove internal faces")
    bpy.data.meshes.remove(test_mesh)
    p.biome = "PLAINS"
    check(
        all(
            abs(s.tint_grass[i] - addon.engine.biome_color(p, "GRASS")[i]) < 1e-6
            for i in range(3)
        ),
        "Native biome multiplier follows environment palette",
    )
    check(
        all(
            abs(
                mat.node_tree.nodes.get("Principled BSDF")
                .inputs["Roughness"]
                .default_value
                - 0.7
            )
            < 1e-6
            for mat in native.objects[0].data.materials
        ),
        "Native matte roughness matches MCprep 0.7",
    )
    check(
        all(
            mat.node_tree.nodes.get("Principled BSDF")
            .inputs["Specular IOR Level"]
            .default_value
            == 0
            for mat in native.objects[0].data.materials
        ),
        "Native block shading avoids a washed-out white specular lobe",
    )
    check(
        all(
            not any(n.get("mcenv_color_finish") for n in mat.node_tree.nodes)
            for mat in native.objects[0].data.materials
        ),
        "Neutral native imports have no redundant color finish",
    )
    # Handler phase must not introduce one-frame lag for keyframed settings
    # or the active camera (pre-evaluation handlers see the previous pose).
    for frame, strength, x in ((1, 0.5, 2), (2, 3, 7)):
        p.ambient_strength = strength
        p.keyframe_insert(data_path="ambient_strength", frame=frame)
        scene.camera.location.x = x
        scene.camera.keyframe_insert(data_path="location", frame=frame)
    for frame, strength, x in ((1, 0.5, 2), (2, 3, 7)):
        scene.frame_set(frame)
        check(
            abs(
                scene.world.node_tree.nodes["Ambient"].inputs[1].default_value
                - strength
            )
            < 1e-6,
            "Keyframed ambient is current on frame %d" % frame,
        )
        check(
            abs(
                eng.material(scene, "Fog")
                .node_tree.nodes["Camera distance"]
                .inputs[1]
                .default_value[0]
                - x
            )
            < 1e-6,
            "Fog uses current animated camera pose on frame %d" % frame,
        )
    p.keyframe_delete(data_path="ambient_strength", frame=1)
    p.keyframe_delete(data_path="ambient_strength", frame=2)
    scene.camera.animation_data_clear()
    p.fog = False
    if os.environ.get("MCENV_RENDER_STRESS"):
        cpu = os.environ["MCENV_RENDER_STRESS"] == "CYCLES"
        engine_label = "Cycles CPU" if cpu else "EEVEE"
        scene.render.engine = "CYCLES" if cpu else "BLENDER_EEVEE_NEXT"
        if cpu:
            scene.cycles.device = "CPU"
            scene.cycles.samples = 32
        else:
            scene.eevee.taa_render_samples = 32
            # Test infrastructure only: the sandbox has 1 GiB total RAM;
            # EEVEE's default shadow pool alone is 512 MiB.
            scene.eevee.shadow_pool_size = "16"
        scene.render.resolution_x = scene.render.resolution_y = 64
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        for index, (strength, fog_enabled, distance, size) in enumerate(
            [
                (0.5, False, 80, 160),
                (3, False, 80, 160),
                (3, True, 0, 1),
                (3, True, 2, 4),
            ]
        ):
            p.ambient_strength = strength
            p.fog = fog_enabled
            p.fog_distance = distance
            p.fog_size = size
            scene.render.filepath = str(root / ("eevee-stress-%d.png" % index))
            bpy.ops.render.render(write_still=True)
            check(
                Path(scene.render.filepath).stat().st_size > 0,
                "%s 32-sample stress render %d completed" % (engine_label, index),
            )
            check(
                not eng._RENDERING and not eng._ERRORS,
                "Render handlers leave no busy/error state",
            )
        p.animate = True
        p.preview_day_cycle = True
        scene.frame_start = 1
        scene.frame_end = 3
        scene.render.filepath = str(root / "eevee-animation-")
        bpy.ops.render.render(animation=True)
        check(
            all((root / ("eevee-animation-%04d.png" % i)).is_file() for i in (1, 2, 3)),
            "Three-frame %s animation with dense fog completes" % engine_label,
        )
        eng.flush_pending()
        check(
            not eng._RENDERING and scene.render.use_lock_interface == original_lock,
            "Animation render restores interface and handler state",
        )
        p.fog = False
    check(not eng._ERRORS, "No environment sync exceptions in stability regression")

    # Native save/load proves settings and packed material links survive.
    saved = root / "roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved))
    check(bpy.context.scene.mc_env.enabled, "Environment survives .blend round-trip")
    check(len(import_collections()) >= 4, "Imported collections survive round-trip")
    check(
        bpy.context.scene.mcenv_world.mode == "CHUNKS",
        "World UI settings survive round-trip",
    )

addon.unregister()
check(not hasattr(bpy.types.Scene, "mcenv_world"), "Clean unregister")
addon.register()
addon.unregister()
check(True, "Register/unregister twice")
print("MCENV_INTEGRATION_ALL_PASSED")
