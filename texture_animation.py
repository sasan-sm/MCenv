# SPDX-License-Identifier: GPL-3.0-or-later
"""Packed atlas animation: shared UV clocks, no exported files or image copies.

Only cached group names survive between callbacks; never retain RNA wrappers
across undo, material rebuilds, node deletion or file load. Frame evaluation
changes values only, never creates/removes nodes or links.
"""

import hashlib
import json
from pathlib import Path
import bpy
from bpy.app.handlers import persistent
from .animation_data import parse_animation, sample, offset, timeline

_GROUPS = set()


def animation_group(scene, data):
    from .engine import owner

    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    key = owner(scene) + ":" + serialized
    name = "MCenv Atlas " + hashlib.sha256(key.encode()).hexdigest()[:24]
    group = bpy.data.node_groups.get(name)
    if group is None:
        group = bpy.data.node_groups.new(name, "ShaderNodeTree")
        group["mcenv_animation"] = serialized
        group["mcenv_animation_scene"] = scene
        group.interface.new_socket(
            name="UV", in_out="INPUT", socket_type="NodeSocketVector"
        )
        for label, socket_type in [
            ("Current UV", "NodeSocketVector"),
            ("Next UV", "NodeSocketVector"),
            ("Blend", "NodeSocketFloat"),
        ]:
            group.interface.new_socket(
                name=label, in_out="OUTPUT", socket_type=socket_type
            )
        nodes, links = group.nodes, group.links
        inp, out = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
        wrap = nodes.new("ShaderNodeVectorMath")
        wrap.operation = "FRACTION"
        links.new(inp.outputs["UV"], wrap.inputs[0])
        for label in ("Current", "Next"):
            mapping = nodes.new("ShaderNodeVectorMath")
            mapping.name, mapping.operation = label, "MULTIPLY_ADD"
            mapping.inputs[1].default_value = (1 / data["cols"], 1 / data["rows"], 1)
            links.new(wrap.outputs[0], mapping.inputs[0])
            links.new(mapping.outputs[0], out.inputs[label + " UV"])
        value = nodes.new("ShaderNodeValue")
        value.name = "Blend"
        links.new(value.outputs[0], out.inputs["Blend"])
        inp.location, wrap.location, out.location = (-600, 0), (-400, 0), (250, 0)
        nodes["Current"].location, nodes["Next"].location = (-150, 100), (-150, -100)
        value.location = (50, -300)
        from .node_layout import arrange

        arrange(group.nodes, group.links)
    _GROUPS.add(group.name)
    update_group(group, scene)
    return group


def update_group(group, scene):
    data_string = group["mcenv_animation"]
    data = timeline(data_string)[0]
    p = scene.mc_env
    seconds = (
        (scene.frame_current_final - scene.frame_start)
        * scene.render.fps_base
        / max(1, scene.render.fps)
    )
    ticks = seconds * p.texture_fps if p.animate and p.texture_animate else 0
    current, following, factor = sample(data_string, ticks)
    for label, index in (("Current", current), ("Next", following)):
        socket = group.nodes[label].inputs[2]
        value = offset(index, data["cols"], data["rows"])
        if any(abs(a - b) > 1e-7 for a, b in zip(socket.default_value, value)):
            socket.default_value = value
    socket = group.nodes["Blend"].outputs[0]
    if abs(socket.default_value - factor) > 1e-7:
        socket.default_value = factor


def update(scene):
    for name in tuple(_GROUPS):
        group = bpy.data.node_groups.get(name)
        if group is None:
            _GROUPS.discard(name)
        elif group.get("mcenv_animation_scene") == scene:
            update_group(group, scene)


def attach(scene, material, tex, data):
    """Preserve incoming UV mapping and texture output consumers; idempotent."""
    nodes, links = material.node_tree.nodes, material.node_tree.links
    if tex.get("mcenv_animated"):
        color_node = nodes.get(tex.get("mcenv_color_result", ""))
        alpha_node = nodes.get(tex.get("mcenv_alpha_result", ""))
        if color_node and alpha_node:
            from .shaders import mix_sockets

            return mix_sockets(color_node)[3], alpha_node.outputs[0]
        return tex.outputs["Color"], tex.outputs["Alpha"]
    group_node = nodes.new("ShaderNodeGroup")
    group_node.node_tree = animation_group(scene, data)
    group_node.name = "MCenv Texture Animation"
    group_node.location = (tex.location.x - 280, tex.location.y)
    vector = tex.inputs["Vector"]
    if vector.is_linked:
        links.new(vector.links[0].from_socket, group_node.inputs["UV"])
    else:
        uv = nodes.new("ShaderNodeTexCoord")
        uv.location = (tex.location.x - 500, tex.location.y)
        links.new(uv.outputs["UV"], group_node.inputs["UV"])
    links.new(group_node.outputs["Current UV"], vector)
    tex["mcenv_animated"] = True
    color, alpha = tex.outputs["Color"], tex.outputs["Alpha"]
    if data["interpolate"] and len(data["frames"]) > 1:
        next_tex = nodes.new("ShaderNodeTexImage")
        next_tex.name = tex.name + " next frame"
        next_tex["mcenv_animation_next"] = True
        next_tex.image, next_tex.interpolation = tex.image, tex.interpolation
        next_tex.extension = tex.extension
        links.new(group_node.outputs["Next UV"], next_tex.inputs["Vector"])
        from .shaders import color_mix, mix_sockets

        mix = color_mix(nodes, tex.name + " frame interpolation", "MIX")
        fac, a, b, color = mix_sockets(mix)
        links.new(group_node.outputs["Blend"], fac)
        links.new(tex.outputs["Color"], a)
        links.new(next_tex.outputs["Color"], b)
        opacity = nodes.new("ShaderNodeMix")
        opacity.data_type = "FLOAT"
        opacity.name = tex.name + " alpha interpolation"
        links.new(group_node.outputs["Blend"], opacity.inputs[0])
        links.new(tex.outputs["Alpha"], opacity.inputs[2])
        links.new(next_tex.outputs["Alpha"], opacity.inputs[3])
        alpha = opacity.outputs[0]
        tex["mcenv_color_result"] = mix.name
        tex["mcenv_alpha_result"] = opacity.name
    material["mcenv_animation_version"] = 200
    from .node_layout import layout_material

    layout_material(material)
    return color, alpha


def node_metadata(tex, fallback=False):
    image = tex.image
    if (
        not image
        or tex.get("mcenv_animation_next")
        or tex.get("mcenv_animated")
        or image.source in {"SEQUENCE", "MOVIE", "TILED"}
    ):
        return None
    raw = image.get("mcenv_mcmeta")
    if raw is None:
        path = Path(bpy.path.abspath(image.filepath, library=image.library) + ".mcmeta")
        if path.is_file():
            if path.stat().st_size > 1024 * 1024:
                raise ValueError("Animation metadata exceeds 1 MiB")
            raw = path.read_text(encoding="utf-8-sig")
    if raw is not None:
        data = parse_animation(json.loads(raw), *image.size)
        if data is not None or not fallback:
            return data
    width, height = image.size
    if fallback and width and height > width and height % width == 0:
        return parse_animation({"animation": {}}, width, height)
    return None


def bind_material(scene, material, fallback=False):
    count = 0
    for tex in [n for n in material.node_tree.nodes if n.type == "TEX_IMAGE"]:
        if not tex.image:
            continue
        data = node_metadata(tex, fallback)
        if data is None:
            continue
        # Do not retain links while nodes are being created or collection storage moves.
        color_targets = [edge.to_socket for edge in tex.outputs["Color"].links]
        alpha_targets = [edge.to_socket for edge in tex.outputs["Alpha"].links]
        color, alpha = attach(scene, material, tex, data)
        for socket in color_targets:
            material.node_tree.links.new(color, socket)
        for socket in alpha_targets:
            material.node_tree.links.new(alpha, socket)
        count += 1
    return count


@persistent
def rebuild_registry(*args):
    _GROUPS.clear()
    _GROUPS.update(g.name for g in bpy.data.node_groups if g.get("mcenv_animation"))
    timeline.cache_clear()


def register():
    for handlers in (
        bpy.app.handlers.load_post,
        bpy.app.handlers.undo_post,
        bpy.app.handlers.redo_post,
    ):
        if rebuild_registry not in handlers:
            handlers.append(rebuild_registry)
    bpy.app.timers.register(rebuild_registry, first_interval=0.1)


def unregister():
    for handlers in (
        bpy.app.handlers.load_post,
        bpy.app.handlers.undo_post,
        bpy.app.handlers.redo_post,
    ):
        if rebuild_registry in handlers:
            handlers.remove(rebuild_registry)
    if bpy.app.timers.is_registered(rebuild_registry):
        bpy.app.timers.unregister(rebuild_registry)
    _GROUPS.clear()
    timeline.cache_clear()
