"""Native stage adapter regression tests using authored geometry only."""

from io import BytesIO
import os
from pathlib import Path
import struct
from types import SimpleNamespace as NS
import unittest

import numpy as np
from PIL import Image

from webtools.core import model_edits, sifac_native_stage, sifac_stage_geometry, sifac_stage_source


def _transform(translation, rotation, scale=(1, 1, 1)):
    matrix = np.eye(4)
    matrix[:3, :3] = model_edits._quat_matrix(rotation) * scale
    matrix[:3, 3] = translation
    return matrix


def _fixture():
    root = _transform((2, 3, -4), (0, .7071067811865476, 0, .7071067811865476), (2, .8, 1))
    joint = _transform((1, 2, 3), (0, 0, .7071067811865476, .7071067811865476), (.7, 1.2, 2))
    bind = root @ joint
    bones = [NS(index=8, parent_index=2, name="MovingPanel", local_matrix=NS(m=joint.T)),
             NS(index=2, parent_index=-1, name="Root", local_matrix=NS(m=root.T))]
    diagonal = np.sqrt(.5)
    origin = np.asarray((.1, .2, .3))
    tangent = np.asarray((1., 0., 0.))
    binormal = np.asarray((0., diagonal, -diagonal))
    normal = np.cross(tangent, binormal)
    positions = np.asarray([origin, origin + 2 * tangent, origin + .4 * binormal])

    def bake_direction(direction):
        baked = bind[:3, :3] @ direction
        return [tuple(baked / np.linalg.norm(baked))] * 3

    draw = NS(positions=positions @ bind[:3, :3].T + bind[:3, 3], triangles=[(0, 1, 2)],
              skin=[[(8, 1)]] * 3, material_name="Panel", normals=bake_direction(normal),
              tangents=bake_direction(tangent), binormals=bake_direction(binormal),
              colors=[(128, 0, 255, 64)] * 3, uvs=[(.2, .3), (.8, .3), (.2, .7)],
              uvs2=[(.1, .3), (.4, .3), (.1, .8)])
    source = NS(name="Panel", diffuse_tex="Paint", ambient=(.4, .6, .8, .9))
    output = BytesIO()
    Image.new("RGBA", (1, 1), (127, 223, 255, 128)).save(output, format="PNG")
    return NS(bones=bones, materials=[source], submeshes=[draw]), output.getvalue(), positions, normal, bind


class NativeSifacStageTests(unittest.TestCase):
    def test_rigid_draw_recovers_local_space_and_converts_exactly_once(self):
        model, png, positions, normal, bind = _fixture()
        result = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([(node["name"], node["parent"]) for node in nodes], [("Root", None), ("MovingPanel", 0)])
        local = nodes[1]["submeshes"][0]
        np.testing.assert_allclose(local["positions"], positions * [1, 1, -1], atol=1e-12)
        np.testing.assert_allclose(local["normals"], [normal * [1, 1, -1]] * 3, atol=1e-12)
        np.testing.assert_allclose(local["tangents"], [[1, 0, 0, 1]] * 3, atol=1e-12)
        self.assertEqual(local["triangles"], [[0, 2, 1]])
        np.testing.assert_allclose(local["uv0"], [[.2, .7], [.8, .7], [.2, .3]])
        np.testing.assert_allclose(local["uv1"], [[.1, .7], [.4, .7], [.1, .2]])
        np.testing.assert_allclose(local["colors"], np.array([[128, 0, 255, 64]] * 3) / 255)
        unity = [_transform(node["translation"], node["rotation"], node["scale"]) for node in nodes]
        world = unity[0] @ unity[1]
        axis = np.diag([1, 1, -1, 1])
        np.testing.assert_allclose(world, axis @ bind @ axis, atol=1e-12)
        world_vertices = np.asarray(local["positions"]) @ world[:3, :3].T + world[:3, 3]
        np.testing.assert_allclose(world_vertices, model.submeshes[0].positions * [1, 1, -1], atol=1e-12)

    def test_preserves_material_identity_with_shared_png_and_untextured_draw(self):
        model, png, _, _, _ = _fixture()
        original = model.submeshes[0]
        model.submeshes += [NS(**{**vars(original), "material_name": "PanelShadow"}),
                            NS(**{**vars(original), "material_name": "TintOnly", "skin": []})]
        model.materials += [NS(name="PanelShadow", diffuse_tex="Paint", ambient=(.4, .4, .4, 1.)),
                            NS(name="TintOnly", diffuse_tex="", ambient=(.2, .4, 1., .9))]
        result = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        self.assertEqual(result["textures"], [png])
        self.assertEqual(result["hierarchy"]["materials"], [
            {"name": "Panel", "texture": 0, "color": [.4, .6, .8, .9]},
            {"name": "PanelShadow", "texture": 0, "color": [.4, .4, .4, 1.]},
            {"name": "TintOnly", "texture": None, "color": [.2, .4, 1., .9]},
        ])
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([draw["material"] for draw in nodes[1]["submeshes"]], [0, 1])
        self.assertIsNone(nodes[2]["parent"])
        self.assertEqual(nodes[2]["submeshes"][0]["material"], 2)
        self.assertEqual(result["coverage"]["draws"], 3)

    def test_repeated_material_name_is_one_entry_only_when_its_table_fields_agree(self):
        model, png, _, _, _ = _fixture()
        model.materials.append(NS(name="Panel", diffuse_tex="Paint", ambient=(.4, .6, .8, .9)))
        result = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        self.assertEqual(result["hierarchy"]["materials"], [{"name": "Panel", "texture": 0, "color": [.4, .6, .8, .9]}])
        model.materials[-1] = NS(name="Panel", diffuse_tex="Paint", ambient=(.4, .6, .8, 1.))
        with self.assertRaisesRegex(ValueError, "ambiguous material identities"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png})

    def test_rejects_blended_skin_and_ambiguous_hierarchy(self):
        model, png, _, _, _ = _fixture()
        model.submeshes[0].skin[1] = [(8, .5), (2, .5)]
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png})
        model.bones[1].parent_index = 8
        with self.assertRaisesRegex(ValueError, "cycle"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png})

    def test_unresolved_diffuse_reports_tint_fallback(self):
        model, _, _, _, _ = _fixture()
        result = sifac_native_stage.build_hierarchy(model, {})
        self.assertEqual(result["coverage"]["unresolvedDiffuseTextures"], ["Paint"])
        self.assertIsNone(result["hierarchy"]["materials"][0]["texture"])
        self.assertEqual(result["textures"], [])

    def test_transform_cues_blend_equal_weights_then_restore_bind_pose(self):
        model, png, _, _, _ = _fixture()
        stage = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        stage["motionTakes"] = [
            NS(name=name, tracks=[NS(bone_name="MovingPanel", translation=[(0, (1, 2, z))], rotation=[], scale=[])])
            for name, z in (("Traverse", 5), ("Return", 3))]
        stage["materialTakes"] = [{"name": "Traverse"}, {"name": "Return"}]
        motions = sifac_native_stage.build_motion_curves(stage, [{"events": [
            {"start": 1., "duration": 1., "values": {"animationTake": "Traverse"}, "stageSourceCue": {"loopMode": 3}},
            {"start": 2., "duration": 2.034 - 2., "values": {"animationTake": "Traverse"}, "stageSourceCue": {"loopMode": 3}},
            {"start": 2., "duration": 1., "values": {"animationTake": "Return"}, "stageSourceCue": {"loopMode": 3}},
        ]}], 4)
        self.assertEqual(motions, [{"path": "Root/MovingPanel", "property": "localPosition.z",
                                    "keys": [[0., -3., 0., 0., True], [1., -5., 0., 0., True],
                                             [2., -4., 0., 0., True], [2.034, -3., 0., 0., True]]}])


class HeldConstantTakeTests(unittest.TestCase):
    """HOLD_RULE: a constant non-rest take whose every activation has loop mode 1 or 2 is never restored."""

    def _stage(self, takes, material=(), *, end_frame=1):
        """Constant takes of ``end_frame`` 60 fps frames (one frame by default: shorter than every lane here)."""
        model, png, _, _, _ = _fixture()
        stage = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        stage["motionTakes"] = [NS(name=name, fps=60., end_frame=end_frame,
                                   tracks=[NS(bone_name="MovingPanel", **channels)])
                                for name, channels in takes.items()]
        stage["materialTakes"] = [{"name": name} for name in material]
        return stage

    @staticmethod
    def _cues(*rows):
        return [{"events": [{"start": start, "duration": length, "values": {"animationTake": take},
                             "stageSourceCue": {"loopMode": mode}} for start, length, take, mode in rows]}]

    def test_loop_mode_1_and_2_takes_step_to_their_pose_and_hold_it(self):
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        for modes, material in (((1, 1), ()), ((2, 2), ()), ((1, 2), ("Glow",))):
            with self.subTest(modes=modes, material=material):
                stage = self._stage({"Glow": moved}, material)
                cues = self._cues((1., 1., "Glow", modes[0]), (3., .5, "Glow", modes[1]))
                self.assertEqual(sifac_native_stage.held_constant_takes(stage, cues, 6), {"Glow"})
                self.assertEqual(sifac_native_stage.build_motion_curves(stage, cues, 6),
                                 [{"path": "Root/MovingPanel", "property": "localPosition.z",
                                   "keys": [[0., -3., 0., 0., True], [1., -5., 0., 0., True]]}])

    def test_a_held_rotation_keeps_all_four_axes(self):
        stage = self._stage({"Turn": {"translation": [], "rotation": [(0, (0, 0, 0, 1))], "scale": []}})
        curves = sifac_native_stage.build_motion_curves(stage, self._cues((2., 1., "Turn", 1)), 6)
        self.assertEqual([curve["property"] for curve in curves], ["localRotation." + axis for axis in "xyzw"])
        self.assertEqual([[key[0] for key in curve["keys"]] for curve in curves], [[0., 2.]] * 4)

    def test_other_non_restoring_constant_takes_are_still_refused(self):
        """Refused by the previous rule (bindings='previous'); SAME_JOINT_RULE (the default) compiles them."""
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        other = {"translation": [(0, (1, 2, 7))], "rotation": [], "scale": []}
        cases = {
            # loop 1 and 3 without ANMT freeze attached: the pose stays (one binding, re-attached at 3).
            "a loop-mode 3 activation without an ANMT block": (
                {"Glow": moved}, ((1., 1., "Glow", 1), (3., 1., "Glow", 3)), [[0., -3.], [1., -5.]]),
            # loop 0 detaches with the reset flag: rest at the lane end.
            "a loop-mode 0 activation without an ANMT block": (
                {"Glow": moved}, ((1., 1., "Glow", 0),), [[0., -3.], [1., -5.], [2., -3.]]),
            # both freeze attached: translation is their mean from 3 s on.
            "a channel shared with another activated take": (
                {"Glow": moved, "Other": other}, ((1., 1., "Glow", 1), (3., 1., "Other", 1)),
                [[0., -3.], [1., -5.], [3., -6.]]),
        }
        for label, (takes, rows, keys) in cases.items():
            with self.subTest(label):
                stage = self._stage(takes)
                self.assertEqual(sifac_native_stage.held_constant_takes(stage, self._cues(*rows), 6), set())
                with self.assertRaisesRegex(ValueError, "needs the source clip's removal behavior"):
                    sifac_native_stage.build_motion_curves(stage, self._cues(*rows), 6, bindings="previous")
                self.assertEqual(sifac_native_stage.build_motion_curves(stage, self._cues(*rows), 6),
                                 [{"path": "Root/MovingPanel", "property": "localPosition.z",
                                   "keys": [[stamp, value, 0., 0., True] for stamp, value in keys]}])

    def test_a_channel_shared_with_a_take_the_caller_took_out_is_still_refused(self):
        """Elichika compile_takes hands build_motion_curves {**stage, "motionTakes": ordinary} without its
        time-varying takes; stage["motionTakeChannels"] (load_native) keeps their channels, so the hold does not
        depend on that split."""
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        wave = {"translation": [(0, (1, 2, 5)), (30, (1, 2, 9))], "rotation": [], "scale": []}
        stage = self._stage({"Glow": moved, "Wave": wave})
        stage["motionTakeChannels"] = {"Glow": [("MovingPanel", "translation")],
                                       "Wave": [("MovingPanel", "translation")]}
        split = {**stage, "motionTakes": [take for take in stage["motionTakes"] if take.name == "Glow"]}
        cues = self._cues((1., 1., "Glow", 1), (3., 1., "Wave", 1))
        for label, candidate in (("full", stage), ("split", split)):
            with self.subTest(label):
                self.assertEqual(sifac_native_stage.held_constant_takes(candidate, cues, 6), set())
        for bindings in sifac_native_stage.BINDING_RULES:
            with self.subTest(bindings=bindings), self.assertRaisesRegex(ValueError,
                                                                         "needs the source clip's removal behavior"):
                sifac_native_stage.build_motion_curves(split, cues, 6, bindings=bindings)
        # Wave not activated: Glow owns its channel again, split or not.
        alone = self._cues((1., 1., "Glow", 1))
        self.assertEqual(sifac_native_stage.held_constant_takes(split, alone, 6), {"Glow"})
        self.assertEqual(sifac_native_stage.motion_take_channels(stage["motionTakes"]), stage["motionTakeChannels"])

    def test_rest_pose_late_and_empty_activations_hold_nothing(self):
        rest = {"translation": [(0, (1, 2, 3))], "rotation": [], "scale": []}
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        stage = self._stage({"Rest": rest, "Glow": moved})
        cues = self._cues((1., 1., "Rest", 1), (6., 1., "Glow", 1), (2., 0., "Glow", 1))
        self.assertEqual(sifac_native_stage.held_constant_takes(stage, cues, 6), set())
        self.assertEqual(sifac_native_stage.build_motion_curves(stage, cues, 6), [])


class SameJointBindingTests(unittest.TestCase):
    """SAME_JOINT_RULE (research r18 CB11-CB15, approved; r20 could not re-verify it): translation and scale are the
    mean of the attached bindings, rotation the last attached one; the lane end freezes (loop 1/3 without ANMT),
    detaches to rest (loop 0, loop 3 with ANMT) or detaches keeping the pose (loop 1 with ANMT, loop 2)."""

    QUARTER = (0, .7071067811865476, 0, .7071067811865476)
    HALF = (.6, 0, 0, .8)

    def _stage(self, takes, material=(), **options):
        return HeldConstantTakeTests._stage(self, takes, material, **options)

    @staticmethod
    def _cues(*rows):
        """rows: (start, length, take, loop mode[, source order])."""
        return [{"events": [{"start": start, "duration": length,
                             "values": {"animationTake": take, **({"sourceCueOrder": order[0]} if order else {})},
                             "stageSourceCue": {"loopMode": mode}} for start, length, take, mode, *order in rows]}]

    def _z(self, stage, cues, **options):
        curve, = sifac_native_stage.build_motion_curves(stage, cues, 9, **options)
        self.assertEqual(curve["property"], "localPosition.z")
        return [key[:2] for key in curve["keys"]]

    def test_the_lane_end_rules(self):
        rule = sifac_native_stage._lane_end_rule
        self.assertEqual([rule(mode, False) for mode in range(4)], ["rest", "freeze", "keep", "freeze"])
        self.assertEqual([rule(mode, True) for mode in range(4)], ["rest", "keep", "keep", "rest"])
        self.assertIsNone(rule(None, False))
        self.assertIsNone(rule(4, True))
        self.assertEqual(sifac_native_stage.BINDING_RULES, ("engine", "previous"))
        for fragment in ("COULD NOT RE-VERIFY", "same frame is unverified", "r18 CB11-CB15", "CB15 corrected"):
            self.assertIn(fragment, sifac_native_stage.SAME_JOINT_RULE)

    def test_translation_is_the_mean_of_the_attached_bindings(self):
        stage = self._stage({name: {"translation": [(0, (1, 2, z))], "rotation": [], "scale": []}
                             for name, z in (("A", 5), ("B", 8), ("C", 11))})
        # A freezes attached; B detaches with the reset flag at 4 (A and C rewrite the channel: still 8); C (loop
        # 2) detaches at 6 without it, and the still-attached A rewrites the channel.
        cues = self._cues((1., 1., "A", 1), (2., 2., "B", 0), (3., 3., "C", 2))
        self.assertEqual(self._z(stage, cues), [[0., -3.], [1., -5.], [2., -6.5], [3., -8.], [6., -5.]])
        # The keep detach leaves the mean of the bindings still attached, which then rewrite the channel.
        self.assertEqual(self._z(stage, self._cues((1., 1., "C", 2), (3., 1., "B", 0))),
                         [[0., -3.], [1., -11.], [3., -8.], [4., -3.]])

    def test_rotation_follows_the_last_attached_binding(self):
        stage = self._stage({"A": {"translation": [], "rotation": [(0, self.QUARTER)], "scale": []},
                             "B": {"translation": [], "rotation": [(0, self.HALF)], "scale": []}})

        def w(cues, **options):
            curves = sifac_native_stage.build_motion_curves(stage, cues, 9, **options)
            return [key[:2] for key in curves[-1]["keys"]]

        alone = {name: w(self._cues((1., 1., name, 1)))[1][1] for name in "AB"}
        self.assertNotEqual(alone["A"], alone["B"])
        rest = w(self._cues((1., 1., "A", 1)))[0][1]
        overlap = self._cues((1., 1., "A", 1), (2., 1., "B", 1), (3., 1., "A", 1))
        # A re-activation detaches the frozen A and attaches it again at the end of the list (CB15 b).
        self.assertEqual(w(overlap), [[0., rest], [1., alone["A"]], [2., alone["B"]], [3., alone["A"]]])
        with self.assertRaisesRegex(ValueError, "needs the source clip's removal behavior"):
            sifac_native_stage.build_motion_curves(stage, overlap, 9, bindings="previous")
        # Two ANMT takes (loop 3: detach to rest) overlapping on one joint: the previous rule refuses the blend.
        material = self._stage({"A": {"translation": [], "rotation": [(0, self.QUARTER)], "scale": []},
                                "B": {"translation": [], "rotation": [(0, self.HALF)], "scale": []}}, ("A", "B"))
        overlap = self._cues((1., 1.5, "A", 3), (2., 1., "B", 3))
        with self.assertRaisesRegex(ValueError, "concurrent quaternion blending"):
            sifac_native_stage.build_motion_curves(material, overlap, 9, bindings="previous")
        curves = sifac_native_stage.build_motion_curves(material, overlap, 9)
        self.assertEqual([key[:2] for key in curves[-1]["keys"]],
                         [[0., rest], [1., alone["A"]], [2., alone["B"]], [3., rest]])
        # Cues starting at one time attach in source order (BTL event index, then record ordinal).
        same = self._cues((1., 1., "B", 1, [5, 1]), (1., 1., "A", 1, [5, 0]))
        self.assertEqual(w(same), [[0., rest], [1., alone["B"]]])
        swapped = self._cues((1., 1., "B", 1, [5, 0]), (1., 1., "A", 1, [5, 1]))
        self.assertEqual(w(swapped), [[0., rest], [1., alone["A"]]])

    def test_material_takes_rest_or_keep_at_their_lane_end(self):
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        stage = self._stage({"Glow": moved}, ("Glow",))
        self.assertEqual(self._z(stage, self._cues((1., 1., "Glow", 3))), [[0., -3.], [1., -5.], [2., -3.]])
        self.assertEqual(self._z(stage, self._cues((1., 1., "Glow", 1))), [[0., -3.], [1., -5.]])

    def test_a_loop_mode_0_main_plays_out_its_clip_before_it_rests(self):
        """CB15 corrected: a loop-mode 0 main detaches (to rest) only once it has played its clip, so a
        compile_cues(loop0='window') lane, which ends at the window, does not end its binding there."""
        moved = {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}
        stage = self._stage({"Glow": moved}, end_frame=180)  # a 3 s take
        # Unit rate: the window lane ends at 2, the clip at 1 + 3 = 4.
        self.assertEqual(self._z(stage, self._cues((1., 1., "Glow", 0))), [[0., -3.], [1., -5.], [4., -3.]])
        # Engine rate and take advance: 1 + (3 - 1/30) / 2.
        engine = [{"events": [{"start": 1., "duration": 1., "stageSourceCue": {"loopMode": 0},
                               "values": {"animationTake": "Glow", "speed": 2., "clipIn": 1 / 30}}]}]
        self.assertEqual(self._z(stage, engine), [[0., -3.], [1., -5.], [1. + (3 - 1 / 30) / 2, -3.]])
        # The next activation of the cue (stop(1): detach, then attach again) cuts it; the duration caps it.
        self.assertEqual(self._z(stage, self._cues((1., 1., "Glow", 0), (3., 1., "Glow", 0))),
                         [[0., -3.], [1., -5.], [6., -3.]])
        curve, = sifac_native_stage.build_motion_curves(stage, self._cues((1., 1., "Glow", 0)), 2.5)
        self.assertEqual([key[:2] for key in curve["keys"]], [[0., -3.], [1., -5.]])
        # A compile_cues(loop0='clip_end') lane already ends where the clip does: its lane end is kept.
        clip_end = [{"events": [{"start": 1., "duration": .5, "stageSourceCue": {"loopMode": 0},
                                 "values": {"animationTake": "Glow", "laneEnd": "clip_end"}}]}]
        self.assertEqual(self._z(stage, clip_end), [[0., -3.], [1., -5.], [1.5, -3.]])
        # The previous rule still refuses the non-ANMT loop-mode 0 take.
        with self.assertRaisesRegex(ValueError, "needs the source clip's removal behavior"):
            sifac_native_stage.build_motion_curves(stage, self._cues((1., 1., "Glow", 0)), 9, bindings="previous")
        broken = {**stage, "motionTakes": [NS(name="Glow", tracks=stage["motionTakes"][0].tracks)]}
        with self.assertRaisesRegex(ValueError, "needs its length for the loop-mode 0 detach"):
            sifac_native_stage.build_motion_curves(broken, self._cues((1., 1., "Glow", 0)), 9)
        self.assertIn("loop0='window'", sifac_native_stage.SAME_JOINT_RULE)

    def test_unknown_removal_and_bad_options_are_refused(self):
        stage = self._stage({"Glow": {"translation": [(0, (1, 2, 5))], "rotation": [], "scale": []}})
        with self.assertRaisesRegex(ValueError, "needs the source clip's removal behavior"):
            sifac_native_stage.build_motion_curves(stage, self._cues((1., 1., "Glow", None)), 9)
        with self.assertRaisesRegex(ValueError, "same-joint binding rule"):
            sifac_native_stage.build_motion_curves(stage, self._cues((1., 1., "Glow", 1)), 9, bindings="mean")


def _repeated_name_bones():
    """Two sibling sets that each own a 'Leaf', as st019's house_set_* rows."""
    return [NS(index=index, parent_index=parent, name=name, local_matrix=NS(m=_transform((index, 0, 0), (0, 0, 0, 1)).T))
            for index, parent, name in ((0, -1, "Root"), (1, 0, "SetA"), (2, 1, "Leaf"), (3, 0, "SetB"),
                                        (4, 3, "Leaf"))]


class RepeatedJointNameTests(unittest.TestCase):
    def test_repeated_names_under_different_parents_keep_their_index_identity(self):
        nodes, indices, _ = sifac_native_stage._joints(_repeated_name_bones())
        self.assertEqual([node["name"] for node in nodes], ["Root", "SetA", "SetB", "Leaf", "Leaf"])
        self.assertEqual((indices[2], indices[4]), (3, 4))
        self.assertEqual([nodes[nodes[indices[leaf]]["parent"]]["name"] for leaf in (2, 4)], ["SetA", "SetB"])
        bones = _repeated_name_bones()
        bones[4].parent_index = 1
        with self.assertRaisesRegex(ValueError, "ambiguous joint identities"):
            sifac_native_stage._joints(bones)

    def test_a_take_may_bind_unique_names_but_never_a_repeated_one(self):
        nodes, _, _ = sifac_native_stage._joints(_repeated_name_bones())
        stage = {"hierarchy": {"nodes": nodes}, "materialTakes": [{"name": "Move"}]}
        cue = [{"events": [{"start": 1., "duration": 1., "values": {"animationTake": "Move"},
                            "stageSourceCue": {"loopMode": 3}}]}]
        for name, expected in (("SetB", ["Root/SetB"]), ("Leaf", None)):
            stage["motionTakes"] = [NS(name="Move", tracks=[
                NS(bone_name=name, translation=[(0, (9, 9, 9))], rotation=[], scale=[])])]
            with self.subTest(name=name):
                if expected is None:
                    with self.assertRaisesRegex(ValueError, "repeated stage joint"):
                        sifac_native_stage.build_motion_curves(stage, cue, 4)
                else:
                    curves = sifac_native_stage.build_motion_curves(stage, cue, 4)
                    self.assertEqual(sorted({curve["path"] for curve in curves}), expected)

    def test_preview_skeleton_keeps_repeated_names_but_does_not_bind_them(self):
        glb = NS(doc={"nodes": [], "scenes": [{"nodes": []}]})
        lookup, names, _ = sifac_stage_geometry._skeleton(glb, _repeated_name_bones())
        self.assertEqual([node["name"] for node in glb.doc["nodes"]], ["Root", "SetA", "Leaf", "SetB", "Leaf"])
        self.assertEqual((names["SetB"], names["Leaf"], lookup[4]), (3, None, 4))
        clip = NS(fps=60, end_frame=1, tracks=[NS(bone_name="Leaf", translation=[(0, (0, 0, 0))], rotation=[],
                                                  scale=[])])
        with self.assertRaisesRegex(ValueError, "repeated stage joint"):
            sifac_stage_geometry._animations(glb, [clip], names)
        bones = _repeated_name_bones()
        bones[4].parent_index = 1
        with self.assertRaisesRegex(ValueError, "ambiguous joint identities"):
            sifac_stage_geometry._skeleton(NS(doc={"nodes": [], "scenes": [{"nodes": []}]}), bones)


_AXIS = np.diag([1., 1., -1., 1.])


def _affine(seed):
    """A non-orthogonal affine source MTXP matrix (column convention)."""
    rng = np.random.default_rng(seed)
    matrix = np.eye(4)
    matrix[:3, :3] = _transform((0, 0, 0), _unit(rng.normal(size=4)))[:3, :3] * [1.3, .8, 1.1]
    matrix[:3, 3] = rng.normal(size=3)
    return matrix


def _unit(values):
    return values / np.linalg.norm(values)


def _skinned_fixture():
    """Root -> A -> B and a flag-like draw: two vertices on A, two on B, one-hot weights in any lane.

    Like the BML MTXP, each joint k stores F_k with world_k(t) = W_k(t) F_k v_raw; Noesis bakes the vertices
    with P = W_k0 F_k0 of vertex 0's joint. The F_k here are arbitrary affine matrices, so the test checks
    the formula rather than the st011 identity F_k W_k = A.
    """
    root = _transform((2, 3, -4), (0, .7071067811865476, 0, .7071067811865476), (2, .8, 1))
    a = _transform((1, 2, 3), (0, 0, .7071067811865476, .7071067811865476), (.7, 1.2, 2))
    b = _transform((0, 1.5, 0), _unit(np.asarray((.2, .1, 0, 1.))))
    bones = [NS(index=2, parent_index=-1, name="Root", local_matrix=NS(m=root.T)),
             NS(index=8, parent_index=2, name="A", local_matrix=NS(m=a.T)),
             NS(index=9, parent_index=8, name="B", local_matrix=NS(m=b.T))]
    worlds = {2: root, 8: root @ a, 9: root @ a @ b}
    files = {8: _affine(1), 9: _affine(2)}
    raw = np.asarray([[.1, .2, .3], [1., .2, -.4], [.3, 1.1, .2], [-.5, .4, .9]])
    pre = worlds[8] @ files[8]
    baked = raw @ pre[:3, :3].T + pre[:3, 3]
    draw = NS(positions=baked, triangles=[(0, 1, 2), (1, 3, 2)],
              skin=[[(8, 1.)], [(9, 0.), (8, 1.)], [(9, 1.)], [(8, 0.), (9, 1.)]], material_name="Flag",
              normals=[(0., 1., 0.)] * 4, tangents=[], binormals=[], colors=[(255, 255, 255, 255)] * 4,
              uvs=[(0, 0), (1, 0), (0, 1), (1, 1)], uvs2=[], bind_transform=NS(m=pre.T))
    source = NS(name="Flag", diffuse_tex="", ambient=(1., 1., 1., 1.))
    model = NS(bones=bones, materials=[source], submeshes=[draw])
    palettes = {id(draw): (draw, {joint: NS(m=matrix.T) for joint, matrix in files.items()}, 4, 0)}
    return model, palettes, raw, worlds, files


class NativeSifacStageSkinnedDrawTests(unittest.TestCase):
    """A1: a multi-joint draw with one full-weight joint per vertex, behind ``skinned_draws`` (default off)."""

    def test_default_still_rejects_the_multi_joint_draw(self):
        model, palettes, *_ = _skinned_fixture()
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_native_stage.build_hierarchy(model, {})
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_native_stage.build_hierarchy(model, {}, bind_palettes=palettes)

    def test_rigid_and_static_draws_are_unchanged_with_the_option(self):
        model, png, *_ = _fixture()
        original = model.submeshes[0]
        model.submeshes.append(NS(**{**vars(original), "skin": []}))
        default = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        skinned = sifac_native_stage.build_hierarchy(model, {"Paint": png}, skinned_draws=True)
        self.assertEqual(skinned["hierarchy"], default["hierarchy"])
        self.assertEqual(skinned["skinnedDraws"], [])
        self.assertEqual(skinned["coverage"], {**default["coverage"], "skinnedDraws": 0})
        self.assertNotIn("skinnedDraws", default)
        model.submeshes[0].skin[1] = [(8, .5), (2, .25)]  # blended, still one draw: the rigid check is unchanged
        palettes = {id(model.submeshes[0]): (model.submeshes[0], {}, 4, 0)}
        with self.assertRaisesRegex(ValueError, "weighted joints per vertex whose weights sum to 1"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png}, skinned_draws=True, bind_palettes=palettes)

    def test_skinned_row_reproduces_the_engine_skin_at_rest_and_in_motion(self):
        model, palettes, raw, worlds, files = _skinned_fixture()
        result = sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([(node["name"], node["parent"]) for node in nodes],
                         [("Root", None), ("A", 0), ("B", 1), ("StageSkin0", None)])
        self.assertNotIn("submeshes", nodes[3])
        self.assertEqual((nodes[3]["translation"], nodes[3]["rotation"], nodes[3]["scale"]),
                         ([0., 0., 0.], [0., 0., 0., 1.], [1., 1., 1.]))
        row, = result["skinnedDraws"]
        self.assertEqual(set(row), {"node", "submesh", "bones", "bindPoses", "joints", "weights"})
        self.assertEqual((row["node"], row["bones"], row["submesh"]["material"]), (3, [1, 2], 0))
        self.assertEqual(row["joints"], [[0, 0, 0, 0], [0, 0, 0, 0], [1, 0, 0, 0], [1, 0, 0, 0]])
        self.assertEqual(row["weights"], [[1., 0., 0., 0.]] * 4)
        self.assertEqual(row["submesh"]["triangles"], [[0, 2, 1], [1, 2, 3]])
        self.assertEqual(result["coverage"]["skinnedDraws"], 1)
        unity = [_transform(node["translation"], node["rotation"], node["scale"]) for node in nodes]
        np.testing.assert_allclose(unity[0] @ unity[1] @ unity[2], _AXIS @ worlds[9] @ _AXIS, atol=1e-12)
        binds = [np.asarray([[bind[f"e{r}{c}"] for c in range(4)] for r in range(4)]) for bind in row["bindPoses"]]
        positions = np.column_stack((row["submesh"]["positions"], np.ones(4)))
        joints = [8, 8, 9, 9]
        for moved in (False, True):
            pose = dict(worlds)
            if moved:
                bend = _transform((.1, -.2, .3), _unit(np.asarray((.3, -.2, .1, 1.))), (1., 1.1, .9))
                pose[8] = worlds[8] @ bend
                pose[9] = pose[8] @ np.linalg.inv(worlds[8]) @ worlds[9] @ bend
            for vertex, joint in enumerate(joints):
                skinned = (_AXIS @ pose[joint] @ _AXIS) @ binds[[8, 9].index(joint)] @ positions[vertex]
                engine = pose[joint] @ files[joint] @ np.append(raw[vertex], 1.)
                np.testing.assert_allclose(skinned, _AXIS @ engine, atol=1e-12)

    def test_skinned_draws_need_unit_sum_joints_a_blended_weight_count_and_an_authored_palette(self):
        model, palettes, *_ = _skinned_fixture()
        draw = model.submeshes[0]
        mapping = palettes[id(draw)][1]
        with self.assertRaisesRegex(ValueError, "unambiguous authored MTXP palette"):
            sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True)
        for entry in ((draw, None, 4, 0), (draw, mapping), (NS(), mapping, 4, 0)):
            with self.assertRaisesRegex(ValueError, "unambiguous authored MTXP palette"):
                sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes={id(draw): entry})
        with self.assertRaisesRegex(ValueError, "missing a weighted joint"):
            sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes={
                id(draw): (draw, {8: mapping[8]}, 4, 0)})
        # BML weight count 0 and 7+ set no engine skin bit, and 1 is a palette index without a weight.
        for count in (None, 0, 1, 7, 8):
            with self.assertRaisesRegex(ValueError, f"BML weight count {count}, which the engine does not blend"):
                sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True,
                                                   bind_palettes={id(draw): (draw, mapping, count, 0)})
        with self.assertRaisesRegex(ValueError, "decoded joint weights the engine does not read"):
            sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True,
                                               bind_palettes={id(draw): (draw, mapping, 5, 1)})
        model.bones += [NS(index=index, parent_index=9, name=f"C{index}", local_matrix=NS(m=np.eye(4)))
                        for index in (10, 11, 12)]
        five = [(2, .2), (8, .2), (9, .2), (10, .2), (11, .2)]  # more than the four pairs of weight count 2-4
        for influences in ([(9, .5)], [], [(8, 1.), (8, 1.)], [(8, .3), (9, .6)], [(8, .5), (9, .502)], five):
            draw.skin[1] = influences
            with self.assertRaisesRegex(ValueError, "1 to 4 weighted joints per vertex whose weights sum to 1"):
                sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)
        draw.skin[1] = five + [(12, .1), (2, -0.)]  # seven joints exceed the six pairs of weight count 5-6
        with self.assertRaisesRegex(ValueError, "1 to 6 weighted joints per vertex whose weights sum to 1"):
            sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True,
                                               bind_palettes={id(draw): (draw, mapping, 6, 0)})
        draw.skin[1] = [(8, float("nan"))]  # invalid weights keep the rigid path's own error
        model.bones = model.bones[:3]
        with self.assertRaisesRegex(ValueError, "invalid joint weights"):
            sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)


class _Arc:
    def __init__(self, name, result):
        self.name, self.result, self.has_model, self.animations = name, result, True, []

    def read(self, reader):
        self.bone_maps = [[8, 9], [8, 8], [5]]
        self.mtx_palettes = [["m8", "m9"], ["m8", "m8"], []]
        self.drawn = [self._build_submesh(NS(buff_flag=1, bone_map_idx=index), 0, 0) for index in range(4)]
        self.drawn.append(self._build_submesh(NS(buff_flag=0, bone_map_idx=0), 0, 0))
        rows = [bytearray(0x34), bytearray(0x34)]  # stride 0x34: Weights0 +0x0c, Weights1 +0x20, Indices1 +0x30
        struct.pack_into("<4f", rows[0], 0x20, .5, .5, 0., 0.)
        struct.pack_into("<4f", rows[1], 0x20, .5, .4, 0., .1)
        for count, data in ((5, rows[0] + rows[1]), (6, rows[0] * 2), (4, rows[1] * 2)):
            self.drawn.append(self._build_submesh(NS(buff_flag=1, bone_map_idx=0, weight_count=count, stride=0x34,
                                                     vert_count=2, vert_buff=data), 0, 0))

    def _build_submesh(self, mesh, node_index, material_index):
        return NS(slot=mesh.bone_map_idx)

    def build_model(self):
        return NS(submeshes=self.drawn)


class SourceBindPaletteTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.bmarc = NS(_Arc=_Arc, ParsedArchive=lambda name: NS(name=name), BinaryReader=bytes,
                        is_bmarc=lambda data: data.startswith(b"BMAR104\0"),
                        parse_bmarc=lambda data, name: self.calls.append(name) or NS(model="plain"))
        self.data = b"BMAR104\0ARC\0" + bytes(4) + struct.pack("<I", 0) + bytes(36)

    def test_default_parse_is_unchanged_and_the_option_keeps_each_skinned_palette(self):
        self.assertEqual(sifac_stage_source._parse_bmarc(self.data, "m.bmarc", self.bmarc).model, "plain")
        self.assertEqual(self.calls, ["m.bmarc"])
        palettes = {}
        result = sifac_stage_source._parse_bmarc(self.data, "m.bmarc", self.bmarc, bind_palettes=palettes)
        self.assertEqual(self.calls, ["m.bmarc"])
        draws = result.model.submeshes
        self.assertEqual(set(palettes), {id(draw) for draw in draws[:4] + draws[5:]})
        self.assertEqual([palettes[id(draw)] for draw in draws[:4]],
                         [(draws[0], {8: "m8", 9: "m9"}, None, 0), (draws[1], None, None, 0),
                          (draws[2], None, None, 0), (draws[3], None, None, 0)])
        # The weight count rides along; for five or six pairs the decoder also reads Weights1.zw (+0x28), which
        # the engine does not skin with, so each vertex with a nonzero one there is counted.
        self.assertEqual([palettes[id(draw)][2:] for draw in draws[5:]], [(5, 1), (6, 0), (4, 0)])

    def test_blended_vertices_keep_their_authored_weights_and_skin_linearly(self):
        """st014/st015/st105 flags: two joints per seam vertex (0.3/0.7, 0.25/0.75, ...), summing to 1."""
        model, palettes, raw, worlds, files = _skinned_fixture()
        draw = model.submeshes[0]
        draw.skin[1] = [(9, .7), (8, .3)]
        draw.skin[3] = [(8, .25), (9, 0.), (8, .5), (9, .25)]  # a repeated joint adds up
        row, = sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)["skinnedDraws"]
        self.assertEqual(row["bones"], [1, 2])
        self.assertEqual(row["joints"], [[0, 0, 0, 0], [0, 1, 0, 0], [1, 0, 0, 0], [0, 1, 0, 0]])
        self.assertEqual(row["weights"], [[1., 0., 0., 0.], [.3, .7, 0., 0.], [1., 0., 0., 0.], [.75, .25, 0., 0.]])
        binds = [np.asarray([[bind[f"e{r}{c}"] for c in range(4)] for r in range(4)]) for bind in row["bindPoses"]]
        positions = np.column_stack((row["submesh"]["positions"], np.ones(4)))
        bend = _transform((.1, -.2, .3), _unit(np.asarray((.3, -.2, .1, 1.))), (1., 1.1, .9))
        pose = {8: worlds[8] @ bend}
        pose[9] = pose[8] @ np.linalg.inv(worlds[8]) @ worlds[9] @ bend
        for vertex in range(4):
            unity = sum(weight * (_AXIS @ pose[(8, 9)[joint]] @ _AXIS) @ binds[joint] @ positions[vertex]
                        for joint, weight in zip(row["joints"][vertex], row["weights"][vertex]) if weight)
            engine = sum(weight * pose[joint] @ files[joint] @ np.append(raw[vertex], 1.)
                         for joint, weight in draw.skin[vertex] if weight)
            np.testing.assert_allclose(unity, _AXIS @ engine, atol=1e-12)


class SkinWeightReductionTests(unittest.TestCase):
    """Port reduction for the four-bone Unity 2018.4 skin (maintainer decision 2026-12-11; st003 kamome)."""

    def _five_joint_fixture(self, count=5):
        model, palettes, *_ = _skinned_fixture()
        draw = model.submeshes[0]
        draw.name = "kamome"
        model.bones += [NS(index=index, parent_index=9, name=f"C{index}", local_matrix=NS(m=np.eye(4)))
                        for index in (10, 11, 12)]
        mapping = {**palettes[id(draw)][1], **{joint: NS(m=np.eye(4)) for joint in (2, 10, 11, 12)}}
        return model, draw, {id(draw): (draw, mapping, count, 0)}

    def test_more_than_four_joints_keep_the_four_largest_renormalized(self):
        model, draw, palettes = self._five_joint_fixture()
        authored = [(2, .1), (8, .2), (9, .7)]  # sums to 0.9999999999999999: within 1e-6, kept as authored
        draw.skin = [[(11, .2), (10, .2), (9, .2), (8, .2), (2, .2)],  # a tie keeps the lower joint indices
                     [(8, .5), (12, .04), (9, .3), (11, .06), (10, .1)],
                     authored,
                     [(8, .6), (9, .40005)]]  # four or fewer joints, sum off by 5e-5: renormalized only
        result = sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)
        row, = result["skinnedDraws"]
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([nodes[bone]["name"] for bone in row["bones"]], ["Root", "A", "B", "C10", "C11"])
        self.assertEqual(row["joints"], [[0, 1, 2, 3], [1, 2, 3, 4], [0, 1, 2, 0], [1, 2, 0, 0]])
        np.testing.assert_allclose(row["weights"], [[.25] * 4, np.asarray([.5, .3, .1, .06]) / .96,
                                                    [.1, .2, .7, 0.], [.6 / 1.00005, .40005 / 1.00005, 0., 0.]],
                                   rtol=0, atol=1e-15)
        self.assertEqual(row["weights"][2], [.1, .2, .7, 0.])  # bit for bit
        self.assertTrue(all(abs(sum(weights) - 1) <= 1e-15 for weights in row["weights"][:2] + row["weights"][3:]))
        record, = result["skinWeightReductions"]
        self.assertEqual(record, {"draw": "kamome", "carrier": "StageSkin0", "material": "Flag", "weightCount": 5,
                                  "vertices": 4, "maxSourceInfluences": 5, "reducedVertices": 2,
                                  "renormalizedOnlyVertices": 1, "maxDroppedWeight": .2})
        note = sifac_native_stage.reduction_note(record)
        self.assertTrue(note.startswith("Port reduction, not a source rule: skinned draw kamome (Flag, BML weight "
                                        "count 5, up to 5 joints per vertex) keeps the 4 largest"))
        self.assertIn("on 2 of 4 vertices (largest dropped weight 0.2); 1 more vertices are only renormalized", note)

    def test_six_pairs_reduce_and_exact_draws_record_nothing(self):
        model, draw, palettes = self._five_joint_fixture(6)
        draw.skin[1] = [(2, .3), (8, .25), (9, .2), (10, .15), (11, .06), (12, .04)]
        result = sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True, bind_palettes=palettes)
        self.assertEqual(result["skinnedDraws"][0]["joints"][1], [0, 1, 2, 3])
        np.testing.assert_allclose(result["skinnedDraws"][0]["weights"][1], np.asarray([.3, .25, .2, .15]) / .9,
                                   rtol=0, atol=1e-15)
        self.assertEqual(result["skinWeightReductions"][0]["maxDroppedWeight"], .06)
        exact, palettes, *_ = _skinned_fixture()
        result = sifac_native_stage.build_hierarchy(exact, {}, skinned_draws=True, bind_palettes=palettes)
        self.assertNotIn("skinWeightReductions", result)

    def test_the_preview_and_the_native_path_share_one_tie_break(self):
        merged = {11: .2, 10: .2, 9: .2, 8: .2, 2: .2, 12: .3}
        self.assertEqual(sifac_stage_geometry.strongest_influences(merged), [(12, .3), (2, .2), (8, .2), (9, .2)])
        self.assertEqual(sifac_stage_geometry._weights([(11, .2), (10, .2), (9, .2), (8, .2), (2, .2)],
                                                       {joint: joint for joint in (2, 8, 9, 10, 11)}),
                         [(2, .25), (8, .25), (9, .25), (10, .25)])


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceSkinnedFlagTests(unittest.TestCase):
    """st011 BML ``flag``: 350 vertices, 448 triangles, 9 weighted joints, one influence per vertex."""

    def test_st011_flag_is_one_skinned_draw_with_its_authored_binds(self):
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_stage_source.load_native(Path(_PACS) / "st011.pac")
        stage = sifac_stage_source.load_native(Path(_PACS) / "st011.pac", skinned_draws=True)
        nodes = stage["hierarchy"]["nodes"]
        row, = stage["skinnedDraws"]
        self.assertEqual((nodes[row["node"]]["name"], row["node"], len(nodes)), ("StageSkin0", 82, 83))
        material = stage["hierarchy"]["materials"][row["submesh"]["material"]]["name"]
        self.assertEqual((material, len(row["submesh"]["positions"]), len(row["submesh"]["triangles"])),
                         ("flag_mt", 350, 448))
        self.assertEqual([nodes[bone]["name"] for bone in row["bones"]],
                         ["Bone001", "Bone006", "Bone008", "Bone002", "Bone009", "Bone003", "Bone010", "Bone004",
                          "Bone011"])
        self.assertEqual(np.bincount(np.asarray(row["joints"])[:, 0]).tolist(), [5, 310, 5, 5, 5, 5, 5, 5, 5])
        self.assertEqual(stage["coverage"]["skinnedDraws"], 1)
        self.assertNotIn("skinWeightReductions", stage)
        # The authored MTXP binds equal the inverse rest worlds of the joints (F_k W_k = the BML axis node A)
        # to the source's own float precision; they are used as authored, never replaced.
        worlds = []
        for node in nodes:
            local = _transform(node["translation"], node["rotation"], node["scale"])
            worlds.append(local if node["parent"] is None else worlds[node["parent"]] @ local)
        for bone, bind in zip(row["bones"], row["bindPoses"]):
            matrix = np.asarray([[bind[f"e{r}{c}"] for c in range(4)] for r in range(4)])
            self.assertLess(np.abs(matrix @ worlds[bone] - np.eye(4)).max(), 2e-5)


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceBlendedFlagTests(unittest.TestCase):
    """st014, st015, st105 flags_mt: draws over several joints with two authored weights on the seam vertices."""

    # stage -> per skinned draw (vertices, weighted joints, vertices with two weights)
    EXPECTED = {"st014": [(479, 8, 33), (479, 8, 33)], "st015": [(900, 2, 60), (463, 2, 30), (463, 2, 30)],
                "st105": [(895, 2, 58), (900, 2, 60), (895, 2, 58), (900, 2, 60)]}

    def test_blended_flags_load_as_skinned_draws_with_their_authored_weights(self):
        for name, expected in self.EXPECTED.items():
            with self.subTest(stage=name):
                path = Path(_PACS) / f"{name}.pac"
                with self.assertRaisesRegex(ValueError, "rigidly bound"):
                    sifac_stage_source.load_native(path)
                stage = sifac_stage_source.load_native(path, skinned_draws=True)
                materials = stage["hierarchy"]["materials"]
                rows = stage["skinnedDraws"]
                self.assertEqual({materials[row["submesh"]["material"]]["name"] for row in rows}, {"flags_mt"})
                weights = [np.asarray(row["weights"]) for row in rows]
                self.assertEqual([(len(row["submesh"]["positions"]), len(row["bones"]),
                                   int(((weight > 0).sum(axis=1) == 2).sum())) for row, weight in zip(rows, weights)],
                                 expected)
                for weight in weights:
                    self.assertLessEqual(np.abs(weight.sum(axis=1) - 1).max(), 1e-6)
                    self.assertTrue(((weight > 0).sum(axis=1) <= 2).all())
                self.assertNotIn("skinWeightReductions", stage)
                self.assertFalse([note for note in stage["notes"] if note.startswith("Port reduction")])

    def test_st003_kamome_keeps_its_four_largest_weights_and_records_the_reduction(self):
        """BML seagull (kamome_mt), weight count 5: nonzero influences 1:212, 2:648, 3:1644, 4:37, 5:339."""
        path = Path(_PACS) / "st003.pac"
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_stage_source.load_native(path)
        stage = sifac_stage_source.load_native(path, skinned_draws=True)
        row, = stage["skinnedDraws"]
        self.assertEqual((stage["hierarchy"]["materials"][row["submesh"]["material"]]["name"],
                          len(row["submesh"]["positions"]), len(row["bones"])), ("kamome_mt", 2880, 90))
        weights = np.asarray(row["weights"])
        self.assertEqual(np.bincount((weights > 0).sum(axis=1)).tolist(), [0, 212, 648, 1644, 37 + 339])
        self.assertLessEqual(np.abs(weights.sum(axis=1) - 1).max(), 1e-6)
        record, = stage["skinWeightReductions"]
        self.assertAlmostEqual(record.pop("maxDroppedWeight"), .0017011, delta=1e-7)
        self.assertEqual(record, {"draw": "seagull", "carrier": "StageSkin0", "material": "kamome_mt",
                                  "weightCount": 5, "vertices": 2880, "maxSourceInfluences": 5,
                                  "reducedVertices": 339, "renormalizedOnlyVertices": 7})
        note, = [note for note in stage["notes"] if note.startswith("Port reduction")]
        self.assertIn("seagull (kamome_mt, BML weight count 5, up to 5 joints per vertex)", note)
        self.assertIn("on 339 of 2880 vertices (largest dropped weight 0.00170112); 7 more vertices", note)


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceSecondUvTests(unittest.TestCase):
    """ANALYSIS2 1.1 / A9: 84 stage draws take engine key bit 11 (MESH +0x61 bit 2, 0x472305..0x472311), and with it
    the ll3model vertex programs put IN.TexCoord1 into the TexCoord0.zw interpolant; each needs its uv1."""

    EXPECTED = {"st001": 7, "st002": 7, "st014": 7, "st016": 2, "st018": 5, "st019": 1, "st102": 14, "st103": 18,
                "st104": 11, "st106": 4, "st108": 8}

    def test_every_draw_with_a_second_uv_set_keeps_uv1(self):
        from collections import Counter
        from webtools.core import sifac_shader_table
        found = {}
        for name, count in self.EXPECTED.items():
            with self.subTest(stage=name):
                path = Path(_PACS) / f"{name}.pac"
                draws = sifac_shader_table.read_stage_mad(path)["draws"]
                wanted = Counter(draw["material"] for draw in draws if draw["meshFlags"] & 4)
                stage = sifac_stage_source.load_native(path, skinned_draws=True)
                materials = stage["hierarchy"]["materials"]
                submeshes = [submesh for node in stage["hierarchy"]["nodes"] for submesh in node.get("submeshes", ())]
                submeshes += [row["submesh"] for row in stage.get("skinnedDraws", ())]
                self.assertEqual(len(submeshes), len(draws))
                with_uv1 = [submesh for submesh in submeshes if "uv1" in submesh]
                self.assertEqual(Counter(materials[submesh["material"]]["name"] for submesh in with_uv1), wanted)
                for submesh in with_uv1:
                    uv1 = np.asarray(submesh["uv1"])
                    self.assertEqual(uv1.shape, (len(submesh["positions"]), 2))
                    self.assertTrue(np.isfinite(uv1).all())
                found[name] = len(with_uv1)
        self.assertEqual(found, self.EXPECTED)
        self.assertEqual(sum(found.values()), 84)


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceRepeatedNodeNameTests(unittest.TestCase):
    """st019: house_a_001/roof_a_001 x5 and house_b_001/roof_b_001 x6 under different house_set_* parents."""

    def test_st019_loads_with_index_bound_joints_and_unique_paths(self):
        path = Path(_PACS) / "st019.pac"
        for options in ({}, {"skinned_draws": True}):
            nodes = sifac_stage_source.load_native(path, **options)["hierarchy"]["nodes"]
            joints = [node for node in nodes if not node["name"].startswith(("StageGeometry", "StageSkin"))]
            paths = []
            for node in nodes:
                parent = node["parent"]
                paths.append(node["name"] if parent is None else paths[parent] + "/" + node["name"])
            names = [node["name"] for node in joints]
            self.assertEqual((len(joints), len(set(paths))), (228, len(nodes)))
            self.assertEqual([names.count(name) for name in ("house_a_001", "house_a_001_dup", "roof_a_001",
                                                              "roof_a_001_dup", "house_b_001", "house_b_001_dup",
                                                              "roof_b_001", "roof_b_001_dup")],
                             [1, 4, 1, 4, 1, 5, 1, 5])
        preview = sifac_stage_source.load_preview(path)
        self.assertIsInstance(preview, dict)


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")


@unittest.skipUnless(_PACS and _SONGS and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_STAGE_PAC_DIR, SIFAC_TEST_SONG_ZIP and SIFAC_TOOLS_DIR.")
class SourceHeldConstantTakeTests(unittest.TestCase):
    """st014 stair_glow_001 / lumpglow (loop mode 1, ANMT+ANSK, constant non-rest): refused before HOLD_RULE."""

    def test_st014_glow_takes_hold_under_the_0510_and_0540_default_cues(self):
        import zipfile
        from webtools.core import sifac_stage_program
        native = sifac_stage_source.decoder_modules()[0]
        stage = sifac_stage_source.load_native(Path(_PACS) / "st014.pac", skinned_draws=True)
        joints = {node["name"] for node in stage["hierarchy"]["nodes"]}
        constant = [take for take in stage["motionTakes"]
                    if not any(track.bone_name in joints and any(tuple(key) != tuple(keys[0][1]) for _, key in keys[1:])
                               for track in take.tracks for keys in (track.translation, track.rotation, track.scale)
                               if keys)]
        constant_stage = {**stage, "sourceSpotlightRotations": {}, "motionTakes": constant}
        self.assertEqual(stage["motionTakeChannels"], sifac_native_stage.motion_take_channels(stage["motionTakes"]))
        names = {take.name for take in stage["motionTakes"]} | {take["name"] for take in stage["materialTakes"]}
        entries = sifac_stage_source.read_motion_entries(Path(_PACS) / "st014.pac")
        expected = {"0510": (7.5, 24.36666666666), "0540": (48., 2.43333333333)}
        with zipfile.ZipFile(_SONGS) as archive:
            for song, samples in (("0510", 4_680_000), ("0540", 5_313_601)):
                live = sifac_stage_source._arc(archive.read(f"live/{song}/{song}.pac"), native)
                timeline = sifac_stage_source._arc(live["timeline.pac"], native)[f"scene_stage_{song}_00.btlb"]
                score = sifac_stage_program._read_score(next(
                    sifac_stage_source._decompress(data, native) if data.startswith(b"cmp\0") else data
                    for name, data in sifac_stage_source._arc(live["score.pac"], native).items()
                    if sifac_stage_program._CHART_MEMBER.fullmatch(name)))
                lead, tempos = score
                tracks = sifac_stage_program.compile_cues(timeline, stage["sourceCues"], audio_lead=lead, tempos=tempos,
                                                          source_id="st014", duration=samples / 48000,
                                                          take_names=names, motion_entries=entries)
                with self.subTest(song=song):
                    self.assertEqual(sifac_native_stage.held_constant_takes(constant_stage, tracks, samples / 48000),
                                     {"stair_glow_001", "lumpglow"})
                    curves = sifac_native_stage.build_motion_curves(constant_stage, tracks, samples / 48000)
                    starts = {curve["path"].rsplit("/", 1)[-1]: [key[0] for key in curve["keys"]] for curve in curves}
                    stair, lump = expected[song]
                    self.assertEqual(sorted(starts), ["lump_glow", "stair_glow_01", "stair_glow_02"])
                    self.assertEqual(starts["stair_glow_01"], [0., stair])
                    self.assertEqual(starts["stair_glow_02"], [0., stair])
                    self.assertEqual(starts["lump_glow"][0], 0.)
                    self.assertAlmostEqual(starts["lump_glow"][1], lump, places=9)
                    self.assertTrue(all(key[4] for curve in curves for key in curve["keys"]))
