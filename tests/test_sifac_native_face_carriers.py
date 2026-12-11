"""Original SIFAC face carriers: default outputs stay pinned, and the opt-in options hold on every song."""

from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from struct import pack, unpack
import unittest
import zipfile

from webtools.core import sifac_native_eye_binding as eyes, sifac_native_face as face, sifac_native_lips as lips
from webtools.core import mv_studio_timeline, sifac_performer_lanes, sifac_stage_source

from tests.test_sifac_performer_lanes import _casts, _file, _song_files


_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")
_COMMON = _file("SIFAC_TEST_COMMON_PAC")
# Optional: the original ordinary blink motion (BMAR104, e.g. mot_06_maki_facial_100_blink.bmarc).
_BLINK = _file("SIFAC_TEST_BLINK_MORPH")
# Optional: a stock SIFAS live timeline bundle with Member1 eye and gaze lanes (e.g. live_timeline__M_3c_3d.unity3d).
_STOCK = _file("SIFAC_TEST_STOCK_LIVE_TIMELINE")
# The CUSA24620 eboot.bin, for the eboot constant checks.
_EBOOT = _file("SIFAC_TEST_EBOOT")
_CLOCKS = ((0, 3600.), (2400, 95.5))
# Digests of the default reader outputs at 35f6db4, before the opt-in carriers. Face rows are compared under the
# old field names, which are the only change to the default output.
_PINNED = {"blink": "17306bde96a5a0b388b4591e14b62d547a050e812ed20c8aad97afc34249d2f4",
           "face": "8e1411b0271a800137cdd5f9c2877738f7c9367dbb3399cde827a461e8d8af21",
           "gaze": "9c89c01e085b1d7b87a6285eb37fa98eccaddbbb213c1d2d50ec59bf43fdbc2b",
           "lips": "a6980522bc7000507cd8c5297aefde8749aeaf01ffdd3da9dbc3ac4f74bba443",
           "score": "f96ee6a19ec3700e859961dad9298f95ec1a95de34955a215b0dd1a5f6b3182b"}
_OLD_NAMES = {17: {"playbackRate": "tearyStrength"}, 21: {"speed": "eyeFacialId"}, 22: {"speed": "eyeFacialId"}}
_SHAPE = {"fps": 60, "endFrame": 12, "tracks": [{"curves": [[{"frame": 0, "weight": 0.}, {"frame": 4, "weight": 1.},
                                                              {"frame": 12, "weight": 0.}]]}]}


def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _old_names(track):
    rows = []
    for row in track["events"]:
        if row["opcode"] in _OLD_NAMES and "values" in row:
            names = _OLD_NAMES[row["opcode"]]
            row = {**row, "values": {names.get(key, key): value for key, value in row["values"].items()}}
        rows.append(row)
    return {**track, "events": rows}


def _run(function):
    try:
        return function()
    except ValueError as error:
        return {"error": str(error)}


@unittest.skipUnless(_SONGS and _COMMON and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_COMMON_PAC and SIFAC_TOOLS_DIR.")
class OriginalFaceCarrierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native, *_ = sifac_stage_source.decoder_modules()
        raw, _ = sifac_stage_source._read_pac(_COMMON, None)
        common = sifac_stage_source._arc(sifac_stage_source._arc(raw, cls.native)["character_common.pac"], cls.native)
        cls.presets = face.read_presets(common["facial_preset_datas.bin"])
        cls.layers = face.read_facial_layers(common["facial_datas.bin"])
        cls.casts = _casts(_COMMON)
        cls.archive = zipfile.ZipFile(_SONGS)
        cls.addClassCleanup(cls.archive.close)
        cls.songs = sorted({match[1] for name in cls.archive.namelist()
                            for match in [re.match(r"live/(\d{4})/\1\.pac$", name)] if match})

    def _performers(self):
        for song in self.songs:
            if int(song) not in self.casts:
                continue
            files = _song_files(self.archive, song, self.native)
            for name in sorted(name for name in files if re.fullmatch(rf"scene_chara_{song}_\d\d\.btlb", name)):
                for chara in self.casts[int(song)][1]:
                    yield song, chara, face.read_performer_timeline(files[name], performer_id=chara)

    def test_default_reader_outputs_match_the_pinned_digests(self):
        morph = None
        if _BLINK:
            raw = _BLINK.read_bytes()
            self.assertEqual(raw[:8], b"BMAR104\0")
            morph, = sifac_stage_source._arc(raw[8:], self.native).values()
            morph = face.read_morph_animation(morph)
        totals = {}
        for song in self.songs:
            files = _song_files(self.archive, song, self.native)
            cast = self.casts.get(int(song), (None, []))[1]
            rows = {}
            for name, data in sorted(files.items()):
                for chara in cast:
                    if name.startswith("scene_chara_") and name.endswith(".btlb"):
                        track = _run(lambda: face.read_performer_timeline(data, performer_id=chara))
                        rows[f"face|{name}|{chara}"] = track if "error" in track else _old_names(track)
                        if "error" in track:
                            continue
                        for lead, duration in _CLOCKS:
                            clock = {"audio_lead": lead, "duration": duration}
                            rows[f"gaze|{name}|{chara}|{lead}"] = _run(lambda: eyes.gaze_cues(track, **clock))
                            if morph:
                                rows[f"blink|{name}|{chara}|{lead}"] = _run(
                                    lambda: eyes.blink_cues(track, self.presets, morph, **clock))
                    elif name.endswith(".scd"):
                        rows[f"score|{name}|{chara}"] = _run(lambda: face.read_score(data, performer_id=chara))
                    elif re.fullmatch(rf"score_{song}_lyrics_.+\.btlb", name):
                        for lead, duration in _CLOCKS:
                            rows[f"lips|{name}|{chara}|{lead}"] = _run(lambda: lips.lyrics(
                                data, performer_id=chara, audio_lead=lead, duration=duration))
            for key, value in rows.items():
                totals.setdefault(key.split("|", 1)[0], sha256()).update(
                    key.encode() + b"\0" + _canon(value).encode() + b"\n")
        self.assertEqual(len(self.songs), 130)
        expected = {kind: digest for kind, digest in _PINNED.items() if morph or kind != "blink"}
        self.assertEqual({kind: digest.hexdigest() for kind, digest in totals.items()}, expected)

    def test_facial_layer_records_name_the_blink_suppressing_layers(self):
        suppressing = {identity for identity, layer in self.layers.items() if layer["suppressMask"] & 2}
        self.assertEqual(suppressing, {1050, 1101, *range(1110, 1116), *range(1120, 1126)})
        self.assertTrue(self.layers[1050]["flags"] & 4)
        self.assertEqual(self.layers[face.TEARY_FACIAL_ID]["type"], 4)
        self.assertTrue({1100, 1304, 1305, 1102, 1103, 1104, 1105} <= set(self.layers))

    def test_gaze_speed_and_teary_fields_hold_only_the_eboot_codes(self):
        opcodes, codes = Counter(), Counter()
        for _, _, track in self._performers():
            for row in track["events"]:
                opcodes[row["opcode"]] += 1
                if row["opcode"] in (21, 22):
                    codes[row["opcode"], row["values"]["speed"]] += 1
                elif row["opcode"] == 17:
                    codes[17, row["values"]["playbackRate"]] += 1
        self.assertEqual(opcodes, {10: 32203, 17: 372, 20: 2210, 21: 12539, 22: 3666, 49: 708})
        self.assertEqual(codes, {(21, 100): 9005, (21, 101): 3118, (21, 99): 416, (22, 100): 3166, (22, 101): 379,
                                 (22, 99): 121, (17, 1.): 372})

    def test_look_targets_are_cast_track_ids(self):
        # op 21 lookType 1 targets a chara's facial track ID (0x9c634 -> 0x1eae0), not a formation slot: every
        # target is a cast member's track ID or 0, which falls back to the performer's own track (0x9c64a).
        targets = Counter()
        for song, chara, track in self._performers():
            tracks = {sifac_performer_lanes.performer_lanes(member)[0] for member in self.casts[int(song)][1]}
            for row in track["events"]:
                if row["opcode"] == 21 and row["values"]["lookType"] == 1:
                    target = row["values"]["lookTarget"]
                    targets["self" if target == track["id"] else "cast" if target in tracks else target] += 1
        self.assertEqual(targets, {"cast": 1171, "self": 174, 0: 16})

    def test_every_option_runs_on_every_performer_within_the_sifas_limits(self):
        gaze, timer, merge = Counter(), Counter(), Counter()
        for song, chara, track in self._performers():
            duration = max(row["sourceFrame"] + row["sourceDuration"] for row in track["events"]) / 60 + 1
            cast = self.casts[int(song)][1]
            # The caller's map: SIFAS MemberN taken as formation slot N (unverified).
            members = eyes.cast_look_targets(cast, {slot: slot for slot in range(1, len(cast) + 1)})
            with self.subTest(song=song, chara=chara):
                cues, coverage = eyes.gaze_cues(track, audio_lead=0, duration=duration, weights=True, speed=True,
                                                lower_diagonals=True, source_timing=True, member_targets=members)
                gaze.update(coverage)
                for start in {cue["start"] for cue in cues}:
                    self.assertLessEqual(len({cue["target"] for cue in cues if cue["start"] <= start < cue["stop"]}),
                                         2)
                self.assertTrue(all(0 <= cue["weightForDirection"] <= 1 and cue["start"] < cue["stop"]
                                    for cue in cues))
                # A member target is another performer of this song, never the performer itself.
                self.assertTrue(all(cue["target"] in range(1, len(cast) + 1) and cue["target"] != cast.index(chara) + 1
                                    for cue in cues if cue["target"] <= 12))
                # Every rising mix curve ends at full weight.
                self.assertTrue(all(cue["mixInCurve"][-1] == (1., 1.) for cue in cues if "mixInCurve" in cue))
                blinks, coverage = eyes.timer_blink_cues(
                    track, self.presets, self.layers, _SHAPE, audio_lead=0, duration=duration, dt_per_frame=1.,
                    enable_frame=0, seed=int(song) * 100 + chara)
                timer.update(coverage)
                timer["silentPerformers"] += not blinks
                # No timer blink plays across an op 20 start that turns the timer off.
                off = {frame for _, first, last in eyes._source_windows(
                    [row for row in track["events"] if row["opcode"] == 20], eyes.SOURCE_END_ADVANCE_FRAMES)
                    for frame in range(math.ceil(first), math.ceil(last))}
                starts = [frame / 60 for frame in off if frame - 1 not in off]
                self.assertFalse([cue for cue in blinks for start in starts if cue["start"] < start < cue["stop"]])
                for cue in eyes.sifas_threshold_blinks(blinks):
                    weights = [weight for _, weight in cue["curve"]]
                    self.assertTrue(all(weight == 0 or eyes.SIFAS_EYE_CLOSE_THRESHOLD <= weight <= 1
                                        for weight in weights))
                authored, _ = eyes.blink_cues(track, self.presets, _SHAPE, audio_lead=0, duration=duration)
                merged = eyes.merge_blink_cues(authored, blinks)
                self.assertTrue(all(a["stop"] <= b["start"] for a, b in zip(merged, merged[1:])))
                merge["authored"] += len(authored)
                merge["dropped"] += len(authored) - sum("facialId" not in cue for cue in merged)
        self.assertEqual({key: gaze[key] for key in ("sourceCommands", "boundCommands", "unsupportedCommands",
                                                     "lowerDiagonalCommands", "memberCommands", "weightCommands",
                                                     "crossfades", "hardCuts")},
                         {"sourceCommands": 12539, "boundCommands": 12342, "unsupportedCommands": 190,
                          "lowerDiagonalCommands": 151, "memberCommands": 1171, "weightCommands": 3666,
                          "crossfades": 840, "hardCuts": 12})
        # op 20 windows cover most of every song, so the timer rarely runs at one unit per 60 Hz frame, and 27
        # of its blinks are cut by an op 20 start.
        self.assertEqual({key: timer[key] for key in ("timerBlinks", "op20CutBlinks", "disabledWindows",
                                                      "silentPerformers")},
                         {"timerBlinks": 1299, "op20CutBlinks": 27, "disabledWindows": 2210, "silentPerformers": 615})
        # One authored blink starts on a held timer layer and is not restarted.
        self.assertEqual(merge, {"authored": 1716, "dropped": 1})

    def test_source_phoneme_lead_moves_every_cue_by_180_ms(self):
        moved = 0
        for song in self.songs:
            if int(song) not in self.casts:
                continue
            files = _song_files(self.archive, song, self.native)
            for name in (name for name in files if re.fullmatch(rf"score_{song}_lyrics_.+\.btlb", name)):
                for chara in self.casts[int(song)][1]:
                    clock = {"performer_id": chara, "audio_lead": 2400, "duration": 3600.}
                    base = lips.lyrics(files[name], **clock)
                    lead = lips.lyrics(files[name], **clock, phoneme_lead_ms=lips.SOURCE_PHONEME_LEAD_MS)
                    with self.subTest(song=song, chara=chara):
                        self.assertEqual(len(lead), len(base))
                        for before, after in zip(base, lead):
                            self.assertAlmostEqual(before["start"] - after["start"], .18)
                            self.assertAlmostEqual(before["duration"], after["duration"])
                            self.assertEqual({key: value for key, value in after.items()
                                              if key not in ("start", "duration")},
                                             {key: value for key, value in before.items()
                                              if key not in ("start", "duration")})
                    moved += len(lead)
        self.assertEqual(moved, 100966)

    @unittest.skipUnless(_STOCK, "Set SIFAC_TEST_STOCK_LIVE_TIMELINE.")
    def test_options_write_their_mix_curves_into_a_stock_timeline(self):
        import UnityPy

        files = _song_files(self.archive, "0540", self.native)
        track = face.read_performer_timeline(files["scene_chara_0540_00.btlb"], performer_id=9)
        clock = {"audio_lead": 2400, "duration": 110.7}
        gaze, coverage = eyes.gaze_cues(track, weights=True, speed=True, **clock)
        self.assertEqual((coverage["crossfades"], coverage["easedStarts"], coverage["easedReturns"]), (12, 6, 10))
        blinks, _ = eyes.blink_cues(track, self.presets, _SHAPE, **clock)
        self.assertEqual((len(gaze), len(blinks)), (27, 6))
        raw = _STOCK.read_bytes()
        patched = eyes.patch_timeline(raw, "live_timeline", blinks=blinks, gaze=gaze, member_slot=1,
                                      blink_mix="sifas_threshold")
        lanes = {row["kind"]: int(row["id"].rsplit(":", 1)[1])
                 for row in mv_studio_timeline.parse_timeline(patched, "live_timeline")["tracks"]
                 if row["kind"] in ("eyes", "gaze") and row.get("binding") == "/EntryPoint/Live/Members/Member1"}
        trees = {obj.path_id: obj for obj in UnityPy.load(patched).objects}
        gaze_clips, eye_clips = (trees[lanes[kind]].read_typetree()["m_Clips"] for kind in ("gaze", "eyes"))

        def same(curve, expected):
            stored = [(key["time"], key["value"]) for key in curve["m_Curve"]]
            self.assertEqual(len(stored), len(expected))
            self.assertLess(max(abs(a - b) for pair in zip(stored, expected) for a, b in zip(*pair)), 1e-6)

        for cue, clip in zip(gaze, gaze_clips):
            for field, mode, curve in (("mixInCurve", "m_BlendInCurveMode", "m_MixInCurve"),
                                       ("mixOutCurve", "m_BlendOutCurveMode", "m_MixOutCurve")):
                if field in cue:
                    self.assertEqual(clip[mode], 1)
                    same(clip[curve], cue[field])
        for cue, clip in zip(eyes.sifas_threshold_blinks(blinks), eye_clips):
            self.assertEqual(clip["m_BlendInCurveMode"], 1)
            same(clip["m_MixInCurve"], cue["curve"])


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


@unittest.skipUnless(_EBOOT, "Set SIFAC_TEST_EBOOT to the CUSA24620 eboot.bin.")
class EbootConstantTests(unittest.TestCase):
    """The option constants against the eboot bytes (VA = file offset - 0x59f0)."""

    @classmethod
    def setUpClass(cls):
        cls.image = _EBOOT.read_bytes()

    def _bytes(self, address, size):
        return self.image[address + 0x59f0:address + 0x59f0 + size]

    def _float(self, address):
        return unpack("<f", self._bytes(address, 4))[0]

    def _rip(self, address, size):
        """Target of the RIP-relative operand of the ``size``-byte instruction at ``address`` (disp32 last)."""
        return address + size + unpack("<i", self._bytes(address + size - 4, 4))[0]

    def test_blink_timer_interval_draw_and_rate(self):
        # The member set-up copies {elapsed, interval, max, min} from 0x5e4250 to +0x1e40 (0x2adeb, 0x2ae23).
        self.assertEqual(self._rip(0x2adeb, 8), 0x5e4250)
        self.assertEqual(unpack("<4f", self._bytes(0x5e4250, 16)),
                         (0., eyes.BLINK_TIMER_FIRST_INTERVAL, eyes.BLINK_TIMER_MAX_INTERVAL,
                          eyes.BLINK_TIMER_MIN_INTERVAL))
        # 0x2b760: v = min - ((max + min) * K + previous) + (max - min) * r, then max if max < v else
        # max(min, v), with K at 0x5e4350 and r = (16 high bits of the xorshift word) * 2^-16 (0x5e4354).
        self.assertEqual((self._rip(0x2b791, 8), self._rip(0x2b7fe, 8)), (0x5e4350, 0x5e4354))
        scale, factor = self._float(0x5e4354), self._float(0x5e4350)
        self.assertEqual((factor, scale), (-.5, 2 ** -16))
        high, low = eyes.BLINK_TIMER_MAX_INTERVAL, eyes.BLINK_TIMER_MIN_INTERVAL
        for previous in (60., 100., 180., 240., 300.):
            for word in (0, 0x4000, 0x8000, 0xc000, 0xffff):
                value = low - ((high + low) * factor + previous) + (high - low) * word * scale
                self.assertEqual(eyes.next_blink_interval(previous, word * scale),
                                 high if high < value else max(low, value))
        # xorshift128 shifts 11, 8 and 19 and the 16-bit draw (0x2b7d7, 0x2b7e2, 0x2b7f0, 0x2b7f7).
        self.assertEqual([self._bytes(address, 3) for address in (0x2b7d7, 0x2b7e2, 0x2b7f0, 0x2b7f7)],
                         [b"\xc1\xe2\x0b", b"\xc1\xee\x08", b"\xc1\xe9\x13", b"\xc1\xea\x10"])
        # The timer blink's rate: mov dword [rax + 0x68], 0x3f4ccccd (0x2bf0d).
        self.assertEqual(self._bytes(0x2bf0d, 7), b"\xc7\x40\x68" + pack("<f", eyes.BLINK_TIMER_RATE))

    def test_gaze_speed_factors(self):
        speeds = [_f32(face.gaze_speed(code)) for code in (100, 99, 101)]  # 0.34, 0.08, 1.0
        # op 21 (0x29cb0): flag 0x200 loads 0x5e4194, 0x100 loads 0x5e4198, otherwise 0x5e4190.
        self.assertEqual((self._bytes(0x29ce0, 6), self._bytes(0x29ce8, 6)),
                         (b"\xf7\xc2\x00\x02\x00\x00", b"\xf7\xc2\x00\x01\x00\x00"))
        self.assertEqual([self._rip(address, 8) for address in (0x29cd2, 0x29cfa, 0x29cf0)],
                         [0x5e4190, 0x5e4194, 0x5e4198])
        self.assertEqual([self._float(address) for address in (0x5e4190, 0x5e4194, 0x5e4198)], speeds)
        # op 22 (0x29d10): {0.34, 0.08} at 0x5e41ac indexed by (code == 1), 1.0 at 0x5e419c for code 2.
        self.assertEqual((self._rip(0x29d1f, 7), self._rip(0x29d31, 8)), (0x5e41ac, 0x5e419c))
        self.assertEqual([self._float(address) for address in (0x5e41ac, 0x5e41b0, 0x5e419c)], speeds)

    def test_180_ms_end_advance_and_phoneme_lead(self):
        # mov dword [rdi + 0x8c], 0xb4 (0x9b164); the lyrics player seeks to t + 0xb4 (0x9b35d, 0x9b3c2).
        lead = pack("<I", lips.SOURCE_PHONEME_LEAD_MS)
        self.assertEqual(self._bytes(0x9b164, 10), b"\xc7\x87\x8c\x00\x00\x00" + lead)
        self.assertEqual(self._bytes(0x9b35d, 7), b"\x41\x8d\xb6" + lead)
        self.assertEqual(self._bytes(0x9b3c2, 6), b"\x8d\xb3" + lead)
        # 0xc3a50 turns milliseconds into frames: ms / 1000 * 60.
        self.assertEqual((self._rip(0xc3a54, 8), self._rip(0xc3a5c, 8)), (0x5e9610, 0x5e9614))
        divisor, rate = self._float(0x5e9610), self._float(0x5e9614)
        self.assertEqual((divisor, rate), (1000., 60.))
        self.assertAlmostEqual(eyes.SOURCE_END_ADVANCE_FRAMES, lips.SOURCE_PHONEME_LEAD_MS / divisor * rate, places=12)


if __name__ == "__main__":
    unittest.main()
