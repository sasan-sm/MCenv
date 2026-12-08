# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene-local saturation and restorable tint copies; never rewrite PBR graphs."""

import bpy


def style_group(scene):
    p = scene.mc_env
    group = p.appearance_group
    if group is None:
        group = bpy.data.node_groups.new("MCenv Color Finish", "ShaderNodeTree")
        group.interface.new_socket(
            name="Color", in_out="INPUT", socket_type="NodeSocketColor"
        )
        group.interface.new_socket(
            name="Color", in_out="OUTPUT", socket_type="NodeSocketColor"
        )
        inp = group.nodes.new("NodeGroupInput")
        out = group.nodes.new("NodeGroupOutput")
        hsv = group.nodes.new("ShaderNodeHueSaturation")
        hsv.name = "Saturation"
        inp.location, hsv.location, out.location = (-250, 0), (0, 0), (250, 0)
        group.links.new(inp.outputs["Color"], hsv.inputs["Color"])
        group.links.new(hsv.outputs["Color"], out.inputs["Color"])
        p.appearance_group = group
    socket = group.nodes["Saturation"].inputs["Saturation"]
    if abs(socket.default_value - p.material_saturation) > 1e-6:
        socket.default_value = p.material_saturation
    return group


def update(self, context):
    from . import engine

    if context is not None and engine._RENDERING:
        engine._PENDING.add(self.id_data.as_pointer())
        return
    # Prepared materials have no optional finish node at neutral saturation.
    # Only a changed control value triggers this scan, never every frame.
    value = float(self.material_saturation)
    previous = self.get("mcenv_saturation_applied", 1.0)
    if abs(previous - value) > 1e-6:
        if (abs(previous - 1.0) < 1e-6) != (abs(value - 1.0) < 1e-6):
            for mat in bpy.data.materials:
                if mat.use_nodes and mat.get("mcenv_shader_scene") == self.id_data:
                    finish(self.id_data, mat)
        self["mcenv_saturation_applied"] = value
    group = self.appearance_group
    if group and group.nodes.get("Saturation"):
        socket = group.nodes["Saturation"].inputs["Saturation"]
        if abs(socket.default_value - self.material_saturation) > 1e-6:
            socket.default_value = self.material_saturation


def finish(scene, material):
    tree = material.node_tree
    neutral = abs(scene.mc_env.material_saturation - 1.0) < 1e-6
    material["mcenv_shader_scene"] = scene
    group = None if neutral else style_group(scene)
    # Filter BEFORE editing. A snapshot of ALL nodes can contain a finish
    # wrapper deleted earlier in this loop; reading its .type is use-after-free
    # in Blender's RNA (the supplied Windows strlen crash).
    shaders = [
        n
        for n in tree.nodes
        if n.type in {"BSDF_PRINCIPLED", "BSDF_GLASS", "BSDF_DIFFUSE"}
    ]
    for shader in shaders:
        socket = shader.inputs[
            "Base Color" if shader.type == "BSDF_PRINCIPLED" else "Color"
        ]
        # Color finishing belongs before the owned border wrapper: do not
        # saturate its line color or stack a second finish around it.
        seen = set()
        while socket.is_linked:
            wrapper = socket.links[0].from_node
            if not wrapper.get("mcenv_wire") or wrapper.as_pointer() in seen:
                break
            seen.add(wrapper.as_pointer())
            socket = wrapper.inputs["Color"]
        existing = socket.links[0].from_node if socket.is_linked else None
        if existing and existing.get("mcenv_color_finish"):
            if neutral:
                inp = existing.inputs["Color"]
                source = inp.links[0].from_socket if inp.is_linked else None
                value = inp.default_value[:]
                # A wrapper may feed multiple shaders. Restore all consumers
                # while it is alive, then discard it once; no stale RNA reads.
                for edge in list(existing.outputs["Color"].links):
                    destination = edge.to_socket
                    if source is not None:
                        tree.links.new(source, destination)
                    else:
                        tree.links.remove(edge)
                        destination.default_value = value
                tree.nodes.remove(existing)
            else:
                existing.mute = neutral
            continue
        if neutral:
            continue
        node = tree.nodes.new("ShaderNodeGroup")
        node.mute = neutral
        node.node_tree = group
        node.name = "MCenv Color Finish"
        node.label = "MCenv saturation (1 = neutral)"
        node["mcenv_color_finish"] = True
        node.location = (shader.location.x - 240, shader.location.y + 80)
        if socket.is_linked:
            tree.links.new(socket.links[0].from_socket, node.inputs["Color"])
        else:
            node.inputs["Color"].default_value = socket.default_value[:]
        tree.links.new(node.outputs["Color"], socket)
    from .node_layout import layout_material

    layout_material(material)


class MCENV_OT_restore_finish(bpy.types.Operator):
    bl_idname = "mcenv.restore_finish"
    bl_label = "Restore Selected Shaders"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .material_tools import selected_meshes

        selected = {obj.as_pointer() for obj in selected_meshes(context)}
        if any(
            r.object and r.object.as_pointer() in selected
            for r in context.scene.mcenv_wireframe.objects
        ):
            self.report(
                {"WARNING"},
                "Remove Wireframes from selected objects before restoring shaders",
            )
            return {"CANCELLED"}
        records = context.scene.mc_env.appearance_bindings
        for i in range(len(records) - 1, -1, -1):
            r = records[i]
            if r.object and r.object.as_pointer() not in selected:
                continue
            mat = r.bound
            if r.object and r.slot_index < len(r.object.material_slots):
                slot = r.object.material_slots[r.slot_index]
                if slot.material == mat:
                    slot.link = (
                        "DATA"
                        if r.original_link == "DATA"
                        and r.object.data.materials[r.slot_index] == r.original
                        else "OBJECT"
                    )
                    if slot.link == "OBJECT":
                        slot.material = r.original
            records.remove(i)
            if mat and mat.users == 0:
                bpy.data.materials.remove(mat)
        return {"FINISHED"}


CLASSES = (MCENV_OT_restore_finish,)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
