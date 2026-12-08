# SPDX-License-Identifier: GPL-3.0-or-later
"""Native material preparation; source IDs survive resource-pack swaps.

Design reference: MCprep materials/generate.py and prep.py (GPL-3.0).
Original implementation for MCenv's per-face, namespaced Java model pipeline.
"""

from pathlib import Path
import tempfile
import json

import bpy

from .world_models import resource_path, surface_definition, tint_kind
from .shaders import color_mix, mix_sockets, principled_defaults, is_grayscale, category


def load_image(owner, texture, raw=None):
    if texture in owner.image_cache:
        return owner.image_cache[texture]
    if raw is None:
        raw = (
            owner.resources.read(resource_path(texture, "textures", ".png"))
            if texture
            else None
        )
    if not raw:
        owner.missing_textures.add(texture)
        owner.image_cache[texture] = None
        return None
    with tempfile.TemporaryDirectory(prefix="mcenv_") as folder:
        target = Path(folder) / (texture.split("/")[-1] + ".png")
        target.write_bytes(raw)
        image = bpy.data.images.load(str(target), check_existing=False)
        owner.images.append(image)
        image.alpha_mode = "STRAIGHT"
        image.pack()
        image.filepath = "//MCenv_textures/" + texture.replace(":", "/") + ".png"
    image["mcenv_texture"] = texture
    from .animation_data import parse_animation

    # Resolve the sidecar from the SAME provider as the PNG, not a lower pack.
    path = resource_path(texture, "textures", ".png")
    meta = (
        owner.resources.texture_metadata(path)
        if hasattr(owner.resources, "texture_metadata")
        else owner.resources.json(path + ".mcmeta")
    )
    try:
        parse_animation(meta, *image.size)
        image["mcenv_mcmeta"] = json.dumps(meta)
    except (ValueError, TypeError) as exc:
        image["mcenv_mcmeta"] = "{}"
        print("MCenv invalid animation metadata:", texture, str(exc))
    owner.image_cache[texture] = image
    return image


def texture_node(owner, nodes, links, texture, role="diffuse", raw=None):
    # Diffuse and emission may intentionally reference the same source image.
    for existing in nodes:
        if existing.type == "TEX_IMAGE" and existing.get("mcenv_texture") == texture:
            return existing
    image = load_image(owner, texture, raw)
    if not image:
        return None
    node = nodes.new("ShaderNodeTexImage")
    node.name = node.label = (
        "Diffuse Texture" if role == "diffuse" else "Emission Texture"
    )
    node["MCPREP_diffuse"] = role == "diffuse"
    node["mcenv_texture"] = texture
    node.image, node.interpolation = image, "Closest"
    node.extension = "REPEAT"
    nodes.active = node
    return node


def animated_outputs(owner, mat, tex):
    from .texture_animation import node_metadata, attach

    if tex.get("mcenv_animated"):
        return attach(owner.scene, mat, tex, None)
    data = node_metadata(tex)
    return (
        attach(owner.scene, mat, tex, data)
        if data
        else (tex.outputs["Color"], tex.outputs["Alpha"])
    )


def tinted_output(owner, nodes, links, output, state, tint, image=None):
    if not tint:
        return output
    # Always retain the reference Add Color stage, muted for colored packs.
    image = image or output.node.image
    kind = tint_kind(state, tint)
    mix = color_mix(nodes)
    mix.label = "MCenv biome / MCprep Add Color"
    mix["MCPREP_saturate"] = True
    mix["mcenv_native_tint"] = kind
    mix["mcenv_tint_auto"] = is_grayscale(image)
    mix["mcenv_tint_mode"] = "AUTO"
    mix.mute = not is_grayscale(image)
    _, a, b, result = mix_sockets(mix)
    b.default_value = tuple(getattr(owner.scene.mcenv_world, "tint_" + kind)) + (1,)
    for channel in range(3):
        driver = b.driver_add("default_value", channel).driver
        var = driver.variables.new()
        var.name, var.type = "tint", "SINGLE_PROP"
        var.targets[0].id_type, var.targets[0].id = "SCENE", owner.scene
        var.targets[0].data_path = "mcenv_world.tint_" + kind + "[%d]" % channel
        driver.expression = "tint"
    links.new(output, a)
    return result


def layout_material_nodes(mat):
    """Readable left-to-right DAG layout; no operators or active editor needed.

    A simple tinted cutout follows texture/tint -> multiply/alpha -> BSDF ->
    output, matching the requested reference. Complex emission/animation/layer
    branches receive their own spaced rows and columns.
    """
    nodes = list(mat.node_tree.nodes)
    links = list(mat.node_tree.links)
    if len(nodes) <= 7 and all(
        n.type not in ("VECT_MATH", "NEW_GEOMETRY") for n in nodes
    ):
        placements = {
            "TEX_IMAGE": (-1000, 240, 240),
            "RGB": (-1000, -180, 230),
            "MIX_RGB": (-660, 180, 190),
            "MIX": (-660, 400, 200),
            "MATH": (-660, -170, 190),
            "GROUP": (-320, 240, 210),
            "BSDF_PRINCIPLED": (0, 240, 240),
            "OUTPUT_MATERIAL": (360, 240, 190),
        }
        if len({n.type for n in nodes}) == len(nodes):
            for node in nodes:
                x, y, width = placements.get(node.type, (-1050, 240, 190))
                node.location, node.width = (x, y), width
            return
    incoming = {n: [] for n in nodes}
    for link in links:
        incoming[link.to_node].append(link.from_node)
    levels = {}

    def level(node, chain=()):
        if node in levels:
            return levels[node]
        if node in chain:
            return 0
        levels[node] = max(
            (level(p, chain + (node,)) + 1 for p in incoming[node]), default=0
        )
        return levels[node]

    columns = {}
    for node in nodes:
        columns.setdefault(level(node), []).append(node)
    heights = {
        "TEX_IMAGE": 360,
        "RGB": 310,
        "MIX_RGB": 260,
        "MATH": 200,
        "BSDF_PRINCIPLED": 850,
        "TEX_COORD": 280,
        "NEW_GEOMETRY": 470,
        "OUTPUT_MATERIAL": 220,
    }
    for column, items in columns.items():
        y = 280
        for node in sorted(items, key=lambda n: (n.type == "MATH", n.type, n.name)):
            node.width = (
                240 if node.type in ("TEX_IMAGE", "RGB", "BSDF_PRINCIPLED") else 200
            )
            node.location = (column * 340, y)
            y -= heights.get(node.type, 280) + 100


def composite_layer(nodes, links, base, layer, alpha, name="Grass overlay over dirt"):
    """Shared native/external grass blend: tint only the overlay, retain dirt."""
    mix = color_mix(nodes, name, blend="MIX")
    factor, a, b, result = mix_sockets(mix)
    links.new(alpha, factor)
    links.new(base, a)
    links.new(layer, b)
    return result


def prepare_material(owner, mat, texture, state, tint):
    """Rebuild only an MCenv-owned material, without modifying UVs or geometry."""
    mat.use_nodes = True
    mat["mcenv_block"], mat["mcenv_texture"] = state[0], texture
    mat["mcenv_native"], mat["mcenv_tint"] = True, bool(tint)
    mat["mcenv_state"] = json.dumps(dict(state[1]), sort_keys=True)
    mat["mcenv_shader_version"] = 200
    mat["mcenv_shader_scene"] = owner.scene
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    if mat.node_tree.animation_data:
        mat.node_tree.animation_data_clear()
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new("ShaderNodeBsdfPrincipled")
    links.new(shader.outputs["BSDF"], out.inputs["Surface"])
    principled_defaults(shader, state[0])
    shader.inputs["Base Color"].default_value = (0.7, 0.08, 0.7, 1)
    mat.diffuse_color = (0.7, 0.08, 0.7, 1)
    mat.use_backface_culling = True
    mat.surface_render_method = "DITHERED"
    if hasattr(mat, "use_transparency_overlap"):
        mat.use_transparency_overlap = False
    spec = surface_definition(texture, tint)
    color, alpha = None, None
    for source, colored in spec["layers"]:
        tex = texture_node(owner, nodes, links, source)
        if tex is None:
            continue
        tex_color, tex_alpha = animated_outputs(owner, mat, tex)
        layer = tinted_output(owner, nodes, links, tex_color, state, colored, tex.image)
        if color is None:
            color, alpha = layer, tex_alpha
        else:
            # The opaque dirt face remains visible through the grass overlay.
            color = composite_layer(nodes, links, color, layer, tex_alpha)
            # mix(base_alpha, 1, overlay_alpha) = a + b*(1-a).
            # One float mix replaces two Math nodes without changing coverage.
            coverage = nodes.new("ShaderNodeMix")
            coverage.name = coverage.label = "Layer coverage"
            coverage.data_type = "FLOAT"
            coverage.inputs[3].default_value = 1
            links.new(tex_alpha, coverage.inputs[0])
            links.new(alpha, coverage.inputs[2])
            alpha = coverage.outputs[0]
    for source, strength in spec.get("emission", []):
        tex = texture_node(owner, nodes, links, source, role="emission")
        if tex is None:
            continue
        # Alpha-mask the light, not the entire plant: transparent/black areas
        # of a firefly glow map must never overwrite its diffuse foliage.
        tex_color, tex_alpha = animated_outputs(owner, mat, tex)
        glow = color_mix(nodes, "Emission texture x alpha mask")
        _, a, b, result = mix_sockets(glow)
        links.new(tex_color, a)
        links.new(tex_alpha, b)
        links.new(result, shader.inputs["Emission Color"])
        shader.inputs["Emission Strength"].default_value = float(strength)
        if alpha is not None:
            union = nodes.new("ShaderNodeMath")
            union.operation = "MAXIMUM"
            union.label = "Diffuse + glow coverage"
            links.new(alpha, union.inputs[0])
            links.new(tex_alpha, union.inputs[1])
            alpha = union.outputs[0]
    if color is not None:
        links.new(color, shader.inputs["Base Color"])
        # MCprep Simple: pass texture alpha through unchanged, including
        # antialiased resource-pack edges. No redundant cutout Math node.
        if not spec.get("emission") and (
            category(state[0], "emit")
            or any(category(source, "emit") for source, _ in spec["layers"])
        ):
            links.new(color, shader.inputs["Emission Color"])
            shader.inputs["Emission Strength"].default_value = 1.0
        if spec.get("cull_backfaces"):
            # Eevee's material culling is not a Cycles shader operation. The
            # explicit reverse face of crossed models must be transparent in
            # both engines, otherwise coplanar reverse faces self-darken.
            geom = nodes.new("ShaderNodeNewGeometry")
            gate = nodes.new("ShaderNodeMath")
            gate.operation = "SUBTRACT"
            gate.use_clamp = True
            links.new(alpha, gate.inputs[0])
            links.new(geom.outputs["Backfacing"], gate.inputs[1])
            alpha = gate.outputs[0]
        links.new(alpha, shader.inputs["Alpha"])
    from .appearance import finish

    finish(owner.scene, mat)
    layout_material_nodes(mat)
    return mat
