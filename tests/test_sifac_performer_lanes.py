"""SIFAC chara to facial track and lyrics lane (eboot 0x5e80d0 per-lane chara table)."""

import os
from pathlib import Path
import re
from struct import pack, unpack_from
import unittest
import zipfile

from webtools.core import sifac_native_face, sifac_native_lips, sifac_performer_lanes, sifac_song_movie
from webtools.core import sifac_stage_source, sifac_stage_timeline


# Written out from the eboot table rather than derived from the module: lane L in 2..12 names chara
# table[group][L]; the facial track ID is L - 1.
_GROUP_LANES = {0: (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 0),
                1: (0, 0, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22)}
_EXPECTED = {chara: (lane - 1, lane) for table in _GROUP_LANES.values()
             for lane, chara in enumerate(table) if chara}


class PerformerLaneTests(unittest.TestCase):
    def test_every_chara_maps_to_its_table_lane(self):
        self.assertEqual(len(_EXPECTED), 20)
        for chara, expected in _EXPECTED.items():
            with self.subTest(chara=chara):
                self.assertEqual(sifac_performer_lanes.performer_lanes(chara), expected)

    def test_mus_charas_keep_the_track_equals_chara_rule(self):
        for chara in range(1, 10):
            with self.subTest(chara=chara):
                self.assertEqual(sifac_performer_lanes.performer_lanes(chara), (chara, chara + 1))

    def test_score_targets_fold_onto_lanes_one_to_ten(self):
        # eboot 0x9a520: target 1..10 -> lane t, 11..20 -> lane t - 10, anything else -> no lane.
        expected = [(0, None), (1, 1), (2, 2), (9, 9), (10, 10), (11, 1), (12, 2), (19, 9), (20, 10), (21, None),
                    (22, None), (2 ** 32 - 1, None), (True, None), (2., None)]
        for target, lane in expected:
            with self.subTest(target=target):
                self.assertEqual(sifac_performer_lanes.score_target_lane(target), lane)

    def test_charas_without_a_lane_are_refused(self):
        for chara in (0, 10, 20, 23, 99, -1, True, 1., "1", None):
            with self.subTest(chara=chara), self.assertRaisesRegex(ValueError, "chara ID with its own timeline lane"):
                sifac_performer_lanes.performer_lanes(chara)


def _file(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_file() else None


_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")
_COMMON = _file("SIFAC_TEST_COMMON_PAC")
_MUSIC_ROW = 832


def _casts(common):
    """s_music_datas: +0x10 group, +0x18 member count, +0x1C slot chara IDs."""
    native, *_ = sifac_stage_source.decoder_modules()
    raw, _ = sifac_stage_source._read_pac(common, None)
    table = sifac_stage_source._arc(sifac_stage_source._arc(raw, native)["live_common.pac"], native)["live_datas.bin"]
    if table.startswith(b"cmp\0"):
        table = sifac_stage_source._decompress(table, native)
    casts = {}
    for row in sifac_song_movie._rows(table, "s_music_datas", _MUSIC_ROW, "live data"):
        music, = unpack_from("<I", row)
        group, _, count = unpack_from("<3I", row, 0x10)
        casts[music] = group, list(unpack_from(f"<{count}i", row, 0x1C))
    return casts


def _song_files(archive, song, native):
    files = {}
    for value in sifac_stage_source._arc(archive.read(f"live/{song}/{song}.pac"), native).values():
        try:
            inner = sifac_stage_source._arc(value, native)
        except ValueError:
            continue
        for name, data in inner.items():
            if name.endswith((".btlb", ".scd")):
                files[name] = sifac_stage_source._decompress(data, native) if data.startswith(b"cmp\0") else data
    return files


@unittest.skipUnless(_SONGS and _COMMON and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_COMMON_PAC and SIFAC_TOOLS_DIR.")
class OriginalSongLaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.casts = _casts(_COMMON)
        cls.native, *_ = sifac_stage_source.decoder_modules()
        cls.archive = zipfile.ZipFile(_SONGS)
        cls.addClassCleanup(cls.archive.close)

    def _files(self, song):
        files = _song_files(self.archive, song, self.native)
        faces = [name for name in files if re.fullmatch(rf"scene_chara_{song}_\d\d\.btlb", name)]
        lyrics = [name for name in files if re.fullmatch(rf"score_{song}_lyrics_.+\.btlb", name)]
        return files, faces, lyrics

    def test_every_slot_chara_has_one_dense_face_track_and_a_lyrics_lane(self):
        songs = sorted({match[1] for name in self.archive.namelist()
                        for match in [re.match(r"live/(\d{4})/", name)] if match and int(match[1]) in self.casts})
        self.assertEqual(len(songs), 125)
        performers = {}
        for name in self.archive.namelist():
            if match := re.fullmatch(r"live/(\d{4})/c(\d+)_\1\.pac", name):
                performers.setdefault(match[1], set()).add(int(match[2]))
        slots = 0
        for song in songs:
            group, cast = self.casts[int(song)]
            with self.subTest(song=song, group=group, cast=cast):
                self.assertEqual(set(cast), performers[song])
                self.assertEqual(len(set(cast)), len(cast))
                self.assertTrue(set(cast) <= set(_GROUP_LANES[min(group, 1)]) - {0})
                files, faces, lyrics = self._files(song)
                self.assertTrue(faces and lyrics)
                selected = set()
                for chara in cast:
                    track_id, lane = sifac_performer_lanes.performer_lanes(chara)
                    self.assertEqual((track_id, lane), _EXPECTED[chara])
                    selected.add(track_id)
                    for name in faces:
                        track = sifac_native_face.read_performer_timeline(files[name], performer_id=chara)
                        self.assertEqual(track["id"], track_id)
                        self.assertGreaterEqual(len(track["events"]), 26)
                    for name in lyrics:
                        own = [track for track in sifac_stage_timeline.read_timeline(files[name])
                               if track["kind"] == 15 and track["id"] == lane]
                        self.assertEqual(len(own), 1)
                        self.assertTrue(sifac_native_lips.lyrics(files[name], performer_id=chara, audio_lead=0,
                                                                 duration=3600.))
                self.assertEqual(len(selected), len(cast))
                for name in faces:
                    others = [len(track["events"]) for track in sifac_stage_timeline.read_timeline(files[name])
                              if track["kind"] == 1 and track["id"] not in selected]
                    self.assertLessEqual(max(others, default=0), 2)
                slots += len(cast)
        self.assertEqual(slots, 708)

    def test_scene_scores_reach_each_cast_lane_on_both_channels(self):
        # Channel 1 rows target the lane and channel 2 rows the lane + 10; Saint Snow lanes 11 and 12 get none.
        dense = {(1, False): 0, (1, True): 0, (2, False): 0, (2, True): 0}
        for song in sorted({match[1] for name in self.archive.namelist()
                            for match in [re.match(r"live/(\d{4})/", name)] if match and int(match[1]) in self.casts}):
            group, cast = self.casts[int(song)]
            files = _song_files(self.archive, song, self.native)
            for name in files:
                if not re.fullmatch(rf"score_scene_{song}_\d\d_ch[12]\.scd", name):
                    continue
                with self.subTest(song=song, score=name):
                    events = {chara: sifac_native_face.read_score(files[name], performer_id=chara)
                              for chara in cast}
                    channel = {score["channel"] for score in events.values()}.pop()
                    self.assertEqual(name[-5], str(channel))
                    for chara in set(cast) & {21, 22}:
                        self.assertEqual(events.pop(chara)["events"], [])
                    if events and min(len(score["events"]) for score in events.values()) >= 8:
                        dense[channel, group > 0] += 1
                        for chara, score in events.items():
                            lane = sifac_performer_lanes.performer_lanes(chara)[1]
                            self.assertEqual({row["target"] for row in score["events"]},
                                             {lane + 10 * (channel - 1)})
        self.assertEqual(dense, {(1, False): 63, (1, True): 3, (2, False): 63, (2, True): 3})

    def test_1010_channel_2_rows_reach_aqours_lanes_and_never_saint_snow(self):
        files = _song_files(self.archive, "1010", self.native)
        score = files["score_scene_1010_00_ch2.scd"]
        events = sifac_native_face.read_score(score, performer_id=11)["events"]
        self.assertEqual(({row["target"] for row in events}, len(events)), ({12}, 17))
        for chara in (21, 22):
            self.assertEqual(sifac_native_face.read_score(score, performer_id=chara)["events"], [])

    def test_1380_chara_11_reads_lane_two_not_leah_lane_twelve(self):
        group, cast = self.casts[1380]
        self.assertEqual((group, len(cast)), (1, 11))
        self.assertIn(11, cast)
        files, faces, (lyrics,) = self._files("1380")
        clock = {"audio_lead": 0, "duration": 3600.}
        cues = sifac_native_lips.lyrics(files[lyrics], performer_id=11, **clock)
        self.assertEqual(cues, sifac_native_lips.lyrics(files[lyrics], performer_id=11, lyrics_lane=2, **clock))
        self.assertNotEqual(cues, sifac_native_lips.lyrics(files[lyrics], performer_id=22, **clock))
        self.assertNotEqual(cues, sifac_native_lips.lyrics(files[lyrics], performer_id=11, lyrics_lane=12, **clock))
        for name in faces:
            self.assertEqual(sifac_native_face.read_performer_timeline(files[name], performer_id=11)["id"], 1)
            self.assertEqual(sifac_native_face.read_performer_timeline(files[name], performer_id=22)["id"], 11)


if __name__ == "__main__":
    unittest.main()
