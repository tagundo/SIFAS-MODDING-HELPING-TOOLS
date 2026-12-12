"""Read the original SIFAC song monitor movie and the stage strip letter from common data tables."""

from struct import Struct

from . import sifac_stage_lighting


_MUSIC_SYMBOL = "s_music_datas"
_STAGE_SYMBOL = "s_stage_datas"
_MUSIC_ROW = 832
_STAGE_ROW = 328
_MUSIC_START = 64 * 4  # word: movie start in microseconds
_MUSIC_MOVIE = 73 * 4  # word: number of movie/monitor_%03d.usm
_STAGE_STRIP = 0x2F  # byte: strip letter 'a' + value of monitor_%03d_%c.usm
_WORD = Struct("<I")  # word 0 of each row is its ID
_MAX_BYTES = 4 * 1024 * 1024
_MAX_CHUNKS = 16384  # live_datas.bin holds 5509
_MAX_ROWS = 4096


def _rows(raw, symbol, row_size, label):
    if not isinstance(raw, bytes) or not 12 <= len(raw) <= _MAX_BYTES:
        raise ValueError(f"Choose a bounded SIFAC {label} file.")
    try:
        table = sifac_stage_lighting._sections(raw, {symbol}, _MAX_BYTES, _MAX_CHUNKS).get(symbol)
    except ValueError as error:
        raise ValueError(f"Invalid SIFAC {label} file.") from error
    if table is None:
        raise ValueError(f"SIFAC {label} is missing {symbol}.")
    if not table or len(table) % row_size or len(table) // row_size > _MAX_ROWS:
        raise ValueError(f"Invalid SIFAC {symbol} record table.")
    return [table[offset:offset + row_size] for offset in range(0, len(table), row_size)]


def _row(rows, key, symbol):
    if type(key) is not int or not 0 <= key <= 0xFFFFFFFF:
        raise ValueError(f"Choose a valid ID for SIFAC {symbol}.")
    found = [row for row in rows if _WORD.unpack_from(row)[0] == key]
    if len(found) != 1:
        raise ValueError(f"SIFAC {symbol} has no single record for ID {key}.")
    return found[0]


def read_song_movie(live_datas, music_id):
    """Return the monitor movie the game opens at live start for one song from live_datas.bin."""
    row = _row(_rows(live_datas, _MUSIC_SYMBOL, _MUSIC_ROW, "live data"), music_id, _MUSIC_SYMBOL)
    movie = _WORD.unpack_from(row, _MUSIC_MOVIE)[0]
    return {"musicId": music_id, "movie": movie, "file": "movie/monitor_%03d.usm" % movie,
            "startMicroseconds": _WORD.unpack_from(row, _MUSIC_START)[0]}


def read_stage_movie_strip(stage_datas, stage_id):
    """Return the strip letter of monitor_%03d_%c.usm for the chosen stage from stage_datas.bin."""
    value = _row(_rows(stage_datas, _STAGE_SYMBOL, _STAGE_ROW, "stage data"), stage_id, _STAGE_SYMBOL)[_STAGE_STRIP]
    if value > 25:
        raise ValueError(f"Invalid SIFAC movie strip value for stage {stage_id}.")
    return chr(ord("a") + value)
