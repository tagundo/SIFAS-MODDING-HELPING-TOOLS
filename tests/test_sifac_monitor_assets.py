"""SIFAC stage-monitor movies and logos (sifac_monitor_assets).

The synthetic tests always run: they assemble a CRI USM (CRID directory, VIDEO_HDRINFO, clear MPEG-1 picture
packets) and a ui_monitor.pac with BC7 BTX logos byte by byte. With SIFAC_TEST_MONITOR_MOVIE_DIR (the original
movie/ folder) and SIFAC_TEST_UI_MONITOR_PAC (the original ui_monitor.pac) the original files are checked too.
"""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

from PIL import Image

from tests.test_sifac_shader_table import arc
from tests.test_sifac_stage_cube import solid_bc7
from webtools.core import cri_acb_write as utf, sifac_monitor_assets as assets, sifac_stage_source


MOVIE_DIR = os.environ.get("SIFAC_TEST_MONITOR_MOVIE_DIR")
UI_MONITOR_PAC = os.environ.get("SIFAC_TEST_UI_MONITOR_PAC")
_ORIGINAL_NUMBERS = (1, 2, 3, 4, 5, 6, 7, 51, 52, 53)
ORIGINAL_MOVIES = {**{"monitor_%03d.usm" % number: (512, 288, 150) for number in _ORIGINAL_NUMBERS},
                   **{"monitor_%03d_b.usm" % number: (1920, 120, 150) for number in _ORIGINAL_NUMBERS},
                   "monitor_008.usm": (512, 288, 600), "monitor_009.usm": (1024, 288, 600)}


# ---------------------------------------------------------------------- synthetic USM
def _table(name, columns, rows):
    return utf.write_utf(utf.UtfTable(name=name, encoding=1, rows=rows,
                                      columns=[utf.UtfColumn(column, kind, utf.PER_ROW) for column, kind in columns]))


def _chunk(signature, kind, payload, channel=0, padding=0):
    body = struct.pack(">BBHBBBBII", 0, 0x18, padding, channel, 0, 0, kind, 0, 3000) + bytes(8) + payload
    return signature + struct.pack(">I", len(body) + padding) + body + bytes(padding)


def _packets(frames, width=32, height=32, rate_code=5):
    sequence = b"\0\0\1\xb3" + bytes(((width >> 4), ((width & 15) << 4) | (height >> 8), height & 255,
                                      0x10 | rate_code)) + b"\xff\xff\xe0\xa0"
    user = b"\0\0\1\xb2" + b"synthetic encoder"
    rows = (height + 15) // 16
    packets = []
    for index in range(frames):
        packet = (sequence + user + b"\0\0\1\xb8\0\x08\0\0" if index == 0 else b"") + b"\0\0\1\0\0\x0f\xff\xf8"
        packet += b"".join(b"\0\0\1" + bytes((row,)) + b"\x55" * 300 for row in range(1, rows + 1))
        packets.append(packet)
    packets[-1] += b"\0\0\1\xb7"
    return packets


def usm(frames=3, *, codec=1, alpha=0, width=32, height=32, header_frames=None, rate=(30000, 1000), packets=None,
        extra=b"", file_size_delta=0):
    packets = _packets(frames) if packets is None else packets
    video = _table("VIDEO_HDRINFO", [("width", 4), ("height", 4), ("mpeg_codec", 4), ("alpha_type", 4),
                                     ("total_frames", 4), ("framerate_n", 4), ("framerate_d", 4)],
                   [{"width": width, "height": height, "mpeg_codec": codec, "alpha_type": alpha,
                     "total_frames": frames if header_frames is None else header_frames,
                     "framerate_n": rate[0], "framerate_d": rate[1]}])
    seek = _table("VIDEO_SEEKINFO", [("ofs_frmid", 4)], [{"ofs_frmid": 0}])
    body = (_chunk(b"@SFV", 1, video) + _chunk(b"@SFV", 2, b"#HEADER END     ===============\0")
            + _chunk(b"@SFV", 3, seek) + _chunk(b"@SFV", 2, b"#METADATA END   ===============\0")
            + b"".join(_chunk(b"@SFV", 0, packet, padding=index % 3) for index, packet in enumerate(packets))
            + _chunk(b"@SFV", 2, b"#CONTENTS END   ===============\0") + extra)

    def directory(size):
        return _chunk(b"CRID", 1, _table(
            "CRIUSF_DIR_STREAM", [("filename", 10), ("filesize", 4), ("stmid", 4), ("chno", 2)],
            [{"filename": "synthetic.usm", "filesize": size, "stmid": 0, "chno": 0xFFFF},
             {"filename": "synthetic.avi", "filesize": sum(map(len, packets)), "stmid": 0x40534656, "chno": 0}]))
    size = len(directory(0)) + len(body)
    return directory(size + file_size_delta) + body


def _masked(packets):
    """The CRI USM video mask leaves the first 0x40 bytes of a packet clear; any mask hides the later start codes."""
    return [packet[:0x40] + bytes(byte ^ 0xA5 for byte in packet[0x40:]) for packet in packets]


# ---------------------------------------------------------------------- synthetic logos
def btx(name, width, height, color):
    data_offset = 64 if len(name) < 16 else 80
    header = bytearray(data_offset)
    header[:4] = b"btx\0"
    struct.pack_into("<HH", header, 8, width, height)
    header[16] = 13
    struct.pack_into("<I8xI", header, 24, data_offset, 48)
    header[48:48 + len(name)] = name.encode()
    return bytes(header) + solid_bc7(*color) * ((width // 4) * (height // 4))


def ui_monitor_pac(logos=None):
    logos = {name: btx(name, 16 if name.endswith("_b") else 8, 4, (index * 32 + 1, 65, 97))
             for index, name in enumerate(assets.LOGO_NAMES)} if logos is None else logos
    inner = arc("texture.pac", [("tex", name, 0, raw) for name, raw in logos.items()])
    return arc("ui_monitor.pac", [("bin", "texture.pac", 0, inner)])


class SyntheticMovieTests(unittest.TestCase):
    def test_reads_size_frames_rate_and_codec_from_the_crid_container(self):
        raw = usm()
        record = assets.read_monitor_movie(raw, "monitor_001.usm")
        self.assertEqual({key: record[key] for key in ("file", "movie", "strip", "width", "height", "frames", "fps",
                                                       "frameRate", "durationSeconds", "codec", "mpegCodec",
                                                       "alphaType", "audio", "encrypted", "sequenceHeaders")},
                         {"file": "monitor_001.usm", "movie": 1, "strip": None, "width": 32, "height": 32, "frames": 3,
                          "fps": 30.0, "frameRate": [30000, 1000], "durationSeconds": 0.1, "codec": "SofdecPrime",
                          "mpegCodec": 1, "alphaType": 0, "audio": False, "encrypted": False, "sequenceHeaders": 1})
        self.assertEqual((record["bytes"], record["sha256"]), (len(raw), hashlib.sha256(raw).hexdigest()))
        self.assertEqual(record["innerNames"], ["synthetic.usm", "synthetic.avi"])
        self.assertEqual(record["videoBytes"], sum(map(len, _packets(3))))
        strip = assets.read_monitor_movie(raw, "monitor_053_b.usm")
        self.assertEqual((strip["movie"], strip["strip"]), (53, "b"))

    def test_refuses_anything_but_a_clear_sofdecprime_video_only_usm(self):
        packets = _packets(3)
        layout = "clear MPEG-1 picture layout"
        other_stream = "stream other than one video stream"
        sequence = "sequence header differs from VIDEO_HDRINFO"
        # Each case must be refused for its own reason, not by an earlier, unrelated check.
        cases = {
            "codec": (usm(codec=2), r"not SofdecPrime \(mpeg_codec 2\)"),
            "alpha type": (usm(alpha=1), r"alpha channel \(alpha_type 1\)"),
            "alpha stream": (usm(extra=_chunk(b"@ALP", 0, packets[0])), other_stream + r" \(@ALP channel 0\)"),
            "audio stream": (usm(extra=_chunk(b"@SFA", 0, b"\x80\0" + bytes(64))),
                             other_stream + r" \(@SFA channel 0\)"),
            "second video channel": (usm(extra=_chunk(b"@SFV", 0, packets[0], channel=1)),
                                     other_stream + r" \(@SFV channel 1\)"),
            "masked packets": (usm(packets=_masked(packets)), layout),
            "frame count": (usm(header_frames=4), "3 video packets for 4 frames"),
            "header size": (usm(width=48), sequence),
            "header rate": (usm(rate=(25, 1)), sequence),
            "file size": (usm(file_size_delta=1), "CRID directory does not describe"),
            "trailing byte": (usm() + b"\0", "ends inside a chunk header"),
            "truncated": (usm()[:-1], "invalid chunk"),
            "not usm": (b"RIFF" + usm()[4:], "not a CRI USM"),
            "missing slice": (usm(packets=[packets[0], packets[1].replace(b"\0\0\1\2", b"\x55" * 4), packets[2]]),
                              layout),
            "two pictures": (usm(packets=[packets[0] + b"\0\0\1\0\0\x0f\xff\xf8", packets[1], packets[2]]), layout),
            "early end code": (usm(packets=[packets[0] + b"\0\0\1\xb7", packets[1], packets[2]]), layout),
        }
        for label, (raw, reason) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ValueError, reason):
                assets.read_monitor_movie(raw, "monitor_001.usm")
        for name in ("monitor_1.usm", "monitor_001_B.usm", "monitor_001_bb.usm", "movie_001.usm",
                     "monitor_001.usm.part"):
            with self.subTest(name), self.assertRaises(ValueError):
                assets.read_monitor_movie(usm(), name)
        with self.assertRaises(ValueError):
            assets.read_monitor_movie(bytearray(usm()), "monitor_001.usm")

    def test_copy_is_byte_identical_with_a_receipt_and_refused_files_write_nothing(self):
        raw = usm()
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory, "in"), Path(directory, "out")
            source.mkdir()
            (source / "monitor_002.usm").write_bytes(raw)
            record = assets.copy_monitor_movie(source / "monitor_002.usm", target)
            self.assertEqual((target / "monitor_002.usm").read_bytes(), raw)
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(record["receipt"], {"sourceSha256": digest, "copySha256": digest, "bytes": len(raw)})
            self.assertEqual(sorted(path.name for path in target.iterdir()), ["monitor_002.usm"])
            (source / "monitor_003.usm").write_bytes(usm(codec=0))
            with self.assertRaises(ValueError):
                assets.copy_monitor_movie(source / "monitor_003.usm", target)
            os.symlink(source / "monitor_002.usm", source / "monitor_004.usm")
            with self.assertRaises(ValueError):
                assets.copy_monitor_movie(source / "monitor_004.usm", target)
            (source / "monitor_005.usm").mkdir()  # a folder with a movie's name: refused as a ValueError
            with self.assertRaisesRegex(ValueError, "not a regular file"):
                assets.copy_monitor_movie(source / "monitor_005.usm", target)
            self.assertEqual(sorted(path.name for path in target.iterdir()), ["monitor_002.usm"])
            # Copying onto the original (same folder, or a hard link of it) is refused and leaves the source alone.
            before = os.stat(source / "monitor_002.usm")
            with self.assertRaisesRegex(ValueError, "apart from the original"):
                assets.copy_monitor_movie(source / "monitor_002.usm", source)
            linked = Path(directory, "linked")
            linked.mkdir()
            os.link(source / "monitor_002.usm", linked / "monitor_002.usm")
            with self.assertRaisesRegex(ValueError, "apart from the original"):
                assets.copy_monitor_movie(source / "monitor_002.usm", linked)
            self.assertEqual(sorted(path.name for path in linked.iterdir()), ["monitor_002.usm"])
            after = os.stat(source / "monitor_002.usm")
            self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
            self.assertEqual((source / "monitor_002.usm").read_bytes(), raw)
            self.assertEqual(sorted(path.name for path in source.iterdir()),
                             ["monitor_002.usm", "monitor_003.usm", "monitor_004.usm", "monitor_005.usm"])


class SyntheticLogoTests(unittest.TestCase):
    def test_decodes_each_logo_at_its_stored_size_and_stores_lossless_png(self):
        logos = assets.read_monitor_logos(ui_monitor_pac())
        self.assertEqual(list(logos), sorted(assets.LOGO_NAMES))
        for index, name in enumerate(assets.LOGO_NAMES):
            logo = logos[name]
            width = 16 if name.endswith("_b") else 8
            self.assertEqual((logo["width"], logo["height"], logo["selector"], logo["strip"]),
                             (width, 4, index // 2 + 3, "b" if name.endswith("_b") else None))
            self.assertEqual(logo["rgba"], bytes((index * 32 + 1, 65, 97, 255)) * (width * 4))
            self.assertEqual(logo["rgbaSha256"], hashlib.sha256(logo["rgba"]).hexdigest())
        with tempfile.TemporaryDirectory() as directory:
            records = assets.write_monitor_logo_pngs(logos, directory)
            for name, record in records.items():
                self.assertNotIn("rgba", record)
                self.assertEqual(record["file"], "logo/%s.png" % name)
                path = Path(directory, name + ".png")
                self.assertEqual(record["pngSha256"], hashlib.sha256(path.read_bytes()).hexdigest())
                with Image.open(path) as image:
                    self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGBA", (logos[name]["width"], 4)))
                    self.assertEqual(image.tobytes(), logos[name]["rgba"])

    def test_refuses_other_archives_and_textures(self):
        names = assets.LOGO_NAMES
        good = {name: btx(name, 8, 4, (1, 1, 1)) for name in names}
        reserved = bytearray(good[names[0]])
        reserved[64] = 0
        mipped = bytearray(good[names[0]])
        mipped[18] = 1
        renamed = btx("monitor_logo_09", 8, 4, (1, 1, 1))
        exact = "must hold exactly monitor_logo_00..03"
        cases = {
            "missing logo": ({name: good[name] for name in names[1:]}, exact),
            "extra entry": ({**good, "monitor_logo_04": btx("monitor_logo_04", 8, 4, (1, 1, 1))}, exact),
            "reserved block": ({**good, names[0]: bytes(reserved)}, "1 reserved-mode BC7 blocks"),
            "mip chain": ({**good, names[0]: bytes(mipped)}, "not a single-level 2D BC7"),
            "name": ({**good, names[0]: renamed}, "invalid offsets, payload length or name"),
            "payload length": ({**good, names[0]: good[names[0]] + bytes(16)}, "invalid offsets, payload length"),
        }
        for label, (logos, reason) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ValueError, reason):
                assets.read_monitor_logos(ui_monitor_pac(logos))
        for raw in (b"", b"cmp\0" + bytes(64), arc("ui_monitor.pac", [("bin", "other.pac", 0, b"x")])):
            with self.assertRaises(ValueError):
                assets.read_monitor_logos(raw)


class MonitorRuleTests(unittest.TestCase):
    def test_selector_mapping_and_stage_naming(self):
        rules = assets.monitor_rules()
        self.assertEqual(rules["opcode"], 114)
        self.assertEqual(rules["materialPrefix"], "monitor_")
        self.assertEqual({key: rule["mode"] for key, rule in rules["selectors"].items()},
                         {"0": "own", "1": "global", "2": "movie", **{str(key): "logo" for key in range(3, 10)}})
        self.assertIn("monitor_rtt", rules["selectors"]["2"]["source"])
        self.assertEqual([rules["selectors"][str(key)]["logo"] for key in range(3, 10)],
                         ["monitor_logo_%02d" % index for index in range(7)])
        self.assertEqual(rules["visibleStages"], ["st001", "st004", "st005", "st006", "st007", "st018", "st101"])
        self.assertEqual(rules["stages"]["st006"], {"strip": "b", "movieFile": "movie/monitor_%03d_b.usm",
                                                    "logoName": "monitor_logo_%02d_b"})
        self.assertEqual(rules["stages"]["st001"], {"strip": None, "movieFile": "movie/monitor_%03d.usm",
                                                    "logoName": "monitor_logo_%02d"})
        rules["selectors"]["0"]["mode"] = "changed"
        self.assertEqual(assets.MONITOR_RULES["selectors"]["0"]["mode"], "own")


class SyntheticManifestTests(unittest.TestCase):
    def test_build_writes_copies_pngs_and_manifest_after_checking_everything(self):
        with tempfile.TemporaryDirectory() as directory:
            movies, out = Path(directory, "movie-in"), Path(directory, "out")
            movies.mkdir()
            (movies / "monitor_001.usm").write_bytes(usm())
            (movies / "monitor_001_b.usm").write_bytes(usm())
            (movies / "notes.txt").write_bytes(b"ignored")
            pac = Path(directory, "ui_monitor.pac")
            pac.write_bytes(ui_monitor_pac())
            manifest = assets.build_monitor_assets(movies, pac, out)
            self.assertEqual(json.loads((out / assets.MANIFEST_NAME).read_text(encoding="utf-8")), manifest)
            self.assertEqual(manifest["schema"], "sifac-monitor-assets/1")
            self.assertEqual(list(manifest["movies"]), ["001"])
            files = manifest["movies"]["001"]["files"]
            self.assertEqual([(entry["file"], entry["path"], entry["strip"]) for entry in files],
                             [("monitor_001.usm", "movie/monitor_001.usm", None),
                              ("monitor_001_b.usm", "movie/monitor_001_b.usm", "b")])
            for entry in files:
                self.assertEqual((out / entry["path"]).read_bytes(), (movies / entry["file"]).read_bytes())
                self.assertEqual(entry["receipt"]["copySha256"], entry["sha256"])
            self.assertEqual(manifest["sameBytes"], [["monitor_001.usm", "monitor_001_b.usm"]])
            self.assertEqual(sorted(manifest["logos"]), sorted(assets.LOGO_NAMES))
            self.assertEqual(manifest["absentLogos"], ["monitor_logo_04", "monitor_logo_05", "monitor_logo_06"])
            self.assertEqual(manifest["uiMonitorPac"]["sha256"], hashlib.sha256(pac.read_bytes()).hexdigest())
            self.assertEqual(manifest["monitor"], assets.MONITOR_RULES)
            self.assertTrue(all((out / record["file"]).is_file() for record in manifest["logos"].values()))

            (movies / "monitor_002.usm").write_bytes(usm(alpha=1))
            refused = Path(directory, "refused")
            with self.assertRaises(ValueError):
                assets.build_monitor_assets(movies, pac, refused)
            self.assertFalse(refused.exists())
            (movies / "monitor_002.usm").unlink()
            (movies / "monitor_002.usm").mkdir()
            with self.assertRaisesRegex(ValueError, "not a regular file"):
                assets.build_monitor_assets(movies, pac, refused)
            self.assertFalse(refused.exists())
            (movies / "monitor_002.usm").rmdir()
            (movies / "monitor_2.usm").write_bytes(usm())
            with self.assertRaises(ValueError):
                assets.build_monitor_assets(movies, pac, refused)
            self.assertFalse(refused.exists())


@unittest.skipUnless(MOVIE_DIR, "Set SIFAC_TEST_MONITOR_MOVIE_DIR to the original movie folder.")
class OriginalMovieTests(unittest.TestCase):
    def test_every_original_monitor_movie_is_a_clear_sofdecprime_usm(self):
        names = sorted(name for name in os.listdir(MOVIE_DIR) if name.startswith("monitor_") and name.endswith(".usm"))
        self.assertEqual(names, sorted(ORIGINAL_MOVIES))
        for name in names:
            with self.subTest(name):
                raw = Path(MOVIE_DIR, name).read_bytes()
                record = assets.read_monitor_movie(raw, name)
                self.assertEqual((record["width"], record["height"], record["frames"]), ORIGINAL_MOVIES[name])
                self.assertEqual((record["fps"], record["frameRate"], record["mpegCodec"], record["alphaType"]),
                                 (30.0, [30000, 1000], 1, 0))
        smallest = min(names, key=lambda name: Path(MOVIE_DIR, name).stat().st_size)
        with tempfile.TemporaryDirectory() as directory:
            record = assets.copy_monitor_movie(Path(MOVIE_DIR, smallest), directory)
            self.assertEqual(Path(directory, smallest).read_bytes(), Path(MOVIE_DIR, smallest).read_bytes())
            self.assertEqual(record["receipt"]["copySha256"], record["receipt"]["sourceSha256"])


@unittest.skipUnless(UI_MONITOR_PAC, "Set SIFAC_TEST_UI_MONITOR_PAC to the original ui_monitor.pac.")
class OriginalLogoTests(unittest.TestCase):
    def test_original_logos_decode_at_stored_size_like_the_stage_texture_reader(self):
        pac = Path(UI_MONITOR_PAC).read_bytes()
        logos = assets.read_monitor_logos(pac)
        self.assertEqual(sorted(logos), sorted(assets.LOGO_NAMES))
        raws = assets._logo_entries(pac)
        for name, logo in logos.items():
            with self.subTest(name):
                size = (1920, 120) if name.endswith("_b") else (1280, 720)
                self.assertEqual((logo["width"], logo["height"]), size)
                # The stage texture reader decodes BC7 through a DDS header: the same texels.
                png = sifac_stage_source._decode_texture(raws[name], *size, None, None)
                with Image.open(BytesIO(png)) as image:
                    self.assertEqual(image.convert("RGBA").tobytes(), logo["rgba"])
        with tempfile.TemporaryDirectory() as directory:
            for name, record in assets.write_monitor_logo_pngs(logos, directory).items():
                with Image.open(Path(directory, name + ".png")) as image:
                    self.assertEqual((image.mode, image.size), ("RGBA", (record["width"], record["height"])))
                    self.assertEqual(image.tobytes(), logos[name]["rgba"])


@unittest.skipUnless(MOVIE_DIR and UI_MONITOR_PAC,
                     "Set SIFAC_TEST_MONITOR_MOVIE_DIR and SIFAC_TEST_UI_MONITOR_PAC for the original manifest.")
class OriginalManifestTests(unittest.TestCase):
    def test_original_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = assets.build_monitor_assets(MOVIE_DIR, UI_MONITOR_PAC, directory)
            self.assertEqual(sorted(manifest["movies"]),
                             sorted("%03d" % number for number in (*_ORIGINAL_NUMBERS, 8, 9)))
            files = {entry["file"]: entry for movie in manifest["movies"].values() for entry in movie["files"]}
            self.assertEqual(sorted(files), sorted(ORIGINAL_MOVIES))
            for name, entry in files.items():
                self.assertEqual(Path(directory, entry["path"]).read_bytes(), Path(MOVIE_DIR, name).read_bytes())
            # Stage 6 shows the _b movie and _b logos: the same 1920x120 strip.
            strips = {(entry["width"], entry["height"]) for entry in files.values() if entry["strip"] == "b"}
            logos = {(logo["width"], logo["height"]) for logo in manifest["logos"].values() if logo["strip"] == "b"}
            self.assertEqual(strips, {(1920, 120)})
            self.assertEqual(logos, strips)
            self.assertEqual(manifest["sameBytes"], [["monitor_%03d_b.usm" % number for number in range(1, 8)]])
            self.assertEqual(manifest["absentLogos"], ["monitor_logo_04", "monitor_logo_05", "monitor_logo_06"])


if __name__ == "__main__":
    unittest.main()
