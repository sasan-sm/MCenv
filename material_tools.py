# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, undoable shader/tint operations on selected-object copies."""
from pathlib import Path
from types import SimpleNamespace
import json
import bpy
from bpy.props import EnumProperty
from .shaders import color_mix, mix_sockets, is_grayscale
from .biome_materials import flag, diffuse_images, classify, normalized


def editable_materials(context, predicate=None):
    """One copy per source per operation, shared within the selected scope.

    Retain collection indices only. CollectionProperty.add can relocate RNA.
    Existing finish bindings provide a common Restore Selected Shaders action.
    """
    from .engine import owner
    scene, cache = context.scene, {}
    records = scene.mc_env.appearance_bindings
    indices = {(r.object.as_pointer(), r.slot_index): i for i, r in enumerate(records) if r.object}
    result = []
    for obj in list(context.selected_objects):
        if (obj.type != 'MESH' or obj.library or obj.override_library or obj.data.library
                or obj.get('mcenv_owner') or len(obj.users_scene) > 1):
            continue
        for slot_index, slot in enumerate(obj.material_slots):
            old = slot.material
            if not old or not old.use_nodes or old.library: continue
            if predicate is not None and not predicate(old): continue
            index = indices.get((obj.as_pointer(), slot_index))
            if index is not None and records[index].bound == old:
                mat = old
            else:
                mat = cache.get(old.as_pointer())
                if mat is None:
                    mat = old.copy(); mat.name = old.name.split(' • MCenv', 1)[0] + ' • MCenv Shader'
                    mat['mcenv_shader_scene'] = scene
                    mat['mcenv_finish_owner'] = owner(scene)
                    cache[old.as_pointer()] = mat
                if index is None:
                    index = len(records); records.add()
                    indices[(obj.as_pointer(), slot_index)] = index
                r = records[index]
                r.object, r.slot_index, r.original, r.original_link = obj, slot_index, old, slot.link
                slot.link, slot.material = 'OBJECT', mat
                r.bound = mat
            if mat not in result: result.append(mat)
    return result


def ensure_tint(scene, mat):
    stages = [n for n in mat.node_tree.nodes if mix_sockets(n) and
              (flag(n, 'MCPREP_saturate') or n.name == 'Add Color' or n.get('mcenv_tint'))]
    if stages:
        images = diffuse_images(mat)
        kind = classify(mat)
        if not kind and images and 'leaves' in normalized(images[0].name): kind = 'FOLIAGE'
        for n in stages:
            if 'mcenv_tint_auto' not in n:
                n['mcenv_tint_auto'] = is_grayscale(images[0]) if len(images) == 1 else not n.mute
            if kind and not n.get('mcenv_native_tint') and not n.get('mcenv_tint'):
                n['mcenv_tint'], n['mcenv_baseline'] = kind, (1., 1., 1.)
        return stages
    images = diffuse_images(mat)
    if len(images) != 1: return []
    image = images[0]
    kind = classify(mat)
    if not kind:
        name = normalized(image.name)
        # Modded, precolored leaves also get a user-controllable stage.
        kind = 'FOLIAGE' if 'leaves' in name else None
    if not kind: return []
    from .engine import biome_color
    tree = mat.node_tree
    for tex in [n for n in tree.nodes if n.type == 'TEX_IMAGE' and n.image == image]:
        destinations = [edge.to_socket for edge in tex.outputs['Color'].links]
        if not destinations: continue
        n = color_mix(tree.nodes)
        n['MCPREP_saturate'] = True
        n['mcenv_tint_auto'] = is_grayscale(image)
        n['mcenv_tint'] = kind
        n['mcenv_baseline'] = (1., 1., 1.)
        n.mute = not is_grayscale(image)
        _, a, b, out = mix_sockets(n)
        b.default_value = tuple(biome_color(scene.mc_env, kind)) + (1,)
        tree.links.new(tex.outputs['Color'], a)
        for socket in destinations: tree.links.new(out, socket)
        n.location = (tex.location.x + 260, tex.location.y + 150)
        stages.append(n)
    return stages


def tint_mode(scene, node, mode):
    _, _, color, _ = mix_sockets(node)
    if 'mcenv_tint_auto' not in node:
        node['mcenv_tint_auto'] = not node.mute
    node['mcenv_tint_mode'] = mode
    node.mute = (not node['mcenv_tint_auto']) if mode == 'AUTO' else mode == 'MUTE'
    node.hide = False
    kind = node.get('mcenv_native_tint')
    if kind or mode == 'MANUAL':
        for channel in range(3): color.driver_remove('default_value', channel)
    if kind:
        if mode != 'MANUAL':
            for channel in range(3):
                driver = color.driver_add('default_value', channel).driver
                var = driver.variables.new(); var.name, var.type = 'tint', 'SINGLE_PROP'
                var.targets[0].id_type, var.targets[0].id = 'SCENE', scene
                var.targets[0].data_path = 'mcenv_world.tint_' + kind + '[%d]' % channel
                driver.expression = 'tint'
    elif node.get('mcenv_tint') and mode != 'MANUAL':
        from .biome_materials import tint_value
        color.default_value = tint_value(scene.mc_env, node)


class MCENV_OT_tint_mode(bpy.types.Operator):
    bl_idname = 'mcenv.tint_mode'
    bl_label = 'Set Selected Add Color'
    bl_description = 'Control reference Add Color on selected-object copies; Manual removes tint drivers so the color is editable'
    bl_options = {'REGISTER', 'UNDO'}
    mode: EnumProperty(items=[('AUTO','Auto','Grayscale enabled; precolored textures muted'), ('ENABLE','Enable','Force biome multiply, including precolored textures'), ('MUTE','Mute','Bypass Add Color'), ('MANUAL','Manual Color','Enable Add Color and release biome control')])

    def execute(self, context):
        from .engine import _RENDERING
        if _RENDERING or bpy.app.is_job_running('RENDER'): return {'CANCELLED'}
        count = 0
        def supports_tint(mat):
            return (any(mix_sockets(n) and (flag(n, 'MCPREP_saturate') or n.get('mcenv_tint')) for n in mat.node_tree.nodes)
                    or classify(mat) or any('leaves' in normalized(im.name) for im in diffuse_images(mat)))
        for mat in editable_materials(context, supports_tint):
            for node in ensure_tint(context.scene, mat):
                tint_mode(context.scene, node, self.mode); count += 1
        self.report({'INFO'}, f'{count} Add Color stages: {self.mode}')
        return {'FINISHED'} if count else {'CANCELLED'}


class LocalMaps:
    """Adapter for external diffuse images; never read outside sibling texture paths."""
    def __init__(self, image):
        self.path = Path(bpy.path.abspath(image.filepath, library=image.library))

    def file(self, path):
        name = path.rsplit('/', 1)[-1]
        return self.path.parent / name

    def read(self, path):
        target = self.file(path)
        return target.read_bytes() if target.is_file() and target.stat().st_size <= 16*1024*1024 else None

    def json(self, path):
        raw = self.read(path)
        return json.loads(raw) if raw else {}


class MCENV_OT_build_reference_shaders(bpy.types.Operator):
    bl_idname = 'mcenv.build_reference_shaders'
    bl_label = 'Build Reference Shaders'
    bl_description = 'Rebuild selected per-texture materials using the chosen reference model, on restorable copies. Custom shader graphs are replaced; local 0..1 UVs required'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import engine
        if engine._RENDERING or bpy.app.is_job_running('RENDER'): return {'CANCELLED'}
        if any(r.object in context.selected_objects for r in context.scene.mcenv_wireframe.objects if r.object):
            self.report({'WARNING'}, 'Remove wireframes before rebuilding shaders'); return {'CANCELLED'}
        from .world_materials import prepare_material
        from .world_models import Resources
        count, skipped = 0, 0
        def supports_rebuild(mat):
            if mat.get('mcenv_native'): return True
            images = diffuse_images(mat)
            return len(images) == 1 and images[0].source not in {'SEQUENCE', 'MOVIE', 'TILED'}
        for mat in editable_materials(context, supports_rebuild):
            native = bool(mat.get('mcenv_native'))
            if native:
                settings = context.scene.mcenv_world
                pack = bpy.path.abspath(settings.texture_pack or settings.resources)
                base = bpy.path.abspath(settings.resources) if settings.resources else ''
                if not pack:
                    skipped += 1; continue
                resources = Resources(pack, base if base != pack else '')
                texture = mat['mcenv_texture']
                state = (mat['mcenv_block'], tuple(sorted(json.loads(mat.get('mcenv_state','{}')).items())))
                tint = bool(mat.get('mcenv_tint'))
                cache = {}
            else:
                images = diffuse_images(mat)
                if len(images) != 1:
                    skipped += 1; continue
                image = images[0]
                if image.source in {'SEQUENCE', 'MOVIE', 'TILED'}:
                    skipped += 1; continue
                resources = LocalMaps(image)
                texture = 'minecraft:block/' + Path(image.filepath or image.name).stem
                state = ('minecraft:' + normalized(mat.get('mcenv_source_name', mat.name)), ())
                tint = bool(classify(mat)) or 'leaves' in state[0]
                cache = {texture: image}
            owner = SimpleNamespace(scene=context.scene, resources=resources, image_cache=cache, images=[], missing_textures=set())
            try:
                prepare_material(owner, mat, texture, state, tint)
                if not native:
                    mat['mcenv_native'] = False
                    mat['mcenv_reference_shader'] = True
                count += 1
            finally:
                if hasattr(resources, 'close'): resources.close()
        engine.sync(context.scene)
        self.report({'INFO'}, f'{count} reference shaders built; {skipped} unsupported materials skipped')
        return {'FINISHED'} if count else {'CANCELLED'}


def draw(layout, context):
    box = layout.box(); box.label(text='Texture Shaders', icon='MATERIAL')
    box.enabled = not bpy.app.is_job_running('RENDER')
    p = context.scene.mc_env
    box.prop(p, 'shader_profile')
    box.operator('mcenv.build_reference_shaders', icon='NODE_MATERIAL')
    box.label(text='Rebuild replaces custom graphs on copies.')
    box.prop(p, 'material_saturation')
    box.operator('mcenv.finish_materials', text='Improve (Preserve Existing PBR)', icon='SHADING_RENDERED')
    box.label(text='Add Color — selected materials')
    row = box.row(align=True)
    for mode, label in [('AUTO', 'Auto'), ('ENABLE', 'Enable'), ('MUTE', 'Mute')]:
        row.operator('mcenv.tint_mode', text=label).mode = mode
    box.operator('mcenv.tint_mode', text='Manual Color (Unlock Tint)').mode = 'MANUAL'
    obj = context.object
    mat = obj.active_material if obj and hasattr(obj, 'active_material') else None
    if mat and mat.use_nodes:
        for n in mat.node_tree.nodes:
            sockets = mix_sockets(n)
            if sockets and (flag(n, 'MCPREP_saturate') or n.get('mcenv_tint')):
                row = box.row(); row.prop(n, 'mute', text='Active: ' + n.name + ' muted')
                color = box.row()
                color.enabled = n.get('mcenv_tint_mode') == 'MANUAL'
                color.prop(sockets[2], 'default_value', text='Tint color')
                if not color.enabled: box.label(text='Choose Manual Color to edit biome-driven RGB.')
    box.operator('mcenv.restore_finish', icon='LOOP_BACK')


class MCENV_PT_texture_shaders(bpy.types.Panel):
    bl_label = 'Texture Shaders / Animation'
    bl_idname = 'MCENV_PT_texture_shaders'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'MCenv'

    def draw(self, context):
        draw(self.layout, context)
        self.layout.prop(context.scene.mc_env, 'texture_animate')
        self.layout.prop(context.scene.mc_env, 'texture_fps')
        self.layout.operator('mcenv.bind_atlas', text='Detect Selected .mcmeta')


CLASSES = (MCENV_OT_tint_mode, MCENV_OT_build_reference_shaders, MCENV_PT_texture_shaders)


def register():
    for cls in CLASSES: bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES): bpy.utils.unregister_class(cls)
