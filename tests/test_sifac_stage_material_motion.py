"""Tests of native material envelopes compiled from synthetic score cues."""

import os
from pathlib import Path
import unittest

from webtools.core.sifac_stage_emission import compile_program
from webtools.core.sifac_stage_material_motion import compile_native_material_curves


_MATERIALS = {"lamp": {"vEmissionRgba": [.1, .2, .3, 1.], "vModifierRgba": [1., 1., 1., 1.],
                      "gEmissionByShader": [{"shader": "test", "rgba": [2., 0., 0., .5]}],
                      "uvOffset": [0., .5]}}
_PALETTE = [[1., 1., 1., 1.], [.5, .25, 1., .5]]


def _take(name, *channels):
    return {"name": name, "fps": 4., "endFrame": 4., "tracks": [{"material": "lamp", "channels": channels}]}


def _event(name, start, duration, order, *, clip_in=0., repeat=True, mode=0):
    return {"id": f"{name}:{order}", "start": start, "duration": duration,
            "values": {"animationTake": name, "clipIn": clip_in, "repeat": repeat, "sourceCueOrder": [order, 0]},
            "stageSourceCue": {"kind": 1, "loopMode": 3 if repeat else 0, "unknownIds": [-1, 0, -1],
                               "materialPalette": {"selectorMode": 1, "applyMode": mode}}}


def _curves(takes, events, duration=4.):
    program = compile_program(_MATERIALS, takes, [{"events": events}], palette=_PALETTE, controller_palette=[0, 1])
    return {curve["property"]: curve["keys"] for curve in compile_native_material_curves(program, duration=duration)}


def _sample(keys, at):
    for left, right in zip(keys, keys[1:]):
        if left[0] <= at < right[0]:
            return left[1] if left[4] else left[1] + left[3] * (at - left[0])
    return keys[-1][1]


class MaterialMotionTests(unittest.TestCase):
    def test_score_order_overrides_same_property_then_reveals_earlier_clip(self):
        ramp = {"code": 10, "frames": [0., 4.], "values": [[.2, 0., 0.], [2.2, 0., 0.]]}
        held = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        takes = [_take("ramp", ramp), _take("held", held)]
        events = [_event("held", 0., .25, 1), _event("ramp", 0., .75, 0)]
        keys = _curves(takes, events)["_EmissiveColor.r"]
        self.assertAlmostEqual(_sample(keys, .125), 2.1)
        self.assertAlmostEqual(_sample(keys, .25), .45)
        self.assertAlmostEqual(_sample(keys, .5), .7)
        self.assertLess(keys[-3][0], .75)
        self.assertTrue(keys[-3][4])
        self.assertAlmostEqual(_sample(keys, .75), .2)

    def test_partial_repeat_preserves_score_phase_halfway_and_inverts_unity_v(self):
        uv = {"code": 5, "frames": [0., 2., 4.], "values": [[0.], [.75], [1.]],
              "frameExtras": [[0, 0], [4, 2], [8, 0]]}
        keys = _curves([_take("scroll", uv)], [_event("scroll", 1., 1.25, 0, clip_in=.25)])["_MainTex.offset.y"]
        self.assertAlmostEqual(_sample(keys, .2), -.5)
        self.assertAlmostEqual(_sample(keys, 1.), -.375)
        self.assertAlmostEqual(_sample(keys, 1.25), -.75)
        self.assertAlmostEqual(_sample(keys, 1.7), -.75)
        self.assertAlmostEqual(_sample(keys, 1.75), 0.)
        self.assertAlmostEqual(_sample(keys, 2.125), -.5625)
        self.assertAlmostEqual(_sample(keys, 2.25), -.5)

    def test_palette_modifier_replaces_rgba_after_packed_channels_and_keeps_vertex_emission_unscaled(self):
        rgb = {"code": 9, "frames": [0.], "values": [[13.8, 30.9, 236.4]]}
        alpha = {"code": 6, "frames": [0.], "values": [[32.9]]}
        emissive = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        takes = [_take("paint", rgb, alpha, emissive)]
        plain = _curves(takes, [_event("paint", 1., 1., 0)])
        self.assertAlmostEqual(_sample(plain["_TintColor.r"], 1.5), 13 / 255)
        self.assertAlmostEqual(_sample(plain["_TintColor.a"], 1.5), 32 / 255)
        painted = _curves(takes, [_event("paint", 1., 1., 0, mode=1)])
        self.assertAlmostEqual(_sample(painted["_TintColor.r"], 1.5), 128 / 255)
        self.assertAlmostEqual(_sample(painted["_TintColor.g"], 1.5), 64 / 255)
        self.assertAlmostEqual(_sample(painted["_TintColor.a"], 1.5), 128 / 255)
        self.assertAlmostEqual(_sample(painted["_EmissiveColor.r"], 1.5), 4.1)

    def test_requires_explicit_character_palette_for_a_palette_dependent_cue(self):
        emissive = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        program = compile_program(_MATERIALS, [_take("paint", emissive)],
                                  [{"events": [_event("paint", 1., 1., 0)]}], palette=_PALETTE)
        with self.assertRaisesRegex(ValueError, "source character palette and selector"):
            compile_native_material_curves(program, duration=3.)

    def test_uv_only_cue_uses_its_authored_values_without_a_palette(self):
        uv = {"code": 4, "frames": [0.], "values": [[.25]]}
        program = compile_program(_MATERIALS, [_take("scroll", uv)],
                                  [{"events": [_event("scroll", 1., 1., 0)]}])
        curve, = compile_native_material_curves(program, duration=3.)
        self.assertEqual(curve["property"], "_MainTex.offset.x")
        self.assertEqual(_sample(curve["keys"], 1.5), .25)


def _looped(name, start, duration, order, loop, *, clip_in=0., apply=0):
    event = _event(name, start, duration, order, clip_in=clip_in, repeat=loop != 0, mode=apply)
    event["stageSourceCue"]["loopMode"] = loop
    return event


def _hold_curves(takes, events, duration=6., **options):
    program = compile_program(_MATERIALS, takes, [{"events": events}], palette=_PALETTE, controller_palette=[0, 1])
    return {curve["property"]: curve["keys"]
            for curve in compile_native_material_curves(program, duration=duration, **options)}


class RemovalHoldTests(unittest.TestCase):
    """REMOVAL_HOLD_RULE: a loop-mode 1/2 ANMT event keeps its last value after removal (reset flag 0, eboot
    0x23947c..0x23949a, ANMT reset hook 0x46f8e0); loop modes 0/3 restore rest."""

    SCROLL = {"code": 4, "frames": [0., 4.], "values": [[0.], [1.]]}  # 1 s take, offset.x 0 -> 1

    def test_loop_mode_1_holds_its_end_value_until_the_next_activation(self):
        takes = [_take("scroll", self.SCROLL)]
        events = [_looped("scroll", 1., .5, 0, 1), _looped("scroll", 3., .25, 1, 1, clip_in=.5)]
        default = _hold_curves(takes, events)["_MainTex.offset.x"]
        held = _hold_curves(takes, events, removal_hold=True)["_MainTex.offset.x"]
        for at, rest, hold in ((.5, 0., 0.), (1.25, .25, .25), (2., 0., .5), (3.125, .625, .625), (4., 0., .75),
                               (5.9, 0., .75)):
            with self.subTest(at=at):
                self.assertAlmostEqual(_sample(default, at), rest)
                self.assertAlmostEqual(_sample(held, at), hold)

    def test_loop_mode_2_finishes_its_cycle_and_holds_the_take_end_value(self):
        """L2_FINISH_RULE: at window expiry loop byte 2 clears the loop flag (0x22d2ef) and the take plays on to the
        end of its cycle, where it clamps; removal then keeps that take-end value, not the window-end value."""
        takes = [_take("scroll", self.SCROLL)]
        keys = _hold_curves(takes, [_looped("scroll", 1., .5, 0, 2)], removal_hold=True)["_MainTex.offset.x"]
        for at, value in ((.5, 0.), (1.25, .25), (1.75, .75), (1.99, .99), (2.5, 1.), (5.9, 1.)):
            with self.subTest(at=at):
                self.assertAlmostEqual(_sample(keys, at), value)
        # Phase .5 and a 1.25 s window: take time 1.75 at expiry, so the second cycle ends at 1 + 1.5 = 2.5.
        keys = _hold_curves(takes, [_looped("scroll", 1., 1.25, 0, 2, clip_in=.5)], removal_hold=True)
        for at, value in ((1.25, .75), (2.25, .75), (2.49, .99), (3., 1.)):
            with self.subTest(phase=.5, at=at):
                self.assertAlmostEqual(_sample(keys["_MainTex.offset.x"], at), value)
        # The next event of the same take cuts the finishing cycle, as compile_cues cuts a finish_cycle_hold lane.
        keys = _hold_curves(takes, [_looped("scroll", 1., .5, 0, 2), _looped("scroll", 1.75, .25, 1, 1)],
                            removal_hold=True)["_MainTex.offset.x"]
        for at, value in ((1.7, .7), (1.8, .05), (3., .25)):
            with self.subTest(cut=True, at=at):
                self.assertAlmostEqual(_sample(keys, at), value)
        with self.assertRaisesRegex(ValueError, "exactly on a take cycle boundary"):
            _hold_curves(takes, [_looped("scroll", 1., 1., 0, 2)], removal_hold=True)
        # Without removal_hold the window still ends the event and the property rests.
        self.assertAlmostEqual(_sample(_hold_curves(takes, [_looped("scroll", 1., .5, 0, 2)])["_MainTex.offset.x"],
                                       1.75), 0.)

    def test_loop_modes_0_and_3_still_rest_and_compile_as_before(self):
        takes = [_take("scroll", self.SCROLL)]
        for loop in (0, 3):
            with self.subTest(loop=loop):
                events = [_looped("scroll", 1., .5, 0, loop), _looped("scroll", 3., .25, 1, loop, clip_in=.5)]
                self.assertEqual(_hold_curves(takes, events, removal_hold=True), _hold_curves(takes, events))

    def test_a_later_restoring_event_rests_and_a_later_holding_event_holds(self):
        takes = [_take("scroll", self.SCROLL)]
        events = [_looped("scroll", 1., .5, 0, 1), _looped("scroll", 3., .25, 1, 3, clip_in=.5)]
        keys = _hold_curves(takes, events, removal_hold=True)["_MainTex.offset.x"]
        self.assertAlmostEqual(_sample(keys, 2.), .5)
        self.assertAlmostEqual(_sample(keys, 4.), 0.)

    def test_unsettled_orders_and_palette_replacements_are_refused(self):
        takes = [_take("scroll", self.SCROLL)]
        same_end = [_looped("scroll", 1., 1., 0, 1), _looped("scroll", 1.5, .5, 1, 3)]
        with self.assertRaisesRegex(ValueError, "holding and a restoring cue at one time"):
            _hold_curves(takes, same_end, removal_hold=True)
        _hold_curves(takes, same_end)  # the default rule rests either way
        paint = [_take("paint", {"code": 9, "frames": [0.], "values": [[13.8, 30.9, 236.4]]})]
        with self.assertRaisesRegex(ValueError, "palette-replaced modifier on a loop-mode 1/2"):
            _hold_curves(paint, [_looped("paint", 1., 1., 0, 1, apply=1)], removal_hold=True)
        _hold_curves(paint, [_looped("paint", 1., 1., 0, 3, apply=1)], removal_hold=True)

    def test_a_frozen_take_holds_its_frozen_time(self):
        """TAKE_FREEZE_LANE_RULE (compile_cues take_advance='engine', TAKE_FREEZE_RULE, r20 A5): a loop-mode 1 event
        with a 534 ms window (expiry update kx = 32) shows clipIn + 2 x k / 60 up to lane frame 31 and that pose from
        then on; removal_hold carries the frozen value, not the 2.08 clip frames later continuous lane end."""
        from webtools.core import sifac_stage_material_motion as motion

        def event(**values):
            row = _looped("scroll", 1., .534, 0, 1, clip_in=1 / 30)
            row["values"].update(speed=2., takeAdvance=1 / 30, **values)
            return row

        frozen = {"windowMilliseconds": 534, "windowStop": 1.534, "freezeStart": 1. + 31 / 60,
                  "freezeClipIn": 1 / 30 + 2 * 31 / 60}
        takes = [_take("scroll", self.SCROLL)]
        options = {"activation_speed": True, "removal_hold": True}
        held = _hold_curves(takes, [event(**frozen)], **options)["_MainTex.offset.x"]
        running = _hold_curves(takes, [event()], **options)["_MainTex.offset.x"]
        for at, value in ((1.25, 1 / 30 + .5), (1. + 31 / 60 - 1e-6, 4 / 60), (1.52, 4 / 60), (1.533, 4 / 60),
                          (3., 4 / 60)):
            with self.subTest(at=at):
                self.assertAlmostEqual(_sample(held, at), value, places=5)
        self.assertAlmostEqual(_sample(running, 3.), 1 / 30 + 2 * .534 - 1, places=6)  # 0.1013: 2.08 frames later
        # Byte ramps keep the byte of lane frame 31 from that frame on.
        alpha = [_take("fade", {"code": 6, "frames": [0., 4.], "values": [[0.], [254.]]})]
        byte_options = {**options, "byte_quantized_ramps": True}
        fade = _hold_curves(alpha, [{**event(**frozen), "id": "fade:0", "values": {
            **event(**frozen)["values"], "animationTake": "fade"}}], **byte_options)["_TintColor.a"]
        # take time (2 + 2k) / 60 s, wrapped, 254 bytes per s: 8, 16, then 16 (running on it would be 25 at k = 32)
        for frame, byte in ((30, 8), (31, 16), (32, 16), (40, 16)):
            with self.subTest(frame=frame):
                self.assertAlmostEqual(_sample(fade, 1. + (frame + .5) / 60), byte / 255, places=9)
        # Inconsistent freeze values are refused.
        for broken in ({**frozen, "freezeClipIn": 1.}, {**frozen, "freezeStart": 1.52}):
            with self.subTest(broken=broken), self.assertRaisesRegex(ValueError, "frozen take time"):
                _hold_curves(takes, [event(**broken)], **options)
        self.assertEqual(motion.ENGINE_MATERIAL_OPTIONS,
                         {"activation_speed": True, "cue_fade_expiry": "dispatch_frame"})
        self.assertIn("r20 A5", motion.TAKE_FREEZE_LANE_RULE)

_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")
_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_COMMON = os.environ.get("SIFAC_TEST_COMMON_PAC")


@unittest.skipUnless(_SONGS and _PACS and _COMMON and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ZIP, SIFAC_TEST_STAGE_PAC_DIR, SIFAC_TEST_COMMON_PAC and SIFAC_TOOLS_DIR.")
class SourceRemovalHoldTests(unittest.TestCase):
    def test_0550_on_st001_holds_the_lightbar_scroll_between_its_loop_mode_1_windows(self):
        """0550@st001 default cues: removal_hold changes only lightbar_mt _MainTex.offset.y (001_stageoflive_Lightbar,
        loop mode 1), which keeps its scroll offset in the gaps after 23.85 s, 56.815 s and 73.315 s instead of
        snapping to rest; every other sampled value moves by less than 1e-6 (Glow_denkyu_A_mt holds an end value
        within 2e-7 of its rest emission after 73.315 s)."""
        import zipfile
        from webtools.core import sifac_stage_program, sifac_stage_source
        from webtools.core.sifac_stage_emission import parse_image_color_palette
        native = sifac_stage_source.decoder_modules()[0]
        common = sifac_stage_source._arc(Path(_COMMON).read_bytes(), native)
        palette = parse_image_color_palette(
            sifac_stage_source._arc(common["character_common.pac"], native)["character_params.bin"])
        stage = sifac_stage_source.load_native(Path(_PACS) / "st001.pac")
        with zipfile.ZipFile(_SONGS) as archive:
            live = sifac_stage_source._arc(archive.read("live/0550/0550.pac"), native)
        timeline = sifac_stage_source._arc(live["timeline.pac"], native)["scene_stage_0550_00.btlb"]
        lead, tempos = sifac_stage_program._read_score(next(
            sifac_stage_source._decompress(data, native) if data.startswith(b"cmp\0") else data
            for name, data in sifac_stage_source._arc(live["score.pac"], native).items()
            if sifac_stage_program._CHART_MEMBER.fullmatch(name)))
        duration = 5_540_153 / 48_000
        names = {take.name for take in stage["motionTakes"]} | {take["name"] for take in stage["materialTakes"]}
        tracks = sifac_stage_program.compile_cues(timeline, stage["sourceCues"], audio_lead=lead, tempos=tempos,
                                                  source_id="st001", duration=duration, take_names=names,
                                                  motion_entries=sifac_stage_source.read_motion_entries(
                                                      Path(_PACS) / "st001.pac"))
        program = compile_program(stage["sourceMaterialEmission"], stage["materialTakes"], tracks, palette=palette,
                                  controller_palette=[9, 9], scene_mode=0)
        default = {(row["material"], row["property"]): row["keys"]
                   for row in compile_native_material_curves(program, duration=duration)}
        held = {(row["material"], row["property"]): row["keys"]
                for row in compile_native_material_curves(program, duration=duration, removal_hold=True)}
        self.assertEqual(default.keys(), held.keys())
        grid = [index / 20 for index in range(int(duration * 20))]
        changed = {key for key in default
                   if any(abs(_sample(default[key], at) - _sample(held[key], at)) > 1e-6 for at in grid)}
        self.assertEqual(changed, {("lightbar_mt", "_MainTex.offset.y")})
        lightbar = default["lightbar_mt", "_MainTex.offset.y"], held["lightbar_mt", "_MainTex.offset.y"]
        for at, end in ((25., 23.85), (60., 56.8147), (80., 73.3147)):
            with self.subTest(at=at):
                self.assertEqual(_sample(lightbar[0], at), 0.)  # rest offset
                self.assertAlmostEqual(_sample(lightbar[1], at), _sample(lightbar[0], end - 1e-3), places=2)
                self.assertNotAlmostEqual(_sample(lightbar[1], at), 0., places=3)
