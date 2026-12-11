"""Engine gimmick take rate, clip lookup and kind-3 clip time (research r11 C2-C5) on synthetic cue programs."""
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import struct
import unittest

from webtools.core import sifac_stage_program
from webtools.core.sifac_stage_program import compile_cues


def _timeline(rows):
    tracks, references, commands = [], [], []
    first = 0
    for index, events in enumerate(rows, 1):
        tracks.append(struct.pack("<4I", 3, index, len(events) * 2, first * 16))
        for frame, duration, group, *opcode in events:
            pos = len(commands) * 20
            references.append(struct.pack("<4I", 1, pos, 0, pos))
            commands.append(struct.pack("<IIHHII", frame, duration, *(opcode or [299]), 4, 0, group))
        first += len(events)
    return (struct.pack("<4s5I", b"BTL\0", len(tracks), 2 * first, first, 0, 0)
            + b"".join(tracks + references + commands))


def _cue(name, kind, clip, group, mode, **extra):
    return {"name": name, "kind": kind, "index": extra.pop("index", None), "attachment": extra.pop("attachment", None),
            "clip": clip, "unknownIds": [-1, group, -1], "loopMode": mode, **extra}


_CUES = [_cue("Scroll", 1, "scroll", 2, 1), _cue("Ray", 1, "ray", 2, 0), _cue("Flag", 1, "flag", 3, 2),
         _cue("Laser", 2, None, 2, 1, index=5, attachment="Lamp"), _cue("Dolphin", 4, "dolphin", 2, 1),
         _cue("Spot", 3, "spot", 3, 1), _cue("Board", 1, "board", 4, 3)]
_ROWS = [[(60, 120, 2), (180, 600, 3), (200, 30, 2), (600, 0, 2), (900, 300, 4), (1300, 90, 3), (1500, 2588, 2)]]
_TAKES = ["scroll", "ray", "flag", "dolphin", "spot", "board"]
_LENGTHS = {"scroll": 2., "ray": 5., "flag": 1.25, "dolphin": 3., "spot": 16., "board": 2.}
# The motion archive entries of the fixture stage, in archive order: every clip names its entry exactly, so the
# engine clip lookup (compile_cues' default, CLIP_LOOKUP_DEFAULT_RULE) resolves like the exact one.
_ENTRIES = [name + ".bmarc" for name in _TAKES]
_PLAIN = {"audio_lead": 2400, "tempos": [(0, 300000)], "source_id": "fixture", "duration": 60, "take_names": _TAKES}
_COMMON = {**_PLAIN, "motion_entries": _ENTRIES}


def _fixtures():
    source = _timeline(_ROWS)
    lanes = {"take_lengths": _LENGTHS, "loop0": "clip_end", "loop2": "finish_cycle_hold"}
    return [("window", source, {}), ("lanes", source, lanes), ("clip_end", source, {"take_lengths": _LENGTHS,
                                                                                    "loop0": "clip_end"})]


def _digest(lanes):
    return hashlib.sha256(json.dumps(lanes).encode()).hexdigest()


# sha256 of json.dumps(compile_cues(...)) for _fixtures() with the compile_cues of ModTools 130f3f5 (before the
# engine options existed): the default output must stay byte-identical.
_BASELINE = {
    "window": "ae85ffa27d5ccec4115155f7ba750823d7ba8519b87087db9fba633edf1e79c7",
    "lanes": "67a5788a9cd7b9a24bff4d57214ce29b8900d91293b64d5c52942feed2f6c8ee",
    "clip_end": "b84b5214c973d56525b48e5f3cbefcfabac8a57292e31ea21b91d2b12f711acb",
}


def _by_label(lanes):
    return {lane["label"]: lane["events"] for lane in lanes}


class DefaultOutputTests(unittest.TestCase):
    def test_the_default_options_keep_the_previous_bytes(self):
        for name, source, options in _fixtures():
            with self.subTest(fixture=name):
                default = compile_cues(source, _CUES, **_COMMON, **options)
                self.assertEqual(_digest(default), _BASELINE[name])
                explicit = compile_cues(source, _CUES, **_COMMON, **options, rate="unit", clip_lookup="exact",
                                        kind3="none")
                self.assertEqual(json.dumps(explicit), json.dumps(default))
                keys = {key for lane in default for row in lane["events"] for key in row["values"]}
                self.assertFalse(keys & {"speed", "kind3Clip", "fadeClipIn", "takeAdvance", "sourceTrack",
                                         "fadeValueKeys"})
                # The previous call without motion entries now has to name the exact lookup.
                with self.assertRaisesRegex(ValueError, "motion archive entry names in archive order"):
                    compile_cues(source, _CUES, **_PLAIN, **options)
                self.assertEqual(_digest(compile_cues(source, _CUES, **_PLAIN, **options, clip_lookup="exact")),
                                 _BASELINE[name])

    def test_the_option_names_are_closed_sets(self):
        source = _fixtures()[0][1]
        for option, value, message in (("rate", "double", "take rate rule"), ("clip_lookup", "strstr", "clip lookup"),
                                       ("kind3", "fade", "kind-3 clip rule"), ("clock", "audio", "BTL clock rule"),
                                       ("frame0", "rearm", "frame-0 window rule"),
                                       ("take_advance", "two", "take advance rule"), ("ending", "win", "ending rule")):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, message):
                compile_cues(source, _CUES, **_COMMON, **{option: value})
        self.assertEqual(sifac_stage_program.RATE_RULES, ("unit", "engine_double"))
        self.assertEqual(sifac_stage_program.CLIP_LOOKUP_RULES, ("exact", "engine"))
        self.assertEqual(sifac_stage_program.KIND3_RULES, ("none", "fade_driven"))
        self.assertEqual(sifac_stage_program.CLOCK_RULES, ("nominal", "btl_fire"))
        self.assertEqual(sifac_stage_program.FRAME0_RULES, ("audio_start", "btl_window"))
        self.assertEqual(sifac_stage_program.TAKE_ADVANCE_RULES, ("none", "engine"))
        self.assertEqual(sifac_stage_program.ENDING_RULES, (None, "success", "fail"))


def _engine(source, cues=_CUES, **options):
    return compile_cues(source, cues, **_COMMON, **options, rate="engine_double")


class EngineRateTests(unittest.TestCase):
    """ENGINE_RATE_RULE: two controller advances per stage update, so every take plays at 2 x g+0x228 = 2."""

    def test_take_activations_carry_the_speed_and_take_time_clip_in(self):
        source = _fixtures()[0][1]
        default, engine = _by_label(compile_cues(source, _CUES, **_COMMON)), _by_label(_engine(source))
        self.assertEqual([round(row["values"]["clipIn"], 9) for row in engine["Scroll"]],
                         [0., 4.068, 5.136, 5.204])  # 2 x the accumulated windows 2.034, 0.534, 0.034
        for label in ("Scroll", "Board", "Ray"):
            for before, after in zip(default[label], engine[label], strict=True):
                self.assertEqual((after["start"], after["duration"]), (before["start"], before["duration"]))
                self.assertEqual(after["values"].pop("speed"), 2.0)
                clip_in = after["values"].pop("clipIn")
                self.assertEqual(clip_in, 2 * before["values"].pop("clipIn"))
                self.assertEqual(after["values"], before["values"])
        # Kind-2 laser lanes are not motion clips: unchanged.
        self.assertEqual(engine["Laser"], default["Laser"])
        # Kind-4 main clips play like kind 1 (st003 delfin, airplane); without the engine rate they have no take.
        self.assertFalse(any("animationTake" in row["values"] for row in default["Dolphin"]))
        self.assertEqual([(row["values"]["animationTake"], row["values"]["speed"], row["values"]["repeat"])
                          for row in engine["Dolphin"]], [("dolphin", 2.0, True)] * 4)

    def test_loop_mode_0_clip_end_lanes_end_at_half_the_take_length(self):
        source = _fixtures()[0][1]
        options = {"take_lengths": _LENGTHS, "loop0": "clip_end"}
        default = _by_label(compile_cues(source, _CUES, **_COMMON, **options))["Ray"]
        engine = _by_label(_engine(source, **options))["Ray"]
        onsets = [row["start"] for row in default]
        ends = [round(row["start"] + row["duration"], 9) for row in engine]
        # max(window expiry, onset + 5 s / 2), cut by the next onset, capped at the 60 s duration
        expected = [min(onsets[1], max(5.434, 3.4 + 2.5)), min(onsets[2], max(6.267333333, onsets[1] + 2.5)),
                    max(12.434, 12.4 + 2.5), 60]
        self.assertEqual(ends, [round(value, 9) for value in expected])
        self.assertEqual([round(row["start"] + row["duration"], 9) for row in default][2], 17.4)  # 12.4 + 5
        for row in engine:
            self.assertEqual((row["values"]["laneEnd"], row["values"]["speed"], row["values"]["clipIn"]),
                             ("clip_end", 2.0, 0))

    def test_loop_mode_2_finish_cycle_hold_in_take_time(self):
        """The 0510 group 3/4 cells with 12.5 s / 10 s takes at 2x: phase advances 2 x wall time, the window covers
        2 x window of take time, finish = onset + ((cycles + 1) x length - phase) / 2."""
        source = _timeline([[(225, 1012, 3), (3318, 900, 3), (4218, 2588, 3), (4218, 2588, 4)]])
        cues = [_cue("Min", 1, "min", 3, 2), _cue("Max", 1, "max", 4, 2)]
        common = {**_COMMON, "audio_lead": 3750, "tempos": [(0, 468750)], "duration": 97.5,
                  "take_names": ["min", "max"], "motion_entries": ["min.bmarc", "max.bmarc"]}
        lanes = compile_cues(source, cues, **common, loop2="finish_cycle_hold", take_lengths={"min": 12.5, "max": 10.},
                             rate="engine_double")
        table = [[(round(row["start"], 9), round(row["start"] + row["duration"], 9), row["values"]["clipIn"],
                   round(row["values"]["cycleFinish"], 9), round(row["values"]["windowStop"], 9),
                   row["values"]["speed"]) for row in lane["events"]] for lane in lanes]
        # A: 2 x 16.9 = 33.8 s of take time = 2 cycles + 8.8 -> finish 7.5 + 37.5 / 2 = 26.25.
        # B (59.05, after A finished): phase (2 x 18.75) mod 12.5 = 0; 30.068 -> 2 cycles -> finish 59.05 + 18.75.
        # C (74.05, B still looping): phase 2 x 15 mod 12.5 = 5; 5 + 86.334 -> 7 cycles -> 74.05 + (100 - 5) / 2.
        self.assertEqual(table, [[(7.5, 26.25, 0., 26.25, 24.4, 2.), (59.05, 74.05, 0., 77.8, 74.084, 2.),
                                  (74.05, 97.5, 5., 121.55, 117.217, 2.)],
                                 [(74.05, 97.5, 0., 119.05, 117.217, 2.)]])

    def test_loop_mode_2_boundary_refusal_follows_take_time(self):
        cues = [_cue("Flag", 1, "flag", 2, 2)]
        options = {**_COMMON, "loop2": "finish_cycle_hold", "take_lengths": {"flag": 1.}}
        # 1466 + 34 ms on a 1 s take: 1.5 s of take time at 1x, exactly 3 cycles at 2x.
        source = _timeline([[(60, 88, 2)]])
        compile_cues(source, cues, **options)
        with self.assertRaisesRegex(ValueError, "cycle boundary"):
            compile_cues(source, cues, **options, rate="engine_double")
        # 466 + 34 ms: half a cycle at 1x, exactly one cycle at 2x.
        half = _timeline([[(60, 28, 2)]])
        with self.assertRaisesRegex(ValueError, "cycle boundary"):
            compile_cues(half, cues, **options, rate="engine_double")
        compile_cues(half, cues, **options)

    def test_speed_ops_never_reach_op299_records(self):
        """Ops 201/210/212 write g+0x228 only on gimmicks whose record +0x0c equals their type (>= 0); an op299 group
        record has +0x0c == -1, so the engine rate compiles a timeline with those ops like one without them."""
        plain = _engine(_timeline([[(60, 120, 2)]]))
        for opcode in (201, 207, 210, 212):
            with self.subTest(opcode=opcode):
                self.assertEqual(_engine(_timeline([[(60, 120, 2), (90, 0, 2, opcode)]])), plain)
        self.assertNotIn("_SPEED_OPCODES", vars(sifac_stage_program))
        self.assertIn("record +0x0c == -1", sifac_stage_program.ENGINE_RATE_RULE)
        # No op 2xx command selects a laned record (UNIT_COMMAND_RULE), so a valid op 212 (type 25) next to the op299
        # lanes compiles under the source lane rules like a timeline without it.
        lanes = {"take_lengths": _LENGTHS, "loop0": "clip_end"}
        self.assertEqual(_engine(_timeline([[(60, 120, 2), (90, 0, 0, 212)]]), **lanes),
                         _engine(_timeline([[(60, 120, 2)]]), **lanes))


class Kind3ClipTests(unittest.TestCase):
    """KIND3_FADE_RULE: a kind-3 clip time is the cue fade value (ANMT), or runs at 2x and then follows it."""

    SPOT = [_cue("Spot", 3, "spot", 3, 1)]
    ONCE = [_cue("Spot", 3, "spot", 3, 0)]
    # onset 3.4, window 2034 ms (expiry lane frame ceil(122.04) - 1 = 122, r18 F4; fade to frame 130); 5.7333 after
    # the fade; 6.2333 inside the 534 ms window of the second activation.
    ROWS = [[(60, 120, 3), (200, 30, 3), (230, 60, 3)]]

    def fade(self, cues, anmt, rows=None, end=960.):
        return _engine(_timeline(rows or self.ROWS), cues, kind3="fade_driven", anmt_takes=["spot"] if anmt else [],
                       take_fps={"spot": 60.}, take_end_frames={"spot": end})[0]["events"]

    def test_without_the_kind3_rule_the_clip_is_marked_not_modelled(self):
        rows = _engine(_timeline(self.ROWS), self.SPOT)[0]["events"]
        self.assertEqual([row["values"].get("kind3Clip") for row in rows], ["not_modelled"] * 3)
        self.assertFalse(any("animationTake" in row["values"] for row in rows))
        plain = compile_cues(_timeline(self.ROWS), self.SPOT, **_COMMON)[0]["events"]
        self.assertFalse(any("kind3Clip" in row["values"] for row in plain))
        # A kind-3 record whose clip resolves to no take has no main controller: no marker.
        self.assertFalse(any("kind3Clip" in row["values"]
                             for row in _engine(_timeline(self.ROWS), [_cue("Spot", 3, "none", 3, 1)])[0]["events"]))

    def test_the_rule_needs_the_engine_rate_and_its_inputs(self):
        source = _timeline(self.ROWS)
        inputs = {"anmt_takes": [], "take_fps": {}, "take_end_frames": {}}
        for options in ({"kind3": "fade_driven", **inputs},
                        *({"kind3": "fade_driven", "rate": "engine_double",
                           **{key: value for key, value in inputs.items() if key != left}} for left in inputs)):
            with self.subTest(options=sorted(options)), self.assertRaisesRegex(ValueError, "kind-3 fade-driven"):
                compile_cues(source, self.SPOT, **_COMMON, **options)
        with self.assertRaisesRegex(ValueError, "frame rate"):
            _engine(source, self.SPOT, kind3="fade_driven", anmt_takes=[], take_fps={}, take_end_frames={"spot": 9.})
        for end in (None, -1., float("inf"), "9"):
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "end frame"):
                _engine(source, self.SPOT, kind3="fade_driven", anmt_takes=[], take_fps={"spot": 60.},
                        take_end_frames={} if end is None else {"spot": end})

    def test_anmt_clip_time_is_the_fade_value(self):
        first, second, third = self.fade(self.SPOT, anmt=True)
        values = first["values"]
        self.assertEqual({key: values[key] for key in ("animationTake", "kind3Clip", "speed", "clipIn", "repeat",
                                                       "windowMilliseconds", "fadeOutFrames")},
                         {"animationTake": "spot", "kind3Clip": "fade", "speed": 0., "clipIn": 1 / 60, "repeat": True,
                          "windowMilliseconds": 2034, "fadeOutFrames": 8})
        self.assertEqual(values["fadeClipIn"], [(1 - j / 8) / 60 for j in range(1, 9)])
        self.assertAlmostEqual(values["fadeStart"], 3.4 + 122 / 60, places=12)  # ceil(W x 60) - 1 (r18 F4)
        self.assertAlmostEqual(values["fadeStop"], 3.4 + 130 / 60, places=12)
        self.assertAlmostEqual(first["duration"], 2.034, places=12)  # the lane stays the window
        self.assertEqual([row["values"]["clipIn"] for row in (second, third)], [1 / 60] * 2)
        self.assertNotIn("fadeClipIn", second["values"])  # cut inside its window by the third activation
        self.assertIn("fadeClipIn", third["values"])

    def test_ansk_only_clip_runs_at_2x_then_follows_the_fade(self):
        first, second, third = self.fade(self.SPOT, anmt=False)
        self.assertEqual((first["values"]["kind3Clip"], first["values"]["speed"], first["values"]["clipIn"]),
                         ("run_then_fade", 2., 0.))
        # 1 - j/8 frames, then the update's two advances (+2 frames); 0 at j = 8 where the gimmick stops.
        self.assertEqual(first["values"]["fadeClipIn"], [(3 - j / 8) / 60 for j in range(1, 8)] + [0.])
        self.assertEqual(second["values"]["clipIn"], 0.)  # after a completed fade the clip time is 0
        self.assertEqual(third["values"]["clipIn"], 1.)  # 2 x 0.5 s carried from the cut second activation
        self.assertNotIn("fadeClipIn", second["values"])
        once = self.fade(self.ONCE, anmt=False)
        self.assertEqual([row["values"]["clipIn"] for row in once], [0.] * 3)
        self.assertEqual([row["values"]["repeat"] for row in once], [False] * 3)

    def test_ansk_only_fade_times_wrap_or_clamp_at_a_short_take_end(self):
        """Controller advance 0x466190: t + 1 frame wraps (loop) or clamps at L only when t <= L <= t + 1. Takes of 3
        frames or more keep 3 - j/8; L = 0 (st012 spotLight_01) is never wrapped since every written fade value is
        past it; a 1.5-frame take wraps (loop mode 1) or holds L (loop mode 0)."""
        plain = [(3 - j / 8) / 60 for j in range(1, 8)] + [0.]
        for end in (960., 3., 0.):
            with self.subTest(end=end):
                self.assertEqual(self.fade(self.SPOT, anmt=False, end=end)[0]["values"]["fadeClipIn"], plain)
                self.assertEqual(self.fade(self.ONCE, anmt=False, end=end)[0]["values"]["fadeClipIn"], plain)
        wrapped = [1.375, 1.25, 1.125, 1., .875, .75, .625]
        self.assertEqual(self.fade(self.SPOT, anmt=False, end=1.5)[0]["values"]["fadeClipIn"],
                         [frame / 60 for frame in wrapped] + [0.])
        self.assertEqual(self.fade(self.ONCE, anmt=False, end=1.5)[0]["values"]["fadeClipIn"], [1.5 / 60] * 7 + [0.])
        self.assertEqual(self.fade(self.SPOT, anmt=False, end=2.5)[0]["values"]["fadeClipIn"][:3],
                         [.375 / 60, .25 / 60, .125 / 60])
        # An ANMT clip's controller speed is 0, so its time is the written fade value whatever L is.
        self.assertEqual(self.fade(self.SPOT, anmt=True, end=.5), self.fade(self.SPOT, anmt=True))

    def test_an_ansk_only_retrigger_inside_the_fade_is_refused(self):
        rows = [[(60, 120, 3), (183, 30, 3)]]  # 5.45: after the 5.4333 expiry update, before the 5.5667 fade stop
        with self.assertRaisesRegex(ValueError, "inside its fade-out"):
            self.fade(self.SPOT, anmt=False, rows=rows)
        self.assertEqual(self.fade(self.SPOT, anmt=True, rows=rows)[1]["values"]["clipIn"], 1 / 60)


class EngineClipLookupTests(unittest.TestCase):
    """CLIP_LOOKUP_RULE: the first archive entry whose name contains the clip; kind 3 tries '<clip>04' first."""

    ENTRIES = ["019_move_head_001.bmarc", "019_move_head_002.bmarc", "spot.bmarc", "spot04.bmarc", "x_spot.bmarc"]

    def test_resolution(self):
        resolve = sifac_stage_program.resolve_engine_clip
        self.assertEqual(resolve("019_move_head_", self.ENTRIES, kind=1), "019_move_head_001.bmarc")
        self.assertEqual(resolve("head_002", self.ENTRIES, kind=1), "019_move_head_002.bmarc")
        self.assertEqual(resolve("spot", self.ENTRIES, kind=1), "spot.bmarc")
        self.assertEqual(resolve("spot", self.ENTRIES, kind=3), "spot04.bmarc")
        self.assertEqual(resolve("spot", self.ENTRIES[:3], kind=3), "spot.bmarc")
        self.assertEqual(resolve("Spot", self.ENTRIES, kind=1), None)  # strstr is case-sensitive
        self.assertIsNone(resolve(None, self.ENTRIES, kind=1))
        long = "a" * 0x3D
        self.assertEqual(resolve(long, [long + "04", long], kind=3), long + "04")  # plain name contained first
        self.assertEqual(resolve(long, [long, long + "04"], kind=3), long)  # no '04' attempt past 0x3c bytes
        self.assertEqual(resolve("a" * 0x3C, ["a" * 0x3C, "a" * 0x3C + "04"], kind=3), "a" * 0x3C + "04")

    def test_compile_cues_option(self):
        source = _timeline([[(60, 120, 2)]])
        cues = [_cue("Head", 1, "019_move_head_", 2, 1)]
        takes = {**_PLAIN, "take_names": ["019_move_head_001", "019_move_head_002"]}
        self.assertNotIn("animationTake",
                         compile_cues(source, cues, **takes, clip_lookup="exact")[0]["events"][0]["values"])
        lane, = compile_cues(source, cues, **takes, clip_lookup="engine", motion_entries=self.ENTRIES)
        self.assertEqual(lane["events"][0]["values"]["animationTake"], "019_move_head_001")
        # r18 CB1/CB3: the engine lookup is the default.
        self.assertEqual(compile_cues(source, cues, **takes, motion_entries=self.ENTRIES), [lane])
        # Without take names nothing can resolve, so no entries are needed (sifac_native_laser's call).
        self.assertTrue(compile_cues(source, cues, **{**takes, "take_names": ()}))
        # take_names keeps its meaning: a resolved entry the caller cannot play gives no take.
        lane, = compile_cues(source, cues, **{**takes, "take_names": ["019_move_head_002"]}, clip_lookup="engine",
                             motion_entries=self.ENTRIES)
        self.assertNotIn("animationTake", lane["events"][0]["values"])
        for entries in (None, set(self.ENTRIES), "019_move_head_001.bmarc", {"019_move_head_001.bmarc": 1},
                        [b"019_move_head_001.bmarc"], [{"chunks": ["ANSK"]}], [None]):
            with self.subTest(entries=repr(entries)), self.assertRaisesRegex(ValueError, "archive order"):
                compile_cues(source, cues, **takes, clip_lookup="engine", motion_entries=entries)

    def test_read_motion_entries_rows_resolve_like_their_names(self):
        """The rows of sifac_stage_source.read_motion_entries are accepted wherever entry names are, never matched as
        dicts (a dict row would make `clip in row` a key test and silently drop every take)."""
        rows = [{"name": name, "chunks": ["ANSK"], "fps": 60., "endFrame": 120.} for name in self.ENTRIES]
        resolve = sifac_stage_program.resolve_engine_clip
        for clip, kind in (("019_move_head_", 1), ("spot", 3), ("spot", 1), ("Spot", 1)):
            with self.subTest(clip=clip, kind=kind):
                self.assertEqual(resolve(clip, rows, kind=kind), resolve(clip, self.ENTRIES, kind=kind))
        source, options = _fixtures()[0][1], {**_PLAIN, "clip_lookup": "engine", "rate": "engine_double"}
        names = [name + ".bmarc" for name in _TAKES]
        by_rows = compile_cues(source, _CUES, **options,
                               motion_entries=[{"name": name, "chunks": ["ANSK"]} for name in names])
        self.assertEqual(by_rows, compile_cues(source, _CUES, **options, motion_entries=names))
        self.assertEqual(sum("animationTake" in row["values"] for lane in by_rows for row in lane["events"]), 13)
        with self.assertRaisesRegex(ValueError, "motion archive rows"):
            sifac_stage_program.engine_clip_rate(_CUES[0], names)
        # Exact names resolve to themselves, so the engine lookup keeps an exact-match program unchanged.
        exact = compile_cues(_fixtures()[0][1], _CUES, **_PLAIN, clip_lookup="exact")
        entries = [name + ".bmarc" for name in _TAKES]
        self.assertEqual(compile_cues(_fixtures()[0][1], _CUES, **_PLAIN, clip_lookup="engine",
                                      motion_entries=entries), exact)


_MATERIALS = {"lamp": {"vEmissionRgba": [.1, .2, .3, 1.], "vModifierRgba": [1., 1., 1., 1.],
                       "gEmissionByShader": [], "uvOffset": [0., .5]}}
_RAMP = {"code": 6, "frames": [0., 2., 4., 6., 9., 12.], "values": [[.25], [1.75], [2.25], [200.7], [3.3], [3.3]]}
_GLOW = {"code": 10, "frames": [0., 2., 4.], "values": [[.2, 0., 0.], [2.2, 1., 0.], [.4, 0., 0.]]}
_UV = {"code": 4, "frames": [0., 3., 4.], "values": [[0.], [.75], [1.]]}


def _material_take(name, channels, fps, end_frame):
    return {"name": name, "fps": fps, "endFrame": end_frame, "tracks": [{"material": "lamp", "channels": channels}]}


def _material_event(name, start, length, order, *, clip_in=0., repeat=True, **values):
    return {"id": f"{name}:{order}", "start": start, "duration": length,
            "values": {"animationTake": name, "clipIn": clip_in, "repeat": repeat, "sourceCueOrder": [order, 0],
                       **values},
            "stageSourceCue": {"kind": 1, "loopMode": 1 if repeat else 0, "unknownIds": [-1, 0, -1],
                               "materialPalette": {"selectorMode": 1, "applyMode": 0}}}


def _material_curves(takes, events, duration, **options):
    from webtools.core.sifac_stage_emission import compile_program
    from webtools.core.sifac_stage_material_motion import compile_native_material_curves
    program = compile_program(_MATERIALS, takes, [{"events": events}], palette=[[1., 1., 1., 1.]],
                              controller_palette=[0, 0])
    return compile_native_material_curves(program, duration=duration, **options)


class MaterialActivationSpeedTests(unittest.TestCase):
    """ACTIVATION_SPEED_RULE: an engine-rate event's ANMT curves run at its speed. A take at speed 2 must equal the
    same keys authored at twice the frame rate played at speed 1 (clipIn halved)."""

    def assert_same_keys(self, left, right):
        self.assertEqual([(curve["material"], curve["property"], len(curve["keys"])) for curve in left],
                         [(curve["material"], curve["property"], len(curve["keys"])) for curve in right])
        for one, two in zip(left, right):
            for key, other in zip(one["keys"], two["keys"]):
                self.assertEqual(key[4], other[4])
                for a, b in zip(key[:4], other[:4]):
                    self.assertAlmostEqual(a, b, places=9)

    def test_linear_segments_follow_the_speed(self):
        for repeat, clip_in in ((True, .25), (True, 0.), (False, 0.)):
            with self.subTest(repeat=repeat, clip_in=clip_in):
                sped = _material_curves([_material_take("glow", [_GLOW, _UV], 4., 4.)],
                                        [_material_event("glow", .5, 2.3, 0, clip_in=clip_in, repeat=repeat,
                                                         speed=2.)], 4., activation_speed=True)
                twice = _material_curves([_material_take("glow", [_GLOW, _UV], 8., 4.)],
                                         [_material_event("glow", .5, 2.3, 0, clip_in=clip_in / 2, repeat=repeat)], 4.)
                self.assert_same_keys(sped, twice)
                plain = _material_curves([_material_take("glow", [_GLOW, _UV], 4., 4.)],
                                         [_material_event("glow", .5, 2.3, 0, clip_in=clip_in, repeat=repeat)], 4.)
                self.assertNotEqual([curve["keys"] for curve in sped], [curve["keys"] for curve in plain])

    def test_byte_ramps_take_ends_and_cue_fades_follow_the_speed(self):
        lane = {"laneEnd": "clip_end", "windowStop": 1.134, "windowMilliseconds": 134, "fadeOutFrames": 8}
        options = {"byte_quantized_ramps": True, "source_lane_ends": True}
        sped = _material_curves([_material_take("ramp", [_RAMP], 60., 12.)],
                                [_material_event("ramp", 1., .4, 0, repeat=False, speed=2., **lane)], 3.,
                                activation_speed=True, **options)
        twice = _material_curves([_material_take("ramp", [_RAMP], 120., 12.)],
                                 [_material_event("ramp", 1., .4, 0, repeat=False, **lane)], 3., **options)
        self.assertEqual(sped, twice)  # every lane-frame byte is the same exact take position
        repeat = _material_curves([_material_take("ramp", [_RAMP], 60., 12.)],
                                  [_material_event("ramp", 1., .4, 0, clip_in=.05, speed=2.)], 3.,
                                  activation_speed=True, byte_quantized_ramps=True)
        self.assertEqual(repeat, _material_curves([_material_take("ramp", [_RAMP], 120., 12.)],
                                                  [_material_event("ramp", 1., .4, 0, clip_in=.025)], 3.,
                                                  byte_quantized_ramps=True))

    def test_a_clip_end_event_starts_at_its_take_advance(self):
        """TAKE_ADVANCE_LANE_RULE: clipIn = takeAdvance (2 clip frames, compile_cues(take_advance='engine')); at speed
        2 the take position of lane frame k is (2 + 2k) / 60, the plain event's position of frame k + 1."""
        lane = {"laneEnd": "clip_end", "windowStop": 1.134, "windowMilliseconds": 134, "fadeOutFrames": 8}
        options = {"byte_quantized_ramps": True, "source_lane_ends": True, "activation_speed": True}
        takes = [_material_take("ramp", [_RAMP], 60., 12.)]
        advanced = _material_curves(takes, [_material_event("ramp", 1., .4, 0, clip_in=1 / 30, repeat=False, speed=2.,
                                                            takeAdvance=1 / 30, **lane)], 3., **options)
        plain = _material_curves(takes, [_material_event("ramp", 1., .4, 0, repeat=False, speed=2., **lane)], 3.,
                                 **options)
        (left,), (right,) = advanced, plain
        # the ramp before the take end 1 + (0.2 - 1/30) / 2, keyed by lane frame (key times are f32)
        ramp = {round((key[0] - 1) * 60): key[1] for key in left["keys"] if 1. <= key[0] < 1.08}
        plain_frames = {round((key[0] - 1) * 60): key[1] for key in right["keys"] if key[0] >= 1.}
        self.assertEqual(sorted(ramp), [0, 1, 2, 3, 4])
        self.assertEqual(ramp, {frame: plain_frames[frame + 1] for frame in ramp})
        with self.assertRaisesRegex(ValueError, "only loop-mode 0"):
            _material_curves(takes, [_material_event("ramp", 1., .4, 0, clip_in=1 / 30, repeat=False, speed=2.,
                                                     **lane)], 3., **options)

    def test_the_cue_fade_expiry_option(self):
        """CUE_FADE_EXPIRY_RULE (r18 F4): 'dispatch_frame' starts the Mod.a cue fade at lane frame ceil(W x 60) - 1."""
        from webtools.core import sifac_stage_material_motion as material
        from webtools.core.sifac_stage_emission import compile_program
        lane = {"laneEnd": "clip_end", "windowStop": 1.134, "windowMilliseconds": 134, "fadeOutFrames": 8}
        takes = [_material_take("ramp", [_RAMP], 60., 12.)]
        events = [_material_event("ramp", 1., .4, 0, repeat=False, **lane)]
        program = compile_program(_MATERIALS, takes, [{"events": events}], palette=[[1., 1., 1., 1.]],
                                  controller_palette=[0, 0])
        starts = [material.source_lane_fades(program, duration=3., **options)[0]["fadeStart"]
                  for options in ({}, {"cue_fade_expiry": "dispatch_frame"})]
        self.assertEqual([round(start, 9) for start in starts], [round(1 + 9 / 60, 9), round(1 + 8 / 60, 9)])
        options = {"byte_quantized_ramps": True, "source_lane_ends": True}
        late = _material_curves(takes, events, 3., **options)
        early = _material_curves(takes, events, 3., **options, cue_fade_expiry="dispatch_frame")
        self.assertEqual(late, _material_curves(takes, events, 3., **options, cue_fade_expiry="next_frame"))
        self.assertNotEqual(late, early)
        fade = [key[1] for key in late[0]["keys"] if key[0] >= 1 + 9 / 60 - 1e-9]
        self.assertEqual(fade[:3], [key[1] for key in early[0]["keys"] if key[0] >= 1 + 8 / 60 - 1e-9][:3])
        with self.assertRaisesRegex(ValueError, "cue fade expiry"):
            _material_curves(takes, events, 3., **options, cue_fade_expiry="ceil")
        self.assertIn("r18 F4", material.CUE_FADE_EXPIRY_RULE)

    def test_a_speed_needs_the_option_and_events_without_one_are_unchanged(self):
        takes = [_material_take("glow", [_GLOW], 4., 4.)]
        with self.assertRaisesRegex(ValueError, "activation_speed"):
            _material_curves(takes, [_material_event("glow", .5, 2.3, 0, speed=2.)], 4.)
        for speed in (0., -1., float("nan"), "2"):
            with self.subTest(speed=speed), self.assertRaisesRegex(ValueError, "take speed"):
                _material_curves(takes, [_material_event("glow", .5, 2.3, 0, speed=speed)], 4., activation_speed=True)
        events = [_material_event("glow", .5, 2.3, 0, clip_in=.25)]
        self.assertEqual(_material_curves(takes, events, 4., activation_speed=True), _material_curves(takes, events, 4.))


class Kind3ConsumerTests(unittest.TestCase):
    """The 1x transform and spotlight rotation samplers refuse engine-rate kind-3 clips instead of replaying them."""

    def test_build_motion_curves_refuses_a_fade_driven_kind3_take(self):
        from types import SimpleNamespace as NS
        from tests.test_sifac_native_stage import _fixture
        from webtools.core import sifac_native_stage
        model, png, _, _, _ = _fixture()
        stage = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        stage["motionTakes"] = [NS(name="Spot", tracks=[NS(bone_name="MovingPanel", translation=[(0, (1, 2, 5))],
                                                           rotation=[], scale=[])])]
        stage["materialTakes"] = [{"name": "Spot"}]
        event = {"start": 1., "duration": 1., "values": {"animationTake": "Spot"}, "stageSourceCue": {"loopMode": 3}}
        self.assertTrue(sifac_native_stage.build_motion_curves(stage, [{"events": [event]}], 4))
        event["values"]["kind3Clip"] = "run_then_fade"
        with self.assertRaisesRegex(ValueError, "fade-driven kind-3"):
            sifac_native_stage.build_motion_curves(stage, [{"events": [event]}], 4)

    def test_the_material_program_refuses_engine_rate_kind3_and_kind4_anmt_takes(self):
        """compile_program compiles kind-1 records only; an engine-rate kind-3/4 event with an ANMT take is refused
        instead of losing its material animation, and the same cue without an engine value is skipped as before."""
        takes = [_material_take("glow", [_GLOW], 4., 4.)]
        for kind, values in ((3, {"kind3Clip": "fade", "speed": 0.}), (3, {"kind3Clip": "not_modelled"}),
                             (3, {"kind3Clip": "run_then_fade", "speed": 2.}), (4, {"speed": 2.})):
            event = _material_event("glow", .5, 2.3, 0, **values)
            event["stageSourceCue"] = {"kind": kind, "loopMode": 1, "unknownIds": [-1, 0, -1]}
            with self.subTest(kind=kind, values=values):
                with self.assertRaisesRegex(ValueError, f"kind-{kind} gimmick at the engine take rate"):
                    _material_curves(takes, [event], 4., activation_speed=True)
                for key in values:
                    del event["values"][key]
                self.assertEqual(_material_curves(takes, [event], 4.), [])
        # An engine-rate kind-3 event whose take has no emission binding (an ANSK-only clip) is not a material event.
        event = _material_event("spin", .5, 2.3, 0, kind3Clip="run_then_fade", speed=2.)
        event["stageSourceCue"] = {"kind": 3, "loopMode": 1, "unknownIds": [-1, 0, -1]}
        self.assertEqual(_material_curves(takes, [event], 4., activation_speed=True), [])

    def test_spotlight_rotations_refuse_an_engine_rate_kind3_cue(self):
        from tests.test_sifac_stage_spotlight_motion import _stage_and_cues
        from webtools.core import sifac_native_stage
        stage, cues = _stage_and_cues([(1., 2.5)])
        self.assertTrue(sifac_native_stage.build_motion_curves(stage, cues, 6.))
        cues[0]["events"][0]["values"]["kind3Clip"] = "not_modelled"
        with self.assertRaisesRegex(ValueError, "engine-rate kind-3"):
            sifac_native_stage.build_motion_curves(stage, cues, 6.)


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStageEngineRuleTests(unittest.TestCase):
    def test_the_four_substring_only_clips_resolve_in_archive_order(self):
        from webtools.core import sifac_stage_source
        expected = {("st003", "delfin"): (4, "003_beachday_delfin", "003_beachday_delfin_01.bmarc"),
                    ("st019", "move_spotlight"): (1, "019_move_head_", "019_move_head_001.bmarc"),
                    ("st101", "Starglow01"): (1, "101_starglow", "101_starglow_01.bmarc"),
                    ("st108", "arch_light"): (1, "archlight", "108_archlight.bmarc")}
        found = {}
        for stage in sorted({stage for stage, _ in expected}):
            path = Path(_PACS) / f"{stage}.pac"
            entries = sifac_stage_source.read_motion_entries(path)
            names = [row["name"] for row in entries]
            for cue in sifac_stage_source.read_cues(path, expected_sha256=None):
                if (stage, cue["name"]) in expected:
                    entry = sifac_stage_program.resolve_engine_clip(cue["clip"], names, kind=cue["kind"])
                    found[stage, cue["name"]] = cue["kind"], cue["clip"], entry
                    self.assertNotIn(cue["clip"] + ".bmarc", names)  # the exact lookup finds nothing
                    self.assertIn("ANSK", next(row for row in entries if row["name"] == entry)["chunks"])
        self.assertEqual(found, expected)
        # st019: the resolved entry is a take of the native stage, so the engine lookup gives move_spotlight its take.
        stage = sifac_stage_source.load_native(Path(_PACS) / "st019.pac")
        takes = {take.name for take in stage["motionTakes"]}
        self.assertIn("019_move_head_001", takes)
        self.assertNotIn("019_move_head_", takes)

    def test_census_of_the_engine_clip_rate_over_768_records(self):
        """research r11 C4: 2x 239 (174 kind-1 ANMT+ANSK, 63 kind-1 ANSK-only, 2 kind-4), fade-driven 100 (kind-3
        ANMT), 2x then fade-driven 22 (kind-3 ANSK-only), no main controller 407."""
        from collections import Counter
        from webtools.core import sifac_stage_source
        rates, detail = Counter(), Counter()
        stages = sorted(Path(_PACS).glob("st*.pac"))
        self.assertEqual(len(stages), 30)
        for path in stages:
            entries = sifac_stage_source.read_motion_entries(path)
            names = [row["name"] for row in entries]
            chunks = {row["name"]: "+".join(row["chunks"]) for row in entries}
            for cue in sifac_stage_source.read_cues(path, expected_sha256=None):
                rate = sifac_stage_program.engine_clip_rate(cue, entries)
                rates[rate] += 1
                if rate != "no_controller":
                    entry = sifac_stage_program.resolve_engine_clip(cue["clip"], names, kind=cue["kind"])
                    detail[cue["kind"], chunks[entry], rate] += 1
                else:
                    detail[cue["kind"], rate] += 1
        self.assertEqual(rates, {"double": 239, "fade": 100, "double_then_fade": 22, "no_controller": 407})
        self.assertEqual(detail, {(1, "ANMT+ANSK", "double"): 174, (1, "ANSK", "double"): 63,
                                  (4, "ANSK", "double"): 2, (3, "ANMT+ANSK", "fade"): 100,
                                  (3, "ANSK", "double_then_fade"): 22, (2, "no_controller"): 99,
                                  (3, "no_controller"): 57, (4, "no_controller"): 127, (6, "no_controller"): 124})

    def test_kind3_ansk_only_take_ends_never_reach_into_the_fade_advances(self):
        """KIND3_FADE_RULE: the controller wraps a fade time only when the take end lies in (0, 3) frames. The 22
        kind-3 ANSK-only records end at 0 (st012 spotLight_01, spotLight_01chara) or at 120 frames and more."""
        from webtools.core import sifac_stage_source
        ends = {}
        for path in sorted(Path(_PACS).glob("st*.pac")):
            entries = sifac_stage_source.read_motion_entries(path)
            rows = {row["name"]: row for row in entries}
            for cue in sifac_stage_source.read_cues(path, expected_sha256=None):
                if sifac_stage_program.engine_clip_rate(cue, entries) == "double_then_fade":
                    entry = sifac_stage_program.resolve_engine_clip(cue["clip"], entries, kind=3)
                    ends[path.stem, cue["name"]] = rows[entry]["endFrame"]
        self.assertEqual(len(ends), 22)
        self.assertEqual({key for key, end in ends.items() if end < 3},
                         {("st012", "spotLight_01"), ("st012", "spotLight_01chara")})
        self.assertEqual({ends["st012", "spotLight_01"], ends["st012", "spotLight_01chara"]}, {0.})
        self.assertGreaterEqual(min(end for end in ends.values() if end), 120.)

    def test_no_op299_group_record_carries_an_op2xx_type(self):
        """ENGINE_RATE_RULE: ops 2xx select record +0x0c == type (>= 0) and op299 groups need +0x0c == -1. Census:
        no record of the 30 stages has both a group 0..6 and a type."""
        from collections import Counter
        from webtools.core import sifac_stage_source
        census = Counter()
        for path in sorted(Path(_PACS).glob("st*.pac")):
            for cue in sifac_stage_source.read_cues(path, expected_sha256=None):
                _, group, kind = cue["unknownIds"]
                census[0 <= group <= 6, kind != -1] += 1
        self.assertEqual(census, {(True, False): 176, (False, True): 479, (False, False): 113})

    def test_every_stage_motion_entry_is_60_fps(self):
        """The engine advances ANHD frames by one per 60 Hz update, so take seconds = frames / 60 only at 60 fps."""
        from webtools.core import sifac_stage_source
        rates = {row["fps"] for path in sorted(Path(_PACS).glob("st*.pac"))
                 for row in sifac_stage_source.read_motion_entries(path) if row["fps"] is not None}
        self.assertEqual(rates, {60.})
