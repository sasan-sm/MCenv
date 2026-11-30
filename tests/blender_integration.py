# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Blender 4.2+: blender -b --factory-startup --python tests/blender_integration.py"""
from pathlib import Path
import sys
import tempfile
import importlib.util
from types import SimpleNamespace

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT.parent)); sys.path.insert(0,str(ROOT/'tests'))
from fixtures import create_world, create_resources, png
spec=importlib.util.spec_from_file_location('mcenv_test_addon',ROOT/'__init__.py',submodule_search_locations=[str(ROOT)])
addon=importlib.util.module_from_spec(spec); sys.modules[spec.name]=addon; spec.loader.exec_module(addon)
ImportSession=addon.world_import.ImportSession


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print('PASS:',message)


def import_collections():
    return [c for c in bpy.data.collections if 'mcenv_geometry' in c]


addon.register()
check(bpy.types.MCENV_PT_sidebar.bl_category == 'MCenv','N-sidebar registered')
check(bpy.context.scene.mcenv_world.mode == 'CHUNKS','Default optimized mode')
s = bpy.context.scene.mcenv_world

with tempfile.TemporaryDirectory(prefix='mcenv_test_') as temp:
    root=Path(temp)
    resources=create_resources(root/'resources.zip')
    blocks={(0,0,0):'minecraft:stone',(1,0,0):'minecraft:stone'}
    world=create_world(root/'saves'/'World',blocks)
    s.saves=str(root/'saves')
    check(bpy.ops.mcenv.scan_worlds()=={'FINISHED'},'Scan saves')
    check(len(s.worlds)==1,'Save metadata list')
    check(s.worlds[0].label=='Synthetic MCenv Test','World name from level.dat')
    check(bpy.ops.mcenv.world_spawn()=={'FINISHED'},'Spawn selection')
    s.min_x=s.min_y=s.min_z=0
    s.max_x=1; s.max_y=s.max_z=0
    s.resources=str(resources)
    check(bpy.ops.mcenv.import_world()=={'FINISHED'},'Direct import without MCprep')
    collection=import_collections()[-1]
    obj=list(collection.objects)[0]
    check(len(collection.objects)==1,'Combined scene groups per chunk')
    check(len(obj.data.polygons)==10,'Adjacent cube internal faces culled')
    check(all(p.normal.length>.99 for p in obj.data.polygons),'Valid face normals')
    check(len(obj.data.uv_layers)==1,'UV layer created')
    check(all(image.packed_file for image in bpy.data.images if image.name.startswith('stone')),'Texture packed for portability')
    optimized=collection

    s.mode='BLOCKS'
    check(bpy.ops.mcenv.import_world()=={'FINISHED'},'Independent block mode')
    separated=import_collections()[-1]
    # Collection sorting is name-based; select by metadata instead.
    separated=next(c for c in import_collections() if c['mcenv_geometry']=='BLOCKS')
    objects=list(separated.objects)
    check(len(objects)==2,'One object per block')
    check(objects[0].data is objects[1].data,'Meshes shared for memory efficiency')
    check(len(objects[0].data.polygons)==6,'Each block retains all its faces')
    check(sorted(tuple(o['mcenv_xyz']) for o in objects)==[(0,0,0),(1,0,0)],'Original coordinates preserved')
    check(objects[0].location != objects[1].location,'Blocks individually positioned')

    # 26.3 palettes must import real Blender geometry, not just decode in Python.
    for form in ('strings', 'modern', 'mixed'):
        s.folder = str(create_world(root / ('palette_' + form), blocks,
                                    version=5009, palette_format=form))
        for mode in ('CHUNKS', 'BLOCKS'):
            s.mode = mode
            session = ImportSession(bpy.context)
            try:
                for _ in session.run(): pass
                check(session.blocks == 2, '26.3 %s/%s reads both blocks' % (form, mode))
                expected_faces = 10 if mode == 'CHUNKS' else 12
                check(sum(len(o.data.polygons) for o in session.collection.objects) == expected_faces,
                      '26.3 %s/%s produces correct geometry' % (form, mode))
                check(all(o.data.uv_layers and o.data.materials for o in session.collection.objects),
                      '26.3 %s/%s retains UVs and materials' % (form, mode))
            finally:
                session.close(rollback=True)

    # Boundary culling must work across chunk boundaries and close area cuts.
    s.folder=str(create_world(root/'boundary',{(15,0,0):'minecraft:stone',(16,0,0):'minecraft:stone'}))
    s.mode='CHUNKS'; s.min_x=15; s.max_x=16
    check(bpy.ops.mcenv.import_world()=={'FINISHED'},'Cross-chunk direct import')
    boundary=next(c for c in import_collections() if c['mcenv_source']==s.folder)
    check(len(boundary.objects)==2,'Two chunk meshes')
    check(sum(len(o.data.polygons) for o in boundary.objects)==10,'Hidden faces removed across chunks')
    s.max_x=15
    session=ImportSession(bpy.context)
    for _ in session.run(): pass
    check(sum(len(o.data.polygons) for o in session.collection.objects)==6,'Selection cut capped')
    session.close(rollback=True)

    # A cancelled/failed import never changes existing geometry.
    s.folder=str(world); s.min_x=0; s.max_x=1; s.mode='BLOCKS'
    before=(len(bpy.data.objects),len(bpy.data.meshes),len(bpy.data.materials),len(bpy.data.images))
    session=ImportSession(bpy.context)
    for _ in session.run(): pass
    session.close(rollback=True)
    after=(len(bpy.data.objects),len(bpy.data.meshes),len(bpy.data.materials),len(bpy.data.images))
    check(before==after,'Cancel rollback removes owned objects/meshes/materials/images')

    # Exercise the modal Esc handler without a display/event-loop dependency.
    session=ImportSession(bpy.context)
    for _ in session.run(): pass
    dummy=SimpleNamespace(_session=session,_timer=None,end=lambda context:None)
    result=addon.world_import.MCENV_OT_import_world.modal(dummy,bpy.context,SimpleNamespace(type='ESC'))
    check(result=={'CANCELLED'},'Modal Esc cancellation path')
    check(before==(len(bpy.data.objects),len(bpy.data.meshes),len(bpy.data.materials),len(bpy.data.images)),'Modal Esc rolls back partial import')

    # Enforce an object limit after partial geometry was made.
    session=ImportSession(bpy.context); session.object_limit=1
    try:
        for _ in session.run(): pass
        raise AssertionError('Limit not enforced')
    except ValueError as exc:
        check('limit' in str(exc),'Object safety limit enforced')
    finally: session.close(rollback=True)
    check(before==(len(bpy.data.objects),len(bpy.data.meshes),len(bpy.data.materials),len(bpy.data.images)),'Limit failure rollback')

    # Surface extraction at a dense 16^3 volume should keep only its shell.
    dense={(x,y,z):'minecraft:stone' for y in range(16) for z in range(16) for x in range(16)}
    s.folder=str(create_world(root/'dense',dense))
    s.mode='CHUNKS'; s.min_x=s.min_y=s.min_z=0
    s.max_x=s.max_y=s.max_z=15
    session=ImportSession(bpy.context)
    for _ in session.run(): pass
    check(session.blocks==4096 and session.faces==1536,'Dense 4096-block volume extracts 1536 exterior faces')
    session.close(rollback=True)
    s.folder=str(world); s.min_x=s.min_y=s.min_z=0
    s.max_x=1; s.max_y=s.max_z=0

    # Native OBJ importer, UV/MTL preservation and nearest texture setup.
    (root/'tile.png').write_bytes(png())
    (root/'tile.mtl').write_text('newmtl tile\nKd 1 1 1\nmap_Kd tile.png\n')
    (root/'sample.obj').write_text('# Mineways synthetic test\nmtllib tile.mtl\no sample\nv 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nusemtl tile\nf 1/1 2/2 3/3 4/4\n')
    check(bpy.ops.mcenv.import_world_obj(filepath=str(root/'sample.obj'))=={'FINISHED'},'Mineways-style OBJ import without MCprep')
    obj=next(o for o in bpy.data.objects if o.get('mcenv_import_source')=='OBJ')
    check(len(obj.data.uv_layers)==1 and len(obj.data.polygons)==1,'OBJ topology and UV preserved')
    check(obj.data.materials[0].node_tree is not None,'MTL material imported')
    check(all(n.interpolation=='Closest' for n in obj.data.materials[0].node_tree.nodes if n.type=='TEX_IMAGE'),'OBJ pixel texture filtering')

    # Original environment remains operational with the new module enabled.
    check(bpy.ops.mcenv.create()=={'FINISHED'},'Original environment creation')
    check(bpy.context.scene.mc_env.enabled,'Original environment enabled')
    s.folder=str(create_world(root/'grass',{(0,0,0):'minecraft:grass_block'}))
    s.min_x=s.max_x=s.min_y=s.max_y=s.min_z=s.max_z=0
    s.resources=str(resources); s.mode='CHUNKS'
    check(bpy.ops.mcenv.import_world()=={'FINISHED'},'Tinted JSON block model import')
    check(any(mat.node_tree and mat.node_tree.animation_data and mat.node_tree.animation_data.drivers for mat in bpy.data.materials),'Biome tint connected to original scene settings')
    p=bpy.context.scene.mc_env
    p.biome='DESERT'
    expected=addon.engine.biome_color(p,'GRASS')
    check(all(abs(s.tint_grass[i]-expected[i])<1e-6 for i in range(3)),'Existing biome presets drive native tint colors')
    p.biome='CUSTOM'; p.grass_color=(.12,.23,.34)
    check(all(abs(s.tint_grass[i]-p.grass_color[i])<1e-6 for i in range(3)),'Custom biome colors drive native tints')
    native=next(c for c in import_collections() if c['mcenv_source']==s.folder)
    counts=addon.biome_materials.bind(bpy.context.scene,list(native.objects))
    check(counts['materials']==0,'Native materials protected from double biome binding')

    # Native save/load proves settings and packed material links survive.
    saved=root/'roundtrip.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved))
    check(bpy.context.scene.mc_env.enabled,'Environment survives .blend round-trip')
    check(len(import_collections())>=4,'Imported collections survive round-trip')
    check(bpy.context.scene.mcenv_world.mode=='CHUNKS','World UI settings survive round-trip')

addon.unregister()
check(not hasattr(bpy.types.Scene,'mcenv_world'),'Clean unregister')
addon.register(); addon.unregister()
check(True,'Register/unregister twice')
print('MCENV_INTEGRATION_ALL_PASSED')
