# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure Python preview tests; no Blender or real game assets needed."""
import importlib
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from fixtures import create_world
package = types.ModuleType('mcenv_preview_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
p = importlib.import_module(package.__name__+'.preview_data')
d = importlib.import_module(package.__name__+'.world_data')


class PreviewTests(unittest.TestCase):
    def mesh(self,reader,cx=0,cz=0,origin=(0,0,0),low=-64,high=319,limit=10000):
        yields = list(p.preview_chunk(reader,cx,cz,origin,low,high,limit))
        self.assertTrue(any(v is None for v in yields))
        return next(v for v in yields if v is not None)

    def test_initial_position(self):
        info = {'SpawnX':80,'SpawnY':64,'SpawnZ':-40,'Player':{'Pos':[-.1,70.8,30.5],'Dimension':'minecraft:the_nether'}}
        self.assertEqual(p.initial_position(info,'NETHER'),(-1,70,30))
        self.assertEqual(p.initial_position(info,'OVERWORLD'),(80,64,-40))
        self.assertEqual(p.initial_position(info,'END'),(0,64,0))
        self.assertEqual(p.initial_position({'spawn':{'pos':[4,50,-8]}},'OVERWORLD'),(4,50,-8))

    def test_selection_inclusive_reverse_negative(self):
        self.assertEqual(p.selection_bounds((3,-10,7),(-8,5,1)),(-8,-10,1,3,5,7))
        self.assertEqual(p.selection_bounds((0,0,0),(0,0,0)),(0,0,0,0,0,0))

    def test_pick_each_face_and_large_coordinate_offset(self):
        # Hit the upper face at Minecraft (-1,64,-3), offset preview origin.
        self.assertEqual(p.picked_block((.5,-.5,1),(0,0,1),(-1,64,-3)),(-1,64,-3))
        self.assertEqual(p.picked_block((1,-.5,.5),(1,0,0),(1000000,64,-1000000)),(1000000,64,-1000000))
        self.assertEqual(p.picked_block((.5,-1,.5),(0,-1,0),(0,0,0)),(0,0,0))

    def test_order_bounded_nearest_first(self):
        coords = p.chunk_order(-1,32,2)
        self.assertEqual(coords[0],(-1,2))
        self.assertEqual(len(coords),25)
        self.assertEqual(len(set(coords)),25)

    def test_culling_and_colors(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(t,{(0,0,0):'minecraft:stone',(1,0,0):'minecraft:grass_block'})
            v,f,c,clipped = self.mesh(d.WorldReader(world))
            self.assertEqual(len(f),10)
            self.assertEqual(len(v),40)
            self.assertEqual(set(c),{0,1})
            self.assertFalse(clipped)

    def test_cross_chunk_boundary_and_vertical_slice(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(t,{(15,-1,0):'minecraft:stone',(16,-1,0):'minecraft:stone',
                                    (15,0,0):'minecraft:stone'})
            reader = d.WorldReader(world)
            self.assertEqual(len(self.mesh(reader,cx=0)[1])+len(self.mesh(reader,cx=1)[1]),14)
            # Limit the preview vertically: cut faces must be capped.
            self.assertEqual(len(self.mesh(reader,cx=0,low=-1,high=-1)[1]),5)

    def test_face_limit(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(t,{(0,0,0):'minecraft:stone',(2,0,0):'minecraft:stone'})
            v,f,c,clipped = self.mesh(d.WorldReader(world),limit=7)
            self.assertEqual(len(f),7)
            self.assertEqual(len(c),7)
            self.assertTrue(clipped)

    def test_modern_dimension_layout(self):
        with tempfile.TemporaryDirectory() as t:
            world = create_world(t,{(0,0,0):'minecraft:stone'})
            target = world/'dimensions/minecraft/overworld'
            target.mkdir(parents=True)
            (world/'region').rename(target/'region')
            self.assertEqual(d.WorldReader(world).block(0,0,0)[0],'minecraft:stone')


if __name__ == '__main__': unittest.main()
