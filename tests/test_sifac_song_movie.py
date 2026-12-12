"""Synthetic s_music_datas and s_stage_datas tables for the song monitor movie."""

import os
from pathlib import Path
from struct import pack_into
import unittest

from tests.test_sifac_native_face import _blbn
from webtools.core import sifac_song_movie as movie, sifac_stage_source


def _music(*rows):
    table = bytearray(832 * len(rows))
    for index, (music_id, number, start) in enumerate(rows):
        pack_into("<I", table, index * 832, music_id)
        pack_into("<I", table, index * 832 + 64 * 4, start)
        pack_into("<I", table, index * 832 + 73 * 4, number)
    return _blbn("s_music_datas", bytes(table))


def _stages(*rows):
    table = bytearray(328 * len(rows))
    for index, (stage_id, strip) in enumerate(rows):
        pack_into("<I", table, index * 328, stage_id)
        table[index * 328 + 0x2F] = strip
    return _blbn("s_stage_datas", bytes(table))


class SongMovieTests(unittest.TestCase):
    def test_song_movie_reads_number_and_start_of_the_keyed_row(self):
        raw = _music((540, 4, 0), (550, 6, 1_500_000))
        self.assertEqual(movie.read_song_movie(raw, 550),
                         {"musicId": 550, "movie": 6, "file": "movie/monitor_006.usm", "startMicroseconds": 1_500_000})
        self.assertEqual(movie.read_song_movie(raw, 540)["file"], "movie/monitor_004.usm")

    def test_stage_strip_letter_is_a_plus_source_byte(self):
        raw = _stages((5, 0), (6, 1))
        self.assertEqual([movie.read_stage_movie_strip(raw, stage) for stage in (5, 6)], ["a", "b"])

    def test_missing_rows_tables_and_bad_values_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "no single record for ID 999"):
            movie.read_song_movie(_music((540, 4, 0)), 999)
        with self.assertRaisesRegex(ValueError, "no single record for ID 540"):
            movie.read_song_movie(_music((540, 4, 0), (540, 5, 0)), 540)
        with self.assertRaisesRegex(ValueError, "missing s_music_datas"):
            movie.read_song_movie(_stages((6, 1)), 540)
        with self.assertRaisesRegex(ValueError, "s_music_datas record table"):
            movie.read_song_movie(_blbn("s_music_datas", bytes(800)), 540)
        with self.assertRaisesRegex(ValueError, "Invalid SIFAC live data file"):
            movie.read_song_movie(b"BLBX" + _music((540, 4, 0))[4:], 540)
        with self.assertRaisesRegex(ValueError, "valid ID"):
            movie.read_song_movie(_music((540, 4, 0)), "540")
        with self.assertRaisesRegex(ValueError, "movie strip value for stage 6"):
            movie.read_stage_movie_strip(_stages((6, 26)), 6)


_COMMON = os.environ.get("SIFAC_TEST_COMMON_PAC")


@unittest.skipUnless(_COMMON and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_COMMON_PAC and SIFAC_TOOLS_DIR to read the original common PAC.")
class OriginalCommonPac(unittest.TestCase):
    def test_original_songs_open_their_monitor_movies(self):
        rows = [sifac_stage_source.read_common_song_movie(Path(_COMMON), music, stage_id=stage)
                for music, stage in ((540, 6), (550, 1))]
        self.assertEqual([(row["movie"], row["startMicroseconds"], row["strip"]) for row in rows],
                         [(4, 0, "b"), (6, 0, "a")])


if __name__ == "__main__":
    unittest.main()
