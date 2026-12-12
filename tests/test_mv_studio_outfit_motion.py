"""A replacement rig keeps body motion when exporter node indices differ."""
import struct
import unittest

from webtools.core import mv_studio_outfit_motion as outfit
from webtools.core.model_viewer import _Glb


class OutfitMotionTests(unittest.TestCase):
    def test_dance_is_bound_by_hierarchy_and_preserves_cubic_euler_data(self):
        source = _Glb()
        source.doc["nodes"] = [
            {"name": "Character", "children": [1]},
            {"name": "Move__1", "extras": {"originalName": "Move"}, "children": [2, 3]},
            {"name": "Hips__2", "extras": {"originalName": "Hips"}},
            {"name": "Skirt__3", "extras": {"originalName": "Skirt"}},
        ]
        stamps = source.attribute([0., 2.], "SCALAR", bounds=True)
        rotations = source.attribute([[0, 0, 0, 1], [.5, .5, .5, .5]], "VEC4")
        degrees = source.attribute([[0, 0, value] for value in (0, 0, 20, 20, 40, 0)], "VEC3")
        source.doc["animations"] = [{
            "name": "dance", "samplers": [{"input": stamps, "output": rotations, "interpolation": "LINEAR"}],
            "channels": [
                {"sampler": 0, "target": {"node": 3, "path": "rotation"}},
                {"sampler": 0, "target": {"node": 2, "path": "rotation"}},
            ],
            "extras": {"unityEuler": [{"channel": 1, "rotationOrder": 4, "input": stamps, "output": degrees}]},
        }]
        target = _Glb()
        target.doc["nodes"] = [
            {"name": "Hips"},
            {"name": "New costume", "children": [2, 3]},
            {"name": "Move", "children": [0]},
            {"name": "Accessory", "children": [4]},
            {"name": "Hips"},
        ]
        target.attribute([7.], "SCALAR")
        payload, metadata, partial = outfit.transfer(source.finish(), target.finish(), [
            {"name": "dance", "sourceName": "native-dance", "sourceHash": "original", "bindingComplete": True},
        ])
        self.assertTrue(partial)
        self.assertFalse(metadata[0]["bindingComplete"])
        self.assertEqual(metadata[0]["sourceName"], "native-dance")
        doc, data = outfit._unpack(payload)
        animation, = doc["animations"]
        self.assertEqual(animation["channels"], [{"sampler": 0, "target": {"node": 0, "path": "rotation"}}])
        extra, = animation["extras"]["unityEuler"]
        self.assertEqual((extra["channel"], extra["rotationOrder"]), (0, 4))
        for index, expected in ((0, (7.,)), (extra["input"], (0., 2.)),
                                (extra["output"], (0., 0., 0., 0., 0., 0., 0., 0., 20., 0., 0., 20.,
                                                   0., 0., 40., 0., 0., 0.))):
            view = doc["bufferViews"][doc["accessors"][index]["bufferView"]]
            values = struct.unpack_from(f"<{len(expected)}f", data, view["byteOffset"])
            self.assertEqual(values, expected)

    def test_matching_child_can_identify_an_animated_scene_root(self):
        source = {"nodes": [{"name": "Character", "children": [1]}, {"name": "Move", "children": [2]}, {"name": "Hips"}]}
        target = {"nodes": [{"name": "Move", "children": [1]}, {"name": "Hips"}]}
        self.assertEqual(outfit._matching_nodes(source, target), {1: 0, 2: 1})

    def test_ambiguous_bones_are_not_bound(self):
        source = {"nodes": [{"name": "A", "children": [1]}, {"name": "Move", "children": [2]}, {"name": "Hip"}]}
        target = {"nodes": [{"name": "B", "children": [1, 3]}, {"name": "Move", "children": [2]}, {"name": "Hip"},
                            {"name": "Move", "children": [4]}, {"name": "Hip"}]}
        self.assertEqual(outfit._matching_nodes(source, target), {})


if __name__ == "__main__":
    unittest.main()
