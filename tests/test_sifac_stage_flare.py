"""SIFAC lens flare cues and colours from authored records and, when present, the original files."""

import os
from pathlib import Path
from struct import pack, pack_into, unpack
import unittest
import zipfile

from webtools.core import sifac_shader_table
from webtools.core.sifac_stage_flare import (flare_color, parse_environment_colors, parse_flare_events,
                                             parse_stage_environments, resolve_flare_colors)


def _chunk(data, tag, body, alignment=4):
    data.extend(pack("<4sII", tag, len(body), alignment << 16))
    data.extend(bytes(-len(data) % alignment))
    start = len(data)
    data.extend(body)
    data.extend(bytes(-len(data) % 4))
    return start


def _blbn(sections):
    """Lay the sections out in one DATA chunk and return the file and each section's offset."""
    data = bytearray()
    _chunk(data, b"BLBN", b"")
    directory = [_chunk(data, b"SYM\0", bytes(24)) for _ in sections]
    payload = _chunk(data, b"DATA", b"".join(sections.values()), alignment=8)
    offsets = {}
    for symbol, (name, body) in zip(directory, sections.items()):
        name_offset = _chunk(data, b"DATA", name.encode() + b"\0")
        pack_into("<QQII", data, symbol, payload, name_offset, 0, len(body))
        offsets[name] = payload
        payload += len(body)
    _chunk(data, b"\0" * 4, b"")
    return data, offsets


def _environments(rows):
    """rows: (environment id, [(key, rgba bytes)]); entry pointers are patched after layout."""
    entries = {f"s_camera_stage_flare_datas{index}": b"".join(pack("<i", key) + bytes(rgba) for key, rgba in colors)
               for index, (_, colors) in enumerate(rows)}
    table = b"".join(pack("<IIQ64x", environment, len(colors), 0) for environment, colors in rows)
    data, offsets = _blbn({**entries, "s_camera_stage_env_datas": table})
    for index, name in enumerate(entries):
        pack_into("<Q", data, offsets["s_camera_stage_env_datas"] + index * 80 + 8, offsets[name])
    return bytes(data)


def _stages(rows):
    data, _ = _blbn({"s_stage_datas": b"".join(pack("<II320x", *row) for row in rows)})
    return bytes(data)


def _payload(*words):
    return pack("<iifIfIffiff", *words)


def _timeline(tracks):
    """tracks: (kind, [(frame, opcode, payload)]); every event is referenced once by its track."""
    events, references, table = [], [], []
    position = 0
    for kind, commands in tracks:
        table.append(pack("<4I", kind, len(table) + 1, len(commands), len(references) * 8))
        for frame, opcode, payload in commands:
            events.append(pack("<IIHHI", frame, 1, opcode, len(payload), 0) + payload)
            references.append(pack("<II", 1, position))
            position += len(events[-1])
    header = pack("<4s5I", b"BTL\0", len(table), len(references), len(events), 0, 0)
    return header + b"".join(table) + b"".join(references) + b"".join(events)


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


A = _payload(1, 2, 0.15, 0, -1.1, 0, 1.0, 0.35, 0, 1.0, 0)
B = _payload(0, 2, 0.35, 0, 1.1, 0, 1.0, 0.35, 2, 1.0, 0)


class FlareEventTests(unittest.TestCase):
    def test_first_cue_of_a_key_creates_and_later_cues_only_enable(self):
        raw = _timeline([(0, [(30, 100, _payload(1, 7, 0.5, 9, 0.25, 11, 0.125, 2.0, -3, 4.0, 0.75)),
                              (10, 100, A), (12, 50, bytes(4))]),
                         (2, [(0, 100, B)]),
                         (0, [(10, 100, B)])])
        flares = parse_flare_events(raw)
        self.assertEqual([(f["sourceFrame"], f["track"], f["key"], f["action"]) for f in flares],
                         [(10, 0, 1, "create"), (10, 2, 0, "create"), (30, 0, 1, "enable")])
        self.assertEqual(flares[0]["fields"], {"p1": 2, "p2": _f32(0.15), "p3": 0, "p4": _f32(-1.1), "p5": 0,
                                               "p6": 1.0, "p7": _f32(0.35), "p8": 0, "p9": 1.0, "p10": 0.0})
        self.assertEqual(flares[1]["fields"]["p8"], 2)
        self.assertNotIn("fields", flares[2])
        self.assertEqual((flares[2]["event"], flares[2]["sourceDuration"]), (0, 1))

    def test_raw_words_keep_their_bits(self):
        flare, = parse_flare_events(_timeline([(0, [(0, 100, _payload(5, -1, 0, 0xFFFFFFFF, 0, 0x3F800000,
                                                                       0, 0, 0, 0, 0))])]))
        self.assertEqual((flare["fields"]["p3"], flare["fields"]["p5"], flare["fields"]["p1"]),
                         (0xFFFFFFFF, 0x3F800000, -1))

    def test_rejects_short_or_non_finite_cues(self):
        with self.assertRaisesRegex(ValueError, "lens flare cue"):
            parse_flare_events(_timeline([(0, [(0, 100, A[:40])])]))
        with self.assertRaisesRegex(ValueError, "lens flare cue"):
            parse_flare_events(_timeline([(0, [(0, 100, _payload(1, 0, float("nan"), 0, 0, 0, 0, 0, 0, 0, 0))])]))

    def test_timelines_without_flares(self):
        self.assertEqual(parse_flare_events(_timeline([(0, [(0, 50, bytes(4))])])), [])


class FlareColorTests(unittest.TestCase):
    ENV = _environments([(1, [(0, b"\x8f\x76\xfa\xff"), (1, b"\0\0\0\xff"), (3, b"\xff\xff\xff\xff")]),
                         (7, [(5, b"\x01\x02\x03\x04")]),
                         (1, [(0, b"\x09\x09\x09\x09")])])
    STAGES = _stages([(1, 1), (301, 7), (112, 112)])

    def test_reads_rows_through_their_pointers(self):
        rows = parse_environment_colors(self.ENV)
        self.assertEqual([row["envId"] for row in rows], [1, 7, 1])
        self.assertEqual(rows[0]["colors"][2], {"key": 3, "rgba": [255, 255, 255, 255]})
        self.assertEqual(rows[1]["colors"], [{"key": 5, "rgba": [1, 2, 3, 4]}])

    def test_game_fallbacks(self):
        rows = parse_environment_colors(self.ENV)
        self.assertEqual(flare_color(rows, 1, 1), {"rgba": [0, 0, 0, 255], "source": "key"})
        # The first row of an environment wins; a missing key takes the row's first entry, whatever its key.
        self.assertEqual(flare_color(rows, 1, 2), {"rgba": [143, 118, 250, 255], "source": "firstEntry"})
        self.assertEqual(flare_color(rows, 7, 0), {"rgba": [1, 2, 3, 4], "source": "firstEntry"})
        self.assertEqual(flare_color(rows, 112, 0), {"rgba": [255, 255, 255, 255], "source": "white"})

    def test_resolves_stage_to_environment_to_colour(self):
        self.assertEqual(parse_stage_environments(self.STAGES), {1: 1, 301: 7, 112: 112})
        out = resolve_flare_colors(301, [5, 0], stage_datas=self.STAGES, camera_env_datas=self.ENV)
        self.assertEqual((out["stageId"], out["envId"]), (301, 7))
        self.assertEqual([c["source"] for c in out["colors"]], ["key", "firstEntry"])
        out = resolve_flare_colors(112, [0], stage_datas=self.STAGES, camera_env_datas=self.ENV)
        self.assertEqual(out["colors"], [{"key": 0, "rgba": [255, 255, 255, 255], "source": "white"}])

    def test_rejects_unknown_stages_and_bad_tables(self):
        with self.assertRaisesRegex(ValueError, "not in the original stage data"):
            resolve_flare_colors(10, [0], stage_datas=self.STAGES, camera_env_datas=self.ENV)
        with self.assertRaisesRegex(ValueError, "numeric ids"):
            resolve_flare_colors("1", [0], stage_datas=self.STAGES, camera_env_datas=self.ENV)
        with self.assertRaisesRegex(ValueError, "stage data table"):
            parse_stage_environments(_stages([(1, 1), (1, 2)]))
        with self.assertRaisesRegex(ValueError, "colour table"):
            parse_environment_colors(self.STAGES)
        for layout, at, value in (("<Q", 8, len(self.ENV) + 64), ("<I", 4, 0), ("<I", 4, 255)):
            broken = bytearray(self.ENV)
            pack_into(layout, broken, broken.index(pack("<II", 7, 1)) + at, value)
            with self.assertRaisesRegex(ValueError, "colour table"):
                parse_environment_colors(bytes(broken))


def _nested(data, name):
    def walk(entries):
        for entry in entries:
            if entry["name"] == name:
                return data[entry["offset"]:entry["offset"] + entry["size"]]
            found = walk(entry.get("children", []))
            if found is not None:
                return found
    return walk(sifac_shader_table._arc_tree(data))


def _file(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_file() else None


_CAMERA = _file("SIFAC_TEST_CAMERA_LIVE_COMMON_PAC")
_COMMON = _file("SIFAC_TEST_COMMON_UNPACKED_PAC")
_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")


@unittest.skipUnless(_CAMERA and _COMMON, "Set SIFAC_TEST_CAMERA_LIVE_COMMON_PAC and SIFAC_TEST_COMMON_UNPACKED_PAC.")
class OriginalFlareColorTests(unittest.TestCase):
    """camera_env_datas.bin: 31 environments; stage_datas.bin: 42 stages."""

    @classmethod
    def setUpClass(cls):
        cls.env = _nested(_CAMERA.read_bytes(), "camera_env_datas.bin")
        cls.stages = _nested(_COMMON.read_bytes(), "stage_datas.bin")

    def test_environment_one(self):
        rows = parse_environment_colors(self.env)
        self.assertEqual(len(rows), 31)
        self.assertNotIn(112, [row["envId"] for row in rows])
        out = resolve_flare_colors(1, [0, 1, 2, 3], stage_datas=self.stages, camera_env_datas=self.env)
        self.assertEqual(out["envId"], 1)
        self.assertEqual([bytes(c["rgba"]).hex() for c in out["colors"]],
                         ["8f76faff", "000000ff", "8f76faff", "ffffffff"])
        self.assertEqual({c["source"] for c in out["colors"]}, {"key"})

    def test_stage_environments(self):
        stages = parse_stage_environments(self.stages)
        self.assertEqual(len(stages), 42)
        self.assertEqual({stage: stages[stage] for stage in (301, 312)}, {301: 101, 312: 112})
        self.assertTrue(all(stages[stage] == stage for stage in stages if stage < 300))
        out = resolve_flare_colors(312, [0], stage_datas=self.stages, camera_env_datas=self.env)
        self.assertEqual(out["colors"][0]["source"], "white")


@unittest.skipUnless(_SONGS, "Set SIFAC_TEST_SONG_ARCHIVE to the song pack zip.")
class OriginalFlareEventTests(unittest.TestCase):
    def test_song_0540(self):
        with zipfile.ZipFile(_SONGS) as archive:
            pac = archive.read("live/0540/0540.pac")
        flares = parse_flare_events(_nested(pac, "scene_0540_000_default.btlb"))
        self.assertEqual([(f["key"], f["action"], f["sourceFrame"]) for f in flares],
                         [(1, "create", 0), (0, "create", 0)])
        self.assertEqual([_payload(f["key"], *f["fields"].values()) for f in flares], [A, B])
