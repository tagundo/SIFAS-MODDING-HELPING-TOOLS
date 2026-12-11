"""The report-only census of SIFAC camera-listener ops, from authored timelines and, when present, the originals."""

from collections import Counter, defaultdict
import os
from pathlib import Path
import re
from struct import pack, unpack
import unittest
import zipfile

from tests.test_sifac_stage_flare import A, B, _btlb_files, _environments, _nested, _payload, _stages, _timeline
from webtools.core import sifac_shader_table
from webtools.core.sifac_source_op_census import census_source_ops


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


NEAR = pack("<f", 0.01)
SONG = _timeline([(0, [(0, 100, A), (0, 100, B), (800, 135, b""), (1400, 136, b""), (7600, 135, b"")])])


def _kinds(result, status=None):
    return Counter(f["kind"] for f in result["findings"] if status is None or f["status"] == status)


class ShippedShapeTests(unittest.TestCase):
    def test_a_shipped_song_only_has_the_flares_and_the_camera_lock(self):
        result = census_source_ops({"scene.btlb": SONG})
        self.assertEqual(result["opCounts"], {100: 2, 101: 0, 130: 0, 131: 0, 135: 2, 136: 1})
        self.assertEqual(result["flareKeys"], [1, 0])
        self.assertFalse(result["colorChecked"])
        self.assertEqual(_kinds(result), {"flare": 2, "cameraModeLock": 3})
        self.assertEqual(_kinds(result, "warning"), {})
        self.assertEqual({f["status"] for f in result["findings"] if f["kind"] == "flare"}, {"notImplemented"})
        self.assertEqual([(f["sourceFrame"], f["locked"], f["status"]) for f in result["findings"]
                          if f["kind"] == "cameraModeLock"],
                         [(800, True, "notApplicable"), (1400, False, "notApplicable"),
                          (7600, True, "notApplicable")])
        lock = next(f for f in result["findings"] if f["kind"] == "cameraModeLock")
        self.assertEqual((lock["file"], lock["track"], lock["event"], lock["opcode"]), ("scene.btlb", 0, 2, 135))

    def test_stock_flare_is_an_approximation(self):
        result = census_source_ops([("scene.btlb", SONG)], flare_carrier="stock")
        flares = [f for f in result["findings"] if f["kind"] == "flare"]
        self.assertEqual([(f["key"], f["status"]) for f in flares], [(1, "approximate"), (0, "approximate")])
        self.assertIn("radial mask", flares[0]["note"])

    def test_other_track_kinds_are_not_the_camera_listener(self):
        result = census_source_ops({"x": _timeline([(2, [(5, 100, A), (5, 130, NEAR), (6, 135, b"")])])})
        self.assertEqual(sum(result["opCounts"].values()), 0)
        self.assertEqual(result["findings"], [])


class FlareFindingTests(unittest.TestCase):
    def test_fade_out_unknown_set_and_late_cue(self):
        changed = _payload(0, 2, 0.5, 0, 1.1, 0, 1.0, 0.35, 2, 1.0, 0)
        result = census_source_ops({"s": _timeline([(0, [(0, 100, changed), (30, 100, A), (60, 100, A),
                                                         (90, 101, pack("<if", 1, 0.5)), (95, 101, b"")])])})
        self.assertEqual(result["opCounts"][100], 3)
        self.assertEqual(result["flareKeys"], [0, 1])
        self.assertEqual(_kinds(result), {"flare": 2, "flareUnknownParameters": 1, "flareNotAtFrameZero": 2,
                                          "flareFadeOut": 2})
        unknown = next(f for f in result["findings"] if f["kind"] == "flareUnknownParameters")
        self.assertEqual((unknown["key"], unknown["fields"]["intensity"], unknown["payload"]),
                         (0, 0.5, changed.hex()))
        # The second key-1 cue only re-enables the flare: one late-cue warning, no second flare record.
        self.assertEqual([f["sourceFrame"] for f in result["findings"] if f["kind"] == "flareNotAtFrameZero"],
                         [30, 60])
        fades = [f for f in result["findings"] if f["kind"] == "flareFadeOut"]
        self.assertEqual([(f.get("key"), f.get("fadeOut"), f["status"]) for f in fades],
                         [(1, 0.5, "warning"), (None, None, "warning")])

    def test_a_short_flare_payload_is_reported_not_refused(self):
        result = census_source_ops({"s": _timeline([(0, [(0, 100, A[:40])])])})
        unknown, = [f for f in result["findings"] if f["kind"] == "flareUnknownParameters"]
        self.assertEqual((unknown["key"], unknown["payload"]), (1, A[:40].hex()))
        self.assertNotIn("fields", unknown)

    def test_colour_fallbacks(self):
        env = _environments([(1, [(0, b"\x8f\x76\xfa\xff"), (1, b"\0\0\0\xff")]),
                             (19, [(0, b"\x80\x80\x80\xff"), (3, b"\xff\xff\xff\xff")])])
        stages = _stages([(1, 1), (19, 19), (112, 112)])
        expected = {1: [], 19: [(1, "firstEntry", [128, 128, 128, 255])],
                    112: [(1, "white", [255, 255, 255, 255]), (0, "white", [255, 255, 255, 255])]}
        for stage, fallbacks in expected.items():
            result = census_source_ops({"s": SONG}, stage_id=stage, stage_datas=stages, camera_env_datas=env)
            self.assertTrue(result["colorChecked"])
            self.assertEqual([(f["key"], f["source"], f["rgba"]) for f in result["findings"]
                              if f["kind"] == "flareColorFallback"], fallbacks, stage)
            self.assertTrue(all(f["envId"] == stage for f in result["findings"] if f["kind"] == "flareColorFallback"))


class NearClipFindingTests(unittest.TestCase):
    def test_windows_values_and_unpaired_sets(self):
        result = census_source_ops({"s": _timeline([(0, [(10, 130, NEAR), (20, 131, b""), (30, 131, b""),
                                                         (40, 130, pack("<f", 0.02)), (50, 131, b""),
                                                         (60, 130, pack("<f", -1.0)), (70, 130, NEAR)])])})
        self.assertEqual(result["opCounts"], {100: 0, 101: 0, 130: 4, 131: 3, 135: 0, 136: 0})
        windows = [(f["startFrame"], f["endFrame"], f["value"], f["status"]) for f in result["findings"]
                   if f["kind"] == "nearClipWindow"]
        self.assertEqual(windows, [(10, 20, _f32(0.01), "notImplemented"), (40, 50, _f32(0.02), "notImplemented"),
                                   (60, None, -1.0, "notImplemented")])
        values = [(f["sourceFrame"], f["value"], f["effectiveNear"]) for f in result["findings"]
                  if f["kind"] == "nearClipValue"]
        self.assertEqual(values, [(40, _f32(0.02), _f32(0.02)), (60, -1.0, _f32(0.1))])
        unpaired, = [f for f in result["findings"] if f["kind"] == "nearClipUnpaired"]
        self.assertEqual((unpaired["sourceFrame"], unpaired["status"]), (60, "warning"))


class NeverRefusesTests(unittest.TestCase):
    def test_an_unreadable_timeline_is_a_finding(self):
        result = census_source_ops({"bad": b"BTL\0", "scene": SONG})
        self.assertEqual(result["opCounts"][100], 2)
        bad, = [f for f in result["findings"] if f["kind"] == "timelineUnreadable"]
        self.assertEqual((bad["file"], bad["status"]), ("bad", "warning"))

    def test_invalid_arguments(self):
        with self.assertRaisesRegex(ValueError, "flare carrier"):
            census_source_ops({"s": SONG}, flare_carrier="exact")
        with self.assertRaisesRegex(ValueError, "stage_datas and camera_env_datas"):
            census_source_ops({"s": SONG}, stage_id=1)
        with self.assertRaisesRegex(ValueError, "names and bytes"):
            census_source_ops({"s": "not bytes"})


def _file(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_file() else None


_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")
_CAMERA = _file("SIFAC_TEST_CAMERA_LIVE_COMMON_PAC")
_COMMON = _file("SIFAC_TEST_COMMON_UNPACKED_PAC")


@unittest.skipUnless(_SONGS, "Set SIFAC_TEST_SONG_ARCHIVE to the song pack zip.")
class OriginalSongCensusTests(unittest.TestCase):
    """Research r12 census of the 130 song pacs live/NNNN/NNNN.pac (518 timelines)."""

    @classmethod
    def setUpClass(cls):
        cls.results, cls.files = {}, 0
        with zipfile.ZipFile(_SONGS) as archive:
            for member in sorted(archive.namelist()):
                match = re.fullmatch(r"live/(\d{4})/\1\.pac", member)
                if match:
                    data = archive.read(member)
                    timelines = list(_btlb_files(data, sifac_shader_table._arc_tree(data)))
                    cls.files += len(timelines)
                    cls.results[match.group(1)] = census_source_ops(timelines)

    def _songs(self, op):
        return {song for song, result in self.results.items() if result["opCounts"][op]}

    def test_op_counts(self):
        self.assertEqual((len(self.results), self.files), (130, 518))
        totals = Counter()
        for result in self.results.values():
            totals.update(result["opCounts"])
        self.assertEqual(dict(totals), {100: 254, 101: 0, 130: 5, 131: 5, 135: 253, 136: 127})
        self.assertEqual({op: len(self._songs(op)) for op in (100, 130, 131, 135, 136)},
                         {100: 127, 130: 4, 131: 4, 135: 126, 136: 126})
        self.assertEqual(set(self.results) - self._songs(100), {"1130", "1140", "9999"})
        self.assertEqual(self._songs(100) - self._songs(135), {"1390"})

    def test_only_expected_findings(self):
        kinds = Counter()
        for result in self.results.values():
            kinds.update((f["kind"], f["status"]) for f in result["findings"])
        self.assertEqual(dict(kinds), {("flare", "notImplemented"): 254, ("nearClipWindow", "notImplemented"): 5,
                                       ("cameraModeLock", "notApplicable"): 380})
        self.assertTrue(all(result["flareKeys"] == [1, 0] for song, result in self.results.items()
                            if song in self._songs(100)))

    def test_near_clip_windows(self):
        windows = sorted((song, f["startFrame"], f["endFrame"], f["value"]) for song, result in self.results.items()
                         for f in result["findings"] if f["kind"] == "nearClipWindow")
        self.assertEqual(windows, [("1120", 4844, 4867, _f32(0.01)), ("1310", 1993, 2003, _f32(0.01)),
                                   ("1510", 1765, 1857, _f32(0.01)), ("1510", 7065, 7194, _f32(0.01)),
                                   ("1550", 4978, 5028, _f32(0.01))])

    def test_camera_lock_patterns(self):
        patterns = defaultdict(list)
        for song, result in self.results.items():
            ops = tuple(f["opcode"] for f in result["findings"] if f["kind"] == "cameraModeLock")
            if ops:
                patterns[ops].append(song)
        self.assertEqual({ops: len(songs) for ops, songs in patterns.items()},
                         {(135, 136, 135): 125, (135, 136, 135, 136, 135): 1})
        self.assertEqual(patterns[(135, 136, 135, 136, 135)], ["1190"])


@unittest.skipUnless(_SONGS and _CAMERA and _COMMON, "Set SIFAC_TEST_SONG_ARCHIVE, "
                     "SIFAC_TEST_CAMERA_LIVE_COMMON_PAC and SIFAC_TEST_COMMON_UNPACKED_PAC.")
class OriginalColourFallbackTests(unittest.TestCase):
    def test_stage_19_and_112(self):
        env = _nested(_CAMERA.read_bytes(), "camera_env_datas.bin")
        stages = _nested(_COMMON.read_bytes(), "stage_datas.bin")
        with zipfile.ZipFile(_SONGS) as archive:
            data = archive.read("live/0540/0540.pac")
        timelines = list(_btlb_files(data, sifac_shader_table._arc_tree(data)))
        found = {}
        for stage in (1, 11, 19, 112, 312):
            result = census_source_ops(timelines, stage_id=stage, stage_datas=stages, camera_env_datas=env)
            found[stage] = [(f["envId"], f["key"], f["source"], bytes(f["rgba"]).hex()) for f in result["findings"]
                            if f["kind"] == "flareColorFallback"]
        self.assertEqual(found, {1: [], 11: [], 19: [(19, 1, "firstEntry", "808080ff")],
                                 112: [(112, 1, "white", "ffffffff"), (112, 0, "white", "ffffffff")],
                                 312: [(112, 1, "white", "ffffffff"), (112, 0, "white", "ffffffff")]})


if __name__ == "__main__":
    unittest.main()
