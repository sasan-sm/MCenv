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
    """Defaults omitted by modern palettes; version-pinned sources in the JSON.

    Local/version-specific definitions override this offline compatibility table.
    Never guess defaults for unknown/modded blocks from variant ordering.
    """
    return json.loads(
        Path(__file__).with_name("block_defaults.json").read_text(encoding="utf-8")
    )["blocks"]


def tint_kind(state, tint):
    if not tint:
        return ""
    name = state[0].split(":")[-1]
    return (
        "water"
        if "water" in name
        else "spruce"
        if "spruce_leaves" in name
        else "birch"
        if "birch_leaves" in name
        else "dry_foliage"
        if "leaf_litter" in name
        else "foliage"
        if "leaves" in name or "vine" in name
        else "grass"
    )


def material_key(texture, state, tint):
    return (texture or state[0], tint_kind(state, tint))


LAYER_PREFIX = "@mcenv_layers:"
SURFACE_PREFIX = "@mcenv_surface:"
WATER_STATE = ("minecraft:water", (("level", "0"),))
AQUATIC_BLOCKS = frozenset(
    ("seagrass", "tall_seagrass", "kelp", "kelp_plant", "bubble_column")
)


def surface_definition(texture, tint=False):
    """Keep diffuse layers and light-emitting overlays distinct and portable."""
    if texture.startswith(SURFACE_PREFIX):
        return json.loads(texture[len(SURFACE_PREFIX) :])
    if texture.startswith(LAYER_PREFIX):
        return {"layers": json.loads(texture[len(LAYER_PREFIX) :]), "emission": []}
    return {"layers": [[texture, bool(tint)]], "emission": []}


def texture_layers(texture, tint=False):
    """Serializable source identities, retained through apply/swap and .blend saves."""
    spec = surface_definition(texture, tint)
    diffuse = [(name, bool(colored)) for name, colored in spec["layers"]]
    return tuple(
        diffuse + [(name, False) for name, strength in spec.get("emission", [])]
    )


def merge_overlays(faces):
    """Grass's coplanar dirt/overlay must be one shader, not two depth surfaces.

    Merge only matching vertex/UV/cull layouts. Other multipart geometry is
    deliberately left untouched; its UVs may not be compositable.
    """
    result = []
    for face in faces:
        points, uv, texture, cull, tint = face
        if texture.endswith("/grass_block_side_overlay"):
            for i, base in enumerate(result):
                if (base[0], base[1], base[3]) == (points, uv, cull) and not base[4]:
                    layers = [(base[2], False), (texture, bool(tint))]
                    result[i] = (
                        points,
                        uv,
                        LAYER_PREFIX + json.dumps(layers),
                        cull,
                        True,
                    )
                    break
            else:
                result.append(face)
        else:
            result.append(face)
    return result


def merge_emission_faces(faces, emitting):
    """JSON light_emission overlays must not become competing depth planes."""
    result = list(faces)
    for face, strength in emitting:
        points, uv, texture, cull, tint = face
        for i, base in enumerate(result):
            if (base[0], base[1], base[3]) == (points, uv, cull):
                spec = surface_definition(base[2], base[4])
                spec.setdefault("emission", []).append([texture, strength])
                result[i] = (
                    points,
                    uv,
                    SURFACE_PREFIX + json.dumps(spec),
                    cull,
                    base[4],
                )
                break
        else:
            spec = {
                "layers": [[texture, bool(tint)]],
                "emission": [[texture, strength]],
            }
            result.append((points, uv, SURFACE_PREFIX + json.dumps(spec), cull, tint))
    return result


def mark_reverse_planes(faces):
    """Carry explicit front/back plane culling into Cycles, not just Eevee."""
    groups = {}
    for i, face in enumerate(faces):
        key = tuple(sorted(tuple(round(v, 9) for v in point) for point in face[0]))
        groups.setdefault(key, []).append(i)
    result = list(faces)

    def normal(points):
        a, b, c = points[:3]
        u = [b[i] - a[i] for i in range(3)]
        v = [c[i] - a[i] for i in range(3)]
        return (
            u[1] * v[2] - u[2] * v[1],
            u[2] * v[0] - u[0] * v[2],
            u[0] * v[1] - u[1] * v[0],
        )

    for indices in groups.values():
        if len(indices) < 2:
            continue
        for i in indices:
            n = normal(faces[i][0])
            if not any(
                sum(a * b for a, b in zip(n, normal(faces[j][0]))) < -1e-12
                for j in indices
                if j != i
            ):
                continue
            points, uv, texture, cull, tint = faces[i]
            spec = surface_definition(texture, tint)
            spec["cull_backfaces"] = True
            result[i] = (points, uv, SURFACE_PREFIX + json.dumps(spec), cull, tint)
    return result


def block_group_key(state, faces):
    """Group all states of a block ID with the same complete texture/tint set.

    Position, chunk and orientation are deliberately not part of the key.
    A multi-material grass block stays intact rather than splitting per face.
    """
    return state[0], tuple(sorted({material_key(f[2], state, f[4]) for f in faces}))


# Outward winding in Minecraft XYZ; Blender conversion is (x, -z, y).
FACE_VERTICES = {
    "east": ((1, 0, 1), (1, 0, 0), (1, 1, 0), (1, 1, 1)),
    "west": ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)),
    "up": ((0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0)),
    "down": ((1, 0, 0), (1, 0, 1), (0, 0, 1), (0, 0, 0)),
    "south": ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
    "north": ((1, 0, 0), (0, 0, 0), (0, 1, 0), (1, 1, 0)),
}
DIRECTIONS = {
    "east": (1, 0, 0),
    "west": (-1, 0, 0),
    "up": (0, 1, 0),
    "down": (0, -1, 0),
    "south": (0, 0, 1),
    "north": (0, 0, -1),
}
OPPOSITE = {
    "east": "west",
    "west": "east",
    "up": "down",
    "down": "up",
    "north": "south",
    "south": "north",
}


def resource_path(identifier, kind, suffix=".json"):
    namespace, _, name = identifier.partition(":")
    if not name:
        namespace, name = "minecraft", namespace
    path = PurePosixPath("assets") / namespace / kind / (name + suffix)
    if ".." in path.parts or path.is_absolute() or "\\" in str(path):
        raise ValueError("Unsafe resource identifier")
    return str(path)


class Resources:
    def __init__(self, path="", fallback="", defaults=None):
        self.fallback = None
        self.path = Path(path) if path else None
        self.archive = None
        if self.path and self.path.is_file():
            self.archive = zipfile.ZipFile(self.path)
        elif self.path and not (self.path / "assets").is_dir():
            raise ValueError(
                "Resources must be a client .jar/.zip or a folder containing assets/"
            )
        try:
            if fallback and str(fallback) != str(path):
                self.fallback = Resources(fallback)
        except Exception:
            if self.archive:
                self.archive.close()
            raise
        self.defaults = dict(block_defaults())
        if defaults is not None:
            self.defaults.update(defaults)
        self.properties_cache = {}
        self.json_cache = {}
        self.model_cache = {}
        self.faces_cache = {}
        self.variant_groups_cache = {}
        self.static_faces_cache = {}
        self.opacity_cache = {}
        self.full_cell_cache = {}
        self.fluid_cache = {}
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
                raise ValueError("Resource exceeds 16 MiB safety limit: " + path)
            return self.archive.read(info)
        if self.path:
            target = self.path / path
            if target.is_file():
                if target.stat().st_size > 16 * 1024 * 1024:
                    raise ValueError("Resource exceeds safety limit: " + path)
                return target.read_bytes()
        return self.fallback.read(path) if self.fallback else None

    def texture_metadata(self, image_path):
        """PNG overrides suppress inherited animation, matching Java pack rules."""
        owns_image = (
            (image_path in self.archive.NameToInfo)
            if self.archive
            else bool(self.path and (self.path / image_path).is_file())
        )
        if not owns_image:
            return self.fallback.texture_metadata(image_path) if self.fallback else {}
        sidecar = image_path + ".mcmeta"
        if self.archive:
            info = self.archive.NameToInfo.get(sidecar)
            raw = (
                self.archive.read(info)
                if info and info.file_size <= 1024 * 1024
                else None
            )
        else:
            path = self.path / sidecar
            raw = (
                path.read_bytes()
                if path.is_file() and path.stat().st_size <= 1024 * 1024
                else None
            )
        try:
            return json.loads(raw) if raw else {}
        except (ValueError, UnicodeError):
            self.warnings.add("Invalid texture metadata: " + sidecar)
            return {}

    def json(self, path):
        if path not in self.json_cache:
            raw = self.read(path)
            self.json_cache[path] = json.loads(raw) if raw else {}
        return self.json_cache[path]

    def model(self, name, chain=()):
        if name in self.model_cache:
            return self.model_cache[name]
        if name in chain or len(chain) > 32:
            raise ValueError("Cyclic/overdeep model inheritance: " + name)
        if name in ("builtin/entity", "minecraft:builtin/entity"):
            return {"_mcenv_builtin": True}
        own = self.json(resource_path(name, "models"))
        if not own:
            return {"_mcenv_missing": True}
        inherited = (
            self.model(own["parent"], chain + (name,)) if "parent" in own else {}
        )
        result = dict(inherited)
        result.update(own)
        result["textures"] = dict(
            inherited.get("textures", {}), **own.get("textures", {})
        )
        self.model_cache[name] = result
        return result

    @staticmethod
    def matches(when, props):
        for key, value in when.items():
            if key == "OR":
                matched = any(Resources.matches(item, props) for item in value)
            elif key == "AND":
                matched = all(Resources.matches(item, props) for item in value)
            else:
                # An absent property is unknown, never the same as a false value.
                if key not in props:
                    return False
                text = str(value)
                negate = text.startswith("!")
                choices = text[1:].split("|") if negate else text.split("|")
                matched = (str(props[key]) in choices) != negate
            if not matched:
                return False
        return True

    def properties(self, state):
        if state not in self.properties_cache:
            props = dict(self.defaults.get(state[0], {}))
            props.update(state[1])  # Saved explicit values always win.
            self.properties_cache[state] = props
        return self.properties_cache[state]

    @staticmethod
    def position_seed(position):
        """Java BlockPos/Mth coordinate hash; independent of Python's hash salt."""
        x, y, z = (int(v) for v in position)

        def signed(value, bits):
            value &= (1 << bits) - 1
            return value - (1 << bits) if value & (1 << (bits - 1)) else value

        value = signed(x * 3129871, 32) ^ (z * 116129781) ^ y
        value = signed(value * value * 42317861 + value * 11, 64)
        return value >> 16

    def variant_groups(self, state):
        """Compile matching selectors and weights once per blockstate, not voxel."""
        if state not in self.variant_groups_cache:
            props = self.properties(state)
            definition = self.json(resource_path(state[0], "blockstates"))
            matched = []
            for selector, models in definition.get("variants", {}).items():
                conditions = dict(
                    part.split("=", 1) for part in selector.split(",") if "=" in part
                )
                if self.matches(conditions, props):
                    matched.append(models)
                    break
            for part in definition.get("multipart", []):
                if self.matches(part.get("when", {}), props):
                    matched.append(part["apply"])
            if definition and not matched:
                self.warnings.add(
                    "No model selector matched "
                    + state[0]
                    + "; use matching client assets and update block definitions / supply reports/blocks.json"
                )
            groups = []
            for models in matched:
                choices = tuple(models) if isinstance(models, list) else (models,)
                if not choices:
                    raise ValueError("Empty blockstate model alternatives")
                total, cumulative = 0, []
                for model in choices:
                    total += (
                        max(1, int(model.get("weight", 1))) if len(choices) > 1 else 1
                    )
                    cumulative.append(total)
                groups.append((choices, tuple(cumulative), total))
            self.variant_groups_cache[state] = tuple(groups)
        return self.variant_groups_cache[state]

    def variant_selection(self, state, position=None):
        """Finite integer cache key; never serialize models for each world cell."""
        groups = self.variant_groups(state)
        random_value = None
        indices, variants = [], []
        for choices, cumulative, total in groups:
            index = 0
            if position is not None and len(choices) > 1:
                if random_value is None:
                    seed = (self.position_seed(position) ^ 0x5DEECE66D) & (
                        (1 << 48) - 1
                    )
                    for _ in range(2):
                        seed = (seed * 0x5DEECE66D + 11) & ((1 << 48) - 1)
                    value = seed >> 16
                    random_value = abs(
                        value - (1 << 32) if value & (1 << 31) else value
                    )
                choice = random_value % total
                index = next(i for i, end in enumerate(cumulative) if choice < end)
            indices.append(index)
            variants.append(choices[index])
        return tuple(indices), variants

    def variants(self, state, position=None):
        return self.variant_selection(state, position)[1]

    @staticmethod
    def rotate(point, axis, angle, origin=(0.5, 0.5, 0.5), rescale=False):
        angle = math.radians(angle)
        a, b = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
        v = [point[i] - origin[i] for i in range(3)]
        ca, sa = math.cos(angle), math.sin(angle)
        v[a], v[b] = v[a] * ca - v[b] * sa, v[a] * sa + v[b] * ca
        if rescale and abs(ca) > 1e-6:
            v[a] /= ca
            v[b] /= ca
        return tuple(v[i] + origin[i] for i in range(3))

    def resolve_texture(self, reference, textures):
        """Legacy strings, 26.3 sprite objects and chained texture variables."""
        seen = set()
        for _ in range(32):
            if isinstance(reference, dict):
                reference = reference.get("sprite", "")
                continue
            if not isinstance(reference, str) or not reference:
                return ""
            key = reference[1:] if reference.startswith("#") else reference
            if reference.startswith("#") or key in textures:
                if key in seen:
                    self.warnings.add("Cyclic texture variable: " + key)
                    return ""
                seen.add(key)
                reference = textures.get(key, "")
                continue
            return reference if ":" in reference else "minecraft:" + reference
        self.warnings.add("Overdeep texture reference")
        return ""

    @classmethod
    def locked_uv(cls, coords, direction, variant):
        """Keep UV axes in world orientation for blockstate x/y quarter turns."""
        points = FACE_VERTICES[direction]
        u = tuple(points[1][i] - points[0][i] for i in range(3))
        v = tuple(points[3][i] - points[0][i] for i in range(3))
        normal = DIRECTIONS[direction]
        for axis in ("x", "y", "z"):
            angle = -variant.get(axis, 0)
            u = cls.rotate(u, axis, angle, (0, 0, 0))
            v = cls.rotate(v, axis, angle, (0, 0, 0))
            normal = cls.rotate(normal, axis, angle, (0, 0, 0))
        target = next(
            (d for d, n in DIRECTIONS.items() if n == tuple(round(c) for c in normal)),
            direction,
        )
        basis = FACE_VERTICES[target]
        tu = tuple(basis[1][i] - basis[0][i] for i in range(3))
        tv = tuple(basis[3][i] - basis[0][i] for i in range(3))
        dot = lambda a, b: round(sum(x * y for x, y in zip(a, b)))
        return [
            (
                dot(u, tu) * (a - 0.5) + dot(v, tu) * (b - 0.5) + 0.5,
                dot(u, tv) * (a - 0.5) + dot(v, tv) * (b - 0.5) + 0.5,
            )
            for a, b in coords
        ]

    def faces(self, state, position=None):
        if state in self.static_faces_cache:
            return self.static_faces_cache[state]
        signature, variants = self.variant_selection(state, position)
        # Cache finite model-choice indices, never absolute world coordinates.
        # Single-model blocks regain the direct state lookup used by 1.2.5.
        key = (state, signature)
        if key not in self.faces_cache:
            self.faces_cache[key] = self.build_faces(state, variants)
        result = self.faces_cache[key]
        if all(len(choices) == 1 for choices, _, _ in self.variant_groups(state)):
            self.static_faces_cache[state] = result
        return result

    def build_faces(self, state, variants):
        """Bake geometry/UVs only on a selected model-combination cache miss."""
        if state[0] == "minecraft:bubble_column":
            # Its visible surface belongs to the contained water, not a cube
            # fallback for a deliberately special-rendered block.
            return ()
        result, emitting = [], []
        fluid = state[0].split(":")[-1]
        if fluid in ("water", "lava"):
            texture = "minecraft:block/" + fluid + "_still"
            if self.read(resource_path(texture, "textures", ".png")):
                self.warnings.add(
                    "Fluid surfaces are block-aligned approximations; exact flowing slopes are not implemented"
                )
                result = [
                    (
                        points,
                        ((0, 0), (1, 0), (1, 1), (0, 1)),
                        texture,
                        direction,
                        fluid == "water",
                    )
                    for direction, points in FACE_VERTICES.items()
                ]
        variants = [] if result else variants
        models = []
        for variant in variants:
            model = self.model(variant["model"])
            models.append(model)
            textures = model.get("textures", {})
            for element in model.get("elements", []):
                lo = tuple(v / 16 for v in element.get("from", (0, 0, 0)))
                hi = tuple(v / 16 for v in element.get("to", (16, 16, 16)))
                for direction, face in element.get("faces", {}).items():
                    points = [
                        tuple(lo[i] + p[i] * (hi[i] - lo[i]) for i in range(3))
                        for p in FACE_VERTICES[direction]
                    ]
                    # Ground decals (litter, petals) at local Y=0 otherwise
                    # compete with the supporting block's top in the depth buffer.
                    if abs(hi[1] - lo[1]) < 1e-8 and abs(lo[1]) < 1e-8:
                        points = [(p[0], p[1] + 1 / 1024, p[2]) for p in points]
                    rotation = element.get("rotation")
                    if rotation:
                        points = [
                            self.rotate(
                                p,
                                rotation["axis"],
                                rotation["angle"],
                                tuple(v / 16 for v in rotation["origin"]),
                                rotation.get("rescale", False),
                            )
                            for p in points
                        ]
                    cull = face.get("cullface")
                    normal = DIRECTIONS.get(cull)
                    for axis in ("x", "y", "z"):
                        if variant.get(axis):
                            # Java blockstate rotations use the opposite handedness.
                            points = [
                                self.rotate(p, axis, -variant[axis]) for p in points
                            ]
                            if normal:
                                normal = self.rotate(
                                    normal, axis, -variant[axis], (0, 0, 0)
                                )
                    if normal:
                        cull = next(
                            (
                                key
                                for key, value in DIRECTIONS.items()
                                if value == tuple(round(v) for v in normal)
                            ),
                            None,
                        )
                    texture = self.resolve_texture(face.get("texture", ""), textures)
                    uv = face.get("uv")
                    if uv is None:
                        x0, y0, z0 = (v * 16 for v in lo)
                        x1, y1, z1 = (v * 16 for v in hi)
                        uv = {
                            "down": (x0, 16 - z1, x1, 16 - z0),
                            "up": (x0, z0, x1, z1),
                            "north": (16 - x1, 16 - y1, 16 - x0, 16 - y0),
                            "south": (x0, 16 - y1, x1, 16 - y0),
                            "west": (z0, 16 - y1, z1, 16 - y0),
                            "east": (16 - z1, 16 - y1, 16 - z0, 16 - y0),
                        }[direction]
                    u0, v0, u1, v1 = uv
                    coords = [
                        (u0 / 16, 1 - v1 / 16),
                        (u1 / 16, 1 - v1 / 16),
                        (u1 / 16, 1 - v0 / 16),
                        (u0 / 16, 1 - v0 / 16),
                    ]
                    turns = (face.get("rotation", 0) // 90) % 4
                    coords = coords[turns:] + coords[:turns]
                    if variant.get("uvlock"):
                        coords = self.locked_uv(coords, direction, variant)
                    resolved = (
                        tuple(points),
                        tuple(coords),
                        texture,
                        cull,
                        "tintindex" in face,
                    )
                    light = max(0, min(15, float(element.get("light_emission", 0))))
                    if light:
                        emitting.append((resolved, light / 15))
                    else:
                        result.append(resolved)
        result = mark_reverse_planes(
            merge_emission_faces(merge_overlays(result), emitting)
        )
        if (
            not result
            and models
            and all(
                not m.get("_mcenv_missing") and not m.get("_mcenv_builtin")
                for m in models
            )
        ):
            # Explicit empty models (e.g. invisible blocks) must stay empty.
            return ()
        if not result:
            self.missing.add(state[0])
            result = [
                (points, ((0, 0), (1, 0), (1, 1), (0, 1)), "", direction, False)
                for direction, points in FACE_VERTICES.items()
            ]
        return tuple(result)

    def fluid_kind(self, state):
        """Java keeps water as a fluid state inside aquatic/waterlogged blocks."""
        if state not in self.fluid_cache:
            name = state[0].split(":")[-1]
            vanilla = state[0].startswith("minecraft:")
            if vanilla and name in ("water", "lava"):
                value = name
            elif (vanilla and name in AQUATIC_BLOCKS) or self.properties(state).get(
                "waterlogged"
            ) == "true":
                value = "water"
            else:
                value = ""
            self.fluid_cache[state] = value
        return self.fluid_cache[state]

    def components(self, state, position=None):
        """Separate plant/block geometry from the water occupying its cell."""
        result = [(state, self.faces(state, position))]
        if self.fluid_kind(state) == "water" and state[0] != "minecraft:water":
            result.append((WATER_STATE, self.faces(WATER_STATE)))
        return result

    def surfaces(self, state, neighbor, cull_solid=True, position=None):
        """One visibility pipeline for import and preview, including fluid cells.

        `neighbor(direction)` must return air outside the selected Y/XYZ bounds.
        Fluid interfaces are removed even in independent-object mode, so plant
        cells cannot leave boxed holes or duplicated internal water walls.
        """
        nearby = {}
        for component, faces in self.components(state, position):
            liquid = component[0] in ("minecraft:water", "minecraft:lava")
            for face in faces:
                direction = face[3]
                if direction and (cull_solid or liquid):
                    if direction not in nearby:
                        nearby[direction] = neighbor(direction)
                    if self.occludes(component, nearby[direction]):
                        continue
                yield component, face

    def occludes(self, state, neighbor):
        """Same visibility rules for the final mesh and the browser."""
        if self.opaque(neighbor):
            return True
        if state[0] in ("minecraft:water", "minecraft:lava"):
            return self.fluid_kind(state) == self.fluid_kind(neighbor)
        if state[0] != neighbor[0]:
            return False
        name = state[0].split(":")[-1]
        return any(token in name for token in ("glass", "ice")) and self.properties(
            state
        ) == self.properties(neighbor)

    def full_cell(self, state):
        """Geometric occupancy, independent of opacity (e.g. packed ice).

        Use face coordinates rather than cull hints: resource packs can omit
        cullface even on a cube. Missing models remain conservative upstream.
        """
        if state not in self.full_cell_cache:
            faces = self.faces(state)
            polygons = [{tuple(round(v, 6) for v in p) for p in face[0]} for face in faces]
            cube = [set(vertices) for vertices in FACE_VERTICES.values()]
            self.full_cell_cache[state] = bool(polygons) and all(
                boundary in polygons for boundary in cube
            ) and all(polygon in cube for polygon in polygons)
        return self.full_cell_cache[state]

    def opaque(self, state):
        if state not in self.opacity_cache:
            self.opacity_cache[state] = self._opaque(state)
        return self.opacity_cache[state]

    def _opaque(self, state):
        if state[0] in (
            "minecraft:air",
            "minecraft:cave_air",
            "minecraft:void_air",
            "minecraft:structure_void",
        ):
            return False
        name = state[0].split(":")[-1]
        # Never cull against approximated or translucent models.
        if any(
            token in name
            for token in (
                "glass",
                "leaves",
                "water",
                "lava",
                "ice",
                "slime",
                "honey",
                "barrier",
            )
        ):
            return False
        # A random alternative may be smaller/empty even if the first model
        # is a cube. Never hide its neighbor using only that first model's shape.
        definition = self.json(resource_path(state[0], "blockstates"))
        alternatives = list(definition.get("variants", {}).values())
        alternatives.extend(part["apply"] for part in definition.get("multipart", []))
        for choices in alternatives:
            if not isinstance(choices, list) or len(choices) < 2:
                continue
            for variant in choices:
                elements = self.model(variant["model"]).get("elements", [])
                if (
                    not elements
                    or any(variant.get(axis, 0) % 90 for axis in ("x", "y", "z"))
                    or any(
                        tuple(e.get("from", (0, 0, 0))) != (0, 0, 0)
                        or tuple(e.get("to", (16, 16, 16))) != (16, 16, 16)
                        or e.get("rotation")
                        for e in elements
                    )
                    or {
                        d
                        for e in elements
                        for d, f in e.get("faces", {}).items()
                        if f.get("cullface") == d
                    }
                    != set(DIRECTIONS)
                ):
                    return False
        faces = self.faces(state)
        if state[0] in self.missing:
            return False
        # A complete unit cube can include coplanar overlay faces (grass).
        # Partial cubes and arbitrary rotated elements must not hide neighbors.
        return {face[3] for face in faces} == set(DIRECTIONS) and all(
            cull
            and {tuple(round(v, 6) for v in p) for p in points}
            == set(FACE_VERTICES[cull])
            for points, uv, texture, cull, tint in faces
        )


def blender_position(point, origin=(0, 0, 0)):
    return (point[0] - origin[0], -(point[2] - origin[2]), point[1] - origin[1])
