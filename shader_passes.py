# SPDX-License-Identifier: GPL-3.0-or-later
"""MCprep shader models adapted to the native scene-local builder.

Reference bf146fc2a31f: texgen_specular, texgen_seus,
matgen_special_water, matgen_special_glass (Moo-Ack Productions, GPL).
Only create map branches that exist. Legacy non-Principled 2.7 graphs are not
installed; Simple, Specular, SEUS and the special water/glass paths are exposed.
"""
from .world_models import resource_path, surface_definition


def normal_branch(tree, output):
    inverse = tree.nodes.new('ShaderNodeRGBCurve')
    inverse.name = 'Normal Inverse'
    inverse.mapping.curves[1].points[0].location = (0, 1)
    inverse.mapping.curves[1].points[1].location = (1, 0)
    inverse.mapping.update()
    normal = tree.nodes.new('ShaderNodeNormalMap')
    tree.links.new(output, inverse.inputs['Color'])
    tree.links.new(inverse.outputs['Color'], normal.inputs['Color'])
    return normal.outputs['Normal']


def map_nodes(owner, mat, texture, suffixes, label):
    from .world_materials import texture_node, animated_outputs
    for suffix in suffixes:
        identifier = texture + suffix
        # Do not emit spurious missing texture warnings for optional passes.
        raw = None
        if identifier not in owner.image_cache:
            raw = owner.resources.read(resource_path(identifier, 'textures', '.png'))
            if not raw:
                owner.image_cache[identifier] = None
        if owner.image_cache.get(identifier) is None and not raw:
            continue
        tex = texture_node(owner, mat.node_tree.nodes, mat.node_tree.links, identifier, role=label, raw=raw)
        tex.name = tex.label = label + ' Texture'
        tex['MCPREP_normal' if label == 'Normal' else 'MCPREP_specular'] = True
        tex.image.colorspace_settings.name = 'Non-Color'
        # Missing pass sidecars inherit diffuse timing only when dimensions match.
        diffuse = owner.image_cache.get(texture)
        if diffuse and diffuse.size[:] == tex.image.size[:] and tex.image.get('mcenv_mcmeta', '{}').strip() == '{}':
            tex.image['mcenv_mcmeta'] = diffuse.get('mcenv_mcmeta', '{}')
        return animated_outputs(owner, mat, tex)
    return None


def special_surface(mat, shader, normal, water):
    tree, nodes, links = mat.node_tree, mat.node_tree.nodes, mat.node_tree.links
    base = shader.inputs['Base Color']
    if not base.is_linked:
        return
    color = base.links[0].from_socket
    output = next((n for n in nodes if n.type == 'OUTPUT_MATERIAL'), None)
    if output is None: return
    if water:
        # Reference order: diffuse -> brightness/contrast -> Add Color -> Glass.
        tint = color.node
        from .shaders import mix_sockets
        sockets = mix_sockets(tint)
        target = sockets[1] if sockets and sockets[1].is_linked else base
        bright = nodes.new('ShaderNodeBrightContrast')
        bright.name = 'Water Brightness Contrast'
        bright.inputs['Bright'].default_value = 12
        bright.inputs['Contrast'].default_value = 24
        links.new(target.links[0].from_socket, bright.inputs['Color'])
        links.new(bright.outputs['Color'], target)
        color = base.links[0].from_socket
        glass = nodes.new('ShaderNodeBsdfGlass')
        glass.inputs['Roughness'].default_value = .1
        glass.inputs['IOR'].default_value = 1.333
        links.new(color, glass.inputs['Color'])
        trans = nodes.new('ShaderNodeBsdfTransparent')
        mix = nodes.new('ShaderNodeMixShader'); mix.inputs[0].default_value = .8
        links.new(trans.outputs[0], mix.inputs[1]); links.new(glass.outputs[0], mix.inputs[2])
        if normal is not None: links.new(normal, glass.inputs['Normal'])
    else:
        glass = nodes.new('ShaderNodeBsdfGlass')
        glass.inputs['IOR'].default_value = 1.5
        glass.inputs['Roughness'].default_value = 0
        diffuse = nodes.new('ShaderNodeBsdfDiffuse')
        links.new(color, diffuse.inputs['Color'])
        if normal is not None: links.new(normal, diffuse.inputs['Normal'])
        mix = nodes.new('ShaderNodeMixShader')
        alpha = shader.inputs['Alpha']
        contrast = nodes.new('ShaderNodeBrightContrast')
        contrast.inputs['Contrast'].default_value = 1
        if alpha.is_linked: links.new(alpha.links[0].from_socket, contrast.inputs['Color'])
        else: contrast.inputs['Color'].default_value = (1, 1, 1, 1)
        links.new(contrast.outputs[0], mix.inputs[0])
        links.new(glass.outputs[0], mix.inputs[1]); links.new(diffuse.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], output.inputs['Surface'])
    # Shader no longer participates, so release it after all inputs were read.
    nodes.remove(shader)


def apply_native_passes(owner, mat, shader, texture, state):
    profile = owner.scene.mc_env.shader_profile
    mat['mcenv_shader_profile'] = profile
    if profile == 'SIMPLE': return
    # MCprep PBR uses Principled's default specular, unlike its Simple path.
    shader.inputs['Specular IOR Level'].default_value = .5
    spec = surface_definition(texture, bool(mat.get('mcenv_tint')))
    # Layered materials keep their diffuse composition; maps use the base layer.
    source = spec['layers'][0][0]
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    normal_map = map_nodes(owner, mat, source, ('_n', ' n', '_normal'), 'Normal')
    normal = normal_branch(mat.node_tree, normal_map[0]) if normal_map else None
    if normal is not None: links.new(normal, shader.inputs['Normal'])
    name = state[0].rsplit(':', 1)[-1]
    if profile == 'SPECIAL' and (name in {'water', 'flowing_water', 'water_still', 'water_flow'} or 'glass' in name):
        special_surface(mat, shader, normal, 'water' in name)
        return
    spec_map = map_nodes(owner, mat, source, ('_s', ' s', '_specular'), 'Specular')
    if not spec_map: return
    inverse = nodes.new('ShaderNodeInvert'); inverse.name = 'Specular Inverse'
    if profile == 'SEUS':
        separate = nodes.new('ShaderNodeSeparateColor')
        links.new(spec_map[0], separate.inputs[0])
        links.new(separate.outputs['Red'], inverse.inputs['Color'])
        links.new(separate.outputs['Green'], shader.inputs['Metallic'])
        links.new(separate.outputs['Blue'], shader.inputs['Emission Strength'])
        base = shader.inputs['Base Color']
        if base.is_linked: links.new(base.links[0].from_socket, shader.inputs['Emission Color'])
    else:
        links.new(spec_map[0], inverse.inputs['Color'])
        links.new(spec_map[0], shader.inputs['Specular IOR Level'])
    links.new(inverse.outputs['Color'], shader.inputs['Roughness'])
