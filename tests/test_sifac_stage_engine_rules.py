"""Approved SIFAC engine rules of research r18 / r20 in the scene cue compiler (compile_cues) on synthetic programs,
the 4 rebuild songs' success-ending data, and the BTL clock helpers under unicorn."""
from fractions import Fraction
from math import ceil
import os
from pathlib import Path
import struct
import unittest

from webtools.core import sifac_stage_engine_rules as rules, sifac_stage_program as program
from webtools.core.sifac_stage_program import compile_cues

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:  # run from the tests folder
    import sifac_eboot_unicorn as emu


def _timeline(tracks):
    """A scene BTL of ``tracks`` [(kind, id, [(frame, duration, group or payload u32, opcode?), ...]), ...]."""
    headers, references, commands = [], [], []
    first = 0
    for kind, track_id, events in tracks:
        headers.append(struct.pack("<4I", kind, track_id, len(events) * 2, first * 16))
        for frame, duration, group, *opcode in events:
            pos = len(commands) * 20
            references.append(struct.pack("<4I", 1, pos, 0, pos))
            commands.append(struct.pack("<IIHHII", frame, duration, *(opcode or [299]), 4, 0, group))
        first += len(events)
    return (struct.pack("<4s5I", b"BTL\0", len(headers), 2 * first, first, 0, 0)
            + b"".join(headers + references + commands))


def _cue(name, kind, clip, group, mode, **extra):
    return {"name": name, "kind": kind, "index": extra.pop("index", None), "attachment": extra.pop("attachment", None),
            "clip": clip, "unknownIds": [-1, group, -1], "loopMode": mode, **extra}


_TAKES = ["scroll", "ray", "board", "spot", "min", "max"]
_COMMON = {"audio_lead": 2400, "tempos": [(0, 300000)], "source_id": "fixture", "duration": 60, "take_names": _TAKES,
           "motion_entries": [name + ".bmarc" for name in _TAKES]}
_ENGINE = {**_COMMON, "rate": "engine_double"}
_ADVANCE = Fraction(2, 60)  # ENGINE_TAKE_ADVANCE_FRAMES clip frames at 60 fps, gimmick speed 1.0


def _events(lanes, label=None):
    return [row for lane in lanes if label in (None, lane["label"]) for row in lane["events"]]


class EngineRulesModuleTests(unittest.TestCase):
    """sifac_stage_engine_rules: the constant and helpers shared with the unit compiler (AREA U)."""

    def test_the_advance_is_two_clip_frames_scaled_by_the_gimmick_speed(self):
        self.assertEqual(rules.ENGINE_TAKE_ADVANCE_FRAMES, 2)
        self.assertEqual(rules.engine_take_advance_frames(), 2)
        self.assertEqual(rules.engine_take_advance(), Fraction(1, 30))
        self.assertEqual(rules.engine_take_advance(.5), Fraction(1, 60))  # r20: proven for speed 0.5 in emulation
        self.assertEqual(rules.engine_take_advance(1, fps=30), Fraction(1, 15))
        self.assertEqual(rules.engine_take_advance_frames(Fraction(3, 10)), Fraction(3, 5))
        for speed in (-1, 17, float("inf"), float("nan"), "1", None):
            with self.subTest(speed=speed), self.assertRaisesRegex(ValueError, "gimmick speed"):
                rules.engine_take_advance_frames(speed)
        for fps in (0, -60, float("inf"), "60"):
            with self.subTest(fps=fps), self.assertRaisesRegex(ValueError, "take frame rate"):
                rules.engine_take_advance(fps=fps)

    def test_only_kind3_anmt_mains_are_excluded(self):
        self.assertFalse(rules.takes_engine_advance(3, anmt=True))
        for kind, anmt in ((1, False), (1, True), (3, False), (4, True), (4, False)):
            with self.subTest(kind=kind, anmt=anmt):
                self.assertTrue(rules.takes_engine_advance(kind, anmt=anmt))
        text = rules.ENGINE_TAKE_ADVANCE_RULE
        for fragment in ("r18 F5", "r20 A1-A6", "MAIN clip", "SUB clip", "loop mode 0 restarts", "loop modes 1/3",
                         "loop mode 2 (corrected", "kind 3 also advances", "EXCLUDED", "base animation"):
            self.assertIn(fragment, text)
        self.assertIs(program.engine_take_advance, rules.engine_take_advance)

    def test_window_expiry_update(self):
        """ENGINE_EXPIRY_RULE (r18 F4, r20 A5/V6): ceil(W x 60 / 1000) - 1 updates after the dispatch update."""
        for window_ms, expiry in ((2034, 122), (2033, 121), (34, 2), (35, 2), (50, 2), (2000, 119), (16, 0),
                                  (Fraction(100, 3), 1), (2034.0, 122)):
            with self.subTest(window_ms=window_ms):
                self.assertEqual(rules.engine_expiry_update(window_ms), expiry)
        for window_ms in (float("nan"), float("inf"), "2034", None, True):
            with self.subTest(window_ms=window_ms), self.assertRaisesRegex(ValueError, "gimmick window"):
                rules.engine_expiry_update(window_ms)
        for fragment in ("r18 F4", "r20 A5", "V6", "ceil(W x 60) - 1", "not modelled"):
            self.assertIn(fragment, rules.ENGINE_EXPIRY_RULE)

    def test_both_compilers_use_the_one_helper_module(self):
        """The scene and unit compilers share sifac_stage_engine_rules; neither keeps its own copy of a rule."""
        from webtools.core import sifac_stage_unit_program as unit
        for name in ("engine_take_advance", "engine_expiry_update", "takes_engine_advance"):
            with self.subTest(name=name):
                self.assertIs(getattr(program, name), getattr(rules, name))
        for name in ("engine_take_advance", "engine_take_advance_frames", "engine_expiry_update",
                     "takes_engine_advance"):
            with self.subTest(name=name):
                self.assertIs(getattr(unit, name), getattr(rules, name))
        text = rules.ENGINE_TAKE_ADVANCE_RULE
        for fragment in ("r20 C1-C3", "r20 A9", "not yet one rule in the two compilers", "TAKE_FREEZE_RULE"):
            self.assertIn(fragment, text)
        self.assertIn("ENGINE_TAKE_ADVANCE_RULE", unit.TAKE_ADVANCE_RULE)


class TakeAdvanceTests(unittest.TestCase):
    """take_advance='engine' (ENGINE_TAKE_ADVANCE_RULE, r18 F5 / r20 section 3)."""

    CUES = [_cue("Scroll", 1, "scroll", 2, 1), _cue("Ray", 1, "ray", 2, 0), _cue("Board", 1, "board", 2, 3),
            _cue("Laser", 2, None, 2, 1, index=5, attachment="Lamp")]
    ROWS = [(3, 1, [(60, 120, 2), (200, 30, 2), (600, 0, 2), (900, 300, 2)])]

    def compile(self, **options):
        return compile_cues(_timeline(self.ROWS), self.CUES, **_ENGINE, **options)

    def test_every_main_take_starts_two_clip_frames_ahead(self):
        plain, advanced = self.compile(), self.compile(take_advance="engine")
        self.assertEqual([row["values"]["clipIn"] for row in _events(advanced, "Ray")], [1 / 30] * 4)
        self.assertEqual([round(row["values"]["clipIn"] * 60, 9) for row in _events(advanced, "Scroll")],
                         [2., 246.08, 310.16, 314.24])  # 2 + 2 x the accumulated 2034, 534 and 34 ms windows
        self.assertEqual(_events(advanced, "Laser"), _events(plain, "Laser"))  # no motion clip: unchanged
        for label in ("Scroll", "Board", "Ray"):
            for before, after in zip(_events(plain, label), _events(advanced, label), strict=True):
                self.assertEqual((after["start"], after["duration"]), (before["start"], before["duration"]))
                self.assertEqual(after["values"].pop("takeAdvance"), 1 / 30)
                frozen = {key: after["values"].pop(key) for key in ("windowMilliseconds", "windowStop", "freezeStart",
                                                                     "freezeClipIn") if key in after["values"]}
                self.assertEqual(len(frozen), 0 if label == "Ray" else 4)  # TAKE_FREEZE_RULE: loop modes 1/3
                # loop 1/3: the carried phase + 2 (never in place of it); loop 0: 0 + 2 at every fire
                self.assertAlmostEqual(after["values"].pop("clipIn"), before["values"].pop("clipIn") + 1 / 30,
                                       places=12)
                self.assertEqual(after["values"], before["values"])

    def test_the_advance_needs_the_engine_rate(self):
        with self.assertRaisesRegex(ValueError, "engine take rate"):
            compile_cues(_timeline(self.ROWS), self.CUES, **_COMMON, take_advance="engine")

    def test_loop_mode_0_clip_end_lanes_count_the_advance(self):
        lanes = self.compile(take_advance="engine", loop0="clip_end", take_lengths={"ray": 5.})
        ends = [round(row["start"] + row["duration"], 9) for row in _events(lanes, "Ray")]
        # onset 12.4 + (5 - 1/30) / 2 (the window ends at 12.434); the others are cut by the next onset.
        self.assertEqual(ends[2], round(12.4 + (5 - 1 / 30) / 2, 9))

    def test_loop_mode_2_restarts_at_the_advance_after_its_clip_end(self):
        """The 0510 flagmove cells of test_loop_mode_2_finish_cycle_hold_in_take_time with the advance (r20 A5
        correction 1: the take runs to its end after the window, a re-fire then wraps to 0 + 2; a re-fire before
        that continues the phase + 2)."""
        source = _timeline([(3, 1, [(225, 1012, 3), (3318, 900, 3), (4218, 2588, 3), (4218, 2588, 4)])])
        cues = [_cue("Min", 1, "min", 3, 2), _cue("Max", 1, "max", 4, 2)]
        common = {**_ENGINE, "audio_lead": 3750, "tempos": [(0, 468750)], "duration": 97.5}
        lanes = compile_cues(source, cues, **common, loop2="finish_cycle_hold", take_lengths={"min": 12.5, "max": 10.},
                             take_advance="engine")
        minimum, maximum = (_events(lanes, label) for label in ("Min", "Max"))
        # 1: fresh, 0 + 2. 2 (59.05 s): after the first run's clip end (26.233 s) it detached, so 0 + 2 again.
        # 3 (74.05 s): before the second run's end (77.783 s) it is still attached; stop(1) + play keep t, so the
        # carried 1/30 + 2 x 15 s = 5 + 1/30 s (302 clip frames) with no second advance (r20 A5).
        self.assertEqual([row["values"]["clipIn"] for row in minimum], [1 / 30, 1 / 30, float(Fraction(5) + _ADVANCE)])
        self.assertEqual(round(minimum[2]["values"]["clipIn"] * 60, 9), 302.)
        self.assertEqual(maximum[0]["values"]["clipIn"], 1 / 30)
        # A: 1/30 + 33.8 s of take time -> 2 cycles; finish 7.5 + (37.5 - 1/30) / 2.
        self.assertAlmostEqual(minimum[0]["values"]["cycleFinish"], 7.5 + (37.5 - 1 / 30) / 2, places=9)
        self.assertAlmostEqual(minimum[1]["values"]["cycleFinish"], 59.05 + (37.5 - 1 / 30) / 2, places=9)
        # The third run: 5 + 1/30 + 2 x 43.167 s -> 7 cycles; finish 74.05 + (100 - 5 - 1/30) / 2, past 97.5.
        self.assertAlmostEqual(minimum[2]["values"]["cycleFinish"], 74.05 + (100 - 5 - 1 / 30) / 2, places=9)
        self.assertEqual(minimum[2]["start"] + minimum[2]["duration"], 97.5)
        self.assertEqual({row["values"]["takeAdvance"] for row in minimum + maximum}, {1 / 30})
        # Without the advance the carried phases are the same apart from the advance itself.
        plain = _events(compile_cues(source, cues, **common, loop2="finish_cycle_hold",
                                     take_lengths={"min": 12.5, "max": 10.}), "Min")
        self.assertEqual([row["values"]["clipIn"] for row in plain], [0., 0., 5.])

    def test_loop_mode_2_refires_at_the_clip_end(self):
        """A re-fire exactly at the clip end catches the run still attached (dispatch before the stage update): t
        wraps to 0 with no new advance; one frame later the run has detached and restarts at 0 + 2."""
        cues = [_cue("Min", 1, "min", 3, 2)]
        common = {**_ENGINE, "audio_lead": 0, "tempos": [(0, 468750)], "duration": 60,
                  "loop2": "finish_cycle_hold", "take_lengths": {"min": 1.}, "take_advance": "engine"}
        # 60 frames + 34 ms window from 1 s: 1/30 + 2 x 1.034 = 2.1013 s of take -> 2 cycles; finish 1 + (3 -
        # 1/30) / 2 = 2.4833 s = frame 149.
        for frame, expected in ((149, 0.), (150, 1 / 30), (148, 1 - 1 / 30)):
            with self.subTest(frame=frame):
                rows = _events(compile_cues(_timeline([(3, 1, [(60, 60, 3), (frame, 60, 3)])]), cues, **common))
                self.assertAlmostEqual(rows[0]["values"]["cycleFinish"], 149 / 60, places=12)
                self.assertAlmostEqual(rows[1]["values"]["clipIn"], expected, places=12)

    def test_kind3_ansk_clips_advance_and_anmt_clips_do_not(self):
        """r20 A5 K3 on a 3-frame window (a short cue: 34 ms, expiry update at lane frame ceil(2.04) - 1 = 2): the
        clip shows t = 2, 4 and, at the expiry update (state 3), 6; then fade value + 2 (2.875 ...) and 0 at the stop.
        r20 A6: an ANMT '04' clip has no advance (first value 1.0 at fade-in 0)."""
        cue = [_cue("Spot", 3, "spot", 3, 1)]
        options = {"kind3": "fade_driven", "take_fps": {"spot": 60.}, "take_end_frames": {"spot": 960.},
                   "take_advance": "engine"}
        short, = _events(compile_cues(_timeline([(3, 1, [(60, 2, 3)])]), cue, **_ENGINE, **options, anmt_takes=[]))
        values = short["values"]
        self.assertEqual((values["clipIn"], values["speed"], values["takeAdvance"], values["fadeStartFrame"]),
                         (1 / 30, 2., 1 / 30, 2))
        self.assertEqual([round((values["clipIn"] + values["speed"] * frame / 60) * 60, 9) for frame in (0, 1, 2)],
                         [2., 4., 6.])
        self.assertAlmostEqual(values["fadeStart"], short["start"] + 2 / 60, places=12)
        self.assertEqual([round(value * 60, 9) for value in values["fadeClipIn"]],
                         [2.875, 2.75, 2.625, 2.5, 2.375, 2.25, 2.125, 0.])
        anmt, = _events(compile_cues(_timeline([(3, 1, [(60, 2, 3)])]), cue, **_ENGINE, **options,
                                     anmt_takes=["spot"]))
        self.assertEqual((anmt["values"]["clipIn"], anmt["values"]["speed"]), (1 / 60, 0.))  # the value 1.0 frame
        self.assertNotIn("takeAdvance", anmt["values"])
        # After a completed fade the ANSK clip restarts at 0 + 2 (r20 V9); inside its window it carries the run.
        rows = [(60, 120, 3), (200, 30, 3), (230, 60, 3)]
        first, second, third = _events(compile_cues(_timeline([(3, 1, rows)]), cue, **_ENGINE, **options,
                                                     anmt_takes=[]))
        self.assertEqual([row["values"]["clipIn"] for row in (first, second)], [1 / 30, 1 / 30])
        self.assertAlmostEqual(third["values"]["clipIn"], 1 / 30 + 2 * .5, places=12)


class TakeFreezeTests(unittest.TestCase):
    """TAKE_FREEZE_RULE (r20 A5 and its verifier V5/V6: the expiry update of a loop-mode 1/3 take does not advance)."""

    CUES = [_cue("Scroll", 1, "scroll", 2, 1), _cue("Ray", 1, "ray", 3, 0)]

    def compile(self, rows, **options):
        return _events(compile_cues(_timeline([(3, 1, rows)]), self.CUES, **_ENGINE, take_advance="engine",
                                    **options))

    def test_the_frozen_time_and_pose(self):
        scroll, ray = self.compile([(60, 120, 2), (60, 120, 3)])
        # W = 2034 ms: expiry update kx = 122, so t = 2, 4, ..., 244 at lane frame 121, still 244 at 122 (2 x kx).
        values = scroll["values"]
        self.assertEqual((values["windowMilliseconds"], values["windowStop"]), (2034, 3.4 + 2.034))
        self.assertAlmostEqual(values["freezeStart"], 3.4 + 121 / 60, places=12)
        self.assertAlmostEqual(values["freezeClipIn"] * 60, 244, places=9)
        self.assertEqual(round(values["freezeClipIn"] * 60), 2 * (ceil(2034 * 60 / 1000) - 1))
        self.assertFalse({"windowMilliseconds", "freezeStart"} & ray["values"].keys())  # loop mode 0: no freeze
        # A carried phase: the second activation freezes at its clipIn + 2 x (kx - 1); kx = 32 for 534 ms.
        first, second = self.compile([(60, 120, 2), (200, 30, 2)])
        self.assertAlmostEqual(second["values"]["freezeClipIn"] - second["values"]["clipIn"], 2 * 31 / 60, places=12)
        # Without the advance (or the engine rate) there is no freeze value.
        plain, = _events(compile_cues(_timeline([(3, 1, [(60, 120, 2)])]), self.CUES, **_ENGINE))
        self.assertNotIn("freezeStart", plain["values"])
        self.assertIn("r20 A5", program.TAKE_FREEZE_RULE)

    def test_a_retrigger_by_the_expiry_update_never_freezes(self):
        for clock, rows, frozen in (("nominal", [(60, 120, 2), (182, 30, 2)], False),  # 122 updates: kx 122
                                    ("nominal", [(60, 120, 2), (183, 30, 2)], True),
                                    ("btl_fire", [(61, 120, 2), (182, 30, 2)], False),  # 121.02 updates: kx 121
                                    ("btl_fire", [(61, 120, 2), (183, 30, 2)], True)):
            with self.subTest(clock=clock, retrigger=rows[1][0]):
                first, second = self.compile(rows, clock=clock)
                self.assertEqual("freezeStart" in first["values"], frozen)
                self.assertEqual("freezeClipIn" in first["values"], frozen)
                self.assertIn("windowMilliseconds", first["values"])
                self.assertIn("freezeStart", second["values"])
        # A duration that ends the lane before the freeze leaves it out.
        early, = _events(compile_cues(_timeline([(3, 1, [(60, 120, 2)])]), self.CUES,
                                      **{**_ENGINE, "duration": 3.4 + 120 / 60}, take_advance="engine"))
        self.assertNotIn("freezeStart", early["values"])


class Kind3ExpiryAndLightTests(unittest.TestCase):
    """KIND3_FADE_RULE expiry at lane frame ceil(W x 60) - 1 (r18 F4) and KIND3_LIGHT_RULE (r18 Q4)."""

    CUE = [_cue("Spot", 3, "spot", 3, 1)]
    BARE = [_cue("Spot", 3, "none", 3, 1)]  # a kind-3 record whose clip resolves to no take: lights only
    OPTIONS = {"kind3": "fade_driven", "anmt_takes": ["spot"], "take_fps": {"spot": 60.},
               "take_end_frames": {"spot": 960.}}

    def compile(self, rows, cues=CUE, **options):
        return _events(compile_cues(_timeline([(3, 1, rows)]), cues, **_ENGINE, **{**self.OPTIONS, **options}))

    def test_the_expiry_update_is_one_frame_earlier_than_ceil(self):
        for duration, window_ms in ((120, 2034), (2, 34), (30, 534), (6, 134)):
            with self.subTest(duration=duration):
                row, = self.compile([(60, duration, 3)])
                expiry = ceil(window_ms * 60 / 1000) - 1
                self.assertEqual((row["values"]["windowMilliseconds"], row["values"]["fadeStartFrame"]),
                                 (window_ms, expiry))
                self.assertAlmostEqual(row["values"]["fadeStart"], 3.4 + expiry / 60, places=12)
                self.assertAlmostEqual(row["values"]["fadeStop"], 3.4 + (expiry + 8) / 60, places=12)
        self.assertIn("ceil(W x 60) - 1", program.KIND3_FADE_RULE)

    def test_an_ansk_retrigger_on_the_expiry_update_carries_the_run(self):
        # second command at lane frame 122 of the first (2034 ms window): dispatched before that frame's update
        first, second = self.compile([(60, 120, 3), (182, 30, 3)], anmt_takes=[])
        self.assertAlmostEqual(second["values"]["clipIn"], 2 * 122 / 60, places=12)
        self.assertNotIn("fadeClipIn", first["values"])  # stop(1) by the re-trigger: no fade
        with self.assertRaisesRegex(ValueError, "inside its fade-out"):
            self.compile([(60, 120, 3), (183, 30, 3)], anmt_takes=[])

    def test_btl_fire_retriggers_are_decided_by_their_update(self):
        """clock='btl_fire': 0xc3a70(61) = 1016 < the 1017 ms dispatch, so W = 1016 + 2000 - 1017 + 34 = 2033 ms and
        the expiry update is 121. Frame 182 fires at 3034 ms, 2017 ms (121.02 updates) later: by the expiry update,
        so the run carries, although 3034 ms is 0.33 ms after the expiry frame's time; frame 183 is inside the
        fade."""
        first, second = self.compile([(61, 120, 3), (182, 30, 3)], anmt_takes=[], clock="btl_fire")
        self.assertEqual((first["values"]["windowMilliseconds"], first["values"]["fadeStartFrame"]), (2033, 121))
        self.assertGreater(second["start"], first["start"] + 121 / 60)  # after the expiry frame's time
        self.assertNotIn("fadeClipIn", first["values"])
        self.assertAlmostEqual(second["values"]["clipIn"], 2 * 2.017, places=12)
        with self.assertRaisesRegex(ValueError, "inside its fade-out"):
            self.compile([(61, 120, 3), (183, 30, 3)], anmt_takes=[], clock="btl_fire")
        # After the stop (expiry 121 + 8 fade frames) the run restarts at 0.
        _, late = self.compile([(61, 120, 3), (190, 30, 3)], anmt_takes=[], clock="btl_fire")
        self.assertEqual(late["values"]["clipIn"], 0.)
        # The light keys: the re-trigger keeps the lights at 1.0 (not 0.9975 from a cut 0.33 ms into the fade).
        first, second = self.compile([(61, 120, 3), (182, 30, 3)], self.BARE, clock="btl_fire")
        keys = first["values"]["fadeValueKeys"]
        self.assertEqual([value for _, value in keys], [1., 1.])
        self.assertEqual([round(time, 12) for time, _ in keys], [3.417, 5.434])
        self.assertEqual(first["values"]["lightsEndRule"], "restarted")
        # Inside the fade the cut key holds the value of its update (lane frame 125: 1 - 4/8) at the onset.
        first, second = self.compile([(61, 120, 3), (186, 30, 3)], self.BARE, clock="btl_fire")
        self.assertEqual([value for _, value in first["values"]["fadeValueKeys"]], [1., 1., .875, .75, .625, .5])
        self.assertAlmostEqual(first["values"]["fadeValueKeys"][-1][0], second["start"], places=12)
        self.assertIn("_update_offset", program.KIND3_FADE_RULE)

    def test_light_values_play_fade_and_off(self):
        for cues in (self.CUE, self.BARE):
            with self.subTest(take=cues[0]["clip"]):
                row, = self.compile([(60, 120, 3)], cues)
                values = row["values"]
                self.assertEqual((values["lightPlayValue"], values["fadeStartFrame"]), (1.0, 122))
                keys = [[3.4, 1.]] + [[3.4 + (122 + j) / 60, 1 - j / 8] for j in range(9)]
                self.assertEqual(len(values["fadeValueKeys"]), len(keys))
                for key, expected in zip(values["fadeValueKeys"], keys):
                    self.assertAlmostEqual(key[0], expected[0], places=12)
                    self.assertEqual(key[1], expected[1])
                self.assertAlmostEqual(values["lightsOffAt"], 3.4 + 130 / 60, places=12)
                self.assertEqual("kind3Clip" in values, cues is self.CUE)
        rows = [(60, 120, 3)]
        # Without the kind-3 rule no light value is written (the default output stays unchanged).
        plain, = _events(compile_cues(_timeline([(3, 1, rows)]), self.CUE, **_ENGINE))
        self.assertFalse({"lightPlayValue", "fadeValueKeys", "lightsOffAt"} & plain["values"].keys())

    def test_a_reactivation_cuts_the_light_keys(self):
        first, second, third = self.compile([(60, 120, 3), (200, 30, 3), (230, 60, 3)], self.BARE)
        self.assertIn("lightsOffAt", first["values"])  # 5.7333 is after its 5.5667 stop
        self.assertEqual(second["values"]["lightsEndRule"], "restarted")
        self.assertNotIn("lightsOffAt", second["values"])
        self.assertEqual([[round(time, 9), value] for time, value in second["values"]["fadeValueKeys"]],
                         [[round(2.4 + 200 / 60, 9), 1.], [round(2.4 + 230 / 60, 9), 1.]])
        self.assertIn("lightsOffAt", third["values"])
        # A cut inside the fade keeps the keys before it and the value at the cut (here a key time: 0.5).
        first, second = self.compile([(60, 120, 3), (186, 30, 3)], self.BARE)
        self.assertEqual([value for _, value in first["values"]["fadeValueKeys"]], [1., 1., .875, .75, .625, .5])
        self.assertAlmostEqual(first["values"]["fadeValueKeys"][-1][0], second["start"], places=12)

    def test_cut_keys_interpolate_between_frames(self):
        keys = [(Fraction(0), Fraction(1)), (Fraction(1), Fraction(1)), (Fraction(2), Fraction(0))]
        values = {"lightsOffAt": 2.}
        program._cut_light_keys(values, (keys, 0., Fraction(0)), Fraction(3, 2))
        self.assertEqual(values, {"fadeValueKeys": [[0., 1.], [1., 1.], [1.5, .5]], "lightsEndRule": "restarted"})
        untouched = {"lightsOffAt": 2.}
        program._cut_light_keys(untouched, (keys, 0., Fraction(0)), Fraction(2))
        self.assertEqual(untouched, {"lightsOffAt": 2.})


class BtlFireClockTests(unittest.TestCase):
    """clock='btl_fire' (BTL_FIRE_RULE, r18 F2 / F6 corrected)."""

    def test_frame_milliseconds_truncate_like_0xc3a70(self):
        differ = [frames for frames in range(200_000) if program.btl_frame_milliseconds(frames) != frames * 1000 // 60]
        self.assertEqual((len(differ), differ[:3]), (393, [489, 963, 978]))
        self.assertEqual(program.btl_frame_milliseconds(489), 8149)

    def test_fire_milliseconds_are_ceil_plus_0_or_1(self):
        offsets = [program.btl_fire_milliseconds(frame) - -(-frame * 1000 // 60) for frame in range(1, 36001)]
        self.assertEqual((offsets.count(0), offsets.count(1), len(offsets)), (35724, 276, 36000))
        for frame in (1, 60, 61, 4218):
            fire = program.btl_fire_milliseconds(frame)
            self.assertTrue(program._btl_fires(fire, frame))
            self.assertFalse(program._btl_fires(fire - 1, frame))
        self.assertEqual(program.btl_fire_milliseconds(0), 0)
        for frame in (-1, 216_001, 1.0, True):
            with self.subTest(frame=frame), self.assertRaisesRegex(ValueError, "BTL frame"):
                program.btl_fire_milliseconds(frame)

    def test_windows_end_at_the_btl_end_whatever_the_phase(self):
        self.assertEqual(program.btl_window(60, 2000, 1000), (2000, 3034))
        self.assertEqual(program.btl_window(60, 2000, 1005), (1995, 3034))  # long cue: startMs + effMs + 34
        self.assertEqual(program.btl_window(60, 0, 1000), (0, 1034))  # short cue: 34 ms after the dispatch
        self.assertEqual(program.btl_window(60, 0, 1005), (1, 1040))  # ... or 35 ms

    def test_compile_cues_onsets_and_windows(self):
        source = _timeline([(3, 1, [(60, 120, 2), (61, 2, 3), (300, 489, 4)])])
        cues = [_cue("Long", 1, "scroll", 2, 1), _cue("Short", 1, "ray", 3, 1), _cue("Odd", 1, "board", 4, 1)]
        nominal = {lane["label"]: lane["events"][0] for lane in compile_cues(source, cues, **_COMMON)}
        fired = {lane["label"]: lane["events"][0] for lane in compile_cues(source, cues, **_COMMON, clock="btl_fire")}
        self.assertEqual(fired["Long"]["start"], 3.4)
        self.assertAlmostEqual(fired["Long"]["duration"], 2.034, places=12)
        self.assertEqual(fired["Long"], nominal["Long"])
        self.assertEqual(fired["Short"]["start"], (2400 + 1017) / 1000)  # ceil(1016.67)
        self.assertAlmostEqual(nominal["Short"]["start"], 2.4 + 61 / 60, places=12)
        # startMs 0xc3a70(61) = 1016 < the 1017 ms dispatch: window max(1, 1016 - 1017) = 1, so 35 ms
        self.assertAlmostEqual(fired["Short"]["duration"], .035, places=12)
        self.assertAlmostEqual(nominal["Short"]["duration"], .034, places=12)
        self.assertEqual(fired["Odd"]["start"], 7.4)
        self.assertAlmostEqual(fired["Odd"]["duration"], (8149 + 34) / 1000, places=12)  # 0xc3a70(489) = 8149
        self.assertAlmostEqual(nominal["Odd"]["duration"], (8150 + 34) / 1000, places=12)
        phased = {lane["label"]: lane["events"][0]
                  for lane in compile_cues(source, cues, **_COMMON, clock="btl_fire", dispatch_phase_ms=5)}
        self.assertEqual(phased["Long"]["start"], 3.405)
        self.assertAlmostEqual(phased["Long"]["start"] + phased["Long"]["duration"], 5.434, places=12)
        self.assertAlmostEqual(phased["Short"]["duration"], .035, places=12)
        self.assertEqual(phased["Long"]["values"]["clipIn"], 0)

    def test_the_dispatch_phase_option(self):
        source = _timeline([(3, 1, [(60, 120, 2)])])
        cues = [_cue("Long", 1, "scroll", 2, 1)]
        for phase, clock in ((18, "btl_fire"), (-1, "btl_fire"), (1.0, "btl_fire"), (True, "btl_fire"),
                             (1, "nominal")):
            with self.subTest(phase=phase, clock=clock), self.assertRaisesRegex(ValueError, "dispatch phase"):
                compile_cues(source, cues, **_COMMON, clock=clock, dispatch_phase_ms=phase)
        compile_cues(source, cues, **_COMMON, clock="btl_fire", dispatch_phase_ms=17)
        self.assertEqual(program.DISPATCH_PHASE_LIMIT_MS, 17)
        for fragment in ("phase of 0..17 ms", "default 0", "model choice"):
            self.assertIn(fragment, program.BTL_FIRE_RULE)


class Frame0Tests(unittest.TestCase):
    """frame0='btl_window' (FRAME0_RULE, r18 F7 / F9)."""

    CUES = [_cue("Head", 1, "scroll", 2, 1), _cue("Tail", 1, "ray", 3, 0)]

    def test_frame0_commands_fire_once_and_end_at_the_btl_window(self):
        source = _timeline([(3, 1, [(0, 120, 2), (0, 489, 3), (300, 60, 2)])])
        default = compile_cues(source, self.CUES, **_COMMON)
        rearmed = compile_cues(source, self.CUES, **_COMMON, frame0="btl_window")
        head, tail = (_events(rearmed, label) for label in ("Head", "Tail"))
        self.assertEqual((len(head), len(tail)), (2, 1))  # one activation per frame-0 command
        self.assertEqual((head[0]["start"], head[0]["duration"]), (0, (2400 + 2000 + 34) / 1000))
        self.assertEqual(tail[0]["duration"], (2400 + 8150 + 34) / 1000)  # nominal effMs with the nominal clock
        self.assertEqual(_events(default, "Head")[0]["duration"], 2.034)
        self.assertEqual((head[1]["start"], head[1]["duration"]),
                         (_events(default, "Head")[1]["start"], _events(default, "Head")[1]["duration"]))
        self.assertEqual(head[1]["values"]["clipIn"], 4.434)  # loop mode 1 carries the longer frame-0 lane
        fired = compile_cues(source, self.CUES, **_COMMON, frame0="btl_window", clock="btl_fire")
        self.assertEqual(_events(fired, "Tail")[0]["duration"], (2400 + 8149 + 34) / 1000)  # 0xc3a70 effMs

    def test_a_frame0_command_without_a_window_is_refused(self):
        source = _timeline([(3, 1, [(0, 4, 2)])])  # 4 frames: not above the 4-frame short-cue threshold
        with self.assertRaisesRegex(ValueError, "frame-0 SIFAC stage cue without a window"):
            compile_cues(source, self.CUES, **_COMMON, frame0="btl_window")
        compile_cues(source, self.CUES, **_COMMON)

    def test_the_lead_in_member_rule_is_recorded(self):
        for fragment in ("r18 F11", "24 lead-in songs", "0540 and 0550 are not lead-in songs"):
            self.assertIn(fragment, program.LEAD_IN_MEMBER_RULE)


class EndingTests(unittest.TestCase):
    """ending='success' / 'fail' (ENDING_RULE, r20 P1-P6; D01: the success branch is baked)."""

    CUES = [_cue(f"G{group}", 1, "scroll", group, 1) for group in range(6)]
    TRACKS = [(3, 1, [(0, 300, 1), (100, 200, 2), (400, 300, 3), (500, 100, 2)]),
              (3, 2, [(400, 300, 4), (600, 100, 2)])]

    def rows(self, tracks=TRACKS, **options):
        return [(row["values"]["sourceFrame"], row["values"]["gimmickGroup"], row["values"].get("sourceTrack"))
                for row in sorted(_events(compile_cues(_timeline(tracks), self.CUES, **_COMMON, **options)),
                                  key=lambda row: (row["start"], row["label"]))]

    def test_success_is_track_1_before_the_switch_and_only_track_2_after_it(self):
        self.assertEqual(self.rows(ending="success", appeal_frame=350),
                         [(0, 1, [3, 1]), (100, 2, [3, 1]), (400, 4, [3, 2]), (600, 2, [3, 2])])
        self.assertEqual(self.rows(ending="fail", appeal_frame=350),
                         [(0, 1, [3, 1]), (100, 2, [3, 1]), (400, 3, [3, 1]), (500, 2, [3, 1])])
        self.assertEqual(self.rows(ending="fail"), self.rows(ending="fail", appeal_frame=350))
        self.assertEqual(self.rows(), [(0, 1, None), (100, 2, None), (400, 3, None), (500, 2, None)])
        lanes = compile_cues(_timeline(self.TRACKS), self.CUES, **_COMMON, ending="success", appeal_frame=350)
        self.assertEqual({(row["values"]["ending"], row["values"]["endingSwitchFrame"]) for row in _events(lanes)},
                         {("success", 400)})
        # The ending option keeps every other value: the default output plus the three ending values.
        fail = compile_cues(_timeline(self.TRACKS), self.CUES, **_COMMON, ending="fail")
        for row in _events(fail):
            for key in ("sourceTrack", "ending", "endingSwitchFrame"):
                del row["values"][key]
        self.assertEqual(fail, compile_cues(_timeline(self.TRACKS), self.CUES, **_COMMON))

    def test_the_switch_is_the_first_latch_event_at_or_after_f69(self):
        timeline = _timeline(self.TRACKS)
        self.assertEqual(program.ending_switch_frame(timeline, 350), 400)
        self.assertEqual(program.ending_switch_frame(timeline, 400), 400)
        self.assertEqual(program.ending_switch_frame(timeline, 501), 600)  # any track
        self.assertIsNone(program.ending_switch_frame(timeline, 601))
        # An op 2xx START event recomputes the latch too (P1); other opcodes do not.
        tracks = [(3, 1, [(0, 300, 1), (100, 200, 2), (360, 0, 0, 115), (380, 0, 0, 212), (400, 300, 3),
                          (500, 100, 2)]), self.TRACKS[1]]
        self.assertEqual(program.ending_switch_frame(_timeline(tracks), 350), 380)
        self.assertEqual(self.rows(tracks, ending="success", appeal_frame=350)[2:],
                         [(400, 4, [3, 2]), (600, 2, [3, 2])])
        # No event at or after F69: the latch is never recomputed, so the whole song is (3, 1).
        self.assertEqual(self.rows(ending="success", appeal_frame=700), self.rows(ending="fail"))
        for frame in (-1, 1.5, "350", None):
            with self.subTest(frame=frame), self.assertRaisesRegex(ValueError, "appeal note frame"):
                program.ending_switch_frame(timeline, frame)

    def test_the_options_are_checked(self):
        source = _timeline(self.TRACKS)
        with self.assertRaisesRegex(ValueError, "needs the appeal note frame"):
            compile_cues(source, self.CUES, **_COMMON, ending="success")
        for options in ({"appeal_frame": 350}, {"ending": "fail", "appeal_frame": -1},
                        {"ending": "success", "appeal_frame": 3.5}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "appeal note frame"):
                compile_cues(source, self.CUES, **_COMMON, **options)
        twice = [self.TRACKS[0], self.TRACKS[1], (3, 2, [(450, 10, 5)])]
        with self.assertRaisesRegex(ValueError, "more than one success stage cue track"):
            compile_cues(_timeline(twice), self.CUES, **_COMMON, ending="fail")


def _score(channel, rows, *, division=480, tempo=500000):
    """A score SCD of ``rows`` [(kind, tick, value)] in file order (32-byte records from 0x40)."""
    records = b"".join(struct.pack("<HHiI20x", 0, kind, tick, value) for kind, tick, value in rows)
    length = 64 + len(records)
    return struct.pack("<4s7I32x", b"Scor", length, len(rows), tempo, division, 0, 0, channel) + records


class AppealNoteFrameTests(unittest.TestCase):
    """appeal_note_frame (ENDING_RULE: 0x38dbf0 segments in file order, 0x38e030 tick -> ms, 0xc39f0 frame)."""

    def test_single_and_multi_tempo_charts(self):
        ch1 = _score(1, [(2, 0, 468750)])
        ch5 = _score(5, [(2, 0, 468750), (0, 100, 60), (0, 72000, 69), (0, 72000, 0)])
        # 0510: 72000 x 976.5625 us = 70312.5 ms -> 70313 -> floor(4218.78)
        self.assertEqual(program.appeal_note_frame(ch1, ch5), 4218)
        tempos = _score(1, [(2, 0, 500000), (2, 1920, 250000)])
        # 1920 ticks at 1041.667 us = 2 s, then 480 ticks at 520.833 us: 2.25 s -> frame 135
        self.assertEqual(program.appeal_note_frame(tempos, _score(5, [(0, 2400, 69)])), 135)
        self.assertEqual(program.appeal_note_frame(tempos, _score(5, [(0, 960, 69)])), 60)

    def test_refusals(self):
        ch1 = _score(1, [(2, 0, 468750)])
        for notes in ([], [(0, 1, 69), (0, 2, 69)], [(2, 1, 69)]):
            with self.subTest(notes=notes), self.assertRaisesRegex(ValueError, "exactly one appeal note"):
                program.appeal_note_frame(ch1, _score(5, notes))
        with self.assertRaisesRegex(ValueError, "channel 1"):
            program.appeal_note_frame(_score(5, [(2, 0, 1)]), _score(5, [(0, 1, 69)]))
        with self.assertRaisesRegex(ValueError, "no tempo row"):
            program.appeal_note_frame(_score(1, [(0, 0, 1)]), _score(5, [(0, 1, 69)]))
        members = {"score_0510_00_a_ch1.scd": ch1, "score_0510_00_a_ch5.scd": _score(5, [(0, 72000, 69)]),
                   "score_0510_01_a_ch1.scd": ch1, "score_0510_01_a_ch5.scd": _score(5, [(0, 36000, 69)]),
                   "score_0510_02_a_ch1.scd": ch1, "score_0510_00_lyric.scd": b""}
        self.assertEqual(program.chart_appeal_frames(members), {"00": 4218, "01": 2109})


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")
_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_REBUILD = {"0510": "st011", "0540": "st004", "0550": "st001", "0340": "st019"}


@unittest.skipUnless(_SONGS and _PACS and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ZIP, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class RebuildSongEndingTests(unittest.TestCase):
    """r20 P1-P6 / section 4 values of the 4 rebuild songs from the original song and stage data."""

    @classmethod
    def setUpClass(cls):
        import zipfile
        from webtools.core import sifac_stage_source
        native = sifac_stage_source.decoder_modules()[0]
        cls.songs, cls.score_pacs = {}, {}
        with zipfile.ZipFile(_SONGS) as archive:
            cls.score_pacs["0500"] = sifac_stage_source._arc(archive.read("live/0500/0500.pac"), native)["score.pac"]
            for song in _REBUILD:
                live = sifac_stage_source._arc(archive.read(f"live/{song}/{song}.pac"), native)
                cls.score_pacs[song] = live["score.pac"]
                timeline = sifac_stage_source._arc(live["timeline.pac"], native)[f"scene_stage_{song}_00.btlb"]
                scores = sifac_stage_source._arc(live["score.pac"], native)
                ch1 = sorted(name for name in scores if program._CHART_MEMBER.fullmatch(name))[0]
                raw = scores[ch1]
                clock = program._read_score(sifac_stage_source._decompress(raw, native)
                                            if raw.startswith(b"cmp\0") else raw)
                cls.songs[song] = timeline, scores, clock
        cls.stages = {}
        for stage in set(_REBUILD.values()):
            path = Path(_PACS) / f"{stage}.pac"
            entries = sifac_stage_source.read_motion_entries(path)
            cls.stages[stage] = (sifac_stage_source.read_cues(path, expected_sha256=None), entries,
                                 [program._take_name(row["name"]) for row in entries
                                  if row["name"].casefold().endswith(".bmarc")])

    def test_appeal_note_and_switch_frames(self):
        """F69 is the same for every chart of these songs; 0340 is multi-tempo (file-order segments of 0x38dbf0,
        traced by the r20 verifier: F69 6231), and its switch 6256 is the next event frame."""
        expected = {"0510": (4218, 4218), "0540": (4608, 4608), "0550": (5056, 5056), "0340": (6231, 6256)}
        for song, (appeal, switch) in expected.items():
            with self.subTest(song=song):
                timeline, scores, _ = self.songs[song]
                frames = program.chart_appeal_frames(scores)
                self.assertEqual(set(frames.values()), {appeal})
                self.assertEqual(len(frames), 9)
                self.assertEqual(program.ending_switch_frame(timeline, appeal), switch)

    def test_score_pac_reader(self):
        """score_appeal_frame reads a song's score PAC; 0500's charts differ (r20: 4630 / 4635), so it needs the
        difficulty there."""
        import tempfile
        from webtools.core import sifac_stage_source
        with tempfile.TemporaryDirectory() as folder:
            paths = {}
            for song, raw in self.score_pacs.items():
                paths[song] = Path(folder) / f"{song}_score.pac"
                paths[song].write_bytes(raw)
            self.assertEqual(program.score_appeal_frame(paths["0340"]), 6231)
            self.assertEqual(program.score_appeal_frame(paths["0540"], difficulty="03"), 4608)
            frames = program.chart_appeal_frames(sifac_stage_source._arc(
                self.score_pacs["0500"], sifac_stage_source.decoder_modules()[0]))
            self.assertEqual(set(frames.values()), {4630, 4635})
            with self.assertRaisesRegex(ValueError, "differs between this song's difficulties"):
                program.score_appeal_frame(paths["0500"])
            for difficulty, frame in frames.items():
                self.assertEqual(program.score_appeal_frame(paths["0500"], difficulty=difficulty), frame)
            with self.assertRaisesRegex(ValueError, "no chart of that difficulty"):
                program.score_appeal_frame(paths["0500"], difficulty="99")
            with self.assertRaisesRegex(ValueError, "score PAC"):
                program.score_appeal_frame(Path(folder) / "score.scd")

    def test_the_tracks_from_the_switch_frame(self):
        from webtools.core import sifac_stage_timeline
        expected = {"0510": ({1: 2588, 2: 2588, 3: 2588, 4: 2588}, {1: 2588, 2: 2588, 3: 2588, 4: 2588}),
                    "0540": ({1: 2286, 2: 2286, 3: 2286, 5: 2286}, {1: 2290, 2: 2290, 3: 2290, 4: 2290}),
                    "0550": ({1: 1865, 2: 1865, 3: 1865, 5: 1865}, {1: 1865, 2: 1865, 3: 1865, 4: 1865}),
                    "0340": ({0: 1325, 2: 1336, 3: 1339, 4: 1339}, {0: 1336, 2: 1339, 3: 1339, 5: 1339})}
        switches = {"0510": 4218, "0540": 4608, "0550": 5056, "0340": 6256}
        for song, (fail, success) in expected.items():
            with self.subTest(song=song):
                tracks = {track["id"]: track for track in sifac_stage_timeline.read_timeline(self.songs[song][0])
                          if track["kind"] == 3}
                found = []
                for track_id in (1, 2):
                    events = [event for event in tracks[track_id]["events"] if event["opcode"] == 299]
                    found.append({int.from_bytes(bytes.fromhex(event["payload"])[:4], "little"):
                                  event["sourceDuration"] for event in events
                                  if event["sourceFrame"] >= switches[song]})
                    self.assertEqual({event["sourceFrame"] for event in events
                                      if event["sourceFrame"] >= switches[song]}, {switches[song]})
                self.assertEqual(tuple(found), (fail, success))
                self.assertFalse([event for event in tracks[2]["events"] if event["sourceFrame"] < switches[song]
                                  and event["opcode"] in program._LATCH_OPCODES])

    def compile(self, song, **options):
        timeline, scores, (lead, tempos) = self.songs[song]
        cues, entries, takes = self.stages[_REBUILD[song]]
        return compile_cues(timeline, cues, audio_lead=lead, tempos=tempos, source_id=song, duration=3600,
                            take_names=takes, motion_entries=entries, **options)

    def test_success_ending_timelines(self):
        def after(lanes, switch):
            return sorted((row["values"]["gimmickGroup"], row["label"], row["values"].get("animationTake"),
                           row["values"].get("sourceTrack", [3, 1])[1])
                          for row in _events(lanes) if row["values"]["sourceFrame"] >= switch)

        # 0510: both endings identical (groups 1-4, dur 2588) apart from the track marker.
        success = self.compile("0510", ending="success", appeal_frame=4218)
        fail = self.compile("0510", ending="fail", appeal_frame=4218)
        self.assertEqual([row[:3] for row in after(success, 4218)], [row[:3] for row in after(fail, 4218)])
        self.assertEqual({row[3] for row in after(success, 4218)}, {2})
        # 0540: group 4 (the balloon, 004_mot_balloon) only in the success ending; group 5 only in the fail one.
        success, fail = (after(self.compile("0540", ending=ending, appeal_frame=4608), 4608)
                         for ending in ("success", "fail"))
        self.assertIn((4, "004_mot_balloon", "004_mot_balloon", 2), success)
        self.assertNotIn(4, {row[0] for row in fail})
        self.assertNotIn(5, {row[0] for row in success})
        self.assertNotIn("004_mot_balloon", {row["values"].get("animationTake")
                                             for row in _events(self.compile("0540"))})
        # 0550 group 4 / 5 and 0340 group 5 / 4 (roles reversed).
        for song, switch, appeal, win, lose in (("0550", 5056, 5056, 4, 5), ("0340", 6256, 6231, 5, 4)):
            with self.subTest(song=song):
                success = after(self.compile(song, ending="success", appeal_frame=appeal), switch)
                fail = after(self.compile(song, ending="fail", appeal_frame=appeal), switch)
                self.assertIn(win, {row[0] for row in success})
                self.assertNotIn(lose, {row[0] for row in success})
                self.assertIn(lose, {row[0] for row in fail})
                self.assertEqual({row[3] for row in success}, {2})
        # Before the switch every ending is the default (3, 1) program.
        for song, switch, appeal in (("0540", 4608, 4608), ("0340", 6256, 6231)):
            default = [(row["start"], row["label"]) for row in _events(self.compile(song))
                       if row["values"]["sourceFrame"] < switch]
            success = [(row["start"], row["label"]) for row in _events(self.compile(song, ending="success",
                                                                                     appeal_frame=appeal))
                       if row["values"]["sourceFrame"] < switch]
            self.assertEqual(sorted(default), sorted(success))

    def engine_options(self, song):
        """ENGINE_SCENE_OPTIONS with the source lane and kind-3 rules, their take data from the motion entries."""
        _, entries, _ = self.stages[_REBUILD[song]]
        rows = {program._take_name(row["name"]): row for row in entries
                if row["name"].casefold().endswith(".bmarc") and row["fps"]}
        return {**program.ENGINE_SCENE_OPTIONS, "loop0": "clip_end", "loop2": "finish_cycle_hold",
                "take_lengths": {name: row["endFrame"] / row["fps"] for name, row in rows.items()},
                "kind3": "fade_driven", "anmt_takes": [name for name, row in rows.items() if "ANMT" in row["chunks"]],
                "take_fps": {name: row["fps"] for name, row in rows.items()},
                "take_end_frames": {name: row["endFrame"] for name, row in rows.items()}}

    def test_the_engine_scene_options_with_each_ending(self):
        """The whole approved rule set (ENGINE_SCENE_OPTIONS, clip_end / finish_cycle_hold lanes, fade-driven kind
        3) compiles the 4 rebuild songs with either ending: the switch frame, (3, 2) only from it on in the success
        ending, the groups each ending plays from the switch, the take advance on every take activation and the
        carried loop-mode 2 phase of 0510 flagmove_min (2, 2, then 302 clip frames: r20 A5, no second advance)."""
        expected = {"0510": (4218, 4218, {3, 4}, {3, 4}), "0540": (4608, 4608, {1, 4}, {1, 5}),
                    "0550": (5056, 5056, {1, 2, 3, 4}, {1, 2, 3, 5}), "0340": (6231, 6256, {0, 2, 5}, {0, 2, 4})}
        for song, (appeal, switch, won, lost) in expected.items():
            for ending, groups in (("success", won), ("fail", lost)):
                with self.subTest(song=song, ending=ending):
                    rows = _events(self.compile(song, ending=ending, appeal_frame=appeal, **self.engine_options(song)))
                    self.assertEqual({row["values"]["endingSwitchFrame"] for row in rows}, {switch})
                    after = [row for row in rows if row["values"]["sourceFrame"] >= switch]
                    self.assertEqual({row["values"]["gimmickGroup"] for row in after}, groups)
                    self.assertEqual({tuple(row["values"]["sourceTrack"]) for row in after},
                                     {(3, 2) if ending == "success" else (3, 1)})
                    self.assertEqual({tuple(row["values"]["sourceTrack"]) for row in rows
                                      if row["values"]["sourceFrame"] < switch}, {(3, 1)})
                    takes = [row for row in rows if "animationTake" in row["values"]]
                    self.assertTrue(takes)
                    self.assertEqual({row["values"]["takeAdvance"] for row in takes}, {1 / 30})
                    if song == "0510":
                        flag = [row["values"]["clipIn"] for row in rows if row["label"] == "flagmove_min"]
                        self.assertEqual([round(value * 60, 9) for value in flag], [2., 2., 302.])
                    if song == "0540":
                        self.assertEqual(ending == "success",
                                         "004_mot_balloon" in {row["values"]["animationTake"] for row in takes})
        self.assertNotIn("ending", program.ENGINE_SCENE_OPTIONS)  # the caller chooses the ending (D01: success)


_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")


@unittest.skipUnless(_EBOOT and Path(_EBOOT).is_file() and emu.available(),
                     "Set SIFAC_TEST_EBOOT to the SIFAC eboot.bin (needs unicorn and capstone).")
class EbootBtlClockTests(unittest.TestCase):
    """0xc3a70 (frames as f32 -> trunc(f32(f / 60) x 1000) ms) and 0xc3a50 (ms in esi -> f32(f32(ms / 1000) x 60)
    frames) run under unicorn against btl_frame_milliseconds and the fire test of btl_fire_milliseconds."""

    @classmethod
    def setUpClass(cls):
        cls.machine = emu.Machine(Path(_EBOOT).read_bytes(), (0xC3A70, 0xC3A50))

    def test_frame_milliseconds(self):
        frames = list(range(0, 3000)) + [489, 963, 978, 2588, 8458, 199_999]
        for frame in frames:
            got = self.machine.call(0xC3A70, floats=(float(frame),))[0] & 0xFFFFFFFF
            if got != program.btl_frame_milliseconds(frame):
                self.fail(f"0xc3a70({frame}) = {got}, port {program.btl_frame_milliseconds(frame)}")

    def test_fire_frames(self):
        for milliseconds in list(range(0, 3000)) + [70313, 76800, 84275, 103860]:
            got = float(self.machine.call(0xC3A50, 0, milliseconds)[1])
            frames = program._f32(program._f32(program._f32(float(milliseconds)) / 1000.0) * 60.0)
            if got != frames:
                self.fail(f"0xc3a50({milliseconds}) = {got}, port {frames}")


if __name__ == "__main__":
    unittest.main()
