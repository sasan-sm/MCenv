# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "animation_data", ROOT / "animation_data.py"
)
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
spec = importlib.util.spec_from_file_location(
    "world_models_animation", ROOT / "world_models.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class AnimationTests(unittest.TestCase):
    def test_no_animation_without_section(self):
        self.assertIsNone(a.parse_animation({}, 16, 512))
        self.assertIsNone(a.parse_animation({"texture": {}}, 16, 512))

    def test_defaults(self):
        data = a.parse_animation({"animation": {}}, 16, 64)
        self.assertEqual(data["frames"], [0, 1, 2, 3])
        self.assertEqual(data["times"], [1] * 4)
        self.assertEqual(data["cols"], 1)
        self.assertEqual(data["rows"], 4)
        text = json.dumps(data)
        self.assertEqual(a.sample(text, 0), (0, 1, 0))
        self.assertEqual(a.sample(text, 3.99), (3, 0, 0))
        self.assertEqual(a.sample(text, 4), (0, 1, 0))

    def test_custom_times_order_and_subframes(self):
        data = a.parse_animation(
            {
                "animation": {
                    "frametime": 2,
                    "frames": [3, {"index": 1, "time": 4}, 3, 0],
                    "interpolate": True,
                }
            },
            16,
            64,
        )
        text = json.dumps(data)
        self.assertEqual(a.sample(text, 0), (3, 1, 0))
        self.assertEqual(a.sample(text, 1), (3, 1, 0.5))
        self.assertEqual(a.sample(text, 2), (1, 3, 0))
        self.assertEqual(a.sample(text, 4), (1, 3, 0.5))
        self.assertEqual(a.sample(text, 9), (0, 3, 0.5))
        self.assertEqual(a.sample(text, 10), (3, 1, 0))
        self.assertEqual(a.sample(text, -20), (3, 1, 0))

    def test_rectangular_grid_and_origins(self):
        data = a.parse_animation({"animation": {"width": 8, "height": 16}}, 16, 64)
        self.assertEqual((data["cols"], data["rows"]), (2, 4))
        self.assertEqual(a.offset(0, 2, 4), (0, 0.75, 0))
        self.assertEqual(a.offset(3, 2, 4), (0.5, 0.5, 0))
        self.assertEqual(a.offset(7, 2, 4), (0.5, 0, 0))
        self.assertEqual(
            a.parse_animation({"animation": {"height": 8}}, 32, 16)["cols"], 1
        )
        self.assertEqual(
            a.parse_animation({"animation": {"width": 8}}, 32, 16)["rows"], 1
        )

    def test_invalid_definitions(self):
        for value in (
            None,
            [],
            {"frames": []},
            {"frames": [-1]},
            {"frames": [4]},
            {"frames": [True]},
            {"frames": [1.2]},
            {"frames": [{"time": 1}]},
            {"frametime": 0},
            {"frametime": "2"},
            {"width": 3},
            {"height": 0},
            {"interpolate": "true"},
            {"frames": [{"index": 1, "time": -3}]},
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    a.parse_animation({"animation": value}, 16, 64)

    def test_one_frame(self):
        text = json.dumps(a.parse_animation({"animation": {"frames": [2]}}, 16, 64))
        self.assertEqual(a.sample(text, 300), (2, 2, 0))

    def test_all_texture_names_are_data_driven(self):
        # No whitelist: new vanilla/modded resources follow identical metadata.
        for name in (
            "water_still",
            "water_flow",
            "lava_still",
            "fire_0",
            "soul_fire_1",
            "kelp",
            "kelp_plant",
            "seagrass",
            "tall_seagrass_top",
            "nether_portal",
            "sea_lantern",
            "magma",
            "prismarine",
            "custom_mod_texture",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    len(a.parse_animation({"animation": {}}, 16, 64)["frames"]), 4
                )

    def test_sidecar_cannot_leak_from_lower_pack(self):
        path = "assets/minecraft/textures/block/water_still.png"
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / "base.zip"
            pack = Path(temp) / "pack.zip"
            with zipfile.ZipFile(base, "w") as z:
                z.writestr(path, b"png")
                z.writestr(path + ".mcmeta", '{"animation": {"frametime": 3}}')
            with zipfile.ZipFile(pack, "w") as z:
                z.writestr(path, b"replacement")
            r = m.Resources(str(pack), str(base))
            self.assertEqual(r.texture_metadata(path), {})
            r.close()
            with zipfile.ZipFile(pack, "w") as z:
                z.writestr("pack.mcmeta", "{}")
            r = m.Resources(str(pack), str(base))
            self.assertEqual(r.texture_metadata(path)["animation"]["frametime"], 3)
            r.close()

    def test_invalid_sidecar_falls_back_static(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "assets/minecraft/textures/block"
            path.mkdir(parents=True)
            (path / "fire.png").write_bytes(b"png")
            (path / "fire.png.mcmeta").write_text("{bad")
            r = m.Resources(temp)
            self.assertEqual(
                r.texture_metadata("assets/minecraft/textures/block/fire.png"), {}
            )
            self.assertTrue(r.warnings)
            r.close()


if __name__ == "__main__":
    unittest.main()
