"""Authored BTLB input for importing native lip-sync cues."""

from hashlib import sha256
from struct import pack
import unittest

from webtools.core import sifac_native_lips as lips


class NativeSifacLipsTests(unittest.TestCase):
    def test_personal_phonemes_take_precedence_and_keep_their_source_frames(self):
        tracks = pack("<8I", 15, 1, 2, 0, 15, 10, 2, 16)
        refs = pack("<8I", 1, 0, 1, 24, 1, 48, 1, 72)
        rows = b"".join(pack("<IIHHIIi", start, span, 5, 8, 0, shape, -1) for start, span, shape in (
            (0, 30, 1), (32, 10, 6), (30, 12, 2), (42, 120, 3)))
        data = pack("<4s5I", b"BTL\0", 2, 4, 4, 0, 0) + tracks + refs + rows
        cues = lips.lyrics(data, performer_id=9, audio_lead=2400, duration=4.)
        self.assertEqual([(cue["label"], cue["index"]) for cue in cues], [("A", 1), ("I", 2), ("I", 2)])
        self.assertEqual([round(cue["start"], 6) for cue in cues], [2.4, 2.9, 3.1])
        self.assertEqual([round(cue["duration"], 6) for cue in cues], [.5, .2, .9])
        self.assertEqual([(cue["sourceShape"], cue["sourceFrame"], cue["sourceDurationFrames"]) for cue in cues],
                         [(1, 0, 30), (2, 30, 12), (3, 42, 120)])

    def test_explicit_personal_lane_keeps_original_performer_and_plan_identity(self):
        tracks = pack("<12I", 15, 1, 1, 0, 15, 2, 1, 8, 15, 12, 1, 16)
        refs = pack("<6I", 1, 0, 1, 24, 1, 48)
        rows = b"".join(pack("<IIHHIIi", start, 12, 5, 8, 0, shape, -1)
                        for start, shape in ((60, 5), (0, 6), (0, 1)))
        raw = pack("<4s5I", b"BTL\0", 3, 3, 3, 0, 0) + tracks + refs + rows
        clock = {"performer_id": 11, "audio_lead": 2000, "duration": 4.}
        explicit = lips.lyrics(raw, lyrics_lane=2, **clock)
        legacy = lips.lyrics(raw, **clock)
        self.assertEqual([cue["sourceShape"] for cue in explicit], [6, 5])
        self.assertEqual([cue["sourceShape"] for cue in legacy], [1, 5])
        self.assertEqual([cue["start"] for cue in explicit], [2., 3.])
        for lane in (1, 101, True, 2.):
            with self.subTest(lane=lane), self.assertRaisesRegex(ValueError, "personal lyrics lane"):
                lips.lyrics(raw, lyrics_lane=lane, **clock)

        fields = ("sourceShape", "sourceFrame", "sourceDurationFrames")
        default = {"schema": "sifac-lip-plan/1", "lyricsSha256": sha256(raw).hexdigest(), "performerId": 11,
                   "audioLeadMs": 2000, "durationSeconds": 4.,
                   "calibration": {"sha256": sha256(b"authored profile").hexdigest(), "songs": ["0640"]}}
        legacy_plan = {**default, "cueWeights": [{**{field: cue[field] for field in fields}, "weight": 1.}
                                                 for cue in legacy]}
        explicit_plan = {**default, "lyricsLane": 2,
                         "cueWeights": [{**{field: cue[field] for field in fields}, "weight": .875}
                                        for cue in explicit]}
        self.assertEqual(lips.apply_calibrated_plan(legacy, legacy_plan, lyrics_raw=raw, **clock),
                         [{**cue, "weight": 1.} for cue in legacy])
        self.assertEqual(lips.apply_calibrated_plan(explicit, explicit_plan, lyrics_raw=raw, lyrics_lane=2, **clock),
                         [{**cue, "weight": .875} for cue in explicit])
        with self.assertRaisesRegex(ValueError, "personal lyrics lane"):
            lips.apply_calibrated_plan(explicit, explicit_plan, lyrics_raw=raw, **clock)
        with self.assertRaisesRegex(ValueError, "personal lyrics lane"):
            lips.apply_calibrated_plan(legacy, legacy_plan, lyrics_raw=raw, lyrics_lane=2, **clock)
        with self.assertRaisesRegex(ValueError, "personal lyrics lane"):
            lips.apply_calibrated_plan(explicit, {**explicit_plan, "lyricsLane": 2.}, lyrics_raw=raw,
                                       lyrics_lane=2, **clock)

    def test_calibration_plan_requires_exact_source_and_order(self):
        source = b"authored lyrics fixture"
        arguments = {"lyrics_raw": source, "performer_id": 9, "audio_lead": 2400, "duration": 4.}
        first = {"sourceShape": 1, "sourceFrame": 0, "sourceDurationFrames": 30}
        second = {"sourceShape": 3, "sourceFrame": 30, "sourceDurationFrames": 42}
        cues = [{**first, "start": 2.4, "duration": .5, "label": "A", "index": 1},
                {**second, "start": 2.9, "duration": .7, "label": "I", "index": 2}]
        weights = [{**first, "weight": .5}, {**second, "weight": .75}]
        plan = {"schema": "sifac-lip-plan/1", "lyricsSha256": sha256(source).hexdigest(), "performerId": 9,
                "audioLeadMs": 2400, "durationSeconds": 4., "cueWeights": weights,
                "calibration": {"sha256": sha256(b"authored profile fixture").hexdigest(), "songs": ["0020", "0120"]}}
        calibrated = lips.apply_calibrated_plan(cues, plan, **arguments)
        self.assertEqual(calibrated, [{**cues[0], "weight": .5}, {**cues[1], "weight": .75}])
        self.assertTrue(all("weight" not in cue for cue in cues))

        enveloped = {**plan, "schema": "sifac-lip-plan/2",
                     "cueWeights": [{**weights[0], "easeIn": .1, "easeOut": .15}, weights[1]]}
        revised = lips.apply_calibrated_plan(cues, enveloped, **arguments)
        self.assertEqual(revised, [{**calibrated[0], "easeIn": .1, "easeOut": .15}, calibrated[1]])
        for value in (-.01, .41, float("inf"), float("nan"), True, None):
            invalid = {**enveloped, "cueWeights": [{**enveloped["cueWeights"][0], "easeOut": value}, weights[1]]}
            with self.subTest(easeOut=value), self.assertRaisesRegex(ValueError, "inside the source cue"):
                lips.apply_calibrated_plan(cues, invalid, **arguments)
        for field, value in (("lyrics_raw", b"another source"), ("performer_id", 1), ("audio_lead", 2401),
                             ("duration", 3.)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "selected lyrics"):
                lips.apply_calibrated_plan(cues, plan, **{**arguments, field: value})
        for field, value in (("sha256", "z" * 64), ("songs", [120]), ("songs", ["１２３４"])):
            calibration = {**plan["calibration"], field: value}
            with self.subTest(calibration=calibration), self.assertRaisesRegex(ValueError, "digest and original song IDs"):
                lips.apply_calibrated_plan(cues, {**plan, "calibration": calibration}, **arguments)
        with self.assertRaisesRegex(ValueError, "every source cue"):
            lips.apply_calibrated_plan(cues, {**plan, "cueWeights": weights[:1]}, **arguments)
        for changed in (weights[::-1], [{**weights[0], "sourceShape": True}, weights[1]],
                        [weights[0], {**weights[1], "sourceDurationFrames": 43}]):
            with self.subTest(weights=changed), self.assertRaisesRegex(ValueError, "source frames"):
                lips.apply_calibrated_plan(cues, {**plan, "cueWeights": changed}, **arguments)
        with self.assertRaisesRegex(ValueError, "clip weight"):
            lips.apply_calibrated_plan(cues, {**plan, "cueWeights": [{**weights[0], "weight": 1.1}, weights[1]]},
                                       **arguments)

    def test_native_bind_applies_calibrated_weight_and_keeps_legacy_defaults(self):
        events = [{"id": f"event:{slot}", "editableValues": [*lips._TIMING, "paramName", "index", "weight"],
                   "values": {"playableClass": "MemberLipSyncClip", "weight": .25}} for slot in range(4)]
        track = {"id": "mouth:1", "kind": "mouth", "binding": "/EntryPoint/Live/Members/Member1",
                 "muted": True, "events": events}
        legacy = {"start": .5, "duration": .25, "label": "I", "index": 2}
        calibrated = {**legacy, "start": .75, "weight": .625}
        silent = {**legacy, "start": 1., "weight": 0}
        bound = lips.bind_native_track([track], [legacy, calibrated, silent], member_slot=1)

        self.assertEqual(bound["id"], track["id"])
        self.assertFalse(bound["muted"])
        self.assertEqual([event["id"] for event in bound["events"]], [event["id"] for event in events])
        self.assertEqual([(event["start"], event["duration"], event["values"]["weight"]) for event in bound["events"]],
                         [(.5, .25, 1.), (.75, .25, .625), (1., .25, 0.), (0., 0., 0.)])
        self.assertEqual([event["values"]["index"] for event in bound["events"][:3]], [2, 2, 2])
        self.assertEqual([{key: event["values"][key] for key in lips._TIMING} for event in bound["events"]],
                         [lips._TIMING] * len(events))
        self.assertTrue(track["muted"])
        self.assertEqual([event["values"]["weight"] for event in events], [.25] * len(events))

        for weight in (-.1, 1.1, float("nan"), float("inf"), -float("inf"), None, True, "0.625"):
            with self.subTest(weight=weight), self.assertRaisesRegex(ValueError, "lip-sync clip weight"):
                lips.bind_native_track([track], [{**calibrated, "weight": weight}], member_slot=1)

        with_ease = lips.bind_native_track([track], [{**legacy, "easeIn": .1}, calibrated], member_slot=1)
        eased, stock = (event["values"] for event in with_ease["events"][:2])
        self.assertEqual((eased["easeIn"], eased["easeOut"], eased["blendIn"], eased["blendOut"]), (.1, 0., -1., -1.))
        self.assertEqual((stock["easeIn"], stock["easeOut"]), (0., 0.))

    def test_canonical_typed_lip_curves_are_flat_at_both_endpoints(self):
        from webtools.core.mv_studio_timeline import _set_lip_ease_curves

        donor = {"m_Curve": [{"time": 0., "value": .8}], "m_PreInfinity": 2, "m_PostInfinity": 2, "m_RotationOrder": 4}
        clip = {"m_MixInCurve": donor, "m_MixOutCurve": donor, "m_Start": 1., "m_Duration": .2}
        _set_lip_ease_curves(clip)
        for name, values in (("m_MixInCurve", (0., 1.)), ("m_MixOutCurve", (1., 0.))):
            with self.subTest(curve=name):
                expected = [{"time": float(i), "value": value, "inSlope": 0., "outSlope": 0.,
                             "weightedMode": 0, "inWeight": 0., "outWeight": 0.} for i, value in enumerate(values)]
                self.assertEqual(clip[name], {**donor, "m_Curve": expected})
        self.assertEqual((clip["m_Start"], clip["m_Duration"]), (1., .2))
