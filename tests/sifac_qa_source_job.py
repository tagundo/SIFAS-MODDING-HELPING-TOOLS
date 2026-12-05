"""Stage verified song 0540 source fixtures on a trusted Linux QA runner.

Run with SIFAC_ORIGINAL_URL in the environment and an installed libarchive,
Orbis CLI 0.6, and noesis-llsifac tools directory. The optional GigaFile key
comes from SIFAC_ORIGINAL_PASSWORD. The destination is private runner storage.
"""

import argparse
import ctypes as ct
from ctypes.util import find_library
import hashlib
from http.cookiejar import CookieJar
from importlib import import_module
import json
import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener
import zlib


_CHUNK = 1 << 20
_BASE_SIZE = 11_341_529_088
_UPLOAD_SIZE = 23_944_675_569
_BASE_PREFIX_HASH = "d303c40d95f9af8146e652486d62e2a09dcf0aee2acdbcdc24aa6047b0fc502a"
_DLC_SIZE = 4_456_448
_DLC_HASH = "ffab89eed51625dde6d25515d3e1023f9b2d40e227f7e32903c0918295ef001c"
_COMMON_SHADER_TEXTURES = "shader/common_shader_tex.pac"
_BASE_WINDOWS = ((0, 64 << 20), (0x74140000, 0x74E40000),
                 (0xDD600000, 0xDF200000), (0x126800000, 0x127800000),
                 (0x199202000, 0x19921C000), (0x1DE400000, 0x1DF000000))
_BASE_FILES = {
    "chr/c09/c09.pac": "aea94cb1896cec9688ddf4d5180b717a8df3c3322affe5d573073c8d4bbcfcbd",
    "common/common.pac": "3f5a0acd361dbe527849f496bdfd056a998e5a5417e63bf432ff03f2beefa02b",
    "live/0540/0540.pac": "ce1b1d7ea414e88ddda72e0dd899a2b76adea26f5c7680ff83ffe4802b6c594b",
    "live/0540/c09_0540.pac": "95a4fc4712243c0956d2c86d79b6eb7ed6be19bdf3cf7cf859878f11c32ee857",
    _COMMON_SHADER_TEXTURES: "b62e011d91827affeaeb325300c821c65e6962c9bbccaac4dde4032a3a4e7e1e",
    "stage/st001.pac": "6e91e404dc79d4eed647ce60f213542cf25b9bf67639525285c90e3b1c6f9a79",
}
# These sectors extend the existing 0xDD600000 window and retain the separate
# common-texture extent. Both finish below the default capture's high-water mark.
_PARTICLE_WINDOWS = ((0xDF200000, 0xDFFD0000), (0xDFFDD000, 0xE0226000))
_PARTICLE_DEFINITIONS = "effect/ef.pac"
_PARTICLE_TEXTURES = "effect/ef_common.pac"
_PARTICLE_BASE_FILES = {
    _PARTICLE_DEFINITIONS: "b991e6d7c7eac8988d9e573fb86009fed14247de9142b4d43ad697197d2d00fa",
    _PARTICLE_TEXTURES: "8219a68353ecadf3ce7e63aad0591c6600efc81c3aae478523395dabc398664a",
}
_CRACKER_ARCHIVE = "ef_005_cracker.efxa"
_CRACKER_ARCHIVE_IDENTITY = (14_976, "f47273709fff6c2c3138b2f2276d304c6636b80869ec1364ea25026feea9e0cf")
_CRACKER_EFFECT = "ef_005_cracker.efx"
_PARTICLE_FILES = {
    _CRACKER_EFFECT: (14_624, "c65b678d2152b652adb09cdff3d0b96dc2d99d43dd54eaab14eceaaf9b298c19"),
    "ef_00_colchip.btx": (1_424, "c50296ce144bd5d75cc460245d24bf00ec540c167590d5e13d5ed08d1b79230b"),
    "ef_00_kamihubuki01_alp.btx": (87_120, "7a56dcb18f3a965ff76c99b94cb25678bb0669d7d32e411e2325acb40a757330"),
}
_AUDIO_FILE = "MUSIC_0540.awb"
_AUDIO_HASH = "7af1ae4c4898d2a046d2320dc1aff436fc722ba2da8ab0ea7aacec3f3b4a0627"
_BASE_NAME = re.compile(r"^JP0082-CUSA24620_00-LLSIFACHM0000000-A0100-V0100-.+\.part1\.rar$", re.I)
_SHOW_FILES = {
    "scene_0540_000_default.btlb": "4cd981d4e7061c40285b08955ea05cf86aa9a473b456f0bd093356eace11d61f",
    "scene_chara_0540_00.btlb": "6d21a189537c88e68a252b9216eac58b0eb76a05477372473ff30dc58fbef250",
    "scene_stage_0540_00.btlb": "f919602e78553289af294cd9116e8cd4c63b9bef365ba318120f2c73dcc4765e",
    "score_0540_lyrics_mahoutukaihazime.btlb": "a30baac897e1a5f5340a3fa846e9683baf5df6a228b8a27ce8a32f80e07c743d",
}
_PROP_FILES = {
    "acc_09_nico_003_mic.bmarc": "9dfae13e2502f2dcc1c751ee88d55e56d8f7da649fc9e9fccb93c7ca75aee6f1",
    "dynamics_data_c09_nico_a003": "eb4b8a65447e049d0f088299f007a8b735c771efd1c0d52239b1ba7d8f07aeae",
    "fur_col_v01.btx": "6ba934227e9b59e0574921e4159058c5783fe4c7dc38b36a06400cb07c6ecb78",
    "fur_noise.btx": "333c1433e19cd9413494f69c0f57d0a07b7db9771cbf33088524d6c27814feef",
    "fur_sdw_v01.btx": "a01efd3e3819e8f1abb70459cf70642c11977fb0dfbd025537f905afb16709a9",
    "nico_mic_col.btx": "a97e886b1ce6da92d38c1c21b6f03c867c25566ba92a95957a3482863970d8df",
    "nico_mic_sdw.btx": "88c00eb48e19f4f08925f908d1c910ac324ec0015fb56ec1ea3e403342961bef",
}


class Archive:
    """Read forward through libarchive's ordinary streaming ZIP and RAR APIs."""

    def __init__(self, read, formats):
        library = find_library("archive")
        if not library:
            raise ValueError("The runner requires libarchive with ZIP and RAR support.")
        lib = ct.CDLL(library)
        ptr = ct.c_void_p
        callback = ct.CFUNCTYPE(ct.c_ssize_t, ptr, ptr, ct.POINTER(ptr))

        def function(name, result, *args):
            fn = getattr(lib, "archive_" + name)
            fn.restype, fn.argtypes = result, args
            return fn

        self.close_handle = function("read_free", ct.c_int, ptr)
        self.next = function("read_next_header", ct.c_int, ptr, ct.POINTER(ptr))
        self.data = function("read_data", ct.c_ssize_t, ptr, ptr, ct.c_size_t)
        self.skip_entry = function("read_data_skip", ct.c_int, ptr)
        self.name = function("entry_pathname", ct.c_char_p, ptr)
        self.size = function("entry_size", ct.c_int64, ptr)
        self.encrypted = function("entry_is_encrypted", ct.c_int, ptr)
        handle = self.handle = function("read_new", ptr)()
        if not handle:
            raise ValueError("Could not initialize the source archive reader.")
        self.input, self.output = ct.create_string_buffer(_CHUNK), ct.create_string_buffer(_CHUNK)

        @callback
        def fill(_archive, _client, result):
            try:
                chunk = read(_CHUNK)
                ct.memmove(self.input, chunk, len(chunk))
                result[0] = ct.addressof(self.input)
                return len(chunk)
            except (OSError, ValueError):
                return -1

        self.fill = fill
        try:
            self.check(function("read_support_filter_none", ct.c_int, ptr)(handle))
            for fmt in formats:
                self.check(function(f"read_support_format_{fmt}", ct.c_int, ptr)(handle))
            self.check(function("read_open", ct.c_int, ptr, ptr, ptr, callback, ptr)(
                handle, None, None, fill, None))
        except BaseException:
            self.close_handle(handle)
            raise

    @staticmethod
    def check(value):
        if value < 0:
            raise OSError("The original source archive could not be read to the selected boundary.")
        return value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close_handle(self.handle)

    def entries(self):
        entry = ct.c_void_p()
        while self.check(self.next(self.handle, ct.byref(entry))) != 1:
            yield ((self.name(entry) or b"").decode("utf-8", "replace"),
                   self.size(entry), self.encrypted(entry) > 0)

    def read(self, n):
        count = self.check(self.data(self.handle, self.output, min(n, _CHUNK)))
        return self.output[:count]

    def skip(self):
        self.check(self.skip_entry(self.handle))


def _download():
    supplied = urlsplit(os.environ.get("SIFAC_ORIGINAL_URL", ""))
    host = supplied.hostname or ""
    key = supplied.path.strip("/")
    if (supplied.scheme != "https" or not host.endswith(".gigafile.nu") or supplied.username or
            supplied.port not in (None, 443) or not re.fullmatch(r"\d{4}-[a-zA-Z0-9]+", key)):
        raise ValueError("Set SIFAC_ORIGINAL_URL to the original GigaFile landing page.")
    origin = f"https://{host}"
    landing = f"{origin}/{key}"
    browser = build_opener(HTTPCookieProcessor(CookieJar()))
    with browser.open(landing, timeout=45):
        pass
    params = {"file": key, "dlnotify": "0"}
    if password := os.environ.get("SIFAC_ORIGINAL_PASSWORD"):
        params["dlkey"] = password
    response = browser.open(Request(f"{origin}/download.php?{urlencode(params)}", headers={
        "Referer": landing, "Accept-Encoding": "identity",
    }), timeout=120)
    if response.status != 200 or response.headers.get("Content-Length") != str(_UPLOAD_SIZE):
        response.close()
        raise ValueError("The original archive response does not match the verified upload size.")
    return response


def _read_extent(read, count):
    chunk = read(count)
    if not chunk or len(chunk) > count:
        raise OSError("The original package stream stopped before the requested boundary.")
    return chunk


def capture_base(read, path, *, windows=_BASE_WINDOWS, size=_BASE_SIZE, prefix_hash=_BASE_PREFIX_HASH):
    """Retain only ordered physical windows from the monotonic package stream."""
    cursor, report_at = 0, 512 << 20
    prefix = hashlib.sha256()
    with path.open("xb", buffering=0) as output:
        output.truncate(size)
        for start, end in windows:
            while cursor < start:
                cursor += len(_read_extent(read, min(_CHUNK, start - cursor)))
                if cursor >= report_at:
                    print(f"Original base package {cursor >> 20} MiB processed.", flush=True)
                    report_at += 512 << 20
            output.seek(start)
            while cursor < end:
                data = _read_extent(read, min(_CHUNK, end - cursor))
                output.write(data)
                cursor += len(data)
                if start == 0:
                    prefix.update(data)
            if start == 0 and prefix.hexdigest() != prefix_hash:
                raise ValueError("The original base package prefix has a different digest.")
        os.fsync(output.fileno())


def _collect_package_stream(response, base, dlc, *, windows=_BASE_WINDOWS):
    with Archive(response.read, ("zip_streamable",)) as outer:
        for name, _, encrypted in outer.entries():
            if encrypted:
                raise ValueError("A required archive is encrypted outside the supported download flow.")
            if "+[DLC]" in name and name.casefold().endswith(".rar") and not dlc.exists():
                with Archive(outer.read, ("rar5", "rar")) as addon:
                    for member, size, locked in addon.entries():
                        if not member.endswith("-LLSIFACHMMUS0068.pkg"):
                            addon.skip()
                            continue
                        if size != _DLC_SIZE or locked:
                            raise ValueError("The original song audio package identity differs.")
                        with dlc.open("xb") as output:
                            while chunk := addon.read(_CHUNK):
                                output.write(chunk)
                        _verify_file(dlc, _DLC_HASH)
                        break
            if _BASE_NAME.fullmatch(name):
                if not dlc.is_file():
                    raise ValueError("The verified song audio package was absent before the base archive.")
                with Archive(outer.read, ("rar5", "rar")) as source:
                    for member, size, locked in source.entries():
                        if size == _BASE_SIZE and member.casefold().endswith(".pkg") and not locked:
                            capture_base(source.read, base, windows=windows)
                            return
                        source.skip()
            outer.skip()
    raise ValueError("The original upload does not contain the verified base and song audio packages.")


def _verify_file(path, expected):
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != expected:
        raise ValueError(f"Selected source digest differs for {path.name}.")


def _orbis_extract(orbis, package, destination, checks):
    selection = [option for name in checks for option in ("--path", name)]
    environment = {key: value for key, value in os.environ.items() if not key.startswith("SIFAC_ORIGINAL_")}
    for action, extra in (("verify", []), ("extract", ["-o", str(destination)])):
        result = subprocess.run([orbis, action, str(package), *extra, *selection],
                                env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if result.returncode:
            raise ValueError(f"Orbis {action} failed for the selected {package.stem} members.")
    for name, digest in checks.items():
        _verify_file(destination / name, digest)


def _arc(data, decoder, *, selected=None):
    if data[:4] == b"cmp\0":
        packed, size = struct.unpack_from("<II", data, 8)
        if len(data) < 21 or packed > len(data) - 16 or not 0 < size <= 128 << 20:
            raise ValueError("Invalid bounds for the original compressed PAC.")
        if data[4:8].lower() == b"zlib":
            data = zlib.decompressobj().decompress(data[16:16 + packed], size + 1)
        else:
            if data[4:8].lower() != b"lzma" or struct.unpack_from("<I", data, 17)[0] > 128 << 20:
                raise ValueError("Unsupported compression in the original PAC.")
            data = decoder.decompress_cmp(data)
        if len(data) != size:
            raise ValueError("The original PAC did not decompress to its declared size.")
    if len(data) < 48 or data[:4] != b"ARC\0" or struct.unpack_from("<I", data, 8)[0] > 4096:
        raise ValueError("Invalid original SIFAC PAC.")
    names, result = set(), {}
    for entry in decoder.parse_arc(data):
        name = entry.name.casefold()
        if name in names or not 0 <= entry.offset <= len(data) or not 0 <= entry.size <= len(data) - entry.offset:
            raise ValueError("Invalid member bounds in the original SIFAC PAC.")
        names.add(name)
        if selected is None or name in selected:
            result[name] = data[entry.offset:entry.offset + entry.size]
    return result


def _particle_members(extracted, decoder):
    with (extracted / _PARTICLE_DEFINITIONS).open("rb") as source, mmap.mmap(
            source.fileno(), 0, access=mmap.ACCESS_READ) as archive:
        cracker = _arc(archive, decoder, selected={_CRACKER_ARCHIVE})[_CRACKER_ARCHIVE]
    identity = (len(cracker), hashlib.sha256(cracker).hexdigest())
    if identity != _CRACKER_ARCHIVE_IDENTITY:
        raise ValueError("The original stage cracker archive identity differs.")
    effect = _arc(cracker, decoder, selected={_CRACKER_EFFECT})[_CRACKER_EFFECT]
    textures = set(_PARTICLE_FILES) - {_CRACKER_EFFECT}
    with (extracted / _PARTICLE_TEXTURES).open("rb") as source, mmap.mmap(
            source.fileno(), 0, access=mmap.ACCESS_READ) as archive:
        images = _arc(archive, decoder, selected=textures)
    return {_CRACKER_EFFECT: effect, **{name: images[name] for name in textures}}


def stage_files(extracted, destination, decoder, *, include_stage_particles=False):
    """Publish only the identity-checked fixture components from verified packages."""
    files = {}

    def add(name, data, expected, *, size=None):
        if size is not None and len(data) != size:
            raise ValueError(f"Original source member size differs for {name}.")
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            raise ValueError(f"Original source member digest differs for {name}.")
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as file:
            file.write(data)
        files[name] = {"bytes": len(data), "sha256": digest}

    def root_member(name):
        return (extracted / name).read_bytes()

    add(_AUDIO_FILE, root_member(_AUDIO_FILE), _AUDIO_HASH)
    add("stage/st001.pac", root_member("stage/st001.pac"), _BASE_FILES["stage/st001.pac"])
    add(_COMMON_SHADER_TEXTURES, root_member(_COMMON_SHADER_TEXTURES), _BASE_FILES[_COMMON_SHADER_TEXTURES])
    song = _arc(root_member("live/0540/0540.pac"), decoder)
    add("score.pac", song["score.pac"], "4a649d0e3246a21339dbcf1eee9c11a666043544d145d8c0c2df8b38255651a8")
    show = _arc(song["timeline.pac"], decoder)
    for name, digest in _SHOW_FILES.items():
        add(name, show[name], digest)
    scene = _arc(song["scene.pac"], decoder)
    add("camera_anim_0540_00_main.bscam", scene["camera_anim_0540_00_main.bscam"],
        "8d507acbe138a0192c03f40b2b3d03702888d4be10cd0a322373c290dddd10c6")
    motion = _arc(root_member("live/0540/c09_0540.pac"), decoder)
    add("mot_09_nico_0540_MTH.bmarc", motion["mot_09_nico_0540_mth.bmarc"],
        "ed2bc8b25ab36fafbeffd1d2913fe888dc50be81f98bb356c081f0bb5cc7ca12")
    nico_path = "chr/c09/c09.pac"
    nico_raw = root_member(nico_path)
    add("Nico/c09.pac", nico_raw, _BASE_FILES[nico_path])
    nico = _arc(nico_raw, decoder)
    add("mod_09_nico.bmarc", _arc(nico["model.pac"], decoder)["mod_09_nico.bmarc"],
        "74bf15e856b9785eff1d4e702120e6a4627b312e15d343d5dd3e8315fa9be378")
    prop = _arc(_arc(nico["accessory.pac"], decoder)["acc_003.pac"], decoder)
    for name, digest in _PROP_FILES.items():
        add(f"Nico/accessory/acc_003/{name}", prop[name], digest)
    common_raw = root_member("common/common.pac")
    add("common/common.pac", common_raw, _BASE_FILES["common/common.pac"])
    common = _arc(common_raw, decoder)
    add("common/character_params.bin", _arc(common["character_common.pac"], decoder)["character_params.bin"],
        "3b60c43d350040d8b61d00c665280615f0d38dfab331fc4a22451dc0a0c0c9e8")
    add("common/laserbeam1.btx", _arc(common["common_tex.pac"], decoder)["laserbeam1.btx"],
        "25b2cb2372482eb75d5a980abcd10831b61a805efb10c5552f8ec711456b51d9")
    if include_stage_particles:
        particles = _particle_members(extracted, decoder)
        for name, (size, digest) in _PARTICLE_FILES.items():
            add(f"effect/{name}", particles[name], digest, size=size)
    return {"version": 1, "songId": 540, "files": files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--tools-dir", type=Path, required=True)
    parser.add_argument("--orbis", default="orbis")
    parser.add_argument("--include-stage-particles", action="store_true",
                        help="Stage the original 0540 group 5 cracker effect and its two textures.")
    args = parser.parse_args()
    sys.path.insert(0, str(args.tools_dir.resolve()))
    decoder = import_module("sifac_native")
    destination = args.destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose an unused private destination for the source fixture.")
    os.umask(0o077)
    destination.parent.mkdir(parents=True, exist_ok=True)
    windows, checks = _BASE_WINDOWS, _BASE_FILES
    if args.include_stage_particles:
        windows = sorted((*windows, *_PARTICLE_WINDOWS))
        checks = {**checks, **_PARTICLE_BASE_FILES}
    with TemporaryDirectory(prefix=".sifac-source-", dir=destination.parent) as work:
        scratch = Path(work)
        base, dlc, extracted, fixture = (scratch / name for name in ("base.pkg", "audio.pkg", "extracted", "fixture"))
        with _download() as response:
            _collect_package_stream(response, base, dlc, windows=windows)
        _orbis_extract(args.orbis, base, extracted, checks)
        _orbis_extract(args.orbis, dlc, extracted, {_AUDIO_FILE: _AUDIO_HASH})
        receipt = stage_files(extracted, fixture, decoder, include_stage_particles=args.include_stage_particles)
        (fixture / "source-receipt.json").write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
        if destination.exists() or destination.is_symlink():
            raise ValueError("The private destination appeared during extraction.")
        fixture.rename(destination)
    print(f"Verified {len(receipt['files'])} original source components for song 0540.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ImportError, KeyError, ValueError) as error:
        # HTTP exceptions can include a protected download URL or credential.
        message = str(error) if type(error) is ValueError else "Original source preparation failed."
        raise SystemExit(message) from None
