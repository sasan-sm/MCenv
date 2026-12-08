# SPDX-License-Identifier: GPL-3.0-or-later
import importlib.util
import json
import os
import zipfile
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).parent))
from fixtures import (
    create_world,
    create_resources,
    create_surface_resources,
    pack_indices,
    nbt,
)

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


d = load("world_data")
m = load("world_models")


def reference_variant(models, position):
    if not isinstance(models, list):
        return models
    if not models:
        raise ValueError("Empty blockstate model alternatives")
    if position is None or len(models) == 1:
        return models[0]
    weights = [max(1, int(model.get("weight", 1))) for model in models]
    # Legacy Java RandomSource nextLong() low signed int, used by weighted
    # baked models. Re-seed per block so loading order/chunking never matters.
    seed = (m.Resources.position_seed(position) ^ 0x5DEECE66D) & ((1 << 48) - 1)
    for _ in range(2):
        seed = (seed * 0x5DEECE66D + 11) & ((1 << 48) - 1)
    value = seed >> 16
    value = value - (1 << 32) if value & (1 << 31) else value
    choice = abs(value) % sum(weights)
    for model, weight in zip(models, weights):
        if choice < weight:
            return model
        choice -= weight
    return models[-1]


class DataTests(unittest.TestCase):
    def test_all_nbt_types(self):
        root = {
            "byte": (1, -4),
            "short": (2, -300),
            "int": (3, 1234),
            "long": (4, -123456789),
            "float": (5, 0.5),
            "double": (6, 0.25),
            "bytes": (7, b"abc"),
            "name": (8, "دنیای آزمایش"),
            "ints": (11, [-3, 4]),
            "longs": (12, [-5, 6]),
            "list": (9, (8, ["one", "two"])),
            "compound": (10, {"ok": (1, 1)}),
        }
        actual = d.NBT(nbt(root)).root()
        self.assertEqual(actual["name"], "دنیای آزمایش")
        self.assertEqual(actual["longs"], [-5, 6])
        self.assertEqual(actual["compound"], {"ok": 1})
        self.assertEqual(actual["list"], ["one", "two"])
        self.assertEqual(actual["float"], 0.5)

    def test_invalid_nbt(self):
        for data in (b"", b"\x0a\x00\x00\x03", b"\x01\x00\x00"):
            with self.assertRaises(d.WorldError):
                d.NBT(data).root()

    def test_palette_packed_signed_and_boundary(self):
        for size in (2, 16, 17, 33, 129, 257):
            expected = [i % size for i in range(4096)]
            for padded in (False, True):
                values = pack_indices(expected, size, padded)
                self.assertEqual(
                    d.unpack_indices(values, size, padded=padded), expected
                )
        self.assertEqual(d.unpack_indices([], 1), [0] * 4096)

    def test_bad_palette(self):
        with self.assertRaises(d.WorldError):
            d.unpack_indices([], 3)
        with self.assertRaises(d.WorldError):
            d.unpack_indices([15] * 256, 2)
        with self.assertRaises(d.WorldError):
            d.unpack_indices([], 0)

    def test_java_schemas_compression_and_negative_coords(self):
        blocks = {
            (-1, -1, -1): "minecraft:stone",
            (0, 0, 0): "minecraft:stone",
            (16, 17, 32): "minecraft:grass_block",
        }
        for version in (1519, 2230, 2586, 2730, 2865, 3465, 3955):
            for kind in (1, 2, 3):
                with tempfile.TemporaryDirectory() as temp:
                    folder = create_world(temp, blocks, version, kind)
                    world = d.WorldReader(folder)
                    for pos, name in blocks.items():
                        self.assertEqual(world.block(*pos)[0], name)
                    self.assertEqual(world.block(1, 0, 0), d.AIR)
                    self.assertEqual(world.block(500, 0, 500), d.AIR)
                    self.assertEqual(len(d.list_worlds(Path(temp).parent)) >= 1, True)

    def test_26_3_palette_entries(self):
        cases = [
            ("stone", ("minecraft:stone", ())),
            ("minecraft:cave_air", ("minecraft:cave_air", ())),
            (
                {"Name": "minecraft:oak_log", "Properties": {"axis": "x"}},
                ("minecraft:oak_log", (("axis", "x"),)),
            ),
            (
                {"id": "oak_log", "properties": {"axis": "z", "waterlogged": "false"}},
                ("minecraft:oak_log", (("axis", "z"), ("waterlogged", "false"))),
            ),
            ({"": "air"}, d.AIR),
        ]
        for raw, expected in cases:
            with self.subTest(entry=raw):
                self.assertEqual(d.state_key(raw), expected)

    def test_26_3_palette_region_roundtrip(self):
        blocks = {(-1, -1, -1): "minecraft:stone", (0, 78, 0): "minecraft:oak_log"}
        for form in ("strings", "modern", "mixed"):
            for compression in (1, 2, 3):
                with (
                    self.subTest(form=form, compression=compression),
                    tempfile.TemporaryDirectory() as temp,
                ):
                    world = d.WorldReader(
                        create_world(
                            temp,
                            blocks,
                            version=5009,
                            compression=compression,
                            palette_format=form,
                        )
                    )
                    for pos, name in blocks.items():
                        expected = (
                            (("axis", "y"),)
                            if form == "mixed" and name.endswith("_log")
                            else ()
                        )
                        self.assertEqual(world.block(*pos), (name, expected))
                    self.assertEqual(world.block(1, 78, 0), d.AIR)
                    self.assertEqual(
                        len(list(world.blocks(0, 0, (0, 78, 0, 1, 78, 1)))), 1
                    )

    def test_invalid_palette_entry_has_actionable_error(self):
        for raw in (
            None,
            12,
            [],
            {},
            {"id": ""},
            {"id": 42},
            {"Name": "stone", "Properties": "bad"},
            {"id": "stone", "properties": {"axis": []}},
        ):
            with self.subTest(entry=raw), self.assertRaises(d.WorldError):
                d.state_key(raw)

    def test_external_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            world = d.WorldReader(
                create_world(temp, {(-33, 0, 31): "minecraft:stone"}, external=True)
            )
            self.assertEqual(world.block(-33, 0, 31)[0], "minecraft:stone")

    def test_bounds_and_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            reader = d.WorldReader(
                create_world(
                    temp, {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:stone"}
                ),
                cache_size=2,
            )
            self.assertEqual(len(list(reader.blocks(0, 0, (1, 0, 0, 1, 0, 0)))), 1)
            for x in range(20):
                reader.chunk(x, 0)
            self.assertLessEqual(len(reader.cache), 2)

    def test_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = create_world(temp, {(0, 0, 0): "minecraft:stone"}, version=1343)
            with self.assertRaisesRegex(d.WorldError, "Pre-1.13"):
                d.WorldReader(folder).block(0, 0, 0)
            (Path(temp) / "db").mkdir()
            with self.assertRaisesRegex(d.WorldError, "Bedrock"):
                d.WorldReader(folder)
        with self.assertRaisesRegex(d.WorldError, "compression"):
            d.decompress(b"", 4)
        with self.assertRaises(d.WorldError):
            d.decompress(zlib.compress(b"hello")[:-2], 2)

    def test_resources_inheritance_and_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            r = m.Resources(create_resources(Path(temp) / "resources.zip"))
            stone = ("minecraft:stone", ())
            self.assertEqual(len(r.faces(stone)), 6)
            self.assertTrue(r.opaque(stone))
            self.assertTrue(
                all(face[2] == "minecraft:block/stone" for face in r.faces(stone))
            )
            grass = ("minecraft:grass_block", ())
            self.assertTrue(all(face[4] for face in r.faces(grass)))
            missing = ("minecraft:unknown", ())
            self.assertEqual(len(r.faces(missing)), 6)
            self.assertFalse(r.opaque(missing))
            self.assertIn("minecraft:unknown", r.missing)
            r.close()

    def test_default_properties_restore_missing_state_values(self):
        with tempfile.TemporaryDirectory() as temp:
            path = create_resources(Path(temp) / "resources.zip")
            with zipfile.ZipFile(path, "a") as z:
                z.writestr(
                    "assets/minecraft/blockstates/grass_block.json",
                    json.dumps(
                        {
                            "variants": {
                                "snowy=false": {"model": "minecraft:block/grass_block"},
                                "snowy=true": {"model": "minecraft:block/stone"},
                            }
                        }
                    ),
                )
                z.writestr(
                    "assets/minecraft/blockstates/oak_log.json",
                    json.dumps(
                        {
                            "variants": {
                                "axis=x": {"model": "minecraft:block/stone", "x": 90},
                                "axis=y": {"model": "minecraft:block/stone"},
                                "axis=z": {"model": "minecraft:block/stone", "z": 90},
                            }
                        }
                    ),
                )
            with_resources = m.Resources(path)
            try:
                self.assertEqual(
                    len(with_resources.faces(("minecraft:grass_block", ()))), 6
                )
                self.assertTrue(with_resources.opaque(("minecraft:grass_block", ())))
                self.assertEqual(
                    with_resources.variants(("minecraft:oak_log", ()))[0].get("x", 0), 0
                )
                props = with_resources.properties(
                    ("minecraft:oak_log", (("axis", "z"),))
                )
                self.assertEqual(props["axis"], "z")
                self.assertEqual(with_resources.properties(("mod:oak_log", ())), {})
                self.assertNotIn("minecraft:grass_block", with_resources.missing)
            finally:
                with_resources.close()

    def test_texture_sprite_objects_aliases_and_cycles(self):
        r = m.Resources()
        tx = {
            "all": {"sprite": "minecraft:block/glass", "force_translucent": True},
            "side": "#all",
            "a": "#b",
            "b": "#a",
        }
        self.assertEqual(r.resolve_texture("#side", tx), "minecraft:block/glass")
        self.assertEqual(r.resolve_texture("all", tx), "minecraft:block/glass")
        self.assertEqual(
            r.resolve_texture({"sprite": "block/stone"}, tx), "minecraft:block/stone"
        )
        self.assertEqual(r.resolve_texture("#a", tx), "")
        self.assertEqual(r.resolve_texture("#missing", tx), "")
        self.assertEqual(r.resolve_texture(None, tx), "")
        self.assertEqual(r.resolve_texture("block/stone", tx), "minecraft:block/stone")

    def test_grouping_keys_ignore_orientation_but_keep_id_and_texture_sets(self):
        f = [((), (), "minecraft:block/stone", "up", False)]
        self.assertEqual(
            m.block_group_key(("minecraft:stone", ()), f),
            m.block_group_key(("minecraft:stone", (("facing", "north"),)), f),
        )
        self.assertNotEqual(
            m.block_group_key(("minecraft:stone", ()), f),
            m.block_group_key(("minecraft:andesite", ()), f),
        )
        self.assertNotEqual(
            m.block_group_key(("minecraft:stone", ()), f),
            m.block_group_key(
                ("minecraft:stone", ()), [((), (), "minecraft:block/dirt", None, False)]
            ),
        )
        self.assertNotEqual(
            m.material_key("same", ("minecraft:grass_block", ()), True),
            m.material_key("same", ("minecraft:oak_leaves", ()), True),
        )

    @unittest.skipUnless(
        os.environ.get("MCENV_TEST_CLIENT"),
        "Set MCENV_TEST_CLIENT to audit a real Java client JAR",
    )
    def test_real_client_default_models_and_textures(self):
        r = m.Resources(os.environ["MCENV_TEST_CLIENT"])
        try:
            count = 0
            for path in r.archive.namelist():
                if not path.startswith(
                    "assets/minecraft/blockstates/"
                ) or not path.endswith(".json"):
                    continue
                block = "minecraft:" + path.rsplit("/", 1)[-1][:-5]
                for face in r.faces((block, ())):
                    if face[2]:
                        for source, _ in m.texture_layers(face[2], face[4]):
                            self.assertIsNotNone(
                                r.read(m.resource_path(source, "textures", ".png")),
                                (block, source),
                            )
                count += 1
            self.assertGreater(count, 1000)  # Includes 1.21.5 and newer clients.
            for name in (
                "grass_block",
                "oak_log",
                "vine",
                "glass",
                "glass_pane",
                "redstone_wire",
                "heavy_core",
            ):
                self.assertNotIn("minecraft:" + name, r.missing)
                self.assertTrue(r.faces(("minecraft:" + name, ())))
            self.assertTrue(r.opaque(("minecraft:grass_block", ())))
            self.assertFalse(r.opaque(d.AIR))
        finally:
            r.close()

    def test_layered_pack_zip_directory_and_vanilla_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = create_resources(root / "base.zip")
            pack = root / "pack.zip"
            with zipfile.ZipFile(pack, "w") as z:
                z.writestr("assets/minecraft/textures/block/stone.png", b"override")
            for source in (pack, root / "folder"):
                if source != pack:
                    with zipfile.ZipFile(pack) as z:
                        z.extractall(source)
                r = m.Resources(source, base)
                try:
                    self.assertEqual(
                        r.read("assets/minecraft/textures/block/stone.png"), b"override"
                    )
                    self.assertEqual(len(r.faces(("minecraft:stone", ()))), 6)
                    self.assertIsNone(r.read("assets/missing.png"))
                finally:
                    r.close()
                self.assertIsNone(r.fallback.archive.fp)

    def test_grass_overlay_one_surface_keeps_both_sources(self):
        points = m.FACE_VERTICES["north"]
        uv = ((0, 0), (1, 0), (1, 1), (0, 1))
        base = (points, uv, "minecraft:block/grass_block_side", "north", False)
        overlay = (
            points,
            uv,
            "minecraft:block/grass_block_side_overlay",
            "north",
            True,
        )
        merged = m.merge_overlays([base, overlay])
        self.assertEqual(len(merged), 1)
        self.assertEqual(
            m.texture_layers(merged[0][2]),
            (
                ("minecraft:block/grass_block_side", False),
                ("minecraft:block/grass_block_side_overlay", True),
            ),
        )
        different_uv = (points, tuple(reversed(uv)), overlay[2], "north", True)
        self.assertEqual(len(m.merge_overlays([base, different_uv])), 2)
        self.assertEqual(len(m.merge_overlays([overlay])), 1)

    def test_ground_decal_lift_does_not_move_full_cubes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = create_resources(Path(temp) / "base.zip")
            with zipfile.ZipFile(path, "a") as z:
                z.writestr(
                    "assets/minecraft/blockstates/test_decal.json",
                    json.dumps({"variants": {"": {"model": "block/test_decal"}}}),
                )
                z.writestr(
                    "assets/minecraft/models/block/test_decal.json",
                    json.dumps(
                        {
                            "elements": [
                                {
                                    "from": [0, 0, 0],
                                    "to": [16, 0, 16],
                                    "faces": {
                                        "up": {"texture": "block/stone"},
                                        "down": {"texture": "block/stone"},
                                    },
                                }
                            ]
                        }
                    ),
                )
            r = m.Resources(path)
            try:
                faces = r.faces(("minecraft:test_decal", ()))
                self.assertTrue(all(p[1] == 1 / 1024 for f in faces for p in f[0]))
                self.assertFalse(r.opaque(("minecraft:test_decal", ())))
                self.assertTrue(r.opaque(("minecraft:stone", ())))
            finally:
                r.close()

    def test_playerdata_newest_fallback_and_embedded_precedence(self):
        import gzip

        with tempfile.TemporaryDirectory() as temp:
            root = create_world(temp, {})
            folder = root / "playerdata"
            folder.mkdir()
            for name, x, stamp in [("old", 1, 10), ("new", 5, 20)]:
                path = folder / (name + ".dat")
                path.write_bytes(
                    gzip.compress(
                        nbt(
                            {
                                "Pos": (9, (6, [x, 70, 3])),
                                "Dimension": (8, "minecraft:overworld"),
                            }
                        )
                    )
                )
                os.utime(path, (stamp, stamp))
            self.assertEqual(d.read_world_info(root)["Player"]["Pos"], [5, 70, 3])
            self.assertIn("new", d.read_world_info(root)["_mcenv_player_source"])
            (root / "level.dat").write_bytes(
                gzip.compress(
                    nbt({"Data": (10, {"Player": (10, {"Pos": (9, (6, [9, 80, 2]))})})})
                )
            )
            self.assertEqual(d.read_world_info(root)["Player"]["Pos"], [9, 80, 2])

    def test_emissive_cross_is_one_surface_with_distinct_glow_source(self):
        with tempfile.TemporaryDirectory() as temp:
            r = m.Resources(create_surface_resources(Path(temp) / "assets.zip"))
            try:
                faces = r.faces(("minecraft:firefly_bush", ()))
                self.assertEqual(
                    len(faces), 2
                )  # one front/back pair, not two competing pairs
                for face in faces:
                    spec = m.surface_definition(face[2], face[4])
                    self.assertEqual(
                        spec["layers"], [["minecraft:block/firefly_bush", False]]
                    )
                    self.assertEqual(
                        spec["emission"], [["minecraft:block/firefly_bush_emissive", 1]]
                    )
                    self.assertEqual(len(m.texture_layers(face[2])), 2)
                self.assertFalse(r.missing)
            finally:
                r.close()

    def test_water_is_a_separate_component_for_aquatic_and_waterlogged_cells(self):
        with tempfile.TemporaryDirectory() as temp:
            r = m.Resources(create_surface_resources(Path(temp) / "assets.zip"))
            try:
                for name in (
                    "seagrass",
                    "tall_seagrass",
                    "kelp",
                    "kelp_plant",
                    "bubble_column",
                ):
                    state = ("minecraft:" + name, ())
                    components = r.components(state)
                    self.assertEqual(components[-1][0], m.WATER_STATE)
                    self.assertEqual(len(components[-1][1]), 6)
                    self.assertEqual(
                        len(components[0][1]), 0 if name == "bubble_column" else 2
                    )
                wet = ("minecraft:oak_fence", (("waterlogged", "true"),))
                dry = ("minecraft:oak_fence", (("waterlogged", "false"),))
                self.assertEqual(len(r.components(wet)), 2)
                self.assertEqual(len(r.components(dry)), 1)
                self.assertEqual(len(r.components(m.WATER_STATE)), 1)
                self.assertFalse(r.missing)
            finally:
                r.close()

    def test_water_interfaces_do_not_make_holes_or_cull_the_plant(self):
        with tempfile.TemporaryDirectory() as temp:
            r = m.Resources(create_surface_resources(Path(temp) / "assets.zip"))
            try:
                plant = ("minecraft:seagrass", ())
                self.assertTrue(r.occludes(m.WATER_STATE, plant))
                self.assertTrue(r.occludes(m.WATER_STATE, ("minecraft:kelp", ())))
                self.assertFalse(r.occludes(plant, m.WATER_STATE))
                self.assertFalse(r.occludes(("minecraft:lava", ()), plant))
                visible = list(r.surfaces(plant, lambda direction: m.WATER_STATE))
                self.assertEqual(len(visible), 2)
                self.assertTrue(all(state == plant for state, face in visible))
                isolated = list(r.surfaces(plant, lambda direction: d.AIR))
                self.assertEqual(
                    sum(state == m.WATER_STATE for state, face in isolated), 6
                )
                self.assertEqual(sum(state == plant for state, face in isolated), 2)
            finally:
                r.close()

    def test_partial_glow_pack_keeps_model_and_base_texture_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            base = create_surface_resources(Path(temp) / "base.zip")
            pack = Path(temp) / "pack.zip"
            with zipfile.ZipFile(pack, "w") as z:
                z.writestr(
                    "assets/minecraft/textures/block/firefly_bush_emissive.png",
                    b"custom glow",
                )
            r = m.Resources(pack, base)
            try:
                face = r.faces(("minecraft:firefly_bush", ()))[0]
                refs = m.texture_layers(face[2])
                self.assertIsNotNone(
                    r.read(m.resource_path(refs[0][0], "textures", ".png"))
                )
                self.assertEqual(
                    r.read(m.resource_path(refs[1][0], "textures", ".png")),
                    b"custom glow",
                )
            finally:
                r.close()

    @unittest.skipUnless(
        os.environ.get("MCENV_TEST_CLIENT"), "Requires local client assets"
    )
    def test_real_client_random_rotation_policy(self):
        r = m.Resources(os.environ["MCENV_TEST_CLIENT"])
        try:
            for name in ("grass_block", "sand", "dirt", "stone", "netherrack"):
                state = ("minecraft:" + name, ())
                choices = {
                    json.dumps(r.variants(state, (x, 64, 3)), sort_keys=True)
                    for x in range(128)
                }
                self.assertGreater(len(choices), 1, name)
                self.assertLessEqual(len(choices), 24, name)
                self.assertTrue(r.opaque(state), name)
            log = ("minecraft:oak_log", (("axis", "y"),))
            self.assertEqual(
                len(
                    {
                        json.dumps(r.variants(log, (x, 64, 3)), sort_keys=True)
                        for x in range(128)
                    }
                ),
                1,
            )
        finally:
            r.close()

    def test_weighted_variants_are_stable_and_respect_weights(self):
        models = [{"model": "block/a", "weight": 1}, {"model": "block/b", "weight": 3}]
        positions = [(x, 70, z) for x in range(-32, 32) for z in range(-8, 8)]
        choices = [reference_variant(models, p) for p in positions]
        self.assertEqual(choices, [reference_variant(models, p) for p in positions])
        share = sum(c["model"] == "block/b" for c in choices) / len(choices)
        self.assertGreater(share, 0.65)
        self.assertLess(share, 0.85)
        self.assertEqual(reference_variant(models, None), models[0])
        self.assertEqual(reference_variant(models[0], (1, 2, 3)), models[0])
        with self.assertRaises(ValueError):
            reference_variant([], (0, 0, 0))

    def test_position_seed_java_signed_arithmetic(self):
        self.assertEqual(m.Resources.position_seed((0, 0, 0)), 0)
        # Cross-checked using Java long/int overflow and arithmetic shift.
        self.assertEqual(m.Resources.position_seed((1, 2, 3)), -33674130277896)
        self.assertEqual(m.Resources.position_seed((-1, 2, -3)), -33674130277896)

    def test_random_models_cache_combinations_not_coordinates(self):
        r = m.Resources()
        definition = {
            "variants": {
                "": [{"model": "block/test", "y": v} for v in (0, 90, 180, 270)]
            }
        }
        r.json_cache[m.resource_path("minecraft:test", "blockstates")] = definition
        r.model_cache["block/test"] = {
            "textures": {"all": "block/test"},
            "elements": [
                {
                    "faces": {
                        d: {"texture": "#all", "cullface": d} for d in m.FACE_VERTICES
                    }
                }
            ],
        }
        state = ("minecraft:test", ())
        signatures = set()
        for x in range(-64, 64):
            faces = r.faces(state, (x, 64, 5))
            top = next(f for f in faces if f[3] == "up")
            signatures.add(tuple(sorted(zip(top[0], top[1]))))
            self.assertEqual(faces, r.faces(state, (x, 64, 5)))
        self.assertEqual(len(signatures), 4)
        self.assertEqual(len(r.faces_cache), 4)
        self.assertTrue(r.opaque(state))

    def test_static_faces_skip_selector_work_after_first_voxel(self):
        r = m.Resources()
        state = ("minecraft:test", ())
        r.json_cache[m.resource_path(state[0], "blockstates")] = {
            "variants": {"": {"model": "block/test"}}
        }
        r.model_cache["block/test"] = {
            "elements": [
                {
                    "faces": {
                        d: {"texture": "block/test", "cullface": d}
                        for d in m.FACE_VERTICES
                    }
                }
            ]
        }
        first = r.faces(state, (0, 64, 0))
        with patch.object(
            r,
            "variant_selection",
            side_effect=AssertionError("Repeated model selection"),
        ):
            for x in range(256):
                self.assertIs(r.faces(state, (x, 64, 0)), first)
        self.assertEqual(len(r.faces_cache), 1)
        self.assertEqual(len(r.variant_groups_cache), 1)

    def test_random_faces_compile_once_and_never_serialize_cache_keys(self):
        r = m.Resources()
        state = ("minecraft:test", ())
        r.json_cache[m.resource_path(state[0], "blockstates")] = {
            "variants": {
                "": [
                    {"model": "block/test", "y": y, "weight": i + 1}
                    for i, y in enumerate((0, 90, 180, 270))
                ]
            }
        }
        r.model_cache["block/test"] = {
            "elements": [
                {
                    "faces": {
                        d: {"texture": "block/test", "cullface": d}
                        for d in m.FACE_VERTICES
                    }
                }
            ]
        }
        for x in range(256):
            r.faces(state, (x, 64, 0))
        self.assertEqual(len(r.faces_cache), 4)
        with (
            patch.object(
                r, "properties", side_effect=AssertionError("Repeated properties")
            ),
            patch.object(
                m, "resource_path", side_effect=AssertionError("Repeated resource path")
            ),
            patch.object(
                m.json, "dumps", side_effect=AssertionError("Serialized cache key")
            ),
        ):
            for x in range(256, 512):
                r.faces(state, (x, 64, 0))
        self.assertEqual(len(r.faces_cache), 4)
        self.assertEqual(len(r.variant_groups_cache), 1)
        self.assertNotIn(state, r.static_faces_cache)

    def test_compiled_choices_match_original_weighted_selection(self):
        r = m.Resources()
        a = [
            {"model": "a", "weight": 0},
            {"model": "b", "weight": 7},
            {"model": "c", "weight": 2},
        ]
        b = [{"model": "d", "weight": 3}, {"model": "e", "weight": 1}]
        r.json_cache[m.resource_path("test", "blockstates")] = {
            "variants": {"powered=true": a, "powered=false": {"model": "off"}},
            "multipart": [
                {"apply": b},
                {"when": {"powered": "true"}, "apply": {"model": "always"}},
            ],
        }
        for powered in ("true", "false"):
            state = ("test", (("powered", powered),))
            for position in [None] + [
                (x, -64 + x % 17, -2 * x) for x in range(-512, 512)
            ]:
                expected = [
                    reference_variant(a, position),
                    reference_variant(b, position),
                    {"model": "always"},
                ]
                if powered == "false":
                    expected = [{"model": "off"}, reference_variant(b, position)]
                self.assertEqual(r.variants(state, position), expected)
        self.assertEqual(len(r.variant_groups_cache), 2)

    def test_empty_compiled_alternatives_raise(self):
        r = m.Resources()
        r.json_cache[m.resource_path("test", "blockstates")] = {"variants": {"": []}}
        with self.assertRaisesRegex(ValueError, "Empty blockstate"):
            r.faces(("test", ()), (0, 0, 0))
        self.assertEqual(r.variant_groups_cache, {})

    def test_random_partial_model_never_occludes_as_a_full_cube(self):
        r = m.Resources()
        r.json_cache[m.resource_path("test", "blockstates")] = {
            "variants": {"": [{"model": "block/cube"}, {"model": "block/slab"}]}
        }
        faces = {d: {"texture": "block/test", "cullface": d} for d in m.FACE_VERTICES}
        r.model_cache["block/cube"] = {"elements": [{"faces": faces}]}
        r.model_cache["block/slab"] = {
            "elements": [{"from": [0, 0, 0], "to": [16, 8, 16], "faces": faces}]
        }
        self.assertFalse(r.opaque(("test", ())))

    def test_uv_lock_preserves_world_top_orientation(self):
        uv = [(0, 0), (1, 0), (1, 1), (0, 1)]
        original = dict(zip(m.FACE_VERTICES["up"], uv))
        for angle in (0, 90, 180, 270):
            coords = m.Resources.locked_uv(uv, "up", {"y": angle})
            points = [m.Resources.rotate(p, "y", -angle) for p in m.FACE_VERTICES["up"]]
            transformed = {
                tuple(round(c, 6) for c in p): co for p, co in zip(points, coords)
            }
            self.assertEqual(original, transformed)
        for direction in m.FACE_VERTICES:
            self.assertEqual(m.Resources.locked_uv(uv, direction, {}), uv)

    def test_multipart_uses_coordinate_alternatives(self):
        r = m.Resources()
        r.json_cache[m.resource_path("test", "blockstates")] = {
            "multipart": [
                {
                    "when": {"powered": "true"},
                    "apply": [{"model": "a"}, {"model": "b", "weight": 2}],
                },
                {"apply": {"model": "always"}},
            ]
        }
        state = ("test", (("powered", "true"),))
        results = [r.variants(state, (x, 5, 0)) for x in range(32)]
        self.assertEqual({v[0]["model"] for v in results}, {"a", "b"})
        self.assertTrue(all(v[1]["model"] == "always" for v in results))
        self.assertEqual(
            r.variants(("test", (("powered", "false"),)), (0, 5, 0)),
            [{"model": "always"}],
        )

    def test_multipart_matching_and_coordinate_handedness(self):
        self.assertTrue(
            m.Resources.matches(
                {"OR": [{"axis": "x|y"}, {"powered": "true"}]}, {"axis": "y"}
            )
        )
        self.assertFalse(
            m.Resources.matches(
                {"AND": [{"axis": "x"}, {"powered": "true"}]}, {"axis": "x"}
            )
        )
        self.assertEqual(m.blender_position((10, 20, 30), (1, 2, 3)), (9, -27, 18))
        for direction, points in m.FACE_VERTICES.items():
            a, b, c = [m.blender_position(p) for p in points[:3]]
            u = [b[i] - a[i] for i in range(3)]
            v = [c[i] - b[i] for i in range(3)]
            cross = (
                u[1] * v[2] - u[2] * v[1],
                u[2] * v[0] - u[0] * v[2],
                u[0] * v[1] - u[1] * v[0],
            )
            self.assertEqual(cross, m.blender_position(m.DIRECTIONS[direction]))
        with self.assertRaises(ValueError):
            m.resource_path("../unsafe", "textures")


if __name__ == "__main__":
    unittest.main(verbosity=2)
