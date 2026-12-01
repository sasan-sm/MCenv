# SPDX-License-Identifier: GPL-3.0-or-later
"""Small Java JSON block-model resolver, independent of Blender.

Asset data belongs to the user's local client JAR / resource pack. Nothing is
redistributed. Missing or unsupported models use an explicit cube fallback.
"""
import json
import math
from pathlib import Path, PurePosixPath
import zipfile
from functools import lru_cache


@lru_cache(maxsize=1)
def block_defaults():
    """26.3 saves omit default properties, including inside properties compounds.

    Values are factual vanilla registry metadata (source pinned in the JSON).
    Never guess defaults for unknown/modded blocks from variant ordering.
    """
    return json.loads(Path(__file__).with_name('block_defaults.json').read_text(encoding='utf-8'))['blocks']


def tint_kind(state, tint):
    if not tint:
        return ''
    name = state[0].split(':')[-1]
    return ('water' if 'water' in name else 'spruce' if 'spruce_leaves' in name else
            'birch' if 'birch_leaves' in name else 'dry_foliage' if 'leaf_litter' in name else
            'foliage' if 'leaves' in name or 'vine' in name else 'grass')


def material_key(texture, state, tint):
    return (texture or state[0], tint_kind(state, tint))


LAYER_PREFIX = '@mcenv_layers:'


def texture_layers(texture, tint=False):
    """Serializable source identities, retained through apply/swap and .blend saves."""
    if texture.startswith(LAYER_PREFIX):
        return tuple((name, bool(colored)) for name, colored in
                     json.loads(texture[len(LAYER_PREFIX):]))
    return ((texture, bool(tint)),)


def merge_overlays(faces):
    """Grass's coplanar dirt/overlay must be one shader, not two depth surfaces.

    Merge only matching vertex/UV/cull layouts. Other multipart geometry is
    deliberately left untouched; its UVs may not be compositable.
    """
    result = []
    for face in faces:
        points, uv, texture, cull, tint = face
        if texture.endswith('/grass_block_side_overlay'):
            for i, base in enumerate(result):
                if (base[0], base[1], base[3]) == (points, uv, cull) and not base[4]:
                    layers = [(base[2], False), (texture, bool(tint))]
                    result[i] = (points, uv, LAYER_PREFIX + json.dumps(layers), cull, True)
                    break
            else:
                result.append(face)
        else:
            result.append(face)
    return result


def block_group_key(state, faces):
    """Group all states of a block ID with the same complete texture/tint set.

    Position, chunk and orientation are deliberately not part of the key.
    A multi-material grass block stays intact rather than splitting per face.
    """
    return state[0], tuple(sorted({material_key(f[2], state, f[4]) for f in faces}))

# Outward winding in Minecraft XYZ; Blender conversion is (x, -z, y).
FACE_VERTICES = {
    'east': ((1,0,1),(1,0,0),(1,1,0),(1,1,1)),
    'west': ((0,0,0),(0,0,1),(0,1,1),(0,1,0)),
    'up': ((0,1,1),(1,1,1),(1,1,0),(0,1,0)),
    'down': ((1,0,0),(1,0,1),(0,0,1),(0,0,0)),
    'south': ((0,0,1),(1,0,1),(1,1,1),(0,1,1)),
    'north': ((1,0,0),(0,0,0),(0,1,0),(1,1,0)),
}
DIRECTIONS = {'east':(1,0,0), 'west':(-1,0,0), 'up':(0,1,0),
              'down':(0,-1,0), 'south':(0,0,1), 'north':(0,0,-1)}
OPPOSITE = {'east':'west','west':'east','up':'down','down':'up','north':'south','south':'north'}


def resource_path(identifier, kind, suffix='.json'):
    namespace, _, name = identifier.partition(':')
    if not name:
        namespace, name = 'minecraft', namespace
    path = PurePosixPath('assets') / namespace / kind / (name + suffix)
    if '..' in path.parts or path.is_absolute() or '\\' in str(path):
        raise ValueError('Unsafe resource identifier')
    return str(path)


class Resources:
    def __init__(self, path='', fallback=''):
        self.fallback = None
        self.path = Path(path) if path else None
        self.archive = None
        if self.path and self.path.is_file():
            self.archive = zipfile.ZipFile(self.path)
        elif self.path and not (self.path / 'assets').is_dir():
            raise ValueError('Resources must be a client .jar/.zip or a folder containing assets/')
        try:
            if fallback and str(fallback) != str(path):
                self.fallback = Resources(fallback)
        except Exception:
            if self.archive:
                self.archive.close()
            raise
        self.json_cache = {}
        self.model_cache = {}
        self.faces_cache = {}
        self.opacity_cache = {}
        self.missing = set()
        self.warnings = set()

    def close(self):
        if self.fallback:
            self.fallback.close()
        if self.archive:
            self.archive.close()

    def read(self, path):
        if self.archive:
            try:
                info = self.archive.getinfo(path)
            except KeyError:
                return self.fallback.read(path) if self.fallback else None
            if info.file_size > 16 * 1024 * 1024:
                raise ValueError('Resource exceeds 16 MiB safety limit: ' + path)
            return self.archive.read(info)
        if self.path:
            target = self.path / path
            if target.is_file():
                if target.stat().st_size > 16 * 1024 * 1024:
                    raise ValueError('Resource exceeds safety limit: ' + path)
                return target.read_bytes()
        return self.fallback.read(path) if self.fallback else None

    def json(self, path):
        if path not in self.json_cache:
            raw = self.read(path)
            self.json_cache[path] = json.loads(raw) if raw else {}
        return self.json_cache[path]

    def model(self, name, chain=()):
        if name in self.model_cache:
            return self.model_cache[name]
        if name in chain or len(chain) > 32:
            raise ValueError('Cyclic/overdeep model inheritance: ' + name)
        if name in ('builtin/entity', 'minecraft:builtin/entity'):
            return {'_mcenv_builtin': True}
        own = self.json(resource_path(name, 'models'))
        if not own:
            return {'_mcenv_missing': True}
        inherited = self.model(own['parent'], chain + (name,)) if 'parent' in own else {}
        result = dict(inherited)
        result.update(own)
        result['textures'] = dict(inherited.get('textures', {}), **own.get('textures', {}))
        self.model_cache[name] = result
        return result

    @staticmethod
    def matches(when, props):
        if 'OR' in when:
            return any(Resources.matches(item, props) for item in when['OR'])
        if 'AND' in when:
            return all(Resources.matches(item, props) for item in when['AND'])
        return all(str(props.get(key, '')) in str(value).split('|') for key, value in when.items())

    def properties(self, state):
        props = dict(block_defaults().get(state[0], {}))
        props.update(state[1])
        return props

    def variants(self, state):
        name, values = state
        props = self.properties(state)
        definition = self.json(resource_path(name, 'blockstates'))
        result = []
        for selector, models in definition.get('variants', {}).items():
            conditions = dict(part.split('=', 1) for part in selector.split(',') if '=' in part)
            if self.matches(conditions, props):
                result.append(models[0] if isinstance(models, list) else models)
                break
        for part in definition.get('multipart', []):
            if self.matches(part.get('when', {}), props):
                models = part['apply']
                result.append(models[0] if isinstance(models, list) else models)
        return result

    @staticmethod
    def rotate(point, axis, angle, origin=(.5,.5,.5), rescale=False):
        angle = math.radians(angle)
        a, b = {'x':(1,2), 'y':(2,0), 'z':(0,1)}[axis]
        v = [point[i] - origin[i] for i in range(3)]
        ca, sa = math.cos(angle), math.sin(angle)
        v[a], v[b] = v[a]*ca - v[b]*sa, v[a]*sa + v[b]*ca
        if rescale and abs(ca) > 1e-6:
            v[a] /= ca
            v[b] /= ca
        return tuple(v[i] + origin[i] for i in range(3))

    def resolve_texture(self, reference, textures):
        """Legacy strings, 26.3 sprite objects and chained texture variables."""
        seen = set()
        for _ in range(32):
            if isinstance(reference, dict):
                reference = reference.get('sprite', '')
                continue
            if not isinstance(reference, str) or not reference:
                return ''
            key = reference[1:] if reference.startswith('#') else reference
            if reference.startswith('#') or key in textures:
                if key in seen:
                    self.warnings.add('Cyclic texture variable: ' + key)
                    return ''
                seen.add(key)
                reference = textures.get(key, '')
                continue
            return reference if ':' in reference else 'minecraft:' + reference
        self.warnings.add('Overdeep texture reference')
        return ''

    def faces(self, state):
        if state in self.faces_cache:
            return self.faces_cache[state]
        result = []
        fluid = state[0].split(':')[-1]
        if fluid in ('water', 'lava'):
            texture = 'minecraft:block/' + fluid + '_still'
            if self.read(resource_path(texture, 'textures', '.png')):
                self.warnings.add('Fluid geometry is approximated by full cubes; no flowing slopes or waterlogging')
                result = [(points, ((0,0),(1,0),(1,1),(0,1)), texture, direction, fluid == 'water')
                          for direction, points in FACE_VERTICES.items()]
        variants = [] if result else self.variants(state)
        models = []
        for variant in variants:
            model = self.model(variant['model'])
            models.append(model)
            if variant.get('uvlock'):
                self.warnings.add('UV lock is approximated on rotated models')
            textures = model.get('textures', {})
            for element in model.get('elements', []):
                lo = tuple(v / 16 for v in element.get('from', (0,0,0)))
                hi = tuple(v / 16 for v in element.get('to', (16,16,16)))
                for direction, face in element.get('faces', {}).items():
                    points = [tuple(lo[i] + p[i] * (hi[i]-lo[i]) for i in range(3)) for p in FACE_VERTICES[direction]]
                    # Ground decals (litter, petals) at local Y=0 otherwise
                    # compete with the supporting block's top in the depth buffer.
                    if abs(hi[1] - lo[1]) < 1e-8 and abs(lo[1]) < 1e-8:
                        points = [(p[0], p[1] + 1/1024, p[2]) for p in points]
                    rotation = element.get('rotation')
                    if rotation:
                        points = [self.rotate(p, rotation['axis'], rotation['angle'], tuple(v/16 for v in rotation['origin']), rotation.get('rescale', False)) for p in points]
                    cull = face.get('cullface')
                    normal = DIRECTIONS.get(cull)
                    for axis in ('x', 'y'):
                        if variant.get(axis):
                            # Java blockstate rotations use the opposite handedness.
                            points = [self.rotate(p, axis, -variant[axis]) for p in points]
                            if normal:
                                normal = self.rotate(normal, axis, -variant[axis], (0,0,0))
                    if normal:
                        cull = next((key for key, value in DIRECTIONS.items() if value == tuple(round(v) for v in normal)), None)
                    texture = self.resolve_texture(face.get('texture', ''), textures)
                    uv = face.get('uv')
                    if uv is None:
                        x0,y0,z0 = (v*16 for v in lo)
                        x1,y1,z1 = (v*16 for v in hi)
                        uv = {'down':(x0,16-z1,x1,16-z0), 'up':(x0,z0,x1,z1),
                              'north':(16-x1,16-y1,16-x0,16-y0), 'south':(x0,16-y1,x1,16-y0),
                              'west':(z0,16-y1,z1,16-y0), 'east':(16-z1,16-y1,16-z0,16-y0)}[direction]
                    u0,v0,u1,v1 = uv
                    coords = [(u0/16,1-v1/16),(u1/16,1-v1/16),(u1/16,1-v0/16),(u0/16,1-v0/16)]
                    turns = (face.get('rotation', 0) // 90) % 4
                    coords = coords[turns:] + coords[:turns]
                    result.append((tuple(points), tuple(coords), texture, cull, 'tintindex' in face))
        if not result and models and all(not m.get('_mcenv_missing') and not m.get('_mcenv_builtin') for m in models):
            # Explicit empty models (e.g. invisible blocks) must stay empty.
            self.faces_cache[state] = ()
            return ()
        if not result:
            self.missing.add(state[0])
            result = [(points, ((0,0),(1,0),(1,1),(0,1)), '', direction, False)
                      for direction, points in FACE_VERTICES.items()]
        self.faces_cache[state] = tuple(merge_overlays(result))
        return self.faces_cache[state]

    def occludes(self, state, neighbor):
        """Same visibility rules for the final mesh and the browser."""
        if self.opaque(neighbor):
            return True
        if state[0] != neighbor[0]:
            return False
        name = state[0].split(':')[-1]
        if name in ('water', 'lava'):
            return True  # Fluids currently use full-cube geometry.
        return (any(token in name for token in ('glass', 'ice')) and
                self.properties(state) == self.properties(neighbor))

    def opaque(self, state):
        if state not in self.opacity_cache:
            self.opacity_cache[state] = self._opaque(state)
        return self.opacity_cache[state]

    def _opaque(self, state):
        if state[0] in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air', 'minecraft:structure_void'):
            return False
        name = state[0].split(':')[-1]
        # Never cull against approximated or translucent models.
        if any(token in name for token in ('glass','leaves','water','lava','ice','slime','honey','barrier')):
            return False
        faces = self.faces(state)
        if state[0] in self.missing:
            return False
        # A complete unit cube can include coplanar overlay faces (grass).
        # Partial cubes and arbitrary rotated elements must not hide neighbors.
        return ({face[3] for face in faces} == set(DIRECTIONS) and
                all(cull and {tuple(round(v, 6) for v in p) for p in points} == set(FACE_VERTICES[cull])
                    for points, uv, texture, cull, tint in faces))


def blender_position(point, origin=(0,0,0)):
    return (point[0]-origin[0], -(point[2]-origin[2]), point[1]-origin[1])
