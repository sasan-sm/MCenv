# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only launcher discovery, exact client selection and future definitions."""

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).parent))
from fixtures import create_world, create_resources

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


d = load("world_data")
m = load("world_models")
r = load("registry_data")


def client(path, version="26.4-snapshot-5", name="26.4 Snapshot 5"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("version.json", json.dumps({"id": version, "name": name}))
    return path


class LauncherTests(unittest.TestCase):
    def test_prism_all_entry_points_and_hidden_game_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "PrismLauncher"
            worlds = []
            for instance, game in (("test", "minecraft"), ("test2", ".minecraft")):
                save = root / "instances" / instance / game / "saves" / "My World"
                save.mkdir(parents=True)
                create_world(save, {(0, 64, 0): "minecraft:stone"})
                worlds.append(save)
            for entry in (root, root / "instances"):
                found = d.list_worlds(entry)
                self.assertEqual({Path(item[0]) for item in found}, set(worlds))
                self.assertEqual(len({item[1] for item in found}), 2)
            for world in worlds:
                for entry in (world.parents[2], world.parents[1], world.parent, world):
                    self.assertEqual(
                        [Path(item[0]) for item in d.list_worlds(entry)], [world]
                    )
                self.assertEqual(
                    d.WorldReader(world).block(0, 64, 0)[0], "minecraft:stone"
                )

    def test_missing_and_empty_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(d.list_worlds(tmp), [])
            self.assertEqual(d.list_worlds(Path(tmp) / "missing"), [])

    def test_not_recursive_and_invalid_save_kept_with_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "mods" / "deep" / "backup"
            backup.mkdir(parents=True)
            create_world(backup, {(0, 0, 0): "minecraft:stone"})
            broken = root / "broken"
            broken.mkdir()
            (broken / "level.dat").write_bytes(b"not NBT")
            found = d.list_worlds(root)
            self.assertEqual(len(found), 1)
            self.assertEqual(Path(found[0][0]), broken)
            self.assertTrue(found[0][2])

    def test_symlink_duplicate_save_not_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            world = root / "a"
            world.mkdir()
            create_world(world, {(0, 0, 0): "minecraft:stone"})
            try:
                (root / "b").symlink_to(world, target_is_directory=True)
            except OSError:
                self.skipTest("Symlinks not available")
            self.assertEqual(len(d.list_worlds(root)), 1)

    def test_vanilla_client_identity_not_just_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = root / "versions/26.4-snapshot-5/26.4-snapshot-5.jar"
            client(expected)
            info = {"Version": {"Name": "26.4-snapshot-5"}}
            self.assertEqual(
                d.find_client_jar(root / "saves/World", info, home=root), expected
            )
            client(expected, "26.3", "26.3")
            self.assertIsNone(d.find_client_jar(root / "saves/World", info, home=root))

    def test_prism_shared_libraries_and_display_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            instance = root / "instances/test"
            world = instance / "minecraft/saves/world"
            world.mkdir(parents=True)
            (instance / "mmc-pack.json").write_text(
                json.dumps(
                    {
                        "components": [
                            {"uid": "net.minecraft", "version": "26.4-snapshot-5"}
                        ]
                    }
                )
            )
            jar = client(
                root
                / "libraries/com/mojang/minecraft/26.4-snapshot-5/minecraft-26.4-snapshot-5-client.jar"
            )
            for name in ("26.4-snapshot-5", "26.4 Snapshot 5"):
                self.assertEqual(
                    d.find_client_jar(
                        world, {"Version": {"Name": name}}, home=root / "empty"
                    ),
                    jar,
                )
            self.assertIsNone(
                d.find_client_jar(
                    world, {"Version": {"Name": "26.3"}}, home=root / "empty"
                )
            )

    def test_invalid_version_does_not_form_paths(self):
        for name in ("../bad", r"a\b", "a:b", "", ".."):
            with self.subTest(name=name), self.assertRaises(d.WorldError):
                d.find_client_jar(".", {"Version": {"Name": name}})

    def test_corrupt_jar_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jar = root / "versions/26.3/26.3.jar"
            jar.parent.mkdir(parents=True)
            jar.write_bytes(b"not zip")
            self.assertIsNone(
                d.find_client_jar(
                    root / "saves/world", {"Version": {"Name": "26.3"}}, home=root
                )
            )


class DefinitionsTests(unittest.TestCase):
    def test_java_report_uses_default_flag_not_first_state(self):
        data = {
            "future:crystal": {
                "states": [
                    {"id": 1, "properties": {"facing": "down"}},
                    {"id": 2, "properties": {"facing": "up"}, "default": True},
                ]
            }
        }
        self.assertEqual(
            r.registry_defaults(data), {"future:crystal": {"facing": "up"}}
        )

    def test_summary_and_mcenv_formats(self):
        expected = {"minecraft:new_block": {"age": "3"}, "mod:flat": {}}
        self.assertEqual(
            r.registry_defaults(
                {"new_block": [{"age": ["0", "3"]}, {"age": "3"}], "mod:flat": [{}, {}]}
            ),
            expected,
        )
        self.assertEqual(
            r.registry_defaults({"blocks": expected, "version": "future"}), expected
        )

    def test_invalid_definitions_and_safe_cache_names(self):
        for data in (
            {},
            [],
            {"bad": {"states": []}},
            {"bad": {"facing": 1}},
            {"../evil": {}},
            {"a:b": "bad"},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                r.registry_defaults(data)
        for version in ("../../bad", "x/y", "x\\y", "", "https:evil", "x..y"):
            with self.assertRaises(ValueError):
                r.registry_filename(version)
        self.assertEqual(r.registry_filename("26.4-snapshot-5"), "26.4-snapshot-5.json")

    def test_local_report_size_and_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blocks.json"
            path.write_text(
                "\ufeff" + json.dumps({"future:block": {"age": "0"}}), encoding="utf-8"
            )
            self.assertEqual(r.load_registry(path), {"future:block": {"age": "0"}})
            with path.open("wb") as stream:
                stream.truncate(r.MAX_REGISTRY + 1)
            with self.assertRaisesRegex(ValueError, "safety limit"):
                r.load_registry(path)

    def test_new_unknown_id_with_explicit_properties_needs_no_table_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = create_resources(Path(tmp) / "base.zip")
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(
                    "assets/future/blockstates/new_block.json",
                    json.dumps(
                        {
                            "variants": {
                                "axis=x": {"model": "minecraft:block/stone"},
                                "axis=z": {"model": "minecraft:block/grass_block"},
                            }
                        }
                    ),
                )
            resources = m.Resources(path)
            try:
                self.assertEqual(
                    len(resources.faces(("future:new_block", (("axis", "z"),)))), 6
                )
                self.assertNotIn("future:new_block", resources.missing)
            finally:
                resources.close()

    def test_missing_defaults_not_guessed_and_report_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = create_resources(Path(tmp) / "base.zip")
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(
                    "assets/future/blockstates/new_block.json",
                    json.dumps(
                        {
                            "variants": {
                                "axis=x": {"model": "minecraft:block/grass_block"},
                                "axis=z": {"model": "minecraft:block/stone"},
                            }
                        }
                    ),
                )
            for defaults, missing in (
                (None, True),
                ({"future:new_block": {"axis": "z"}}, False),
            ):
                resources = m.Resources(path, defaults=defaults)
                try:
                    faces = resources.faces(("future:new_block", ()))
                    self.assertEqual("future:new_block" in resources.missing, missing)
                    if missing:
                        self.assertTrue(
                            any(
                                "definitions" in warning
                                for warning in resources.warnings
                            )
                        )
                    else:
                        self.assertTrue(
                            all(face[2] == "minecraft:block/stone" for face in faces)
                        )
                finally:
                    resources.close()

    def test_saved_explicit_properties_win(self):
        resources = m.Resources(defaults={"minecraft:oak_log": {"axis": "x"}})
        self.assertEqual(
            resources.properties(("minecraft:oak_log", (("axis", "z"),)))["axis"], "z"
        )
        self.assertEqual(resources.properties(("minecraft:oak_log", ()))["axis"], "x")
        resources.close()

    def test_z_rotation_uv_lock_and_cullface(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = create_resources(Path(tmp) / "base.zip")
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr(
                    "assets/future/blockstates/new_block.json",
                    json.dumps(
                        {
                            "variants": {
                                "": {
                                    "model": "minecraft:block/stone",
                                    "z": 180,
                                    "uvlock": True,
                                }
                            }
                        }
                    ),
                )
            resources = m.Resources(path)
            try:
                faces = resources.faces(("future:new_block", ()))
                self.assertEqual(len(faces), 6)
                self.assertEqual(faces[0][3], m.OPPOSITE["east"])
                self.assertTrue(resources.opaque(("future:new_block", ())))
            finally:
                resources.close()

    def test_combined_multipart_conditions(self):
        condition = {"OR": [{"facing": "up"}, {"facing": "down"}], "powered": "false"}
        self.assertTrue(
            m.Resources.matches(condition, {"facing": "up", "powered": "false"})
        )
        self.assertFalse(
            m.Resources.matches(condition, {"facing": "up", "powered": "true"})
        )
        self.assertTrue(
            m.Resources.matches({"facing": "!north|south"}, {"facing": "up"})
        )
        self.assertFalse(m.Resources.matches({"facing": "!north"}, {}))

    @unittest.skipUnless(
        os.environ.get("MCENV_TEST_CLIENT"), "Set MCENV_TEST_CLIENT for snapshot audit"
    )
    def test_actual_26_4_new_blocks_have_models_and_textures(self):
        resources = m.Resources(os.environ["MCENV_TEST_CLIENT"])
        try:
            for name in (
                "brittle_ice",
                "ice_crystal",
                "icicle",
                "packed_ice_brick_slab",
                "packed_ice_brick_stairs",
                "packed_ice_brick_wall",
            ):
                with self.subTest(block=name):
                    block = "minecraft:" + name
                    faces = resources.faces((block, ()))
                    self.assertNotIn(block, resources.missing)
                    self.assertTrue(faces)
                    for face in faces:
                        for texture, _ in m.texture_layers(face[2], face[4]):
                            self.assertTrue(
                                resources.read(
                                    m.resource_path(texture, "textures", ".png")
                                )
                            )
        finally:
            resources.close()


if __name__ == "__main__":
    unittest.main()
