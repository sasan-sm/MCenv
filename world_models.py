# SPDX-License-Identifier: GPL-3.0-or-later
"""Small Java JSON block-model resolver, independent of Blender.

Asset data belongs to the user's local client JAR / resource pack. Nothing is
redistributed. Missing or unsupported models use an explicit cube fallback.
"""
import json
import math
from pathlib import Path, PurePosixPath
import zipfile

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
    def __init__(self, path=''):
        self.path = Path(path) if path else None
        self.archive = None
        if self.path and self.path.is_file():
            self.archive = zipfile.ZipFile(self.path)
        elif self.path and not (self.path / 'assets').is_dir():
            raise ValueError('Resources must be a client .jar/.zip or a folder containing assets/')
        self.json_cache = {}
        self.model_cache = {}
        self.faces_cache = {}
        self.opacity_cache = {}
        self.missing = set()
        self.warnings = set()

    def close(self):
        if self.archive:
            self.archive.close()

    def read(self, path):
        if self.archive:
            try:
                info = self.archive.getinfo(path)
            except KeyError:
                return None
            if info.file_size > 16 * 1024 * 1024:
                raise ValueError('Resource exceeds 16 MiB safety limit: ' + path)
            return self.archive.read(info)
        if self.path:
            target = self.path / path
            if target.is_file():
                if target.stat().st_size > 16 * 1024 * 1024:
                    raise ValueError('Resource exceeds safety limit: ' + path)
                return target.read_bytes()
        return None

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
        own = self.json(resource_path(name, 'models'))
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

    def variants(self, state):
        name, values = state
        props = dict(values)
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
        for variant in variants:
            model = self.model(variant['model'])
            if variant.get('uvlock'):
                self.warnings.add('UV lock is approximated on rotated models')
            textures = model.get('textures', {})
            for element in model.get('elements', []):
                lo = tuple(v / 16 for v in element.get('from', (0,0,0)))
                hi = tuple(v / 16 for v in element.get('to', (16,16,16)))
                for direction, face in element.get('faces', {}).items():
                    points = [tuple(lo[i] + p[i] * (hi[i]-lo[i]) for i in range(3)) for p in FACE_VERTICES[direction]]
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
                    texture = face.get('texture', '')
                    for _ in range(32):
                        if not texture.startswith('#'):
                            break
                        texture = textures.get(texture[1:], '')
                    if texture.startswith('#'):
                        texture = ''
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
        if not result:
            self.missing.add(state[0])
            result = [(points, ((0,0),(1,0),(1,1),(0,1)), '', direction, False)
                      for direction, points in FACE_VERTICES.items()]
        self.faces_cache[state] = tuple(result)
        return self.faces_cache[state]

    def opaque(self, state):
        if state not in self.opacity_cache:
            self.opacity_cache[state] = self._opaque(state)
        return self.opacity_cache[state]

    def _opaque(self, state):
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
