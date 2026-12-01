# SPDX-License-Identifier: GPL-3.0-or-later
"""Native material preparation; source IDs survive resource-pack swaps.

Design reference: MCprep materials/generate.py and prep.py (GPL-3.0).
Original implementation for MCenv's per-face, namespaced Java model pipeline.
"""
from pathlib import Path
import tempfile
import json

import bpy

from .world_models import resource_path, texture_layers, tint_kind


def load_image(owner, texture):
    if texture in owner.image_cache:
        return owner.image_cache[texture]
    raw = owner.resources.read(resource_path(texture, 'textures', '.png')) if texture else None
    if not raw:
        owner.missing_textures.add(texture)
        return None
    with tempfile.TemporaryDirectory(prefix='mcenv_') as folder:
        target = Path(folder) / (texture.split('/')[-1] + '.png')
        target.write_bytes(raw)
        image = bpy.data.images.load(str(target), check_existing=False)
        owner.images.append(image)
        image.alpha_mode = 'STRAIGHT'
        image.pack()
        image.filepath = '//MCenv_textures/' + texture.replace(':', '/') + '.png'
    image['mcenv_texture'] = texture
    owner.image_cache[texture] = image
    return image


def texture_node(owner, nodes, links, texture):
    image = load_image(owner, texture)
    if not image:
        return None
    node = nodes.new('ShaderNodeTexImage')
    node.name = 'MCenv Texture · ' + texture
    node['mcenv_texture'] = texture
    node.image, node.interpolation = image, 'Closest'
    node.extension = 'REPEAT'
    nodes.active = node
    # Minecraft .mcmeta may use rectangular frames and a nonzero first frame.
    meta = owner.resources.json(resource_path(texture, 'textures', '.png.mcmeta'))
    animation = meta.get('animation')
    if animation is not None:
        animation = animation or {}
        width, height = image.size
        fw = int(animation.get('width', width if 'height' in animation else min(width, height)))
        fh = int(animation.get('height', height if 'width' in animation else min(width, height)))
        if fw > 0 and fh > 0 and width >= fw and height >= fh:
            cols, rows = width // fw, height // fh
            frames = animation.get('frames') or [0]
            first = frames[0]
            first = int(first.get('index', 0) if isinstance(first, dict) else first) % (cols * rows)
            uv = nodes.new('ShaderNodeTexCoord')
            mapping = nodes.new('ShaderNodeVectorMath')
            mapping.operation = 'MULTIPLY_ADD'
            mapping.inputs[1].default_value = (fw / width, fh / height, 1)
            mapping.inputs[2].default_value = ((first % cols) * fw / width,
                                             1 - (first // cols + 1) * fh / height, 0)
            links.new(uv.outputs['UV'], mapping.inputs[0])
            links.new(mapping.outputs[0], node.inputs['Vector'])
    return node


def tinted_output(owner, nodes, links, output, state, tint):
    if not tint:
        return output
    color = nodes.new('ShaderNodeRGB')
    color.label = 'MCenv biome tint'
    kind = tint_kind(state, tint)
    for channel in range(3):
        driver = color.outputs[0].driver_add('default_value', channel).driver
        var = driver.variables.new()
        var.name, var.type = 'tint', 'SINGLE_PROP'
        var.targets[0].id_type, var.targets[0].id = 'SCENE', owner.scene
        var.targets[0].data_path = 'mcenv_world.tint_' + kind + '[%d]' % channel
        driver.expression = 'tint'
    mix = nodes.new('ShaderNodeMixRGB')
    mix.blend_type = 'MULTIPLY'
    mix.inputs[0].default_value = 1
    links.new(output, mix.inputs[1])
    links.new(color.outputs[0], mix.inputs[2])
    return mix.outputs[0]


def prepare_material(owner, mat, texture, state, tint):
    """Rebuild only an MCenv-owned material, without modifying UVs or geometry."""
    mat.use_nodes = True
    mat['mcenv_block'], mat['mcenv_texture'] = state[0], texture
    mat['mcenv_native'], mat['mcenv_tint'] = True, bool(tint)
    mat['mcenv_state'] = json.dumps(dict(state[1]), sort_keys=True)
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    if mat.node_tree.animation_data:
        mat.node_tree.animation_data_clear()
    nodes.clear()
    out = nodes.new('ShaderNodeOutputMaterial')
    shader = nodes.new('ShaderNodeBsdfPrincipled')
    links.new(shader.outputs['BSDF'], out.inputs['Surface'])
    shader.inputs['Roughness'].default_value = 1
    shader.inputs['Base Color'].default_value = (.7, .08, .7, 1)
    mat.diffuse_color = (.7, .08, .7, 1)
    mat.use_backface_culling = True
    mat.surface_render_method = 'DITHERED'
    if hasattr(mat, 'use_transparency_overlap'):
        mat.use_transparency_overlap = False
    color, alpha = None, None
    for source, colored in texture_layers(texture, tint):
        tex = texture_node(owner, nodes, links, source)
        if tex is None:
            continue
        layer = tinted_output(owner, nodes, links, tex.outputs['Color'], state, colored)
        if color is None:
            color, alpha = layer, tex.outputs['Alpha']
        else:
            # The opaque dirt face remains visible through the grass overlay.
            mix = nodes.new('ShaderNodeMixRGB')
            mix.label = 'Grass overlay over dirt (no coplanar surfaces)'
            links.new(tex.outputs['Alpha'], mix.inputs[0])
            links.new(color, mix.inputs[1])
            links.new(layer, mix.inputs[2])
            color = mix.outputs[0]
            # alpha-over: a + b*(1-a), not the overlay's alpha alone.
            inv = nodes.new('ShaderNodeMath'); inv.operation = 'SUBTRACT'
            inv.inputs[0].default_value = 1
            links.new(tex.outputs['Alpha'], inv.inputs[1])
            mul = nodes.new('ShaderNodeMath'); mul.operation = 'MULTIPLY_ADD'
            links.new(alpha, mul.inputs[0]); links.new(inv.outputs[0], mul.inputs[1])
            links.new(tex.outputs['Alpha'], mul.inputs[2]); alpha = mul.outputs[0]
    if color is not None:
        links.new(color, shader.inputs['Base Color'])
        # Java cutout materials are binary: avoid dark fringes and stochastic
        # self-shadow noise. Glass/water retain fractional pack alpha.
        name = state[0].split(':')[-1]
        if not any(token in name for token in ('water', 'glass', 'ice', 'slime', 'honey')):
            clip = nodes.new('ShaderNodeMath'); clip.operation = 'GREATER_THAN'
            clip.inputs[1].default_value = .5
            links.new(alpha, clip.inputs[0]); alpha = clip.outputs[0]
        links.new(alpha, shader.inputs['Alpha'])
    return mat
