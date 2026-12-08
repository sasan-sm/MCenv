# SPDX-License-Identifier: GPL-3.0-or-later
"""Run: blender -b -t 1 --factory-startup --python-exit-code 1 --python tests/blender_128.py"""

from pathlib import Path
import importlib.util
import sys
import tempfile
import bpy

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mcenv_128_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
wire, appearance = addon.wireframes, addon.appearance
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("1.2.8 PASS:", label, flush=True)


def select(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


scene = bpy.context.scene
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
bpy.ops.mesh.primitive_plane_add(size=2)
obj = bpy.context.object
obj.name = "Block face"
mat = bpy.data.materials.new("orange_poplar_leaves")
mat.use_nodes = True
obj.data.materials.append(mat)
shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
shader.inputs["Base Color"].default_value = (0.5, 0.18, 0.025, 1)
shader.inputs["Alpha"].default_value = 0.8
normal = mat.node_tree.nodes.new("ShaderNodeBump")
mat.node_tree.links.new(normal.outputs["Normal"], shader.inputs["Normal"])
alpha = mat.node_tree.nodes.new("ShaderNodeValue")
alpha.outputs[0].default_value = 0.8
mat.node_tree.links.new(alpha.outputs[0], shader.inputs["Alpha"])
other = obj.copy()
other.data = obj.data
scene.collection.objects.link(other)
other.location.x = 4
original_mesh = obj.data
uv_before = [tuple(d.uv) for d in obj.data.uv_layers.active.data]
original_counts = (len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons))
texture = mat.node_tree.nodes.new("ShaderNodeTexImage")
texture.image = bpy.data.images.new("orange_poplar_leaves.png", width=2, height=2)
texture.image.pixels[:] = [0.5, 0.18, 0.025, 1] * 4
texture["MCPREP_diffuse"] = True
mat.node_tree.links.new(texture.outputs["Color"], shader.inputs["Base Color"])
shader.inputs["Specular IOR Level"].default_value = 0.4
shader.inputs["Roughness"].default_value = 0.31
select(obj)
check(
    bpy.ops.mcenv.tint_mode(mode="ENABLE") == {"FINISHED"},
    "Selected external tint copy",
)
finished = obj.active_material
bsdf = next(n for n in finished.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
check(
    other.active_material == mat and finished != mat,
    "Unselected shared material remains untouched",
)
check(
    abs(bsdf.inputs["Specular IOR Level"].default_value - 0.4) < 1e-6,
    "External specular preserved",
)
check(
    abs(bsdf.inputs["Roughness"].default_value - 0.31) < 1e-6,
    "External roughness preserved",
)
check(
    bsdf.inputs["Alpha"].is_linked and bsdf.inputs["Normal"].is_linked,
    "Alpha and normal branches preserved",
)
finish_nodes = len(finished.node_tree.nodes)
bpy.ops.mcenv.tint_mode(mode="ENABLE")
check(
    len(finished.node_tree.nodes) == finish_nodes,
    "Repeated preparation does not stack finishing nodes",
)
scene.mc_env.material_saturation = 1.3
check(
    abs(
        scene.mc_env.appearance_group.nodes["Saturation"]
        .inputs["Saturation"]
        .default_value
        - 1.3
    )
    < 1e-6,
    "Live saturation updates a shared group, not image pixels",
)
scene.mc_env.material_saturation = 1
bpy.ops.mcenv.tint_mode(mode="MANUAL")
addon.material_tools.mix_sockets(finished.node_tree.nodes["Add Color"])[
    2
].default_value = (1, 1, 1, 1)
p = scene.mcenv_wireframe
p.width = 0.04
check(wire.apply(scene, [obj]) == (1, 1, 0), "Apply one UV border to a block face")
wiremat = obj.active_material
check(
    obj.data != original_mesh and other.data == original_mesh,
    "Shared mesh isolated only for selected object",
)
check(
    (len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons))
    == original_counts,
    "No extra vertices, edges or faces",
)
check(len(obj.modifiers) == 0, "No geometry or wireframe modifiers")
check(
    [tuple(d.uv) for d in obj.data.uv_layers.active.data] == uv_before,
    "Original active texture UV preserved",
)
check(
    len(other.data.uv_layers) == 1 and len(obj.data.uv_layers) == 2,
    "Auxiliary UV added only to selected mesh",
)
check(
    all(n.type != "WIREFRAME" for n in wiremat.node_tree.nodes),
    "No triangulation-based wireframe shader",
)
nodes_before = len(wiremat.node_tree.nodes)
wire.apply(scene, [obj])
check(
    len(wiremat.node_tree.nodes) == nodes_before and len(obj.data.uv_layers) == 2,
    "Repeated Add is idempotent",
)
p.enabled = False
check(
    p.group.nodes["Width"].outputs[0].default_value == 0,
    "Render visibility toggle removes mask",
)
p.enabled = True
p.color = (0, 0, 0, 1)
check(
    tuple(p.group.nodes["Line Color"].outputs[0].default_value) == (0, 0, 0, 1),
    "Live wire color",
)
# Deterministic shader render: emission isolates mask evaluation from lighting.
tree = wiremat.node_tree
border = next(n for n in tree.nodes if n.get("mcenv_wire"))
em = tree.nodes.new("ShaderNodeEmission")
tree.links.new(border.outputs["Color"], em.inputs["Color"])
out = next(n for n in tree.nodes if n.type == "OUTPUT_MATERIAL")
tree.links.new(em.outputs[0], out.inputs["Surface"])
bpy.ops.object.camera_add(location=(0, 0, 3))
cam = bpy.context.object
cam.data.type = "ORTHO"
cam.data.ortho_scale = 2.2
scene.camera = cam
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.cycles.samples = 1
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 220
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = "Standard"
scene.render.film_transparent = True
with tempfile.TemporaryDirectory(prefix="mcenv_128_") as temp:
    path = str(Path(temp) / "wire.png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)

    def pixel(x, y):
        k = (y * 220 + x) * 4
        return tuple(image.pixels[k : k + 3])

    check(max(pixel(11, 110)) < 0.03, "Cycles CPU render: actual dark border")
    check(pixel(110, 110)[0] > 0.3, "Cycles CPU render: textured/color center retained")
    check(pixel(80, 80)[0] > 0.3, "Cycles CPU render: no triangulation diagonal")
    save = str(Path(temp) / "roundtrip.blend")
    bpy.ops.wm.save_as_mainfile(filepath=save)
    bpy.ops.wm.open_mainfile(filepath=save)
    scene = bpy.context.scene
    p = scene.mcenv_wireframe
    obj = bpy.data.objects["Block face"]
    check(
        len(p.objects) == 1 and p.objects[0].object == obj and p.group is not None,
        "Wire settings and object references survive save/reload",
    )
finished = bpy.data.materials["orange_poplar_leaves • MCenv Shader"]
mat = bpy.data.materials["orange_poplar_leaves"]
shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
wire.restore(scene, 0)
check(
    obj.active_material == finished and len(obj.data.uv_layers) == 1,
    "Remove restores previous material and removes helper UV",
)
select(obj)
bpy.ops.mcenv.restore_finish()
check(obj.active_material == mat, "Restore original external shader after wire removal")
# Protect PBR texture sockets, not merely their scalar defaults.
rough = mat.node_tree.nodes.new("ShaderNodeValue")
mat.node_tree.links.new(rough.outputs[0], shader.inputs["Roughness"])
appearance.finish(scene, mat)
check(shader.inputs["Roughness"].is_linked, "Existing PBR roughness map preserved")
# Non-quads and unrelated scene datablocks are not touched.
bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=4)
sphere = bpy.context.object
sphere.data.materials.append(mat)
check(wire.apply(scene, [sphere])[0] == 0, "Non-axis-aligned geometry safely skipped")
# Tiled UVs include negative coordinates, while FACE ignores texture atlases.
select(obj)
uv = obj.data.uv_layers.active
for i, corner in enumerate(((-2, -1), (0, -1), (0, 1), (-2, 1))):
    uv.data[i].uv = corner
before = [tuple(x.uv) for x in uv.data]
p = scene.mcenv_wireframe
p.mode = "TILES"
wire.apply(scene, [obj])
layer = obj.data.uv_layers.get(p.objects[0].uv_name)
check(
    [tuple(x.uv) for x in layer.data] == before,
    "Tiled mode preserves negative and repeated UV extents",
)
check(
    [tuple(x.uv) for x in uv.data] == before,
    "Tiled mode does not rewrite texture coordinates",
)
check(
    bpy.ops.mcenv.tint_mode(mode="ENABLE") == {"CANCELLED"},
    "Tint cannot accidentally nest over active wire records",
)
p.mode = "FACE"
wire.apply(scene, [obj])
check(
    {tuple(x.uv) for x in layer.data} == {(0, 0), (1, 0), (1, 1), (0, 1)},
    "Face mode normalizes borders independently from atlas or tiling",
)
# Defer UI shader edits during a render, then flush at the next sync.
addon.engine._RENDERING[scene.as_pointer()] = scene.render.use_lock_interface
old = p.group.nodes["Width"].outputs[0].default_value
p.width = 0.08
check(
    p.group.nodes["Width"].outputs[0].default_value == old,
    "UI wire edits defer while render owns the graph",
)
addon.engine._RENDERING.clear()
wire.update(p, None)
check(
    abs(p.group.nodes["Width"].outputs[0].default_value - 0.04) < 1e-6,
    "Deferred wire settings flush without mesh work",
)
wire.restore(scene, 0)
second = bpy.data.scenes.new("Independent color scene")
check(
    appearance.style_group(second) != appearance.style_group(scene),
    "Separate scenes have independent color finish groups",
)
# Registered properties survive disable/enable without registration collisions.
addon.unregister()
addon.register()
check(
    hasattr(bpy.context.scene, "mcenv_wireframe"),
    "Addon unregister/re-register succeeds",
)
addon.unregister()
print(f"1.2.8 COMPLETE: {checks} checks passed", flush=True)
