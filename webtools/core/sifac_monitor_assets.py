"""Prepare the original SIFAC stage-monitor movies and logo textures for a later client change.

Nothing calls this module yet. It reads original files only and writes byte copies, decoded logo texels and a
manifest; no frame or texel is resampled, padded, re-encoded or filtered.

Movies (``movie/monitor_NNN.usm`` and ``monitor_NNN_<strip>.usm``): read_monitor_movie accepts a file only when
it is a CRI USM whose chunks tile the whole file, start with one CRID directory chunk (CRIUSF_DIR_STREAM: row 0
is the file with its exact size, and the only stream is ``@SFV`` channel 0 with the exact video payload size)
and hold nothing but that one video stream: no ``@SFA`` audio, no ``@ALP`` alpha stream, no subtitles or cue
points. Its VIDEO_HDRINFO must say mpeg_codec 1 (SofdecPrime, the value of CriMana.CodecType.SofdecPrime in the
SIFAS client) and alpha_type 0. Every video packet must be one clear MPEG-1 picture: optional sequence header,
user data and GOP header, one picture start code and the slice start codes of macroblock rows 1..N in order,
with the sequence end code only at the end of the last packet. All 22 original monitor movies have exactly that
layout. A masked (encrypted) USM video packet keeps only its first 0x40 bytes clear, so its slice start codes do
not survive and it is refused. The width, height and frame rate in the sequence headers must equal VIDEO_HDRINFO,
and the picture count must equal total_frames. copy_monitor_movie then copies the accepted file byte for byte into
a folder apart from the original (never onto it) and checks the copy's sha256 against the source's (the receipt).

Logos (``ui_monitor.pac``): the archive holds one ``texture.pac`` ARC whose entries are exactly
monitor_logo_00..03 and their ``_b`` strip variants, each a single-level 2D BC7 BTX. read_monitor_logos decodes
each at its stored size with Pillow's BC7 decoder (the decoder sifac_stage_cube uses) and write_monitor_logo_pngs
stores the texels as lossless RGBA PNG, re-reading every PNG to check it holds the same texels. A BC7 block in
the reserved mode (first byte 0) is refused: Pillow decodes it differently from the hardware rule
(sifac_stage_cube.BC7_RESERVED_RULE) and the original logos have none.

Monitor rules (MONITOR_RULES, read from the eboot): opcode 114 of the stage timeline selects what every material
whose name starts with ``monitor_`` shows. Handler 0xbdc20 jumps through the selector table at 0x5e9220
(0 -> 0xbde05, 1 -> 0xbde0c, 2 -> 0xbde16, 3..9 -> 0xbdd8f, which stores selector - 3 at this+0xd8), and 0xbd1c0
applies the mode table at 0x5e91a0: 0 the material's own texture (0xbd355), 1 a global renderer texture
(0xbd370: manager 0xe03b90, +0xe8), 2 the movie render target ``monitor_rtt`` (0xbd2c0, this+0x120), 3 the logo
``monitor_logo_%02d`` with the stored index (0xbd390). 0xbd6b0 collects the materials by an 8-byte compare with
``monitor_`` (0x5e92a7). A stage whose stage_datas byte 0x2f is nonzero adds ``_%c`` with letter 'a' + that byte
to both the movie (0xbd4c0: 0x5e9276 ``movie/monitor_%03d_%c.usm``, else 0x5e9290 ``movie/monitor_%03d.usm``)
and the logo name (0xbd3e2: 0x5e92cb ``monitor_logo_%02d_%c``, else 0x5e92e0 ``monitor_logo_%02d``); only stage
6 has a nonzero byte (1, ``_b``). The movie number is s_music_datas word 73 (sifac_song_movie.read_song_movie).
Only stages st001, st004, st005, st006, st007, st018 and st101 have ``monitor_`` materials, so only they show it.

    python -m webtools.core.sifac_monitor_assets <movie_dir> <ui_monitor.pac> <out_dir>

writes ``movie/*.usm``, ``logo/*.png`` and ``sifac_monitor_assets.json`` under out_dir.
"""
from collections import defaultdict
from fractions import Fraction
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile

from PIL import Image

from . import cri_audio_decode, sifac_shader_table, sifac_stage_cube


SCHEMA = "sifac-monitor-assets/1"
MANIFEST_NAME = "sifac_monitor_assets.json"
MOVIE_DIR = "movie"
LOGO_DIR = "logo"
MAX_MOVIE_BYTES = 64 * 1024 * 1024  # the largest original (monitor_009.usm) is 13,605,984 B
MAX_PAC_BYTES = 32 * 1024 * 1024  # ui_monitor.pac is 4,610,944 B
MAX_LOGO_SIDE = 4096

SOFDEC_PRIME = 1  # VIDEO_HDRINFO.mpeg_codec; CriMana.CodecType.SofdecPrime
MOVIE_NAME = re.compile(r"monitor_([0-9]{3})(?:_([a-z]))?\.usm")
LOGO_NAMES = tuple("monitor_logo_%02d%s" % (index, strip) for index in range(4) for strip in ("", "_b"))
VISIBLE_STAGES = ("st001", "st004", "st005", "st006", "st007", "st018", "st101")
STAGE_STRIPS = {"st006": "b"}  # stage_datas byte 0x2f: only stage 6 is nonzero (1 -> 'a' + 1)

_CHUNK = struct.Struct(">4sIBBHBBBBII")  # signature, size, -, data offset, padding, channel, -, -, type, time, rate
_CHUNK_HEADER = 0x20
_SFV = b"@SFV"
_SFV_STREAM_ID = int.from_bytes(_SFV, "big")
_FILE_ROW_CHANNEL = 0xFFFF
_KNOWN_CHUNKS = {b"CRID", _SFV, b"@SFA", b"@ALP", b"@SBT", b"@CUE"}
_DATA, _HEADER, _METADATA = 0, 1, 3  # chunk type 2 is a section end ("#HEADER END" ...)
_START = b"\x00\x00\x01"
_PICTURE, _USER_DATA, _SEQUENCE, _SEQUENCE_END, _GOP = 0x00, 0xB2, 0xB3, 0xB7, 0xB8
_MPEG1_RATES = {1: Fraction(24000, 1001), 2: Fraction(24), 3: Fraction(25), 4: Fraction(30000, 1001),
                5: Fraction(30), 6: Fraction(50), 7: Fraction(60000, 1001), 8: Fraction(60)}
_BC7 = 13

MONITOR_RULES = {
    "opcode": 114,
    "materialPrefix": "monitor_",
    "materialMatch": "8-byte compare of the material name with 'monitor_' (eboot 0xbd6b0, string 0x5e92a7)",
    "selectorTable": "eboot 0x5e9220 in handler 0xbdc20; 3..9 store selector - 3 at this+0xd8",
    "modeTable": "eboot 0x5e91a0 in 0xbd1c0",
    "selectors": {
        "0": {"mode": "own", "source": "the material's own texture", "eboot": "0xbd355"},
        "1": {"mode": "global", "source": "a global renderer texture (manager 0xe03b90, +0xe8)", "eboot": "0xbd370"},
        "2": {"mode": "movie", "source": "monitor_rtt, the render target the monitor movie plays into",
              "eboot": "0xbd2c0"},
        **{str(selector): {"mode": "logo", "logo": "monitor_logo_%02d" % (selector - 3), "eboot": "0xbd390"}
           for selector in range(3, 10)},
    },
    "movieNumber": "s_music_datas word 73 (sifac_song_movie.read_song_movie)",
    "movieFile": {"plain": "movie/monitor_%03d.usm", "strip": "movie/monitor_%03d_%c.usm",
                  "eboot": "0xbd4c0 (0x5e9290 / 0x5e9276)"},
    "logoName": {"plain": "monitor_logo_%02d", "strip": "monitor_logo_%02d_%c",
                 "eboot": "0xbd3e2 (0x5e92e0 / 0x5e92cb)"},
    "strip": "letter 'a' + stage_datas byte 0x2f, used only when that byte is nonzero",
    "visibleStages": list(VISIBLE_STAGES),
    "stages": {stage: {"strip": STAGE_STRIPS.get(stage),
                       "movieFile": ("movie/monitor_%%03d_%s.usm" % STAGE_STRIPS[stage] if stage in STAGE_STRIPS
                                     else "movie/monitor_%03d.usm"),
                       "logoName": ("monitor_logo_%%02d_%s" % STAGE_STRIPS[stage] if stage in STAGE_STRIPS
                                    else "monitor_logo_%02d")}
               for stage in VISIBLE_STAGES},
}


def monitor_rules():
    """The eboot's monitor selector and naming rules (a fresh copy of MONITOR_RULES)."""
    return json.loads(json.dumps(MONITOR_RULES))


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _read_regular(path, limit, label):
    path = Path(path)
    try:  # O_NONBLOCK: a FIFO must not block the open; it has no effect on a regular file
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        raise ValueError(f"The {label} {path.name} cannot be read as a regular file.") from error
    try:  # check before fdopen: fdopen raises IsADirectoryError (not ValueError) and leaves the handle open
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise ValueError(f"The {label} {path.name} is not a regular file.")
        stream = os.fdopen(handle, "rb")
    except BaseException:
        os.close(handle)
        raise
    with stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError(f"The {label} {path.name} is empty or exceeds the size limit.")
    return raw


def _write_verified(target, data):
    """Write ``data`` to ``target`` through a temporary file; return the sha256 read back from the target."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    expected = _sha256(data)
    handle, temporary = tempfile.mkstemp(prefix="." + target.name + ".", suffix=".part", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    with target.open("rb") as stream:
        written = _sha256(stream.read())
    if written != expected:
        raise ValueError(f"The copy {target.name} does not match its source bytes.")
    return written


# ---------------------------------------------------------------------- movies
def _chunks(raw):
    position = 0
    while position < len(raw):
        if len(raw) - position < _CHUNK_HEADER:
            raise ValueError("The monitor movie ends inside a chunk header.")
        signature, size, _, data_offset, padding, channel, _, _, kind, _, _ = _CHUNK.unpack_from(raw, position)
        if signature not in _KNOWN_CHUNKS:
            raise ValueError("The monitor movie is not a CRI USM (unknown chunk at 0x%x)." % position)
        end, start = position + 8 + size, position + 8 + data_offset
        if data_offset < _CHUNK_HEADER - 8 or end > len(raw) or start > end - padding or kind > _METADATA:
            raise ValueError("The monitor movie has an invalid chunk at 0x%x." % position)
        yield signature, kind, channel, raw[start:end - padding]
        position = end


def _table(payload, label):
    try:
        return cri_audio_decode.utf_rows(payload)
    except ValueError as error:
        raise ValueError(f"The monitor movie's {label} table is invalid.") from error


def _start_codes(packet):
    codes, position = [], packet.find(_START)
    while position >= 0 and position + 3 < len(packet):
        codes.append((position, packet[position + 3]))
        position = packet.find(_START, position + 3)
    return codes


def _sequence_header(packet, position):
    if position + 8 > len(packet):
        raise ValueError("The monitor movie has a truncated MPEG-1 sequence header.")
    size = int.from_bytes(packet[position + 4:position + 7], "big")
    return size >> 12, size & 0xFFF, _MPEG1_RATES.get(packet[position + 7] & 0x0F)


def _check_pictures(name, packets, width, height, rate):
    """Every packet must be one clear MPEG-1 picture with slices for macroblock rows 1..N in order."""
    unclear = (f"The monitor movie {name}'s video packets lack the clear MPEG-1 picture layout of the original "
               "movies (masked, encrypted or re-encoded).")
    rows = (height + 15) // 16
    slices = list(range(1, rows + 1))
    sequences = 0
    for index, packet in enumerate(packets):
        codes = _start_codes(packet)
        values = [code for _, code in codes]
        last = index == len(packets) - 1
        if last and values and values[-1] == _SEQUENCE_END:
            values.pop()
        if not codes or codes[0][0] != 0 or _PICTURE not in values:
            raise ValueError(unclear)
        picture = values.index(_PICTURE)
        if (any(code not in (_SEQUENCE, _USER_DATA, _GOP) for code in values[:picture])
                or values[picture + 1:] != slices or index == 0 and values[0] != _SEQUENCE):
            raise ValueError(unclear)
        for position, code in codes:
            if code == _SEQUENCE:
                sequences += 1
                if _sequence_header(packet, position) != (width, height, rate):
                    raise ValueError(f"The monitor movie {name}'s MPEG-1 sequence header differs from VIDEO_HDRINFO.")
    return sequences


def read_monitor_movie(raw, name):
    """Validate one original monitor movie and return its record; raise ValueError for anything else."""
    match = MOVIE_NAME.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise ValueError("Choose an original monitor_NNN.usm or monitor_NNN_<strip>.usm movie.")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MOVIE_BYTES:
        raise ValueError(f"The monitor movie {name} is empty or exceeds the size limit.")
    directory, video, packets = None, None, []
    for index, (signature, kind, channel, payload) in enumerate(_chunks(raw)):
        if signature == b"CRID":
            if index or kind != _HEADER:
                raise ValueError(f"The monitor movie {name} must start with its only CRID directory chunk.")
            directory = _table(payload, "CRID")
            continue
        if directory is None:
            raise ValueError(f"The monitor movie {name} must start with its only CRID directory chunk.")
        if signature != _SFV or channel != 0:
            raise ValueError(f"The monitor movie {name} holds a stream other than one video stream "
                             f"({signature.decode('ascii')} channel {channel}).")
        if kind == _DATA:
            packets.append(payload)
        elif kind == _HEADER:
            table = _table(payload, "video header")
            if table["name"] != "VIDEO_HDRINFO" or video is not None or len(table["rows"]) != 1:
                raise ValueError(f"The monitor movie {name} needs exactly one VIDEO_HDRINFO.")
            video = table["rows"][0]
        elif kind == _METADATA:
            if _table(payload, "video metadata")["name"] != "VIDEO_SEEKINFO":
                raise ValueError(f"The monitor movie {name} holds unexpected video metadata.")
        elif not payload.startswith(b"#"):
            raise ValueError(f"The monitor movie {name} has an invalid section end.")
    if directory is None or directory["name"] != "CRIUSF_DIR_STREAM" or video is None or not packets:
        raise ValueError(f"The monitor movie {name} lacks its CRID directory, video header or video data.")
    rows = directory["rows"]
    video_bytes = sum(len(packet) for packet in packets)
    if (len(rows) != 2 or rows[0].get("filesize") != len(raw) or rows[0].get("chno") != _FILE_ROW_CHANNEL
            or rows[1].get("stmid") != _SFV_STREAM_ID or rows[1].get("chno") != 0
            or rows[1].get("filesize") != video_bytes):
        raise ValueError(f"The monitor movie {name}'s CRID directory does not describe this file's one video stream.")
    if video.get("mpeg_codec") != SOFDEC_PRIME:
        raise ValueError(f"The monitor movie {name} is not SofdecPrime (mpeg_codec {video.get('mpeg_codec')!r}).")
    if video.get("alpha_type") != 0:
        raise ValueError(f"The monitor movie {name} has an alpha channel (alpha_type {video.get('alpha_type')!r}).")
    width, height, frames = video.get("width"), video.get("height"), video.get("total_frames")
    rate_n, rate_d = video.get("framerate_n"), video.get("framerate_d")
    if not (all(type(value) is int and value > 0 for value in (width, height, frames, rate_n, rate_d))
            and width <= 4095 and height <= 4095):
        raise ValueError(f"The monitor movie {name} has an invalid size, frame count or frame rate.")
    if frames != len(packets):
        raise ValueError(f"The monitor movie {name} has {len(packets)} video packets for {frames} frames.")
    rate = Fraction(rate_n, rate_d)
    sequences = _check_pictures(name, packets, width, height, rate)
    number, strip = match.groups()
    return {"file": name, "movie": int(number), "strip": strip, "bytes": len(raw), "sha256": _sha256(raw),
            "innerNames": [row.get("filename") for row in rows], "codec": "SofdecPrime", "mpegCodec": SOFDEC_PRIME,
            "alphaType": 0, "audio": False, "encrypted": False, "width": width, "height": height, "frames": frames,
            "frameRate": [rate_n, rate_d], "fps": float(rate), "durationSeconds": float(frames / rate),
            "videoBytes": video_bytes, "sequenceHeaders": sequences}


def copy_monitor_movie(source, movie_dir):
    """Validate one original monitor movie and copy it byte for byte into ``movie_dir``; return its record."""
    source, target = Path(source), Path(movie_dir) / Path(source).name
    raw = _read_regular(source, MAX_MOVIE_BYTES, "monitor movie")
    record = read_monitor_movie(raw, source.name)
    if Path(movie_dir).resolve() == source.parent.resolve() or (target.exists() and os.path.samefile(target, source)):
        raise ValueError("Choose an output folder apart from the original monitor movies.")
    copied = _write_verified(target, raw)
    return {**record, "receipt": {"sourceSha256": record["sha256"], "copySha256": copied, "bytes": len(raw)}}


def _movie_files(movie_dir):
    movie_dir = Path(movie_dir)
    if not movie_dir.is_dir():
        raise ValueError("Choose the folder of the original monitor movies.")
    names = sorted(entry.name for entry in os.scandir(movie_dir)
                   if entry.name.startswith("monitor_") and entry.name.endswith(".usm"))
    refused = [name for name in names if MOVIE_NAME.fullmatch(name) is None]
    if refused or not names:
        raise ValueError("The monitor movie folder holds no original monitor movies or unexpected ones: "
                         + ", ".join(refused[:8]))
    return [movie_dir / name for name in names]


# ---------------------------------------------------------------------- logos
def _logo_entries(pac):
    top = sifac_shader_table._arc_entries(pac)
    if len(top) != 1 or top[0]["name"] != "texture.pac":
        raise ValueError("ui_monitor.pac must hold one texture.pac archive.")
    inner = top[0]
    entries = sifac_shader_table._arc_entries(pac, inner["offset"], inner["offset"] + inner["size"])
    names = [entry["name"] for entry in entries]
    if sorted(names) != sorted(LOGO_NAMES) or any(entry["type"] != "tex" for entry in entries):
        raise ValueError("ui_monitor.pac's texture.pac must hold exactly monitor_logo_00..03 and their _b variants.")
    return {entry["name"]: pac[entry["offset"]:entry["offset"] + entry["size"]] for entry in entries}


def decode_logo(raw, name):
    """Decode one single-level 2D BC7 BTX logo at its stored size; return (width, height, RGBA8 bytes)."""
    if not isinstance(raw, bytes) or len(raw) < sifac_stage_cube._HEADER.size:
        raise ValueError(f"The monitor logo {name} has a truncated header.")
    magic, width, height, kind, extra_mips, cube, data_offset, name_offset = sifac_stage_cube._HEADER.unpack_from(raw)
    if magic != b"btx\0" or kind != _BC7 or extra_mips or cube:
        raise ValueError(f"The monitor logo {name} is not a single-level 2D BC7 texture.")
    if not (0 < width <= MAX_LOGO_SIDE and 0 < height <= MAX_LOGO_SIDE and not width % 4 and not height % 4):
        raise ValueError(f"The monitor logo {name} has an invalid size.")
    length = width * height  # BC7: 16 bytes per 4x4 block
    end = -1
    if sifac_stage_cube._HEADER.size <= name_offset < data_offset:
        end = raw.find(b"\0", name_offset, data_offset)
    if end < 0 or data_offset + length != len(raw) or raw[name_offset:end] != name.encode("ascii"):
        raise ValueError(f"The monitor logo {name} has invalid offsets, payload length or name.")
    blocks = raw[data_offset:]
    reserved = sifac_stage_cube.reserved_block_indices(blocks)
    if reserved:
        raise ValueError(f"The monitor logo {name} has {len(reserved)} reserved-mode BC7 blocks.")
    with Image.frombytes("RGBA", (width, height), blocks, "bcn", (7, "BC7")) as image:
        return width, height, image.tobytes()


def read_monitor_logos(pac):
    """Decode monitor_logo_00..03 and their _b variants from the original ui_monitor.pac bytes."""
    if not isinstance(pac, bytes) or not 0 < len(pac) <= MAX_PAC_BYTES:
        raise ValueError("Choose the original ui_monitor.pac.")
    logos = {}
    for name, raw in sorted(_logo_entries(pac).items()):
        width, height, rgba = decode_logo(raw, name)
        index, strip = int(name[13:15]), name[16:] or None
        logos[name] = {"name": name, "width": width, "height": height, "format": "BC7", "selector": index + 3,
                       "strip": strip, "sourceBytes": len(raw), "sourceSha256": _sha256(raw), "rgba": rgba,
                       "rgbaSha256": _sha256(rgba), "bc7ReservedBlocks": 0}
    return logos


def write_monitor_logo_pngs(logos, logo_dir):
    """Store each decoded logo as a lossless RGBA PNG at its stored size; return the records without pixels."""
    records = {}
    for name, logo in sorted(logos.items()):
        target = Path(logo_dir) / (name + ".png")
        stream = BytesIO()
        with Image.frombytes("RGBA", (logo["width"], logo["height"]), logo["rgba"]) as image:
            image.save(stream, format="PNG")
        png = stream.getvalue()
        digest = _write_verified(target, png)
        with Image.open(target, formats=["PNG"]) as image:
            if image.mode != "RGBA" or image.size != (logo["width"], logo["height"]) or image.tobytes() != logo["rgba"]:
                raise ValueError(f"The PNG for {name} does not hold the decoded texels.")
        records[name] = {**{key: value for key, value in logo.items() if key != "rgba"},
                         "file": LOGO_DIR + "/" + target.name, "pngBytes": len(png), "pngSha256": digest}
    return records


# ---------------------------------------------------------------------- manifest
def build_monitor_assets(movie_dir, ui_monitor_pac, out_dir):
    """Validate every original monitor movie and logo first, then write the copies, PNGs and the manifest."""
    out_dir = Path(out_dir)
    sources = _movie_files(movie_dir)
    if (out_dir / MOVIE_DIR).resolve() == Path(movie_dir).resolve():
        raise ValueError("Choose an output folder apart from the original monitor movies.")
    checked = {}
    for path in sources:
        checked[path.name] = read_monitor_movie(_read_regular(path, MAX_MOVIE_BYTES, "monitor movie"), path.name)
    pac = _read_regular(ui_monitor_pac, MAX_PAC_BYTES, "ui_monitor.pac")
    logos = read_monitor_logos(pac)

    movies = {}
    for path in sources:
        record = copy_monitor_movie(path, out_dir / MOVIE_DIR)
        if record["sha256"] != checked[path.name]["sha256"]:
            raise ValueError(f"The monitor movie {path.name} changed while it was being prepared.")
        entry = movies.setdefault("%03d" % record["movie"], {"movie": record["movie"], "files": []})
        entry["files"].append({**record, "path": MOVIE_DIR + "/" + path.name})
    same = defaultdict(list)
    for entry in movies.values():
        for record in entry["files"]:
            same[record["sha256"]].append(record["file"])

    rules = monitor_rules()
    manifest = {
        "schema": SCHEMA,
        "movies": movies,
        "sameBytes": sorted(files for files in same.values() if len(files) > 1),
        "logos": write_monitor_logo_pngs(logos, out_dir / LOGO_DIR),
        "absentLogos": sorted({rule["logo"] for rule in rules["selectors"].values() if rule["mode"] == "logo"}
                              - set(LOGO_NAMES)),
        "uiMonitorPac": {"file": Path(ui_monitor_pac).name, "bytes": len(pac), "sha256": _sha256(pac)},
        "monitor": rules,
    }
    text = json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    _write_verified(out_dir / MANIFEST_NAME, text.encode("utf-8"))
    return manifest


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3:
        print("usage: python -m webtools.core.sifac_monitor_assets <movie_dir> <ui_monitor.pac> <out_dir>",
              file=sys.stderr)
        return 2
    try:
        manifest = build_monitor_assets(*argv)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    files = sum(len(entry["files"]) for entry in manifest["movies"].values())
    print("monitor movies %d (%d ids), logos %d -> %s" % (files, len(manifest["movies"]), len(manifest["logos"]),
                                                        Path(argv[2]) / MANIFEST_NAME))
    return 0


if __name__ == "__main__":
    sys.exit(main())
