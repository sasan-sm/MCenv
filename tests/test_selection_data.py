# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("selection_data", Path(__file__).parents[1] / "selection_data.py")
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


class SelectionTests(unittest.TestCase):
    def test_plane_crosses_sloping_surface_and_clips_to_box(self):
        face = [(-2, -2, 0), (2, -2, 2), (2, 2, 2), (-2, 2, 0)]
        segments = list(selection.polygon_box_segments(face, (0, -1, -1), (1, 1, 3)))
        self.assertEqual(len(segments), 4)
        for a, b in segments:
            for p in (a, b):
                self.assertAlmostEqual(p[2], 1 + p[0] / 2)
                self.assertTrue(0 <= p[0] <= 1 and -1 <= p[1] <= 1)

    def test_disjoint_polygon_has_no_floating_contour(self):
        face = [(20, 20, 0), (21, 20, 0), (21, 21, 0), (20, 21, 0)]
        self.assertEqual(list(selection.polygon_box_segments(face, (0, 0, 0), (2, 2, 2))), [])

    def test_coplanar_face_does_not_create_interior_grid(self):
        face = [(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)]
        self.assertEqual(list(selection.polygon_box_segments(face, (0, -1, -1), (2, 2, 2))), [])

    def test_surface_edge_exactly_on_plane_is_kept(self):
        face = [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
        segments = list(selection.polygon_box_segments(face, (0, -2, -2), (3, 3, 3)))
        self.assertEqual(segments, [((0.0, 0.0, 1.0), (0.0, 1.0, 1.0))])

    def test_dashes_have_gaps_and_stay_on_surface(self):
        segments = list(selection.dashed_segment((0, 0, 1), (3, 0, 1)))
        self.assertGreater(len(segments), 3)
        for a, b in segments:
            self.assertEqual(a[1:], (0, 1))
            self.assertEqual(b[1:], (0, 1))
        self.assertTrue(all(a[1][0] < b[0][0] for a, b in zip(segments, segments[1:])))
        self.assertEqual(segments, list(selection.dashed_segment((3, 0, 1), (0, 0, 1))))

    def test_waterlogged_host_and_water_are_independently_filterable(self):
        state = ("minecraft:oak_slab", (("waterlogged", "true"),))
        self.assertEqual(selection.component_ids(state), ("minecraft:oak_slab", "minecraft:water"))
        self.assertEqual(selection.filtered_state(state, {state[0]}), selection.WATER)
        self.assertEqual(selection.filtered_state(state, {state[0], "minecraft:water"}), selection.AIR)
        self.assertEqual(dict(selection.filtered_state(state, {"minecraft:water"})[1])["waterlogged"], "false")

    def test_air_is_not_a_selectable_object(self):
        self.assertEqual(selection.component_ids(selection.AIR), ())


if __name__ == "__main__":
    unittest.main()
