# SPDX-License-Identifier: GPL-3.0-or-later
"""Small shared shader primitives; no handlers, operators or image copies.

Simple Principled policy and category data follow MCprep at bf146fc2a31f.
Modern Color Mix is numerically equivalent to its legacy MixRGB Multiply.
"""
import json
from functools import lru_cache
from pathlib import Path


def mix_sockets(node):
    if node.bl_idname == 'ShaderNodeMixRGB':
        return node.inputs[0], node.inputs[1], node.inputs[2], node.outputs[0]
    if node.bl_idname == 'ShaderNodeMix' and node.data_type == 'RGBA':
        return node.inputs[0], node.inputs[6], node.inputs[7], node.outputs[2]
    return None


def color_mix(nodes, name='Add Color', blend='MULTIPLY'):
    node = nodes.new('ShaderNodeMix')
    node.name = node.label = name
    node.data_type = 'RGBA'
    node.blend_type = blend
    node.clamp_factor = True
    node.clamp_result = False
    mix_sockets(node)[0].default_value = 1.0
    return node


@lru_cache(maxsize=1)
def rules():
    return json.loads(Path(__file__).with_name('material_rules.json').read_text())['blocks']


def category(name, kind):
    name = name.lower().replace('minecraft:', '').rsplit('/', 1)[-1]
    # Java renamed these since MCprep's original category table.
    aliases = {'packed_ice': 'ice_packed', 'water': 'water_still',
               'flowing_water': 'water_flow', 'iron_door': 'door_iron_lower'}
    name = aliases.get(name, name)
    for pattern in rules()[kind]:
        pattern = pattern.lower()
        if name == pattern:
            return True
        if '*' in pattern:
            # MCprep checklist expands a wildcard using substring checks,
            # so glass* also covers red_stained_glass and its pane variant.
            prefix, suffix = pattern.split('*', 1)
            if (prefix and prefix in name) or (suffix and suffix in name):
                return True
    return False


def principled_defaults(shader, name='', preserve=False):
    """Match MCprep Simple with reflections enabled; keep external PBR links."""
    reflective, metallic = category(name, 'reflective'), category(name, 'metallic')
    values = {'Roughness': .2 if metallic else 0.0 if reflective else .7,
              'Metallic': 1.0 if metallic else 0.0,
              'Specular IOR Level': 0.0}
    for key, value in values.items():
        socket = shader.inputs.get(key)
        if socket is not None and not socket.is_linked:
            # Existing glass/water/PBR scalar choices are intentionally retained.
            if preserve and (reflective or metallic or key == 'Metallic'):
                continue
            socket.default_value = value


def is_grayscale(image):
    """Bounded deterministic sampling, cached only on newly loaded native images.

    MCprep's 10% saturation / 15% colored-pixel thresholds, without allocating
    and rescaling a duplicate image. High-resolution packs are sampled rather
    than pixel-identical to MCprep's downsampled classifier.
    """
    if 'mcenv_grayscale' in image:
        return bool(image['mcenv_grayscale'])
    count, channels = image.size[0] * image.size[1], image.channels
    if not count or channels < 3:
        return True
    size = min(count, 1024)
    colored = 0
    pixels = image.pixels
    for i in range(size):
        k = (i * count // size) * channels
        if channels == 4 and pixels[k + 3] == 0:
            continue
        rgb = pixels[k:k + 3]
        peak = max(rgb)
        if peak and (peak - min(rgb)) / peak > .1:
            colored += 1
    result = colored < .15 * size
    image['mcenv_grayscale'] = result
    return result
