# SPDX-License-Identifier: GPL-3.0-or-later
"""Extend the land envelope with a shell around surface-connected voids.

Flood through air, water and non-solid decoration, never from cut side/bottom
boundaries. Thus open caves survive, sealed caves and deep cut walls do not.
The previous terrain/above-ground structure envelope is retained as well.
Byte masks and integer arrays bound auxiliary memory by selection volume.
"""

from array import array
from functools import lru_cache


TERRAIN = frozenset(
    """
stone granite diorite andesite deepslate tuff calcite bedrock
 dirt grass_block podzol mycelium coarse_dirt rooted_dirt dirt_path farmland
 mud packed_mud clay gravel sand red_sand sandstone red_sandstone
 snow snow_block powder_snow ice packed_ice blue_ice frosted_ice
 netherrack soul_sand soul_soil basalt smooth_basalt blackstone end_stone
 obsidian crying_obsidian magma_block moss_block pale_moss_block
 sculk terracotta dripstone_block""".split()
)


@lru_cache(maxsize=8192)
def natural_terrain(identifier):
    namespace, _, name = identifier.partition(":")
    if namespace != "minecraft":
        return False
    return name in TERRAIN or name.endswith(("_ore", "_terracotta"))


def thin_snow(state):
    """Java snow layers 1..7 leave open space above their support block.

    Keep full eight-layer snow solid, like snow_block. Missing/invalid layer
    metadata is conservatively treated as thin, never an occluding cube.
    """
    if state[0] != "minecraft:snow":
        return False
    try:
        return int(dict(state[1]).get("layers", "1")) < 8
    except (ValueError, TypeError):
        return True


class SurfaceEnvelope:
    """Observe selected blocks, finalize, then query retained cells.

    0 = unvisited permeable cell, 1 = solid, 2 = connected permeable cell,
    3 = solid shell. Shell cells NEVER propagate the flood into solid terrain.
    Every six-face neighbor of connected space is kept, exactly one block deep.
    Topmost solids are also kept when Max Y clips the terrain itself.
    """

    def __init__(self, bounds):
        self.bounds = bounds
        self.nx, self.ny, self.nz = (bounds[i + 3] - bounds[i] + 1 for i in range(3))
        if min(self.nx, self.ny, self.nz) <= 0:
            raise ValueError("Invalid surface bounds")
        self.plane = self.nx * self.nz
        self.cells = bytearray(self.plane * self.ny)
        self.empty_height = bounds[1] - 1
        self.floors = array("i", [self.empty_height]) * self.plane
        self.fallback = array("i", [self.empty_height]) * self.plane
        self.cutoffs = None

    def index(self, position):
        x, y, z = (position[i] - self.bounds[i] for i in range(3))
        if not (0 <= x < self.nx and 0 <= y < self.ny and 0 <= z < self.nz):
            return None
        return y * self.plane + z * self.nx + x

    def observe(self, position, state, fluid=False, opaque=False, partial=False):
        index = self.index(position)
        if index is not None:
            # A thin snow cover is NOT a full-cell barrier. Flooding through
            # its empty upper portion retains exactly the supporting shell and
            # leaves neighboring cliff/tree side faces visible. This also
            # works when snow is at the selection's Max Y boundary.
            partial = partial or thin_snow(state)
            natural = natural_terrain(state[0]) and not partial
            self.cells[index] = int(not fluid and not partial and (opaque or natural))
            if not fluid and not partial:
                column = index % self.plane
                heights = self.floors if natural else self.fallback if opaque else None
                if heights is not None:
                    heights[column] = max(heights[column], position[1])

    def finalize_steps(self, budget=8192):
        """Yield regularly so interactive import can redraw and cancel."""
        cells, plane, nx = self.cells, self.plane, self.nx
        size = len(cells)
        # Retain the previous land envelope too: trees/structures above the
        # natural floor and the foot of a real cliff must not regress in 2.2.
        heights = self.floors
        for column in range(plane):
            if heights[column] == self.empty_height:
                heights[column] = self.fallback[column]
            if (column + 1) % budget == 0:
                yield
        self.cutoffs = array("i", [self.bounds[1]]) * plane
        for column, height in enumerate(heights):
            if height != self.empty_height:
                x, z = column % nx, column // nx
                neighbors = []
                if x:
                    neighbors.append(column - 1)
                if x + 1 < nx:
                    neighbors.append(column + 1)
                if z:
                    neighbors.append(column - nx)
                if z + 1 < self.nz:
                    neighbors.append(column + nx)
                self.cutoffs[column] = min(
                    [height]
                    + [heights[n] for n in neighbors if heights[n] != self.empty_height]
                )
            if (column + 1) % budget == 0:
                yield
        self.floors = self.fallback = None
        del heights
        stack = array("I")
        top = size - plane
        for index in range(top, size):
            if cells[index] == 1:
                cells[index] = 3
            else:
                cells[index] = 2
                stack.append(index)
            if (index - top + 1) % budget == 0:
                yield
        processed = 0
        while stack:
            index = stack.pop()
            x = index % nx
            z = (index % plane) // nx
            neighbors = []
            if x:
                neighbors.append(index - 1)
            if x + 1 < nx:
                neighbors.append(index + 1)
            if z:
                neighbors.append(index - nx)
            if z + 1 < self.nz:
                neighbors.append(index + nx)
            if index >= plane:
                neighbors.append(index - plane)
            if index + plane < size:
                neighbors.append(index + plane)
            for neighbor in neighbors:
                value = cells[neighbor]
                if value == 1:
                    cells[neighbor] = 3
                elif value == 0:
                    cells[neighbor] = 2
                    stack.append(neighbor)
            processed += 1
            if processed % budget == 0:
                yield

    def finalize(self):
        for _ in self.finalize_steps():
            pass

    def exposes_face(self, position, offset):
        """Face borders surface-connected space, not discarded terrain/cut caps.

        The top cut remains visible when Max Y clips terrain. Side and bottom
        selection cuts are deliberately open. This is topology visibility, not
        camera-facing culling: tunnel ceilings and both walls remain visible.
        """
        neighbor = tuple(position[i] + offset[i] for i in range(3))
        index = self.index(neighbor)
        if index is None:
            return offset == (0, 1, 0)
        return self.cells[index] == 2

    def keeps(self, position):
        index = self.index(position)
        return index is not None and (
            self.cells[index] >= 2
            or (
                self.cutoffs is not None
                and position[1] >= self.cutoffs[index % self.plane]
            )
        )
