# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('surface_filter', Path(__file__).parents[1] / 'surface_filter.py')
surface = importlib.util.module_from_spec(spec)
spec.loader.exec_module(surface)


def state(name):
    return ('minecraft:' + name, ())


class SurfaceTests(unittest.TestCase):
    def envelope(self, blocks, bounds=(-16, -64, -16, 32, 319, 32)):
        result = surface.SurfaceEnvelope(bounds)
        for pos, name in blocks.items():
            result.observe(pos, state(name), fluid=name in {'water', 'seagrass', 'kelp', 'lava'},
                           opaque=name in {'oak_log', 'oak_planks', 'mod_cube'})
        result.finalize()
        return result

    def test_flat_land_is_one_block_and_no_deep_boundary_wall(self):
        blocks = {(x, y, z): 'stone' for x in range(4) for z in range(4) for y in range(-8, 5)}
        e = self.envelope(blocks)
        kept = [pos for pos in blocks if e.keeps(pos)]
        self.assertEqual(len(kept), 16)
        self.assertEqual({p[1] for p in kept}, {4})

    def test_cave_floor_walls_and_ceiling_below_surface_are_removed(self):
        blocks = {(0, y, 0): 'stone' for y in (-8, -7, -2, -1, 0, 1, 2)}
        e = self.envelope(blocks)
        self.assertEqual([p for p in blocks if e.keeps(p)], [(0, 2, 0)])

    def test_ocean_water_aquatic_cells_and_one_seabed_layer(self):
        blocks = {(0, y, 0): 'stone' for y in range(-20, -9)}
        blocks.update({(0, y, 0): 'water' for y in range(-9, 1)})
        blocks[0, -5, 0] = 'seagrass'
        blocks[0, -3, 0] = 'kelp'
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((0, y, 0)) for y in range(-10, 1)))
        self.assertFalse(e.keeps((0, -11, 0)))

    def test_water_without_selected_bed_is_never_truncated(self):
        e = self.envelope({(0, y, 0): 'water' for y in range(-8, 1)}, (0, -8, 0, 0, 0, 0))
        self.assertTrue(all(e.keeps((0, y, 0)) for y in range(-8, 1)))

    def test_trees_and_wooden_buildings_do_not_replace_terrain_floor(self):
        blocks = {(0, y, 0): 'stone' for y in range(-6, 0)}
        blocks[0, 0, 0] = 'grass_block'
        blocks.update({(0, y, 0): 'oak_log' for y in range(1, 7)})
        blocks[0, 7, 0] = 'oak_leaves'
        blocks[0, 8, 0] = 'oak_planks'
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((0, y, 0)) for y in range(9)))
        self.assertFalse(e.keeps((0, -1, 0)))

    def test_real_cliff_has_vertical_skin_not_floating_top_tiles(self):
        blocks = {(x, y, 0): 'stone' for x, top in [(0, 2), (1, 7), (2, 7), (3, 7)] for y in range(-8, top+1)}
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((1, y, 0)) for y in range(2, 8)))
        self.assertFalse(e.keeps((1, 1, 0)))
        self.assertFalse(e.keeps((2, 6, 0)))
        self.assertFalse(e.keeps((3, 6, 0)))

    def test_negative_coordinates_and_chunk_seam(self):
        e = self.envelope({(-1, 3, 0): 'stone', (0, 3, 0): 'stone', (15, 3, 0): 'stone', (16, 3, 0): 'stone'})
        for x in (-1, 0, 15, 16):
            self.assertTrue(e.keeps((x, 3, 0)))
            self.assertFalse(e.keeps((x, 2, 0)))

    def test_cave_water_below_land_is_removed(self):
        e = self.envelope({(0, 5, 0): 'grass_block', (0, 0, 0): 'water', (0, -1, 0): 'stone'})
        self.assertFalse(e.keeps((0, 0, 0)))

    def test_fluid_waterlogged_cell_cannot_establish_floor(self):
        e = surface.SurfaceEnvelope((0, -8, 0, 0, 8, 0))
        e.observe((0, -2, 0), state('sand'))
        e.observe((0, 3, 0), state('oak_slab'), fluid=True, opaque=True)
        e.finalize()
        self.assertTrue(e.keeps((0, -2, 0)))
        self.assertFalse(e.keeps((0, -3, 0)))

    def test_custom_opaque_terrain_falls_back_to_top_solid(self):
        e = surface.SurfaceEnvelope((0, -8, 0, 0, 8, 0))
        for y in range(-8, 4):
            e.observe((0, y, 0), ('mod:ground', ()), opaque=True)
        e.finalize()
        self.assertTrue(e.keeps((0, 3, 0)))
        self.assertFalse(e.keeps((0, 2, 0)))

    def test_empty_and_plant_only_columns(self):
        e = self.envelope({(0, 2, 0): 'oak_leaves'})
        self.assertTrue(e.keeps((0, 2, 0)))
        self.assertEqual(e.cutoffs, {})


if __name__ == '__main__':
    unittest.main()
