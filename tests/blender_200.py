# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Blender 4.2+ --background --python, or matching PyPI bpy.
Synthetic fixtures only: no Minecraft assets redistributed.
"""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys
import tempfile
import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import mc_env as addon
from mc_env import world_materials as wm, shaders, texture_animation as animation
from mc_env.material_tools import tint_mode
addon.register()
scene = bpy.context.scene
checks = 0


def check(value, label):
    global checks
    assert value, label
    checks += 1
    print('2.0 PASS:', label, flush=True)


class Missing:
    def read(self, path): return None
    def json(self, path): return {}


def image(name, color=(.4,.4,.4,1), w=4, h=4, metadata=None):
    im = bpy.data.images.new(name, width=w, height=h, alpha=True)
    im.pixels[:] = list(color)*(w*h)
    if metadata is not None: im['mcenv_mcmeta'] = json.dumps(metadata)
    return im


owner = SimpleNamespace(scene=scene, resources=Missing(), images=[], image_cache={}, missing_textures=set())
base = image('gray.png')
owner.image_cache['minecraft:block/oak_leaves'] = base


def material(name='oak_leaves', tint=True, texture='minecraft:block/oak_leaves'):
    mat = bpy.data.materials.new(name)
    wm.prepare_material(owner, mat, texture, ('minecraft:'+name, ()), tint)
    return mat


mat = material()
check(addon.bl_info['version'] == (1,0,7), 'Version 2.0.0 registered on ' + bpy.app.version_string)
check(len(mat.node_tree.nodes)==4, 'Reference four-node grayscale tint shader')
check(len(mat.node_tree.animation_data.drivers)==3, 'Native biome drivers retained')
# Exact supplied crash path: graph order means a removed finish wrapper is
# later in the old snapshot. Repeat both transitions and manual node edits.
for iteration in range(200):
    scene.mc_env.material_saturation = 1.4
    addon.appearance.finish(scene, mat, native=True)
    scene.mc_env.material_saturation = 1
check(len(mat.node_tree.nodes)==4, '400 saturation transitions with no freed-node dereference or stacking')
# Shared finish node fans out to two shaders; remove it only once.
scene.mc_env.material_saturation = 1.3
extra = mat.node_tree.nodes.new('ShaderNodeBsdfPrincipled')
finish = next(n for n in mat.node_tree.nodes if n.get('mcenv_color_finish'))
mat.node_tree.links.new(finish.outputs['Color'], extra.inputs['Base Color'])
scene.mc_env.material_saturation = 1
check(not any(n.get('mcenv_color_finish') for n in mat.node_tree.nodes), 'Shared finish fanout removed safely')
mat.node_tree.nodes.remove(extra)
colored = image('orange_poplar_leaves.png', (.8,.2,.02,1))
owner.image_cache['minecraft:block/orange_poplar_leaves'] = colored
orange = material('orange_poplar_leaves', True, 'minecraft:block/orange_poplar_leaves')
mix = orange.node_tree.nodes['Add Color']
check(mix.mute and len(orange.node_tree.nodes)==4, 'Precolored leaves keep a muted Add Color stage')
tint_mode(scene, mix, 'ENABLE')
check(not mix.mute, 'Enable Add Color works on precolored foliage')
tint_mode(scene, mix, 'MANUAL')
check(not orange.node_tree.animation_data or len(orange.node_tree.animation_data.drivers)==0, 'Manual releases all native RGB drivers')
shaders.mix_sockets(mix)[2].default_value=(.8,.15,.03,1)
scene.frame_set(2)
check(abs(shaders.mix_sockets(mix)[2].default_value[0]-.8)<1e-6, 'Manual RGB is not overwritten on next frame')
tint_mode(scene, mix, 'AUTO')
check(mix.mute and len(orange.node_tree.animation_data.drivers)==3, 'Auto restores mute policy and biome drivers')

# Real node graph animations, including interpolation and timing while sky off.
scene.mc_env.enabled=False
scene.render.fps=20; scene.render.fps_base=1
scene.frame_start=1
atlas = image('seagrass.png', w=4, h=16, metadata={'animation': {'frametime':2,'frames':[3,{'index':1,'time':4},0], 'interpolate':True}})
# PNG pixel rows are bottom-up: frame 3 yellow, 2 blue, 1 green, 0 red.
atlas.pixels[:] = [channel for color in [(1,1,0,1),(0,0,1,1),(0,1,0,1),(1,0,0,1)] for _ in range(16) for channel in color]
owner.image_cache['minecraft:block/seagrass']=atlas
animated=material('seagrass', False, 'minecraft:block/seagrass')
group=next(n.node_tree for n in animated.node_tree.nodes if n.type=='GROUP' and n.node_tree.get('mcenv_animation'))
scene.frame_set(1)
check(abs(group.nodes['Current'].inputs[2].default_value[1])<1e-6, 'First declared frame is 3, not hardcoded zero')
scene.frame_set(2)
check(abs(group.nodes['Blend'].outputs[0].default_value-.5)<1e-6, 'Interpolation evaluates half-way in Minecraft tick time')
scene.frame_set(3)
check(abs(group.nodes['Current'].inputs[2].default_value[1]-.5)<1e-6, 'Frame changes with environment disabled')
check(len([n for n in animated.node_tree.nodes if n.type=='TEX_IMAGE'])==2, 'Interpolation uses two samplers sharing one atlas')
check(len({n.image for n in animated.node_tree.nodes if n.type=='TEX_IMAGE'})==1, 'No duplicate images or exported frame files')
scene.mc_env.texture_animate=False
check(abs(group.nodes['Current'].inputs[2].default_value[1])<1e-6, 'Disable texture animation returns declared first frame')
scene.mc_env.texture_animate=True
scene.render.fps=40; scene.frame_set(3)
check(abs(group.nodes['Blend'].outputs[0].default_value-.5)<1e-6, 'Animation respects scene FPS')
scene.frame_set(2,subframe=.5)
check(abs(group.nodes['Blend'].outputs[0].default_value-.375)<1e-6, 'Subframes evaluate for fractional playback')
scene.frame_set(1)
static_atlas=image('fire_0.png', w=4,h=16, metadata={'animation':{}})
owner.image_cache['minecraft:block/fire_0']=static_atlas
fire=material('fire',False,'minecraft:block/fire_0')
check(len([n for n in fire.node_tree.nodes if n.type=='TEX_IMAGE'])==1, 'Non-interpolated fire uses only one sampler')
fire2=material('fire',False,'minecraft:block/fire_0')
g1=next(n.node_tree for n in fire.node_tree.nodes if n.type=='GROUP' and n.node_tree.get('mcenv_animation'))
g2=next(n.node_tree for n in fire2.node_tree.nodes if n.type=='GROUP' and n.node_tree.get('mcenv_animation'))
check(g1==g2, 'Identical timeline groups shared across materials in a scene')
check(animation.bind_material(scene,fire)==0, 'Repeated texture animation detection is idempotent')

# PBR pass discovery with a local synthetic resource pack.
with tempfile.TemporaryDirectory() as temp:
    folder=Path(temp)/'assets/minecraft/textures/block'; folder.mkdir(parents=True)
    for name,color in [('stone',(.4,.4,.4,1)),('stone_n',(.5,.5,1,1)),('stone_s',(.8,.2,.3,1))]:
        im=image(name+'.png',color); im.filepath_raw=str(folder/(name+'.png')); im.file_format='PNG'; im.save()
    from mc_env.world_models import Resources
    resources=Resources(temp)
    old_resources=owner.resources; owner.resources=resources
    for mode in ('SIMPLE','SPECULAR','SEUS'):
        scene.mc_env.shader_profile=mode
        pbr=material('stone',False,'minecraft:block/stone')
        shader=pbr.node_tree.nodes['Principled BSDF']
        if mode=='SIMPLE':
            check(len([n for n in pbr.node_tree.nodes if n.type=='TEX_IMAGE'])==1, 'Simple does not load unused PBR passes')
        else:
            check(shader.inputs['Normal'].is_linked and shader.inputs['Roughness'].is_linked, mode+' discovers and connects normal/specular')
            check(pbr.node_tree.nodes['Normal Texture'].image.colorspace_settings.name=='Non-Color', mode+' normal uses non-color data')
            if mode=='SEUS':
                check(shader.inputs['Metallic'].is_linked and shader.inputs['Emission Strength'].is_linked, 'SEUS green metallic and blue emission connected')
    resources.close(); owner.resources=old_resources
scene.mc_env.shader_profile='SPECIAL'
water=material('water',True)
glass=material('glass',False)
check(any(n.type=='BSDF_GLASS' and abs(n.inputs['IOR'].default_value-1.333)<1e-5 for n in water.node_tree.nodes), 'Reference water IOR and Glass/Transparent path')
check(any(n.type=='BSDF_DIFFUSE' for n in glass.node_tree.nodes) and any(n.type=='BSDF_GLASS' for n in glass.node_tree.nodes), 'Reference glass Glass/Diffuse path')
for _ in range(10):
    scene.mc_env.material_saturation=1.2; scene.mc_env.material_saturation=1
check(not any(n.get('mcenv_color_finish') for n in glass.node_tree.nodes), 'Special surface saturation transitions also safe')
scene.mc_env.shader_profile='SIMPLE'

# Selected-only material copies, direct muting and restoring original slots.
bpy.ops.object.select_all(action='DESELECT')
bpy.ops.mesh.primitive_plane_add()
obj=bpy.context.object; obj.data.materials.append(orange)
other=obj.copy(); other.data=obj.data; scene.collection.objects.link(other)
other.select_set(False); obj.select_set(True)
check(bpy.ops.mcenv.tint_mode(mode='MUTE')=={'FINISHED'}, 'Selected-object tint operator executes')
check(obj.active_material!=other.active_material and other.active_material==orange, 'Unselected shared-mesh object unchanged')
check(bpy.ops.mcenv.restore_finish()=={'FINISHED'} and obj.active_material==orange, 'Restore Selected Shaders restores original')
# External OBJ-style graph can be converted and restored without a client JAR.
external=bpy.data.materials.new('orange_poplar_leaves'); external.use_nodes=True
tex=external.node_tree.nodes.new('ShaderNodeTexImage'); tex.image=colored
tex['MCPREP_diffuse']=True
external.node_tree.links.new(tex.outputs['Color'], external.node_tree.nodes['Principled BSDF'].inputs['Base Color'])
obj.data.materials[0]=external
check(bpy.ops.mcenv.build_reference_shaders()=={'FINISHED'}, 'External reference shader builder executes without MCprep installed')
check(not obj.active_material.get('mcenv_native') and obj.active_material.node_tree.nodes['Add Color'].mute, 'External shader not misclassified as native world material')
check(bpy.ops.mcenv.restore_finish()=={'FINISHED'} and obj.active_material==external, 'External rebuild preserves a restorable original')
# Detect metadata on external textures; repeated invocation must allocate nothing.
external.node_tree.nodes[tex.name].image=atlas
check(bpy.ops.mcenv.bind_atlas()=={'FINISHED'}, 'Selected external .mcmeta animation operator executes')
materials_before=len(bpy.data.materials)
check(bpy.ops.mcenv.bind_atlas()=={'CANCELLED'} and len(bpy.data.materials)==materials_before, 'Repeated animation detection creates no unused material copies')
check(bpy.ops.mcenv.restore_finish()=={'FINISHED'}, 'External animation can restore original mapping')

# Render guard and actual Cycles rendering, plus packed .blend reload.
addon.engine.render_begin(scene)
scene.mc_env.material_saturation=1.5
check(not any(n.get('mcenv_color_finish') for n in mat.node_tree.nodes), 'RNA saturation callbacks do not edit graph during render')
addon.engine.render_end(scene); addon.engine.flush_pending()
check(any(n.get('mcenv_color_finish') for n in mat.node_tree.nodes), 'Deferred render settings apply afterwards')
scene.mc_env.material_saturation=1
artifacts=ROOT/'artifacts'; artifacts.mkdir(exist_ok=True)
for existing in list(scene.objects):
    if existing != obj: bpy.data.objects.remove(existing, do_unlink=True)
obj.data.materials[0]=animated
# Clear any object slot override restored earlier.
obj.material_slots[0].link='DATA'
bpy.ops.object.camera_add(location=(0,0,3)); camera=bpy.context.object
camera.data.type='ORTHO'; camera.data.ortho_scale=2.2; scene.camera=camera
scene.world.use_nodes=True
scene.world.node_tree.nodes['Background'].inputs[0].default_value=(1,1,1,1)
scene.world.node_tree.nodes['Background'].inputs[1].default_value=1
scene.render.engine='CYCLES'; scene.cycles.device='CPU'; scene.cycles.samples=4; scene.cycles.use_denoising=False
scene.render.resolution_x=scene.render.resolution_y=32; scene.render.resolution_percentage=100
scene.render.filepath=str(artifacts/'animation-render.png')
bpy.ops.render.render(write_still=True)
check(Path(scene.render.filepath).is_file(), 'Actual CPU Cycles render of animated material succeeds')
# Emission isolates the texture from lighting and validates visible frames.
shader=animated.node_tree.nodes['Principled BSDF']
animated.node_tree.links.new(shader.inputs['Base Color'].links[0].from_socket, shader.inputs['Emission Color'])
shader.inputs['Emission Strength'].default_value=1
scene.render.fps=20
colors=[]
for frame in (1,2,3):
    scene.frame_set(frame)
    scene.render.filepath=str(artifacts/('atlas-frame-%d.png' % frame))
    bpy.ops.render.render(write_still=True)
    rendered=bpy.data.images.load(scene.render.filepath,check_existing=False)
    pixel=(16*32+16)*4
    colors.append(tuple(rendered.pixels[pixel:pixel+3]))
check(colors[0][0] > colors[2][0]+.2 and colors[2][1] > colors[2][0]+.2, 'Actual frame renders switch from yellow frame 3 to green frame 1')
check(colors[2][0] < colors[1][0] < colors[0][0], 'Rendered intermediate tick visibly interpolates color')
for im in (base, colored, atlas, static_atlas): im.pack()
bpy.ops.wm.save_as_mainfile(filepath=str(artifacts/'MCenv-2.0.0-test.blend'))
# Remove every group name from runtime cache, then let load handlers rebuild it.
animation._GROUPS.clear()
bpy.ops.wm.open_mainfile(filepath=str(artifacts/'MCenv-2.0.0-test.blend'))
scene=bpy.context.scene
check(bool(animation._GROUPS), 'Animation registry rebuilt on .blend load')
scene.render.fps=20; scene.frame_set(3)
restored=bpy.data.materials['seagrass']
clock=next(n.node_tree for n in restored.node_tree.nodes if n.type=='GROUP' and n.node_tree.get('mcenv_animation'))
check(abs(clock.nodes['Current'].inputs[2].default_value[1]-.5)<1e-6, 'Packed animation metadata and timing survive .blend roundtrip')
addon.unregister()
check(not animation._GROUPS, 'Unregister releases animation caches/handlers')
print('MCENV_200_ALL_PASSED:',checks,flush=True)
