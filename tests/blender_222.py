# SPDX-License-Identifier: GPL-3.0-or-later
"""2.2.2 integration: real Blender RNA, snapshot textures and launcher workflow.

Run via tests/run_bpy.py; set MCENV_TEST_CLIENT to a local 26.4-snapshot-5.jar.
Network responses are mocked; fixtures and reports are generated locally.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import gzip
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import tomllib
import urllib.error

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_resources, nbt

spec = importlib.util.spec_from_file_location(
    "mcenv_222_test", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
scene = bpy.context.scene
s, p = scene.mcenv_world, scene.mc_env
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print("2.2.2 PASS:", label, flush=True)


class Layout:
    """RNA-checking draw recorder; does not claim to render pixels or measure DPI."""

    def __init__(self, events=None):
        self.events = [] if events is None else events
        self.enabled = True
        self.use_property_split = True
        self.use_property_decorate = False

    def row(self, **kwargs):
        return Layout(self.events)

    column = row
    box = row
    grid_flow = row

    def panel(self, identifier, **kwargs):
        self.events.append(("panel", identifier))
        return Layout(self.events), Layout(self.events)

    def panel_prop(self, data, key):
        getattr(data, key)
        self.events.append(("panel_prop", key))
        return Layout(self.events), Layout(self.events) if getattr(data, key) else None

    def label(self, **kwargs):
        self.events.append(("label", kwargs.get("text", "")))

    def prop(self, data, key, **kwargs):
        getattr(data, key)
        self.events.append(("prop", key))

    def operator(self, identifier, **kwargs):
        group, name = identifier.split(".")
        check(
            hasattr(getattr(bpy.ops, group), name),
            "Draw references registered operator " + identifier,
        )
        self.events.append(("operator", identifier))
        return SimpleNamespace()

    def prop_search(self, data, key, *args, **kwargs):
        getattr(data, key)

    def template_ID(self, data, key, **kwargs):
        getattr(data, key)

    def template_list(self, *args, **kwargs):
        pass

    def separator(self, **kwargs):
        pass


manifest = tomllib.loads((ROOT / "blender_manifest.toml").read_text())
check(
    addon.bl_info["version"] >= (1, 0, 9)
    and manifest["version"] == ".".join(map(str, addon.bl_info["version"])),
    "Version metadata agrees",
)
check("network" in manifest["permissions"], "Optional network update is declared")
check(
    "panel_prop" in bpy.types.UILayout.bl_rna.functions,
    "Native collapse API exists in this Blender",
)
layout = Layout()
addon.world_import.MCENV_PT_sidebar.draw(SimpleNamespace(layout=layout), bpy.context)
check(
    len([e for e in layout.events if e[0] == "panel"]) == 7
    and ("panel", "mcenv_import_contents") in layout.events,
    "Sidebar uses seven native workflow sections including Import Contents",
)
check(("prop", "registry_report") in layout.events, "Local definitions are exposed")
p.enabled = True  # Draw-only; do not allocate an environment rig in this test.
for prop in p.bl_rna.properties:
    if prop.identifier.startswith("fold_"):
        setattr(p, prop.identifier, True)
layout = Layout()
addon.ui.MCENV_PT_environment.draw(SimpleNamespace(layout=layout), bpy.context)
check(
    len([e for e in layout.events if e[0] == "panel_prop"]) == 11,
    "Every environment section uses native collapse",
)
check(layout.use_property_split, "Environment uses native label/value split")
check(
    sum(e == ("label", "Texture Shaders") for e in layout.events) == 1,
    "No duplicated shader headings",
)
p.enabled = False

with tempfile.TemporaryDirectory(prefix="mcenv_222_") as tmp:
    root = Path(tmp)
    # Definitions download validates before replacing an existing cache.
    asset = create_resources(root / "future-client.jar")
    import zipfile

    with zipfile.ZipFile(asset, "a") as archive:
        archive.writestr(
            "version.json", json.dumps({"id": "future-1", "name": "Future 1"})
        )
    s.resources = str(asset)
    online_before = bpy.context.preferences.system.use_online_access
    bpy.context.preferences.system.use_online_access = False
    with patch("urllib.request.urlopen") as network:
        try:
            bpy.ops.mcenv.update_block_definitions()
        except RuntimeError:
            pass
        check(not network.called, "Blender online-access restriction is respected")
    bpy.context.preferences.system.use_online_access = True
    cache = root / "cache"
    summary = {
        "block_" + str(i): [{"age": ["0", "7"]}, {"age": "7"}] for i in range(501)
    }
    payload = json.dumps(summary).encode()
    with patch.object(addon.world_import, "definitions_cache", return_value=cache):
        with patch(
            "urllib.request.urlopen", return_value=io.BytesIO(payload)
        ) as request:
            check(
                bpy.ops.mcenv.update_block_definitions() == {"FINISHED"},
                "Confirmed definitions updater succeeds",
            )
            check(
                "future-1-summary" in request.call_args.args[0].full_url,
                "Update is pinned to exact client version",
            )
        saved = (cache / "future-1.json").read_bytes()
        resources = addon.world_import.open_resources(s)
        check(
            resources.properties(("minecraft:block_500", ())) == {"age": "7"},
            "Import pipeline reads cached future defaults",
        )
        resources.close()
        report = root / "blocks.json"
        report.write_text(json.dumps({"minecraft:block_500": {"age": "0"}}))
        s.registry_report = str(report)
        resources = addon.world_import.open_resources(s)
        check(
            resources.properties(("minecraft:block_500", ())) == {"age": "0"},
            "Explicit local report overrides cache",
        )
        check(
            resources.properties(("minecraft:block_500", (("age", "3"),)))
            == {"age": "3"},
            "Saved state overrides report defaults",
        )
        resources.close()
        s.registry_report = ""
        for response in (b"{}", b"not json", b"[]"):
            with patch("urllib.request.urlopen", return_value=io.BytesIO(response)):
                try:
                    bpy.ops.mcenv.update_block_definitions()
                except RuntimeError:
                    pass  # Blender raises after an ERROR report from a cancelled operator.
            check(
                (cache / "future-1.json").read_bytes() == saved,
                "Bad download preserves previous cache",
            )
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError("offline")
        ):
            try:
                bpy.ops.mcenv.update_block_definitions()
            except RuntimeError:
                pass
        check(
            (cache / "future-1.json").read_bytes() == saved,
            "Network failure preserves previous cache",
        )
    report.write_text("not json")
    s.registry_report = str(report)
    try:
        addon.world_import.open_resources(s)
    except ValueError:
        check(True, "Invalid explicit report fails clearly instead of ignoring it")
    else:
        raise AssertionError("Invalid report silently accepted")
    s.registry_report = ""

    actual = os.environ.get("MCENV_TEST_CLIENT")
    if actual:
        prism = root / "PrismLauncher"
        instance = prism / "instances" / "Snapshot Test"
        world = instance / "minecraft/saves/Snapshot Ice"
        world.mkdir(parents=True)
        names = (
            "brittle_ice",
            "ice_crystal",
            "icicle",
            "packed_ice_brick_slab",
            "packed_ice_brick_stairs",
            "packed_ice_brick_wall",
        )
        create_world(
            world,
            {(i * 3, 64, 0): "minecraft:" + name for i, name in enumerate(names)},
            version=5125,
            palette_format="modern",
        )
        (world / "level.dat").write_bytes(
            gzip.compress(
                nbt(
                    {
                        "Data": (
                            10,
                            {
                                "LevelName": (8, "Snapshot Ice"),
                                "Version": (10, {"Name": (8, "26.4-snapshot-5")}),
                            },
                        )
                    }
                )
            )
        )
        (instance / "mmc-pack.json").write_text(
            json.dumps(
                {"components": [{"uid": "net.minecraft", "version": "26.4-snapshot-5"}]}
            )
        )
        jar = (
            prism
            / "libraries/com/mojang/minecraft/26.4-snapshot-5/minecraft-26.4-snapshot-5-client.jar"
        )
        jar.parent.mkdir(parents=True)
        shutil.copyfile(actual, jar)
        before = {
            f.relative_to(world): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in world.rglob("*")
            if f.is_file()
        }
        s.saves, s.folder, s.resources = str(prism / "instances"), "", ""
        s.texture_pack = ""
        check(
            bpy.ops.mcenv.scan_worlds() == {"FINISHED"}, "Prism scan operator succeeds"
        )
        check(
            len(s.worlds) == 1 and Path(s.worlds[0].path) == world,
            "Prism world list retains exact full path",
        )
        s.min_x, s.max_x = 0, 16
        s.min_y = s.max_y = 64
        s.min_z = s.max_z = 0
        for mode in ("TYPES", "CHUNKS", "BLOCKS"):
            s.mode = mode
            s.resources = ""  # Test automatic matching even without opening preview.
            session = addon.world_import.ImportSession(bpy.context)
            try:
                for _ in session.run():
                    pass
                check(
                    Path(s.resources) == jar, mode + " finds Prism client automatically"
                )
                check(
                    not session.resources.missing,
                    mode + " imports all six new blocks without cube fallback",
                )
                check(not session.missing_textures, mode + " has no missing textures")
                check(
                    session.images and all(im.packed_file for im in session.images),
                    mode + " packs actual client images",
                )
                check(
                    all(
                        any(
                            n.type == "TEX_IMAGE" and n.image
                            for n in mat.node_tree.nodes
                        )
                        for mat in session.materials
                    ),
                    mode
                    + " materials contain actual textures, not magenta placeholders",
                )
                check(
                    session.faces > 0 and session.blocks == 6,
                    mode + " produces real world geometry",
                )
            finally:
                session.close(rollback=True)
        reader = addon.world_import.WorldReader(world)
        preview = addon.world_preview.PreviewSession(bpy.context, reader)
        preview.configure_resources()
        check(
            preview.resources and preview.resources.faces(("minecraft:icicle", ())),
            "Preview uses the same snapshot resolver",
        )
        preview.resources.close()
        reader.cache.clear()
        after = {
            f.relative_to(world): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in world.rglob("*")
            if f.is_file()
        }
        check(
            before == after,
            "Scan, preview and three import modes never modify source save",
        )
    else:
        print("SKIP real snapshot integration: set MCENV_TEST_CLIENT", flush=True)

bpy.context.preferences.system.use_online_access = online_before
addon.unregister()
addon.register()
addon.unregister()
check(
    not hasattr(bpy.types.Scene, "mcenv_world"),
    "Repeated register/unregister cleans all RNA",
)
print("MCENV_222_ALL_PASSED:", checks, "Blender", bpy.app.version_string, flush=True)
