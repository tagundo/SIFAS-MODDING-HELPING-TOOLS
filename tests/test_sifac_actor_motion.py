"""Numerical actor-retarget regression tests for a wholly authored skeleton."""
import math
from types import SimpleNamespace as NS
import unittest

import numpy as np

from webtools.core import sifac_actor_motion


def _quat_z(degrees):
    angle = math.radians(degrees) / 2
    return (0, 0, math.sin(angle), math.cos(angle))


def _fixture():
    layouts = [
        ("Hips", "Offset", "Hips_Position", (0, 0, 0)),
        ("Head", "Hips", "Hips", (0, 1, 0)),
        ("LeftUpLeg", "Hips", "Hips", (-.2, 0, 0)),
        ("RightUpLeg", "Hips", "Hips", (.2, 0, 0)),
        ("RightFoot", "RightUpLeg", "RightUpLeg", (0, -.7, 0)),
        ("RightToeBase", "RightFoot", "RightFoot", (0, 0, .2)),
        ("LeftArm", "Hips", "ExtraShoulder", (-.5, .75, 0)),
        ("LeftForeArm", "LeftArm", "LeftArm", (1, 0, 0)),
        ("LeftHand", "LeftForeArm", "LeftForeArm", (1, 0, 0)),
        ("LeftHandIndex1", "LeftHand", "LeftHand", (.1, 0, 0)),
    ]
    rows = []
    src_names = {}
    def source_node(name, parent, t):
        local = np.eye(4)
        local[:3, 3] = t
        src_names[name] = len(rows)
        rows.append(NS(index=len(rows), name=name, parent_index=src_names.get(parent, -1), local_matrix=NS(m=local.T)))
    source_node("Offset", None, (0, 0, 0))
    for name, parent, _, translation in layouts:
        source_node(name, parent, translation)

    target_nodes, target_ids = [], {}
    def target_node(name, parent, translation, rotation=(0, 0, 0, 1)):
        node = len(target_nodes)
        target_ids[name] = node
        target_nodes.append({"translation": translation, "rotation": rotation, "children": []})
        if parent:
            target_nodes[target_ids[parent]]["children"].append(node)
    target_node("Hips_Position", None, (2, 0, 0))
    for name, _, parent, translation in layouts:
        if name == "LeftArm":
            target_node("ExtraShoulder", "Hips", (0, 0, 0))
        if name == "Head":
            translation = (0, 2, 0)
        target_node(name, parent, translation, _quat_z(-45) if name == "LeftArm" else _quat_z(0))
    target_node("LeftArmRoll", "LeftArm", (.25, 0, 0))
    bones = [{"name": name, "node": 100 + node, "gltfNode": node} for name, node in target_ids.items()]
    tracks = [NS(bone_name="Offset", translation=[(0, (0, 0, 0)), (3, (3, 0, 0))], rotation=[], scale=[])]
    for name, _, _, _ in layouts:
        rotation = [(0, _quat_z(0)), (3, _quat_z(90))] if name == "LeftArm" else [(0, _quat_z(0))]
        scale = [(0, (1.2, 1.2, 1.2))] if name == "LeftHandIndex1" else []
        tracks.append(NS(bone_name=name, translation=[], rotation=rotation, scale=scale))
    return NS(bones=rows), NS(fps=2., end_frame=3, tracks=tracks), target_nodes, bones, target_ids


class SifacActorMotionTests(unittest.TestCase):
    def test_transfers_aim_into_a_different_arm_rest_and_preserves_target_root(self):
        model, clip, nodes, rig, indexes = _fixture()
        result = sifac_actor_motion.build_keys(model, clip, nodes, rig, first_frame=1, last_frame=3)
        np.testing.assert_array_equal(result["basis"], np.eye(3))
        np.testing.assert_array_equal(result["times"], [0, .5, 1])
        take = {(entry["node"], entry["path"]): entry["values"] for entry in result["channels"]}
        np.testing.assert_allclose(take[indexes["LeftArm"], "rotation"], [_quat_z(30), _quat_z(60), _quat_z(90)], atol=1e-7)
        np.testing.assert_allclose(take[indexes["LeftForeArm"], "rotation"], [_quat_z(0)] * 3, atol=1e-7)
        np.testing.assert_allclose(take[indexes["LeftArmRoll"], "rotation"], [_quat_z(0)] * 3, atol=1e-7)
        np.testing.assert_allclose(take[indexes["LeftHandIndex1"], "scale"], [[1.2, 1.2, 1.2]] * 3, atol=1e-7)
        np.testing.assert_allclose(take[indexes["Hips_Position"], "translation"], [[2, 0, 0], [4, 0, 0], [6, 0, 0]])
        self.assertEqual(result["coverage"]["mappedJoints"], 10)
        self.assertEqual(result["coverage"]["rollJoints"], 1)
        self.assertEqual(result["coverage"]["unmappedTracks"], ["Offset"])
        self.assertEqual(nodes[indexes["LeftArm"]]["rotation"], _quat_z(-45))

    def test_explicit_axis_map_reflects_root_trajectory(self):
        model, clip, nodes, rig, indexes = _fixture()
        basis = np.diag([-1, 1, 1])
        result = sifac_actor_motion.build_keys(model, clip, nodes, rig, first_frame=0, last_frame=3, source_to_target=basis)
        np.testing.assert_array_equal(result["basis"], basis)
        channel = next(channel for channel in result["channels"] if channel["path"] == "translation")
        np.testing.assert_allclose(channel["values"], [[2, 0, 0], [0, 0, 0], [-2, 0, 0], [-4, 0, 0]])

    def test_arm_roll_stays_continuous_across_a_half_turn(self):
        model, clip, nodes, rig, indexes = _fixture()

        def x_rotation(degrees):
            angle = math.radians(degrees) / 2
            return math.sin(angle), 0, 0, math.cos(angle)

        degrees = [170, 179, 190, 200]
        arm = next(track for track in clip.tracks if track.bone_name == "LeftArm")
        arm.rotation = list(enumerate(map(x_rotation, degrees)))
        nodes[indexes["LeftArm"]]["rotation"] = x_rotation(0)
        result = sifac_actor_motion.build_keys(model, clip, nodes, rig, first_frame=0, last_frame=3)
        roll = next(channel for channel in result["channels"] if channel["node"] == indexes["LeftArmRoll"])
        np.testing.assert_allclose(roll["values"], [x_rotation(-value / 2) for value in degrees], atol=1e-7)

    def test_rejects_invalid_cut_and_ambiguous_target_hierarchy(self):
        model, clip, nodes, rig, indexes = _fixture()
        with self.assertRaisesRegex(ValueError, "frame range"):
            sifac_actor_motion.build_keys(model, clip, nodes, rig, first_frame=0, last_frame=4)
        nodes[indexes["Head"]]["children"] = [indexes["Hips"]]
        with self.assertRaisesRegex(ValueError, "hierarchy"):
            sifac_actor_motion.build_keys(model, clip, nodes, rig, first_frame=0, last_frame=3)
