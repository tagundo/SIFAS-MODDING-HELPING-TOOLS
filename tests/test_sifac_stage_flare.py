"""SIFAC flare cues and colours from authored records and, when present, the original files."""

from collections import Counter, defaultdict
import os
from pathlib import Path
import re
from struct import pack, pack_into, unpack, unpack_from
import unittest
import zipfile

from webtools.core import sifac_ps4_easing as easing
from webtools.core import sifac_shader_table
from webtools.core import sifac_stage_dof_schedule as dof
from webtools.core.sifac_stage_flare import (BLEND_NAMES, BLEND_PRESETS, FLARE_FIELDS, SHIPPED_FLARE_PARAMETERS,
                                             flare_color, listener_events, pack_flare_payload,
                                             parse_environment_colors, parse_flare_events, parse_stage_environments,
                                             resolve_flare_colors, unpack_flare_payload)

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu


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
    """key, textureNo, intensity, posX, posY, rotZ, sizeW, sizeH, blend, scale, fadeIn"""
    return pack("<iiffffffiff", *words)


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


def _timeline_refs(events, tracks):
    """events: (frame, opcode, payload) in table order; tracks: (kind, [event index in reference order])."""
    blobs, offsets, position = [], [], 0
    for frame, opcode, payload in events:
        blobs.append(pack("<IIHHI", frame, 1, opcode, len(payload), 0) + payload)
        offsets.append(position)
        position += len(blobs[-1])
    table, references = [], []
    for kind, order in tracks:
        table.append(pack("<4I", kind, len(table) + 1, len(order), len(references) * 8))
        references += [pack("<II", 1, offsets[index]) for index in order]
    header = pack("<4s5I", b"BTL\0", len(table), len(references), len(events), 0, 0)
    return header + b"".join(table) + b"".join(references) + b"".join(blobs)


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


A = _payload(1, 2, 0.15, 0, -1.1, 0, 1.0, 0.35, 0, 1.0, 0)
B = _payload(0, 2, 0.35, 0, 1.1, 0, 1.0, 0.35, 2, 1.0, 0)
B_MOD = _payload(0, 2, 0.99, 0, 1.1, 0, 1.0, 0.35, 2, 1.0, 0)
A_MOD = _payload(1, 3, 0.5, 0, -1.1, 0, 1.0, 0.35, 0, 1.0, 0)
C = _payload(7, 1, 0.25, 0.5, 0.5, 45.0, 1.0, 1.0, 1, 2.0, 0)
# Cues whose creating cue depends on the order of one frame's cues (frame, opcode, payload in table order;
# then each kind-0 track's references). The expected creators are what the eboot's player hands out first.
ORDER_CASES = {
    "references": ([(0, 100, B), (0, 100, B_MOD)], [(0, [1, 0])], {0: B_MOD}),
    "tracks": ([(0, 100, B_MOD), (0, 100, B)], [(0, [1]), (0, [0])], {0: B}),
    "frames": ([(3, 100, B_MOD), (1, 100, B), (1, 100, A), (1, 100, A_MOD), (0, 100, C), (2, 100, C)],
               [(0, [0]), (0, [2, 1]), (0, [4, 3, 5])], {7: C, 1: A, 0: B}),
}
# The two op 100 payloads of every original song (research r12 census), as stored.
SHIPPED_HEX = {1: "01000000020000009a99193e00000000cdcc8cbf000000000000803f3333b33e000000000000803f00000000",
               0: "00000000020000003333b33e00000000cdcc8c3f000000000000803f3333b33e020000000000803f00000000"}


class FlareEventTests(unittest.TestCase):
    def test_first_cue_of_a_key_creates_and_later_cues_only_enable(self):
        raw = _timeline([(0, [(30, 100, _payload(1, 7, 0.5, 9, 0.25, 11, 0.125, 2.0, -3, 4.0, 0.75)),
                              (10, 100, A), (12, 50, bytes(4))]),
                         (2, [(0, 100, B)]),
                         (0, [(10, 100, B)])])
        flares = parse_flare_events(raw)
        self.assertEqual([(f["sourceFrame"], f["track"], f["key"], f["action"]) for f in flares],
                         [(10, 0, 1, "create"), (10, 2, 0, "create"), (30, 0, 1, "enable")])
        self.assertEqual(flares[0]["fields"], {"textureNo": 2, "intensity": _f32(0.15), "posX": 0.0,
                                               "posY": _f32(-1.1), "rotZ": 0.0, "sizeW": 1.0, "sizeH": _f32(0.35),
                                               "blend": 0, "scale": 1.0, "fadeIn": 0.0})
        self.assertEqual(flares[1]["fields"]["blend"], 2)
        self.assertNotIn("fields", flares[2])
        self.assertEqual((flares[2]["event"], flares[2]["sourceDuration"]), (0, 1))

    def test_pos_x_and_rot_z_are_floats(self):
        # The debug menu prints posX with %5.2f and rotZ with %5.1f, and the constructor multiplies rotZ by
        # 0.0174533 (0x83a54): both are float32, not raw words.
        flare, = parse_flare_events(_timeline([(0, [(0, 100, _payload(5, -1, 0.5, 0.25, -0.5, 90.0,
                                                                       2.0, 0.5, 3, 1.5, 0.75))])]))
        self.assertEqual(flare["fields"], {"textureNo": -1, "intensity": 0.5, "posX": 0.25, "posY": -0.5,
                                           "rotZ": 90.0, "sizeW": 2.0, "sizeH": 0.5, "blend": 3, "scale": 1.5,
                                           "fadeIn": 0.75})
        self.assertEqual(pack_flare_payload(5, flare["fields"]), _payload(5, -1, 0.5, 0.25, -0.5, 90.0,
                                                                         2.0, 0.5, 3, 1.5, 0.75))
        self.assertEqual(unpack_flare_payload(B), (0, SHIPPED_FLARE_PARAMETERS[0]))

    def test_rejects_short_or_non_finite_cues(self):
        with self.assertRaisesRegex(ValueError, "flare cue"):
            parse_flare_events(_timeline([(0, [(0, 100, A[:40])])]))
        for at in (2, 3, 5, 10):
            words = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
            words[at] = float("nan")
            with self.assertRaisesRegex(ValueError, "flare cue"):
                parse_flare_events(_timeline([(0, [(0, 100, _payload(*words))])]))

    def test_shipped_parameter_sets(self):
        self.assertEqual(FLARE_FIELDS, ("textureNo", "intensity", "posX", "posY", "rotZ", "sizeW", "sizeH",
                                        "blend", "scale", "fadeIn"))
        self.assertEqual({key: pack_flare_payload(key, fields).hex()
                          for key, fields in SHIPPED_FLARE_PARAMETERS.items()}, SHIPPED_HEX)
        self.assertEqual((A.hex(), B.hex()), (SHIPPED_HEX[1], SHIPPED_HEX[0]))
        # key 0 adds (blend 2) a band above the screen centre, key 1 alpha-blends (blend 0) one below it.
        self.assertEqual([(BLEND_NAMES[f["blend"]], BLEND_PRESETS[f["blend"]], f["posY"] > 0)
                          for f in (SHIPPED_FLARE_PARAMETERS[0], SHIPPED_FLARE_PARAMETERS[1])],
                         [("add", 2, True), ("normal", 0, False)])

    def test_timelines_without_flares(self):
        self.assertEqual(parse_flare_events(_timeline([(0, [(0, 50, bytes(4))])])), [])

    def test_one_frame_s_cues_go_by_track_then_reference_order(self):
        # Not by event table order: the creating cue of a key is the one the player hands out first.
        for name, (events, tracks, creators) in ORDER_CASES.items():
            with self.subTest(name):
                raw = _timeline_refs(events, tracks)
                created = {f["key"]: _payload(f["key"], *f["fields"].values())
                           for f in parse_flare_events(raw) if f["action"] == "create"}
                self.assertEqual(created, creators)
                self.assertEqual([(f["track"], f["event"]) for f in parse_flare_events(raw)],
                                 [(e["track"], e["index"]) for e in listener_events(raw, (100,))])
        order = listener_events(_timeline_refs(*ORDER_CASES["frames"][:2]), (100,))
        self.assertEqual([(e["sourceFrame"], e["track"], e["index"]) for e in order],
                         [(0, 2, 4), (1, 1, 2), (1, 1, 1), (1, 2, 3), (2, 2, 5), (3, 0, 0)])

    def test_shipped_sets_are_read_only_and_packing_raises_value_error(self):
        with self.assertRaises(TypeError):
            SHIPPED_FLARE_PARAMETERS[2] = {}
        with self.assertRaises(TypeError):
            SHIPPED_FLARE_PARAMETERS[0]["intensity"] = 1.0
        good = dict(SHIPPED_FLARE_PARAMETERS[0])
        self.assertEqual(pack_flare_payload(0, good), B)
        bad = [(0, {}), (0, dict(good, extra=1)), (0, dict(good, intensity=1e40)), (0, dict(good, blend=2 ** 31)),
               (0, dict(good, textureNo=1.5)), (0, dict(good, posX="0")), (2 ** 31, good), ("0", good), (0, None)]
        for key, fields in bad:
            with self.subTest(key=key, fields=fields), self.assertRaisesRegex(ValueError, "SIFAC flare field"):
                pack_flare_payload(key, fields)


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


_EBOOT = _file("SIFAC_TEST_EBOOT")


def _rip_target(eboot, address, length):
    """The address a RIP-relative instruction of ``length`` bytes at ``address`` names (disp32 last)."""
    return address + length + unpack_from("<i", eboot, emu.IMAGE_OFFSET + address + length - 4)[0]


def _file_offset(eboot, address):
    """The file offset of a run-time address: the ELF program headers inside the SELF, then its segment table."""
    segments = unpack_from("<H", eboot, 0x18)[0]
    elf = 0x20 + 0x20 * segments
    phoff, = unpack_from("<Q", eboot, elf + 0x20)
    size, count = unpack_from("<HH", eboot, elf + 0x36)
    for index in range(count):
        kind, _, _, start, _, length, _, _ = unpack_from("<IIQQQQQQ", eboot, elf + phoff + index * size)
        if kind in (1, 0x61000010) and start <= address < start + length:
            for segment in range(segments):
                flags, offset, _, _ = unpack_from("<4Q", eboot, 0x20 + 0x20 * segment)
                if flags & 0x800 and flags >> 20 == index:
                    return offset + address - start
    raise LookupError(f"{address:#x} is not in the eboot file")


def _c_string(eboot, address):
    start = _file_offset(eboot, address)
    return eboot[start:eboot.index(b"\0", start)].decode()


@unittest.skipUnless(_EBOOT, "Set SIFAC_TEST_EBOOT to the CUSA24620 eboot.bin.")
class EbootFlareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eboot = _EBOOT.read_bytes()

    def _code(self, address, hex_bytes):
        start = emu.IMAGE_OFFSET + address
        self.assertEqual(self.eboot[start:start + len(hex_bytes) // 2].hex(), hex_bytes, hex(address))

    def test_blend_presets(self):
        # draw: lea rcx, [0x5e6d84] (0x84001); movsxd rax, [rdi + 0xe8] (blend); mov al, [rax + rcx]
        self.assertEqual(_rip_target(self.eboot, 0x84001, 7), 0x5E6D84)
        self._code(0x8402D, "486387e8000000" "8a0408")
        start = _file_offset(self.eboot, 0x5E6D84)
        self.assertEqual(tuple(self.eboot[start:start + 4]), BLEND_PRESETS)

    def test_blend_names(self):
        # debug menu: movsxd rax, [rbx + 0xe8] (0x845d2); lea rcx, [table] (0x845d9); mov r8, [rcx + rax * 8].
        # The table is relocated data at run time 0xc02770 (file VA 0xa22320); it points at 0x5e6e62.. .
        self._code(0x845D2, "486383e8000000")
        table = _rip_target(self.eboot, 0x845D9, 7)
        self._code(0x845ED, "4c8b04c1")
        self.assertEqual((table, _file_offset(self.eboot, table) - emu.IMAGE_OFFSET), (0xC02770, 0xA22320))
        pointers = unpack_from("<4Q", self.eboot, _file_offset(self.eboot, table))
        self.assertEqual(pointers, (0x5E6E62, 0x5E6E69, 0x5E6E6D, 0x5E6E71))
        self.assertEqual(tuple(_c_string(self.eboot, pointer) for pointer in pointers), BLEND_NAMES)

    def test_colour_bytes_go_through_a_table_of_i_over_255(self):
        """Read, not run: the draw's float table at 0xe8bcb4 (bss) and the static initializer that fills it."""
        self.assertEqual(_rip_target(self.eboot, 0x83FB2, 7), 0xE8BCB4)        # draw: lea rcx, [table]
        self._code(0x83FF3, "c5fa590499")                                       # vmulss xmm0, [rcx + rbx * 4]
        self.assertEqual(_rip_target(self.eboot, 0x42A998, 7), 0xE8BCB4)       # 0x42a970: lea rcx, [table]
        constant = {address: _file_offset(self.eboot, _rip_target(self.eboot, address, 8))
                    for address in (0x42A970, 0x42A988, 0x42A990)}
        self.assertEqual(unpack_from("<8i", self.eboot, constant[0x42A970]), tuple(range(8)))    # ymm0: i
        self.assertEqual(unpack_from("<4i", self.eboot, constant[0x42A990]), (8,) * 4)          # step
        self.assertEqual(unpack_from("<8f", self.eboot, constant[0x42A988]), (255.0,) * 8)      # ymm3
        self._code(0x42AA5A, "c5d45eeb")                                        # vdivps ymm5, ymm5, ymm3
        self._code(0x42AA67, "483d00040000")                                    # 0x400 bytes: i = 0..255


class _CueMachine(emu.DofMachine if emu.available() else object):
    """The eboot's timeline player (0x4ac660 load, 0x4acb00 seek, 0x4acbd0 advance), loaded with every track as
    the DoF tests do, recording each op 100 payload it hands to the listener."""

    def _listen(self, machine):
        message = machine.arg(1)
        if unpack("<I", machine.read(message + 0x10, 4))[0] == 100:
            header = machine.u64(machine.u64(message + 8))         # message +8: entry; entry +0: the event
            size = unpack("<H", machine.read(header + 0xA, 2))[0]
            self.cues.append(bytes(machine.read(header + 0x10, size)))
            return None
        return super()._listen(machine)


@unittest.skipUnless(_EBOOT and emu.available(), "Set SIFAC_TEST_EBOOT and install unicorn and capstone.")
class EbootCueOrderTests(unittest.TestCase):
    def test_the_player_hands_out_the_cues_in_listener_events_order(self):
        machine = _CueMachine(_EBOOT.read_bytes(), sincosf=easing.msun_sincosf, libc_5ddd90=lambda x: 2.0 ** x)
        for name, (events, tracks, creators) in ORDER_CASES.items():
            with self.subTest(name):
                raw = _timeline_refs(events, tracks)
                machine.cues = []
                machine.put_state(dof.DofSimulator([1.0, 3.0, 0.5, 10.0, 40.0, 0.25]))
                machine.load_timeline(raw)
                machine.seek(0, 0.0)                                # the stage init's seeks (0xbf605)
                machine.seek(1, 0.0)
                for frame in range(1, 6):                           # then one frame at a time
                    machine.advance(float(frame))
                self.assertEqual(machine.cues, [bytes.fromhex(e["payload"]) for e in listener_events(raw, (100,))])
                first = {}
                for cue in machine.cues:
                    first.setdefault(unpack_from("<i", cue)[0], cue)
                self.assertEqual(first, creators)


@unittest.skipUnless(_SONGS, "Set SIFAC_TEST_SONG_ARCHIVE to the song pack zip.")
class OriginalFlareEventTests(unittest.TestCase):
    def test_song_0540(self):
        with zipfile.ZipFile(_SONGS) as archive:
            pac = archive.read("live/0540/0540.pac")
        flares = parse_flare_events(_nested(pac, "scene_0540_000_default.btlb"))
        self.assertEqual([(f["key"], f["action"], f["sourceFrame"]) for f in flares],
                         [(1, "create", 0), (0, "create", 0)])
        self.assertEqual([_payload(f["key"], *f["fields"].values()) for f in flares], [A, B])

    def test_every_song_uses_the_two_shipped_sets(self):
        """r12 census: op 100 254 times in 127 of the 130 song pacs, all creating at frame 0, in two sets.

        Every track lists its references (start and end entries) in time order, so listener_events is the
        player's order for them."""
        sets, songs = defaultdict(set), set()
        cues, tracks, unordered = Counter(), 0, 0
        with zipfile.ZipFile(_SONGS) as archive:
            members = sorted(name for name in archive.namelist() if re.fullmatch(r"live/(\d{4})/\1\.pac", name))
            for member in members:
                song = member.split("/")[1]
                songs.add(song)
                data = archive.read(member)
                for name, raw in _btlb_files(data, sifac_shader_table._arc_tree(data)):
                    for flare in parse_flare_events(raw):
                        cues[(flare["action"], flare["sourceFrame"])] += 1
                        sets[(flare["key"], tuple(flare["fields"].items()))].add(song)
                    for track in dof.read_timeline_player(raw).tracks:
                        tracks += 1
                        unordered += any(a.time > b.time for a, b in zip(track.entries, track.entries[1:]))
        self.assertEqual((tracks, unordered), (3688, 0))
        self.assertEqual(len(songs), 130)
        self.assertEqual(cues, {("create", 0): 254})
        self.assertEqual({key: dict(fields) for key, fields in sets}, SHIPPED_FLARE_PARAMETERS)
        self.assertEqual([len(found) for found in sets.values()], [127, 127])
        self.assertEqual(songs - set().union(*sets.values()), {"1130", "1140", "9999"})


def _btlb_files(data, entries, prefix=""):
    for entry in entries:
        name = prefix + entry["name"]
        if entry["name"].endswith(".btlb"):
            yield name, data[entry["offset"]:entry["offset"] + entry["size"]]
        yield from _btlb_files(data, entry.get("children", []), name + "/")
