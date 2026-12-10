# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure selection geometry and block filtering; no Blender dependencies."""
from math import ceil, floor, sqrt

BOUND_KEYS = ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z")
AIR = ("minecraft:air", ())
WATER = ("minecraft:water", (("level", "0"),))
WATER_PLANTS = frozenset("minecraft:" + name for name in
                         "seagrass tall_seagrass kelp kelp_plant bubble_column".split())


def has_water(state):
    return (dict(state[1]).get("waterlogged") == "true"
            or state[0] in WATER_PLANTS)


def component_ids(state):
    if state[0] in {"minecraft:air", "minecraft:cave_air", "minecraft:void_air"}:
        return ()
    return (state[0], "minecraft:water") if has_water(state) else (state[0],)


def filtered_state(state, excluded):
    """Excluded geometry must also stop occluding retained neighbors."""
    if not excluded:
        return state
    if state[0] in excluded:
        return WATER if has_water(state) and "minecraft:water" not in excluded else AIR
    if "minecraft:water" in excluded and has_water(state):
        # Aquatic plants intrinsically contain water; their water component is
        # filtered separately. Waterlogged blocks can use their dry variant.
        props = dict(state[1])
        if props.get("waterlogged") == "true":
            props["waterlogged"] = "false"
            return (state[0], tuple(sorted(props.items())))
    return state


def clip_segment(a, b, low, high, epsilon=1e-7):
    start, end = 0.0, 1.0
    delta = tuple(b[i] - a[i] for i in range(3))
    for axis in range(3):
        if abs(delta[axis]) < epsilon:
            if a[axis] < low[axis] - epsilon or a[axis] > high[axis] + epsilon:
                return None
        else:
            t0 = (low[axis] - a[axis]) / delta[axis]
            t1 = (high[axis] - a[axis]) / delta[axis]
            start, end = max(start, min(t0, t1)), min(end, max(t0, t1))
            if end - start < epsilon:
                return None
    return tuple(a[i] + start * delta[i] for i in range(3)), tuple(a[i] + end * delta[i] for i in range(3))


def polygon_box_segments(points, low, high, epsilon=1e-6):
    """Intersect a convex model face with the six finite selection planes.

    Coplanar faces are ignored: neighboring non-coplanar faces supply their
    outlines, avoiding grids/triangulation diagonals across the selected land.
    """
    for axis in range(3):
        for plane in (low[axis], high[axis]):
            distances = [p[axis] - plane for p in points]
            if min(distances) > epsilon or max(distances) < -epsilon:
                continue
            if all(abs(d) < epsilon for d in distances):
                continue
            hits = []
            for i, a in enumerate(points):
                b = points[(i + 1) % len(points)]
                da, db = distances[i], distances[(i + 1) % len(points)]
                if abs(da) < epsilon:
                    hits.append(tuple(a))
                if da * db < -epsilon * epsilon:
                    t = da / (da - db)
                    hits.append(tuple(a[j] + t * (b[j] - a[j]) for j in range(3)))
            unique = list(dict.fromkeys(tuple(round(v, 6) for v in p) for p in hits))
            if len(unique) < 2:
                continue
            # Vertices on a plane can produce more than two hits.
            a, b = max(((a, b) for i, a in enumerate(unique) for b in unique[i + 1:]),
                       key=lambda pair: sum((pair[0][j] - pair[1][j]) ** 2 for j in range(3)))
            segment = clip_segment(a, b, low, high)
            if segment:
                yield segment


def dashed_segment(a, b, period=0.65, duty=0.58):
    """World-space dashes, phase anchored to position rather than polygon ends."""
    delta = tuple(b[i] - a[i] for i in range(3))
    length = sqrt(sum(v * v for v in delta))
    if length < 1e-6:
        return
    direction = tuple(v / length for v in delta)
    axis = max(range(3), key=lambda i: abs(direction[i]))
    if direction[axis] < 0:
        a, b = b, a
        direction = tuple(-v for v in direction)
    phase = sum(a[i] * direction[i] for i in range(3))
    for k in range(floor(phase / period), ceil((phase + length) / period)):
        lo, hi = max(0.0, k * period - phase), min(length, (k + duty) * period - phase)
        if hi > lo:
            yield (tuple(a[i] + lo * direction[i] for i in range(3)),
                   tuple(a[i] + hi * direction[i] for i in range(3)))
