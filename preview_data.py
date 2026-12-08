# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only, bounded voxel/model preview. Independent of Blender.

This is original Python code, not a port/copy of Mine-imator's C++ renderer.
Without resources colors are approximate; optional local assets provide models/UVs.
"""

from math import floor, isfinite
from .world_data import AIR_NAMES
from .world_models import FACE_VERTICES, DIRECTIONS, blender_position


COLORS = (
    (0.43, 0.45, 0.48, 1),
    (0.27, 0.58, 0.14, 1),
    (0.12, 0.36, 0.09, 1),
    (0.38, 0.23, 0.12, 1),
    (0.78, 0.70, 0.43, 1),
    (0.08, 0.32, 0.72, 1),
    (0.95, 0.22, 0.025, 1),
    (0.88, 0.93, 0.97, 1),
    (0.37, 0.08, 0.07, 1),
    (0.72, 0.67, 0.42, 1),
    (0.5, 0.3, 0.65, 1),
)


def color_index(name):
    name = name.split(":")[-1]
    if "water" in name or "ice" in name:
        return 5
    if "lava" in name or "magma" in name:
        return 6
    if "snow" in name or "quartz" in name:
        return 7
    if "leaves" in name or "vine" in name:
        return 2
    if any(s in name for s in ("grass", "fern", "moss", "lily")):
        return 1
    if any(s in name for s in ("dirt", "log", "wood", "planks", "root")):
        return 3
    if any(s in name for s in ("sand", "terracotta")):
        return 4
    if any(s in name for s in ("netherrack", "nether_brick", "crimson")):
        return 8
    if "end_stone" in name:
        return 9
    if any(
        s in name
        for s in ("stone", "ore", "deepslate", "gravel", "bedrock", "andesite", "tuff")
    ):
        return 0
    return 10


DIMENSIONS = {
    0: "OVERWORLD",
    -1: "NETHER",
    1: "END",
    "minecraft:overworld": "OVERWORLD",
    "minecraft:the_nether": "NETHER",
    "minecraft:the_end": "END",
}


def anchor_position(info, dimension, anchor):
    """Explicit navigation must never silently turn a missing player into spawn."""
    player = info.get("Player") or {}
    if anchor == "PLAYER":
        if DIMENSIONS.get(player.get("Dimension", "minecraft:overworld")) != dimension:
            raise ValueError(
                "Player is in another dimension; choose that dimension first."
            )
        pos = player.get("Pos")
    elif anchor == "RESPAWN":
        respawn = player.get("respawn") or {}
        dim = respawn.get(
            "dimension", player.get("SpawnDimension", "minecraft:overworld")
        )
        if DIMENSIONS.get(dim) != dimension:
            raise ValueError(
                "Respawn is in another dimension; choose that dimension first."
            )
        pos = respawn.get("pos")
        if pos is None and all("Spawn" + axis in player for axis in "XYZ"):
            pos = [player["Spawn" + axis] for axis in "XYZ"]
    elif anchor == "SPAWN":
        if dimension != "OVERWORLD":
            raise ValueError(
                "World spawn belongs to the Overworld. Choose Overworld first."
            )
        pos = (info.get("spawn") or {}).get("pos")
        if pos is None and all("Spawn" + axis in info for axis in "XYZ"):
            pos = [info["Spawn" + axis] for axis in "XYZ"]
    else:
        raise ValueError("Unknown location anchor: " + anchor)
    if not isinstance(pos, (list, tuple)) or len(pos) != 3:
        raise ValueError(
            "No saved %s position found. Save and close Minecraft first."
            % anchor.lower()
        )
    values = tuple(float(v) for v in pos)
    if not all(isfinite(v) for v in values):
        raise ValueError("Saved anchor coordinates are not finite.")
    return tuple(floor(v) for v in values)


def centered_bounds(bounds, point):
    """Keep inclusive box dimensions while moving its center to an anchor."""
    spans = [max(1, bounds[i + 3] - bounds[i] + 1) for i in range(3)]
    low = [point[i] - spans[i] // 2 for i in range(3)]
    low[1] = max(-2048, min(low[1], 2048 - spans[1]))
    return tuple(low) + tuple(low[i] + spans[i] - 1 for i in range(3))


def initial_position(info, dimension):
    """Use the player only when it belongs to the chosen dimension."""
    player = info.get("Player", {})
    dim = player.get("Dimension", "minecraft:overworld")
    dim = {
        0: "OVERWORLD",
        -1: "NETHER",
        1: "END",
        "minecraft:overworld": "OVERWORLD",
        "minecraft:the_nether": "NETHER",
        "minecraft:the_end": "END",
    }.get(dim)
    pos = player.get("Pos")
    if dim == dimension and isinstance(pos, (list, tuple)) and len(pos) == 3:
        return tuple(floor(float(n)) for n in pos)
    if dimension != "OVERWORLD":
        return (0, 64, 0)
    spawn = info.get("spawn", {}).get("pos")
    if isinstance(spawn, (list, tuple)) and len(spawn) == 3:
        return tuple(int(n) for n in spawn)
    return tuple(
        int(info.get("Spawn" + a, d)) for a, d in [("X", 0), ("Y", 64), ("Z", 0)]
    )


def picked_block(location, normal, origin):
    """Move inside the hit voxel; convert Blender (X,-Z,Y) to Minecraft."""
    p = [location[i] - normal[i] * 0.001 for i in range(3)]
    return (floor(p[0] + origin[0]), floor(p[2] + origin[1]), floor(-p[1] + origin[2]))


def selection_bounds(a, b):
    return tuple(min(a[i], b[i]) for i in range(3)) + tuple(
        max(a[i], b[i]) for i in range(3)
    )


def chunk_order(x, z, radius):
    cx, cz = x // 16, z // 16
    return sorted(
        (
            (cx + dx, cz + dz)
            for dz in range(-radius, radius + 1)
            for dx in range(-radius, radius + 1)
        ),
        key=lambda p: (p[0] - cx) ** 2 + (p[1] - cz) ** 2,
    )


def preview_chunk(reader, cx, cz, origin, low, high, face_limit, resources=None):
    """Yield cooperatively every 256 cells, then one mesh payload.

    Interior lookup uses local arrays; adjacent chunks are read through the LRU.
    No dense world-sized array and no worker thread ever touches Blender data.
    """
    sections = reader.chunk(cx, cz)
    verts, faces, colors = [], [], []
    for sy, (states, indices) in sorted(sections.items(), reverse=True):
        if sy * 16 > high or sy * 16 + 15 < low:
            continue
        solid = [s[0] not in AIR_NAMES for s in states]
        if not any(solid):
            continue
        palette_colors = [color_index(s[0]) for s in states]
        for ly in range(min(15, high - sy * 16), max(0, low - sy * 16) - 1, -1):
            for lz in range(16):
                for lx in range(16):
                    idx = ly * 256 + lz * 16 + lx
                    state = indices[idx]
                    if not solid[state]:
                        continue
                    x, y, z = cx * 16 + lx, sy * 16 + ly, cz * 16 + lz
                    block = states[state]

                    def neighbor(direction):
                        dx, dy, dz = DIRECTIONS[direction]
                        nx, ny, nz = lx + dx, ly + dy, lz + dz
                        if y + dy < low or y + dy > high:
                            from .world_data import AIR

                            return AIR
                        if 0 <= nx < 16 and 0 <= ny < 16 and 0 <= nz < 16:
                            return states[indices[ny * 256 + nz * 16 + nx]]
                        return reader.block(x + dx, y + dy, z + dz)

                    if resources:
                        surfaces = resources.surfaces(
                            block, neighbor, position=(x, y, z)
                        )
                    else:
                        surfaces = (
                            (block, (points, None, None, direction, False))
                            for direction, points in FACE_VERTICES.items()
                            if neighbor(direction)[0] in AIR_NAMES
                        )
                    for component, (points, uv, texture, direction, tint) in surfaces:
                        if len(faces) >= face_limit:
                            yield (verts, faces, colors, True)
                            return
                        start = len(verts)
                        verts.extend(
                            blender_position((x + v[0], y + v[1], z + v[2]), origin)
                            for v in points
                        )
                        faces.append(tuple(range(start, start + 4)))
                        colors.append(
                            (texture, component, tint, uv)
                            if resources
                            else palette_colors[state]
                        )
                yield None
    yield (verts, faces, colors, False)


def preview_surface(reader, cx, cz, origin, low, high, face_limit):
    """Bounded, explicitly approximate height-field proxy for a costly chunk.

    Covers every non-air column, not the first few blocks of a truncated mesh.
    No textures/models/caves: the UI and report must disclose use of this LOD.
    At most 256 tops plus 1024 side quads, even for a full-height chunk.
    """
    heights = {}
    for sy, (states, indices) in sorted(reader.chunk(cx, cz).items(), reverse=True):
        if sy * 16 > high or sy * 16 + 15 < low:
            continue
        for ly in range(min(15, high - sy * 16), max(0, low - sy * 16) - 1, -1):
            for lz in range(16):
                for lx in range(16):
                    if (lx, lz) in heights:
                        continue
                    state = states[indices[ly * 256 + lz * 16 + lx]]
                    if state[0] not in AIR_NAMES:
                        heights[lx, lz] = (sy * 16 + ly, color_index(state[0]))
            yield None
    verts, faces, colors = [], [], []
    for (lx, lz), (y, color) in heights.items():
        x, z = cx * 16 + lx, cz * 16 + lz
        panels = [FACE_VERTICES["up"]]
        if face_limit >= 1280:
            for direction in ("east", "west", "south", "north"):
                dx, _, dz = DIRECTIONS[direction]
                bottom = heights.get((lx + dx, lz + dz), (low - 1, 0))[0] + 1
                if bottom < y + 1:
                    panels.append(
                        tuple(
                            (v[0], v[1] * (y + 1 - bottom) + bottom - y, v[2])
                            for v in FACE_VERTICES[direction]
                        )
                    )
        for points in panels:
            start = len(verts)
            verts.extend(
                blender_position((x + v[0], y + v[1], z + v[2]), origin) for v in points
            )
            faces.append(tuple(range(start, start + 4)))
            colors.append(color)
        yield None
    yield (verts, faces, colors, False)
