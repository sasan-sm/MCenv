# SPDX-License-Identifier: GPL-3.0-or-later
"""2.4.5 regressions with actual Blender RNA and synthetic Java worlds."""
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import json
import sys
import tempfile
import zipfile
import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_surface_resources, png
spec = importlib.util.spec_from_file_location("mcenv_245_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
wi = addon.world_import
s = bpy.context.scene.mcenv_world
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("2.4.5 PASS:", label, flush=True)


def bounds(values):
    for key, value in zip(("min_x", "min_y", "min_z", "max_x", "max_y", "max_z"), values):
        setattr(s, key, value)


def scan():
    for _ in wi.selection_items_steps(s, wi.WorldReader(wi.selected_path(s), s.dimension)):
        pass
    return {item.block_id: item for item in s.selection_items}


def import_mesh():
    session = wi.ImportSession(bpy.context)
    for _ in session.run():
        pass
    return session


# Simulate the extension loader removing bl_info before Preferences.draw().
info = addon.bl_info
del addon.bl_info
class Layout:
    def __init__(self):
        self.buttons, self.labels = [], []
    def label(self, **kw):
        self.labels.append(kw.get("text", ""))
    def row(self):
        return self
    def operator(self, name, **kw):
        self.buttons.append(name)
layout = Layout()
addon.preferences.MCENV_Preferences.draw(SimpleNamespace(layout=layout), bpy.context)
check("mcenv.uninstall" in layout.buttons, "Uninstall button draws without bl_info in extension mode")
check(any("2.4.5" in label for label in layout.labels), "Preferences displays 2.4.5")
addon.bl_info = info

with tempfile.TemporaryDirectory(prefix="mcenv_245_") as tmp:
    root = Path(tmp)
    resources = create_surface_resources(root / "resources.zip")
    # Real partial model: farmland/path top at 15/16, sides are not full cubes.
    directions = ("up", "down", "north", "south", "east", "west")
    files = {}
    for name, height in (("dirt_path", 15), ("farmland", 15), ("packed_ice", 16), ("short_grass", None), ("tall_grass", None)):
        files[f"assets/minecraft/blockstates/{name}.json"] = {"variants": {"": {"model": f"minecraft:block/{name}"}}}
        if height:
            model = {"textures": {"all": "minecraft:block/stone"}, "elements": [{"from": [0, 0, 0], "to": [16, height, 16], "faces": {d: {"texture": "#all", "cullface": d} for d in directions}}]}
        else:
            model = {"textures": {"all": "minecraft:block/stone"}, "elements": [{"from": [0, 0, 8], "to": [16, 16, 8], "faces": {"north": {"texture": "#all"}, "south": {"texture": "#all"}}}]}
        files[f"assets/minecraft/models/block/{name}.json"] = model
    with zipfile.ZipFile(resources, "a") as archive:
        for path, data in files.items():
            archive.writestr(path, json.dumps(data))
    s.resources = str(resources)
    blocks = {(x, y, z): "minecraft:stone" for x in range(3) for z in range(3) for y in range(2)}
    blocks[(1, 1, 1)] = "minecraft:dirt_path"
    blocks[(2, 1, 1)] = "minecraft:farmland"
    blocks[(0, 2, 0)] = "minecraft:short_grass"
    blocks[(0, 2, 2)] = "minecraft:tall_grass"
    blocks[(15, 2, 0)] = "minecraft:seagrass"  # Outside selection, must NOT appear.
    blocks[(0, 4, 0)] = "minecraft:water"
    blocks[(0, 1, 15)] = "minecraft:glass"
    s.folder = str(create_world(root / "world", blocks))
    bounds((0, 0, 0, 2, 3, 2))
    rows = scan()
    check(set(rows) == {"minecraft:stone", "minecraft:dirt_path", "minecraft:farmland", "minecraft:short_grass", "minecraft:tall_grass"}, "Contents includes only exact XYZ box, not surrounding preview")
    check(all(item.include for item in rows.values()), "All listed block types enabled by default")
    check(bpy.ops.mcenv.selection_items(action="NONE") == {"FINISHED"}
          and not any(item.include for item in s.selection_items), "None button updates all current rows")
    check(bpy.ops.mcenv.selection_items(action="ALL") == {"FINISHED"}
          and all(item.include for item in s.selection_items), "All button restores all current rows")
    check(rows["minecraft:stone"].count == 16, "Exact occurrence count inside selection")
    rows["minecraft:short_grass"].include = False
    check(wi.excluded_ids(s) == {"minecraft:short_grass"}, "RNA checkbox updates source-scene exclusions")
    bounds((1, 0, 0, 2, 3, 2))
    rows = scan()
    check("minecraft:short_grass" not in rows, "Shrinking box removes rows outside it")
    bounds((0, 0, 0, 2, 3, 2))
    rows = scan()
    check(not rows["minecraft:short_grass"].include, "Explicit choice survives resizing away and back")
    rows["minecraft:short_grass"].include = True
    s.surface_only = s.visible_faces_only = True
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        session = import_mesh()
        check(session.surface.cells[session.surface.index((1, 1, 1))] == 2, mode + ": partial path is permeable above its actual model")
        stone = ("minecraft:stone", ())
        faces = list(session.visible_surfaces((0, 1, 1), stone))
        check(any(face[3] == "east" for _, face in faces), mode + ": grass-height cube retains side next to lower path")
        faces = list(session.visible_surfaces((1, 1, 1), ("minecraft:dirt_path", ())))
        check(any(face[3] == "up" for _, face in faces), mode + ": lowered top surface remains visible")
        check(any(obj.get("mcenv_block") == "minecraft:short_grass" or mode == "CHUNKS" for obj in session.collection.objects), mode + ": short grass remains imported")
        session.resources.close()
    # A translucent full cube is not a partial-cell path. Do not regress ice
    # terrain into a completely permeable volume while fixing lowered models.
    s.folder = str(create_world(root / "ice_world", {(x, y, z): "minecraft:packed_ice" for x in range(3) for y in range(2) for z in range(3)}))
    scan()
    session = import_mesh()
    ice = ("minecraft:packed_ice", ())
    check(not session.resources.opaque(ice) and session.resources.full_cell(ice), "Occupancy is independent of translucent shading")
    check(not session.surface.keeps((1, 0, 1)), "Partial-model fix does not flood solid packed-ice terrain")
    session.resources.close()
    # Exclusions apply to every output mode and expose formerly hidden faces.
    blocks2 = {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:dirt_path"}
    s.folder = str(create_world(root / "filter_world", blocks2))
    bounds((0, 0, 0, 1, 0, 0))
    rows = scan()
    check(all(item.include for item in rows.values()), "A different world starts fully selected")
    rows["minecraft:dirt_path"].include = False
    s.surface_only = s.visible_faces_only = False
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        session = import_mesh()
        check(session.blocks == 1 and session.faces == 6, mode + ": exclusion is applied before meshing and neighbor culling")
        check(session.objects == 1, mode + ": no excluded objects created")
        session.resources.close()
    # Actual full-cube exclusion: neighbor must become air, not an invisible wall.
    s.folder = str(create_world(root / "solid_filter", {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:grass_block"}))
    rows = scan()
    rows["minecraft:grass_block"].include = False
    for mode in ("TYPES", "CHUNKS", "BLOCKS"):
        s.mode = mode
        s.surface_only = s.visible_faces_only = True
        session = import_mesh()
        check(session.neighbor((0, 0, 0), "east") == wi.AIR, mode + ": removed full cube no longer occludes retained neighbor")
        session.resources.close()
    # Water component is independently listed even when no plain water block exists.
    s.folder = str(create_world(root / "water_world", {(0, 0, 0): "minecraft:seagrass"}))
    bounds((0, 0, 0, 0, 0, 0))
    rows = scan()
    check(set(rows) == {"minecraft:seagrass", "minecraft:water"}, "Contained water has its own selectable row")
    rows["minecraft:seagrass"].include = False
    s.mode = "TYPES"
    s.surface_only = s.visible_faces_only = False
    session = import_mesh()
    check({obj.get("mcenv_block") for obj in session.collection.objects} == {"minecraft:water"}, "Removing aquatic plant preserves selected water component")
    session.resources.close()
    rows = scan()
    rows["minecraft:seagrass"].include = True
    rows["minecraft:water"].include = False
    session = import_mesh()
    check({obj.get("mcenv_block") for obj in session.collection.objects} == {"minecraft:seagrass"}, "Removing water preserves selected aquatic plant")
    session.resources.close()

# Exercise actual Blender mesh -> surface intersection -> GPU batch adapter,
# replacing ONLY GPU upload (headless bpy has no drawing context).
from unittest.mock import patch
from mathutils import Vector
preview = addon.world_preview.PreviewSession.__new__(addon.world_preview.PreviewSession)
mesh = bpy.data.meshes.new("Contour regression")
mesh.from_pydata([(-2, -2, 0), (2, -2, 2), (2, 2, 2), (-2, 2, 0)], [], [(0, 1, 2, 3)])
mesh.update()
obj = bpy.data.objects.new("Contour regression", mesh)
preview.objects = [obj]
preview.origin = (0, 0, 0)
preview.last_bounds = (0, -1, -1, 0, 2, 0)
preview.box_shader = object()
preview.contour_batch = None
with patch.object(addon.world_preview, "batch_for_shader", side_effect=lambda shader, kind, data: data["pos"]):
    for _ in preview.surface_contours():
        pass
check(bool(preview.contour_batch), "Actual Blender mesh creates dashed contour vertices")
normal = mesh.polygons[0].normal
for p in preview.contour_batch:
    q = tuple(p[i] - normal[i] * 0.012 for i in range(3))
    assert abs(q[2] - (1 + q[0] / 2)) < 1e-5
check(True, "Contour follows sloping surface with only a small depth bias")
bpy.data.objects.remove(obj, do_unlink=True)
bpy.data.meshes.remove(mesh)

addon.unregister()
check(not hasattr(bpy.types.Scene, "mcenv_world"), "New RNA unregisters cleanly")
print("MCENV_245_ALL_PASSED", checks, flush=True)
