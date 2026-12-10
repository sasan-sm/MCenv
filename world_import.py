# SPDX-License-Identifier: GPL-3.0-or-later
"""MCenv world workflow: Blender adapter, cancellable import and sidebar.

World decoding and model resolution deliberately live in separate modules.
Later particles/entities can consume state keys without changing this UI.
"""

from pathlib import Path
import json
import zipfile
import time
import traceback

import bpy
from bpy.props import (
    StringProperty,
    IntProperty,
    BoolProperty,
    EnumProperty,
    CollectionProperty,
    PointerProperty,
    FloatVectorProperty,
)
from bpy_extras.io_utils import ImportHelper

from .world_data import (
    WorldReader,
    WorldError,
    minecraft_home,
    list_worlds,
    AIR,
    find_client_jar,
    client_version,
    version_key,
)
from .world_models import (
    Resources,
    DIRECTIONS,
    blender_position,
    material_key,
    block_group_key,
)

_ACTIVE = None
_CONTENTS_TIMER = None


class MCENV_WorldEntry(bpy.types.PropertyGroup):
    path: StringProperty()
    label: StringProperty()
    error: StringProperty()


def selection_source(s):
    try:
        path = str(selected_path(s))
    except WorldError:
        path = ""
    return json.dumps([path, s.dimension])


def selection_signature(s):
    from .selection_data import BOUND_KEYS
    return json.dumps([selection_source(s), [getattr(s, k) for k in BOUND_KEYS]])


def excluded_ids(s):
    if s.selection_source != selection_source(s):
        return set()
    try:
        return set(json.loads(s.selection_excluded))
    except (ValueError, TypeError):
        return set()


def selection_toggle(item, context):
    # id_data is the SOURCE scene even when edited in the temporary window.
    s = item.id_data.mcenv_world
    excluded = excluded_ids(s)
    if item.include:
        excluded.discard(item.block_id)
    else:
        excluded.add(item.block_id)
    s.selection_excluded = json.dumps(sorted(excluded))


def selection_items_steps(s, reader):
    """Read exact inclusive XYZ bounds, never the approximate preview meshes."""
    from .selection_data import BOUND_KEYS, component_ids
    signature = selection_signature(s)
    source = selection_source(s)
    bounds = tuple(getattr(s, k) for k in BOUND_KEYS)
    spans = [bounds[i + 3] - bounds[i] + 1 for i in range(3)]
    if min(spans) <= 0 or spans[0] * spans[1] * spans[2] > 4000000:
        raise WorldError("Selection must contain 1 to 4 million cells")
    if (bounds[3] // 16 - bounds[0] // 16 + 1) * (bounds[5] // 16 - bounds[2] // 16 + 1) > 4096:
        raise WorldError("Selection crosses more than 4096 chunks")
    counts, processed = {}, 0
    s.selection_status = "Scanning selected volume..."
    for cz in range(bounds[2] // 16, bounds[5] // 16 + 1):
        for cx in range(bounds[0] // 16, bounds[3] // 16 + 1):
            for pos, state in reader.blocks(cx, cz, bounds):
                for identifier in component_ids(state):
                    counts[identifier] = counts.get(identifier, 0) + 1
                processed += 1
                if processed % 256 == 0:
                    yield
            yield
    if signature != selection_signature(s):
        return
    excluded = excluded_ids(s)
    s.selection_source = source
    s.selection_excluded = json.dumps(sorted(excluded))
    s.selection_items.clear()
    for identifier, count in sorted(counts.items()):
        item = s.selection_items.add()
        item.block_id, item.count = identifier, count
        item.name = identifier
        item.include = identifier not in excluded
    s.selection_scanned = signature
    s.selection_status = "%d block types in selection" % len(counts)


class MCENV_SelectionItem(bpy.types.PropertyGroup):
    block_id: StringProperty()
    count: IntProperty(default=0)
    include: BoolProperty(name="Import", default=True, update=selection_toggle)


class MCENV_UL_selection_items(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.prop(item, "include", text="")
        row.label(text=item.block_id, translate=False)
        row.label(text=format(item.count, ","))

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        flags = bpy.types.UI_UL_list.filter_items_by_name(
            self.filter_name, self.bitflag_filter_item, items, "block_id"
        ) if self.filter_name else []
        return flags, []


class MCENV_OT_selection_items(bpy.types.Operator):
    bl_idname = "mcenv.selection_items"
    bl_label = "Update Import Contents"
    action: EnumProperty(items=[("SCAN", "Refresh", ""), ("ALL", "All", ""), ("NONE", "None", "")])

    def execute(self, context):
        global _CONTENTS_TIMER
        from .world_preview import settings, _PREVIEW
        s = settings(context)
        if self.action != "SCAN":
            for item in s.selection_items:
                item.include = self.action == "ALL"
            return {"FINISHED"}
        if _PREVIEW:
            s.selection_scanned = ""
            _PREVIEW.contents_key = None
            _PREVIEW.contents_failed = None
            return {"FINISHED"}
        if getattr(self.__class__, "_busy", False):
            return {"CANCELLED"}
        try:
            reader = WorldReader(selected_path(s), s.dimension)
            iterator = selection_items_steps(s, reader)
            signature = selection_signature(s)
        except (OSError, ValueError, WorldError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.__class__._busy = True

        def pump():
            try:
                if signature != selection_signature(s):
                    s.selection_status = "Selection changed; refresh contents."
                    self.__class__._busy = False
                    return None
                until = time.monotonic() + 0.010
                while time.monotonic() < until:
                    next(iterator)
            except StopIteration:
                self.__class__._busy = False
                return None
            except Exception as exc:
                s.selection_status = "Contents scan failed: " + str(exc)
                self.__class__._busy = False
                return None
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type == "VIEW_3D":
                        area.tag_redraw()
            return 0.03

        if bpy.app.background:
            try:
                for _ in iterator:
                    pass
            finally:
                self.__class__._busy = False
        else:
            _CONTENTS_TIMER = pump
            bpy.app.timers.register(pump)
        return {"FINISHED"}


class MCENV_WorldSettings(bpy.types.PropertyGroup):
    selection_items: CollectionProperty(type=MCENV_SelectionItem)
    selection_index: IntProperty(default=0)
    selection_source: StringProperty(options={"HIDDEN"})
    selection_scanned: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    selection_excluded: StringProperty(default="[]", options={"HIDDEN"})
    selection_status: StringProperty(default="Open the 3D preview or refresh to scan the selected volume.")
    saves: StringProperty(
        name="World location",
        subtype="DIR_PATH",
        default=str(minecraft_home() / "saves"),
        description="Vanilla saves, Prism/MultiMC launcher root, instances folder, or a single instance",
    )
    worlds: CollectionProperty(type=MCENV_WorldEntry)
    selected: IntProperty(default=0)
    folder: StringProperty(
        name="World folder",
        subtype="DIR_PATH",
        description="Java save containing level.dat; overrides the list when non-empty",
    )
    resources: StringProperty(
        name="Client JAR / resources",
        subtype="FILE_PATH",
        description="Local Minecraft client JAR, resource ZIP, or directory containing assets; required for real textures/models",
    )
    texture_pack: StringProperty(
        name="Texture pack ZIP / folder",
        subtype="FILE_PATH",
        description="Optional pack layered over the matching client JAR; missing assets fall back to the client",
    )
    definitions_revision: IntProperty(default=0, options={"HIDDEN", "SKIP_SAVE"})
    registry_report: StringProperty(
        name="Block definitions",
        subtype="FILE_PATH",
        description="Optional local reports/blocks.json, mcmeta summary or MCenv definitions; overrides bundled/cached defaults for this client version",
    )
    material_scope: EnumProperty(
        name="Material scope",
        default="WORLD",
        items=[
            (
                "WORLD",
                "All imported worlds",
                "Only MCenv native imported world objects in this scene",
            ),
            (
                "SELECTED",
                "Selected objects",
                "Only selected native world meshes; shared data is copied before editing",
            ),
        ],
    )
    dimension: EnumProperty(
        name="Dimension",
        items=[
            ("OVERWORLD", "Overworld", ""),
            ("NETHER", "Nether", ""),
            ("END", "The End", ""),
        ],
    )
    mode: EnumProperty(
        name="Geometry",
        default="TYPES",
        items=[
            (
                "TYPES",
                "By block ID + textures",
                "One selectable surface object per block ID and texture set across the entire selection; hidden faces removed",
            ),
            (
                "CHUNKS",
                "By chunk (legacy)",
                "One surface mesh per chunk; selection is regional, not by block type",
            ),
            (
                "BLOCKS",
                "Independent blocks",
                "Separate movable object per block; shared model meshes, no hidden-face removal",
            ),
        ],
    )
    min_x: IntProperty(name="Min X", default=0)
    max_x: IntProperty(name="Max X", default=15)
    min_y: IntProperty(name="Min Y", default=48, min=-2048, max=2047)
    max_y: IntProperty(name="Max Y", default=96, min=-2048, max=2047)
    min_z: IntProperty(name="Min Z", default=0)
    max_z: IntProperty(name="Max Z", default=15)
    surface_only: BoolProperty(
        name="Surface only (keep open caves + water)",
        default=False,
        description="Keep a one-block shell around surface-connected air and water, including open caves and seabeds. Remove sealed underground cavities and deep selection cut walls. Set Min Y below the cave floor or seabed",
    )
    visible_faces_only: BoolProperty(
        name="Visible faces only",
        default=False,
        description="Requires Surface only. Remove the back/underside of the terrain shell and side/bottom selection caps; preserve faces bordering open caves and water. Not camera-dependent; independent blocks will no longer be complete movable cubes",
    )
    center: BoolProperty(
        name="Place selection near origin",
        default=True,
        description="Preserve Minecraft coordinates as custom properties, avoid floating-point precision loss",
    )
    object_limit: IntProperty(
        name="Block object limit", default=10000, min=100, max=50000
    )
    face_limit: IntProperty(name="Face limit", default=500000, min=1000, max=2000000)
    environment: BoolProperty(
        name="Create / synchronize MCenv environment", default=False
    )
    status: StringProperty(default="Choose a world, then set a small import area.")
    preview_textures: BoolProperty(
        name="Textured model preview (uses client JAR)",
        default=True,
        description="Use local block models and textures; falls back to colored cubes without assets",
    )
    preview_shading: EnumProperty(
        name="Textured viewport",
        default="MATERIAL",
        items=[
            (
                "MATERIAL",
                "Material Preview (alpha + tint)",
                "Evaluate material shaders; requires more GPU memory",
            ),
            (
                "SOLID",
                "Textures (alpha-safe compatibility)",
                "Uses Material Preview: Workbench cannot display Minecraft cutout alpha, tint and layered textures correctly",
            ),
        ],
    )
    start_anchor: EnumProperty(
        name="Initial center",
        default="AUTO",
        items=[
            ("AUTO", "Player, otherwise world spawn", "Automatic initial location"),
            ("SPAWN", "World spawn", "Overworld spawn"),
            (
                "PLAYER",
                "Saved player position",
                "Requires saved position in selected dimension",
            ),
            ("RESPAWN", "Player respawn", "Bed / respawn anchor saved for the player"),
        ],
    )
    preview_radius: IntProperty(
        name="Preview radius (chunks)",
        default=2,
        min=1,
        max=6,
        description="Loads all (2r+1) squared chunks around the center, not the entire saved world",
    )
    preview_face_limit: IntProperty(
        name="Preview face budget",
        default=1000000,
        min=50000,
        max=2000000,
        description="Shared fairly across all requested chunks; over-budget chunks use a labeled surface proxy instead of partial vertical strips",
    )
    preview_x: IntProperty(name="Center X", default=0)
    preview_y: IntProperty(name="Center Y", default=64, min=-2048, max=2047)
    preview_z: IntProperty(name="Center Z", default=0)
    preview_low: IntProperty(name="Preview Min Y", default=-64, min=-2048, max=2047)
    preview_high: IntProperty(name="Preview Max Y", default=319, min=-2048, max=2047)
    preview_selecting: BoolProperty(default=False, options={"SKIP_SAVE"})
    tint_grass: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})
    tint_foliage: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})
    tint_water: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})
    tint_spruce: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})
    tint_birch: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})
    tint_dry_foliage: FloatVectorProperty(size=3, default=(1, 1, 1), options={"HIDDEN"})


def sync_native_tints(scene):
    """Resolve the original environment biome once, not once per block/material."""
    if not hasattr(scene, "mcenv_world") or not hasattr(scene, "mc_env"):
        return
    from .engine import biome_color

    for kind in ("grass", "foliage", "water", "spruce", "birch", "dry_foliage"):
        value = biome_color(scene.mc_env, kind.upper())
        current = getattr(scene.mcenv_world, "tint_" + kind)
        if any(abs(current[i] - value[i]) > 1e-6 for i in range(3)):
            setattr(scene.mcenv_world, "tint_" + kind, value)


class MCENV_UL_worlds(bpy.types.UIList):
    def draw_item(
        self, context, layout, data, item, icon, active_data, active_propname, index
    ):
        layout.label(text=item.label, icon="ERROR" if item.error else "WORLD_DATA")


def selected_path(settings):
    if settings.folder.strip():
        return Path(bpy.path.abspath(settings.folder)).expanduser()
    if settings.worlds and 0 <= settings.selected < len(settings.worlds):
        return Path(settings.worlds[settings.selected].path)
    raise WorldError("Select a world or choose its folder manually")


class MCENV_OT_scan_worlds(bpy.types.Operator):
    bl_idname = "mcenv.scan_worlds"
    bl_label = "Refresh saves"
    bl_description = (
        "Find Java saves in vanilla or Prism/MultiMC instances; never modify a save"
    )

    def execute(self, context):
        s = context.scene.mcenv_world
        try:
            entries = list_worlds(bpy.path.abspath(s.saves))
            s.worlds.clear()
            for path, label, error in entries:
                item = s.worlds.add()
                item.path, item.label, item.error = path, label, error
            s.selected = 0
            s.status = (
                "%d Java saves found. Manual World folder overrides the list."
                % len(entries)
            )
            self.report({"INFO"}, s.status)
            return {"FINISHED"}
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MCENV_OT_find_world_resources(bpy.types.Operator):
    bl_idname = "mcenv.find_world_resources"
    bl_label = "Find matching client JAR"
    bl_description = "Find the exact installed client JAR in vanilla versions or Prism/MultiMC shared libraries; no downloads"

    def execute(self, context):
        from .world_data import read_level

        s = context.scene.mcenv_world
        try:
            info = read_level(selected_path(s) / "level.dat")
            path = find_client_jar(selected_path(s), info, bpy.path.abspath(s.saves))
            if path is None:
                raise WorldError(
                    "Matching client JAR not found in vanilla or launcher libraries. Run this version once in your launcher, or select its client JAR manually."
                )
            s.resources = str(path)
            s.status = "Using local client: " + path.name
            self.report({"INFO"}, s.status)
            return {"FINISHED"}
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def definitions_cache():
    return Path(bpy.utils.user_resource("CONFIG")) / "mcenv" / "registries"


def open_resources(settings, pack=None, info=None):
    """Shared definitions and layering for import, preview and material rebuilds."""
    from .registry_data import load_registry, registry_filename

    base = bpy.path.abspath(settings.resources) if settings.resources else ""
    chosen = settings.texture_pack if pack is None else pack
    chosen = bpy.path.abspath(chosen) if chosen else base
    resources = Resources(chosen, base if chosen != base else "")
    try:
        if base:
            version, display = client_version(base)
        else:
            identity = resources.json("version.json")
            version, display = identity.get("id", ""), identity.get("name", "")
        report = getattr(settings, "registry_report", "")
        if report:
            resources.defaults.update(load_registry(bpy.path.abspath(report)))
        elif version:
            cached = definitions_cache() / registry_filename(version)
            if cached.is_file():
                try:
                    resources.defaults.update(load_registry(cached))
                except (OSError, ValueError) as exc:
                    resources.warnings.add(
                        "Cached block definitions ignored: " + str(exc)
                    )
        resources.asset_version = version
        if info and version:
            saved = str(info.get("Version", {}).get("Name", ""))
            if saved and version_key(saved) not in {
                version_key(version),
                version_key(display),
            }:
                resources.warnings.add(
                    "Client version " + version + " differs from saved world " + saved
                )
        return resources
    except Exception:
        resources.close()
        raise


class MCENV_OT_update_definitions(bpy.types.Operator):
    bl_idname = "mcenv.update_block_definitions"
    bl_label = "Update Version Definitions"
    bl_description = "Download block defaults for the selected client version from the community mcmeta project on GitHub; no game assets are downloaded"

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(
            self, width=460, confirm_text="Download Definitions"
        )

    def draw(self, context):
        self.layout.label(
            text="Contact raw.githubusercontent.com (misode/mcmeta).", icon="URL"
        )
        self.layout.label(
            text="Download JSON defaults for this exact client version only."
        )
        self.layout.label(text="Client textures stay local; saves are never modified.")
        self.layout.label(
            text="Offline alternative: select a local reports/blocks.json."
        )

    def execute(self, context):
        import urllib.request
        from .registry_data import registry_defaults, registry_filename, MAX_REGISTRY

        s = context.scene.mcenv_world
        try:
            if not getattr(bpy.app, "online_access", True):
                raise WorldError(
                    "Online access is disabled in Blender. Use a local block definitions JSON instead."
                )
            if not s.resources:
                raise WorldError("Choose or find the matching client JAR first")
            version = client_version(bpy.path.abspath(s.resources))[0]
            filename = registry_filename(version)
            url = (
                "https://raw.githubusercontent.com/misode/mcmeta/"
                + version
                + "-summary/blocks/data.json"
            )
            request = urllib.request.Request(url, headers={"User-Agent": "MCenv/2.2.2"})
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(MAX_REGISTRY + 1)
            if len(raw) > MAX_REGISTRY:
                raise WorldError("Block definitions exceed the safety limit")
            defaults = registry_defaults(json.loads(raw))
            if len(defaults) < 500:
                raise WorldError(
                    "Incomplete vanilla block definitions; previous cache kept"
                )
            folder = definitions_cache()
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / filename
            temporary = target.with_suffix(".tmp")
            temporary.write_text(
                json.dumps({"blocks": defaults, "version": version, "source": url}),
                encoding="utf-8",
            )
            temporary.replace(target)
            s.definitions_revision += 1
            s.status = (
                "Definitions cached for "
                + version
                + "; reimport / reload preview to rebuild geometry."
            )
            if s.registry_report:
                s.status += " Manual definitions still override this cache."
            self.report({"INFO"}, s.status)
            return {"FINISHED"}
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            self.report({"ERROR"}, "Definitions not changed: " + str(exc))
            return {"CANCELLED"}


class MCENV_OT_world_spawn(bpy.types.Operator):
    bl_idname = "mcenv.world_spawn"
    bl_label = "Center selection on world spawn"
    bl_description = "Move the current selection to a saved anchor, preserving its size"
    bl_options = {"REGISTER", "UNDO"}
    anchor: EnumProperty(
        items=[
            ("SPAWN", "World spawn", ""),
            ("PLAYER", "Saved player", ""),
            ("RESPAWN", "Player respawn", ""),
        ],
        default="SPAWN",
    )

    def execute(self, context):
        from .world_data import read_world_info
        from .preview_data import anchor_position, centered_bounds

        s = context.scene.mcenv_world
        try:
            info = read_world_info(selected_path(s))
            point = anchor_position(info, s.dimension, self.anchor)
            keys = ("min_x", "min_y", "min_z", "max_x", "max_y", "max_z")
            bounds = centered_bounds(tuple(getattr(s, k) for k in keys), point)
            for key, value in zip(keys, bounds):
                setattr(s, key, value)
            s.preview_x, s.preview_y, s.preview_z = point
            s.status = "Selection centered on %s: %s" % (self.anchor.lower(), point)
            self.report({"INFO"}, s.status)
            return {"FINISHED"}
        except (OSError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def make_report(title, lines):
    text = bpy.data.texts.new("MCenv Import Report")
    text.write(title + "\n\n" + "\n".join(lines))
    return text


def world_root(scene):
    """Scene-local common parent for direct-world and OBJ imports."""
    root = next(
        (
            col
            for col in scene.collection.children
            if col.get("mcenv_world_root") and not col.library
        ),
        None,
    )
    created = root is None
    if created:
        root = bpy.data.collections.new("MCenv World")
        root["mcenv_world_root"] = True
        scene.collection.children.link(root)
    return root, created


def select_import(context, root, collection):
    """Run after environment creation; independent of editor-local selection."""
    layer = context.view_layer
    layer.update()
    for branch in layer.layer_collection.children:
        if branch.collection == root:
            branch.exclude = False
            branch.hide_viewport = False
            root.hide_viewport = False
            root.hide_select = False
            layer.update()
            for child in branch.children:
                if child.collection == collection:
                    layer.active_layer_collection = child
            break
    for obj in layer.objects:
        obj.select_set(False, view_layer=layer)
    imported = list(collection.objects)
    for obj in imported:
        obj.select_set(True, view_layer=layer)
    if imported:
        layer.objects.active = imported[0]


class ImportSession:
    def __init__(self, context):
        self.scene = context.scene
        s = self.scene.mcenv_world
        self.bounds = (s.min_x, s.min_y, s.min_z, s.max_x, s.max_y, s.max_z)
        spans = [self.bounds[i + 3] - self.bounds[i] + 1 for i in range(3)]
        if min(spans) <= 0:
            raise WorldError("Each minimum must be less than or equal to its maximum")
        if spans[0] * spans[1] * spans[2] > 4000000:
            raise WorldError(
                "Selection exceeds 4 million cells. Import smaller areas in separate passes."
            )
        chunk_count = (s.max_x // 16 - s.min_x // 16 + 1) * (
            s.max_z // 16 - s.min_z // 16 + 1
        )
        if chunk_count > 4096:
            raise WorldError(
                "Selection crosses more than 4096 chunks. Reduce its X/Z extent."
            )
        self.path = selected_path(s)
        self.reader = WorldReader(self.path, s.dimension)
        sync_native_tints(self.scene)
        if not s.resources:
            detected = find_client_jar(
                self.path, self.reader.info, bpy.path.abspath(s.saves)
            )
            if detected:
                s.resources = str(detected)
        resources = bpy.path.abspath(s.resources) if s.resources else ""
        self.resources = open_resources(s, info=self.reader.info)
        self.origin = self.bounds[:3] if s.center else (0, 0, 0)
        self.mode, self.dimension = s.mode, s.dimension
        self.environment = s.environment
        self.excluded = excluded_ids(s)
        self.surface_only = s.surface_only
        self.visible_faces_only = s.surface_only and s.visible_faces_only
        self.surface = None
        self.surface_chunks = 0
        self.surface_ready = not self.surface_only
        self.skipped_blocks = 0
        self.object_limit, self.face_limit = s.object_limit, s.face_limit
        self.root_collection, self.created_root = world_root(self.scene)
        self.collection = bpy.data.collections.new(
            str(self.reader.info.get("LevelName") or self.path.name)
        )
        self.root_collection.children.link(self.collection)
        self.collection["mcenv_source"] = str(self.path)
        self.collection["mcenv_dimension"] = s.dimension
        self.collection["mcenv_origin_xyz"] = list(self.origin)
        self.collection["mcenv_bounds_xyz"] = list(self.bounds)
        self.collection["mcenv_geometry"] = self.mode
        self.collection["mcenv_surface_only"] = self.surface_only
        self.collection["mcenv_visible_faces_only"] = self.visible_faces_only
        self.collection["mcenv_client"] = resources
        self.collection["mcenv_texture_pack"] = s.texture_pack
        self.meshes, self.materials, self.images = [], [], []
        self.material_cache, self.block_meshes, self.image_cache = {}, {}, {}
        self.objects, self.blocks, self.faces = 0, 0, 0
        self.missing_textures = set()
        self.coords = [
            (x, z)
            for z in range(s.min_z // 16, s.max_z // 16 + 1)
            for x in range(s.min_x // 16, s.max_x // 16 + 1)
        ]
        self.finished_chunks = 0
        self.started = time.monotonic()
        self.closed = False

    def neighbor(self, pos, direction):
        d = DIRECTIONS[direction]
        p = tuple(pos[i] + d[i] for i in range(3))
        if not all(self.bounds[i] <= p[i] <= self.bounds[i + 3] for i in range(3)):
            return AIR  # Always cap the visible selection boundary.
        if (
            self.surface is not None
            and not self.visible_faces_only
            and not self.surface.keeps(p)
        ):
            return AIR
        from .selection_data import filtered_state
        return filtered_state(self.reader.block(*p), self.excluded)

    def visible_surfaces(self, pos, state):
        surfaces = self.resources.surfaces(
            state,
            lambda direction: self.neighbor(pos, direction),
            cull_solid=self.mode != "BLOCKS" or self.visible_faces_only,
            position=pos,
        )
        for component, face in surfaces:
            if component[0] in self.excluded:
                continue
            if self.visible_faces_only and self.surface is not None:
                direction = face[3]
                if not direction:
                    # Conservative fallback for models omitting cullface: only
                    # exact outward unit-boundary planes can be flood-filtered.
                    from .world_models import FACE_VERTICES

                    points = {tuple(round(v, 6) for v in p) for p in face[0]}
                    direction = next(
                        (
                            d
                            for d, vertices in FACE_VERTICES.items()
                            if points == set(vertices)
                        ),
                        None,
                    )
                # cullface is a neighbor hint, NOT proof that this face lies
                # on the cell boundary (paths/farmland have inset top faces).
                if direction:
                    offset = DIRECTIONS[direction]
                    axis = next(i for i, value in enumerate(offset) if value)
                    boundary = 1.0 if offset[axis] > 0 else 0.0
                    if not all(abs(p[axis] - boundary) < 1e-6 for p in face[0]):
                        direction = None
                if direction and not self.surface.exposes_face(
                    pos, DIRECTIONS[direction]
                ):
                    continue
            yield component, face

    def material(self, texture, state, tint):
        # Untinted stone can share across states; fallback colors remain identifiable.
        key = material_key(texture, state, tint)
        if key in self.material_cache:
            return self.material_cache[key]
        from .world_materials import prepare_material
        from .world_models import texture_layers

        label = (
            texture_layers(texture, tint)[0][0].split("/")[-1]
            if texture
            else state[0].split(":")[-1] + " [fallback]"
        )
        mat = bpy.data.materials.new("MCenv · " + label + (" tinted" if tint else ""))
        self.materials.append(mat)
        self.material_cache[key] = mat
        return prepare_material(self, mat, texture, state, tint)

    def build_mesh(self, label, records, local=False):
        vertices, faces, uvs, materials, indices = [], [], [], [], []
        vertex_map, material_map = {}, {}
        for pos, state, face in records:
            points, coords, texture, cull, tint = face
            face_indices = []
            for p in points:
                point = blender_position(
                    tuple(p[i] + pos[i] for i in range(3)),
                    (0, 0, 0) if local else self.origin,
                )
                if point not in vertex_map:
                    vertex_map[point] = len(vertices)
                    vertices.append(point)
                face_indices.append(vertex_map[point])
            faces.append(face_indices)
            uvs.extend(coords)
            key = material_key(texture, state, tint)
            if key not in material_map:
                material_map[key] = len(materials)
                materials.append(self.material(texture, state, tint))
            indices.append(material_map[key])
        mesh = bpy.data.meshes.new(label)
        self.meshes.append(mesh)
        mesh.from_pydata(vertices, [], faces)
        for material in materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", indices)
        layer = mesh.uv_layers.new(name="UVMap")
        layer.data.foreach_set("uv", [component for uv in uvs for component in uv])
        mesh.update()
        return mesh

    def object(self, label, mesh, location=(0, 0, 0)):
        obj = bpy.data.objects.new(label, mesh)
        self.collection.objects.link(obj)
        obj.location = location
        self.objects += 1
        return obj

    def run(self):
        if self.surface_only:
            from .surface_filter import SurfaceEnvelope, natural_terrain

            self.surface = SurfaceEnvelope(self.bounds)
            scanned = 0
            for cx, cz in self.coords:
                for pos, state in self.reader.blocks(cx, cz, self.bounds):
                    from .selection_data import filtered_state
                    state = filtered_state(state, self.excluded)
                    fluid = self.resources.fluid_kind(state)
                    if "minecraft:water" in self.excluded and state[0] not in self.excluded:
                        fluid = ""
                    self.surface.observe(
                        pos,
                        state,
                        fluid=bool(fluid),
                        opaque=not fluid
                        and not natural_terrain(state[0])
                        and self.resources.opaque(state),
                        # Terrain identity does not imply a full cube. Flood
                        # the empty strip above paths/farmland and partial
                        # models so neighboring grass sides are not deleted.
                        partial=natural_terrain(state[0])
                        and not self.resources.full_cell(state)
                        and state[0] not in self.resources.missing,
                    )
                    scanned += 1
                    if scanned % 128 == 0:
                        yield
                self.surface_chunks += 1
                yield
            yield from self.surface.finalize_steps()
            self.surface_ready = True
        groups, group_keys = {}, {}
        for cx, cz in self.coords:
            records = []
            for pos, state in self.reader.blocks(cx, cz, self.bounds):
                from .selection_data import filtered_state
                state = filtered_state(state, self.excluded)
                if state == AIR:
                    self.skipped_blocks += 1
                    if self.skipped_blocks % 128 == 0:
                        yield
                    continue
                if self.surface is not None and not self.surface.keeps(pos):
                    self.skipped_blocks += 1
                    if self.skipped_blocks % 128 == 0:
                        yield
                    continue
                self.blocks += 1
                surfaces = self.visible_surfaces(pos, state)
                if self.mode == "BLOCKS":
                    components = {}
                    for component, face in surfaces:
                        components.setdefault(component, []).append(face)
                    for component, model_faces in components.items():
                        if self.objects >= self.object_limit:
                            raise WorldError(
                                "Block object limit exceeded (including water components); use a smaller selection"
                            )
                        # Solid block instances still share their complete model.
                        # Water meshes share only when the visible-face mask agrees.
                        mesh_key = (component, tuple(model_faces))
                        if mesh_key not in self.block_meshes:
                            self.faces += len(model_faces)
                            if self.faces > self.face_limit:
                                raise WorldError("Mesh face limit exceeded")
                            self.block_meshes[mesh_key] = self.build_mesh(
                                component[0],
                                [((0, 0, 0), component, face) for face in model_faces],
                                local=True,
                            )
                        obj = self.object(
                            component[0].split(":")[-1],
                            self.block_meshes[mesh_key],
                            blender_position(pos, self.origin),
                        )
                        obj["mcenv_block"] = component[0]
                        obj["mcenv_state"] = json.dumps(
                            dict(component[1]), sort_keys=True
                        )
                        obj["mcenv_xyz"] = list(pos)
                        if component != state:
                            obj["mcenv_host_block"] = state[0]
                else:
                    for component, face in surfaces:
                        self.faces += 1
                        if self.faces > self.face_limit:
                            raise WorldError(
                                "Face limit exceeded; reduce the selected area"
                            )
                        if self.mode == "TYPES":
                            model_faces = self.resources.faces(component, pos)
                            variant_key = (component, model_faces)
                            if variant_key not in group_keys:
                                group_keys[variant_key] = block_group_key(
                                    component, model_faces
                                )
                            groups.setdefault(group_keys[variant_key], []).append(
                                (pos, component, face)
                            )
                        else:
                            records.append((pos, component, face))
                if self.blocks % 128 == 0:
                    yield
            if records:
                mesh = self.build_mesh("MCenv Chunk %d %d" % (cx, cz), records)
                obj = self.object(mesh.name, mesh)
                obj["mcenv_chunk_xz"] = [cx, cz]
            self.finished_chunks += 1
            yield
        while groups:
            key = next(iter(groups))
            records = groups.pop(key)
            block_id, textures = key
            states = sorted({state for pos, state, face in records})
            mesh = self.build_mesh("MCenv · " + block_id.split(":")[-1], records)
            obj = self.object(mesh.name, mesh)
            obj["mcenv_block"] = block_id
            obj["mcenv_texture_set"] = json.dumps(textures)
            obj["mcenv_states"] = json.dumps(
                [self.resources.properties(state) for state in states], sort_keys=True
            )
            obj["mcenv_grouping"] = "BLOCK_ID_TEXTURES"
            del records
            yield
        if not self.objects:
            raise WorldError(
                "No visible blocks found in the selected area. Check coordinates, height and dimension."
            )

    def close(self, rollback=False):
        if self.closed:
            return
        self.closed = True
        self.resources.close()
        self.reader.cache.clear()
        if rollback:
            for obj in list(self.collection.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.collections.remove(self.collection, do_unlink=True)
            if (
                self.created_root
                and not self.root_collection.children
                and not self.root_collection.objects
            ):
                bpy.data.collections.remove(self.root_collection, do_unlink=True)
            for collection, values in (
                (bpy.data.meshes, self.meshes),
                (bpy.data.materials, self.materials),
                (bpy.data.images, self.images),
            ):
                for value in values:
                    if value.users == 0:
                        collection.remove(value)

    def finish(self, context):
        if self.environment:
            if not self.scene.mc_env.enabled:
                bpy.ops.mcenv.create()
            self.scene.mc_env.dimension = self.dimension
        # Environment creation can change selection, so apply this last.
        select_import(context, self.root_collection, self.collection)
        summary = "%d blocks, %d objects, %d mesh faces in %.1fs" % (
            self.blocks,
            self.objects,
            self.faces,
            time.monotonic() - self.started,
        )
        if self.surface_only:
            summary += "; %d underground cells omitted" % self.skipped_blocks
        lines = [
            summary,
            "Surface only: " + str(self.surface_only),
            "Visible faces only: " + str(self.visible_faces_only),
            "Source: " + str(self.path),
            "Dimension: " + self.dimension,
            "Mode: " + self.mode,
            "Bounds: " + str(self.bounds),
            "Minecraft XYZ -> Blender X,-Z,Y; offset: " + str(self.origin),
            "Caveat: basic JSON block models only; not a complete Java renderer.",
            "Missing models (cube fallback): %d" % len(self.resources.missing),
        ]
        lines.extend(sorted(self.resources.missing))
        lines.append("Missing textures (magenta): %d" % len(self.missing_textures))
        lines.extend(sorted(self.missing_textures))
        lines.extend(sorted(self.resources.warnings))
        make_report("MCenv direct world import", lines)
        self.scene.mcenv_world.status = summary
        if (
            not bpy.app.background
            and context.area
            and context.area.type == "VIEW_3D"
            and self.images
        ):
            context.area.spaces.active.shading.type = "MATERIAL"
        self.close()
        return summary


class MCENV_OT_import_world(bpy.types.Operator):
    bl_idname = "mcenv.import_world"
    bl_label = "Import World"
    bl_description = "Read Java world directly, using selected XYZ area; Esc cancels and removes partial import"
    bl_options = {"REGISTER", "UNDO"}
    direct_selection: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})
    interactive_import: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})
    _session = None
    _timer = None
    _iterator = None

    def start(self, context):
        global _ACTIVE
        if _ACTIVE:
            raise WorldError("Another MCenv world import is already running")
        from .world_preview import _PREVIEW

        if _PREVIEW:
            raise WorldError("Confirm or cancel the open world preview first")
        self._session = ImportSession(context)
        self._iterator = self._session.run()
        _ACTIVE = self

    def end(self, context):
        global _ACTIVE
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        if _ACTIVE is self:
            context.window_manager.progress_end()
            if context.area:
                context.area.header_text_set(None)
            _ACTIVE = None

    def fail(self, context, exc):
        if self._session:
            self._session.close(rollback=True)
        self.end(context)
        self.report({"ERROR"}, str(exc))
        context.scene.mcenv_world.status = "Import failed: " + str(exc)
        make_report(
            "MCenv import failed (partial import removed)",
            [str(exc), traceback.format_exc()],
        )
        return {"CANCELLED"}

    def execute(self, context):
        # Synchronous path for background Blender and repeatable automated tests.
        try:
            self.start(context)
            if not bpy.app.background and (
                self.interactive_import or getattr(self, "_interactive", False)
            ):
                context.window_manager.progress_begin(
                    0,
                    len(self._session.coords)
                    * (2 if self._session.surface_only else 1),
                )
                self._timer = context.window_manager.event_timer_add(
                    0.03, window=context.window
                )
                context.window_manager.modal_handler_add(self)
                return {"RUNNING_MODAL"}
            for _ in self._iterator:
                pass
            summary = self._session.finish(context)
            self.end(context)
            self.report(
                {"WARNING"}
                if (
                    self._session.resources.missing
                    or self._session.missing_textures
                    or self._session.resources.warnings
                )
                else {"INFO"},
                summary + "; see MCenv Import Report in Text Editor",
            )
            return {"FINISHED"}
        except Exception as exc:
            return self.fail(context, exc)

    def invoke(self, context, event):
        if bpy.app.background:
            return self.execute(context)
        if not self.direct_selection:
            return bpy.ops.mcenv.world_browser("INVOKE_DEFAULT")
        s = context.scene.mcenv_world
        self._interactive = True
        self.warning = (
            "Independent blocks can be expensive. " if s.mode == "BLOCKS" else ""
        ) + (
            "No resources selected: cube-only magenta preview."
            if not s.resources
            else "Basic JSON models; unsupported blocks use cube fallback."
        )
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        self.layout.label(text="Import selected area; the save is read-only.")
        self.layout.label(text=getattr(self, "warning", ""), icon="INFO")
        self.layout.label(
            text="Esc cancels interactive import and removes partial geometry."
        )

    def modal(self, context, event):
        if event.type == "ESC" or context.scene != self._session.scene:
            self._session.close(rollback=True)
            self.end(context)
            self._session.scene.mcenv_world.status = (
                "Import cancelled; partial import removed."
            )
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        try:
            until = time.monotonic() + 0.012
            while time.monotonic() < until:
                next(self._iterator)
            session = self._session
            if not session.surface_ready:
                context.window_manager.progress_update(session.surface_chunks)
                status = "Analyzing surface %d/%d chunks · Esc to cancel" % (
                    session.surface_chunks,
                    len(session.coords),
                )
            else:
                context.window_manager.progress_update(
                    session.finished_chunks
                    + (len(session.coords) if session.surface_only else 0)
                )
                status = "Importing %d/%d chunks · %d blocks · Esc to cancel" % (
                    session.finished_chunks,
                    len(session.coords),
                    session.blocks,
                )
            session.scene.mcenv_world.status = status
            if context.area:
                context.area.header_text_set(status)
                context.area.tag_redraw()
        except StopIteration:
            try:
                summary = self._session.finish(context)
            except Exception as exc:
                return self.fail(context, exc)
            self.end(context)
            self.report(
                {"WARNING"}
                if (
                    self._session.resources.missing
                    or self._session.missing_textures
                    or self._session.resources.warnings
                )
                else {"INFO"},
                summary + "; see MCenv Import Report",
            )
            return {"FINISHED"}
        except Exception as exc:
            return self.fail(context, exc)
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        if self._session and not self._session.closed:
            self._session.close(rollback=True)
        self.end(context)


def apply_world_materials(context, pack=None):
    """Build replacements before committing slots; never edit external materials.

    Copy shared meshes when required, and always create new materials. Selected
    scope therefore cannot unexpectedly retexture unselected objects.
    """
    from types import SimpleNamespace
    from .world_models import texture_layers, resource_path

    s = context.scene.mcenv_world
    base = bpy.path.abspath(s.resources) if s.resources else ""
    chosen = s.texture_pack if pack is None else pack
    chosen = bpy.path.abspath(chosen) if chosen else base
    if not chosen:
        raise WorldError("Choose the matching client JAR or a resource pack first.")
    objects = list(
        context.selected_objects
        if s.material_scope == "SELECTED"
        else context.scene.objects
    )
    objects = [
        o
        for o in objects
        if o.type == "MESH"
        and not o.library
        and not o.override_library
        and not o.data.library
        and len(o.users_scene) <= 1
        and any(
            slot.material and slot.material.get("mcenv_native")
            for slot in o.material_slots
        )
    ]
    if any(
        r.object in objects for r in context.scene.mcenv_wireframe.objects if r.object
    ):
        raise WorldError(
            "Remove wireframes from this scope before rebuilding materials, then add them again."
        )
    if not objects:
        raise WorldError(
            "No native MCenv world meshes in this scope. Import a world first."
        )
    resources = open_resources(s, pack=chosen)
    owner = SimpleNamespace(
        scene=context.scene,
        resources=resources,
        materials=[],
        images=[],
        material_cache={},
        image_cache={},
        missing_textures=set(),
    )
    replacements, skipped = {}, []
    try:
        sync_native_tints(context.scene)
        materials = {
            slot.material
            for o in objects
            for slot in o.material_slots
            if slot.material and slot.material.get("mcenv_native")
        }
        for old in materials:
            texture = old.get("mcenv_texture", "")
            tint = bool(old.get("mcenv_tint", " tinted" in old.name))
            missing = [
                t
                for t, _ in texture_layers(texture, tint)
                if not t or not resources.read(resource_path(t, "textures", ".png"))
            ]
            if missing:
                skipped.append(old.name)
                continue  # Keep the existing packed material, not a magenta replacement.
            state = (
                old["mcenv_block"],
                tuple(sorted(json.loads(old.get("mcenv_state", "{}")).items())),
            )
            replacements[old] = ImportSession.material(owner, texture, state, tint)
        if not replacements:
            raise WorldError(
                "No matching textures found. Existing materials were left unchanged."
            )
        targets = {
            o
            for o in objects
            if any(slot.material in replacements for slot in o.material_slots)
        }
        # Resolve all potentially shared mesh copies before assigning any slots.
        for obj in targets:
            if obj.data.users > 1:
                obj.data = obj.data.copy()
        for obj in targets:
            for slot in obj.material_slots:
                if slot.material in replacements:
                    slot.material = replacements[slot.material]
        # Repeated preparation must not accumulate orphaned packed textures.
        old_images = {
            n.image
            for old in replacements
            if old.node_tree
            for n in old.node_tree.nodes
            if n.type == "TEX_IMAGE" and n.image
        }
        for old in replacements:
            if old.users == 0 and not old.use_fake_user:
                bpy.data.materials.remove(old)
        for image in old_images:
            if image.users == 0 and not image.use_fake_user:
                bpy.data.images.remove(image)
        s.status = (
            "%d materials applied on %d objects; %d kept (missing source textures)."
            % (len(replacements), len(targets), len(skipped))
        )
        make_report(
            "MCenv material preparation / texture pack",
            [
                s.status,
                "Source: " + chosen,
                "Client fallback: " + base,
                "Scope: " + s.material_scope,
                "Geometry/UVs unchanged. Model-changing packs require a new import.",
                "Kept materials:",
            ]
            + skipped,
        )
        return len(replacements)
    except Exception:
        for mat in owner.materials:
            if not mat.users:
                bpy.data.materials.remove(mat)
        for image in owner.images:
            if not image.users:
                bpy.data.images.remove(image)
        raise
    finally:
        resources.close()


class MCENV_OT_apply_world_materials(bpy.types.Operator):
    bl_idname = "mcenv.apply_world_materials"
    bl_label = "Apply Materials"
    bl_description = "Rebuild native MCenv shaders: nearest textures, cutout alpha, biome tint and grass layering"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        try:
            apply_world_materials(context)
            if context.area and context.area.type == "VIEW_3D":
                context.area.spaces.active.shading.type = "MATERIAL"
            self.report({"INFO"}, context.scene.mcenv_world.status)
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MCENV_OT_swap_texture_pack(bpy.types.Operator, ImportHelper):
    bl_idname = "mcenv.swap_texture_pack"
    bl_label = "Swap Texture Pack"
    bl_description = "Choose a resource ZIP / client JAR, replace native world textures and prepare shaders"
    bl_options = {"REGISTER", "UNDO"}
    filter_glob: StringProperty(default="*.zip;*.jar", options={"HIDDEN"})

    def execute(self, context):
        try:
            apply_world_materials(context, self.filepath)
            context.scene.mcenv_world.texture_pack = self.filepath
            if context.area and context.area.type == "VIEW_3D":
                context.area.spaces.active.shading.type = "MATERIAL"
            self.report({"INFO"}, context.scene.mcenv_world.status)
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MCENV_OT_import_world_obj(bpy.types.Operator, ImportHelper):
    bl_idname = "mcenv.import_world_obj"
    bl_label = "Import Mineways / OBJ"
    bl_description = "Import OBJ + MTL + textures without MCprep; OBJ does not retain original block identities"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".obj"
    filter_glob: StringProperty(default="*.obj", options={"HIDDEN"})
    forward_axis: EnumProperty(
        name="Forward",
        items=[
            (v, v, "")
            for v in ("X", "Y", "Z", "NEGATIVE_X", "NEGATIVE_Y", "NEGATIVE_Z")
        ],
        default="NEGATIVE_Z",
    )
    up_axis: EnumProperty(
        name="Up", items=[(v, v, "") for v in ("X", "Y", "Z")], default="Y"
    )
    nearest: BoolProperty(name="Pixel-sharp textures", default=True)

    def draw(self, context):
        self.layout.prop(self, "forward_axis")
        self.layout.prop(self, "up_axis")
        self.layout.prop(self, "nearest")
        self.layout.label(text="Keep OBJ, MTL and texture files together.")
        self.layout.label(
            text="Original per-block objects require direct world import."
        )

    def execute(self, context):
        before = set(bpy.data.objects)
        collection = root = None
        created_root = False
        try:
            if not Path(self.filepath).is_file():
                raise WorldError("OBJ file not found")
            result = bpy.ops.wm.obj_import(
                filepath=self.filepath,
                forward_axis=self.forward_axis,
                up_axis=self.up_axis,
            )
            if "FINISHED" not in result:
                raise WorldError("Blender OBJ import did not finish")
            objects = set(bpy.data.objects) - before
            if not objects:
                raise WorldError("OBJ contains no objects")
            root, created_root = world_root(context.scene)
            collection = bpy.data.collections.new(Path(self.filepath).stem)
            root.children.link(collection)
            collection["mcenv_source"] = self.filepath
            for obj in objects:
                for owner in list(obj.users_collection):
                    owner.objects.unlink(obj)
                collection.objects.link(obj)
                obj["mcenv_import_source"] = "OBJ"
                for slot in obj.material_slots:
                    mat = slot.material
                    if mat and mat.use_nodes:
                        if self.nearest:
                            for node in mat.node_tree.nodes:
                                if node.type == "TEX_IMAGE":
                                    node.interpolation = "Closest"
                        from .node_layout import layout_material

                        layout_material(mat)
            with open(self.filepath, encoding="utf-8", errors="replace") as handle:
                header = handle.read(8192)
            exporter = "Mineways" if "mineways" in header.lower() else "Generic OBJ"
            missing = sorted(
                {
                    node.image.filepath
                    for obj in objects
                    for slot in obj.material_slots
                    if slot.material and slot.material.use_nodes
                    for node in slot.material.node_tree.nodes
                    if node.type == "TEX_IMAGE"
                    and node.image
                    and not node.image.packed_file
                    and not Path(
                        bpy.path.abspath(
                            node.image.filepath, library=node.image.library
                        )
                    ).is_file()
                }
            )
            make_report(
                "MCenv OBJ import",
                [
                    "Exporter hint: " + exporter,
                    "%d objects" % len(objects),
                    "UVs, MTL and material assignments are handled by Blender native OBJ importer.",
                    "No per-block reconstruction or automatic MCprep material preparation.",
                    "Missing images: " + str(len(missing)),
                ]
                + missing,
            )
            select_import(context, root, collection)
            self.report(
                {"WARNING"} if missing else {"INFO"},
                "%d objects imported. See MCenv Import Report." % len(objects),
            )
            return {"FINISHED"}
        except Exception as exc:
            for obj in set(bpy.data.objects) - before:
                bpy.data.objects.remove(obj, do_unlink=True)
            if collection:
                bpy.data.collections.remove(collection, do_unlink=True)
            if created_root and root and not root.children and not root.objects:
                bpy.data.collections.remove(root, do_unlink=True)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def panel_body(layout, identifier, title, default_closed=False):
    header, body = layout.panel(identifier, default_closed=default_closed)
    header.label(text=title)
    return body


def draw_resource_settings(layout, s):
    layout.prop(s, "resources")
    layout.operator(
        "mcenv.find_world_resources", text="Find Matching Client", icon="VIEWZOOM"
    )
    layout.prop(s, "texture_pack")
    if not s.resources:
        layout.label(text="No client: fallback geometry only.", icon="ERROR")
    layout.separator()
    layout.prop(s, "registry_report", text="Definitions JSON")
    layout.operator(
        "mcenv.update_block_definitions",
        text="Update Version Definitions",
        icon="FILE_REFRESH",
    )


def draw_bounds(layout, s):
    # Labelled rows keep each axis readable even in a narrow N-panel.
    for axis in "xyz":
        row = layout.row(align=True)
        row.use_property_split = False
        row.label(text=axis.upper())
        row.prop(s, "min_" + axis, text="Min")
        row.prop(s, "max_" + axis, text="Max")


def draw_selection_items(layout, s):
    body = panel_body(layout, "mcenv_import_contents", "Import Contents")
    if body is None:
        return
    stale = s.selection_scanned != selection_signature(s)
    body.label(text="Block types inside the selected XYZ box", icon="CUBE")
    row = body.row(align=True)
    row.operator("mcenv.selection_items", text="Refresh", icon="FILE_REFRESH").action = "SCAN"
    if stale:
        body.label(text="Updating / selection changed...", icon="TIME")
        from .ui import status_lines
        status_lines(body, s.selection_status)
        return  # Never show rows from an old region as if they were current.
    row.operator("mcenv.selection_items", text="All").action = "ALL"
    row.operator("mcenv.selection_items", text="None").action = "NONE"
    if s.selection_items:
        body.template_list("MCENV_UL_selection_items", "contents", s, "selection_items",
                           s, "selection_index", rows=7)
        selected = sum(item.include for item in s.selection_items)
        body.label(text="%d / %d types enabled" % (selected, len(s.selection_items)))
    else:
        body.label(text="No blocks in this volume.", icon="INFO")
    body.label(text="Counts include underground blocks; Surface Only still applies.")


def draw_geometry_settings(layout, s):
    layout.prop(s, "mode")
    layout.prop(s, "surface_only", text="Surface Only")
    row = layout.row()
    row.enabled = s.surface_only
    row.prop(s, "visible_faces_only", text="Visible Faces Only")
    if s.surface_only:
        layout.label(text="Place Min Y below cave floors.", icon="INFO")
    layout.prop(s, "center", text="Center at Origin")
    if s.mode == "BLOCKS":
        layout.prop(s, "object_limit")
    layout.prop(s, "face_limit")
    layout.prop(s, "environment", text="Sync Environment")


class MCENV_PT_sidebar(bpy.types.Panel):
    bl_label = "Import World"
    bl_idname = "MCENV_PT_sidebar"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCenv"
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not context.scene.get(
            "mcenv_preview_scene"
        )

    def draw(self, context):
        layout = self.layout
        s = context.scene.mcenv_world
        from .world_preview import _PREVIEW

        layout.enabled = _ACTIVE is None and _PREVIEW is None
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator(
            "mcenv.import_world", text="Open 3D World Browser", icon="WORLD"
        )
        body = panel_body(layout, "mcenv_source", "World Source")
        if body is not None:
            body.prop(s, "saves")
            body.operator(
                "mcenv.scan_worlds", text="Refresh Worlds", icon="FILE_REFRESH"
            )
            if s.worlds:
                body.template_list(
                    "MCENV_UL_worlds", "", s, "worlds", s, "selected", rows=4
                )
            body.prop(s, "folder", text="Manual World")
            if s.folder.strip():
                body.label(text="Manual world overrides the list.", icon="INFO")
            body.prop(s, "dimension")
        body = panel_body(layout, "mcenv_resources", "Models & Textures")
        if body is not None:
            draw_resource_settings(body, s)
        body = panel_body(layout, "mcenv_area", "Selection Bounds", True)
        if body is not None:
            draw_bounds(body, s)
            body.separator()
            body.operator(
                "mcenv.world_spawn", text="Center on World Spawn", icon="PIVOT_CURSOR"
            )
            body.operator(
                "mcenv.world_spawn", text="Center on Player"
            ).anchor = "PLAYER"
            body.operator(
                "mcenv.world_spawn", text="Center on Respawn"
            ).anchor = "RESPAWN"
        body = panel_body(layout, "mcenv_geometry", "Geometry & Limits", True)
        if body is not None:
            draw_geometry_settings(body, s)
        draw_selection_items(layout, s)
        layout.separator()
        layout.operator(
            "mcenv.import_world", text="Import Numeric Selection", icon="IMPORT"
        ).direct_selection = True
        body = panel_body(
            layout, "mcenv_native_materials", "Imported World Materials", True
        )
        if body is not None:
            body.prop(s, "material_scope")
            body.operator("mcenv.apply_world_materials", icon="MATERIAL")
            body.operator("mcenv.swap_texture_pack", icon="FILE_REFRESH")
            body.label(text="Changed models require reimport.", icon="INFO")
        body = panel_body(layout, "mcenv_obj", "External OBJ", True)
        if body is not None:
            body.operator("mcenv.import_world_obj", icon="FILE_3D")
            body.label(text="OBJ does not retain block IDs.", icon="INFO")
        layout.separator()
        from .ui import status_lines

        status_lines(layout, s.status)
        layout.label(text="Save and close Minecraft first.", icon="INFO")


class MCENV_PT_sidebar_environment(bpy.types.Panel):
    bl_label = "Environment"
    bl_idname = "MCENV_PT_sidebar_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MCenv"
    bl_order = 1
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not context.scene.get(
            "mcenv_preview_scene"
        )

    def draw(self, context):
        from .ui import MCENV_PT_environment

        MCENV_PT_environment.draw(self, context)


CLASSES = (
    MCENV_WorldEntry,
    MCENV_SelectionItem,
    MCENV_WorldSettings,
    MCENV_UL_selection_items,
    MCENV_OT_selection_items,
    MCENV_UL_worlds,
    MCENV_OT_scan_worlds,
    MCENV_OT_find_world_resources,
    MCENV_OT_update_definitions,
    MCENV_OT_world_spawn,
    MCENV_OT_import_world,
    MCENV_OT_import_world_obj,
    MCENV_OT_apply_world_materials,
    MCENV_OT_swap_texture_pack,
    MCENV_PT_sidebar,
    MCENV_PT_sidebar_environment,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mcenv_world = PointerProperty(type=MCENV_WorldSettings)


def unregister():
    global _ACTIVE, _CONTENTS_TIMER
    if _CONTENTS_TIMER and bpy.app.timers.is_registered(_CONTENTS_TIMER):
        bpy.app.timers.unregister(_CONTENTS_TIMER)
    _CONTENTS_TIMER = None
    MCENV_OT_selection_items._busy = False
    if _ACTIVE:
        _ACTIVE.cancel(bpy.context)
    del bpy.types.Scene.mcenv_world
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
