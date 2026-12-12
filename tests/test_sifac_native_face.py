"""Synthetic fixtures for facial presets, exact clocks and eye commands."""

from struct import pack, pack_into
import unittest

from webtools.core import sifac_native_face as face


def _blbn(symbol, record, trailing=b""):
    data = bytearray(pack("<4sII", b"BLBN", 0, 4 << 16))
    data.extend(pack("<4sII", b"SYM\0", 24, 4 << 16) + bytes(24))
    data.extend(pack("<4sII", b"DATA", len(record) + len(trailing), 8 << 16) + bytes(4))
    start = len(data)
    data.extend(record + trailing)
    data.extend(bytes(-len(data) % 4))
    name = symbol.encode("ascii") + b"\0"
    data.extend(pack("<4sII", b"DATA", len(name), 4 << 16))
    pack_into("<QQII", data, 24, start, len(data), 0, len(record))
    data.extend(name)
    return bytes(data) + bytes(-len(data) % 4)


def _preset(preset_id, count, facial_id, weight):
    return pack("<IIIf", preset_id, count, facial_id, weight) + bytes(56)


def _score():
    body = b"".join(pack("<HH7I", *event) for event in (
        (1, 2, 0, 400000, 0, 0, 0, 0, 0),
        (2, 4, 15, 29, 120, 81, 2, 7, 8),
        (2, 0, 35, 11, 124, 40, 3, 0, 0),
    ))
    return pack("<4s7I", b"Scor", 64 + len(body), 3, 400000, 480, 0, 400, 2) + bytes(32) + body


def _timeline(commands, *, track_kind=1):
    header = pack("<4s5I", b"BTL\0", 1, len(commands), len(commands), 0, 0)
    refs, events = bytearray(), bytearray()
    for frame, duration, opcode, payload in commands:
        refs.extend(pack("<II", 1, len(events)))
        events.extend(pack("<IIHHI", frame, duration, opcode, len(payload), 9) + payload)
    return header + pack("<4I", track_kind, 1, len(commands), 0) + refs + events


def _lane_timeline(kind, opcode, payload):
    """One track per lane ID 0 to 12; each track's only event starts at frame 100 * track ID."""
    header = pack("<4s5I", b"BTL\0", 13, 13, 13, 0, 0)
    tracks = b"".join(pack("<4I", kind, track, 1, 8 * track) for track in range(13))
    refs = b"".join(pack("<II", 1, track * (16 + len(payload))) for track in range(13))
    events = b"".join(pack("<IIHHI", 100 * track, 1, opcode, len(payload), 0) + payload for track in range(13))
    return header + tracks + refs + events


# Facial track ID of every chara with a timeline lane (eboot 0x5e80d0); the lane is the track ID + 1.
_FACE_TRACKS = {**{chara: chara for chara in range(1, 10)}, **{chara: chara - 10 for chara in range(11, 20)},
                21: 10, 22: 11}

# Score rows each chara receives: the game reads an SCD target t of 1 to 10 as lane t and 11 to 20 as lane
# t - 10 (eboot 0x9a520), so lanes 2 to 10 take two targets and lanes 11 and 12 (charas 21 and 22) take none.
_SCORE_TARGETS = {**{chara: (chara + 1, chara + 11) for chara in range(1, 10)},
                  **{chara: (chara - 9, chara + 1) for chara in range(11, 20)}, 21: (), 22: ()}


def _morph(*, count=3, kind=12):
    data = bytearray()

    def chunk(tag, body):
        data.extend(pack("<4sII", tag, len(body), 4 << 16))
        start = len(data)
        data.extend(body)
        data.extend(bytes(-len(data) % 4))
        return start

    chunk(b"ANHD", pack("<4s2f", b"0104", 60, 4))
    chunk(b"ANSK", bytes(16))
    header = chunk(b"ANMS", bytes(16))
    tracks = chunk(b"DATA", bytes(24))
    name = chunk(b"DATA", b"AuthoredHead\0")
    channels = chunk(b"DATA", bytes(24))
    frames = chunk(b"DATA", pack("<9f", 0, 1, 2, 2, 3, 4, 4, 5, 6))
    values = chunk(b"DATA", pack("<3f", 0, 1, 0))
    chunk(bytes(4), b"")
    pack_into("<QH", data, header, tracks, 1)
    pack_into("<QQIHH", data, tracks, name, channels, 1293, 1, 17)
    pack_into("<QQII", data, channels, frames, values, count, kind)
    return bytes(data)


class SifacNativeFaceTests(unittest.TestCase):
    def test_preset_and_eye_bone_calibration(self):
        declarations = _preset(29, 1, 101, .75) + _preset(0, 0, 0, 0)
        self.assertEqual(face.read_presets(_blbn("s_facial_preset_datas", declarations)),
                         {29: [{"facialId": 101, "weight": .75}], 0: []})
        eyes = _blbn("s_eye_control_data", pack("<QQ4f", 96, 105, .25, -.5, .75, .125),
                     b"testLeft\0testRight\0")
        self.assertEqual(face.read_eye_calibration(eyes), {
            "leftEyeBone": "testLeft", "rightEyeBone": "testRight", "maximumUpRadians": .25,
            "maximumDownRadians": -.5, "maximumYawRadians": .75, "rotationScale": .125,
        })

    def test_reads_score_ticks_and_filters_exact_target(self):
        result = face.read_score(_score(), performer_id=1)
        self.assertEqual(result, {"channel": 2, "tempoMicroseconds": 400000, "pulsesPerQuarterNote": 480,
                                  "events": [{"index": 1, "eventId": 2, "flags": 4, "tick": 15, "presetId": 29,
                                              "velocity": 120, "durationTicks": 81, "target": 2,
                                              "argument1": 7, "argument2": 8}]})
        self.assertEqual(face.read_score(_score(), performer_id=3)["events"], [])

    def test_reads_eye_and_face_commands_and_retains_raw_frames(self):
        cmd = [(30, 14, 10, pack("<IBBBBf", 29, 101, 2, 4, 99, .5)),
               (31, 7, 21, pack("<BBBBI", 2, 101, 3, 19, 7)),
               (38, 1, 22, pack("<2I", 40, 100)),
               (39, 0, 49, pack("<14f12s", *range(14), b"abcd")),
               (40, 20, 17, pack("<f", .25)), (70, 0, 77, b"opaque")]
        track = face.read_performer_timeline(_timeline(cmd), performer_id=1)
        self.assertEqual((track["kind"], track["id"]), (1, 1))
        preset, gaze, control, config, tears, unknown = track["events"]
        self.assertEqual((preset["sourceFrame"], preset["sourceDuration"], preset["flags"]), (30, 14, 9))
        self.assertEqual(preset["values"], {"presetId": 29, "controlId": 101, "transitionIn": 2,
                                            "transitionOut": 4, "reserved": 99, "playbackRate": .5})
        # op 21 byte 1 and op 22's second word are gaze speed codes; op 17 carries the 1400 layer's rate.
        self.assertEqual(gaze["values"], {"lookType": 2, "speed": 101, "lookParamX": 3,
                                          "lookParamY": 19, "lookTarget": 7})
        self.assertEqual(control["values"], {"eyeControlValue": 40, "speed": 100,
                                             "eyeControlNormalizedValue": .4})
        self.assertEqual(config["values"]["eyeConfigValues"], list(range(14)))
        self.assertEqual(bytes.fromhex(config["values"]["eyeConfigTail"]).rstrip(b"\0"), b"abcd")
        self.assertEqual(tears["values"], {"playbackRate": .25})
        for values in (gaze["values"], control["values"], tears["values"]):
            self.assertFalse({"eyeFacialId", "tearyStrength"} & values.keys())
        self.assertEqual(unknown, {"index": 5, "sourceFrame": 70, "sourceDuration": 0,
                                   "opcode": 77, "flags": 9, "payload": b"opaque".hex()})

    def test_gaze_speed_codes_follow_the_eboot_table(self):
        # 0x29c80 / 0x29d10: 101 -> 1.0 (0x5e4198), 99 -> 0.08 (0x5e4194), anything else 0.34 (0x5e4190).
        self.assertEqual([face.gaze_speed(code) for code in (101, 99, 100, 0, 255)], [1., .08, .34, .34, .34])
        self.assertEqual(face.gaze_speed(0x165), 1.)  # op 22 reads only the low byte (0x9c263)
        self.assertEqual(face.TEARY_FACIAL_ID, 1400)

    def test_facial_layer_records(self):
        records = pack("<8I", 1100, 1, 0, 2, 1110, 3, 2, 2)
        self.assertEqual(face.read_facial_layers(_blbn("s_facial_anim_datas", records)), {
            1100: {"type": 1, "suppressMask": 0, "flags": 2}, 1110: {"type": 3, "suppressMask": 2, "flags": 2}})
        for records in (bytes(15), pack("<8I", 1100, 1, 0, 2, 1100, 1, 0, 2)):
            with self.subTest(records=records), self.assertRaisesRegex(ValueError, "facial layer"):
                face.read_facial_layers(_blbn("s_facial_anim_datas", records))

    def test_selects_each_charas_own_lane_in_every_group(self):
        timeline = _lane_timeline(1, 17, pack("<f", .5))
        rows = [(1, 0, 0, 0, 0, 0, 0, 0, 0)] + [(2, 0, 10 * target, 29, 0, 1, target, 0, 0) for target in range(24)]
        body = b"".join(pack("<HH7I", *row) for row in rows)
        score = pack("<4s7I", b"Scor", 64 + len(body), len(rows), 400000, 480, 0, 400, 4) + bytes(32) + body
        for chara, track_id in _FACE_TRACKS.items():
            with self.subTest(chara=chara):
                track = face.read_performer_timeline(timeline, performer_id=chara)
                self.assertEqual((track["id"], [row["sourceFrame"] for row in track["events"]]),
                                 (track_id, [100 * track_id]))
                self.assertEqual([(row["target"], row["tick"]) for row in
                                  face.read_score(score, performer_id=chara)["events"]],
                                 [(target, 10 * target) for target in _SCORE_TARGETS[chara]])
        for chara in (0, 10, 20, 23, 100, True):
            with self.subTest(chara=chara), self.assertRaisesRegex(ValueError, "own timeline lane"):
                face.read_performer_timeline(timeline, performer_id=chara)
            with self.subTest(chara=chara), self.assertRaisesRegex(ValueError, "own timeline lane"):
                face.read_score(score, performer_id=chara)

    def test_reads_keyed_morphs_after_a_skeletal_animation_chunk(self):
        result = face.read_morph_animation(_morph())
        self.assertEqual((result["version"], result["fps"], result["endFrame"]), ("0104", 60, 4))
        track, = result["tracks"]
        self.assertEqual((track["target"], track["targetHash"], track["facialIndex"]), ("AuthoredHead", 1293, 17))
        self.assertEqual(track["curves"], [[{"frame": 0, "frameMetadata": [1, 2], "weight": 0},
                                            {"frame": 2, "frameMetadata": [3, 4], "weight": 1},
                                            {"frame": 4, "frameMetadata": [5, 6], "weight": 0}]])
        with self.assertRaisesRegex(ValueError, "morph channel"):
            face.read_morph_animation(_morph(kind=0))
        with self.assertRaisesRegex(ValueError, "data pointer"):
            face.read_morph_animation(_morph(count=4))

    def test_rejects_invalid_tables_and_known_command_layouts(self):
        for records in (_preset(29, 9, 100, .5), _preset(29, 1, 100, float("nan")),
                        _preset(29, 0, 0, 0) * 2, bytes(71)):
            with self.subTest(records=records), self.assertRaisesRegex(ValueError, "preset"):
                face.read_presets(_blbn("s_facial_preset_datas", records))
        with self.assertRaisesRegex(ValueError, "eye bone"):
            face.read_eye_calibration(_blbn("s_eye_control_data", pack("<QQ4f", 0, 0, 0, 0, 0, 0)))
        with self.assertRaisesRegex(ValueError, "score header"):
            face.read_score(_score()[:-1], performer_id=1)
        with self.assertRaisesRegex(ValueError, "selected performer"):
            face.read_performer_timeline(_timeline([], track_kind=2), performer_id=1)
        with self.assertRaisesRegex(ValueError, "command 21"):
            face.read_performer_timeline(_timeline([(30, 14, 21, bytes(7))]), performer_id=1)


if __name__ == "__main__":
    unittest.main()
