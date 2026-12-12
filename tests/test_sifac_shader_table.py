"""Code-derived SIFAC shader table and per-material feature gate (sifac_shader_table).

Synthetic tests assemble a tiny PS4 pixel program and shader archive byte by byte. The st011 tests use the
fixture tests/fixtures/sifac_shader_table_st011.json (the table rows of the eight st011 programs and the decoded
st011 MAD, made by tests/fixtures/make_sifac_shader_table_st011.py). With SIFAC_TEST_SH_CUSTOM_PAC,
SIFAC_TEST_COMMON_SHADER_TEX_PAC and SIFAC_TEST_STAGE_PAC_DIR (plus SIFAC_TOOLS_DIR) the fixture is rebuilt from
the original files and must match.
"""
import collections
import copy
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

from webtools.core import sifac_shader_archive
from webtools.core import sifac_shader_gcn as gcn
from webtools.core import sifac_shader_table as T

FIXTURE = Path(__file__).parent / "fixtures" / "sifac_shader_table_st011.json"


# ---------------------------------------------------------------------- tiny assembler (GCN gen2 encodings)
def _s_mov_vcc_hi(literal=0):  # PS4 prologue s_mov_b32 vcc_hi, literal
    return struct.pack("<II", 0xBEEB03FF, literal)


def _v_interp_mov(vdst, attr, chan):
    return struct.pack("<I", (0b110010 << 26) | (vdst << 18) | (2 << 16) | (attr << 10) | (chan << 8) | 2)


def _s_buffer_load(op, sdst, sbase, dword_offset):
    return struct.pack("<I", (0b11000 << 27) | (op << 22) | (sdst << 15) | ((sbase // 2) << 9) | (1 << 8) | dword_offset)


def _image_sample(vdata, vaddr, srsrc, ssamp, dmask=0xF):
    return struct.pack("<II", (0b111100 << 26) | (0x20 << 18) | (dmask << 8),
                       vaddr | (vdata << 8) | ((srsrc // 4) << 16) | ((ssamp // 4) << 21))


def _vop2(op, vdst, src0, vsrc1):
    return struct.pack("<I", (op << 25) | (vdst << 17) | (vsrc1 << 9) | src0)


def _v_cmpx_gt(src0, vsrc1):
    return struct.pack("<I", (0x3E << 25) | (0x14 << 17) | (vsrc1 << 9) | src0)


def _exp_mrt0(regs):
    return struct.pack("<II", (0b111110 << 26) | (1 << 12) | (1 << 11) | 0xF,
                       regs[0] | regs[1] << 8 | regs[2] << 16 | regs[3] << 24)


_S_ENDPGM = struct.pack("<I", 0xBF810000)


def _orbshdr(buffers, constants, samplers, inputs):
    """OrbShdr block: records from +0x38, then the default value block (+0x30 bytes), then the strings; relative
    pointers count from the pointer field. A constant is (offset, size, name) or (offset, size, name, default f32s)."""
    head = bytearray(b"OrbShdr".ljust(0x38, b"\0"))
    struct.pack_into("<I", head, 0x1c, len(buffers))
    struct.pack_into("<II", head, 0x24, len(constants), len(samplers))
    head[0x2c], head[0x2d] = len(inputs), 0
    records, fixups, defaults = bytearray(), [], bytearray()
    for slot, size, nconst, first, name in buffers:
        at = len(head) + len(records)
        records += struct.pack("<6I", slot, size, 0, nconst, first, 0)
        fixups.append((at + 0x14, name))
    for offset, size, name, *default in constants:
        at = len(head) + len(records)
        index = len(defaults) // 4 if default else 0xFFFFFFFF
        if default:
            defaults += struct.pack("<%df" % len(default[0]), *default[0])
        records += struct.pack("<5I", 0, offset, size, 0, index) + bytes(0x10)
        fixups += [(at + 0x1c, name), (at + 0x20, "")]
    for slot, name in samplers:
        at = len(head) + len(records)
        records += struct.pack("<4I", 0, 0, slot, 0)
        fixups.append((at + 0xc, name))
    for semid, name, semantic in inputs:
        at = len(head) + len(records)
        records += bytes((0, 0, 0, semid)) + bytes(12)
        fixups += [(at + 8, name), (at + 0xc, semantic)]
    struct.pack_into("<I", head, 0x30, len(defaults))
    block = head + records + defaults
    for at, text in fixups:
        struct.pack_into("<I", block, at, len(block) - at)
        block += text.encode() + b"\0"
    return bytes(block)


def pixel_program(key, alpha_test, extra_constants=()):
    """A pixel program: colour = tColorMap0(uv) * v2f.Color.x + vEmissionColor.x (red), tColorMap0.gba; with
    alpha_test it also kills where vAtest.x > tColorMap0.a. ``extra_constants``: more declared constants
    (offset, size, name[, default f32s]) that the code does not read."""
    usage = [(0, 0, 0, 0), (1, 0, 8, 0), (2, 0, 12, 0)]           # T#0 s[0:7], S#0 s[8:11], CB#0 s[12:15]
    header = bytearray(0x78)
    struct.pack_into("<I", header, 0, key)
    header[0x2c:0x30] = b"Shdr"
    header[0x34] = 2                                               # pixel shader
    header[0x3f] = len(usage)
    struct.pack_into("<I", header, 0x50, 16 << 1)                  # 16 user SGPRs
    header[0x74] = 2                                               # two interpolated inputs
    header += b"".join(bytes(u) for u in usage) + struct.pack("<HH", 0, 1)
    code = (_s_mov_vcc_hi()
            + _v_interp_mov(0, 0, 0) + _v_interp_mov(1, 0, 1)      # v0, v1 = v2f.TexCoord0.xy
            + _v_interp_mov(2, 1, 0)                               # v2 = v2f.Color.x
            + _s_buffer_load(10, 16, 12, 0)                        # s[16:19] = vEmissionColor
            + _s_buffer_load(8, 20, 12, 4)                         # s20 = vAtest.x
            + _image_sample(4, 0, 0, 8)                            # v[4:7] = tColorMap0(v0, v1)
            + _vop2(8, 8, 256 + 4, 2)                              # v_mul_f32 v8, v4, v2
            + _vop2(3, 8, 16, 8)                                   # v_add_f32 v8, s16, v8
            + (_v_cmpx_gt(20, 7) if alpha_test else b"")           # kill: vAtest.x > alpha
            + _exp_mrt0((8, 5, 6, 7)) + _S_ENDPGM)
    constants = [(0, 16, "vEmissionColor"), (16, 16, "vAtest"), *extra_constants]
    meta = _orbshdr(buffers=[(0, 16 * len(constants), len(constants), 0, "__GLOBAL_CB__")],
                    constants=constants,
                    samplers=[(0, "tColorMap0")],
                    inputs=[(0, "v2f.TexCoord0", "TEXCOORD"), (1, "v2f.Color", "COLOR")])
    blob = bytes(header) + code + meta
    return blob[:4] + struct.pack("<I", len(blob)) + blob[8:]


# ---------------------------------------------------------------------- tiny ARC writer
def _pad(buf):
    buf += bytes(T._align(len(buf)) - len(buf))


def arc(name, entries):
    """ARC level: entries are (type, name, hash, payload)."""
    out = bytearray(b"ARC\0" + struct.pack("<HHII", 0x100, len(entries), len(entries), 0) + name.encode().ljust(0x20, b"\0"))
    out += bytes(4 * len(entries))
    _pad(out)
    for i, (tag, entry, digest, _) in enumerate(entries):
        out += tag.encode().ljust(4, b"\0") + struct.pack("<HHIHHI", 0, i, digest, 0, len(entry), 0) + entry.encode()
        _pad(out)
    for i, (_, _, _, payload) in enumerate(entries):
        struct.pack_into("<I", out, 0x30 + 4 * i, len(out))
        out += struct.pack("<II", len(payload), 0x20) + bytes(0x18) + payload
        _pad(out)
    return bytes(out)


def shader_archive(extra_constants=()):
    sarc = bytearray(0x108)
    struct.pack_into("<II", sarc, 0x100, 2, 0x100)                 # two variants, key mask = alpha-test bit 8
    group = arc("BlShaderGroup", [("SARC", "", 0, bytes(sarc)),
                                  ("SHP", "", 0, pixel_program(0, False, extra_constants)),
                                  ("SHP", "", 0, pixel_program(0x100, True, extra_constants))])
    archive = arc("BlShaderArchive", [("SHG", "testfx-01", 0x1234abcd, group)])
    pack = arc("testfx.pac", [("bin", "testfx", 0x99, archive)])
    return arc("sh_custom", [("bin", "testfx", 0x99, pack)])


# ---------------------------------------------------------------------- tiny MAD writer
def mad(materials, shaders, header=None):
    """materials: (name, w2, w3, w4, w7 bytes, [shader index]); shaders: (name, hash, kind, [(slot, file)]);
    header: MAD header flag block (mask, value), or None for header +0x10 = 0 (no block)."""
    strings, names = bytearray(), {}

    def ptr(text):
        if text not in names:
            names[text] = len(strings)
            strings.extend(text.encode() + b"\0")
        return names[text]

    textures = [t for _, _, _, texs in shaders for t in texs]
    mo, so = 60, 60 + 0x60 * len(materials)
    to = so + 0x30 * len(shaders)
    base = to + 0x30 * len(textures)
    out = bytearray(base)
    out[:8] = T._MAD_MAGIC
    struct.pack_into("<H", out, 10, len(materials))
    struct.pack_into("<I", out, 24, mo)
    struct.pack_into("<HHH", out, 40, len(textures), len(shaders), 0)
    struct.pack_into("<III", out, 48, to, so, base)
    first_tex = 0
    for i, (name, digest, kind, texs) in enumerate(shaders):
        r = so + 0x30 * i
        struct.pack_into("<II", out, r, digest, base + ptr(name))
        struct.pack_into("<hhBBB", out, r + 0x10, -1, first_tex if texs else -1, kind, 0, len(texs))
        for j, (slot, file) in enumerate(texs):
            q = to + 0x30 * (first_tex + j)
            struct.pack_into("<4I", out, q, 0x5eed if file else 0, base + ptr(file) if file else 0, 0, base + ptr(slot))
        first_tex += len(texs)
    for i, (name, w2, w3, w4, w7, used) in enumerate(materials):
        r = mo + 0x60 * i
        struct.pack_into("<IIIII", out, r, 0x1000 + i, base + ptr(name), w2, w3, w4)
        out[r + 0x1c:r + 0x20] = bytes(w7)
        struct.pack_into("<HB", out, r + 0x24, used[0] if used else 0, len(used))
    out += strings
    if header is not None:
        struct.pack_into("<I", out, 0x10, len(out))
        out += struct.pack("<III", 0, *header)
    return bytes(out)


def _assert_same_program(test, prog, inputs):
    """A table program and sifac_shader_archive.read_program_inputs read the same SHG and declared names."""
    test.assertEqual((int(prog["nameHash"], 16), int(prog["shgData"], 16), prog["variantCount"]),
                     (inputs["hash"], inputs["data"], inputs["variants"]))
    test.assertEqual(sorted(prog["samplers"]), sorted(inputs["samplers"]))
    test.assertEqual(sorted(prog["constants"]), sorted(inputs["constants"]))


def _quiet(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*args)


class SyntheticProgram(unittest.TestCase):
    def test_decoder_reads_the_assembled_program(self):
        blob = pixel_program(0x100, True)
        ins = gcn.decode(blob, gcn.find_start(blob))
        self.assertEqual([i.op for i in ins], ["s_mov_b32", "v_interp_mov_f32", "v_interp_mov_f32", "v_interp_mov_f32",
                                               "s_buffer_load_dwordx4", "s_buffer_load_dword", "image_sample", "v_mul_f32",
                                               "v_add_f32", "v_cmpx_gt_f32", "exp", "s_endpgm"])
        self.assertEqual(ins[-2].text, "exp mrt0, v8, v5, v6, v7 done vm")

    def test_variant_record_traces_every_output_to_its_leaves(self):
        rec, _ = T.variant_record(pixel_program(0x100, True), 0x1000)
        self.assertEqual(rec["key"], "0x100")
        self.assertEqual(rec["type"], "fragment")
        self.assertEqual(rec["declared"]["samplers"], {"tColorMap0": 0})
        red = rec["exports"]["mrt0"]["channels"]["r"]
        self.assertEqual(red, {"I:v2f.Color": "x", "T:tColorMap0": "r", "U:vEmissionColor": "x"})
        self.assertEqual(rec["exports"]["mrt0"]["channels"]["a"], {"T:tColorMap0": "a"})
        self.assertEqual([(s["tex"], s["chans"], s["kind"], s["addr"]) for s in rec["samples"]],
                         [("tColorMap0", "rgba", "2d", ["I:v2f.TexCoord0"])])
        self.assertEqual(rec["killDeps"], {"T:tColorMap0": "a", "U:vAtest": "x"})
        self.assertEqual(sorted(T.variant_features(rec)), ["alpha_test", "diffuse_texture", "emission", "interpolated_color"])
        plain, _ = T.variant_record(pixel_program(0, False), 0)
        self.assertNotIn("alpha_test", T.variant_features(plain))

    def test_build_table_gates_features_by_key_bits(self):
        pac = shader_archive()
        table = T.build_table(pac, coverage=T.load_coverage())
        self.assertEqual(table["schema"], T.SCHEMA)
        self.assertEqual(table["counts"]["programs"], 1)
        self.assertEqual(table["counts"]["variants"], 2)
        self.assertEqual(table["counts"]["decodeErrors"], [])
        prog = table["programs"]["testfx-01"]
        self.assertEqual((prog["pack"], prog["stage"], prog["nameHash"], prog["sarcMask"]),
                         ("testfx", "fragment", "0x1234abcd", "0x100"))
        self.assertEqual(int(prog["shgData"], 16), pac.index(b"ARC\0" + struct.pack("<HHII", 0x100, 3, 3, 0) + b"BlShaderGroup"))
        self.assertEqual(prog["features"]["alpha_test"]["gate"], "iff key bit 8 (0x100)")
        self.assertEqual(prog["features"]["diffuse_texture"]["gate"], "all variants")
        self.assertEqual(prog["variantBits"]["0x100"]["adds"], {"alpha_test": 1})
        shp = int(prog["variants"][1]["shp"], 16)
        self.assertEqual(pac[shp:shp + 4], struct.pack("<I", 0x100))
        self.assertEqual(prog["samplers"]["tColorMap0"]["source"]["from"], "MATE texture stage 0")
        self.assertEqual(prog["constants"]["vAtest"]["source"]["registry"]["field"], "ctx+0x8ec (lea@0x48e9f6)")
        self.assertEqual(table["featureCatalogue"]["alpha_test"]["coverage"], "handled")
        self.assertEqual(table["validation"], [])
        only = T.build_table(pac, programs={"other"})
        self.assertEqual(only["programs"], {})

    def test_agrees_with_the_shader_archive_reader(self):
        pac = shader_archive()
        prog = T.build_table(pac)["programs"]["testfx-01"]
        _assert_same_program(self, prog, sifac_shader_archive.read_program_inputs(pac, ["testfx-01"])["testfx-01"])

    def test_truncated_archive_is_refused(self):
        pac = shader_archive()
        with self.assertRaises(ValueError):
            T.build_table(pac[:0x40])
        with self.assertRaises(ValueError):
            T.build_table(b"")


class SyntheticGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = T.build_table(shader_archive())
        cls.mad = T.read_mad(mad(
            [("plain_mt", 0, 0, 0, (0, 1, 0, 0), [0]),
             ("cutout_mt", 0, 0x08, 0x08, (0, 1, 0, 0), [0]),
             ("blended_mt", 2, 0, 0, (0, 4, 0, 0), [0]),
             ("unlit_mt", 0, 0, 0, (0, 1, 0, 0), []),
             ("env_mt", 0, 0, 0, (0, 1, 0, 0), [1])],
            [("testfx-01", 0x1234abcd, 2, [("tColorMap0", "a.dds")]),
             ("testfx-01", 0x1234abcd, 2, [("tColorMap0", "a.dds"), ("tEnvMap", "cubemap.dds"), ("tMaskMap", None)])]))

    def report(self, mad_=None, cov=None):
        return T.gate(mad_ or self.mad, self.table, cov or T.load_coverage())

    def test_read_mad(self):
        self.assertEqual([m["name"] for m in self.mad["materials"]], ["plain_mt", "cutout_mt", "blended_mt", "unlit_mt", "env_mt"])
        self.assertEqual(self.mad["shaders"][1]["textures"][2], {"i": 3, "hash": "00000000", "file": None, "slot": "tMaskMap",
                                                                 "rest": "00" * 32})
        self.assertEqual(T.stage_inputs(self.mad), {"programs": {"testfx-01"}, "properties": set(),
                                                    "slots": {"tColorMap0", "tEnvMap", "tMaskMap"},
                                                    "filledSlots": {"tColorMap0", "tEnvMap"}})
        with self.assertRaises(ValueError):
            T.read_mad(b"mad\x00200\0" + bytes(10))

    def test_render_state_picks_the_reachable_variants(self):
        mats = {m["material"]: m for m in self.report()["materials"]}
        self.assertNotIn("alpha_test", mats["plain_mt"]["features"])
        self.assertEqual(mats["plain_mt"]["programs"][0]["reachableVariants"], 1)
        self.assertEqual(mats["cutout_mt"]["features"]["alpha_test"]["when"], "always")
        self.assertTrue(mats["blended_mt"]["renderState"]["blend"])
        self.assertEqual(mats["unlit_mt"]["features"], {"builtin_unlit": {"status": "handled", "new": False, "when": "always",
                                                                          "program": "eboot builtin unlit (0 shader entries; DECISIONS 1.1)"}})
        self.assertEqual(T.gate_exit_code(self.report()), 0)

    def test_mad_slot_the_program_never_samples(self):
        env = {m["material"]: m for m in self.report()["materials"]}["env_mt"]
        self.assertEqual([(s["slot"], s["file"]) for s in env["madSlotsNotUsedByProgram"]], [("tEnvMap", "cubemap.dds")])
        self.assertTrue(env["madSlotsNotUsedByProgram"][0]["converter"].startswith("program-gated"))
        cov = copy.deepcopy(T.load_coverage())
        del cov["features"]["env_cube_reflection"]["programGatedBy"]
        rep = self.report(cov=cov)
        self.assertEqual(rep["problems"], ["MAD tEnvMap would be drawn by the converter but testfx-01 never samples it"])
        self.assertEqual(T.gate_exit_code(rep), 1)

    def test_fog_default_from_the_mad_header_flag_block(self):
        rows = [("plain_mt", 0, 0, 0, (0, 1, 0, 0), [0]), ("nofog_mt", 0, 0x01, 0, (0, 1, 0, 0), [0])]
        shaders = [("testfx-01", 0x1234abcd, 2, [])]
        for header, fog in ((None, False), ((0x2d, 0x3d), False), ((0x40, 0), False), ((0x6d, 0x7d), True),
                            ((0x44, 0x54), True)):
            decoded = T.read_mad(mad(rows, shaders, header))
            self.assertEqual(decoded["headerFlags"]["mask"], "%#x" % (header or (0, 0))[0])
            states = {m["material"]: m["renderState"] for m in self.report(decoded)["materials"]}
            self.assertEqual((states["plain_mt"]["fog"], states["nofog_mt"]["fog"]), (fog, False), header)
            self.assertEqual(states["nofog_mt"]["fogFrom"], "row")
        legacy = copy.deepcopy(self.mad)
        del legacy["headerFlags"]
        with self.assertRaisesRegex(ValueError, "header flag block"):
            self.report(legacy)
        bad = bytearray(mad(rows, shaders, (0x6d, 0x7d)))
        struct.pack_into("<I", bad, 0x10, len(bad) - 4)
        with self.assertRaisesRegex(ValueError, "header flag block"):
            T.read_mad(bytes(bad))

    def test_monitor_emission_param_has_no_source(self):
        """ANALYSIS2 3.1 / A5: gProgramEmissionParam keeps the zero fill, so the ll3monitor emission term is 0."""
        source = T.constant_source("gProgramEmissionParam", {})
        self.assertEqual((source["from"], source["value"]), ("no source (zero)", [0.0] * 4))
        self.assertIn("0x49385b", source["detail"])
        self.assertIn("0", T.load_coverage()["features"]["monitor_emission_param"]["value"])

    def test_stage_program_param_is_constant(self):
        """ANALYSIS2 2.1 / A7: the stage model writes (1, 1, 0, 0) when op 60 is value 100 at frame 0."""
        source = T.constant_source("gProgramParam", {})
        self.assertEqual(source["value"], [1.0, 1.0, 0.0, 0.0])
        self.assertIn("0x23c590", source["detail"])
        self.assertNotIn("monitor", source["detail"])
        self.assertEqual(T.load_coverage()["features"]["program_param"]["status"], "handled")

    def test_mad_binding_drops_undeclared_properties_and_fails_on_registry_names(self):
        """ANALYSIS2 3.1 / A10: a MAD row the program does not declare is dropped; a registry name is a problem."""
        bound = copy.deepcopy(self.mad)
        bound["shaders"][0]["props"] = [{"i": 0, "name": "gTestParameter", "head": "00" * 12, "v": [1.0, 0.0, 0.0, 0.0]}]
        rep = self.report(bound)
        self.assertEqual((rep["madBinding"]["dropped"], rep["madBinding"]["registryNamed"]), ({"gTestParameter": 3}, {}))
        plain = {m["material"]: m for m in rep["materials"]}["plain_mt"]["programs"][0]
        self.assertEqual((plain["madProperties"], plain["madPropertiesDropped"], plain["absentParams"]),
                         (1, ["gTestParameter"], []))
        self.assertEqual(T.gate_exit_code(rep), 0)
        bound["shaders"][0]["props"].append({"i": 1, "name": "vAtest", "head": "00" * 12, "v": [0.5, 0.0, 0.0, 0.0]})
        rep = self.report(bound)
        self.assertEqual(rep["madBinding"]["registryNamed"], {"vAtest": 3})
        self.assertEqual(len(rep["problems"]), 3)
        self.assertIn("names a registry constant", rep["problems"][0])
        self.assertEqual(T.gate_exit_code(rep), 1)

    def test_absent_parameters_take_the_engine_value_or_zero(self):
        """ANALYSIS2 3.1 / A10: a declared parameter no MAD row gives is zero unless the engine writes it. A table
        that records no program defaults leaves the default check undone."""
        table = copy.deepcopy(self.table)
        table["programs"]["testfx-01"]["constants"].update({"gProgramParam": {}, "gUnknownParam": {}})
        rep = T.gate(self.mad, table, T.load_coverage())
        absent = rep["madBinding"]["absent"]
        self.assertEqual({n: (r["entries"], r["value"]) for n, r in absent.items()},
                         {"gProgramParam": (4, [1.0, 1.0, 0.0, 0.0]), "gUnknownParam": (4, None)})
        self.assertEqual(absent["gUnknownParam"]["from"], "no MAD value: zero fill (0x49385b)")
        self.assertEqual((rep["madBinding"]["programDefaultsChecked"], rep["madBinding"]["programDefaultsUnrecorded"]),
                         (False, ["testfx-01"]))
        self.assertEqual(T.gate_exit_code(rep), 0)
        for name in ("gProgramParam", "sShadowCastId", "gProgramEmissionParam", "gUnknownParam"):
            self.assertIsNone(T.absent_param(name)["nonZeroDefault"], name)
        self.assertTrue(self.report()["madBinding"]["programDefaultsChecked"])

    def test_absent_parameter_with_a_non_zero_program_default_fails(self):
        """ANALYSIS2 3.1 / 3.3 / A10: the table records each constant's OrbShdr default. An absent parameter without
        an engine write whose program default is non-zero fails (the source draws the zero fill); an engine-written
        one (gProgramParam) and a zero default do not."""
        one = (1.0, 0.0, 0.0, 0.0)
        table = T.build_table(shader_archive([(32, 16, "gProgramParam", (1.0, 1.0, 0.0, 0.0)),
                                              (48, 16, "gUnknownParam", (0.5, 0.0, 0.0, 0.0)),
                                              (64, 16, "gZeroParam", (0.0, 0.0, 0.0, 0.0)),
                                              (80, 16, "gProgramEmissionParam", one), (96, 16, "gNoDefault")]))
        constants = table["programs"]["testfx-01"]["constants"]
        self.assertEqual({n: c["defaults"] for n, c in constants.items()},
                         {"vEmissionColor": [], "vAtest": [], "gProgramParam": [struct.pack("<4f", 1, 1, 0, 0).hex()],
                          "gUnknownParam": [struct.pack("<4f", .5, 0, 0, 0).hex()], "gZeroParam": ["00" * 16],
                          "gProgramEmissionParam": [struct.pack("<4f", *one).hex()], "gNoDefault": []})
        rep = T.gate(self.mad, table, T.load_coverage())
        absent = rep["madBinding"]["absent"]
        self.assertTrue(rep["madBinding"]["programDefaultsChecked"])
        self.assertEqual({n: r["programDefaults"] for n, r in absent.items()},
                         {"gNoDefault": [], "gProgramEmissionParam": [list(one)], "gProgramParam": [[1.0, 1.0, 0.0, 0.0]],
                          "gUnknownParam": [[0.5, 0.0, 0.0, 0.0]], "gZeroParam": []})
        self.assertEqual(len(rep["problems"]), 8)                     # 4 shader entries x 2 parameters
        self.assertEqual({p.split(" declares ")[1].split(",")[0] for p in rep["problems"]},
                         {"gProgramEmissionParam", "gUnknownParam"})
        self.assertIn("program default is [[0.5, 0.0, 0.0, 0.0]]", rep["problems"][1])
        self.assertEqual(T.gate_exit_code(rep), 1)
        self.assertEqual(T.absent_param("gProgramParam", constants["gProgramParam"]["defaults"])["nonZeroDefault"],
                         False)

    def test_bma_material_curve_codes(self):
        """ANALYSIS2 3.1 / A10: BMA codes 7, 8, 13 and 14 are not ported, so the gate fails on them."""
        self.assertFalse(self.report()["madBinding"]["materialCurves"]["checked"])
        curved = copy.deepcopy(self.mad)
        curved["materialCurves"] = {"bma": 1, "withMaterialTracks": 1,
                                    "codes": {"4": {"channels": 1, "materials": ["plain_mt"]},
                                              "13": {"channels": 2, "materials": ["env_mt", "plain_mt"]}}}
        rep = self.report(curved)
        self.assertEqual(rep["madBinding"]["materialCurves"]["codes"],
                         {"4": {"channels": 1, "writes": "M+0x28 UV offset u (vTexCoordOfs)"},
                          "13": {"channels": 2, "writes": "M+0x38 UV scale u (vTexCoordScl)"}})
        self.assertEqual(len(rep["problems"]), 1)
        self.assertTrue(rep["problems"][0].startswith("BMA material curve code 13 "), rep["problems"])
        self.assertEqual(T.gate_exit_code(rep), 1)
        del curved["materialCurves"]["codes"]["13"]
        self.assertEqual(T.gate_exit_code(self.report(curved)), 0)

    def test_declared_samplers_without_a_file_are_counted(self):
        """ANALYSIS2 4.1 / A11: a declared sampler the MAD gives no file is counted, split by whether a reachable
        variant samples it; engine samplers are left out and nothing fails."""
        table = copy.deepcopy(self.table)
        prog = table["programs"]["testfx-01"]
        prog["samplers"].update({"tMaskMap": {}, "tLightMap": {}, "tShadowMap": {}})
        rep = T.gate(self.mad, table, T.load_coverage())
        mats = {m["material"]: m for m in rep["materials"]}
        self.assertEqual(mats["env_mt"]["programs"][0]["filelessSamplers"],
                         [{"sampler": "tLightMap", "record": "no record", "sampled": False},
                          {"sampler": "tMaskMap", "record": "no file", "sampled": False}])
        self.assertEqual(rep["madBinding"]["filelessSamplers"],
                         {"sampled": {}, "declaredOnly": {"tLightMap": 4, "tMaskMap": 4}})
        self.assertEqual(T.gate_exit_code(rep), 0)
        for row in prog["variants"]:
            row["samples"].append("tMaskMap@0x40:r:2d")
        rep = T.gate(self.mad, table, T.load_coverage())
        self.assertEqual(rep["madBinding"]["filelessSamplers"],
                         {"sampled": {"tMaskMap": 4}, "declaredOnly": {"tLightMap": 4}})
        self.assertEqual(T.gate_exit_code(rep), 0)

    def test_default_texture_wording(self):
        """ANALYSIS2 4.1 / A11: no pac default texture, tCellLookAt is for characters, file-less records set sampler
        state only."""
        cell = T.texture_source("tCellLookAt", {"tCellLookAt": ["st011"]}, {})
        self.assertTrue(cell["alsoEngine"].startswith("characters only"))
        self.assertIn("0x462bf0..0x462bf9", cell["detail"])
        unknown = T.texture_source("tUnknownMap", {}, {})
        self.assertIn("black, white and normaldef (entries 0..2) are never bound", unknown["detail"])
        self.assertIn("0x452bd0", unknown["detail"])
        for text in (cell["alsoEngine"], cell["detail"], unknown["detail"]):
            self.assertNotIn("PARTIAL", text)

    def test_unknown_program_and_hash_mismatch_are_errors(self):
        bad = copy.deepcopy(self.mad)
        bad["shaders"][0]["name"] = "testfx-99"
        bad["shaders"][1]["raw"] = "00000000" + bad["shaders"][1]["raw"][8:]
        rep = self.report(bad)
        self.assertEqual(len(rep["errors"]), 4)                     # three materials use the unknown name
        self.assertEqual(T.gate_exit_code(rep), 2)


@unittest.skipUnless(FIXTURE.exists(), "st011 shader table fixture missing")
class St011(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with FIXTURE.open(encoding="utf-8") as f:
            cls.fixture = json.load(f)
        cls.table, cls.mad = cls.fixture["table"], cls.fixture["mad"]
        cls.rep = T.gate(cls.mad, cls.table, T.load_coverage())
        cls.mats = {m["material"]: m for m in cls.rep["materials"]}

    def prog(self, mat, kind):
        return [p["program"] for p in self.mats[mat]["programs"] if p["kind"] == kind]

    def test_programs_bound_by_name_and_hash(self):
        self.assertEqual(self.prog("syanderia_mt", "fragment"), ["ll3model-10000000"])
        self.assertEqual(self.prog("kaidan_mt", "fragment"), ["ll3model-00000100"])
        self.assertEqual(self.prog("sakudark_mt", "fragment"), ["ll3model-00000100"])
        self.assertEqual(self.prog("saku_A_mt", "fragment"), ["ll3model-10000100"])
        self.assertEqual(self.prog("stndgrass_mt", "fragment"), ["ll3model-00000010"])
        self.assertEqual(self.prog("dairiseki_mt", "fragment"), ["ll3model-00003000"])
        self.assertEqual(self.rep["errors"], [])

    def test_syanderia_draws_no_environment_cube(self):
        f = self.mats["syanderia_mt"]["features"]
        self.assertNotIn("env_cube_reflection", f)
        self.assertNotIn("env_2d_reflection", f)
        self.assertNotIn("tEnvMap", self.table["programs"]["ll3model-10000000"]["samplers"])
        slots = {s["slot"]: s for s in self.mats["syanderia_mt"]["madSlotsNotUsedByProgram"]}
        self.assertEqual(slots["tEnvMap"]["file"], "cubemap.dds")
        self.assertTrue(slots["tEnvMap"]["converter"].startswith("program-gated"))
        self.assertIn("env_cube_reflection", self.mats["dairiseki_mt"]["features"])

    def test_rim_light_is_always_in_the_three_materials(self):
        for m in ("kaidan_mt", "sakudark_mt", "saku_A_mt"):
            r = self.mats[m]["features"]["rim_light"]
            self.assertEqual((r["when"], r["status"]), ("always", "ledgered"), m)
        self.assertNotIn("rim_light", self.mats["syanderia_mt"]["features"])
        rim = self.table["programs"]["ll3model-00000100"]["features"]["rim_light"]
        self.assertEqual((rim["gate"], rim["variants"]), ("all variants", 32))
        self.assertEqual(rim["evidence"]["codeStart"], "0x13ad9c")

    def test_stndgrass_mask_map_and_alpha_test(self):
        f = self.mats["stndgrass_mt"]["features"]
        self.assertEqual((f["mask_map"]["when"], f["mask_map"]["status"]), ("always", "ledgered"))
        self.assertEqual(f["alpha_test"]["when"], "always")
        self.assertTrue(self.mats["stndgrass_mt"]["renderState"]["alphaTest"])
        mask = self.table["programs"]["ll3model-00000010"]["features"]["mask_map"]["evidence"]
        self.assertEqual([(s["at"], s["chans"]) for s in mask["samples"]], [("0x68", "gb")])

    def test_program_less_materials_draw_unlit(self):
        for m in ("candleflare_mt", "godray01_mt", "shadow_mt", "stendgrass_ray_mt"):
            self.assertEqual(list(self.mats[m]["features"]), ["builtin_unlit"], m)
            self.assertEqual(self.mats[m]["verdict"], "ok", m)

    def test_exit_code_and_engine_key_bits(self):
        """Engine key bits per (material, mesh): shadow receive (bit 3) and morph (bit 10) are 0, so only the light
        pre-pass (bit 9 = 1, inferred) stays unhandled until its substitute is decided (ANALYSIS2 A3)."""
        self.assertEqual(self.rep["engineKeyBits"]["mode"], "per mesh (BML DRAW records)")
        self.assertIn("pass+0x24", self.rep["engineKeyBits"]["shadowReceive"])
        self.assertEqual((T.gate_exit_code(self.rep), self.rep["unhandled"]), (1, ["light_prepass"]))
        for f in ("shadow_receive", "shadow_coords", "morph", "texcoord1"):
            self.assertNotIn(f, self.rep["features"])
        # Lit opaque ll3model materials: bit 4 stays 0 or 1 (directional light count not traced).
        prepass = self.mats["kabe_mt"]["features"]["light_prepass"]
        self.assertEqual(prepass["when"], "only when key bit 4 (0x10) set")
        self.assertEqual(self.rep["unhandledAlways"], [])
        self.assertEqual([p["reachableVariants"] for p in self.mats["kabe_mt"]["programs"]], [1, 2])
        # flag_mt is drawn through its 4-weight MESH: skin class 2 (key bit 6).
        self.assertEqual(self.mats["flag_mt"]["meshKeys"], [{"weights": 4, "meshFlags": "0x1", "skinClass": 2,
                                                             "uv1": False, "draws": 1}])
        self.assertEqual(self.mats["flag_mt"]["features"]["skinning"]["when"], "always")
        self.assertNotIn("skinning", self.mats["kabe_mt"]["features"])
        self.assertEqual(self.mats["candleflare_mt"]["draws"], 25)
        # A command-line assumption overrides the engine rule: with bit 9 clear nothing is left unhandled.
        assumed = T.gate(self.mad, self.table, T.load_coverage(), 0, 0x200)
        self.assertEqual((T.gate_exit_code(assumed), assumed["unhandled"]), (0, []))

    def test_ssao_reads_one_in_live(self):
        """ANALYSIS2 4.1 / A6: SSAO is off in Live, tSsaoMap reads 1, so the converter's missing multiply is exact."""
        self.assertEqual(self.rep["features"]["ssao"]["status"], "handled")
        self.assertEqual(self.rep["features"]["ssao"]["always"], len(self.rep["features"]["ssao"]["materials"]))
        self.assertIn("reads 1", T.texture_source("tSsaoMap", {}, {})["from"])
        self.assertIn("B channel", T.load_coverage()["features"]["mask_map"]["note"])

    def test_mad_binding(self):
        """ANALYSIS2 3.1 / A10 on st011: the dropped rows, the two engine-written absent parameters, and only the BMA
        codes 4, 5, 6, 9 and 10."""
        b = self.rep["madBinding"]
        self.assertEqual((b["shaderEntries"], b["properties"], b["registryNamed"]), (46, 138, {}))
        self.assertEqual(b["dropped"], {"gTestParameter": 23, "gEnvironmentColor": 22, "gRimLightColor": 20,
                                        "gRimLightParameter": 20})
        self.assertEqual({n: (r["entries"], r["from"]) for n, r in b["absent"].items()},
                         {"gProgramParam": (23, "engine (stage model, every update)"),
                          "sShadowCastId": (23, "engine (per-material counter)")})
        self.assertEqual({c: r["channels"] for c, r in b["materialCurves"]["codes"].items()},
                         {"4": 8, "5": 8, "6": 8, "9": 8, "10": 7})
        self.assertEqual(self.rep["problems"], [])
        self.assertEqual(b["filelessSamplers"], {"sampled": {}, "declaredOnly": {}})
        plus14 = T.BINDING["mateFields"]["+0x14"]
        self.assertIn("No reader", plus14)
        self.assertIn("BMA code 8", plus14)
        self.assertNotIn("UNRESOLVED", plus14)

    def test_global_fallback_without_draws(self):
        """Without BML draws the gate keeps bits 5-7 and 11 open and fixes the rest as --assume-set 0x200
        --assume-clear 0x408 would."""
        bare = copy.deepcopy(self.mad)
        del bare["draws"]
        rep = T.gate(bare, self.table, T.load_coverage())
        self.assertTrue(rep["engineKeyBits"]["mode"].startswith("global fallback"))
        self.assertEqual(rep["unhandled"], ["light_prepass", "texcoord1"])
        self.assertEqual(self.mats["flag_mt"]["features"].keys() - {"skinning"},
                         {m["material"]: m for m in rep["materials"]}["flag_mt"]["features"].keys() - {"skinning", "texcoord1"})
        assumed = T.gate(bare, self.table, T.load_coverage(), 0x200, 0x408)
        self.assertEqual([{f: x["when"] for f, x in m["features"].items()} for m in rep["materials"]],
                         [{f: x["when"] for f, x in m["features"].items()} for m in assumed["materials"]])
        missing = copy.deepcopy(self.mad)
        del missing["headerFlags"]
        with self.assertRaisesRegex(ValueError, "header flag block"):
            T.gate(missing, self.table, T.load_coverage())

    def test_ledgered_coverage_passes(self):
        cov = copy.deepcopy(T.load_coverage())
        for f in cov["features"].values():
            if f["status"] == "unhandled":
                f["status"] = "ledgered"
        cov["default"]["status"] = "ledgered"
        self.assertEqual(T.gate_exit_code(T.gate(self.mad, self.table, cov)), 0)

    def test_command_line_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            table, mad_json, out = (Path(tmp) / n for n in ("table.json", "mad.json", "report.json"))
            T.dump_table(self.table, table)
            mad_json.write_text(json.dumps(self.mad), encoding="utf-8")
            code = _quiet(T.main, ["gate", "--mad-json", str(mad_json), "--table", str(table), "--json", str(out)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["materials"], self.rep["materials"])
            self.assertEqual(_quiet(T.main, ["gate", "--mad-json", str(mad_json), "--table", str(table),
                                             "--assume-clear", "0x200", "-q"]), 0)
            bad = copy.deepcopy(self.mad)
            bad["shaders"][bad["materials"][0]["shaders"][-1]]["name"] = "ll3model-99999999"
            mad_json.write_text(json.dumps(bad), encoding="utf-8")
            self.assertEqual(_quiet(T.main, ["gate", "--mad-json", str(mad_json), "--table", str(table), "-q"]), 2)
            self.assertEqual(_quiet(T.main, ["gate", "--mad-json", str(mad_json), "--table", str(Path(tmp) / "none.json")]), 2)

    def test_coverage_map_names_every_feature_the_programs_have(self):
        cov = T.load_coverage()
        known = set(cov["features"])
        self.assertLessEqual(set(T.FEATURES) | {"builtin_unlit"}, known)
        for p in self.table["programs"].values():
            self.assertLessEqual(set(p["features"]), known, p["name"])


# vPointLights slot as the CPU packs a stage point light (ANALYSIS2 5.1; analysis-1211 light-5): +0x0c = light+0x20 =
# 0, +0x30 = (1, 0, 0, 0), +0x40 = (light+0x9c, light+0xa0, 0, 0) = (0, 1.0472, 0, 0), the light constructor default.
# The other words are finite and do not reach the spot block.
_POINT_SLOT_WORDS = 20
_SPOT_CONE = (0.0, 1.0472, 0.0, 0.0)


def _cpu_point_slot(cone=_SPOT_CONE):
    return [3.0, 4.0, 5.0, 0.0, 1.0, 1.0, 1.0, 1.0, 5.0, 10.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, *cone]


def _spot_blocks(shp, words):
    """Run the spot block of every vPointLights slot of one PS4 fragment variant on the vPointLights words ``words``
    (float32; DX10_CLAMP: a clamped NaN is 0). A spot block is the code a "v_cmp_gt_f32 vcc, s, 0" on a vPointLights
    word skips with s_cbranch_vccz. Registers set before the block read 1.0. Returns {gate word offset in
    vPointLights: {"ops": [(opcode, clamp)], "raw": the last result before its clamp, "out": after it}}."""
    import math
    import re
    import numpy as np
    from webtools.core import sifac_shader_orb as orb

    f32 = np.float32
    meta = orb.orb(shp)
    base = {c["name"]: c["offset"] for c in meta["constants"]}["vPointLights"]
    program = gcn.decode(shp, orb.shdr(shp)["code_start"])
    loaded, blocks = {}, {}

    def load(ins):
        found = re.fullmatch(r"([sv])\[(\d+):(\d+)\]", ins.dst)
        names = ["%s%d" % (found[1], k) for k in range(int(found[2]), int(found[3]) + 1)] if found else [ins.dst]
        for k, name in enumerate(names):
            loaded[name] = int(ins.srcs[1], 16) * 4 + 4 * k - base

    for index, ins in enumerate(program):
        if ins.op and ins.op.startswith("s_buffer_load"):
            load(ins)
            continue
        if ins.op != "v_cmp_gt_f32" or ins.srcs[0] not in loaded or ins.srcs[1].strip() != "0":
            continue
        branch = next(other for other in program[index:] if other.op == "s_cbranch_vccz")
        target = int(branch.text.split()[-1], 16)
        state, ops, last = {}, [], None

        def value(text):
            text = text.strip()
            negative, text = text.startswith("-"), text.lstrip("-")
            absolute, text = text.startswith("|"), text.strip("|")
            if text in state:
                number = state[text]
            elif text in loaded and 0 <= loaded[text] < 4 * len(words):
                number = f32(words[loaded[text] // 4])
            elif re.fullmatch(r"[sv]\d+", text):
                number = f32(1.0)
            else:
                literal = orb.lit(text)
                number = f32(int(literal)) if re.fullmatch(r"-?\d+", literal) else f32(float(literal))
            number = abs(number) if absolute else number
            return f32(-number) if negative else f32(number)

        for other in program:
            if not branch.off < other.off < target or not other.op:
                continue
            if other.op.startswith("s_buffer_load"):
                load(other)
                continue
            if other.op.startswith("s_"):
                continue
            a = [value(text) for text in other.srcs]
            op = other.op
            with np.errstate(all="ignore"):
                if op == "v_mov_b32":
                    r = a[0]
                elif op == "v_add_f32":
                    r = a[0] + a[1]
                elif op == "v_sub_f32":
                    r = a[0] - a[1]
                elif op == "v_subrev_f32":
                    r = a[1] - a[0]
                elif op == "v_mul_f32":
                    r = a[0] * a[1]
                elif op in ("v_mad_f32", "v_madmk_f32", "v_madak_f32"):
                    r = a[0] * a[1] + a[2]
                elif op == "v_mac_f32":
                    r = a[0] * a[1] + value(other.dst)
                elif op == "v_rcp_f32":
                    r = f32(1) / a[0] if a[0] != 0 else f32(math.copysign(np.inf, a[0]))
                elif op == "v_rsq_f32":
                    r = f32(1) / np.sqrt(a[0]) if a[0] != 0 else f32(np.inf)
                elif op in ("v_sin_f32", "v_cos_f32"):     # GCN takes the angle in turns
                    turn = getattr(math, op[2:5])
                    r = f32(turn(2 * math.pi * float(a[0]))) if np.isfinite(a[0]) else f32(np.nan)
                elif op == "v_fract_f32":
                    r = a[0] - np.floor(a[0])
                else:
                    raise AssertionError("Unexpected instruction in a spot block: %s" % other.text)
            raw = r = f32(r)
            if other.mods.get("clamp"):
                r = f32(0) if np.isnan(r) else f32(min(max(r, 0), 1))
            state[other.dst.split(",")[0].strip()] = r
            ops.append((op, bool(other.mods.get("clamp"))))
            last = (float(raw), float(r))
        blocks[loaded[ins.srcs[0]]] = {"ops": ops, "raw": last[0], "out": last[1]}
    return blocks


_STAGES = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
FOG_DEFAULT_ROWS = {"st004": 53, "st005": 11, "st007": 23, "st018": 18, "st102": 4, "st103": 3, "st104": 4, "st107": 35,
                    "st112": 18}


@unittest.skipUnless(_STAGES and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR to the original stage PACs and decoders.")
class StageFiles(unittest.TestCase):
    """The gate's MAD render state and engine key bits over the 30 original stage models (ANALYSIS2 1.1, 1.2)."""

    @classmethod
    def setUpClass(cls):
        cls.mads = {p.stem: T.read_stage_mad(p) for p in sorted(Path(_STAGES).glob("st*.pac"))}
        cls._table = None

    def stage_table(self):
        """The shader table of every program the 30 stages bind (built once per class)."""
        if type(self)._table is None:
            programs = set().union(*(T.stage_inputs(m)["programs"] for m in self.mads.values()))
            type(self)._table = T.build_table(Path(os.environ["SIFAC_TEST_SH_CUSTOM_PAC"]).read_bytes(),
                                              programs=programs)
        return type(self)._table

    def test_fog_default_rows(self):
        fog, rows = {}, 0
        for st, mad_ in self.mads.items():
            states = [T.render_state(bytes.fromhex(m["raw"]), T._header_flags(mad_)) for m in mad_["materials"]]
            rows += len(states)
            if any(s["fog"] for s in states):
                fog[st] = sum(s["fog"] for s in states)
                self.assertEqual({s["fogFrom"] for s in states if s["fog"]}, {"MAD header"}, st)
        self.assertEqual((len(self.mads), rows), (30, 1230))
        self.assertEqual(fog, FOG_DEFAULT_ROWS)

    def test_mesh_key_bits(self):
        """3,293 draws: 11 skinned (bits 5-7 from MESH +0x5d) and 84 with a second UV set (bit 11 from MESH +0x61)."""
        skin, uv1, draws = collections.Counter(), collections.Counter(), 0
        for st, mad_ in self.mads.items():
            states = {m["name"]: T.render_state(bytes.fromhex(m["raw"]), T._header_flags(mad_)) for m in mad_["materials"]}
            for d in mad_["draws"]:
                draws += 1
                bits = T.engine_key_bits(states[d["material"]], d)
                key = sum(next(iter(bits[b][0])) for b in (0x20, 0x40, 0x80))
                if key:
                    skin[(st, d["material"], key)] += 1
                if bits[0x800][0] == {0x800}:
                    uv1[st] += 1
                self.assertEqual(bits[0x800][0] == {0x800}, int(d["format"], 16) & 0x1000 != 0, (st, d["draw"]))
                self.assertEqual((bits[0x8][0], bits[0x400][0], bits[0x200][0]), ({0}, {0}, {0x200}))
        self.assertEqual(draws, 3293)
        self.assertEqual(skin, {("st003", "kamome_mt", 0x80): 1, ("st011", "flag_mt", 0x40): 1,
                                ("st014", "flags_mt", 0x40): 2, ("st015", "flags_mt", 0x40): 3,
                                ("st105", "flags_mt", 0x40): 4})
        self.assertEqual(uv1, {"st001": 7, "st002": 7, "st014": 7, "st016": 2, "st018": 5, "st019": 1, "st102": 14,
                               "st103": 18, "st104": 11, "st106": 4, "st108": 8})

    @unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "Set SIFAC_TEST_SH_CUSTOM_PAC to read the programs.")
    def test_light_inputs_of_the_stage_pixel_programs_match_the_point_light_routes(self):
        """sifac_stage_lighting.POINT_LIGHT_RULE against the code: with key bit 4 clear (lighting flag off) every
        ll3model, ll3model_nofog and fur_simple variant reads vAmbientColor only; ll3monitor reads no light at all;
        water-00/01/11 read vPointLights and sea-1011 the light prepass in their one variant; a lit ll3model variant
        reads the prepass with bit 9 and without bit 23, else vPointLights. sea-1000 also reads the prepass, but r21
        E9 does not cover it, so its route stays undecoded."""
        from webtools.core import sifac_stage_emission, sifac_stage_lighting

        def state(lit):
            return sifac_stage_emission.decode_mad_render_state({
                "flags": 0, "renderBits": 0x10, "renderValues": 0x10 if lit else 0, "descriptor": [128, 1, 127, 6],
                "programs": 2, "group": 0, "headerFlagMask": 0, "headerFlagValue": 0})

        lights = {"ambient", "directional_lights", "point_lights", "light_prepass"}
        routes = {}
        for key, prog in self.stage_table()["programs"].items():
            if prog["stage"] != "fragment":
                continue
            name = key.split("@")[0]
            family = sifac_stage_emission.program_family(name)
            routes[name] = route = (sifac_stage_lighting.point_light_route(name, state(False)),
                                    sifac_stage_lighting.point_light_route(name, state(True)))
            for variant in prog["variants"]:
                bits, found = int(variant["key"], 16), lights & set(variant["features"])
                if route[0] == "unlit" and (name == "ll3monitor" or not bits & 0x10):
                    self.assertLessEqual(found, set() if name == "ll3monitor" else {"ambient"}, (name, variant["key"]))
                if family in ("ll3model", "ll3model_nofog") and bits & 0x10:
                    prepass = bool(bits & 0x200) and not bits & 0x800000
                    self.assertEqual(("light_prepass" in found, "point_lights" in found), (prepass, not prepass),
                                     (name, variant["key"]))
                if family in ("water", "sea"):
                    self.assertEqual((bits, "point_lights" in found, "light_prepass" in found),
                                     (0, family == "water", family == "sea"), name)
        self.assertEqual({name: route for name, route in routes.items() if not name.startswith("ll3model-")}, {
            "fur_simple-10000": ("unlit", None), "ll3model_nofog-000": ("unlit", None),
            "ll3monitor": ("unlit", "unlit"), "sea-1000": (None, None), "sea-1011": ("prepass", "prepass"),
            "water-00": ("forward", "forward"), "water-01": ("forward", "forward"),
            "water-11": ("forward", "forward")})
        self.assertEqual({route for name, route in routes.items() if name.startswith("ll3model-")},
                         {("unlit", "prepass")})

    @unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "Set SIFAC_TEST_SH_CUSTOM_PAC to gate all stages.")
    def test_gate_all_stages(self):
        """No reachable stage variant has key bit 3 or 10; light_prepass is unhandled on every stage (exit 1 until
        ANALYSIS2 A3 is decided); texcoord1 is needed exactly on the stages with second-UV draws; the 12 MAD
        materials no DRAW uses need no feature. The only problem is the non-zero ll3monitor gProgramEmissionParam
        program default (1, 0, 0, 0), which the source does not draw (zero fill; ANALYSIS2 3.1, 3.3, A10)."""
        table = self.stage_table()
        cov = T.load_coverage()
        always_uv1, uv1, undrawn, problems = set(), set(), {}, {}
        dropped, absent, entries, fileless = collections.Counter(), collections.Counter(), 0, collections.Counter()
        for st, mad_ in self.mads.items():
            rep = T.gate(mad_, table, cov)
            self.assertEqual((rep["errors"], T.gate_exit_code(rep)), ([], 1), st)
            self.assertEqual((rep["madBinding"]["registryNamed"], rep["madBinding"]["programDefaultsChecked"]),
                             ({}, True), st)
            if rep["problems"]:
                problems[st] = rep["problems"]
            if "texcoord1" in rep["features"]:
                uv1.add(st)
            entries += rep["madBinding"]["shaderEntries"]
            dropped.update(rep["madBinding"]["dropped"])
            for m in rep["materials"]:
                for p in m["programs"]:
                    absent.update((p["program"].split("@")[0].split("-")[0], n) for n in p["absentParams"])
                    fileless.update((st, m["material"], p["program"], s["sampler"], s["record"], s["sampled"])
                                    for s in p["filelessSamplers"])
            self.assertIn("light_prepass", rep["unhandled"], st)
            for f in ("shadow_receive", "shadow_coords", "morph"):
                self.assertNotIn(f, rep["features"], st)
            for m in rep["materials"]:
                if m.get("draws") == 0:
                    undrawn.setdefault(st, []).append(m["material"])
                    self.assertEqual((m["features"], m["unhandled"]), ({}, []), (st, m["material"]))
                if m["features"].get("texcoord1", {}).get("when") == "always":
                    always_uv1.add(st)
            states = {m["name"]: T.render_state(bytes.fromhex(m["raw"]), T._header_flags(mad_)) for m in mad_["materials"]}
            for d in mad_["draws"]:
                row = next(m for m in mad_["materials"] if m["name"] == d["material"])
                for si in row["shaders"]:
                    sh = mad_["shaders"][si]
                    _, prog = T.find_program(table, sh["name"], sh["kind"])
                    rows, _ = T.reachable(prog, states[d["material"]], mesh=d)
                    self.assertTrue(rows, (st, d["material"], sh["name"]))
                    self.assertFalse([v["key"] for v in rows if int(v["key"], 16) & 0x408], (st, d["material"]))
        self.assertEqual(always_uv1, {"st001", "st002", "st014", "st016", "st018", "st019", "st102", "st103", "st104",
                                      "st106", "st108"})
        self.assertEqual(uv1, always_uv1)
        self.assertEqual(sum(map(len, undrawn.values())), 12)
        monitor = ("ll3monitor@fragment declares gProgramEmissionParam, which no MAD row gives and no engine code "
                   "writes: the source draws the zero fill (0x49385b), but the program default is [[1.0, 0.0, 0.0, "
                   "0.0]] (copied only with descriptor +0x59, which nothing is seen to set: ANALYSIS2 3.3)")
        self.assertEqual(problems, {st: [monitor] for st in ("st001", "st004", "st005", "st006", "st007", "st017",
                                                             "st101", "st112")})
        # ANALYSIS2 3.1 (madcb-14, corrected counts): MAD rows dropped as undeclared, and the only absent parameters.
        self.assertEqual(entries, 2414)
        self.assertEqual(dropped, {"gTestParameter": 1176, "gRimLightColor": 1116, "gRimLightParameter": 1116,
                                   "gEnvironmentColor": 1106, "gMaskScroll": 5, "gAnisotropicShift": 2,
                                   "gAnisotropicSpecular1": 2, "gAnisotropicSpecular2": 2, "gMaskUvAdjust": 2,
                                   "vCubePos": 1, "vCubeSize": 1})
        self.assertEqual(absent, {("ll3model", "gProgramParam"): 1186, ("ll3model", "sShadowCastId"): 1186,
                                  ("ll3model_nofog", "gProgramParam"): 1, ("ll3monitor", "sShadowCastId"): 8,
                                  ("ll3monitor", "gProgramEmissionParam"): 8, ("fur_simple", "sShadowCastId"): 2})
        # ANALYSIS2 4.1 / A11: the only declared samplers without a MAD file are the tEnvMap cubes of two water
        # materials, sampled in every reachable variant; what they read is open (ANALYSIS2 4.3).
        self.assertEqual(fileless, {("st006", "water03_mt", "water-00", "tEnvMap", "no file", True): 1,
                                    ("st109", "kawazoko_mt", "water-00", "tEnvMap", "no file", True): 1})

    @unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "Set SIFAC_TEST_SH_CUSTOM_PAC to run the variants.")
    def test_forward_point_light_variants_have_the_verified_spot_block(self):
        """ANALYSIS2 A3 test (5.1, 7.3): every forward variant with point lights that a stage draw reaches (engine
        key bits per DRAW and MESH) has, for both vPointLights slots, the spot block verified on ll3model-00000000
        key 0x10: the same instructions (only their order differs) and bit-identical results on random inputs. With
        the CPU-packed slot (+0x0c = 0, +0x40 = (0, 1.0472, 0, 0)) each block gives 0 x inf = NaN, clamped to 0, so
        a forward stage point light adds nothing; a non-degenerate cone gives a finite factor."""
        import random

        data = Path(os.environ["SIFAC_TEST_SH_CUSTOM_PAC"]).read_bytes()
        table = self.stage_table()

        def shp_at(offset):
            start = int(offset, 16)
            return data[start:start + struct.unpack_from("<I", data, start + 4)[0]]

        reached = {}
        for st, mad_ in self.mads.items():
            states = {m["name"]: (m, T.render_state(bytes.fromhex(m["raw"]), T._header_flags(mad_)))
                      for m in mad_["materials"]}
            for d in mad_["draws"]:
                material, rs = states[d["material"]]
                for si in material["shaders"]:
                    sh = mad_["shaders"][si]
                    if sh["kind"] != 2:
                        continue
                    _, prog = T.find_program(table, sh["name"], sh["kind"])
                    rows, _ = T.reachable(prog, rs, mesh=d)
                    for v in rows:
                        if "point_lights" in v["features"]:
                            reached.setdefault((sh["name"], v["key"]), v["shp"])
        self.assertEqual(sorted(reached), sorted(
            [(name, "0x800210") for name in ("ll3model-00000000", "ll3model-00000010", "ll3model-00000100",
                                             "ll3model-00003000", "ll3model-00003100", "ll3model-01100000",
                                             "ll3model-10000000", "ll3model-10001000", "ll3model-10003000")]
            + [("ll3model-00003000", "0x800310"), ("fur_simple-10000", "0x10"), ("water-00", "0x0"),
               ("water-01", "0x0"), ("water-11", "0x0")]))
        reference_row = next(v for v in table["programs"]["ll3model-00000000"]["variants"] if v["key"] == "0x10")
        reference = shp_at(reference_row["shp"])
        rng = random.Random(1211)
        inputs = [[rng.uniform(-3.0, 3.0) for _ in range(2 * _POINT_SLOT_WORDS)] for _ in range(20)]
        gates = (0x44, 0x94)                      # vPointLights slot 0 / slot 1 +0x44 > 0 enters its spot block

        def bits(value):
            return "nan" if value != value else struct.pack("<f", value)

        expected = {gate: [bits(_spot_blocks(reference, words)[gate]["raw"]) for words in inputs] for gate in gates}
        packed = _spot_blocks(reference, _cpu_point_slot() * 2)
        for (name, key), offset in sorted(reached.items()) + [(("ll3model-00000000", "0x10"), reference_row["shp"])]:
            with self.subTest(program=name, key=key):
                shp = shp_at(offset)
                blocks = _spot_blocks(shp, _cpu_point_slot() * 2)
                self.assertEqual(sorted(blocks), sorted(gates))
                for gate in gates:
                    self.assertEqual(collections.Counter(blocks[gate]["ops"]), collections.Counter(packed[gate]["ops"]))
                    self.assertEqual(blocks[gate]["ops"][-1], ("v_mul_f32", True))
                    self.assertNotEqual(blocks[gate]["raw"], blocks[gate]["raw"])        # NaN before the clamp
                    self.assertEqual(blocks[gate]["out"], 0.0)
                    self.assertEqual([bits(_spot_blocks(shp, words)[gate]["raw"]) for words in inputs], expected[gate])
                control = _spot_blocks(shp, _cpu_point_slot((0.0, 1.0472, 0.5, 0.5)) * 2)
                self.assertTrue(all(row["raw"] == row["raw"] and row["out"] > 0 for row in control.values()), control)

    def test_texture_records_without_a_file(self):
        """ANALYSIS2 4.1 (deftex-6, deftex-9 corrected): every stage tCellLookAt record (1,188) has no file; the two
        type-1 records are the st106 tNormalMap #210 and #312."""
        records, type1 = collections.Counter(), []
        for st, mad_ in self.mads.items():
            rows = {t["i"]: t for sh in mad_["shaders"] for t in sh["textures"]}
            for i, t in sorted(rows.items()):
                records[(t["slot"] == "tCellLookAt", t["file"] is None)] += 1
                if bytes.fromhex(t["rest"])[0x0e] == 1:
                    type1.append((st, i, t["slot"]))
        self.assertEqual(records, {(True, True): 1188, (False, True): 6835, (False, False): 330})
        self.assertEqual(type1, [("st106", 210, "tNormalMap"), ("st106", 312, "tNormalMap")])

    def test_material_curve_codes(self):
        """ANALYSIS2 3.1 (madcb-7): the stage BMA material curves use only codes 4, 5, 6, 9 and 10."""
        channels, stages = collections.Counter(), collections.Counter()
        for st, mad_ in self.mads.items():
            for code, row in mad_["materialCurves"]["codes"].items():
                channels[int(code)] += row["channels"]
                stages[int(code)] += 1
        self.assertEqual(channels, {4: 525, 5: 525, 6: 525, 9: 525, 10: 481})
        self.assertEqual(stages, {4: 28, 5: 28, 6: 28, 9: 28, 10: 27})


@unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "Set SIFAC_TEST_SH_CUSTOM_PAC to the original sh_custom.pac.")
class OrbShdrDefaults(unittest.TestCase):
    def test_default_value_block_of_every_program_variant(self):
        """A10: the OrbShdr default value block (+0x30 bytes) sits right after the attribute arrays and right before
        the strings, and a constant's +0x10 dword index points inside it, in every SHP of sh_custom.pac. The non-zero
        defaults of the ll3model, ll3model_nofog and ll3monitor programs are gProgramParam (1, 1, 0, 0), written by
        the engine, gMeshDir (0, 0, 1, 0) (ll3model-002/012/102/112*, nofog-02*/12*; no stage program declares it)
        and ll3monitor gProgramEmissionParam (1, 0, 0, 0), which no source writes (test_gate_all_stages)."""
        from webtools.core import sifac_shader_orb as orb

        data = Path(os.environ["SIFAC_TEST_SH_CUSTOM_PAC"]).read_bytes()
        shps, defaults = 0, collections.defaultdict(set)
        for name, groups in sifac_shader_archive._groups(data).items():
            for _, _, start, blob in groups:
                for tag, _, _, _, child, size in sifac_shader_archive._entries(blob, start):
                    if tag != "SHP":
                        continue
                    shp, shps = data[child:child + size], shps + 1
                    meta = orb.orb(shp)
                    targets = [orb.rel(shp, row["at"] + at) for rows, ats in (
                        (meta["buffers"], (0x14,)), (meta["constants"], (0x1c, 0x20)), (meta["samplers"], (0xc,)),
                        (meta["inputs"] + meta["outputs"], (8, 0xc))) for row in rows for at in ats]
                    self.assertEqual(min(targets), meta["defaults_at"] + meta["defaults_size"], (name, hex(child)))
                    self.assertEqual(meta["defaults_size"], max((4 * c["default_index"] + c["size"] for c in
                                                                 meta["constants"] if c["default"] is not None),
                                                                default=0), (name, hex(child)))
                    for c in meta["constants"]:
                        if c["default"] is not None and any(c["default"]):
                            defaults[(name.split("-")[0], c["name"])].add(
                                struct.unpack("<%df" % (len(c["default"]) // 4), c["default"]))
        self.assertEqual(shps, 26196)
        stage = {key: values for key, values in defaults.items() if key[0] in ("ll3model", "ll3model_nofog", "ll3monitor")}
        self.assertEqual(stage, {("ll3model", "gProgramParam"): {(1.0, 1.0, 0.0, 0.0)},
                                 ("ll3model", "gMeshDir"): {(0.0, 0.0, 1.0, 0.0)},
                                 ("ll3model_nofog", "gProgramParam"): {(1.0, 1.0, 0.0, 0.0)},
                                 ("ll3model_nofog", "gMeshDir"): {(0.0, 0.0, 1.0, 0.0)},
                                 ("ll3monitor", "gProgramEmissionParam"): {(1.0, 0.0, 0.0, 0.0)}})


@unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "Set SIFAC_TEST_SH_CUSTOM_PAC to the original sh_custom.pac.")
class SecondUvRouting(unittest.TestCase):
    def test_key_bit_11_puts_texcoord1_into_texcoord0_zw(self):
        """A9: the consumer of the second UV set. With key bit 11 the stage ll3model vertex programs write
        IN.TexCoord1 to main.TexCoord0.zw; without it .zw comes from IN.TexCoord0."""
        sh_custom = Path(os.environ["SIFAC_TEST_SH_CUSTOM_PAC"]).read_bytes()
        names = {"ll3model-000", "ll3model-001", "ll3model-010", "ll3model-020", "ll3model-030", "ll3model-031",
                 "ll3model-100", "ll3model-130"}                   # every stage ll3model vertex program
        table = T.build_table(sh_custom, programs=names)
        for name in sorted(names):
            prog = table["programs"][name]
            for key in ("0x0", "0x800"):
                with self.subTest(program=name, key=key):
                    row = next(v for v in prog["variants"] if v["key"] == key)
                    start = int(row["shp"], 16)
                    record, _ = T.variant_record(sh_custom[start:start + struct.unpack_from("<I", sh_custom, start + 4)[0]],
                                                 start)
                    uv = {c: sorted(r for r in roots if r.startswith("I:IN.TexCoord"))
                          for c, roots in record["exports"]["main.TexCoord0"]["channels"].items()}
                    second = ["I:IN.TexCoord1"] if key == "0x800" else ["I:IN.TexCoord0"]
                    self.assertEqual(uv, {"x": ["I:IN.TexCoord0"], "y": ["I:IN.TexCoord0"], "z": second, "w": second})


_ORIGINALS = [os.environ.get(n) for n in ("SIFAC_TEST_SH_CUSTOM_PAC", "SIFAC_TEST_COMMON_SHADER_TEX_PAC",
                                          "SIFAC_TEST_STAGE_PAC_DIR")]


@unittest.skipUnless(all(_ORIGINALS) and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SH_CUSTOM_PAC, SIFAC_TEST_COMMON_SHADER_TEX_PAC, SIFAC_TEST_STAGE_PAC_DIR and "
                     "SIFAC_TOOLS_DIR to rebuild the st011 fixture from the original files.")
class OriginalFiles(unittest.TestCase):
    def test_fixture_rebuilds_from_the_original_files(self):
        spec = importlib.util.spec_from_file_location("make_fixture", FIXTURE.with_name("make_sifac_shader_table_st011.py"))
        make = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make)
        sh_custom, common_tex, stage_dir = _ORIGINALS
        rebuilt = json.loads(json.dumps(make.build(Path(sh_custom), Path(common_tex), Path(stage_dir) / "st011.pac"),
                                        default=lambda o: sorted(o) if isinstance(o, set) else str(o)))
        with FIXTURE.open(encoding="utf-8") as f:
            self.assertEqual(rebuilt, json.load(f))
        self.assertEqual(rebuilt["table"]["inputs"]["sh_custom.pac"]["sha256"], T.SH_CUSTOM_SHA256)
        self.assertEqual(rebuilt["table"]["inputs"]["common_shader_tex.pac"]["sha256"], T.COMMON_SHADER_TEX_SHA256)
        programs = rebuilt["table"]["programs"]
        inputs = sifac_shader_archive.read_program_inputs(Path(sh_custom).read_bytes(), list(programs))
        for name, prog in programs.items():
            with self.subTest(program=name):
                _assert_same_program(self, prog, inputs[name])


if __name__ == "__main__":
    unittest.main()
