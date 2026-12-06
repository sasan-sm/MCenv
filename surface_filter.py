# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-independent, bounded-memory exterior terrain envelope.

This is a terrain simplifier, not camera/ray-based visibility or a cave flood
fill: openings must not make an entire underground tunnel visible again.
Natural terrain establishes the floor; structures/plants above it survive.
Water, aquatic plants and waterlogged cells cannot establish a land floor.
"""
from functools import lru_cache


TERRAIN = frozenset('''
stone granite diorite andesite deepslate tuff calcite bedrock
 dirt grass_block podzol mycelium coarse_dirt rooted_dirt dirt_path farmland
 mud packed_mud clay gravel sand red_sand sandstone red_sandstone
 snow snow_block powder_snow ice packed_ice blue_ice frosted_ice
 netherrack soul_sand soul_soil basalt smooth_basalt blackstone end_stone
 obsidian crying_obsidian magma_block moss_block pale_moss_block
 sculk terracotta dripstone_block'''.split())


@lru_cache(maxsize=8192)
def natural_terrain(identifier):
    namespace, _, name = identifier.partition(':')
    if namespace != 'minecraft':
        return False
    return name in TERRAIN or name.endswith(('_ore', '_terracotta'))


class SurfaceEnvelope:
    """One top terrain cell plus a one-cell horizontal skin on real cliffs.

    Observe all selected cells first, then finalize before testing membership.
    Only column heights are stored, never a second copy of the selected world.
    Missing/out-of-selection columns do not turn the rectangular selection
    boundary into the deep solid cut wall that this option is meant to remove.
    """
    def __init__(self, bounds):
        self.bounds = bounds
        self.floors = {}
        self.fallback = {}
        self.cutoffs = {}

    def observe(self, position, state, fluid=False, opaque=False):
        if fluid:
            return
        x, y, z = position
        column = (x, z)
        if natural_terrain(state[0]):
            self.floors[column] = max(y, self.floors.get(column, y))
        elif opaque:
            self.fallback[column] = max(y, self.fallback.get(column, y))

    def finalize(self):
        heights = dict(self.fallback)
        heights.update(self.floors)
        for (x, z), height in heights.items():
            self.cutoffs[x, z] = min(height, *(heights.get((x+dx, z+dz), height)
                                              for dx, dz in ((1,0),(-1,0),(0,1),(0,-1))))
        self.fallback.clear()
        self.floors.clear()

    def keeps(self, position):
        x, y, z = position
        # A column consisting only of plants/fluids has no land floor: retain
        # all of it down to the explicitly selected Min Y, never truncate water.
        return y >= self.cutoffs.get((x, z), self.bounds[1])
