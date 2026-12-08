# SPDX-License-Identifier: GPL-3.0-or-later
"""UV face borders, no modifiers, per-frame mesh work or extra render geometry.

A dedicated UV layer isolates borders from texture atlases/animation. Non-block
faces sample the tile center (no border). Mesh copying is limited to shared data.
"""

import uuid
import bpy
from bpy.props import (
    BoolProperty,
    FloatProperty,
    FloatVectorProperty,
    PointerProperty,
    CollectionProperty,
    EnumProperty,
    IntProperty,
    StringProperty,
)

UV_NAME = "MCenv_WireUV"


def update(self, context):
    from . import engine

    if context is not None and engine._RENDERING:
        engine._PENDING.add(self.id_data.as_pointer())
        return
    group = self.group
    if group:
        width = self.width * 0.5 if self.enabled else 0
        socket = group.nodes["Width"].outputs[0]
        if abs(socket.default_value - width) > 1e-7:
            socket.default_value = width
        socket = group.nodes["Line Color"].outputs[0]
        if tuple(socket.default_value) != tuple(self.color):
            socket.default_value = self.color


class MCENV_WireSlot(bpy.types.PropertyGroup):
    index: IntProperty()
    original: PointerProperty(type=bpy.types.Material)
    bound: PointerProperty(type=bpy.types.Material)
    link: StringProperty()


class MCENV_WireObject(bpy.types.PropertyGroup):
    object: PointerProperty(type=bpy.types.Object)
    mesh: PointerProperty(type=bpy.types.Mesh)
    uv_name: StringProperty()
    slots: CollectionProperty(type=MCENV_WireSlot)


class MCENV_WireSettings(bpy.types.PropertyGroup):
    enabled: BoolProperty(name="Show in render", default=True, update=update)
    width: FloatProperty(
        name="Thickness",
        description="Total line width as a fraction of one face/tile; 0.02 is 2 percent, independent of image resolution",
        default=0.02,
        min=0,
        max=0.25,
        precision=4,
        update=update,
    )
    color: FloatVectorProperty(
        name="Color",
        subtype="COLOR",
        size=4,
        default=(0.025, 0.025, 0.025, 1),
        min=0,
        max=1,
        update=update,
    )
    mode: EnumProperty(
        name="Border mapping",
        items=[
            (
                "FACE",
                "Block faces",
                "One rectangular outline per axis-aligned quad, independent of texture UV",
            ),
            (
                "TILES",
                "Texture UV tiles",
                "Repeat a border at integer active-UV tiles; use only for per-block/tiled UV, not atlases",
            ),
        ],
        default="FACE",
    )
    candidate: PointerProperty(name="Object", type=bpy.types.Object)
    objects: CollectionProperty(type=MCENV_WireObject)
    group: PointerProperty(type=bpy.types.NodeTree)
    token: StringProperty(options={"HIDDEN"})
    fold: BoolProperty(default=False, options={"SKIP_SAVE"})


def mask_group(settings):
    if settings.group:
        return settings.group
    group = bpy.data.node_groups.new("MCenv Wireframes", "ShaderNodeTree")
    group.interface.new_socket(
        name="Color", in_out="INPUT", socket_type="NodeSocketColor"
    )
    group.interface.new_socket(
        name="UV", in_out="INPUT", socket_type="NodeSocketVector"
    )
    group.interface.new_socket(
        name="Color", in_out="OUTPUT", socket_type="NodeSocketColor"
    )
    nodes, links = group.nodes, group.links
    inp, out = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    split = nodes.new("ShaderNodeSeparateXYZ")
    links.new(inp.outputs["UV"], split.inputs[0])
    width = nodes.new("ShaderNodeValue")
    width.name = "Width"
    color = nodes.new("ShaderNodeRGB")
    color.name = "Line Color"
    borders = []
    # pingpong(x, .5) = distance to the closest integer, including negative UVs.
    for axis in ("X", "Y"):
        distance = nodes.new("ShaderNodeMath")
        distance.operation = "PINGPONG"
        distance.inputs[1].default_value = 0.5
        links.new(split.outputs[axis], distance.inputs[0])
        borders.append(distance)
    minimum = nodes.new("ShaderNodeMath")
    minimum.operation = "MINIMUM"
    links.new(borders[0].outputs[0], minimum.inputs[0])
    links.new(borders[1].outputs[0], minimum.inputs[1])
    edge = nodes.new("ShaderNodeMath")
    edge.operation = "LESS_THAN"
    links.new(minimum.outputs[0], edge.inputs[0])
    links.new(width.outputs[0], edge.inputs[1])
    mix = nodes.new("ShaderNodeMixRGB")
    links.new(edge.outputs[0], mix.inputs[0])
    links.new(inp.outputs["Color"], mix.inputs[1])
    links.new(color.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], out.inputs["Color"])
    inp.location = (-700, 0)
    split.location = (-500, -150)
    for i, node in enumerate(borders):
        node.location = (-300, -i * 180)
    minimum.location = (-100, -150)
    width.location = (-100, -400)
    edge.location = (100, -150)
    color.location = (100, -400)
    mix.location = (320, 0)
    out.location = (570, 0)
    from .node_layout import arrange

    arrange(group.nodes, group.links)
    settings.group = group
    update(settings, None)
    return group


def block_quad(mesh, poly):
    if len(poly.vertices) != 4 or max(abs(v) for v in poly.normal) < 0.9999:
        return False
    coords = [mesh.vertices[i].co for i in poly.vertices]
    # Reject arbitrary trapezoids even if they lie on an axis plane.
    dimensions = [len({round(c[a], 5) for c in coords}) for a in range(3)]
    return sorted(dimensions) == [1, 2, 2]


def make_uv(obj, item, mode):
    mesh = obj.data
    previous = mesh.uv_layers.active
    if not item.uv_name:
        layer = mesh.uv_layers.new(name=UV_NAME, do_init=False)
        item.uv_name = layer.name
    else:
        layer = mesh.uv_layers.get(item.uv_name)
        if layer is None:
            layer = mesh.uv_layers.new(name=UV_NAME, do_init=False)
            item.uv_name = layer.name
    count = 0
    for poly in mesh.polygons:
        valid = block_quad(mesh, poly)
        for i, loop in enumerate(poly.loop_indices):
            if valid and mode == "TILES" and previous and previous != layer:
                layer.data[loop].uv = previous.data[loop].uv
            elif valid:
                layer.data[loop].uv = ((0, 0), (1, 0), (1, 1), (0, 1))[i]
            else:
                layer.data[loop].uv = (0.5, 0.5)
        count += int(valid)
    if previous:
        mesh.uv_layers.active = previous
    mesh.update()
    return count


def attach(material, group, uv_name):
    from .biome_materials import surface_color

    tree = material.node_tree
    targets = [
        surface_color(n)
        for n in tree.nodes
        if surface_color(n) is not None and any(o.is_linked for o in n.outputs)
    ]
    for socket in targets:
        if socket.is_linked and socket.links[0].from_node.get("mcenv_wire"):
            continue
        uv = tree.nodes.new("ShaderNodeUVMap")
        uv.uv_map = uv_name
        uv.name = "MCenv Border UV"
        node = tree.nodes.new("ShaderNodeGroup")
        node.node_tree = group
        node.name = "MCenv Wireframes"
        node["mcenv_wire"] = True
        node.location = (socket.node.location.x - 240, socket.node.location.y)
        uv.location = (node.location.x - 200, node.location.y - 250)
        tree.links.new(uv.outputs["UV"], node.inputs["UV"])
        if socket.is_linked:
            tree.links.new(socket.links[0].from_socket, node.inputs["Color"])
        else:
            node.inputs["Color"].default_value = socket.default_value[:]
        tree.links.new(node.outputs["Color"], socket)
    from .node_layout import layout_material

    layout_material(material)
    return bool(targets)


def apply(scene, objects):
    p = scene.mcenv_wireframe
    if not p.token:
        p.token = uuid.uuid4().hex
    group = mask_group(p)
    cache, faces, count, skipped = {}, 0, 0, 0
    for obj in objects:
        if (
            obj.type != "MESH"
            or obj.mode != "OBJECT"
            or obj.library
            or obj.override_library
            or obj.data.library
            or obj.get("mcenv_owner")
            or len(obj.users_scene) > 1
        ):
            skipped += 1
            continue
        item = next((r for r in p.objects if r.object == obj), None)
        if item and obj.data != item.mesh:
            skipped += 1
            continue
        if not any(block_quad(obj.data, f) for f in obj.data.polygons):
            skipped += 1
            continue
        if not any(
            s.material
            and s.material.use_nodes
            and any(
                n.type
                in {
                    "BSDF_PRINCIPLED",
                    "BSDF_DIFFUSE",
                    "BSDF_GLASS",
                    "BSDF_REFRACTION",
                    "BSDF_TRANSLUCENT",
                }
                for n in s.material.node_tree.nodes
            )
            for s in obj.material_slots
        ):
            skipped += 1
            continue
        if item is None:
            item = p.objects.add()
            item.object = obj
            if obj.data.users > 1:
                obj.data = obj.data.copy()
            item.mesh = obj.data
        faces += make_uv(obj, item, p.mode)
        records = {r.index: i for i, r in enumerate(item.slots)}
        for index, slot in enumerate(obj.material_slots):
            mat = slot.material
            if not mat or not mat.use_nodes:
                continue
            ri = records.get(index)
            record = item.slots[ri] if ri is not None else None
            if record and mat == record.bound:
                attach(mat, group, item.uv_name)
                continue
            key = (mat.as_pointer(), item.uv_name)
            copy = cache.get(key)
            if copy is None:
                copy = mat.copy()
                copy.name = mat.name + " • MCenv Wire"
                copy["mcenv_wire_owner"] = p.token
                if not attach(copy, group, item.uv_name):
                    bpy.data.materials.remove(copy)
                    continue
                cache[key] = copy
            if record is None:
                record = item.slots.add()
                record.index = index
            record.original, record.link = mat, slot.link
            record.bound = copy
            slot.link, slot.material = "OBJECT", copy
        count += 1
    return count, faces, skipped


def restore(scene, index):
    p = scene.mcenv_wireframe
    item = p.objects[index]
    obj, mesh = item.object, item.mesh
    materials = set()
    for r in item.slots:
        if r.bound:
            materials.add(r.bound)
        if obj and r.index < len(obj.material_slots):
            slot = obj.material_slots[r.index]
            if slot.material == r.bound:
                slot.link = (
                    "DATA"
                    if r.link == "DATA" and obj.data.materials[r.index] == r.original
                    else "OBJECT"
                )
                if slot.link == "OBJECT":
                    slot.material = r.original
    # If a later tool copied our material, strip only our border wrapper from
    # an object-local copy. Never remove its UV while leaving a live mask behind.
    if obj:
        for slot in obj.material_slots:
            mat = slot.material
            if not mat or not mat.use_nodes:
                continue
            if not any(
                n.get("mcenv_wire") and n.node_tree == p.group
                for n in mat.node_tree.nodes
            ):
                continue
            copy = mat.copy()
            slot.link = "OBJECT"
            slot.material = copy
            tree = copy.node_tree
            for node in list(tree.nodes):
                if not node.get("mcenv_wire") or node.node_tree != p.group:
                    continue
                source = node.inputs["Color"]
                upstream = source.links[0].from_socket if source.is_linked else None
                for edge in list(node.outputs["Color"].links):
                    if upstream:
                        tree.links.new(upstream, edge.to_socket)
                    else:
                        edge.to_socket.default_value = source.default_value[:]
                uv = (
                    node.inputs["UV"].links[0].from_node
                    if node.inputs["UV"].is_linked
                    else None
                )
                tree.nodes.remove(node)
                if uv and not any(s.is_linked for s in uv.outputs):
                    tree.nodes.remove(uv)
    # Keep the private mesh: restoring an old shared mesh could discard edits.
    if mesh and obj and obj.data == mesh:
        layer = mesh.uv_layers.get(item.uv_name)
        if layer:
            mesh.uv_layers.remove(layer)
    p.objects.remove(index)
    for mat in materials:
        if mat.users == 0:
            bpy.data.materials.remove(mat)


class MCENV_OT_wire_add(bpy.types.Operator):
    bl_idname = "mcenv.wire_add"
    bl_label = "Add / Update"
    bl_description = "Add renderable UV borders to chosen block meshes; no extra polygons or triangulation diagonals"
    bl_options = {"REGISTER", "UNDO"}
    use_selected: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    def execute(self, context):
        p = context.scene.mcenv_wireframe
        objects = (
            list(context.selected_objects)
            if self.use_selected or not p.candidate
            else [p.candidate]
        )
        count, faces, skipped = apply(context.scene, objects)
        self.report(
            {"INFO"},
            f"Wireframes: {count} objects, {faces} block faces; {skipped} unsupported objects skipped",
        )
        return {"FINISHED"} if count else {"CANCELLED"}


class MCENV_OT_wire_remove(bpy.types.Operator):
    bl_idname = "mcenv.wire_remove"
    bl_label = "Remove Wireframes"
    bl_options = {"REGISTER", "UNDO"}
    index: IntProperty(default=-1)

    def execute(self, context):
        p = context.scene.mcenv_wireframe
        if self.index >= 0:
            if self.index < len(p.objects):
                restore(context.scene, self.index)
        else:
            for i in range(len(p.objects) - 1, -1, -1):
                restore(context.scene, i)
        return {"FINISHED"}


def draw(layout, scene):
    p = scene.mcenv_wireframe
    box = layout.box()
    box.prop(
        p,
        "fold",
        text="Wireframes",
        icon="TRIA_DOWN" if p.fold else "TRIA_RIGHT",
        emboss=False,
    )
    if not p.fold:
        return
    box.prop(p, "enabled")
    box.prop(p, "color")
    box.prop(p, "width")
    box.prop(p, "mode")
    box.prop_search(p, "candidate", scene, "objects", text="Object")
    row = box.row(align=True)
    row.operator("mcenv.wire_add", text="Add / Update")
    row.operator("mcenv.wire_add", text="Add Selected").use_selected = True
    for i, item in enumerate(p.objects):
        row = box.row(align=True)
        row.label(
            text=item.object.name if item.object else "Missing object", icon="MESH_DATA"
        )
        row.operator("mcenv.wire_remove", text="", icon="X").index = i
    if p.objects:
        box.operator("mcenv.wire_remove", text="Remove All")
    box.label(text="UV shader borders; no extra render geometry.", icon="INFO")
    box.label(text="Remove before rebuilding materials or meshes.")


CLASSES = (
    MCENV_WireSlot,
    MCENV_WireObject,
    MCENV_WireSettings,
    MCENV_OT_wire_add,
    MCENV_OT_wire_remove,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mcenv_wireframe = PointerProperty(type=MCENV_WireSettings)


def unregister():
    del bpy.types.Scene.mcenv_wireframe
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
