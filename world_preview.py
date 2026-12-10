# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Blender world browser and disposable 3D selection window.

All save access is read-only. Preview meshes live in a separate scene and are
never linked into the user's scene. Final import reuses world_import unchanged.
"""

from math import radians
import time
import traceback

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
import zlib
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty
from bpy_extras import view3d_utils
from mathutils import Vector, Quaternion

from .world_data import WorldReader, WorldError, list_worlds, find_client_jar
from .preview_data import (
    COLORS,
    chunk_order,
    initial_position,
    picked_block,
    selection_bounds,
    preview_chunk,
    preview_surface,
)
from .world_models import blender_position

_PREVIEW = None
_BOUND_KEYS = ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z")


def preview_scene(context):
    return bool(context.scene and context.scene.get("mcenv_preview_scene"))


def settings(context):
    return _PREVIEW.source.mcenv_world if _PREVIEW else context.scene.mcenv_world


def region_for(area):
    return next((r for r in area.regions if r.type == "WINDOW"), None)


def autodetect_resources(s, info):
    if s.resources:
        return
    from .world_import import selected_path

    jar = find_client_jar(selected_path(s), info, bpy.path.abspath(s.saves))
    if jar:
        s.resources = str(jar)


class MCENV_OT_world_browser(bpy.types.Operator):
    bl_idname = "mcenv.world_browser"
    bl_label = "Choose Minecraft World"
    bl_description = "Choose a Java save, then open a separate 3D selection window"
    use_manual: BoolProperty(name="Choose world folder manually", default=False)

    def invoke(self, context, event):
        if _PREVIEW:
            self.report({"WARNING"}, "A world selection window is already open")
            return {"CANCELLED"}
        s = context.scene.mcenv_world
        try:
            entries = list_worlds(bpy.path.abspath(s.saves))
            current = (
                s.worlds[s.selected].path
                if s.worlds and 0 <= s.selected < len(s.worlds)
                else ""
            )
            s.worlds.clear()
            for path, label, error in entries:
                item = s.worlds.add()
                item.path, item.label, item.error = path, label, error
            s.selected = next(
                (i for i, w in enumerate(s.worlds) if w.path == current), 0
            )
        except (OSError, ValueError) as exc:
            self.report({"WARNING"}, str(exc))
        self.use_manual = bool(s.folder) or not bool(s.worlds)
        return context.window_manager.invoke_props_dialog(
            self, width=600, confirm_text="Open 3D Preview"
        )

    def draw(self, context):
        s = context.scene.mcenv_world
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.label(text="Select a saved Java world (read-only)", icon="WORLD")
        row = layout.row(align=True)
        row.prop(s, "saves")
        row.operator("mcenv.scan_worlds", text="", icon="FILE_REFRESH")
        if s.worlds:
            layout.template_list(
                "MCENV_UL_worlds", "browser", s, "worlds", s, "selected", rows=5
            )
        else:
            layout.label(
                text="No worlds found. Choose saves or launcher instances.", icon="INFO"
            )
        layout.prop(self, "use_manual")
        if self.use_manual:
            layout.prop(s, "folder")
        layout.prop(s, "dimension")
        layout.prop(s, "resources")
        layout.label(text="Matching installed client JAR is detected when possible.")
        layout.prop(s, "preview_textures")
        layout.label(
            text="Local JAR: textured models. Without assets: colored cube preview."
        )
        layout.prop(s, "start_anchor")
        layout.prop(s, "texture_pack")
        layout.prop(s, "preview_radius")
        layout.prop(s, "preview_face_limit")
        layout.label(
            text="Save and close Minecraft before opening the preview.", icon="INFO"
        )

    def execute(self, context):
        if _PREVIEW:
            self.report({"ERROR"}, "Close the current preview first")
            return {"CANCELLED"}
        s = context.scene.mcenv_world
        if not self.use_manual:
            s.folder = ""
        if self.use_manual and not s.folder.strip():
            self.report({"ERROR"}, "Choose a world folder containing level.dat")
            return {"CANCELLED"}
        # Let the save chooser dispose its UI and mouse/Enter event first.
        # Starting a window-bound modal inside a popup's execute is unreliable.
        window, area = context.window, context.area

        def launch():
            try:
                if window not in list(bpy.context.window_manager.windows):
                    return None
                with bpy.context.temp_override(
                    window=window, area=area, region=region_for(area)
                ):
                    open_preview(bpy.context)
            except Exception as exc:
                if _PREVIEW:
                    _PREVIEW.close(False)
                show_error(
                    "Could not open world preview", exc, context_scene=window.scene
                )
            return None

        bpy.app.timers.register(launch, first_interval=0.15)
        return {"FINISHED"}


def show_error(title, exc, context_scene=None):
    """Keep a persistent traceback, not only a disappearing status-bar message."""
    from .world_import import make_report

    message = "%s: %s" % (title, exc)
    make_report(message, [traceback.format_exc()])
    if context_scene and hasattr(context_scene, "mcenv_world"):
        context_scene.mcenv_world.status = message

    def draw(self, _context):
        self.layout.label(text=message[:160], icon="ERROR")
        self.layout.label(text="Full traceback: Text Editor > MCenv Import Report")

    try:
        bpy.context.window_manager.popup_menu(
            draw, title="MCenv world import", icon="ERROR"
        )
    except (RuntimeError, ReferenceError):
        pass
    traceback.print_exc()


class PreviewSession:
    def __init__(self, context, reader):
        self.wm = context.window_manager
        self.main_window, self.main_area = context.window, context.area
        self.source = context.scene
        self.reader = reader
        self.original_bounds = tuple(getattr(self.s, k) for k in _BOUND_KEYS)
        from .preview_data import anchor_position

        self.origin = (
            initial_position(reader.info, self.s.dimension)
            if self.s.start_anchor == "AUTO"
            else anchor_position(reader.info, self.s.dimension, self.s.start_anchor)
        )
        self.window = self.area = self.scene = None
        self.meshes, self.objects, self.materials = [], [], []
        self.box = None
        self.hud = self.box_handler = None
        self.box_batch = self.box_fill_batch = self.box_shader = None
        self.closed = False
        self.action = ""
        self.corner = None
        self.iterator = None
        self.loaded = self.faces = 0
        self.truncated = False
        self.errors = []
        self.last_bounds = None
        self.pump_callback = None
        self.drag = None
        self.handles = []
        self.preview_failure = False
        self.resources = None
        self.images = []
        self.material_cache = {}
        self.image_cache = {}
        self.proxy_chunks = []
        self.resource_config = None
        self.missing_textures = set()
        self.sidebar_attempts = 0
        self.resource_warning = ""
        self.contour_batch = None
        self.contour_iterator = None
        self.contour_key = None
        self.contents_iterator = None
        self.contents_key = None
        self.contents_failed = None
        self.selection_changed_at = 0.0

    @property
    def s(self):
        return self.source.mcenv_world

    def setup(self):
        old_windows = {w.as_pointer() for w in self.wm.windows}
        # area_dupli creates a child window: Blender synchronizes its scene with
        # the parent. A new MAIN window is required for genuine scene isolation.
        result = bpy.ops.wm.window_new_main("EXEC_DEFAULT")
        self.window = next(
            (w for w in self.wm.windows if w.as_pointer() not in old_windows), None
        )
        if "FINISHED" not in result or self.window is None:
            raise WorldError(
                "Unable to open preview window. Run Import World from a normal 3D View."
            )
        area = max(self.window.screen.areas, key=lambda a: a.width * a.height)
        area.type = "VIEW_3D"
        # Avoid screen_full_area here: it invalidates area/region RNA during
        # window creation on some Blender versions and window managers.
        self.area = area
        self.scene = bpy.data.scenes.new("MCenv World Preview (temporary)")
        self.scene["mcenv_preview_scene"] = True
        # The default 512 MiB EEVEE shadow pool is excessive for a disposable
        # browser and can exhaust RAM/VRAM before even a tiny world is drawn.
        # Touch only the temporary scene, never the user's render settings.
        if hasattr(self.scene, "eevee") and hasattr(
            self.scene.eevee, "shadow_pool_size"
        ):
            self.scene.eevee.shadow_pool_size = "16"
        self.window.scene = self.scene
        space = self.area.spaces.active
        space.show_region_ui = True
        space.show_region_toolbar = False
        space.overlay.show_floor = False
        space.overlay.show_text = False
        space.overlay.show_cursor = False
        space.overlay.show_axis_x = space.overlay.show_axis_y = False
        self.configure_resources()
        self.configure_shading(space)
        space.shading.light = "STUDIO"
        space.shading.background_type = "VIEWPORT"
        space.shading.background_color = (0.035, 0.045, 0.065)
        space.clip_end = 10000
        rv = space.region_3d
        # World-space yaw BEFORE local pitch: the previous order rolled Z-up.
        rv.view_rotation = Quaternion((0, 0, 1), radians(35)) @ Quaternion(
            (1, 0, 0), radians(55)
        )
        rv.view_distance = 110
        rv.view_location = (0, 0, 0)
        rv.view_perspective = "PERSP"
        for i, color in enumerate(COLORS):
            mat = bpy.data.materials.new("MCenv Preview Color %02d" % i)
            mat.diffuse_color = color
            self.materials.append(mat)
        self.s.preview_x, self.s.preview_y, self.s.preview_z = self.origin
        x, y, z = self.origin
        for key, value in zip(
            _BOUND_KEYS,
            (x - 8, max(-2048, y - 16), z - 8, x + 7, min(2047, y + 16), z + 7),
        ):
            setattr(self.s, key, value)
        self.start_loading()
        self.update_box()
        self.hud = bpy.types.SpaceView3D.draw_handler_add(
            self.draw_hud, (), "WINDOW", "POST_PIXEL"
        )
        self.box_handler = bpy.types.SpaceView3D.draw_handler_add(
            self.draw_box, (), "WINDOW", "POST_VIEW"
        )
        self.pump_callback = self.pump
        bpy.app.timers.register(self.pump_callback, first_interval=0.05)

    def configure_shading(self, space):
        # Workbench cannot render per-pixel alpha or layered/tinted Java models.
        # Old SOLID preferences migrate to a faithful material preview, not a
        # silently broken approximation. Colored proxies remain genuine SOLID.
        space.shading.type = "MATERIAL" if self.resources else "SOLID"
        space.shading.color_type = "TEXTURE" if self.resources else "MATERIAL"
        space.shading.use_scene_world = False
        space.shading.use_scene_lights = False

    def configure_resources(self):
        from .world_import import open_resources

        config = (
            self.s.resources,
            self.s.texture_pack,
            self.s.preview_textures,
            self.s.registry_report,
            self.s.definitions_revision,
        )
        if config == self.resource_config:
            return
        self.resource_config = config
        if self.resources:
            self.resources.close()
        self.resources = None
        self.resource_warning = ""
        for mat in list(self.material_cache.values()):
            if not mat.users:
                self.materials.remove(mat)
                bpy.data.materials.remove(mat)
        self.material_cache.clear()
        for image in list(self.images):
            if not image.users:
                bpy.data.images.remove(image)
                self.images.remove(image)
        self.image_cache.clear()
        self.missing_textures.clear()
        # A stale JAR path must not prevent the world browser from opening.
        if self.s.resources and self.s.preview_textures:
            try:
                self.resources = open_resources(self.s, info=self.reader.info)
                from .world_import import sync_native_tints

                sync_native_tints(self.source)
            except Exception as exc:
                self.resources = None
                self.resource_warning = "Resources: %s; using colored preview" % exc

    def material(self, texture, state, tint):
        # Reuse the original importer's resource/material pipeline, but own all
        # preview datablocks. The source scene is only a tint-driver target.
        from .world_import import ImportSession
        from types import SimpleNamespace

        adapter = SimpleNamespace(
            scene=self.source,
            resources=self.resources,
            materials=self.materials,
            images=self.images,
            material_cache=self.material_cache,
            image_cache=self.image_cache,
            missing_textures=self.missing_textures,
        )
        return ImportSession.material(adapter, texture, state, tint)

    def start_loading(self):
        self.iterator = None  # Release any suspended partial payload before reload.
        self.contour_iterator = None
        self.contour_batch = None
        self.contour_key = None
        self.contents_iterator = None
        self.contents_key = None
        for obj in list(self.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in list(self.meshes):
            if not mesh.users:
                bpy.data.meshes.remove(mesh)
        self.objects.clear()
        self.meshes.clear()
        self.configure_resources()
        if self.area:
            self.configure_shading(self.area.spaces.active)
        self.reader.cache.clear()
        self.loaded = self.faces = 0
        self.truncated = False
        self.proxy_chunks.clear()
        self.errors.clear()
        if self.resource_warning:
            self.errors.append(self.resource_warning)
        self.corner = None
        self.s.preview_selecting = False
        self.iterator = self.generate()
        self.s.status = "Loading preview (save is read-only)..."

    def generate(self):
        s = self.s
        low, high = s.preview_low, s.preview_high
        if low > high:
            raise WorldError("Preview Min Y must be <= Max Y")
        chunk_coords = chunk_order(s.preview_x, s.preview_z, s.preview_radius)
        # Reserve a fair share for EVERY chunk. Never spend the entire budget
        # halfway down the nearest chunk, then silently omit the rest of the map.
        budget = max(256, s.preview_face_limit // len(chunk_coords))
        for cx, cz in chunk_coords:
            try:
                payload = None
                for part in preview_chunk(
                    self.reader, cx, cz, self.origin, low, high, budget, self.resources
                ):
                    if part is not None:
                        payload = part
                    yield
                verts, faces, colors, clipped = payload
                textured = bool(self.resources)
                if clipped:
                    self.truncated = True
                    self.proxy_chunks.append((cx, cz))
                    del payload, verts, faces, colors
                    for part in preview_surface(
                        self.reader, cx, cz, self.origin, low, high, budget
                    ):
                        if part is not None:
                            verts, faces, colors, _ = part
                        yield
                    textured = False
                if faces:
                    mesh = bpy.data.meshes.new("MCenv preview chunk")
                    self.meshes.append(mesh)
                    mesh.from_pydata(verts, [], faces)
                    if textured:
                        slots, indices, uv_coords = {}, [], []
                        for texture, state, tint, uv in colors:
                            mat = self.material(texture, state, tint)
                            if mat.name not in slots:
                                slots[mat.name] = len(slots)
                                mesh.materials.append(mat)
                            indices.append(slots[mat.name])
                            uv_coords.extend(v for pair in uv for v in pair)
                        mesh.polygons.foreach_set("material_index", indices)
                        layer = mesh.uv_layers.new(name="UVMap")
                        layer.data.foreach_set("uv", uv_coords)
                    else:
                        for mat in self.materials[: len(COLORS)]:
                            mesh.materials.append(mat)
                        mesh.polygons.foreach_set("material_index", colors)
                    mesh.update()
                    obj = bpy.data.objects.new("Preview %d,%d" % (cx, cz), mesh)
                    self.objects.append(obj)
                    self.scene.collection.objects.link(obj)
                    obj["mcenv_surface_proxy"] = clipped
                    self.faces += len(faces)
                yield
            except (OSError, ValueError, zlib.error) as exc:
                self.errors.append(
                    "Chunk %d,%d: %s\n%s" % (cx, cz, exc, traceback.format_exc())
                )
            self.loaded += 1
            s.status = "Preview %d/%d chunks | %d faces" % (
                self.loaded,
                len(chunk_coords),
                self.faces,
            )
            yield
        suffix = (
            (
                " | %d SURFACE PROXIES: raise budget / reduce radius or Y range"
                % len(self.proxy_chunks)
            )
            if self.truncated
            else ""
        )
        if self.errors:
            suffix += " | %d warnings (see report)" % len(self.errors)
        if not self.faces:
            suffix += " | No blocks here: change center / dimension / Y range"
        if self.missing_textures:
            suffix += " | %d missing textures" % len(self.missing_textures)
        s.status = "Preview ready: %d faces%s" % (self.faces, suffix)
        if self.resources and self.resources.warnings:
            self.errors.extend(sorted(self.resources.warnings))
        if (
            self.errors
            or self.proxy_chunks
            or self.missing_textures
            or (self.resources and self.resources.missing)
        ):
            from .world_import import make_report

            lines = list(self.errors)
            lines.extend(
                "Surface-only approximate proxy at chunk %d,%d (budget reached; caves are NOT shown)"
                % c
                for c in self.proxy_chunks
            )
            lines.extend("Missing texture: " + t for t in sorted(self.missing_textures))
            if self.resources:
                lines.extend(
                    "Missing/unsupported model: " + t
                    for t in sorted(self.resources.missing)
                )
            make_report("MCenv preview diagnostics", lines)

    def pump(self):
        """Run work independent of keyboard focus and window event delivery."""
        if self.closed:
            return None
        try:
            if self.window not in list(self.wm.windows):
                self.close(False)
                return None
            with bpy.context.temp_override(
                window=self.window, area=self.area, region=region_for(self.area)
            ):
                # Panels are populated only after the new window's first draw.
                if self.sidebar_attempts < 10:
                    self.sidebar_attempts += 1
                    sidebar = next(
                        (r for r in self.area.regions if r.type == "UI"), None
                    )
                    if sidebar and hasattr(sidebar, "active_panel_category"):
                        try:
                            sidebar.active_panel_category = "MCenv"
                            self.sidebar_attempts = 10
                        except (RuntimeError, TypeError):
                            pass
                self.process_action()
                if not self.closed:
                    self.tick()
        except Exception as exc:
            # Bad data / GPU failure must not immediately destroy the chooser.
            self.iterator = None
            if not self.preview_failure:
                self.preview_failure = True
                show_error(
                    "Preview paused (adjust settings and Reload)", exc, self.source
                )
        return None if self.closed else 0.03

    def process_action(self):
        action, self.action = self.action, ""
        if action == "CANCEL":
            self.close(False)
        elif action == "IMPORT":
            bounds = tuple(getattr(self.s, k) for k in _BOUND_KEYS)
            spans = [bounds[i + 3] - bounds[i] + 1 for i in range(3)]
            chunks = (self.s.max_x // 16 - self.s.min_x // 16 + 1) * (
                self.s.max_z // 16 - self.s.min_z // 16 + 1
            )
            if (
                min(spans) <= 0
                or spans[0] * spans[1] * spans[2] > 4000000
                or chunks > 4096
            ):
                self.s.status = "Invalid/too large box: Min <= Max, <=4 million cells and <=4096 chunks."
            else:
                self.close(True)
        elif action == "RESET":
            rv = self.area.spaces.active.region_3d
            rv.view_rotation = Quaternion((0, 0, 1), radians(35)) @ Quaternion(
                (1, 0, 0), radians(55)
            )
            rv.view_perspective = "PERSP"
        elif action in {"RELOAD", "VIEW", "SPAWN", "PLAYER", "RESPAWN"}:
            if action == "VIEW":
                v = self.area.spaces.active.region_3d.view_location
                self.s.preview_x, self.s.preview_y, self.s.preview_z = picked_block(
                    v, (0, 0, 0), self.origin
                )
            elif action in {"SPAWN", "PLAYER", "RESPAWN"}:
                from .preview_data import anchor_position, centered_bounds

                try:
                    point = anchor_position(self.reader.info, self.s.dimension, action)
                except (ValueError, TypeError) as exc:
                    self.s.status = str(exc)
                    return
                self.s.preview_x, self.s.preview_y, self.s.preview_z = point
                bounds = centered_bounds(
                    tuple(getattr(self.s, k) for k in _BOUND_KEYS), point
                )
                for key, value in zip(_BOUND_KEYS, bounds):
                    setattr(self.s, key, value)
                self.update_box()
            self.preview_failure = False
            self.start_loading()
            self.area.spaces.active.region_3d.view_location = Vector(
                blender_position(
                    (self.s.preview_x, self.s.preview_y, self.s.preview_z), self.origin
                )
            )
        elif action == "SELECT":
            self.corner = None
            self.s.preview_selecting = True
            self.s.status = (
                "Click two opposite blocks; drag colored face handles to resize XYZ."
            )
        elif action == "FRAME":
            a = (self.s.min_x, self.s.min_y, self.s.min_z)
            b = (self.s.max_x + 1, self.s.max_y + 1, self.s.max_z + 1)
            rv = self.area.spaces.active.region_3d
            rv.view_location = Vector(
                blender_position(
                    tuple((a[i] + b[i]) / 2 for i in range(3)), self.origin
                )
            )
            rv.view_distance = max(12, max(b[i] - a[i] for i in range(3)) * 2)
        elif action == "TOP":
            rv = self.area.spaces.active.region_3d
            rv.view_rotation = Quaternion((1, 0, 0, 0))
            rv.view_perspective = "ORTHO"

    def tick(self):
        if self.iterator is not None:
            until = time.monotonic() + 0.012
            try:
                while time.monotonic() < until:
                    next(self.iterator)
            except StopIteration:
                self.iterator = None
        self.update_box()
        self.update_selection_details()
        self.area.tag_redraw()

    def update_selection_details(self):
        from .world_import import selection_signature, selection_items_steps
        signature = selection_signature(self.s)
        if signature != self.contents_key:
            self.contents_key = signature
            self.contents_iterator = None
            self.contents_failed = None
            self.selection_changed_at = time.monotonic()
            self.s.selection_status = "Waiting for selection..."
        if time.monotonic() - self.selection_changed_at < 0.20:
            return  # Debounce handle drags / numeric edits.
        if (self.contents_iterator is None and self.s.selection_scanned != signature
                and self.contents_failed != signature):
            self.contents_iterator = selection_items_steps(self.s, self.reader)
        if self.contents_iterator is not None:
            try:
                until = time.monotonic() + 0.006
                while time.monotonic() < until:
                    next(self.contents_iterator)
            except StopIteration:
                self.contents_iterator = None
            except (OSError, ValueError) as exc:
                self.contents_iterator = None
                self.s.selection_status = "Contents: " + str(exc)
                # Do not repeatedly restart a failed scan every frame.
                self.contents_failed = signature
                self.s.selection_items.clear()
        # Build from the real preview surfaces, not a projection onto flat Y.
        # Wait for chunk loading, then process in small cancellable slices.
        key = (self.last_bounds, self.loaded, self.faces)
        if self.iterator is None and key != self.contour_key:
            self.contour_key = key
            self.contour_batch = None
            self.contour_iterator = self.surface_contours()
        if self.contour_iterator is not None:
            try:
                until = time.monotonic() + 0.006
                while time.monotonic() < until:
                    next(self.contour_iterator)
            except StopIteration:
                self.contour_iterator = None

    def surface_contours(self):
        from .selection_data import polygon_box_segments, dashed_segment
        bounds = self.last_bounds
        corners = [blender_position(bounds[:3], self.origin),
                   blender_position(tuple(v + 1 for v in bounds[3:]), self.origin)]
        low = tuple(min(p[i] for p in corners) for i in range(3))
        high = tuple(max(p[i] for p in corners) for i in range(3))
        segments, seen, processed = [], set(), 0
        for obj in self.objects:
            mesh = obj.data
            # Preview chunk vertices already use the shared preview origin.
            for polygon in mesh.polygons:
                points = [tuple(mesh.vertices[i].co) for i in polygon.vertices]
                # Reject interior faces before the more expensive plane tests.
                if any(min(p[i] for p in points) <= low[i] + 1e-6
                       or max(p[i] for p in points) >= high[i] - 1e-6 for i in range(3)):
                    for a, b in polygon_box_segments(points, low, high):
                        key = tuple(sorted((a, b)))
                        if key in seen:
                            continue
                        seen.add(key)
                        # Tiny outward normal bias avoids z-fighting while
                        # depth testing still hides contours behind terrain.
                        normal = polygon.normal
                        for start, end in dashed_segment(a, b):
                            segments.extend(tuple(p[i] + normal[i] * 0.012 for i in range(3))
                                            for p in (start, end))
                processed += 1
                if processed % 128 == 0:
                    yield
        if segments and self.box_shader:
            self.contour_batch = batch_for_shader(self.box_shader, "LINES", {"pos": segments})

    def update_box(self):
        bounds = tuple(getattr(self.s, k) for k in _BOUND_KEYS)
        if bounds == self.last_bounds:
            return
        self.last_bounds = bounds
        self.contour_iterator = None
        self.contour_batch = None
        self.contour_key = None
        a, b = bounds[:3], tuple(n + 1 for n in bounds[3:])
        center = [(a[i] + b[i]) / 2 for i in range(3)]
        self.handles = []
        for axis in range(3):
            for side in range(2):
                point = list(center)
                point[axis] = (a, b)[side][axis]
                self.handles.append(
                    (axis, side, Vector(blender_position(point, self.origin)))
                )
        points = [
            blender_position((x, y, z), self.origin)
            for x in (a[0], b[0])
            for y in (a[1], b[1])
            for z in (a[2], b[2])
        ]
        edges = [(i, i ^ bit) for i in range(8) for bit in (1, 2, 4) if i < i ^ bit]
        if self.box:
            mesh = self.box.data
            mesh.clear_geometry()
            mesh.from_pydata(points, edges, [])
            mesh.update()
        else:
            mesh = bpy.data.meshes.new("MCenv selection box")
            mesh.from_pydata(points, edges, [])
            self.box = bpy.data.objects.new("Selection (inclusive Minecraft XYZ)", mesh)
            self.scene.collection.objects.link(self.box)
            self.box.show_in_front = True
            self.box.display_type = "WIRE"
            self.box.color = (1, 0.55, 0.05, 1)
            self.box.hide_select = True
            self.box.hide_viewport = True
        if self.box_shader is None:
            self.box_shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        self.box_batch = batch_for_shader(
            self.box_shader, "LINES", {"pos": points}, indices=edges
        )
        # Six translucent panels form a volume silhouette without inserting
        # geometry into the preview scene or intercepting block ray picking.
        panels = (
            (0, 1, 3, 2),
            (4, 6, 7, 5),
            (0, 4, 5, 1),
            (2, 3, 7, 6),
            (0, 2, 6, 4),
            (1, 5, 7, 3),
        )
        triangles = [(p[0], p[1], p[2]) for p in panels] + [
            (p[0], p[2], p[3]) for p in panels
        ]
        self.box_fill_batch = batch_for_shader(
            self.box_shader, "TRIS", {"pos": points}, indices=triangles
        )

    def draw_box(self):
        if (
            self.closed
            or bpy.context.window != self.window
            or bpy.context.area != self.area
        ):
            return
        if not self.box_batch or not self.box_shader:
            return
        old_depth = gpu.state.depth_test_get()
        old_blend = gpu.state.blend_get()
        old_width = gpu.state.line_width_get()
        old_mask = gpu.state.depth_mask_get()
        try:
            gpu.state.depth_test_set("NONE")
            gpu.state.depth_mask_set(False)
            gpu.state.blend_set("ALPHA")
            gpu.state.line_width_set(2.0)
            self.box_shader.bind()
            if self.box_fill_batch:
                # Two panels usually overlap: 2.5% each gives a very faint
                # ~5% warm amber wash, including selected terrain behind faces.
                self.box_shader.uniform_float("color", (1, 0.63, 0.16, 0.025))
                self.box_fill_batch.draw(self.box_shader)
            self.box_shader.uniform_float("color", (1, 0.55, 0.06, 1))
            self.box_batch.draw(self.box_shader)
            if self.contour_batch:
                gpu.state.depth_test_set("LESS_EQUAL")
                gpu.state.line_width_set(3.0)
                self.box_shader.uniform_float("color", (1.0, 0.92, 0.72, 1.0))
                self.contour_batch.draw(self.box_shader)
        finally:
            gpu.state.depth_test_set(old_depth)
            gpu.state.depth_mask_set(old_mask)
            gpu.state.blend_set(old_blend)
            gpu.state.line_width_set(old_width)

    def pick(self, context, event):
        region = region_for(self.area)
        coord = (event.mouse_x - region.x, event.mouse_y - region.y)
        rv = self.area.spaces.active.region_3d
        ray = view3d_utils.region_2d_to_vector_3d(region, rv, coord)
        start = view3d_utils.region_2d_to_origin_3d(region, rv, coord)
        context.view_layer.update()
        hit, loc, normal, _, obj, _ = self.scene.ray_cast(
            context.evaluated_depsgraph_get(), start, ray
        )
        if not hit or obj not in self.objects:
            self.s.status = (
                "No block under cursor. Orbit the view or reload another center."
            )
            return
        pos = picked_block(loc, normal, self.origin)
        if self.corner is None:
            self.corner = pos
            self.s.status = "First corner %s. Click the opposite block (XYZ)." % (pos,)
            bounds = selection_bounds(pos, pos)
        else:
            bounds = selection_bounds(self.corner, pos)
            self.corner = None
            self.s.preview_selecting = False
            self.s.status = "3D box selected. Adjust Min/Max Y for underground depth; Enter to import."
        for k, v in zip(_BOUND_KEYS, bounds):
            setattr(self.s, k, v)
        self.update_box()

    def handle_at(self, event):
        region, rv = region_for(self.area), self.area.spaces.active.region_3d
        mouse = Vector((event.mouse_x - region.x, event.mouse_y - region.y))
        candidates = []
        for axis, side, point in self.handles:
            xy = view3d_utils.location_3d_to_region_2d(region, rv, point)
            if xy is not None and (xy - mouse).length <= 14:
                candidates.append(((xy - mouse).length, axis, side, point))
        return min(candidates, key=lambda h: h[0]) if candidates else None

    def begin_drag(self, event):
        handle = self.handle_at(event)
        if handle is None:
            return False
        _, axis, side, point = handle
        region, rv = region_for(self.area), self.area.spaces.active.region_3d
        # Project the Minecraft axis to screen space. Stable in perspective and
        # orthographic views; edge-on axes are intentionally not draggable.
        unit = Vector(
            blender_position(tuple(int(i == axis) for i in range(3)), (0, 0, 0))
        )
        xy = view3d_utils.location_3d_to_region_2d(region, rv, point)
        end = view3d_utils.location_3d_to_region_2d(region, rv, point + unit)
        if xy is None or end is None or (end - xy).length < 0.2:
            return False
        key = ("min_" if side == 0 else "max_") + "xyz"[axis]
        self.drag = (
            key,
            getattr(self.s, key),
            Vector((event.mouse_x, event.mouse_y)),
            end - xy,
        )
        self.s.preview_selecting = False
        return True

    def drag_to(self, event):
        key, original, start, direction = self.drag
        delta = Vector((event.mouse_x, event.mouse_y)) - start
        value = original + round(delta.dot(direction) / direction.length_squared)
        axis = key[-1]
        value = (
            min(value, getattr(self.s, "max_" + axis))
            if key.startswith("min")
            else max(value, getattr(self.s, "min_" + axis))
        )
        setattr(self.s, key, value)
        self.s.status = "Resize %s = %d (Minecraft coordinates)" % (key, value)
        self.update_box()

    def draw_hud(self):
        if (
            self.closed
            or bpy.context.window != self.window
            or bpy.context.area != self.area
        ):
            return
        region, rv = region_for(self.area), self.area.spaces.active.region_3d
        colors = ((1, 0.35, 0.3, 1), (0.35, 1, 0.4, 1), (0.35, 0.65, 1, 1))
        for axis, side, point in self.handles:
            xy = view3d_utils.location_3d_to_region_2d(region, rv, point)
            if xy is not None:
                blf.size(0, 20)
                blf.color(0, *colors[axis])
                blf.position(0, xy.x - 7, xy.y - 7, 0)
                blf.draw(0, "+")
                blf.size(0, 11)
                blf.position(0, xy.x + 8, xy.y, 0)
                blf.draw(0, ("Min " if side == 0 else "Max ") + "XYZ"[axis])
        lines = [
            "MCenv | "
            + str(self.reader.info.get("LevelName", self.reader.folder.name))
            + " | N > MCenv: selection settings",
            "S: two corners | drag + handles: resize XYZ | MMB: orbit | Shift+MMB: pan | wheel: zoom",
            "Ctrl+wheel: Min Y | Alt+wheel: Max Y | P: load at view | Enter: import | Esc: cancel",
            self.s.status,
        ]
        if self.s.preview_selecting:
            lines.append(
                "SELECT: click first corner"
                if self.corner is None
                else "SELECT: click opposite corner"
            )
        blf.size(0, 14)
        blf.enable(0, blf.SHADOW)
        blf.shadow(0, 5, 0, 0, 0, 1)
        blf.shadow_offset(0, 1, -1)
        for i, line in enumerate(lines):
            blf.position(0, 20, 28 + (len(lines) - 1 - i) * 23, 0)
            blf.color(0, 1, 0.85, 0.4, 1) if i == 4 else blf.color(0, 0.93, 0.95, 1, 1)
            blf.draw(0, line)
        blf.disable(0, blf.SHADOW)

    def close(self, confirmed=False):
        if self.closed:
            return
        global _PREVIEW
        self.closed = True
        self.iterator = None
        self.contour_iterator = None
        self.contents_iterator = None
        self.contour_batch = None
        # A running callback returns None itself; unregister only outside it.
        if self.pump_callback and bpy.app.timers.is_registered(self.pump_callback):
            bpy.app.timers.unregister(self.pump_callback)
        self.pump_callback = None
        if self.hud:
            bpy.types.SpaceView3D.draw_handler_remove(self.hud, "WINDOW")
            self.hud = None
        if self.box_handler:
            bpy.types.SpaceView3D.draw_handler_remove(self.box_handler, "WINDOW")
            self.box_handler = None
        self.box_batch = self.box_fill_batch = self.box_shader = None
        try:
            if self.area:
                self.area.header_text_set(None)
        except ReferenceError:
            pass
        self.s.preview_selecting = False
        if not confirmed:
            for k, v in zip(_BOUND_KEYS, self.original_bounds):
                setattr(self.s, k, v)
            self.s.status = (
                "Preview cancelled. Original selection restored; scene unchanged."
            )
        try:
            if self.window and self.scene and self.window.scene == self.scene:
                self.window.scene = self.source
        except ReferenceError:
            pass
        if self.box:
            mesh = self.box.data
            bpy.data.objects.remove(self.box, do_unlink=True)
            bpy.data.meshes.remove(mesh)
        for obj in self.objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for mesh in self.meshes:
            if not mesh.users:
                bpy.data.meshes.remove(mesh)
        for mat in self.materials:
            if not mat.users:
                bpy.data.materials.remove(mat)
        for image in self.images:
            if not image.users:
                bpy.data.images.remove(image)
        if self.resources:
            self.resources.close()
        if self.scene:
            bpy.data.scenes.remove(self.scene)
        self.reader.cache.clear()
        _PREVIEW = None
        window, wm = self.window, self.wm
        main_window, main_area = self.main_window, self.main_area

        def finish():
            try:
                if window and window in list(wm.windows):
                    with bpy.context.temp_override(window=window):
                        bpy.ops.wm.window_close()
                if confirmed and main_window in list(wm.windows):
                    area = (
                        main_area
                        if main_area in list(main_window.screen.areas)
                        else next(
                            (
                                a
                                for a in main_window.screen.areas
                                if a.type == "VIEW_3D"
                            ),
                            None,
                        )
                    )
                    if area:
                        with bpy.context.temp_override(
                            window=main_window, area=area, region=region_for(area)
                        ):
                            bpy.ops.mcenv.import_world(
                                "EXEC_DEFAULT", interactive_import=True
                            )
            except Exception as exc:
                show_error("Could not finish world import", exc, self.source)
            return None

        bpy.app.timers.register(finish, first_interval=0.05)


def open_preview(context):
    global _PREVIEW
    from .world_import import selected_path, _ACTIVE

    if _PREVIEW or _ACTIVE:
        raise WorldError("Another world preview/import is already running")
    if bpy.app.background:
        raise WorldError("The 3D preview needs a Blender window")
    if not context.area or context.area.type != "VIEW_3D":
        raise WorldError("Open Import World from the MCenv sidebar in a 3D View")
    s = context.scene.mcenv_world
    reader = WorldReader(selected_path(s), s.dimension)
    autodetect_resources(s, reader.info)
    _PREVIEW = PreviewSession(context, reader)
    _PREVIEW.setup()
    with bpy.context.temp_override(
        window=_PREVIEW.window, area=_PREVIEW.area, region=region_for(_PREVIEW.area)
    ):
        bpy.ops.mcenv.preview_navigation("INVOKE_DEFAULT")


class MCENV_OT_preview_navigation(bpy.types.Operator):
    bl_idname = "mcenv.preview_navigation"
    bl_label = "World Preview Controls"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        self.session = _PREVIEW
        if self.session is None:
            return {"CANCELLED"}
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        p = self.session
        if p.closed:
            return {"CANCELLED"}
        try:
            if p.window not in list(context.window_manager.windows):
                p.close(False)
                return {"CANCELLED"}
            if event.type == "TIMER":
                return {"PASS_THROUGH"}
            # Never consume fields, buttons, or keyboard input in the sidebar.
            region = region_for(p.area)
            inside = (
                region.x <= event.mouse_x < region.x + region.width
                and region.y <= event.mouse_y < region.y + region.height
            )
            if not inside:
                return {"PASS_THROUGH"}
            if p.drag:
                if event.type == "MOUSEMOVE":
                    p.drag_to(event)
                elif event.type == "LEFTMOUSE" and event.value == "RELEASE":
                    p.drag = None
                elif event.type == "ESC" and event.value == "PRESS":
                    key, original, _, _ = p.drag
                    setattr(p.s, key, original)
                    p.drag = None
                    p.update_box()
                return {"RUNNING_MODAL"}
            if (
                event.type == "LEFTMOUSE"
                and event.value == "PRESS"
                and not p.s.preview_selecting
            ):
                if p.begin_drag(event):
                    return {"RUNNING_MODAL"}
            if event.type == "ESC" and event.value == "PRESS":
                p.close(False)
                return {"CANCELLED"}
            if event.type in {"RET", "NUMPAD_ENTER"} and event.value == "PRESS":
                p.action = "IMPORT"
                return {"RUNNING_MODAL"}
            if (
                event.type in {"S", "P"}
                and event.value == "PRESS"
                and not (event.ctrl or event.alt or event.shift)
            ):
                p.action = "SELECT" if event.type == "S" else "VIEW"
                return {"RUNNING_MODAL"}
            if event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"} and (
                event.ctrl or event.alt
            ):
                key = "min_y" if event.ctrl else "max_y"
                setattr(
                    p.s,
                    key,
                    getattr(p.s, key) + (1 if event.type == "WHEELUPMOUSE" else -1),
                )
                p.update_box()
                return {"RUNNING_MODAL"}
            if event.type == "LEFTMOUSE" and p.s.preview_selecting:
                if event.value == "PRESS":
                    p.pick(context, event)
                return {"RUNNING_MODAL"}
        except Exception as exc:
            self.report({"ERROR"}, "Preview stopped: " + str(exc))
            traceback.print_exc()
            p.drag = None
            p.s.status = "Preview input error: %s. See MCenv Import Report." % exc
            show_error("Preview input error", exc, p.source)
            return {"RUNNING_MODAL"}
        return {"PASS_THROUGH"}

    def cancel(self, context):
        if not self.session.closed:
            self.session.close(False)


class MCENV_OT_preview_action(bpy.types.Operator):
    bl_idname = "mcenv.preview_action"
    bl_label = "Preview Action"
    bl_options = {"INTERNAL"}
    action: EnumProperty(
        items=[
            (s, s, "")
            for s in (
                "SELECT",
                "RELOAD",
                "VIEW",
                "SPAWN",
                "PLAYER",
                "RESPAWN",
                "IMPORT",
                "CANCEL",
                "FRAME",
                "TOP",
                "RESET",
            )
        ]
    )

    def execute(self, context):
        if not _PREVIEW:
            return {"CANCELLED"}
        _PREVIEW.action = self.action
        return {"FINISHED"}


def action_button(layout, action, text, icon="NONE"):
    op = layout.operator("mcenv.preview_action", text=text, icon=icon)
    op.action = action


def draw_preview_header(self, context):
    if not preview_scene(context) or _PREVIEW is None:
        return
    row = self.layout.row(align=True)
    action_button(row, "SELECT", "Select area", "RESTRICT_SELECT_OFF")
    action_button(row, "IMPORT", "Import selection", "IMPORT")
    action_button(row, "CANCEL", "", "CANCEL")


class MCENV_PT_world_preview(bpy.types.Panel):
    bl_label = "World Selection"
    bl_idname = "MCENV_PT_world_preview"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCenv"
    bl_order = -10

    @classmethod
    def poll(cls, context):
        return preview_scene(context) and _PREVIEW is not None

    def draw(self, context):
        p = _PREVIEW
        s = p.s
        from .world_import import (
            panel_body,
            draw_bounds,
            draw_resource_settings,
            draw_geometry_settings,
            draw_selection_items,
        )
        from .ui import status_lines

        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.label(
            text=str(p.reader.info.get("LevelName", p.reader.folder.name)), icon="WORLD"
        )
        action_button(layout, "SELECT", "Select Two Corners (S)", "RESTRICT_SELECT_OFF")
        row = layout.row(align=True)
        action_button(row, "FRAME", "Frame", "VIEWZOOM")
        action_button(row, "TOP", "Top", "AXIS_TOP")
        action_button(row, "RESET", "Reset", "FILE_REFRESH")
        body = panel_body(layout, "mcenv_preview_bounds", "Selection Bounds")
        if body is not None:
            draw_bounds(body, s)
            spans = [getattr(s, "max_" + a) - getattr(s, "min_" + a) + 1 for a in "xyz"]
            body.label(text="%d × %d × %d blocks" % tuple(spans))
            body.label(text="%s cells" % format(spans[0] * spans[1] * spans[2], ","))
        body = panel_body(layout, "mcenv_preview_resources", "Models & Textures", True)
        if body is not None:
            draw_resource_settings(body, s)
            body.label(text="Reload preview after resource changes.", icon="INFO")
        body = panel_body(layout, "mcenv_preview_geometry", "Geometry & Limits")
        if body is not None:
            draw_geometry_settings(body, s)
        draw_selection_items(layout, s)
        layout.separator()
        action_button(layout, "IMPORT", "Import Selection", "IMPORT")
        action_button(layout, "CANCEL", "Cancel Preview", "CANCEL")
        body = panel_body(layout, "mcenv_preview_explore", "Explore Saved Chunks", True)
        if body is not None:
            for axis in "xyz":
                body.prop(s, "preview_" + axis)
            body.prop(s, "preview_low")
            body.prop(s, "preview_high")
            body.prop(s, "preview_radius")
            body.prop(s, "preview_face_limit")
            body.prop(s, "preview_textures")
            action_button(body, "RELOAD", "Reload at Coordinates", "FILE_REFRESH")
            action_button(body, "VIEW", "Load around View (P)", "VIEW_PAN")
            action_button(body, "PLAYER", "Center on Player")
            action_button(body, "SPAWN", "Center on World Spawn")
            action_button(body, "RESPAWN", "Center on Respawn")
            if p.reader.info.get("_mcenv_player_source"):
                status_lines(body, p.reader.info["_mcenv_player_source"])
        if p.proxy_chunks:
            layout.label(text="Surface proxies: details omitted!", icon="ERROR")
        layout.separator()
        status_lines(layout, s.status)


@persistent
def stop_preview(_unused=None):
    if _PREVIEW:
        _PREVIEW.close(False)


def watch_window():
    if _PREVIEW:
        try:
            if _PREVIEW.window not in list(_PREVIEW.wm.windows):
                _PREVIEW.close(False)
        except ReferenceError:
            _PREVIEW.close(False)
    return 0.5


CLASSES = (
    MCENV_OT_world_browser,
    MCENV_OT_preview_navigation,
    MCENV_OT_preview_action,
    MCENV_PT_world_preview,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_HT_header.append(draw_preview_header)
    bpy.app.handlers.save_pre.append(stop_preview)
    bpy.app.handlers.load_pre.append(stop_preview)
    bpy.app.timers.register(watch_window, first_interval=0.5, persistent=True)


def unregister():
    stop_preview()
    bpy.types.VIEW3D_HT_header.remove(draw_preview_header)
    if bpy.app.timers.is_registered(watch_window):
        bpy.app.timers.unregister(watch_window)
    for handlers in (bpy.app.handlers.save_pre, bpy.app.handlers.load_pre):
        if stop_preview in handlers:
            handlers.remove(stop_preview)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
