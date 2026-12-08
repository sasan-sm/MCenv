# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, undoable shader/tint operations on selected-object copies."""

import bpy
from bpy.props import EnumProperty
from .shaders import color_mix, mix_sockets, is_grayscale
from .biome_materials import flag, diffuse_images, classify, normalized


def selected_meshes(context):
    """Properties editors do not expose context.selected_objects reliably."""
    layer = context.view_layer
    return [
        obj
        for obj in layer.objects
        if obj.type == "MESH" and obj.select_get(view_layer=layer)
    ]


def active_material(context):
    obj = context.view_layer.objects.active
    return obj.active_material if obj and obj.type == "MESH" else None


def editable_materials(context, predicate=None):
    """One copy per source per operation, shared within the selected scope.

    Retain collection indices only. CollectionProperty.add can relocate RNA.
    Existing finish bindings provide a common Restore Selected Shaders action.
    """
    from .engine import owner

    scene, cache = context.scene, {}
    records = scene.mc_env.appearance_bindings
    indices = {
        (r.object.as_pointer(), r.slot_index): i
        for i, r in enumerate(records)
        if r.object
    }
    result = []
    for obj in selected_meshes(context):
        if (
            obj.type != "MESH"
            or obj.library
            or obj.override_library
            or obj.data.library
            or obj.get("mcenv_owner")
            or len(obj.users_scene) > 1
        ):
            continue
        for slot_index, slot in enumerate(obj.material_slots):
            old = slot.material
            if not old or not old.use_nodes or old.library:
                continue
            if predicate is not None and not predicate(old):
                continue
            index = indices.get((obj.as_pointer(), slot_index))
            if index is not None and records[index].bound == old:
                mat = old
            else:
                mat = cache.get(old.as_pointer())
                if mat is None:
                    mat = old.copy()
                    mat.name = old.name.split(" • MCenv", 1)[0] + " • MCenv Shader"
                    mat["mcenv_shader_scene"] = scene
                    mat["mcenv_finish_owner"] = owner(scene)
                    cache[old.as_pointer()] = mat
                if index is None:
                    index = len(records)
                    records.add()
                    indices[(obj.as_pointer(), slot_index)] = index
                r = records[index]
                r.object, r.slot_index, r.original, r.original_link = (
                    obj,
                    slot_index,
                    old,
                    slot.link,
                )
                slot.link, slot.material = "OBJECT", mat
                r.bound = mat
            if mat not in result:
                result.append(mat)
    return result


def ensure_tint(scene, mat):
    stages = [
        n
        for n in mat.node_tree.nodes
        if mix_sockets(n)
        and (flag(n, "MCPREP_saturate") or n.name == "Add Color" or n.get("mcenv_tint"))
    ]
    if stages:
        images = diffuse_images(mat)
        kind = classify(mat)
        if not kind and images and "leaves" in normalized(images[0].name):
            kind = "FOLIAGE"
        for n in stages:
            if "mcenv_tint_auto" not in n:
                n["mcenv_tint_auto"] = (
                    is_grayscale(images[0]) if len(images) == 1 else not n.mute
                )
            if kind and not n.get("mcenv_native_tint") and not n.get("mcenv_tint"):
                n["mcenv_tint"], n["mcenv_baseline"] = kind, (1.0, 1.0, 1.0)
        return stages
    images = diffuse_images(mat)
    if len(images) != 1:
        return []
    image = images[0]
    kind = classify(mat)
    if not kind:
        name = normalized(image.name)
        # Modded, precolored leaves also get a user-controllable stage.
        kind = "FOLIAGE" if "leaves" in name else None
    if not kind:
        return []
    from .engine import biome_color

    tree = mat.node_tree
    for tex in [n for n in tree.nodes if n.type == "TEX_IMAGE" and n.image == image]:
        destinations = [edge.to_socket for edge in tex.outputs["Color"].links]
        if not destinations:
            continue
        n = color_mix(tree.nodes)
        n["MCPREP_saturate"] = True
        n["mcenv_tint_auto"] = is_grayscale(image)
        n["mcenv_tint"] = kind
        n["mcenv_baseline"] = (1.0, 1.0, 1.0)
        n.mute = not is_grayscale(image)
        _, a, b, out = mix_sockets(n)
        b.default_value = tuple(biome_color(scene.mc_env, kind)) + (1,)
        tree.links.new(tex.outputs["Color"], a)
        for socket in destinations:
            tree.links.new(out, socket)
        n.location = (tex.location.x + 260, tex.location.y + 150)
        stages.append(n)
    return stages


def tint_mode(scene, node, mode):
    _, _, color, _ = mix_sockets(node)
    if "mcenv_tint_auto" not in node:
        node["mcenv_tint_auto"] = not node.mute
    node["mcenv_tint_mode"] = mode
    node.mute = False
    node.hide = False
    kind = node.get("mcenv_native_tint")
    if kind or mode == "MANUAL":
        for channel in range(3):
            color.driver_remove("default_value", channel)
    if kind:
        if mode != "MANUAL":
            for channel in range(3):
                driver = color.driver_add("default_value", channel).driver
                var = driver.variables.new()
                var.name, var.type = "tint", "SINGLE_PROP"
                var.targets[0].id_type, var.targets[0].id = "SCENE", scene
                var.targets[0].data_path = "mcenv_world.tint_" + kind + "[%d]" % channel
                driver.expression = "tint"
    elif node.get("mcenv_tint") and mode != "MANUAL":
        from .biome_materials import tint_value

        color.default_value = tint_value(scene.mc_env, node)


class MCENV_OT_tint_mode(bpy.types.Operator):
    bl_idname = "mcenv.tint_mode"
    bl_label = "Add Color"
    bl_description = "Enable biome tint on selected-object copies; Manual releases tint drivers for direct color editing"
    bl_options = {"REGISTER", "UNDO"}
    mode: EnumProperty(
        items=[
            (
                "ENABLE",
                "Add Color",
                "Force biome multiply, including precolored textures",
            ),
            ("MANUAL", "Manual Color", "Enable Add Color and release biome control"),
        ],
        default="ENABLE",
    )

    def execute(self, context):
        from .engine import _RENDERING

        if _RENDERING or bpy.app.is_job_running("RENDER"):
            return {"CANCELLED"}
        count = 0
        selected = selected_meshes(context)
        if any(
            r.object in selected
            for r in context.scene.mcenv_wireframe.objects
            if r.object
        ):
            self.report(
                {"WARNING"},
                "Remove wireframes from selected objects before editing tint",
            )
            return {"CANCELLED"}
        if not selected:
            self.report({"WARNING"}, "Select at least one editable mesh in the 3D View")
            return {"CANCELLED"}

        def supports_tint(mat):
            return (
                any(
                    mix_sockets(n)
                    and (
                        flag(n, "MCPREP_saturate")
                        or n.name == "Add Color"
                        or n.get("mcenv_tint")
                        or n.get("mcenv_native_tint")
                    )
                    for n in mat.node_tree.nodes
                )
                or classify(mat)
                or any("leaves" in normalized(im.name) for im in diffuse_images(mat))
            )

        for mat in editable_materials(context, supports_tint):
            for node in ensure_tint(context.scene, mat):
                tint_mode(context.scene, node, self.mode)
                count += 1
            from .appearance import finish

            finish(context.scene, mat)
        self.report({"INFO"}, f"{count} Add Color stages: {self.mode}")
        return {"FINISHED"} if count else {"CANCELLED"}


def draw(layout, context):
    box = layout.column(align=True)
    box.enabled = not bpy.app.is_job_running("RENDER")
    box.operator_context = "EXEC_DEFAULT"
    box.operator("mcenv.tint_mode", text="Add Color", icon="COLOR").mode = "ENABLE"
    box.operator("mcenv.tint_mode", text="Manual Color (Unlock Tint)").mode = "MANUAL"
    mat = active_material(context)
    if mat and mat.use_nodes:
        for n in mat.node_tree.nodes:
            sockets = mix_sockets(n)
            if sockets and (
                flag(n, "MCPREP_saturate")
                or n.get("mcenv_tint")
                or n.get("mcenv_native_tint")
            ):
                row = box.row()
                row.prop(n, "mute", text=n.name + " muted")
                color = box.row()
                color.enabled = n.get("mcenv_tint_mode") == "MANUAL"
                color.prop(sockets[2], "default_value", text="Tint color")
                if not color.enabled:
                    box.label(text="Choose Manual Color to edit tint RGB.")
    box.operator("mcenv.restore_finish", icon="LOOP_BACK")
    box.separator()
    box.prop(context.scene.mc_env, "material_saturation")


CLASSES = (MCENV_OT_tint_mode,)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
