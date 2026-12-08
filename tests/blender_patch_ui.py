# SPDX-License-Identifier: GPL-3.0-or-later
"""Small display-backed alpha-safe preview / anchor / upright regression.
Run via xvfb-run with Blender GUI (not --background). Optional MCENV_TEST_CLIENT.
Set MCENV_UI_COLORED=1 on memory-constrained CI; this validates window/actions
but explicitly does NOT validate the material-rendered viewport appearance.
"""

from pathlib import Path
import sys
import os
import tempfile
import importlib.util
import time
import traceback
import subprocess
import gzip

import bpy
from mathutils import Vector, Quaternion
from math import radians

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fixtures import create_world, create_resources, nbt

spec = importlib.util.spec_from_file_location(
    "mcenv_patch_ui", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
wm = subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
temp = tempfile.TemporaryDirectory(prefix="mcenv_patch_ui_")
root = Path(temp.name)
world = create_world(
    root / "world",
    {(x, 0, z): "minecraft:grass_block" for x in range(4) for z in range(4)},
)
(world / "level.dat").write_bytes(
    gzip.compress(
        nbt(
            {
                "Data": (
                    10,
                    {
                        "LevelName": (8, "MCenv patch preview"),
                        "SpawnX": (3, 0),
                        "SpawnY": (3, 1),
                        "SpawnZ": (3, 0),
                        "Player": (
                            10,
                            {
                                "Pos": (9, (6, [2.5, 1, 2.5])),
                                "Dimension": (8, "minecraft:overworld"),
                                "SpawnX": (3, 3),
                                "SpawnY": (3, 1),
                                "SpawnZ": (3, 3),
                            },
                        ),
                    },
                )
            }
        )
    )
)
main = bpy.context.window
source = main.scene
area = next(a for a in main.screen.areas if a.type == "VIEW_3D")
s = source.mcenv_world
s.folder = str(world)
s.resources = os.environ.get("MCENV_TEST_CLIENT") or str(
    create_resources(root / "assets.zip")
)
s.preview_radius = 1
s.preview_shading = "SOLID"
s.start_anchor = "PLAYER"
colored = bool(os.environ.get("MCENV_UI_COLORED"))
s.preview_textures = not colored
pmod = addon.world_preview
baseline = tuple(
    len(x)
    for x in (
        bpy.data.objects,
        bpy.data.meshes,
        bpy.data.materials,
        bpy.data.images,
        bpy.data.scenes,
    )
)
started = time.monotonic()
stage = 0


def check(value, message):
    if not value:
        raise AssertionError(message)
    print("PATCH UI PASS:", message, flush=True)


def update():
    global stage
    try:
        if time.monotonic() - started > 90:
            raise AssertionError("GUI timeout: " + str(stage))
        if stage == 0:
            with bpy.context.temp_override(
                window=main, area=area, region=pmod.region_for(area)
            ):
                pmod.open_preview(bpy.context)
            p = pmod._PREVIEW
            # Limit samples only on this disposable scene for software CI.
            if hasattr(p.scene.eevee, "taa_samples"):
                p.scene.eevee.taa_samples = 1
            stage = 1
            return 0.3
        p = pmod._PREVIEW
        if stage == 1:
            if p.iterator is not None:
                return 0.1
            check(
                p.window.scene != source and main.scene == source,
                "Two genuinely isolated windows",
            )
            expected = "SOLID" if colored else "MATERIAL"
            check(
                p.area.spaces.active.shading.type == expected,
                "Actual viewport uses expected shading: " + expected,
            )
            check(
                p.faces > 0 and not p.missing_textures and not p.errors,
                "Live preview generated",
            )
            check(
                p.box_fill_batch is not None,
                "Six-panel translucent selection fill is built",
            )
            with bpy.context.temp_override(
                window=p.window, area=p.area, region=pmod.region_for(p.area)
            ):
                import gpu

                before_state = (
                    gpu.state.depth_test_get(),
                    gpu.state.depth_mask_get(),
                    gpu.state.blend_get(),
                    gpu.state.line_width_get(),
                )
                p.draw_box()
                after_state = (
                    gpu.state.depth_test_get(),
                    gpu.state.depth_mask_get(),
                    gpu.state.blend_get(),
                    gpu.state.line_width_get(),
                )
                check(
                    before_state == after_state,
                    "Selection fill restores depth, blend and line GPU state",
                )
            q = p.area.spaces.active.region_3d.view_rotation
            check(
                abs((q.inverted() @ Vector((0, 0, 1))).x) < 1e-5,
                "Live viewport has an upright Z axis",
            )
            check(p.origin == (2, 1, 2), "Initial center uses saved player")
            p.action = "SPAWN"
            stage = 2
            return 0.3
        if stage == 2:
            if p.iterator is not None:
                return 0.1
            check(
                (s.preview_x, s.preview_y, s.preview_z) == (0, 1, 0),
                "World-spawn action changes preview center",
            )
            check(
                s.min_x <= 0 <= s.max_x and s.min_z <= 0 <= s.max_z,
                "World-spawn action moves selection too",
            )
            p.action = "RESPAWN"
            stage = 3
            return 0.3
        if stage == 3:
            if p.iterator is not None:
                return 0.1
            check(
                (s.preview_x, s.preview_y, s.preview_z) == (3, 1, 3),
                "Personal respawn action uses bed coordinates",
            )
            p.action = "PLAYER"
            stage = 4
            return 0.3
        if stage == 4:
            if p.iterator is not None:
                return 0.1
            check(
                (s.preview_x, s.preview_y, s.preview_z) == (2, 1, 2),
                "Player action is independent from world spawn",
            )
            p.area.spaces.active.region_3d.view_rotation = Quaternion(
                (0, 1, 0), radians(20)
            )
            p.action = "RESET"
            stage = 5
            return 0.3
        if stage == 5:
            q = p.area.spaces.active.region_3d.view_rotation
            check(
                abs((q.inverted() @ Vector((0, 0, 1))).x) < 1e-5,
                "Reset upright view clears manual roll",
            )
            if os.environ.get("MCENV_UI_SCREENSHOT"):
                p.area.spaces.active.show_region_ui = False
                p.area.spaces.active.region_3d.view_distance = 60
                p.area.tag_redraw()
                stage = 5.5
                return 0.5
            p.close(False)
            stage = 6
            return 0.3
        if stage == 5.5:
            subprocess.run(
                ["scrot", "--overwrite", os.environ["MCENV_UI_SCREENSHOT"]], check=True
            )
            p.close(False)
            stage = 6
            return 0.3
        if stage == 6:
            if pmod._PREVIEW or len(bpy.context.window_manager.windows) != 1:
                return 0.1
            after = tuple(
                len(x)
                for x in (
                    bpy.data.objects,
                    bpy.data.meshes,
                    bpy.data.materials,
                    bpy.data.images,
                    bpy.data.scenes,
                )
            )
            check(
                after == baseline,
                "Repeated anchor reloads and cancellation leak no temporary data",
            )
            addon.unregister()
            wm.terminate()
            print("MCENV_PATCH_UI_ALL_PASSED", flush=True)
            bpy.ops.wm.quit_blender()
            return None
        return 0.1
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        wm.terminate()
        os._exit(1)


bpy.context.preferences.view.show_splash = False
bpy.app.timers.register(update, first_interval=0.7)
