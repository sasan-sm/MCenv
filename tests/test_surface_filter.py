# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
from pathlib import Path
import random
import unittest

spec = importlib.util.spec_from_file_location(
    "surface_filter", Path(__file__).parents[1] / "surface_filter.py"
)
surface = importlib.util.module_from_spec(spec)
spec.loader.exec_module(surface)
DIRECTIONS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def state(name):
    return ("minecraft:" + name, ())


def solid_world(n=9, top=7):
    return {
        (x, y, z): "stone" for x in range(n) for z in range(n) for y in range(top + 1)
    }


class SurfaceTests(unittest.TestCase):
    def envelope(self, blocks, bounds=(0, 0, 0, 8, 9, 8)):
        result = surface.SurfaceEnvelope(bounds)
        for pos, name in blocks.items():
            result.observe(
                pos,
                state(name),
                fluid=name in {"water", "seagrass", "kelp", "lava", "waterlogged"},
                opaque=name in {"oak_log", "oak_planks", "mod_cube", "waterlogged"},
            )
        result.finalize()
        return result

    def test_flat_land_one_layer_no_deep_cut_walls(self):
        blocks = solid_world()
        e = self.envelope(blocks)
        self.assertEqual(
            {p for p in blocks if e.keeps(p)}, {p for p in blocks if p[1] == 7}
        )

    def test_snow_cover_retains_exactly_one_support_layer(self):
        for layers in range(1, 8):
            e = surface.SurfaceEnvelope((0, 0, 0, 4, 6, 4))
            for x in range(5):
                for z in range(5):
                    for y in range(4):
                        e.observe((x, y, z), state("stone"))
                    e.observe(
                        (x, 4, z),
                        ("minecraft:snow", (("layers", str(layers)),)),
                        opaque=True,
                    )
            e.finalize()
            self.assertTrue(e.keeps((2, 4, 2)), layers)
            self.assertTrue(e.keeps((2, 3, 2)), layers)
            self.assertFalse(e.keeps((2, 2, 2)), layers)
            self.assertTrue(e.exposes_face((2, 3, 2), (0, 1, 0)), layers)

    def test_snow_at_top_clip_keeps_support(self):
        e = surface.SurfaceEnvelope((0, 0, 0, 0, 2, 0))
        e.observe((0, 0, 0), state("stone"))
        e.observe((0, 1, 0), state("grass_block"))
        e.observe((0, 2, 0), state("snow"), opaque=True)
        e.finalize()
        self.assertTrue(e.keeps((0, 1, 0)))
        self.assertFalse(e.keeps((0, 0, 0)))

    def test_full_snow_is_still_solid(self):
        for name, props in (("snow", (("layers", "8"),)), ("snow_block", ())):
            e = surface.SurfaceEnvelope((0, 0, 0, 2, 4, 2))
            for x in range(3):
                for z in range(3):
                    for y in range(3):
                        e.observe((x, y, z), state("stone"))
                    e.observe((x, 3, z), ("minecraft:" + name, props))
            e.finalize()
            self.assertTrue(e.keeps((1, 3, 1)))
            self.assertFalse(e.keeps((1, 2, 1)))

    def test_side_face_next_to_thin_snow_is_not_flood_culled(self):
        e = surface.SurfaceEnvelope((0, 0, 0, 4, 5, 4))
        for x in range(5):
            for z in range(5):
                for y in range(4 if x >= 2 else 3):
                    e.observe((x, y, z), state("stone"))
                e.observe((x, 4 if x >= 2 else 3, z), state("snow"))
        e.finalize()
        self.assertTrue(e.keeps((2, 3, 2)))
        self.assertTrue(e.exposes_face((2, 3, 2), (-1, 0, 0)))
        self.assertFalse(e.exposes_face((2, 3, 2), (1, 0, 0)))

    def test_snow_on_leaves_does_not_seal_the_canopy(self):
        blocks = solid_world(top=1)
        for x in range(2, 7):
            for z in range(2, 7):
                blocks[x, 5, z] = "oak_leaves"
                blocks[x, 6, z] = "snow"
        e = self.envelope(blocks)
        self.assertTrue(e.keeps((4, 5, 4)))
        self.assertTrue(e.keeps((4, 1, 4)))
        self.assertTrue(e.exposes_face((4, 5, 4), (1, 0, 0)))

    def test_sealed_cave_and_its_water_are_removed(self):
        blocks = solid_world()
        for x in range(2, 7):
            blocks.pop((x, 3, 4))
        blocks[4, 3, 4] = "water"
        e = self.envelope(blocks)
        for p in ((4, 3, 4), (4, 2, 4), (4, 4, 4), (4, 3, 3), (4, 3, 5)):
            self.assertFalse(e.keeps(p), p)

    def test_open_cave_keeps_floor_ceiling_walls_only_one_layer(self):
        blocks = solid_world()
        for y in range(3, 8):
            blocks.pop((2, y, 4))
        for x in range(2, 7):
            blocks.pop((x, 3, 4), None)
        e = self.envelope(blocks)
        for p in ((4, 2, 4), (4, 4, 4), (4, 3, 3), (4, 3, 5), (7, 3, 4)):
            self.assertTrue(e.keeps(p), p)
        for p in ((4, 1, 4), (4, 5, 4), (4, 3, 2), (4, 3, 6)):
            self.assertFalse(e.keeps(p), p)

    def test_cut_edge_is_not_a_cave_entrance(self):
        blocks = solid_world()
        for x in range(7):
            blocks.pop((x, 3, 4))
        e = self.envelope(blocks)
        self.assertFalse(e.keeps((4, 2, 4)))
        self.assertFalse(e.keeps((0, 2, 4)))

    def test_diagonal_air_contact_does_not_open_sealed_cave(self):
        blocks = solid_world()
        for y in range(4, 8):
            blocks.pop((3, y, 4))
        blocks.pop((4, 3, 4))
        e = self.envelope(blocks)
        self.assertFalse(e.keeps((4, 2, 4)))

    def test_ocean_aquatic_cells_and_one_seabed_layer(self):
        blocks = solid_world()
        for x in range(2, 7):
            for z in range(2, 7):
                for y in range(3, 8):
                    blocks[x, y, z] = "water"
        blocks[4, 4, 4] = "seagrass"
        blocks[4, 5, 4] = "kelp"
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((4, y, 4)) for y in range(2, 8)))
        self.assertFalse(e.keeps((4, 1, 4)))

    def test_underwater_cave_connected_to_ocean(self):
        blocks = solid_world()
        for y in range(3, 8):
            blocks[2, y, 4] = "water"
        for x in range(2, 7):
            blocks[x, 3, 4] = "water"
        e = self.envelope(blocks)
        self.assertTrue(e.keeps((5, 3, 4)))
        self.assertTrue(e.keeps((5, 2, 4)))
        self.assertTrue(e.keeps((5, 4, 4)))
        self.assertFalse(e.keeps((5, 1, 4)))

    def test_water_without_selected_bed_not_truncated(self):
        e = self.envelope(
            {(0, y, 0): "water" for y in range(-8, 1)}, (0, -8, 0, 0, 0, 0)
        )
        self.assertTrue(all(e.keeps((0, y, 0)) for y in range(-8, 1)))

    def test_waterlogged_block_is_permeable(self):
        e = self.envelope(
            {(0, -2, 0): "sand", (0, 3, 0): "waterlogged"}, (0, -8, 0, 0, 8, 0)
        )
        self.assertTrue(e.keeps((0, -2, 0)))
        self.assertFalse(e.keeps((0, -3, 0)))

    def test_tree_and_floating_structure_are_preserved(self):
        blocks = solid_world(top=2)
        blocks.update({(4, y, 4): "oak_log" for y in range(3, 8)})
        blocks[4, 8, 4] = "oak_leaves"
        blocks[6, 6, 4] = "oak_planks"
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((4, y, 4)) for y in range(2, 9)))
        self.assertTrue(e.keeps((6, 6, 4)))
        self.assertFalse(e.keeps((4, 1, 4)))

    def test_cliff_vertical_skin(self):
        blocks = {
            (x, y, z): "stone"
            for x in range(9)
            for z in range(9)
            for y in range(3 if x < 3 else 8)
        }
        e = self.envelope(blocks)
        self.assertTrue(all(e.keeps((3, y, 4)) for y in range(2, 8)))
        self.assertFalse(e.keeps((3, 1, 4)))
        self.assertFalse(e.keeps((4, 6, 4)))

    def test_chunk_seam_and_negative_coordinates(self):
        blocks = {
            (x, y, z): "stone"
            for x in range(-2, 18)
            for z in range(3)
            for y in range(-6, 3)
        }
        e = self.envelope(blocks, (-2, -6, 0, 17, 5, 2))
        for x in (-1, 0, 15, 16):
            self.assertTrue(e.keeps((x, 2, 1)))
            self.assertFalse(e.keeps((x, 1, 1)))

    def test_top_clip_stays_one_block(self):
        blocks = solid_world()
        e = self.envelope(blocks, (0, 0, 0, 8, 7, 8))
        self.assertTrue(e.keeps((4, 7, 4)))
        self.assertFalse(e.keeps((4, 6, 4)))

    def test_custom_opaque_terrain(self):
        blocks = {p: "mod_cube" for p in solid_world()}
        e = self.envelope(blocks)
        self.assertTrue(e.keeps((4, 7, 4)))
        self.assertFalse(e.keeps((4, 6, 4)))

    def test_empty_plant_only_and_out_of_bounds(self):
        e = self.envelope({(4, 2, 4): "oak_leaves"})
        self.assertTrue(e.keeps((4, 2, 4)))
        self.assertFalse(e.keeps((-1, 0, 0)))

    def test_cooperative_flood_yields(self):
        e = surface.SurfaceEnvelope((0, 0, 0, 15, 15, 15))
        self.assertGreater(len(list(e.finalize_steps(budget=64))), 30)
        self.assertTrue(e.keeps((8, 0, 8)))

    def test_visible_faces_flat_land_has_no_underside_or_cut_sides(self):
        e = self.envelope(solid_world())
        self.assertTrue(e.exposes_face((4, 7, 4), (0, 1, 0)))
        self.assertFalse(e.exposes_face((4, 7, 4), (0, -1, 0)))
        self.assertFalse(e.exposes_face((0, 7, 4), (-1, 0, 0)))
        self.assertFalse(e.exposes_face((4, 0, 4), (0, -1, 0)))

    def test_visible_faces_tunnel_keeps_inward_floor_ceiling_and_walls(self):
        blocks = solid_world()
        for y in range(3, 8):
            blocks.pop((2, y, 4))
        for x in range(2, 7):
            blocks.pop((x, 3, 4), None)
        e = self.envelope(blocks)
        for pos, direction in (
            ((4, 2, 4), (0, 1, 0)),
            ((4, 4, 4), (0, -1, 0)),
            ((4, 3, 3), (0, 0, 1)),
            ((4, 3, 5), (0, 0, -1)),
        ):
            self.assertTrue(e.exposes_face(pos, direction), (pos, direction))
            self.assertFalse(e.exposes_face(pos, tuple(-v for v in direction)))

    def test_visible_cliff_and_waterbed_are_preserved(self):
        blocks = {
            (x, y, z): "stone"
            for x in range(9)
            for z in range(9)
            for y in range(3 if x < 3 else 8)
        }
        e = self.envelope(blocks)
        self.assertTrue(e.exposes_face((3, 5, 4), (-1, 0, 0)))
        self.assertFalse(e.exposes_face((3, 5, 4), (1, 0, 0)))
        water = solid_world()
        for y in range(3, 8):
            water[4, y, 4] = "water"
        e = self.envelope(water)
        self.assertTrue(e.exposes_face((4, 2, 4), (0, 1, 0)))
        self.assertFalse(e.exposes_face((4, 2, 4), (0, -1, 0)))

    def test_visible_top_clip_and_single_cell(self):
        e = self.envelope({(0, 0, 0): "stone"}, (0, 0, 0, 0, 0, 0))
        self.assertEqual(
            [d for d in DIRECTIONS if e.exposes_face((0, 0, 0), d)], [(0, 1, 0)]
        )

    def test_randomized_against_simple_reference_flood(self):
        rng = random.Random(220)
        all_cells = {(x, y, z) for x in range(6) for y in range(6) for z in range(6)}
        for _ in range(25):
            solids = {p for p in all_cells if rng.random() < 0.7}
            seen = {p for p in all_cells if p[1] == 5 and p not in solids}
            stack = list(seen)
            shell = {p for p in solids if p[1] == 5}
            while stack:
                p = stack.pop()
                for d in DIRECTIONS:
                    n = tuple(p[i] + d[i] for i in range(3))
                    if n not in all_cells:
                        continue
                    if n in solids:
                        shell.add(n)
                    elif n not in seen:
                        seen.add(n)
                        stack.append(n)
            e = self.envelope({p: "stone" for p in solids}, (0, 0, 0, 5, 5, 5))
            heights = {
                (x, z): max(
                    (y for xx, y, zz in solids if xx == x and zz == z), default=-1
                )
                for x in range(6)
                for z in range(6)
            }
            envelope = set()
            for p in all_cells:
                x, y, z = p
                h = heights[x, z]
                cutoff = (
                    min(
                        [h]
                        + [
                            heights[x + dx, z + dz]
                            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))
                            if (x + dx, z + dz) in heights
                            and heights[x + dx, z + dz] >= 0
                        ]
                    )
                    if h >= 0
                    else 0
                )
                if y >= cutoff:
                    envelope.add(p)
            self.assertEqual(
                {p for p in all_cells if e.keeps(p)}, seen | shell | envelope
            )


if __name__ == "__main__":
    unittest.main()
