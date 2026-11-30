# SPDX-License-Identifier: GPL-3.0-or-later
"""MCenv world workflow: Blender adapter, cancellable import and sidebar.

World decoding and model resolution deliberately live in separate modules.
Later particles/entities can consume state keys without changing this UI.
"""
from pathlib import Path
import json
import tempfile
import time
import traceback

import bpy
from bpy.props import (StringProperty, IntProperty, BoolProperty, EnumProperty,
                       CollectionProperty, PointerProperty, FloatVectorProperty)
from bpy_extras.io_utils import ImportHelper

from .world_data import WorldReader, WorldError, minecraft_home, list_worlds, AIR_NAMES, AIR
from .world_models import Resources, DIRECTIONS, blender_position, material_key, tint_kind, block_group_key

_ACTIVE = None


class MCENV_WorldEntry(bpy.types.PropertyGroup):
    path: StringProperty()
    label: StringProperty()
    error: StringProperty()


class MCENV_WorldSettings(bpy.types.PropertyGroup):
    saves: StringProperty(name='Minecraft saves', subtype='DIR_PATH', default=str(minecraft_home() / 'saves'))
    worlds: CollectionProperty(type=MCENV_WorldEntry)
    selected: IntProperty(default=0)
    folder: StringProperty(name='World folder', subtype='DIR_PATH', description='Java save containing level.dat; overrides the list when non-empty')
    resources: StringProperty(name='Client JAR / resources', subtype='FILE_PATH', description='Local Minecraft client JAR, resource ZIP, or directory containing assets; required for real textures/models')
    dimension: EnumProperty(name='Dimension', items=[('OVERWORLD','Overworld',''),('NETHER','Nether',''),('END','The End','')])
    mode: EnumProperty(name='Geometry', default='TYPES', items=[('TYPES','By block ID + textures','One selectable surface object per block ID and texture set across the entire selection; hidden faces removed'),('CHUNKS','By chunk (legacy)','One surface mesh per chunk; selection is regional, not by block type'),('BLOCKS','Independent blocks','Separate movable object per block; shared model meshes, no hidden-face removal')])
    min_x: IntProperty(name='Min X', default=0)
    max_x: IntProperty(name='Max X', default=15)
    min_y: IntProperty(name='Min Y', default=48, min=-2048, max=2047)
    max_y: IntProperty(name='Max Y', default=96, min=-2048, max=2047)
    min_z: IntProperty(name='Min Z', default=0)
    max_z: IntProperty(name='Max Z', default=15)
    center: BoolProperty(name='Place selection near origin', default=True, description='Preserve Minecraft coordinates as custom properties, avoid floating-point precision loss')
    object_limit: IntProperty(name='Block object limit', default=10000, min=100, max=50000)
    face_limit: IntProperty(name='Face limit', default=500000, min=1000, max=2000000)
    environment: BoolProperty(name='Create / synchronize MCenv environment', default=False)
    status: StringProperty(default='Choose a world, then set a small import area.')
    preview_textures: BoolProperty(name='Textured model preview (uses client JAR)', default=True, description='Use local block models and textures; falls back to colored cubes without assets')
    preview_shading: EnumProperty(name='Textured viewport', default='MATERIAL', items=[('MATERIAL','Material Preview (alpha + tint)','Evaluate material shaders; requires more GPU memory'),('SOLID','Fast solid textures','Lower GPU memory; does not evaluate tint, alpha overlays or animation UV mapping')])
    preview_radius: IntProperty(name='Preview radius (chunks)', default=2, min=1, max=6, description='Loads all (2r+1) squared chunks around the center, not the entire saved world')
    preview_face_limit: IntProperty(name='Preview face budget', default=1000000, min=50000, max=2000000, description='Shared fairly across all requested chunks; over-budget chunks use a labeled surface proxy instead of partial vertical strips')
    preview_x: IntProperty(name='Center X', default=0)
    preview_y: IntProperty(name='Center Y', default=64, min=-2048, max=2047)
    preview_z: IntProperty(name='Center Z', default=0)
    preview_low: IntProperty(name='Preview Min Y', default=-64, min=-2048, max=2047)
    preview_high: IntProperty(name='Preview Max Y', default=319, min=-2048, max=2047)
    preview_selecting: BoolProperty(default=False, options={'SKIP_SAVE'})
    tint_grass: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})
    tint_foliage: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})
    tint_water: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})
    tint_spruce: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})
    tint_birch: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})
    tint_dry_foliage: FloatVectorProperty(size=3, default=(1,1,1), options={'HIDDEN'})


def sync_native_tints(scene):
    """Resolve the original environment biome once, not once per block/material."""
    if not hasattr(scene, 'mcenv_world') or not hasattr(scene, 'mc_env'):
        return
    from .engine import biome_color
    for kind in ('grass','foliage','water','spruce','birch','dry_foliage'):
        value = biome_color(scene.mc_env, kind.upper())
        current = getattr(scene.mcenv_world, 'tint_' + kind)
        if any(abs(current[i] - value[i]) > 1e-6 for i in range(3)):
            setattr(scene.mcenv_world, 'tint_' + kind, value)


class MCENV_UL_worlds(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=item.label, icon='ERROR' if item.error else 'WORLD_DATA')


def selected_path(settings):
    if settings.folder.strip():
        return Path(bpy.path.abspath(settings.folder)).expanduser()
    if settings.worlds and 0 <= settings.selected < len(settings.worlds):
        return Path(settings.worlds[settings.selected].path)
    raise WorldError('Select a world or choose its folder manually')


class MCENV_OT_scan_worlds(bpy.types.Operator):
    bl_idname = 'mcenv.scan_worlds'
    bl_label = 'Refresh saves'
    bl_description = 'Read level.dat metadata from the saves folder; never modify the save'

    def execute(self, context):
        s = context.scene.mcenv_world
        try:
            entries = list_worlds(bpy.path.abspath(s.saves))
            s.worlds.clear()
            for path, label, error in entries:
                item = s.worlds.add()
                item.path, item.label, item.error = path, label, error
            s.selected = 0
            s.status = '%d Java saves found. Manual World folder overrides the list.' % len(entries)
            self.report({'INFO'}, s.status)
            return {'FINISHED'}
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}


class MCENV_OT_find_world_resources(bpy.types.Operator):
    bl_idname = 'mcenv.find_world_resources'
    bl_label = 'Find matching client JAR'
    bl_description = 'Find the installed vanilla client JAR matching level.dat Version.Name; no downloads'

    def execute(self, context):
        from .world_data import read_level
        s = context.scene.mcenv_world
        try:
            info = read_level(selected_path(s) / 'level.dat')
            version = str(info.get('Version', {}).get('Name', ''))
            if not version or any(c in version for c in ('/', '\\', ':')) or version in ('.', '..'):
                raise WorldError('World has no usable version name; choose its client JAR manually')
            path = minecraft_home() / 'versions' / version / (version + '.jar')
            if not path.is_file():
                raise WorldError('Matching client JAR not installed at ' + str(path) + '. Choose the correct JAR manually.')
            s.resources = str(path)
            self.report({'INFO'}, 'Using local Minecraft ' + version + ' assets')
            return {'FINISHED'}
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}


class MCENV_OT_world_spawn(bpy.types.Operator):
    bl_idname = 'mcenv.world_spawn'
    bl_label = 'Area around world spawn'
    bl_description = 'Set a 32 x 32 block area around Overworld spawn; vertical range is editable'

    def execute(self, context):
        from .world_data import read_level
        s = context.scene.mcenv_world
        try:
            info = read_level(selected_path(s) / 'level.dat')
            if s.dimension != 'OVERWORLD':
                raise WorldError('World spawn is an Overworld coordinate. Enter coordinates for this dimension manually.')
            from .preview_data import initial_position
            spawn_info = dict(info)
            spawn_info.pop('Player', None)
            x,y,z = initial_position(spawn_info, 'OVERWORLD')
            s.min_x, s.max_x = x - 16, x + 15
            s.min_z, s.max_z = z - 16, z + 15
            s.min_y, s.max_y = max(-2048,y - 24), min(2047,y + 40)
            return {'FINISHED'}
        except (OSError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}


def make_report(title, lines):
    text = bpy.data.texts.new('MCenv Import Report')
    text.write(title + '\n\n' + '\n'.join(lines))
    return text


class ImportSession:
    def __init__(self, context):
        self.scene = context.scene
        s = self.scene.mcenv_world
        self.bounds = (s.min_x,s.min_y,s.min_z,s.max_x,s.max_y,s.max_z)
        spans = [self.bounds[i+3] - self.bounds[i] + 1 for i in range(3)]
        if min(spans) <= 0:
            raise WorldError('Each minimum must be less than or equal to its maximum')
        if spans[0] * spans[1] * spans[2] > 4000000:
            raise WorldError('Selection exceeds 4 million cells. Import smaller areas in separate passes.')
        chunk_count = (s.max_x//16 - s.min_x//16 + 1) * (s.max_z//16 - s.min_z//16 + 1)
        if chunk_count > 4096:
            raise WorldError('Selection crosses more than 4096 chunks. Reduce its X/Z extent.')
        self.path = selected_path(s)
        self.reader = WorldReader(self.path, s.dimension)
        sync_native_tints(self.scene)
        resources = bpy.path.abspath(s.resources) if s.resources else ''
        self.resources = Resources(resources)
        self.origin = self.bounds[:3] if s.center else (0,0,0)
        self.mode, self.dimension = s.mode, s.dimension
        self.environment = s.environment
        self.object_limit, self.face_limit = s.object_limit, s.face_limit
        self.collection = bpy.data.collections.new('MCenv World · ' + str(self.reader.info.get('LevelName', self.path.name)))
        self.scene.collection.children.link(self.collection)
        self.collection['mcenv_source'] = str(self.path)
        self.collection['mcenv_dimension'] = s.dimension
        self.collection['mcenv_origin_xyz'] = list(self.origin)
        self.collection['mcenv_bounds_xyz'] = list(self.bounds)
        self.collection['mcenv_geometry'] = self.mode
        self.meshes, self.materials, self.images = [], [], []
        self.material_cache, self.block_meshes, self.image_cache = {}, {}, {}
        self.objects, self.blocks, self.faces = 0, 0, 0
        self.missing_textures = set()
        self.coords = [(x,z) for z in range(s.min_z//16, s.max_z//16+1) for x in range(s.min_x//16, s.max_x//16+1)]
        self.finished_chunks = 0
        self.started = time.monotonic()
        self.closed = False

    def neighbor(self, pos, direction):
        d = DIRECTIONS[direction]
        p = tuple(pos[i]+d[i] for i in range(3))
        if not all(self.bounds[i] <= p[i] <= self.bounds[i+3] for i in range(3)):
            return AIR  # Always cap the visible selection boundary.
        return self.reader.block(*p)

    def material(self, texture, state, tint):
        # Untinted stone can share across states; fallback colors remain identifiable.
        key = material_key(texture, state, tint)
        if key in self.material_cache:
            return self.material_cache[key]
        label = texture.split('/')[-1] if texture else state[0].split(':')[-1] + ' [fallback]'
        mat = bpy.data.materials.new('MCenv · ' + label + (' tinted' if tint else ''))
        self.materials.append(mat)
        self.material_cache[key] = mat
        mat.use_nodes = True
        mat['mcenv_block'] = state[0]
        mat['mcenv_native'] = True
        mat['mcenv_texture'] = texture
        shader = mat.node_tree.nodes.get('Principled BSDF')
        shader.inputs['Roughness'].default_value = 1.0
        shader.inputs['Base Color'].default_value = (0.7,0.08,0.7,1)
        mat.diffuse_color = (0.7,0.08,0.7,1)
        image = None
        image_cache = getattr(self, 'image_cache', {})
        if texture in image_cache:
            image = image_cache[texture]
        elif texture:
            from .world_models import resource_path
            path = resource_path(texture, 'textures', '.png')
            raw = self.resources.read(path)
            if raw:
                # Temporary extraction only; pack before unlinking, so .blend is portable.
                with tempfile.TemporaryDirectory(prefix='mcenv_') as temp:
                    target = Path(temp) / (label + '.png')
                    target.write_bytes(raw)
                    image = bpy.data.images.load(str(target), check_existing=False)
                    self.images.append(image)
                    image.pack()
                    image.filepath = '//MCenv_textures/' + label + '.png'
                    image_cache[texture] = image
            else:
                self.missing_textures.add(texture)
        if image:
            nodes, links = mat.node_tree.nodes, mat.node_tree.links
            tex = nodes.new('ShaderNodeTexImage')
            tex.image, tex.interpolation = image, 'Closest'
            # Static first frame of vertical Minecraft texture strips.
            if image.size[1] > image.size[0] > 0:
                uv = nodes.new('ShaderNodeTexCoord')
                mapping = nodes.new('ShaderNodeVectorMath'); mapping.operation = 'MULTIPLY_ADD'
                ratio = image.size[0]/image.size[1]
                mapping.inputs[1].default_value = (1,ratio,1)
                mapping.inputs[2].default_value = (0,1-ratio,0)
                links.new(uv.outputs['UV'], mapping.inputs[0]); links.new(mapping.outputs[0], tex.inputs['Vector'])
            output = tex.outputs['Color']
            if tint:
                color = nodes.new('ShaderNodeRGB'); color.label = 'MCenv biome tint'
                kind = tint_kind(state, tint)
                for channel in range(3):
                    driver = color.outputs[0].driver_add('default_value', channel).driver
                    var = driver.variables.new(); var.name = 'tint'; var.type = 'SINGLE_PROP'
                    var.targets[0].id_type = 'SCENE'; var.targets[0].id = self.scene
                    var.targets[0].data_path = 'mcenv_world.tint_' + kind + '[%d]' % channel
                    driver.expression = 'tint'
                mix = nodes.new('ShaderNodeMixRGB'); mix.blend_type = 'MULTIPLY'; mix.inputs[0].default_value = 1
                links.new(output, mix.inputs[1]); links.new(color.outputs[0], mix.inputs[2]); output = mix.outputs[0]
            links.new(output, shader.inputs['Base Color'])
            links.new(tex.outputs['Alpha'], shader.inputs['Alpha'])
            # Blender 4.2 uses dithered transparency; no dependency on MCprep.
            mat.surface_render_method = 'DITHERED'
        return mat

    def build_mesh(self, label, records, local=False):
        vertices, faces, uvs, materials, indices = [], [], [], [], []
        vertex_map, material_map = {}, {}
        for pos, state, face in records:
            points, coords, texture, cull, tint = face
            face_indices = []
            for p in points:
                point = blender_position(tuple(p[i] + pos[i] for i in range(3)), (0,0,0) if local else self.origin)
                if point not in vertex_map:
                    vertex_map[point] = len(vertices)
                    vertices.append(point)
                face_indices.append(vertex_map[point])
            faces.append(face_indices); uvs.extend(coords)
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
        mesh.polygons.foreach_set('material_index', indices)
        layer = mesh.uv_layers.new(name='UVMap')
        layer.data.foreach_set('uv', [component for uv in uvs for component in uv])
        mesh.update()
        return mesh

    def object(self, label, mesh, location=(0,0,0)):
        obj = bpy.data.objects.new(label, mesh)
        self.collection.objects.link(obj)
        obj.location = location
        self.objects += 1
        return obj

    def run(self):
        groups, group_keys = {}, {}
        for cx, cz in self.coords:
            records = []
            for pos, state in self.reader.blocks(cx, cz, self.bounds):
                model_faces = self.resources.faces(state)
                self.blocks += 1
                if self.mode == 'BLOCKS':
                    if self.objects >= self.object_limit:
                        raise WorldError('Block object limit exceeded; use a smaller selection or Optimized scene')
                    if state not in self.block_meshes:
                        self.faces += len(model_faces)
                        if self.faces > self.face_limit:
                            raise WorldError('Mesh face limit exceeded')
                        self.block_meshes[state] = self.build_mesh(state[0], [((0,0,0),state,face) for face in model_faces], local=True)
                    obj = self.object(state[0].split(':')[-1], self.block_meshes[state], blender_position(pos, self.origin))
                    obj['mcenv_block'] = state[0]
                    obj['mcenv_state'] = json.dumps(dict(state[1]), sort_keys=True)
                    obj['mcenv_xyz'] = list(pos)
                else:
                    if self.mode == 'TYPES' and state not in group_keys:
                        group_keys[state] = block_group_key(state, model_faces)
                    for face in model_faces:
                        cull = face[3]
                        if cull:
                            neighbor = self.neighbor(pos, cull)
                            if self.resources.occludes(state, neighbor):
                                continue
                        self.faces += 1
                        if self.faces > self.face_limit:
                            raise WorldError('Face limit exceeded; reduce the selected area')
                        if self.mode == 'TYPES':
                            groups.setdefault(group_keys[state], []).append((pos,state,face))
                        else:
                            records.append((pos,state,face))
                if self.blocks % 128 == 0:
                    yield
            if records:
                mesh = self.build_mesh('MCenv Chunk %d %d' % (cx,cz), records)
                obj = self.object(mesh.name, mesh)
                obj['mcenv_chunk_xz'] = [cx,cz]
            self.finished_chunks += 1
            yield
        while groups:
            key = next(iter(groups))
            records = groups.pop(key)
            block_id, textures = key
            states = sorted({state for pos,state,face in records})
            mesh = self.build_mesh('MCenv · ' + block_id.split(':')[-1], records)
            obj = self.object(mesh.name, mesh)
            obj['mcenv_block'] = block_id
            obj['mcenv_texture_set'] = json.dumps(textures)
            obj['mcenv_states'] = json.dumps([self.resources.properties(state) for state in states], sort_keys=True)
            obj['mcenv_grouping'] = 'BLOCK_ID_TEXTURES'
            del records
            yield
        if not self.objects:
            raise WorldError('No visible blocks found in the selected area. Check coordinates, height and dimension.')

    def close(self, rollback=False):
        if self.closed:
            return
        self.closed = True
        self.resources.close()
        self.reader.cache.clear()
        if rollback:
            for obj in list(self.collection.objects):
                bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.collections.remove(self.collection)
            for collection, values in ((bpy.data.meshes,self.meshes),(bpy.data.materials,self.materials),(bpy.data.images,self.images)):
                for value in values:
                    if value.users == 0:
                        collection.remove(value)

    def finish(self, context):
        if self.environment:
            if not self.scene.mc_env.enabled:
                bpy.ops.mcenv.create()
            self.scene.mc_env.dimension = self.dimension
        summary = '%d blocks, %d objects, %d mesh faces in %.1fs' % (self.blocks,self.objects,self.faces,time.monotonic()-self.started)
        lines = [summary, 'Source: ' + str(self.path), 'Dimension: ' + self.dimension,
                 'Mode: ' + self.mode, 'Bounds: ' + str(self.bounds),
                 'Minecraft XYZ -> Blender X,-Z,Y; offset: ' + str(self.origin),
                 'Caveat: basic JSON block models only; not a complete Java renderer.',
                 'Missing models (cube fallback): %d' % len(self.resources.missing)]
        lines.extend(sorted(self.resources.missing))
        lines.append('Missing textures (magenta): %d' % len(self.missing_textures))
        lines.extend(sorted(self.missing_textures))
        lines.extend(sorted(self.resources.warnings))
        make_report('MCenv direct world import', lines)
        self.scene.mcenv_world.status = summary
        self.close()
        return summary


class MCENV_OT_import_world(bpy.types.Operator):
    bl_idname = 'mcenv.import_world'
    bl_label = 'Import World'
    bl_description = 'Read Java world directly, using selected XYZ area; Esc cancels and removes partial import'
    bl_options = {'REGISTER', 'UNDO'}
    direct_selection: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})
    interactive_import: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})
    _session = None
    _timer = None
    _iterator = None

    def start(self, context):
        global _ACTIVE
        if _ACTIVE:
            raise WorldError('Another MCenv world import is already running')
        from .world_preview import _PREVIEW
        if _PREVIEW:
            raise WorldError('Confirm or cancel the open world preview first')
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
        self.report({'ERROR'}, str(exc))
        context.scene.mcenv_world.status = 'Import failed: ' + str(exc)
        make_report('MCenv import failed (partial import removed)', [str(exc), traceback.format_exc()])
        return {'CANCELLED'}

    def execute(self, context):
        # Synchronous path for background Blender and repeatable automated tests.
        try:
            self.start(context)
            if not bpy.app.background and (self.interactive_import or getattr(self, '_interactive', False)):
                context.window_manager.progress_begin(0, len(self._session.coords))
                self._timer = context.window_manager.event_timer_add(.03, window=context.window)
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
            for _ in self._iterator:
                pass
            summary = self._session.finish(context)
            self.end(context)
            self.report({'WARNING'} if self._session.resources.missing else {'INFO'}, summary + '; see MCenv Import Report in Text Editor')
            return {'FINISHED'}
        except Exception as exc:
            return self.fail(context, exc)

    def invoke(self, context, event):
        if bpy.app.background:
            return self.execute(context)
        if not self.direct_selection:
            return bpy.ops.mcenv.world_browser('INVOKE_DEFAULT')
        s = context.scene.mcenv_world
        self._interactive = True
        self.warning = ('Independent blocks can be expensive. ' if s.mode == 'BLOCKS' else '') + ('No resources selected: cube-only magenta preview.' if not s.resources else 'Basic JSON models; unsupported blocks use cube fallback.')
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        self.layout.label(text='Import selected area; the save is read-only.')
        self.layout.label(text=getattr(self,'warning',''), icon='INFO')
        self.layout.label(text='Esc cancels interactive import and removes partial geometry.')

    def modal(self, context, event):
        if event.type == 'ESC' or context.scene != self._session.scene:
            self._session.close(rollback=True)
            self.end(context)
            self._session.scene.mcenv_world.status = 'Import cancelled; partial import removed.'
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        try:
            until = time.monotonic() + .012
            while time.monotonic() < until:
                next(self._iterator)
            session = self._session
            context.window_manager.progress_update(session.finished_chunks)
            status = 'Importing %d/%d chunks · %d blocks · Esc to cancel' % (session.finished_chunks,len(session.coords),session.blocks)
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
            self.report({'WARNING'} if self._session.resources.missing else {'INFO'}, summary + '; see MCenv Import Report')
            return {'FINISHED'}
        except Exception as exc:
            return self.fail(context, exc)
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        if self._session and not self._session.closed:
            self._session.close(rollback=True)
        self.end(context)


class MCENV_OT_import_world_obj(bpy.types.Operator, ImportHelper):
    bl_idname = 'mcenv.import_world_obj'
    bl_label = 'Import Mineways / OBJ'
    bl_description = 'Import OBJ + MTL + textures without MCprep; OBJ does not retain original block identities'
    bl_options = {'REGISTER', 'UNDO'}
    filename_ext = '.obj'
    filter_glob: StringProperty(default='*.obj', options={'HIDDEN'})
    forward_axis: EnumProperty(name='Forward', items=[(v,v,'') for v in ('X','Y','Z','NEGATIVE_X','NEGATIVE_Y','NEGATIVE_Z')], default='NEGATIVE_Z')
    up_axis: EnumProperty(name='Up', items=[(v,v,'') for v in ('X','Y','Z')], default='Y')
    nearest: BoolProperty(name='Pixel-sharp textures', default=True)

    def draw(self, context):
        self.layout.prop(self,'forward_axis'); self.layout.prop(self,'up_axis')
        self.layout.prop(self,'nearest')
        self.layout.label(text='Keep OBJ, MTL and texture files together.')
        self.layout.label(text='Original per-block objects require direct world import.')

    def execute(self, context):
        before = set(bpy.data.objects)
        collection = None
        try:
            if not Path(self.filepath).is_file():
                raise WorldError('OBJ file not found')
            result = bpy.ops.wm.obj_import(filepath=self.filepath, forward_axis=self.forward_axis, up_axis=self.up_axis)
            if 'FINISHED' not in result:
                raise WorldError('Blender OBJ import did not finish')
            objects = set(bpy.data.objects) - before
            if not objects:
                raise WorldError('OBJ contains no objects')
            collection = bpy.data.collections.new('MCenv OBJ · ' + Path(self.filepath).stem)
            context.scene.collection.children.link(collection)
            collection['mcenv_source'] = self.filepath
            for obj in objects:
                for owner in list(obj.users_collection):
                    owner.objects.unlink(obj)
                collection.objects.link(obj)
                obj['mcenv_import_source'] = 'OBJ'
                for slot in obj.material_slots:
                    mat = slot.material
                    if self.nearest and mat and mat.use_nodes:
                        for node in mat.node_tree.nodes:
                            if node.type == 'TEX_IMAGE':
                                node.interpolation = 'Closest'
            with open(self.filepath, encoding='utf-8', errors='replace') as handle:
                header = handle.read(8192)
            exporter = 'Mineways' if 'mineways' in header.lower() else 'Generic OBJ'
            missing = sorted({node.image.filepath for obj in objects for slot in obj.material_slots
                if slot.material and slot.material.use_nodes for node in slot.material.node_tree.nodes
                if node.type == 'TEX_IMAGE' and node.image and not node.image.packed_file
                and not Path(bpy.path.abspath(node.image.filepath, library=node.image.library)).is_file()})
            make_report('MCenv OBJ import', ['Exporter hint: ' + exporter, '%d objects' % len(objects),
                'UVs, MTL and material assignments are handled by Blender native OBJ importer.',
                'No per-block reconstruction or automatic MCprep material preparation.',
                'Missing images: ' + str(len(missing))] + missing)
            self.report({'WARNING'} if missing else {'INFO'}, '%d objects imported. See MCenv Import Report.' % len(objects))
            return {'FINISHED'}
        except Exception as exc:
            for obj in set(bpy.data.objects) - before:
                bpy.data.objects.remove(obj, do_unlink=True)
            if collection:
                bpy.data.collections.remove(collection)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}


class MCENV_PT_sidebar(bpy.types.Panel):
    bl_label = 'Import World'
    bl_idname = 'MCENV_PT_sidebar'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'MCenv'
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not context.scene.get('mcenv_preview_scene')

    def draw(self, context):
        layout = self.layout
        s = context.scene.mcenv_world
        from .world_preview import _PREVIEW
        layout.enabled = _ACTIVE is None and _PREVIEW is None
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator('mcenv.import_world',text='Import World · 3D Browser',icon='WORLD')
        layout.label(text='Java Edition · Direct Anvil import', icon='WORLD')
        layout.prop(s,'saves')
        layout.operator('mcenv.scan_worlds',icon='FILE_REFRESH')
        if s.worlds:
            layout.template_list('MCENV_UL_worlds','',s,'worlds',s,'selected',rows=3)
        layout.prop(s,'folder')
        layout.label(text='World folder overrides the saves list.',icon='INFO')
        layout.prop(s,'dimension')
        layout.operator('mcenv.world_spawn',icon='PIVOT_CURSOR')
        box = layout.box(); box.label(text='Selection · Minecraft XYZ (inclusive)')
        for axis in ('x','y','z'):
            row=box.row(align=True); row.prop(s,'min_'+axis); row.prop(s,'max_'+axis)
        layout.prop(s,'resources')
        layout.operator('mcenv.find_world_resources',icon='VIEWZOOM')
        if not s.resources:
            layout.label(text='No JAR: magenta cube preview only.',icon='ERROR')
        layout.label(text='Use the matching local client JAR.',icon='INFO')
        layout.prop(s,'mode')
        if s.mode == 'TYPES':
            layout.label(text='Same ID + texture set selects across chunks.', icon='INFO')
        layout.prop(s,'center')
        if s.mode == 'BLOCKS':
            layout.prop(s,'object_limit')
            layout.label(text='Separate objects; meshes are shared.',icon='INFO')
        layout.prop(s,'face_limit')
        layout.prop(s,'environment')
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator('mcenv.import_world',text='Import numeric selection',icon='IMPORT').direct_selection = True
        layout.separator()
        layout.operator('mcenv.import_world_obj',icon='FILE_3D')
        layout.label(text='OBJ cannot recover original block IDs.')
        layout.separator()
        layout.label(text=s.status[:90],icon='INFO')
        layout.label(text='Close/save Minecraft before importing.')


class MCENV_PT_sidebar_environment(bpy.types.Panel):
    bl_label = 'Environment'
    bl_idname = 'MCENV_PT_sidebar_environment'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'MCenv'
    bl_order = 1
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not context.scene.get('mcenv_preview_scene')

    def draw(self, context):
        from .ui import MCENV_PT_environment
        MCENV_PT_environment.draw(self, context)


CLASSES = (MCENV_WorldEntry,MCENV_WorldSettings,MCENV_UL_worlds,MCENV_OT_scan_worlds,
           MCENV_OT_find_world_resources,MCENV_OT_world_spawn,MCENV_OT_import_world,MCENV_OT_import_world_obj,
           MCENV_PT_sidebar,MCENV_PT_sidebar_environment)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mcenv_world = PointerProperty(type=MCENV_WorldSettings)


def unregister():
    global _ACTIVE
    if _ACTIVE:
        _ACTIVE.cancel(bpy.context)
    del bpy.types.Scene.mcenv_world
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
