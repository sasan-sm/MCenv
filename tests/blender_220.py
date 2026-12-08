# SPDX-License-Identifier: GPL-3.0-or-later
"""2.2 regressions: external biome graphs, surface-connected caves, import UX.
Run using Blender --background --python-exit-code 1 --python this.py,
or python tests/run_bpy.py tests/blender_220.py with bpy installed.
All worlds and MCprep-style material graphs are synthetic, not user assets.
"""

from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys
import tempfile
import zipfile
import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_surface_resources

spec = importlib.util.spec_from_file_location(
    "mcenv_220_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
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
    print("2.2 PASS:", label, flush=True)


def close(a, b):
    return all(abs(x - y) < 1e-5 for x, y in zip(a, b))


check(addon.bl_info["version"] >= (1, 0, 9), "Addon version includes 2.2.2 fixes")
check(
    ('version = "' + ".".join(map(str, addon.bl_info["version"])) + '"')
    in (ROOT / "blender_manifest.toml").read_text(),
    "Extension manifest matches",
)
check(
    "grass_side_overlay" not in p.bl_rna.properties, "Manual overlay property removed"
)
p.biome_scope = "SELECTED"
p.biome = "CUSTOM"
p.grass_color = (0.18, 0.45, 0.11)
p.oak_color = (0.6, 0.23, 0.07)
p.water_color = (0.04, 0.15, 0.5)
properties = next(
    area for area in bpy.context.screen.areas if area.type == "PROPERTIES"
)
properties.spaces.active.context = "WORLD"


def external(name, color, legacy=None):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    tree = mat.node_tree
    shader = tree.nodes["Principled BSDF"]
    shader.inputs["Roughness"].default_value = 0.37
    image = bpy.data.images.new(name + ".png", width=4, height=4)
    image.pixels[:] = list(color) * 16
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    tex["MCPREP_diffuse"] = True
    source = tex.outputs["Color"]
    if legacy is not None:
        node = (
            tree.nodes.new("ShaderNodeMixRGB")
            if legacy
            else addon.material_tools.color_mix(tree.nodes)
        )
        node.name = "Add Color"
        node.blend_type = "MULTIPLY"
        node["MCPREP_saturate"] = True
        node.mute = True
        sockets = addon.material_tools.mix_sockets(node)
        sockets[0].default_value = 1
        tree.links.new(source, sockets[1])
        source = sockets[3]
    tree.links.new(source, shader.inputs["Base Color"])
    tree.links.new(tex.outputs["Alpha"], shader.inputs["Alpha"])
    return mat


# Both MCprep MixRGB/modern Mix and a Mineways-style plain image shader.
for name, color, legacy in [
    ("grass_block_top", (0.2, 0.65, 0.08, 1), True),
    ("oak_leaves", (0.8, 0.25, 0.04, 1), False),
    ("grass_block_top", (0.4, 0.4, 0.4, 1), True),
    ("oak_leaves", (0.2, 0.6, 0.1, 1), None),
    ("water", (0.06, 0.2, 0.7, 1), True),
]:
    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.mesh.primitive_plane_add()
    obj = bpy.context.object
    original = external(name, color, legacy)
    obj.data.materials.append(original)
    untouched = obj.copy()
    untouched.data = obj.data
    scene.collection.objects.link(untouched)
    untouched.select_set(False)
    original_links = len(original.node_tree.links)
    with bpy.context.temp_override(
        area=properties, selected_objects=[], object=None, active_object=None
    ):
        check(
            bpy.ops.mcenv.detect_biome() == {"FINISHED"},
            name + " Apply Biome works in World Properties",
        )
    bound = obj.active_material
    tint = next(n for n in bound.node_tree.nodes if n.get("mcenv_tint"))
    check(not tint.mute, name + " explicit biome stage enabled for gray/baked image")
    check(
        untouched.active_material == original and bound != original,
        name + " unselected shared mesh untouched",
    )
    check(
        len(original.node_tree.links) == original_links,
        name + " original graph unchanged",
    )
    check(
        abs(
            bound.node_tree.nodes["Principled BSDF"].inputs["Roughness"].default_value
            - 0.37
        )
        < 1e-5,
        name + " roughness preserved",
    )
    check(
        bound.node_tree.nodes["Principled BSDF"].inputs["Alpha"].is_linked,
        name + " alpha preserved",
    )
    expected = addon.biome_materials.tint_value(p, tint)
    check(
        close(addon.material_tools.mix_sockets(tint)[2].default_value, expected),
        name + " baked baseline compensated",
    )
    node_count = len(bound.node_tree.nodes)
    material_count = len(bpy.data.materials)
    # Simulate a saved 2.1 binding that bypassed its tint.
    tint.mute = True
    tint["mcenv_tint_mode"] = "AUTO"
    check(
        bpy.ops.mcenv.detect_biome() == {"FINISHED"} and not tint.mute,
        name + " reapply repairs old muted binding",
    )
    check(
        len(bound.node_tree.nodes) == node_count
        and len(bpy.data.materials) == material_count,
        name + " reapply does not stack or copy again",
    )
    p.biome = "DESERT"
    check(
        close(
            addon.material_tools.mix_sockets(tint)[2].default_value,
            addon.biome_materials.tint_value(p, tint),
        ),
        name + " follows subsequent biome changes",
    )
    tint["mcenv_tint_mode"] = "MANUAL"
    addon.material_tools.mix_sockets(tint)[2].default_value = (0.9, 0.04, 0.08, 1)
    p.biome = "CUSTOM"
    check(
        close(
            addon.material_tools.mix_sockets(tint)[2].default_value,
            (0.9, 0.04, 0.08, 1),
        ),
        name + " manual color not overwritten",
    )
    with bpy.context.temp_override(
        area=properties, selected_objects=[], object=None, active_object=None
    ):
        check(
            bpy.ops.mcenv.restore_biome() == {"FINISHED"}
            and obj.active_material == original,
            name + " exact original restored from Properties",
        )


# A swapped texture pack must supply its own overlay, including after binding.
with tempfile.TemporaryDirectory(prefix="mcenv_side_") as folder:
    root = Path(folder)

    def pack_images(name, color):
        directory = root / name
        directory.mkdir()
        images = []
        for texture, pixel in [
            ("grass_block_side", (0.3, 0.15, 0.05, 1)),
            ("grass_block_side_overlay", color),
        ]:
            image = bpy.data.images.new(texture + ".png", width=4, height=4)
            image.pixels[:] = list(pixel) * 16
            image.filepath_raw = str(directory / (texture + ".png"))
            image.file_format = "PNG"
            image.save()
            images.append(image)
        return images

    base_a, overlay_a = pack_images("pack_a", (0.2, 0.7, 0.3, 0.6))
    base_b, overlay_b = pack_images("pack_b", (0.6, 0.6, 0.6, 0.4))
    for precomposited in (False, True):
        bpy.ops.object.select_all(action="DESELECT")
        bpy.ops.mesh.primitive_plane_add()
        obj = bpy.context.object
        original = external("grass_block_side", (0.3, 0.15, 0.05, 1), True)
        source = next(n for n in original.node_tree.nodes if n.type == "TEX_IMAGE")
        source.image = base_a
        if precomposited:
            layer = original.node_tree.nodes.new("ShaderNodeTexImage")
            layer.image = overlay_a
            layer["MCPREP_diffuse"] = True
            output = addon.world_materials.composite_layer(
                original.node_tree.nodes,
                original.node_tree.links,
                source.outputs["Color"],
                layer.outputs["Color"],
                layer.outputs["Alpha"],
            )
            original.node_tree.links.new(
                output, original.node_tree.nodes["Add Color"].inputs[1]
            )
        obj.data.materials.append(original)
        check(
            addon.biome_materials.classify(original) == "GRASS_SIDE",
            "Side composite classified",
        )
        check(bpy.ops.mcenv.detect_biome() == {"FINISHED"}, "Apply external grass side")
        bound = obj.active_material
        node = next(n for n in bound.node_tree.nodes if n.get("mcenv_side_overlay"))
        check(node.image == overlay_a, "Uses active pack overlay, not bundled vanilla")
        check(
            sum(
                n.type == "TEX_IMAGE" and n.image == overlay_a
                for n in bound.node_tree.nodes
            )
            == 1,
            "Existing overlay is reused without duplication",
        )
        check(
            bound.node_tree.nodes["Principled BSDF"]
            .inputs["Alpha"]
            .links[0]
            .from_node.image
            == base_a,
            "Side alpha branch unchanged",
        )
        node_count, image_count = len(bound.node_tree.nodes), len(bpy.data.images)
        p.biome = "DESERT"
        check(node.image == overlay_a, "Changing biome does not replace pack image")
        check(bpy.ops.mcenv.detect_biome() == {"FINISHED"}, "Repeat biome binding")
        check(
            len(bound.node_tree.nodes) == node_count
            and len(bpy.data.images) == image_count,
            "Repeat apply adds no nodes or images",
        )
        next(
            n
            for n in bound.node_tree.nodes
            if n.type == "TEX_IMAGE" and not n.get("mcenv_side_overlay")
        ).image = base_b
        check(
            bpy.ops.mcenv.detect_biome() == {"FINISHED"},
            "Reapply after diffuse pack swap",
        )
        check(node.image == overlay_b, "Overlay follows changed side texture source")
        p.biome = "CUSTOM"
        check(
            node.image == overlay_b, "Later automatic refresh preserves swapped overlay"
        )
        check(
            bpy.ops.mcenv.restore_biome() == {"FINISHED"}
            and obj.active_material == original,
            "Restore keeps untouched original side shader",
        )

    # Packed ZIP assets share native image loading and are cached by content.
    archive = root / "active_pack.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.write(
            root / "pack_b" / "grass_block_side_overlay.png",
            "assets/minecraft/textures/block/grass_block_side_overlay.png",
        )
    scene.mcenv_world.texture_pack = str(archive)
    original = external("grass_block_side", (0.3, 0.15, 0.05, 1), None)
    source = next(n for n in original.node_tree.nodes if n.type == "TEX_IMAGE")
    resolved = addon.biome_materials.side_overlay_image(original, source)
    check(
        bool(resolved.packed_file) and bool(resolved.get("mcenv_overlay_digest")),
        "External overlay uses native packed ZIP loader",
    )
    check(
        addon.biome_materials.side_overlay_image(original, source) == resolved,
        "Repeated ZIP lookup shares packed image",
    )
    scene.mcenv_world.texture_pack = ""

# Dial geometry: overlapping N-panel/tools, bottom clicks and tiny split editors.
R = SimpleNamespace
for width, height, scale in ((1024, 608, 1), (500, 330, 1.75), (260, 210, 1)):
    region = R(x=20, y=40, width=width, height=height, type="WINDOW")
    ui_width = min(300, width // 3)
    sidebar = R(
        x=region.x + width - ui_width, y=40, width=ui_width, height=height, type="UI"
    )
    tools = R(x=20, y=40, width=40, height=height, type="TOOLS")
    for mouse_y in (40, 60, 40 + height):
        s, r, (cx, cy) = addon.overlay.dial_geometry(
            region, [region, sidebar, tools], 20 + width, mouse_y, scale
        )
        check(
            cx - 132 * s >= 40 - 1e-5 and cx + 132 * s <= width - ui_width + 1e-5,
            "Whole dial stays left of overlapping sidebar and right of toolbar",
        )
        check(
            cy - 161 * s >= -1e-5 and cy + 149 * s <= height + 1e-5,
            "Dial and both captions stay above viewport bottom and below top",
        )


class FieldLayout:
    def __init__(self):
        self.children = []
        self.calls = []

    def row(self, **kwargs):
        child = FieldLayout()
        self.children.append(child)
        return child

    def prop(self, data, key, **kwargs):
        self.calls.append(key)


for key in ("fog_sky", "fog_custom", "fog_custom_object"):
    layout = FieldLayout()
    addon.ui.field(layout, p, key)
    row = layout.children[0]
    check(
        row.alignment == "LEFT"
        and row.use_property_split is False
        and row.calls == [key],
        key + " uses LTR left checkbox followed by label",
    )


with tempfile.TemporaryDirectory(prefix="mcenv_220_") as temp:
    root = Path(temp)
    blocks = {
        (x, y, z): "minecraft:stone"
        for x in range(14, 24)
        for z in range(9)
        for y in range(-12, 1)
    }
    # Shaft joins a horizontal tunnel under a roof; crosses the 15/16 seam.
    for y in range(-5, 1):
        blocks.pop((16, y, 4))
    for x in range(16, 21):
        blocks.pop((x, -5, 4), None)
    # Separate, sealed cave, also cut open by the selection edge at x=14.
    for x in range(14, 21):
        blocks.pop((x, -9, 1))
    # Surface water with aquatic block and bed at y=-4.
    for y in range(-3, 1):
        blocks[21, y, 6] = "minecraft:water"
    blocks[21, -1, 6] = "minecraft:seagrass"
    s = scene.mcenv_world
    s.folder = str(create_world(root / "world", blocks))
    s.resources = str(create_surface_resources(root / "resources.zip"))
    s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z = (14, -12, 0, 23, 4, 8)
    s.surface_only = True
    s.environment = False
    expected_shell = ((19, -6, 4), (19, -4, 4), (19, -5, 3), (19, -5, 5))
    dropped = (
        (19, -7, 4),
        (19, -3, 4),
        (19, -5, 2),
        (19, -5, 6),
        (18, -10, 1),
        (14, -10, 1),
    )
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        session = addon.world_import.ImportSession(bpy.context)
        try:
            for _ in session.run():
                pass
            check(
                all(session.surface.keeps(pos) for pos in expected_shell),
                mode + " open cave floor/roof/walls kept",
            )
            check(
                not any(session.surface.keeps(pos) for pos in dropped),
                mode + " solid bulk and cut-edge sealed cave removed",
            )
            check(
                all(session.surface.keeps((21, y, 6)) for y in range(-4, 1)),
                mode + " water and seabed retained",
            )
            if mode == "BLOCKS":
                xyz = {tuple(obj["mcenv_xyz"]) for obj in session.collection.objects}
                check(
                    all(pos in xyz for pos in expected_shell)
                    and not any(pos in xyz for pos in dropped),
                    "Final block geometry matches open cave shell",
                )
            check(
                session.root_collection.name == "MCenv World",
                mode + " root collection named MCenv World",
            )
            check(
                session.collection.name == "Synthetic MCenv Test",
                mode + " child named after world",
            )
            check(
                session.collection in list(session.root_collection.children),
                mode + " world nested under root",
            )
        finally:
            session.close(rollback=True)
        check(
            not any(c.get("mcenv_world_root") for c in scene.collection.children),
            mode + " rollback cleans newly created empty root",
        )

    # Exact final mesh visibility, not just retained block IDs.
    s.visible_faces_only = True
    expected = {
        ((19, -6, 4), "up"),
        ((19, -4, 4), "down"),
        ((19, -5, 3), "south"),
        ((19, -5, 5), "north"),
    }
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        session = addon.world_import.ImportSession(bpy.context)
        try:
            for _ in session.run():
                pass
            check(session.visible_faces_only, mode + " visible-face option enabled")
            for pos, direction in expected:
                faces = list(session.visible_surfaces(pos, session.reader.block(*pos)))
                check(
                    any(face[3] == direction for component, face in faces),
                    mode + " inward tunnel " + direction + " retained",
                )
                opposite = {
                    "up": "down",
                    "down": "up",
                    "north": "south",
                    "south": "north",
                }[direction]
                check(
                    not any(face[3] == opposite for component, face in faces),
                    mode + " shell reverse face removed",
                )
            check(
                not any(
                    face[3] in {"down", "west"}
                    for component, face in session.visible_surfaces(
                        (14, 0, 4), session.reader.block(14, 0, 4)
                    )
                ),
                mode + " cut-side caps and terrain underside omitted",
            )
            check(
                session.collection["mcenv_visible_faces_only"],
                mode + " visibility provenance saved",
            )
        finally:
            session.close(rollback=True)
    s.surface_only = False
    session = addon.world_import.ImportSession(bpy.context)
    check(
        not session.visible_faces_only,
        "Visible-faces setting ignored when Surface only is off",
    )
    session.close(rollback=True)
    s.surface_only = True
    s.visible_faces_only = False

    # Flat-world final meshes contain only top faces, with no unused vertices.
    previous_folder, previous_bounds = (
        s.folder,
        (s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z),
    )
    s.folder = str(
        create_world(
            root / "flat",
            {
                (x, y, z): "minecraft:stone"
                for x in range(3)
                for z in range(3)
                for y in range(3)
            },
        )
    )
    s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z = (0, 0, 0, 2, 4, 2)
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        sizes = []
        for visible in (False, True):
            s.visible_faces_only = visible
            session = addon.world_import.ImportSession(bpy.context)
            try:
                for _ in session.run():
                    pass
                faces = sum(len(o.data.polygons) for o in session.collection.objects)
                vertices = sum(len(o.data.vertices) for o in session.collection.objects)
                sizes.append((faces, vertices))
                if visible:
                    check(
                        faces == 9, mode + " final flat mesh has exactly nine top faces"
                    )
                    check(
                        all(
                            p.normal.z > 0.99
                            for o in session.collection.objects
                            for p in o.data.polygons
                        ),
                        mode + " actual mesh contains no bottom/side faces",
                    )
            finally:
                session.close(rollback=True)
        check(
            sizes[1][0] < sizes[0][0] and sizes[1][1] < sizes[0][1],
            mode + " actual face and vertex counts reduced",
        )
    s.folder = previous_folder
    s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z = previous_bounds
    s.visible_faces_only = False

    # Completed imports reuse the root, separate each imported world, and select
    # only imported objects AFTER optional environment creation.
    p.clouds = p.fog = p.wind = False
    p.stars_resolution = "1024"
    p.stars_count = 4
    imported_collections = []
    for mode, use_environment in (
        ("TYPES", True),
        ("CHUNKS", False),
        ("BLOCKS", False),
    ):
        s.mode = mode
        s.environment = use_environment
        s.surface_only = mode != "CHUNKS"
        session = addon.world_import.ImportSession(bpy.context)
        for _ in session.run():
            pass
        session.finish(bpy.context)
        imported_collections.append(session.collection)
        selected = {o for o in bpy.context.view_layer.objects if o.select_get()}
        check(
            selected == set(session.collection.objects),
            mode + " all imported and only imported objects selected",
        )
        check(
            bpy.context.view_layer.objects.active in selected,
            mode + " active object belongs to import",
        )
        check(
            bpy.context.view_layer.active_layer_collection.collection
            == session.collection,
            mode + " imported child is active collection",
        )
    roots = [c for c in scene.collection.children if c.get("mcenv_world_root")]
    check(
        len(roots) == 1 and len(roots[0].children) == 3,
        "Repeated imports share one root and three distinct children",
    )
    check(
        all(c.name.startswith("Synthetic MCenv Test") for c in roots[0].children),
        "Duplicate world names receive Blender suffix, not a flattened prefix",
    )
    before_children = set(roots[0].children)
    before_selection = {o for o in bpy.context.view_layer.objects if o.select_get()}
    session = addon.world_import.ImportSession(bpy.context)
    iterator = session.run()
    next(iterator)
    iterator.close()
    session.close(rollback=True)
    check(
        set(roots[0].children) == before_children,
        "Cancel preserves completed worlds and reused root",
    )
    check(
        {o for o in bpy.context.view_layer.objects if o.select_get()}
        == before_selection,
        "Cancel does not disturb previous selection",
    )

    # OBJ uses the same hierarchy and selection contract, even if the shared
    # root was hidden/excluded by the user since an earlier import.
    branch = next(
        c
        for c in bpy.context.view_layer.layer_collection.children
        if c.collection == roots[0]
    )
    branch.exclude = True
    roots[0].hide_select = True
    roots[0].hide_viewport = True
    obj_file = root / "my land.obj"
    obj_file.write_text(
        "# Mineways synthetic fixture\no Map\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
    )
    check(
        bpy.ops.mcenv.import_world_obj(filepath=str(obj_file)) == {"FINISHED"},
        "OBJ import finishes with hidden/excluded existing root",
    )
    child = next(c for c in roots[0].children if c.name == "my land")
    check(bool(child.objects), "OBJ world name is a child collection under MCenv World")
    check(
        {o for o in bpy.context.view_layer.objects if o.select_get()}
        == set(child.objects),
        "OBJ import selects all imported objects",
    )
    check(
        bpy.context.view_layer.objects.active in list(child.objects),
        "OBJ import sets an active imported object",
    )
    blend = root / "roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    scene = bpy.context.scene
    saved_root = next(c for c in scene.collection.children if c.get("mcenv_world_root"))
    check(len(saved_root.children) == 4, "World hierarchy survives blend save/reload")
    check(
        {o for o in bpy.context.view_layer.objects if o.select_get()}
        == set(saved_root.children["my land"].objects),
        "Import selection survives blend save/reload",
    )

addon.unregister()
check(not hasattr(bpy.types.Scene, "mc_env"), "Unregister successful")
print("MCENV_220_ALL_PASSED:", checks, flush=True)
