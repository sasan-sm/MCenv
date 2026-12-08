# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure Python preview tests; no Blender or real game assets needed."""

import importlib
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_resources, create_surface_resources

package = types.ModuleType("mcenv_preview_test")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
p = importlib.import_module(package.__name__ + ".preview_data")
d = importlib.import_module(package.__name__ + ".world_data")
m = importlib.import_module(package.__name__ + ".world_models")


class PreviewTests(unittest.TestCase):
    def mesh(
        self,
        reader,
        cx=0,
        cz=0,
        origin=(0, 0, 0),
        low=-64,
        high=319,
        limit=10000,
        resources=None,
    ):
        yields = list(
            p.preview_chunk(reader, cx, cz, origin, low, high, limit, resources)
        )
        self.assertTrue(any(v is None for v in yields))
        return next(v for v in yields if v is not None)

    def test_initial_position(self):
        info = {
            "SpawnX": 80,
            "SpawnY": 64,
            "SpawnZ": -40,
            "Player": {"Pos": [-0.1, 70.8, 30.5], "Dimension": "minecraft:the_nether"},
        }
        self.assertEqual(p.initial_position(info, "NETHER"), (-1, 70, 30))
        self.assertEqual(p.initial_position(info, "OVERWORLD"), (80, 64, -40))
        self.assertEqual(p.initial_position(info, "END"), (0, 64, 0))
        self.assertEqual(
            p.initial_position({"spawn": {"pos": [4, 50, -8]}}, "OVERWORLD"),
            (4, 50, -8),
        )

    def test_explicit_anchors_do_not_silently_fall_back(self):
        info = {
            "SpawnX": 10,
            "SpawnY": 64,
            "SpawnZ": 20,
            "Player": {
                "Pos": [-0.1, 75.5, 30],
                "Dimension": "minecraft:the_nether",
                "SpawnX": 100,
                "SpawnY": 65,
                "SpawnZ": -100,
                "SpawnDimension": "minecraft:overworld",
            },
        }
        self.assertEqual(p.anchor_position(info, "OVERWORLD", "SPAWN"), (10, 64, 20))
        self.assertEqual(p.anchor_position(info, "NETHER", "PLAYER"), (-1, 75, 30))
        self.assertEqual(
            p.anchor_position(info, "OVERWORLD", "RESPAWN"), (100, 65, -100)
        )
        with self.assertRaisesRegex(ValueError, "another dimension"):
            p.anchor_position(info, "OVERWORLD", "PLAYER")
        with self.assertRaisesRegex(ValueError, "Overworld"):
            p.anchor_position(info, "NETHER", "SPAWN")
        with self.assertRaisesRegex(ValueError, "No saved"):
            p.anchor_position({}, "OVERWORLD", "PLAYER")
        with self.assertRaisesRegex(ValueError, "No saved"):
            p.anchor_position({}, "OVERWORLD", "RESPAWN")
        with self.assertRaisesRegex(ValueError, "not finite"):
            p.anchor_position(
                {"Player": {"Pos": [float("nan"), 0, 0]}}, "OVERWORLD", "PLAYER"
            )

    def test_modern_spawn_and_respawn_anchors(self):
        info = {
            "spawn": {"pos": [3, 70, -7]},
            "Player": {
                "respawn": {"dimension": "minecraft:the_nether", "pos": [6, 80, 9]}
            },
        }
        self.assertEqual(p.anchor_position(info, "OVERWORLD", "SPAWN"), (3, 70, -7))
        self.assertEqual(p.anchor_position(info, "NETHER", "RESPAWN"), (6, 80, 9))

    def test_center_preserves_inclusive_selection_dimensions(self):
        bounds = (0, -20, 0, 15, 30, 15)
        new = p.centered_bounds(bounds, (-100, 70, 200))
        self.assertEqual(new, (-108, 45, 192, -93, 95, 207))
        edge = p.centered_bounds(bounds, (0, -2048, 0))
        self.assertEqual(edge[1], -2048)
        self.assertEqual(edge[4] - edge[1], 50)

    def test_selection_inclusive_reverse_negative(self):
        self.assertEqual(
            p.selection_bounds((3, -10, 7), (-8, 5, 1)), (-8, -10, 1, 3, 5, 7)
        )
        self.assertEqual(p.selection_bounds((0, 0, 0), (0, 0, 0)), (0, 0, 0, 0, 0, 0))

    def test_pick_each_face_and_large_coordinate_offset(self):
        # Hit the upper face at Minecraft (-1,64,-3), offset preview origin.
        self.assertEqual(
            p.picked_block((0.5, -0.5, 1), (0, 0, 1), (-1, 64, -3)), (-1, 64, -3)
        )
        self.assertEqual(
            p.picked_block((1, -0.5, 0.5), (1, 0, 0), (1000000, 64, -1000000)),
            (1000000, 64, -1000000),
        )
        self.assertEqual(
            p.picked_block((0.5, -1, 0.5), (0, -1, 0), (0, 0, 0)), (0, 0, 0)
        )

    def test_order_bounded_nearest_first(self):
        coords = p.chunk_order(-1, 32, 2)
        self.assertEqual(coords[0], (-1, 2))
        self.assertEqual(len(coords), 25)
        self.assertEqual(len(set(coords)), 25)

    def test_culling_and_colors(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(
                t, {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:grass_block"}
            )
            v, f, c, clipped = self.mesh(d.WorldReader(world))
            self.assertEqual(len(f), 10)
            self.assertEqual(len(v), 40)
            self.assertEqual(set(c), {0, 1})
            self.assertFalse(clipped)

    def test_cross_chunk_boundary_and_vertical_slice(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(
                t,
                {
                    (15, -1, 0): "minecraft:stone",
                    (16, -1, 0): "minecraft:stone",
                    (15, 0, 0): "minecraft:stone",
                },
            )
            reader = d.WorldReader(world)
            self.assertEqual(
                len(self.mesh(reader, cx=0)[1]) + len(self.mesh(reader, cx=1)[1]), 14
            )
            # Limit the preview vertically: cut faces must be capped.
            self.assertEqual(len(self.mesh(reader, cx=0, low=-1, high=-1)[1]), 5)

    def test_face_limit(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(
                t, {(0, 0, 0): "minecraft:stone", (2, 0, 0): "minecraft:stone"}
            )
            v, f, c, clipped = self.mesh(d.WorldReader(world), limit=7)
            self.assertEqual(len(f), 7)
            self.assertEqual(len(c), 7)
            self.assertTrue(clipped)

    def test_textured_models_uv_and_culling(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            world = create_world(
                root / "world",
                {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:stone"},
            )
            assets = m.Resources(create_resources(root / "assets.zip"))
            try:
                payloads = p.preview_chunk(
                    d.WorldReader(world), 0, 0, (0, 0, 0), -64, 319, 100, assets
                )
                verts, faces, records, clipped = next(
                    v for v in payloads if v is not None
                )
                self.assertEqual(len(faces), 10)
                self.assertEqual(len(verts), 40)
                self.assertFalse(clipped)
                self.assertTrue(
                    all(
                        texture and len(uv) == 4 and state[0] == "minecraft:stone"
                        for texture, state, tint, uv in records
                    )
                )
            finally:
                assets.close()

    def test_textured_face_budget_and_unknown_models(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            world = create_world(root / "world", {(0, 0, 0): "mod:unknown"})
            assets = m.Resources(create_resources(root / "assets.zip"))
            try:
                payload = next(
                    v
                    for v in p.preview_chunk(
                        d.WorldReader(world), 0, 0, (0, 0, 0), -64, 319, 3, assets
                    )
                    if v is not None
                )
                self.assertEqual(len(payload[1]), 3)
                self.assertTrue(payload[3])
                self.assertIn("mod:unknown", assets.missing)
            finally:
                assets.close()

    def test_26_3_preview_matches_legacy_geometry(self):
        # Same scene through every palette schema, both colored and textured.
        blocks = {
            (15, 78, 0): "minecraft:stone",
            (16, 78, 0): "minecraft:stone",
            (15, 79, 0): "minecraft:grass_block",
        }
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            assets = m.Resources(create_resources(root / "assets.zip"))
            try:
                baseline = {}
                for form in ("legacy", "strings", "modern", "mixed"):
                    world = create_world(
                        root / form, blocks, version=5009, palette_format=form
                    )
                    for textured in (False, True):
                        reader = d.WorldReader(world)
                        meshes = [
                            next(
                                v
                                for v in p.preview_chunk(
                                    reader,
                                    cx,
                                    0,
                                    (0, 78, 0),
                                    -64,
                                    319,
                                    100,
                                    assets if textured else None,
                                )
                                if v is not None
                            )
                            for cx in (0, 1)
                        ]
                        geometry = [(v, f, clipped) for v, f, colors, clipped in meshes]
                        if form == "legacy":
                            baseline[textured] = geometry
                        else:
                            self.assertEqual(geometry, baseline[textured])
                        self.assertEqual(sum(len(mesh[1]) for mesh in meshes), 14)
            finally:
                assets.close()

    def test_surface_proxy_covers_all_columns_at_budget(self):
        with tempfile.TemporaryDirectory() as t:
            blocks = {
                (x, -32 + (x + z) % 64, z): "minecraft:stone"
                for x in range(16)
                for z in range(16)
            }
            reader = d.WorldReader(create_world(t, blocks))
            for budget in (256, 1280, 40000):
                data = next(
                    v
                    for v in p.preview_surface(
                        reader, 0, 0, (0, 0, 0), -64, 319, budget
                    )
                    if v is not None
                )
                verts, faces, colors, clipped = data
                self.assertLessEqual(len(faces), budget)
                self.assertFalse(clipped)
                tops = [face for face in faces if len({verts[i][2] for i in face}) == 1]
                self.assertEqual(len(tops), 256)
                self.assertEqual(len(colors), len(faces))

    def test_fluid_internal_faces_culled_in_textured_preview(self):
        class Fluids(m.Resources):
            def faces(self, state, position=None):
                if state[0] in d.AIR_NAMES:
                    return ()
                return [
                    (
                        points,
                        ((0, 0), (1, 0), (1, 1), (0, 1)),
                        "minecraft:block/water_still",
                        direction,
                        True,
                    )
                    for direction, points in m.FACE_VERTICES.items()
                ]

        with tempfile.TemporaryDirectory() as t:
            reader = d.WorldReader(
                create_world(
                    t, {(0, 0, 0): "minecraft:water", (1, 0, 0): "minecraft:water"}
                )
            )
            data = next(
                v
                for v in p.preview_chunk(
                    reader, 0, 0, (0, 0, 0), -64, 319, 100, Fluids()
                )
                if v is not None
            )
            self.assertEqual(len(data[1]), 10)

    def test_aquatic_preview_has_continuous_water_and_separate_plant(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            blocks = {(x, 0, z): "minecraft:water" for x in range(3) for z in range(3)}
            blocks[1, 0, 1] = "minecraft:seagrass"
            r = m.Resources(create_surface_resources(root / "assets.zip"))
            try:
                verts, faces, records, clipped = self.mesh(
                    d.WorldReader(create_world(root / "world", blocks)), resources=r
                )
                water = [
                    f
                    for f, record in zip(faces, records)
                    if record[1][0] == "minecraft:water"
                ]
                plants = [
                    f
                    for f, record in zip(faces, records)
                    if record[1][0] == "minecraft:seagrass"
                ]
                self.assertEqual(
                    len(water), 30
                )  # full 3x1x3 outer shell, no center hole
                self.assertEqual(len(plants), 2)
                tops = [f for f in water if all(verts[i][2] == 1 for i in f)]
                self.assertEqual(len(tops), 9)
                self.assertFalse(clipped)
            finally:
                r.close()

    def test_aquatic_water_culling_crosses_chunk_boundaries(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            blocks = {(15, 0, 0): "minecraft:water", (16, 0, 0): "minecraft:kelp"}
            reader = d.WorldReader(create_world(root / "world", blocks))
            r = m.Resources(create_surface_resources(root / "assets.zip"))
            try:
                payloads = [self.mesh(reader, cx=cx, resources=r) for cx in (0, 1)]
                records = [record for mesh in payloads for record in mesh[2]]
                self.assertEqual(
                    sum(record[1][0] == "minecraft:water" for record in records), 10
                )
                self.assertEqual(
                    sum(record[1][0] == "minecraft:kelp" for record in records), 2
                )
            finally:
                r.close()

    def test_modern_dimension_layout(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(t, {(0, 0, 0): "minecraft:stone"})
            target = world / "dimensions/minecraft/overworld"
            target.mkdir(parents=True)
            (world / "region").rename(target / "region")
            self.assertEqual(d.WorldReader(world).block(0, 0, 0)[0], "minecraft:stone")


if __name__ == "__main__":
    unittest.main()
