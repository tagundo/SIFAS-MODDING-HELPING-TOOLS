"""Code-derived table of the PS4 SIFAC shader programs, and a per-material feature gate for stage ports.

What each stage material must draw is decided by its shader program, not by what a render or a video looks like.
This module reads that from the programs themselves:

- build_table() disassembles every variant (SHP) of every program (SHG) in shader/ps4/sh_custom.pac
  (sha256 d96d2034..., 100,822,784 B: 880 programs, 26,196 variants) with sifac_shader_gcn, reads the OrbShdr
  metadata with sifac_shader_orb, and walks each variant once: every register value becomes a node whose leaves
  are uniforms (U:), texture channels (T:) or interpolated/vertex inputs (I:). A feature is present in a variant
  when its leaf reaches a colour export, a pixel kill or a vertex output. shader/common_shader_tex.pac
  (b62e011d..., 790,912 B) is listed texture by texture. Nothing is executed and nothing is rendered.
- gate() takes a stage MAD (read_mad / read_stage_mad), binds each material to its programs by name and name
  hash, narrows the reachable variant keys with the MAD render state and the engine key bits of each of its BML
  draws (engine_key_bits: MESH skin class and second UV set, shadow 0, morph 0, pre-pass 1), and lists every
  feature the material needs,
  when it needs it (always / only for some engine key bits) and the converter status from the coverage map
  (resources/sifac_shader_coverage.json): handled, ledgered (recorded as not realized) or unhandled.

Byte anchors (eboot / MAD / MATE) are cited in BINDING and in the source of every sampler and constant; anything
not traced is marked UNRESOLVED or PARTIAL, never guessed. Offsets in the table: shp/code are absolute byte
offsets into sh_custom.pac; 'at', 'exp' and '@x' in formulas are relative to the variant's code start.

The full table is about 29 MB; build it with
    python -m webtools.core.sifac_shader_table build sh_custom.pac --common-tex common_shader_tex.pac \
        --stage-dir stage/ --out shader_table.json
(--stage-dir reads every st*.pac MAD and needs SIFAC_TOOLS_DIR, like the other SIFAC stage readers) and gate a
stage with
    python -m webtools.core.sifac_shader_table gate stage/st011.pac --table shader_table.json
Exit status of gate: 0 = every needed feature is handled or ledgered; 1 = a feature is unhandled and not ledgered
(or a MAD slot would be drawn although the program never samples it); 2 = input error.

Taken over from the R18 shader-table research (shtab_lib / shtab_features / shtab_decode / shtab_build /
sifac_shader_gate), which an independent re-decode reproduced for every variant's sample list, kill and feature set.
"""
import argparse
import collections
import hashlib
import itertools
import json
import re
import struct
import sys
from pathlib import Path

from . import sifac_shader_gcn as gcn
from . import sifac_shader_orb as orb
from .sifac_stage_emission import model_render_flags

SCHEMA = "sifac-shader-table/1"
GATE_SCHEMA = "sifac-shader-gate/1"
SH_CUSTOM_SHA256 = "d96d2034123726698dfd9d1e3fe690837a0bf39a0a4b344c8f2268b6cfe83ad1"
COMMON_SHADER_TEX_SHA256 = "b62e011d91827affeaeb325300c821c65e6962c9bbccaac4dde4032a3a4e7e1e"
COVERAGE_PATH = Path(__file__).parent / "resources" / "sifac_shader_coverage.json"
KIND = {0: "vertex", 2: "fragment"}

_ARC = b"ARC\0"
_MAX_PAC_BYTES = 256 << 20
_MAX_ARC_ENTRIES = 100000
_MAX_ARC_DEPTH = 4
_MAX_MAD_BYTES = 32 << 20
_MAD_MAGIC = b"mad\x00200\0"


# ====================================================================== ARC containers
def _align(p, n=0x20):
    return (p + n - 1) // n * n


def _arc_entries(data, base=0, end=None):
    """One ARC level at data[base:end] (noesis-llsifac LoveLive_PAC.bms / R18 arc_inventory layout, little-endian):
    0x00 'ARC\\0', 0x08 u32 files, 0x30 u32 offsets[files]; pad 0x20; per file: char[4] type, u16, u16 idx,
    u32 hash, u16, u16 nsize, u32, name[nsize]; pad 0x20; at offsets[i]: u32 size, u32 data offset (from that
    pair). Returned offsets are absolute: 'record' is the size/offset pair, 'offset' the data."""
    end = len(data) if end is None else end
    if end - base < 0x30 or data[base:base + 4] != _ARC:
        raise ValueError("Invalid SIFAC ARC container.")
    files, = struct.unpack_from("<I", data, base + 8)
    if files > _MAX_ARC_ENTRIES or base + 0x30 + 4 * files > end:
        raise ValueError("Invalid SIFAC ARC entry count.")
    offsets = struct.unpack_from("<%dI" % files, data, base + 0x30)
    pos = _align(0x30 + 4 * files)
    out = []
    for index, rel in enumerate(offsets):
        at = base + rel
        if base + pos + 20 > end or at + 8 > end:
            raise ValueError("Invalid SIFAC ARC entry table.")
        tag = bytes(data[base + pos:base + pos + 4]).split(b"\0", 1)[0].decode("ascii", "replace")
        _, _, digest, _, nsize, _ = struct.unpack_from("<HHIHHI", data, base + pos + 4)
        name = bytes(data[base + pos + 20:base + pos + 20 + nsize]).split(b"\0", 1)[0].decode("utf-8", "replace")
        pos = _align(pos + 20 + nsize)
        size, local = struct.unpack_from("<II", data, at)
        start = at + local
        if start + size > end:
            raise ValueError("Invalid SIFAC ARC entry bounds.")
        out.append({"index": index, "type": tag, "name": name, "hash": "0x%08x" % digest, "record": at,
                    "offset": start, "size": size})
    return out


def _arc_tree(data, base=0, end=None, depth=0):
    """Every ARC level below data[base:end]; an entry whose data is itself an ARC gets 'children'."""
    entries = _arc_entries(data, base, end)
    for e in entries:
        if data[e["offset"]:e["offset"] + 4] == _ARC and depth < _MAX_ARC_DEPTH:
            e["children"] = _arc_tree(data, e["offset"], e["offset"] + e["size"], depth + 1)
    return entries


def _shader_groups(tree):
    """(pack name, archive index, SHG entry) in archive order: PAC -> <pack>.pac -> BlShaderArchive -> SHG."""
    for top in tree:
        for ai, arch in enumerate(top.get("children") or []):
            for g in arch.get("children") or []:
                if g["type"] == "SHG":
                    yield top["name"], ai, g


# ====================================================================== leaf names and feature classes
NEUTRAL = "GEOM"

# leaf root -> class.  Classes name one feature each; geometry / transforms are neutral so that they fold
# into whichever feature uses them.
_CLASS_RULES = [
    (r"T:tColorMap0$", "DIFFUSE"),
    (r"T:tColorMap\d+$", "TEX2"),
    (r"I:v2f\.Color$", "VCOLOR"),
    (r"I:IN\.Color$", "VCOLOR"),
    (r"U:vModifierColor$", "MODIFIER"),
    (r"U:vDiffuseColor$", "MODIFIER"),
    (r"T:tEnvMap$", "ENV"), (r"U:gEnvironmentColor$", "ENV"), (r"T:tEnvironmentCubeMap$", "ENV"),
    (r"U:gRimLight\w*$", "RIM"),
    (r"T:tMaskMap$", "MASK"),
    (r"T:tSpecularMap$", "SPECMAP"),
    (r"U:vSpecularParam(Fs)?$", "SPEC"),
    (r"U:vEmissionColor$", "EMIS"), (r"U:gEmissionColor$", "EMIS"), (r"I:v2f\.EmissionColor$", "EMIS"),
    (r"U:gProgramParam$", "PROGPARAM"),
    (r"U:vAmbientColor$", "AMBIENT"),
    (r"U:vDirLights$", "DIRLIGHT"), (r"U:vPointLights$", "POINTLIGHT"), (r"U:sLightCount$", "DIRLIGHT"),
    (r"T:tLightPrepass\w*$", "LIGHTPREPASS"),
    (r"T:tSsaoMap$", "SSAO"),
    (r"T:tShadowMap$", "SHADOW"), (r"U:vShadowParam$", "SHADOW"), (r"U:sShadowCastId$", "SHADOW"),
    (r"I:v2f\.vShadow\w*$", "SHADOW"),
    (r"U:vFogParam$", "FOG"), (r"I:v2f\.Fog\w*$", "FOG"),
    (r"U:vAtest$", "ATEST"),
    (r"T:tNormalMap$", "NORMALMAP"), (r"T:tLightMap$", "LIGHTMAP"), (r"T:tSssTexture$", "SSS"),
    (r"T:tCellLookAt$", "CELL"),
    (r"U:vTimeCount$", "TIME"),
    (r"U:gTestParameter$", "TESTPARAM"),
    (r"U:vTexCoord(Ofs|Scl)$", "UVXFORM"),
    (r"U:mPallet$|U:mPrevPallet$|U:nRefPallet$|U:mPalletOld$", "SKIN"),
    (r"U:vMorphWeights$|T:tMorphTexture\d$", "MORPH"),
    (r"U:mWLVPB?$|U:mLPI$", "SHADOW"),
    # neutral geometry: transforms, interpolated position/normal/texcoords, vertex attributes
    (r"U:m(W|WI|WIT|V|VI|P|VP|WV|WVP|PI|Tex)$", NEUTRAL),
    (r"I:v2f\.(vPosition|vNormal|pPosition|TexCoord\d|vTangent|vBinormal|vEye\w*|vWorld\w*)$", NEUTRAL),
    (r"I:IN\.(Position|Normal|TexCoord\d|Tangent|Binormal|BlendIndices|BlendWeight)\w*$", NEUTRAL),
    (r"U:vViewOfs$|U:vResolutionInfo2?$|U:vViewportAdjustRatio(Prev)?$", NEUTRAL),
]
_COMPILED = [(re.compile(p), c) for p, c in _CLASS_RULES]


def root(leaf):
    """'U:vFogParam[4]' -> ('U:vFogParam', '4'); 'T:tMaskMap.g' -> ('T:tMaskMap', 'g');
    'I:v2f.Color.x' -> ('I:v2f.Color', 'x')."""
    m = re.fullmatch(r"(.*)\[(\d+)\]", leaf)
    if m:
        return m.group(1), m.group(2)
    m = re.fullmatch(r"(.*)\.([xyzwrgba])", leaf)
    if m:
        return m.group(1), m.group(2)
    return leaf, ""


def leaf_class(leaf):
    r = root(leaf)[0] if ("." in leaf or "[" in leaf) else leaf
    for p, c in _COMPILED:
        if p.match(r):
            return c
    return "OTHER:" + r


# ====================================================================== dependency (SSA) pass over one variant
RGBA = "rgba"
XYZW = "xyzw"


def _regs(s):
    s = s.strip()
    m = re.fullmatch(r"([sv])\[(\d+):(\d+)\]", s)
    if m:
        return ["%s%d" % (m.group(1), k) for k in range(int(m.group(2)), int(m.group(3)) + 1)]
    if s == "vcc":
        return ["vcc_lo", "vcc_hi"]
    if s == "exec":
        return ["exec_lo", "exec_hi"]
    return [s]


def _strip(s):
    s = s.strip()
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    ab = s.startswith("|")
    if ab:
        s = s.strip("|")
    return s, neg, ab


class _Shadow:
    """An Ins view with dst/srcs filled in from the listing text (the decoder leaves them empty for SOP2/SOPC/SOPK)."""

    def __init__(self, i, dst, srcs):
        self.off, self.op, self.text, self.mods = i.off, i.op, i.text, i.mods
        self.dst, self.srcs = dst, srcs


class Node:
    __slots__ = ("op", "args", "off", "deps", "nid")

    def __init__(self, nid, op, args, off):
        self.nid, self.op, self.args, self.off = nid, op, args, off
        self.deps = None


class Analysis:
    """Dependency/SSA pass on top of sifac_shader_orb.Eval.  Leaves: ('L', name) | ('K', literal); nodes: ('N', Node).

    Branch regions merge the values written in them with the values before the branch (phi), so dependencies are
    a superset only where a branch skips code. LDS traffic (ds_*) is not modelled: a value spilled through LDS
    loses its dependencies here (an independent re-decode that models the 197 spilling pixel variants found the
    same sample lists, kills and features)."""

    def __init__(self, b):
        self.b = b
        self.meta = orb.orb(b)
        self.sh = orb.shdr(b)
        self.key = struct.unpack_from("<I", b, 0)[0]
        self.cs = self.sh["code_start"]
        self.ins = gcn.decode(b, self.cs)
        self.ev = orb.Eval(b, self.meta, self.sh)
        self.nodes = []
        self.val = {}          # reg -> arg
        self.lanes = {}
        self.samples = []      # dicts
        self.exports = []      # (target, [arg per channel], code_off, compr)
        self.kills = []        # (code_off, [args])
        self.branches = []
        self.union_mode = False
        self.unknown_ops = set()
        slot2name = {s["slot"]: s["name"] for s in self.meta["samplers"]}
        self.slot2name = slot2name
        if self.sh["type"] == 2:
            ins_ = [x for x in self.meta["inputs"] if not x["semantic"].startswith("S_")]
            self.attr = {k: (ins_[k]["name"] if k < len(ins_) else "attr%d" % k) for k in range(len(self.sh["sems"]))}
        else:
            self.attr = {}
            names = {i["semid"]: i["name"] for i in self.meta["inputs"]}
            for sem, vg, size, _ in self.sh["vin"]:
                for k in range(size):
                    self.val["v%d" % (vg + k)] = ("L", "I:%s.%s" % (names.get(sem, "sem%d" % sem), XYZW[k]))
        self.run()

    # ------------------------------------------------------------------ helpers
    def node(self, op, args, off):
        n = Node(len(self.nodes), op, tuple(args), off)
        self.nodes.append(n)
        return ("N", n)

    def get(self, s):
        s0, neg, ab = _strip(s)
        lit = orb.lit(s0)
        if lit is not None:
            a = ("K", lit)
        elif s0.startswith("attr"):
            m = re.fullmatch(r"attr(\d+)\.([xyzw])", s0)
            a = ("L", "I:%s.%s" % (self.attr.get(int(m.group(1)), "attr" + m.group(1)), m.group(2)))
        else:
            a = self.val.get(s0)
            if a is None:
                a = ("L", "R:" + s0)
        if ab:
            a = self.node("abs", [a], None)
        if neg:
            a = self.node("neg", [a], None)
        return a

    def has_op(self, a, prefix, depth):
        if a is None or a[0] != "N" or depth < 0:
            return False
        n = a[1]
        if n.op.startswith(prefix):
            return True
        return any(self.has_op(c, prefix, depth - 1) for c in n.args)

    def put(self, reg, a):
        if self.union_mode and reg in self.val:
            a = self.node("phi", [self.val[reg], a], None)
        for r in self.open:
            r["written"].add(reg)
        self.val[reg] = a

    @staticmethod
    def cb_leaf(label):
        m = re.fullmatch(r"CB\[(.*)\]", label)
        if not m:
            return "S:" + label
        x = m.group(1)
        m2 = re.fullmatch(r"(CB#\d+):(.*)", x)
        if m2:
            return "U:%s:%s" % (m2.group(1).replace("#", ""), m2.group(2))
        return "U:" + x

    # ------------------------------------------------------------------ main pass
    BR = ("s_cbranch_scc0", "s_cbranch_scc1", "s_cbranch_vccz", "s_cbranch_vccnz", "s_cbranch_execz",
          "s_cbranch_execnz", "s_branch")

    def regions(self):
        """Forward branch X->T with T inside the decoded code: (X, T) is conditionally executed.
        A branch whose target lies past the last decoded instruction (the all-lanes-killed skip to the end,
        decode stops at the first s_endpgm) does not make its range conditional for the exports.
        A backward branch is a loop: the pass then merges every later write (marked 'loop')."""
        last = self.ins[-1].off - self.cs if self.ins else 0
        self.cond = []
        self.loop_at = None
        for i in self.ins:
            if i.op in self.BR:
                tgt = int(i.text.split()[-1], 16) - self.cs
                x = i.off - self.cs
                if tgt <= x:
                    if self.loop_at is None:
                        self.loop_at = tgt
                elif tgt <= last:
                    self.cond.append((x, tgt))

    def conditional(self, off):
        if self.loop_at is not None and off >= self.loop_at:
            return True
        return bool(self.open) or any(x < off < t for x, t in self.cond)

    def close_regions(self, off):
        keep = []
        for r in self.open:
            if r["end"] is not None and r["end"] <= off:
                self.merge(r)
            else:
                keep.append(r)
        self.open = keep

    def merge(self, r):
        for reg in sorted(r["written"]):  # sorted: phi node numbering must not depend on string hashing
            old = r["snap"].get(reg)
            if old is not None and self.val.get(reg) is not old:
                self.val[reg] = self.node("phi", [old, self.val[reg]], None)

    def run(self):
        ev = self.ev
        self.exec_depth = 0
        self.exec_saves = set()
        self.controls = []
        self.open = []
        self.regions()
        for i in self.ins:
            op, t = i.op, i.text
            if op is None:
                self.unknown_ops.add(t[:40])
                continue
            off = i.off - self.cs
            self.close_regions(off)
            self.union_mode = self.loop_at is not None and off >= self.loop_at
            self.in_cond = self.conditional(off)
            try:
                self.step(i, op, t, off)
            finally:
                ev.run([i])
            if op in self.BR:
                tgt = int(t.split()[-1], 16) - self.cs
                last = self.ins[-1].off - self.cs
                if off < tgt <= last:
                    self.open.append({"end": tgt, "snap": dict(self.val), "written": set()})
        for r in list(self.open):
            if r["end"] is None:
                self.merge(r)
        self.open = []

    def step(self, i, op, t, off):
        ev = self.ev
        if op.startswith("s_") and not i.dst and not i.srcs and " " in t and op not in self.BR \
                and not op.startswith("s_waitcnt"):
            toks = [x.strip() for x in t.split(None, 1)[1].split(",")]
            if op.startswith(("s_cmp", "s_bitcmp")):
                i = _Shadow(i, None, toks)
            else:
                i = _Shadow(i, toks[0], toks[1:])
        if op.startswith("s_buffer_load"):
            dst = _regs(i.dst)
            # label the loaded dwords exactly as orb.Eval does (same cbmap / register labels)
            base_ofs = int(i.srcs[1], 16) * 4 if i.srcs[1].startswith("0x") else None
            lab = ev.r.get(_regs(i.srcs[0])[0], "?")
            m = re.fullmatch(r"CB#(\d+)", lab)
            cmap = ev.cbmap.get(int(m.group(1)), {}) if m else {}
            tag = "" if (m and m.group(1) == "0") else (lab + ":")
            for k, d in enumerate(dst):
                if base_ofs is None:
                    leaf = "U:%s?dyn" % lab
                else:
                    leaf = self.cb_leaf("CB[%s%s]" % (tag, cmap.get(base_ofs + 4 * k, "0x%x" % (base_ofs + 4 * k))))
                self.put(d, ("L", leaf))
            return
        if op.startswith("s_load"):
            for d in _regs(i.dst or ""):
                if d:
                    self.val[d] = ("L", "RES")
            return
        if op == "v_writelane_b32":
            mm = re.fullmatch(r"v_writelane_b32 (v\d+), (\S+), v(\d+)", t)
            self.lanes[(mm.group(1), int(mm.group(3)) - 128)] = self.get(mm.group(2))
            return
        if op == "v_readlane_b32":
            mm = re.fullmatch(r"v_readlane_b32 (s\d+), (v\d+), \?(\d+)", t)
            self.put(mm.group(1), self.lanes.get((mm.group(2), int(mm.group(3)) - 128), ("L", "R:lane")))
            return
        if op in self.BR:
            self.branches.append("%#x: %s" % (off, t))
            cond = {"s_cbranch_scc0": ["scc"], "s_cbranch_scc1": ["scc"], "s_cbranch_vccz": ["vcc_lo", "vcc_hi"],
                    "s_cbranch_vccnz": ["vcc_lo", "vcc_hi"]}.get(op, [])
            self.controls.append((off, t, [self.val.get(r, ("L", "R:" + r)) for r in cond]))
            return
        if op in ("s_endpgm", "s_waitcnt", "s_nop", "s_sendmsg", "s_barrier", "s_setprio", "s_sleep", "s_trap",
                  "s_ttracedata", "s_icache_inv", "s_dcache_inv") or op.startswith("s_waitcnt"):
            return
        if op == "exp":
            vals = []
            for v in i.srcs:
                vals.append(None if v == "off" else self.get(v))
            self.exports.append((i.dst, vals, off, "compr" in t, "vm" in t))
            return
        if op.startswith("v_interp"):
            self.put(i.dst, self.get(i.srcs[0]))
            return
        if op.startswith("image_"):
            addr0 = int(i.srcs[0][1:])
            r0 = _regs(i.srcs[1])[0]
            s0 = _regs(i.srcs[2])[0]
            rl, sl = ev.r.get(r0, "?"), ev.r.get(s0, "?")
            m = re.fullmatch(r"T#(\d+)", rl)
            slot = int(m.group(1)) if m else None
            name = self.slot2name.get(slot, rl if slot is None else "slot%d" % slot)
            dmask = i.mods.get("dmask", 15)
            # address layout (GCN3 MIMG): [bias][zcompare] coords [lod]; coords are 3 for a cube lookup
            # (coordinates produced by v_cube*), else 2.
            base = op
            pre = (1 if ("_b" in base.replace("image_sample", "")) else 0) + \
                  (1 if base.replace("image_sample", "").startswith("_c") else 0)
            post = 1 if base.endswith("_l") else 0
            cand = [self.val.get("v%d" % (addr0 + pre + k)) for k in range(3)]
            # cube: the two face coordinates come from v_cubesc / v_cubetc (GCN3 cube lookup sequence)
            cube = self.has_op(cand[0], "v_cubesc", 4) and self.has_op(cand[1], "v_cubetc", 4)
            ncoord = 3 if cube else 2
            regs = ["v%d" % (addr0 + k) for k in range(pre + ncoord + post)]
            addr = [self.get(r) for r in regs]
            sn = self.node("sample:%s" % name, addr, off)
            kind = "cube" if cube else "2d"
            chans = [c for k, c in enumerate(RGBA) if dmask >> k & 1]
            self.samples.append(dict(off=off, op=op, tex=name, slot=slot, sampler_label=sl, dmask=dmask,
                                     chans="".join(chans), node=sn, text=t, kind=kind, cond=self.union_mode))
            for d, c in zip(_regs(i.dst), chans):
                self.put(d, ("L", "T:%s.%s" % (name, c)))
            return
        # generic ALU (scalar or vector)
        srcs = list(i.srcs)
        if op.startswith("v_cmpx"):
            args = [self.get(x) for x in srcs]
            self.kills.append((off, args, t))
            n = self.node(op, args, off)
            for d in ("vcc_lo", "vcc_hi", "exec_lo", "exec_hi"):
                self.val[d] = n
            return
        if op == "s_mov_b64" and i.srcs and i.srcs[0] == "exec" and i.dst:
            self.exec_saves.add(i.dst)
            for d in _regs(i.dst):
                self.val[d] = ("L", "EXEC")
            return
        if op.startswith("s_and") and i.dst in self.exec_saves and i.srcs and i.srcs[0] == i.dst:
            # s_andn2_b64 sX, sX, cond / s_and_b64 sX, sX, cond on the prologue exec copy = pixel kill
            args = [self.get(r) for r in _regs(i.srcs[1])]
            self.kills.append((off, args, t))
            return
        if "saveexec" in op:
            self.open.append({"end": None, "exec": True, "snap": dict(self.val), "written": set()})
        elif op in ("s_or_b64", "s_mov_b64") and i.dst == "exec" and i.srcs and \
                not (op == "s_mov_b64" and i.srcs[0] in self.exec_saves):
            for r in reversed(self.open):
                if r.get("exec"):
                    self.open.remove(r)
                    self.merge(r)
                    break
        args = []
        for x in srcs:
            for r in (_regs(x) if re.fullmatch(r"-?\|?[sv]\[\d+:\d+\]\|?|vcc|exec", x.strip()) else [x]):
                args.append(self.get(r))
        if op in ("v_mac_f32", "v_mac_legacy_f32"):
            args.append(self.get(i.dst))
        if op.startswith("s_") and op in ("s_cselect_b32", "s_cselect_b64", "s_addc_u32", "s_subb_u32",
                                           "s_cbranch_scc0"):
            args.append(self.val.get("scc", ("L", "R:scc")))
        if i.mods.get("clamp"):
            opn = op + ".sat"
        else:
            opn = op
        if i.mods.get("omod"):
            opn += {1: ".x2", 2: ".x4", 3: ".d2"}[i.mods["omod"]]
        n = self.node(opn, args, off)
        dsts = []
        if i.dst:
            for part in i.dst.split(","):
                part = part.strip()
                if part:
                    dsts.extend(_regs(part))
        if op.startswith("v_cmp") or op.startswith("s_cmp") or op.startswith("s_bitcmp"):
            if not i.dst:
                dsts = ["scc"]
        elif op.startswith("s_") and op not in ("s_mov_b32", "s_mov_b64", "s_movk_i32"):
            dsts = dsts + ["scc"]
        for d in dsts:
            self.put(d, n)

    # ------------------------------------------------------------------ queries
    def deps(self, a):
        if a is None:
            return frozenset()
        k, x = a
        if k == "K":
            return frozenset()
        if k == "L":
            return frozenset((x,)) if not x.startswith(("RES", "R:")) else frozenset()
        if x.deps is not None:
            return x.deps
        # iterative to avoid recursion limits
        stack = [x]
        while stack:
            n = stack[-1]
            pending = [c[1] for c in n.args if c and c[0] == "N" and c[1].deps is None]
            if pending:
                stack.extend(pending)
                continue
            s = set()
            for c in n.args:
                if not c:
                    continue
                if c[0] == "L" and not c[1].startswith(("RES", "R:")):
                    s.add(c[1])
                elif c[0] == "N":
                    s |= c[1].deps
            n.deps = frozenset(s)
            stack.pop()
        return x.deps


# ====================================================================== per-variant record and formulas
def _comps(leaves):
    """{root: 'xyzw' / [array indices] / channels} from a leaf set."""
    out = collections.defaultdict(set)
    for lf in leaves:
        r, c = root(lf)
        out[r].add(c)
    return {r: "".join(sorted(c)) if all(len(x) == 1 for x in c) else sorted(c, key=lambda x: (len(x), x))
            for r, c in sorted(out.items())}


def _render(a, ana, max_lines=400):
    """Render one output value as let-bound lines.  A sub-expression whose leaves belong to at most one
    feature class (geometry leaves are neutral) is collapsed to CLASS{roots}; mixed nodes are printed as
    op@code_offset(args).  Offsets are relative to the code start of the variant."""
    lines = []
    names = {}
    uses = collections.Counter()

    def classes(arg):
        return {leaf_class(x) for x in ana.deps(arg)} - {NEUTRAL}

    def count(arg, seen):
        if arg is None or arg[0] != "N":
            return
        n = arg[1]
        uses[n.nid] += 1
        if n.nid in seen:
            return
        seen.add(n.nid)
        if len(classes(arg)) > 1:
            for c in n.args:
                count(c, seen)

    count(a, set())

    def term(arg):
        if arg is None:
            return "off"
        k, x = arg
        if k == "K":
            return x
        cl = classes(arg)
        if len(cl) <= 1:
            deps = ana.deps(arg)
            rs = sorted({root(d)[0] for d in deps})
            label = (next(iter(cl)) if cl else "GEOM")
            if k == "L":
                return x
            if not rs:
                return "CONST"
            return "%s{%s}" % (label, ",".join(rs))
        n = x
        if n.nid in names:
            return names[n.nid]
        txt = "%s%s(%s)" % (n.op, ("@%#x" % n.off) if n.off is not None else "", ", ".join(term(c) for c in n.args))
        if uses[n.nid] > 1 and len(lines) < max_lines:
            nm = "t%d" % n.nid
            lines.append("%s = %s" % (nm, txt))
            names[n.nid] = nm
            return nm
        return txt

    top = term(a)
    if len(lines) >= max_lines:
        lines.append("... (truncated)")
    return lines, top


def formula(ana):
    """Every output (and kill condition) of a decoded variant as text lines."""
    out = []
    if ana.sh["type"] == 2:
        for tg, vals, off, compr, vm in ana.exports:
            chans = vals
            if compr:
                # v_cvt_pkrtz packs (r,g) in src0 and (b,a) in src1
                packed = []
                for v in vals[:2]:
                    if v is not None and v[0] == "N" and v[1].op.startswith("v_cvt_pkrtz"):
                        packed.extend(v[1].args[:2])
                    else:
                        packed.extend([v, v])
                chans = packed
            for ch, v in zip("rgba", chans):
                if v is None:
                    continue
                lines, top = _render(v, ana)
                out.append("%s.%s (exp @%#x)" % (tg, ch, off))
                out.extend("    " + x for x in lines)
                out.append("    = " + top)
        for off, args, t in ana.kills:
            for v in args:
                lines, top = _render(v, ana)
                out.append("KILL @%#x (%s): condition" % (off, t))
                out.extend("    " + x for x in lines)
                out.append("    = " + top)
    else:
        for tg, vals, off, compr, vm in ana.exports:
            for ch, v in zip("xyzw", vals):
                if v is None:
                    continue
                lines, top = _render(v, ana)
                out.append("%s.%s (exp @%#x)" % (ana.outname.get(tg, tg), ch, off))
                out.extend("    " + x for x in lines)
                out.append("    = " + top)
    return out


def variant_record(blob, abs_off=0):
    """Decode one SHP variant (bytes) found at abs_off in the archive. Returns (record, Analysis)."""
    ana = Analysis(blob)
    meta, sh = ana.meta, ana.sh
    cs = ana.cs
    rec = {"key": "%#x" % ana.key, "shpOffset": "%#x" % abs_off, "size": "%#x" % len(blob),
           "sha256": hashlib.sha256(blob).hexdigest()[:16], "codeStart": "%#x" % (abs_off + cs),
           "type": {1: "vertex", 2: "fragment"}.get(sh["type"], sh["type"])}
    rec["declared"] = {
        "samplers": {s["name"]: s["slot"] for s in meta["samplers"]},
        "constants": {c["name"]: ["%#x" % c["offset"], "%#x" % c["size"]] for c in meta["constants"]},
        "constantDefaults": {c["name"]: c["default"].hex() for c in meta["constants"] if c["default"] is not None},
        "inputs": [[i["name"], i["semantic"] + str(i["semindex"])] for i in meta["inputs"]],
        "outputs": [[o["name"], o["semantic"] + str(o["semindex"])] for o in meta["outputs"]]}
    outname = {}
    if sh["type"] == 1:
        outs = [o for o in meta["outputs"] if o["semantic"] != "S_POSITION"]
        for k, (sem, prm) in enumerate(sh["exp"]):
            if k < len(outs):
                outname["param%d" % prm] = outs[k]["name"]
    ana.outname = outname
    ex = {}
    color = set()
    for tg, vals, off, compr, vm in ana.exports:
        name = outname.get(tg, tg)
        if compr:
            chans = []
            for v in vals[:2]:
                if v is not None and v[0] == "N" and v[1].op.startswith("v_cvt_pkrtz"):
                    chans.extend(v[1].args[:2])
                else:
                    chans.extend([v, v])
            labels = "rgba"
        else:
            chans, labels = vals, ("rgba" if sh["type"] == 2 else "xyzw")
        per = {}
        for c, v in zip(labels, chans):
            if v is None:
                continue
            d = ana.deps(v)
            per[c] = _comps(d)
            if tg.startswith("mrt"):
                color |= d
        ex[name] = {"exp": "%#x" % off, "compr": compr, "channels": per}
    rec["exports"] = ex
    kill = set()
    for off, args, t in ana.kills:
        for v in args:
            kill |= ana.deps(v)
    rec["kill"] = [{"at": "%#x" % off, "text": t} for off, args, t in ana.kills]
    rec["killDeps"] = _comps(kill)
    smp = []
    for s in ana.samples:
        smp.append({"tex": s["tex"], "slot": s["slot"], "chans": s["chans"], "kind": s["kind"], "op": s["op"],
                    "at": "%#x" % s["off"], "addr": sorted({root(d)[0] for d in ana.deps(s["node"])}),
                    "conditional": s["cond"]})
    rec["samples"] = smp
    ctrl = set()
    for off, t, c in ana.controls:
        for v in c:
            ctrl |= ana.deps(v)
    rec["controlDeps"] = sorted({root(d)[0] for d in ctrl})
    rec["colorDeps"] = _comps(color)
    if ana.branches:
        rec["branches"] = len(ana.branches)
    if ana.loop_at is not None:
        rec["loop"] = "%#x" % ana.loop_at
    if ana.unknown_ops:
        rec["undecoded"] = sorted(ana.unknown_ops)
    return rec, ana


# ====================================================================== feature predicates (one variant record)
# feature id -> (plain name, description of the code evidence)
FEATURES = {
    # fragment programs
    "diffuse_texture": ("diffuse texture", "tColorMap0 is sampled and reaches the colour export"),
    "interpolated_color": ("vertex/modifier colour multiply", "v2f.Color (the vertex program's Color output) reaches the colour export"),
    "env_cube_reflection": ("environment cube reflection", "tEnvMap sampled through v_cubesc/v_cubetc (cube lookup) and reaches the colour"),
    "env_2d_reflection": ("environment 2D (sphere) reflection", "tEnvMap sampled with 2D coordinates and reaches the colour"),
    "rim_light": ("rim light", "gRimLightColor / gRimLightParameter reach the colour export"),
    "mask_map": ("mask map", "tMaskMap is sampled and reaches the colour export"),
    "specular_map": ("specular map", "tSpecularMap is sampled and reaches the colour export"),
    "specular_highlight": ("specular highlight", "vSpecularParamFs reaches the colour export"),
    "emission": ("emission colour", "vEmissionColor / gEmissionColor reach the colour export"),
    "program_param": ("program parameter (gProgramParam)", "gProgramParam reaches the colour export"),
    "ambient": ("ambient light", "vAmbientColor reaches the colour export"),
    "directional_lights": ("directional lights", "vDirLights reach the colour export"),
    "point_lights": ("point lights", "vPointLights reach the colour export"),
    "light_prepass": ("light pre-pass buffers", "tLightPrepassDiffuse / tLightPrepassSpecular reach the colour"),
    "ssao": ("screen-space ambient occlusion", "tSsaoMap (screen position) reaches the colour"),
    "shadow_receive": ("shadow map receive", "tShadowMap / vShadowParam reach the colour"),
    "fog": ("distance fog", "vFogParam reaches the colour export"),
    "alpha_test": ("alpha test (discard)", "pixel kill: s_andn2 of the prologue exec copy or v_cmpx"),
    "normal_map": ("normal map", "tNormalMap / tNormalMap2 reach the colour"),
    "light_map": ("light map", "tLightMap reaches the colour"),
    "sss": ("subsurface scattering texture", "tSssTexture reaches the colour"),
    "cell_shading": ("cell (toon) lookup", "tCellLookAt reaches the colour"),
    "time": ("time animation", "vTimeCount is read"),
    "test_param": ("test parameter", "gTestParameter reaches the colour"),
    "fur": ("fur shells", "tFurMap0 / v2f.furRatio / vFsFurParamter (fragment) or IN.furRatio / vFurParameter / "
            "vVsFurVelocity (vertex) reach the colour, kill or an output"),
    "uv_time_scroll_fs": ("texture scroll over time (pixel)", "vTimeCount reaches the address of a sample whose result reaches the colour"),
    "map_scroll": ("scrolling normal/mask maps", "gNormalScroll* / gNormalUvAdjust* / gMaskScroll / gMaskUvAdjust reach "
                   "the address of a tNormalMap/tNormalMap2/tMaskMap sample"),
    "env_box_projection": ("box-projected environment cube", "vCubePos / vCubeSize reach the tEnvMap sample address"),
    "anisotropic_specular": ("anisotropic (hair-like) specular", "gAnisotropicShift / gAnisotropicSpecular1/2 reach the colour"),
    "water_base_color": ("water/sea base colour", "gBaseColor reaches the colour"),
    "monitor_emission_param": ("monitor emission parameter", "gProgramEmissionParam reaches the colour"),
    "mesh_dir": ("mesh direction vector (gMeshDir)", "gMeshDir reaches the colour"),
    "extra_render_targets": ("extra render targets", "exports to mrt1 or higher"),
    # vertex programs
    "vertex_color": ("vertex colour attribute", "IN.Color reaches an output"),
    "modifier_color": ("material modifier colour", "vModifierColor reaches an output"),
    "diffuse_color_vs": ("diffuse colour uniform", "vDiffuseColor reaches an output"),
    "uv_transform": ("UV offset/scale", "vTexCoordOfs / vTexCoordScl reach a texcoord output"),
    "uv_time_scroll": ("UV time scroll", "vTimeCount reaches a texcoord output"),
    "skinning": ("skinning", "IN.BlendIndices*/IN.BlendWeight* (palette rows fetched with tbuffer_load_format_xyz indexed "
                 "by the blend index) or mPallet reach an output"),
    "morph": ("morph targets", "vMorphWeights / tMorphTexture* reach the position"),
    "shadow_coords": ("shadow-map coordinates", "mWLVP / mWLVPB reach an output"),
    "fog_vs": ("vertex fog", "vFogParam reaches an output of the vertex program"),
    "texcoord1": ("second texcoord input (IN.TexCoord1)", "IN.TexCoord1 reaches an output or the address of a texture "
                  "fetch; the evidence names the fetched textures (sampleAddressOf), e.g. tMorphTexture"),
    "emission_vs": ("emission via vertex program", "vEmissionColor reaches an output of the vertex program"),
}

_KNOWN_ROOTS = {
    "T:tColorMap0", "I:v2f.Color", "T:tEnvMap", "U:gEnvironmentColor", "U:gRimLightColor", "U:gRimLightParameter",
    "T:tMaskMap", "T:tSpecularMap", "U:vSpecularParamFs", "U:vEmissionColor", "U:gEmissionColor",
    "I:v2f.EmissionColor", "U:gProgramParam", "U:vAmbientColor", "U:vDirLights", "U:vPointLights",
    "T:tLightPrepassDiffuse", "T:tLightPrepassSpecular", "T:tSsaoMap", "T:tShadowMap", "U:vShadowParam",
    "U:sShadowCastId", "U:vFogParam", "U:vAtest", "T:tNormalMap", "T:tNormalMap2", "T:tLightMap", "T:tSssTexture",
    "T:tCellLookAt", "U:vTimeCount", "U:gTestParameter", "T:tFurMap0",
    "I:IN.Color", "U:vModifierColor", "U:vDiffuseColor", "U:vTexCoordOfs", "U:vTexCoordScl", "U:mPallet",
    "U:mPrevPallet", "U:vMorphWeights", "U:mWLVP", "U:mWLVPB", "I:IN.TexCoord1",
    "I:v2f.LightDepth", "I:v2f.ShadowTexCoord", "I:v2f.furRatio", "U:vFsFurParamter", "I:IN.furRatio",
    "U:vFurParameter", "U:vVsFurVelocity", "U:gAnisotropicShift", "U:gAnisotropicSpecular1", "U:gAnisotropicSpecular2",
    "U:gBaseColor", "U:gProgramEmissionParam", "U:gMeshDir", "U:gNormalScroll", "U:gNormalScroll2",
    "U:gNormalUvAdjust", "U:gNormalUvAdjust2", "U:gMaskScroll", "U:gMaskUvAdjust", "U:vCubePos", "U:vCubeSize",
}
_KNOWN_PREFIX = ("I:IN.Indices", "I:IN.Weights", "T:tMorphTexture")
_GEOM_PREFIX = ("U:mW", "U:mV", "U:mP", "U:mTex", "I:v2f.vPosition", "I:v2f.vNormal", "I:v2f.pPosition",
                "I:v2f.TexCoord", "I:IN.Position", "I:IN.Normal", "I:IN.TexCoord0", "I:IN.Tangent", "I:IN.Binormal",
                "I:IN.BlendIndices", "I:IN.BlendWeight", "U:vViewOfs", "U:vResolutionInfo", "U:vViewportAdjust",
                "I:v2f.vTangent", "I:v2f.vBinormal", "I:v2f.wPosition", "I:v2f.wNormal")


def variant_features(rec):
    """Return {feature_id: evidence dict} for one variant record of variant_record()."""
    f = {}
    if rec["type"] == "fragment":
        color = set(rec["colorDeps"])
        used = color | set(rec["killDeps"])
        samples = {}
        for s in rec["samples"]:
            samples.setdefault(s["tex"], []).append(s)
        # roots that reach the address of a sample whose result reaches the colour or the kill
        addr = {}
        for s in rec["samples"]:
            if "T:" + s["tex"] in used:
                for a in s["addr"]:
                    addr.setdefault(a, set()).add(s["tex"])
        allr = used | set(addr)

        def has(*roots):
            return [r for r in roots if r in color]

        def smp(tex):
            return [{"at": s["at"], "chans": s["chans"], "kind": s["kind"], "addr": s["addr"]} for s in samples.get(tex, [])]

        if has("T:tColorMap0"):
            f["diffuse_texture"] = {"samples": smp("tColorMap0"), "channels": rec["colorDeps"]["T:tColorMap0"]}
        if has("I:v2f.Color"):
            f["interpolated_color"] = {"channels": rec["colorDeps"]["I:v2f.Color"]}
        if has("T:tEnvMap"):
            kinds = {s["kind"] for s in samples.get("tEnvMap", [])}
            key = "env_cube_reflection" if "cube" in kinds else "env_2d_reflection"
            f[key] = {"samples": smp("tEnvMap"), "color": rec["colorDeps"].get("U:gEnvironmentColor")}
        r = has("U:gRimLightColor", "U:gRimLightParameter")
        if r:
            f["rim_light"] = {r_: rec["colorDeps"][r_] for r_ in r}
        if has("T:tMaskMap"):
            f["mask_map"] = {"samples": smp("tMaskMap"), "channels": rec["colorDeps"]["T:tMaskMap"]}
        if has("T:tSpecularMap"):
            f["specular_map"] = {"samples": smp("tSpecularMap"), "channels": rec["colorDeps"]["T:tSpecularMap"]}
        if has("U:vSpecularParamFs"):
            f["specular_highlight"] = {"components": rec["colorDeps"]["U:vSpecularParamFs"]}
        e = has("U:vEmissionColor", "U:gEmissionColor", "I:v2f.EmissionColor")
        if e:
            f["emission"] = {x: rec["colorDeps"][x] for x in e}
        if has("U:gProgramParam"):
            f["program_param"] = {"components": rec["colorDeps"]["U:gProgramParam"]}
        if has("U:vAmbientColor"):
            f["ambient"] = {"components": rec["colorDeps"]["U:vAmbientColor"]}
        if has("U:vDirLights"):
            f["directional_lights"] = {}
        if has("U:vPointLights"):
            f["point_lights"] = {}
        lp = has("T:tLightPrepassDiffuse", "T:tLightPrepassSpecular")
        if lp:
            f["light_prepass"] = {"textures": lp}
        if has("T:tSsaoMap"):
            f["ssao"] = {"samples": smp("tSsaoMap")}
        sh = has("T:tShadowMap", "U:vShadowParam", "U:sShadowCastId", "I:v2f.LightDepth", "I:v2f.ShadowTexCoord")
        if sh:
            f["shadow_receive"] = {"roots": sh, "samples": len(samples.get("tShadowMap", []))}
        if has("U:vFogParam") or any(x.startswith("I:v2f.Fog") for x in color):
            f["fog"] = {"components": rec["colorDeps"].get("U:vFogParam")}
        if rec["kill"]:
            f["alpha_test"] = {"kill": rec["kill"], "deps": sorted(rec["killDeps"])}
        nm = has("T:tNormalMap", "T:tNormalMap2")
        if nm:
            f["normal_map"] = {"textures": nm}
        if has("T:tLightMap"):
            f["light_map"] = {"samples": smp("tLightMap")}
        if has("T:tSssTexture"):
            f["sss"] = {"samples": smp("tSssTexture")}
        if has("T:tCellLookAt"):
            f["cell_shading"] = {"samples": smp("tCellLookAt")}
        if "U:vTimeCount" in addr:
            f["uv_time_scroll_fs"] = {"sampleAddressOf": sorted(addr["U:vTimeCount"])}
        if "U:vTimeCount" in used:
            f["time"] = {}
        ns = [x for x in ("U:gNormalScroll", "U:gNormalScroll2", "U:gNormalUvAdjust", "U:gNormalUvAdjust2",
                          "U:gMaskScroll", "U:gMaskUvAdjust") if x in addr]
        if ns:
            f["map_scroll"] = {x: sorted(addr[x]) for x in ns}
        bp = [x for x in ("U:vCubePos", "U:vCubeSize") if x in allr]
        if bp:
            f["env_box_projection"] = {x: sorted(addr.get(x, ())) for x in bp}
        if has("U:gTestParameter"):
            f["test_param"] = {"components": rec["colorDeps"]["U:gTestParameter"]}
        fu = [x for x in ("T:tFurMap0", "I:v2f.furRatio", "U:vFsFurParamter") if x in used]
        if fu:
            f["fur"] = {"roots": fu}
        an = has("U:gAnisotropicShift", "U:gAnisotropicSpecular1", "U:gAnisotropicSpecular2")
        if an:
            f["anisotropic_specular"] = {"roots": an}
        if has("U:gBaseColor"):
            f["water_base_color"] = {"components": rec["colorDeps"]["U:gBaseColor"]}
        if has("U:gProgramEmissionParam"):
            f["monitor_emission_param"] = {"components": rec["colorDeps"]["U:gProgramEmissionParam"]}
        if has("U:gMeshDir"):
            f["mesh_dir"] = {"components": rec["colorDeps"]["U:gMeshDir"]}
        if any(k.startswith("mrt") and k != "mrt0" for k in rec["exports"]):
            f["extra_render_targets"] = {"targets": sorted(k for k in rec["exports"] if k.startswith("mrt"))}
        for x in sorted(allr):
            if x not in _KNOWN_ROOTS and not x.startswith(_GEOM_PREFIX + _KNOWN_PREFIX):
                f[("texture:" if x.startswith("T:") else "uniform:" if x.startswith("U:") else "input:") + x[2:]] = {}
    else:
        outs = {}
        for name, e in rec["exports"].items():
            s = set()
            for ch in e["channels"].values():
                s |= set(ch)
            outs[name] = s
        allr = set().union(*outs.values()) if outs else set()
        for s in rec["samples"]:
            allr |= set(s["addr"])
            allr.add("T:" + s["tex"])

        def where(root_):
            return sorted(n for n, s in outs.items() if root_ in s)

        if "I:IN.Color" in allr:
            f["vertex_color"] = {"outputs": where("I:IN.Color")}
        if "U:vModifierColor" in allr:
            f["modifier_color"] = {"outputs": where("U:vModifierColor")}
        if "U:vDiffuseColor" in allr:
            f["diffuse_color_vs"] = {"outputs": where("U:vDiffuseColor")}
        uv = [r for r in ("U:vTexCoordOfs", "U:vTexCoordScl") if r in allr]
        if uv:
            f["uv_transform"] = {"outputs": sorted(set(where("U:vTexCoordOfs") + where("U:vTexCoordScl")))}
        if "U:vTimeCount" in allr:
            f["uv_time_scroll" if any("TexCoord" in n for n in where("U:vTimeCount")) else "time"] = {
                "outputs": where("U:vTimeCount")}
        sk = sorted(x for x in allr if x.startswith(("I:IN.Indices", "I:IN.Weights")) or x in ("U:mPallet", "U:mPrevPallet"))
        if sk:
            f["skinning"] = {"roots": sk, "outputs": sorted({n for x in sk for n in where(x)})}
        fu = [x for x in ("I:IN.furRatio", "U:vFurParameter", "U:vVsFurVelocity") if x in allr]
        if fu:
            f["fur"] = {"roots": fu, "outputs": sorted({n for x in fu for n in where(x)})}
        if "U:vMorphWeights" in allr or any(x.startswith("T:tMorphTexture") for x in allr):
            f["morph"] = {}
        if "U:mWLVP" in allr or "U:mWLVPB" in allr:
            f["shadow_coords"] = {"outputs": sorted(set(where("U:mWLVP") + where("U:mWLVPB")))}
        if "U:vFogParam" in allr:
            f["fog_vs"] = {"outputs": where("U:vFogParam")}
        if "I:IN.TexCoord1" in allr:
            f["texcoord1"] = {"outputs": where("I:IN.TexCoord1"),
                              "sampleAddressOf": sorted({s["tex"] for s in rec["samples"] if "I:IN.TexCoord1" in s["addr"]})}
        if "U:vEmissionColor" in allr:
            f["emission_vs"] = {"outputs": where("U:vEmissionColor")}
        for x in sorted(allr):
            if x not in _KNOWN_ROOTS and not x.startswith(_GEOM_PREFIX + _KNOWN_PREFIX):
                f[("texture:" if x.startswith("T:") else "uniform:" if x.startswith("U:") else "input:") + x[2:]] = {}
    return f


# ====================================================================== constant / texture sources (code anchors)
# Engine uniform registry: eboot table 0x48d590 (base r14 = ctx+0x30), one row per named registration
# (call site, name string, ctx field and the lea that addresses it; '-' = no field). R18 D1c c19.
_UNIFORM_REGISTRY = """\
0x48d7d8 0x63b828 mW -
0x48d814 0x63b82b mWI ctx+0x40 (lea@0x48d7fe)
0x48d853 0x63b82f mWIT ctx+0x80 (lea@0x48d83a)
0x48d89e 0x63b834 mV ctx+0x140 (lea@0x48d879)
0x48d8ec 0x63b837 mVI ctx+0x180 (lea@0x48d8c4)
0x48d937 0x63b83b mP ctx+0xc0 (lea@0x48d912)
0x48d976 0x63b83e mVP ctx+0x200 (lea@0x48d95d)
0x48d9bd 0x63b842 mWV ctx+0x1c0 (lea@0x48d982)
0x48d9fc 0x63b846 mWVP ctx+0x240 (lea@0x48d9e3)
0x48da3b 0x63b84b mWLVP ctx+0x340 (lea@0x48da22)
0x48da7a 0x63b851 mWLVPB ctx+0x380 (lea@0x48da61)
0x48dab9 0x63b858 mTex ctx+0x3c0 (lea@0x48daa0)
0x48db01 0x63b85d vModifierColor ctx+0x41c (lea@0x48dac5)
0x48db49 0x63b86c vDiffuseColor ctx+0x42c (lea@0x48db0d)
0x48db91 0x63b87a vAmbientColor ctx+0x44c (lea@0x48db55)
0x48dbd9 0x63b888 vEmissionColor ctx+0x43c (lea@0x48db9d)
0x48dc21 0x63b897 vSpecularParam ctx+0x45c (lea@0x48dbe5)
0x48dc5a 0x63b8a6 vTexCoordOfs ctx+0x484 (lea@0x48dc2d)
0x48dc93 0x63b8b3 vTexCoordScl ctx+0x504 (lea@0x48dc66)
0x48dccc 0x63b8c0 vViewOfs ctx+0x940 (lea@0x48dc9f)
0x48dd1a 0x63b8c9 vDirLights ctx+0x6ec (lea@0x48dcf2)
0x48dd5e 0x63b8d4 vPointLights ctx+0x77c (lea@0x48dd26)
0x48dd9d 0x63b8e1 nRefPallet ctx+0x8cc (lea@0x48dd84)
0x48dddc 0x63b8ec mPallet ctx+0x8d8 (lea@0x48ddc3)
0x48de11 0x63b8f4 mPrevPallet ctx+0x8e0 (lea@0x48dde8)
0x48de4d 0x63b900 tMorphTexture0 -
0x48de89 0x63b90f tMorphTexture1 -
0x48dec5 0x63b91e tMorphTexture2 -
0x48df01 0x63b92d tMorphTexture3 -
0x48df3d 0x63b93c tMorphTexture4 -
0x48df79 0x63b94b tMorphTexture5 -
0x48dfb8 0x63b95a vMorphWeights ctx+0x9b8 (lea@0x48df9f)
0x48dff9 0x63b968 vTimeCount ctx+0x46c (lea@0x48dfc4)
0x48e107 0x63b973 mPI ctx+0x100 (lea@0x48e0ee)
0x48e146 0x63b977 mLPI ctx+0x300 (lea@0x48e12d)
0x48e182 0x63b97c tColorMap0 -
0x48e1be 0x63b987 tex0 -
0x48e1f0 0x63b98c tex1 -
0x48e222 0x63b991 tex2 -
0x48e254 0x63b996 tex3 -
0x48e286 0x63b99b tex4 -
0x48e2b8 0x63b9a0 tex5 -
0x48e2ea 0x63b9a5 tex6 -
0x48e31c 0x63b9aa tex7 -
0x48e34e 0x63b9af tex8 -
0x48e380 0x63b9b4 tex9 -
0x48e3b2 0x63b9b9 tex10 -
0x48e3e4 0x63b9bf tex11 -
0x48e416 0x63b9c5 tex12 -
0x48e448 0x63b9cb tex13 -
0x48e47a 0x63b9d1 tex14 -
0x48e4ac 0x63b9d7 tex15 -
0x48e4eb 0x63b9dd tGrab ctx+0x640 (lea@0x48e4d2)
0x48e52a 0x63b9e3 tShadowMap ctx+0x638 (lea@0x48e511)
0x48e569 0x63b9ee tSsaoMap ctx+0x648 (lea@0x48e550)
0x48e5a8 0x63b9f7 tRefractMap ctx+0x650 (lea@0x48e58f)
0x48e5e7 0x63ba03 tRefractMapPrev ctx+0x658 (lea@0x48e5ce)
0x48e626 0x63ba13 tGBufferNormalMap ctx+0x660 (lea@0x48e60d)
0x48e665 0x63ba25 tGBufferDepthMap ctx+0x668 (lea@0x48e64c)
0x48e6a4 0x63ba36 tGBufferDepthMapDs ctx+0x670 (lea@0x48e68b)
0x48e6e3 0x63ba49 tGBufferVelocityMap ctx+0x678 (lea@0x48e6ca)
0x48e722 0x63ba5d tLightPrepassDiffuse ctx+0x690 (lea@0x48e709)
0x48e761 0x63ba72 tLightPrepassSpecular ctx+0x698 (lea@0x48e748)
0x48e7a0 0x63ba88 tMipmapTest ctx+0x6a0 (lea@0x48e787)
0x48e7df 0x63ba94 tDecalMap ctx+0x6a8 (lea@0x48e7c6)
0x48e81e 0x63ba9e tEnvironmentCubeMap ctx+0x6b0 (lea@0x48e805)
0x48e970 0x63bab2 sLightCount ctx+0x6e4 (lea@0x48e943)
0x48ea0f 0x63babe vAtest ctx+0x8ec (lea@0x48e9f6)
0x48ea4e 0x63bac5 vFogParam ctx+0x8f8 (lea@0x48ea35)
0x48ea87 0x63bacf vShadowParam ctx+0x974 (lea@0x48ea5a)
0x48eac0 0x63badc vResolutionInfo ctx+0x984 (lea@0x48ea93)
0x48eaf9 0x63baec vResolutionInfo2 ctx+0x994 (lea@0x48eacc)
0x48eb32 0x63bafd vDisplayGamma ctx+0x9a4 (lea@0x48eb05)
0x48eb6b 0x63bb0b vViewportAdjustRatio ctx+0x9d8 (lea@0x48eb3e)
0x48eba4 0x63bb20 vViewportAdjustRatioPrev ctx+0x9e8 (lea@0x48eb77)
0x48ebdd 0x63bb39 vDitherParam ctx+0x950 (lea@0x48ebb0)
0x48ec16 0x63bb46 vPbrParam ctx+0x960 (lea@0x48ebe9)
0x48ec55 0x63bb50 tBuiltinNormalMap ctx+0x6b8 (lea@0x48ec3c)
0x48ec94 0x63bb62 tBuiltinMetallicMap ctx+0x6c8 (lea@0x48ec7b)
0x48ecd3 0x63bb76 tBuiltinSpecularMap ctx+0x6c0 (lea@0x48ecba)
0x48ed12 0x63bb8a tBuiltinRoughnessMap ctx+0x6d0 (lea@0x48ecf9)
0x48ed51 0x63bb9f tBuiltinOcclusionMap ctx+0x6d8 (lea@0x48ed38)
0x48ed90 0x63bbb4 tGBufferPbrParameterMap ctx+0x680 (lea@0x48ed77)
0x48edcf 0x63bbcc tGBufferBaseColorMap -
"""
REGISTRY = {}
for _row in _UNIFORM_REGISTRY.splitlines():
    _call, _name_at, _name, _field = _row.split(" ", 3)
    REGISTRY[_name] = {"call": _call, "name": _name_at, "field": _field}
del _row, _call, _name_at, _name, _field

MATE_FED = {
    "vEmissionColor": "MATE +0x10 RGBA8 /255 -> M+0x5c..0x68 at BML load (0x460adb..0x460b06); upload vfunc+0xb8 0x4826b0 at "
                      "0x46c984..0x46c98f (DECISIONS 1.2). BMA clip code 10 rewrites RGB.",
    "vModifierColor": "MATE +0x18 RGBA8 -> M+0x58 (0x460ad2/0x460ad8); upload = pass x node N+0x44 x M+0x58 bytewise, /255, "
                      "vfunc+0xc0 0x4826e0 at 0x46c976 (DECISIONS 1.2). BMA codes 6/7 (A) and 9 (RGB).",
    "vSpecularParam": "MATE +0x1c RGB8, +0x24 f32 exponent -> M+0x48 -> vfunc+0xc8 0x482710 -> ctx+0x48c at 0x46c7db "
                      "(c19 RESULTS, refute-src uniform table).",
    "vTexCoordOfs": "MATE +0x28 2xf32 -> M+0x28 (0x460a14/0x460a19) -> vfunc+0xe0 0x482780 (ctx+0x4b4+8*set) at 0x46ecf0; "
                    "BMA codes 4/5 animate it (C19).",
    "vTexCoordScl": "MATE +0x30 2xf32 -> M+0x38 (0x46081e/0x460822) -> vfunc+0xe8 0x4827a0 (ctx+0x534+8*set) at 0x46ed05 (C19).",
    "vDiffuseColor": "vfunc+0xb0 0x482670 (RGBA8 via LUT); not written by the stage renderer 0x46c130; callers 0x444626/0x498364 "
                     "pass white (DECISIONS 1.2). No MATE field.",
}
ENGINE_CAT = [
    (r"^m(W|WI|WIT|V|VI|P|VP|WV|WVP|PI|Tex)$", "transform (engine)"),
    (r"^(mWLVP|mWLVPB|mLPI|vShadowParam|sShadowCastId|tShadowMap)$", "shadow (engine)"),
    (r"^(mPallet|mPrevPallet|nRefPallet)$", "skinning palette (engine)"),
    (r"^(vMorphWeights|tMorphTexture\d)$", "morph (engine)"),
    (r"^(vAmbientColor|vDirLights|vPointLights|sLightCount|tLightPrepassDiffuse|tLightPrepassSpecular)$",
     "lights (engine, from the stage LGT; CPU packing not traced)"),
    (r"^vFogParam$", "fog (engine, from the stage LGT fogData)"),
    (r"^vTimeCount$", "time (engine)"),
    (r"^vAtest$", "alpha test (engine; MAD w3/w4 bit 0x08, w7 bytes 2/3)"),
    (r"^tSsaoMap$", "SSAO buffer (engine): the 'ssaoGaus' RT, cleared to (1, 1, 1, 1); SSAO is off in Live (0x81b53, "
                    "0x8f152, 0x8f203, 0x903d7), so every stage variant reads 1"),
    (r"^(vResolutionInfo2?|vViewportAdjustRatio(Prev)?|vViewOfs|vDisplayGamma|vDitherParam|vPbrParam)$", "screen/view (engine)"),
]


# Non-registry material parameters that no stage MAD supplies (ANALYSIS2 3.1). A MAD
# property is copied once at load into the material's own parameter slot by name (0x462c20..0x462cfc -> 0x46eb60);
# a parameter no MAD row and no engine code writes stays all zero (the slot buffer is zero-filled and the shader's
# own default is copied only for descriptor byte +0x59, which nothing sets: 0x493852..0x49388c). The table records
# each declared constant's program default (OrbShdr default value block, sifac_shader_orb; constants[n]["defaults"],
# hex bytes per distinct value over the variants). That nothing sets +0x59 rests on byte writes only (ANALYSIS2
# 3.3), so the gate fails where an absent parameter without an engine write has a non-zero program default: there
# the zero fill and the program's own default differ (ll3monitor gProgramEmissionParam (1, 0, 0, 0)).
ABSENT_PARAMS = {
    "gProgramParam": {
        "from": "engine (stage model, every update)", "value": [1.0, 1.0, 0.0, 0.0],
        "detail": "not a MAD property and not in the registry 0x48d590. The name is bound only at 0x2f3ee (character "
                  "class init 0x2f0a0) and 0x23c9df (stage model constructor 0x23c590, vtable 0xc0b920). 0x23cb90 writes "
                  "(x, 1.0, 0, 0) on every material at every Stage update (0x23cbe5..0x23cc60); x = 0x875d0(GfxScene, "
                  "mask 1) = I + (1 - I) * B with B = stage brightness GfxScene+0x148, which is 1 when every op 60 of "
                  "the song is value 100 at frame 0 (sifac_stage_timeline gate), so the stage value is (1, 1, 0, 0). "
                  ".x multiplies the whole emission sum, .y gives the unlit key-0 diffuse factor 1 (ll3model-00000000 "
                  "@0x1a8 / @0x114). Open: the role of .y in lit variants (read from the table formula only)."},
    "sShadowCastId": {
        "from": "engine (per-material counter)", "value": None,
        "detail": "never a MAD property: program+0x90 starts at 0 (0x4ecf11); a MAD material row with w4 (+0x10) bit 7 "
                  "takes the next value of a global counter into M+0x88 and program+0x90 (0x462253..0x462268), copied "
                  "into the sShadowCastId slot at program setup (0x4ed070). The table counts it under shadow_receive, "
                  "which no stage variant reaches (key bit 3 = 0)."},
    "gProgramEmissionParam": {
        "from": "no source (zero)", "value": [0.0, 0.0, 0.0, 0.0],
        "detail": "no MAD property names it and neither the name nor its hash occurs in the eboot, so the zero fill of "
                  "an absent parameter holds (0x49385b). ll3monitor multiplies its whole emission sum by .x, so the "
                  "ll3monitor emission term is 0 (8 stage materials). Open: no data-driven name lookup outside the "
                  "eboot was searched. The ll3monitor program's own default is (1, 0, 0, 0) (OrbShdr default block), "
                  "copied only with descriptor +0x59 (ANALYSIS2 3.3), so the gate fails on these materials."},
}
ZERO_FILL = {"from": "no MAD value: zero fill (0x49385b)", "value": None}


def absent_param(name, defaults=None):
    """Source value of a declared non-registry parameter that a MAD shader entry does not give: the engine write of
    ABSENT_PARAMS, else the zero fill (value None = all zero, or an engine counter).

    ``defaults``: the program's declared defaults of the parameter (table constants[name]["defaults"], hex bytes),
    None when the table records none. 'programDefaults' lists the non-zero ones as float32 values; 'nonZeroDefault'
    is True when there is one and no engine code writes the parameter: the source draws the zero fill, not that
    default, and the gate fails on it (ANALYSIS2 3.1, 3.3, A10). It is None when the table records no defaults (not
    checked)."""
    out = dict(ABSENT_PARAMS.get(name, ZERO_FILL))
    if defaults is None:
        out["programDefaults"], out["nonZeroDefault"] = None, None
        return out
    nonzero = [bytes.fromhex(d) for d in defaults if any(bytes.fromhex(d))]
    out["programDefaults"] = [list(struct.unpack("<%df" % (len(d) // 4), d[:len(d) // 4 * 4])) for d in nonzero]
    out["nonZeroDefault"] = bool(nonzero) and not out["from"].startswith("engine")
    return out


# BMA material curve codes (ANMT channel code; material apply jump table 0x63891c, 0x46f086..0x46f321). They write
# engine material fields only, never a MAD parameter slot. Stage data has only 4, 5, 6, 9 and 10 (ANALYSIS2 3.1).
BMA_MATERIAL_CODES = {
    4: "M+0x28 UV offset u (vTexCoordOfs)", 5: "M+0x2c UV offset v (vTexCoordOfs)",
    6: "M+0x58 alpha (vModifierColor)", 7: "M+0x58 alpha (vModifierColor)",
    8: "M+0x6c RGB (MATE +0x14, no reader)", 9: "M+0x58 RGB (vModifierColor)",
    10: "M+0x5c..0x64 emission RGB (vEmissionColor)", 11: "no-op", 12: "no-op",
    13: "M+0x38 UV scale u (vTexCoordScl)", 14: "M+0x3c UV scale v (vTexCoordScl)",
}
UNPORTED_BMA_CODES = (7, 8, 13, 14)


def constant_source(name, mad_props):
    if name in MATE_FED:
        return {"from": "MATE (BML material) via the engine", "detail": MATE_FED[name], "registry": REGISTRY.get(name)}
    if name in REGISTRY:
        cat = next((c for p, c in ENGINE_CAT if re.match(p, name)), "engine")
        return {"from": cat, "registry": REGISTRY[name]}
    if name in mad_props:
        return {"from": "MAD per-shader property (name-matched)", "detail": "MAD property table row 0x20: +0 name ptr, +0x10 4xf32 "
                "value; listed under the MAD shader entry (+0x10 first, +0x15 count)", "stagesWithIt": mad_props[name]}
    if name in ABSENT_PARAMS:
        return dict(ABSENT_PARAMS[name])
    if name == "__GLOBAL_CB__" or name.startswith("no_name"):
        return {"from": "constant buffer container"}
    return {"from": "UNRESOLVED", "detail": "not in the eboot uniform registry nor a MAD property of the scanned stages"}


# Default textures (ANALYSIS2 4.1, deftex-3/7/8).
DEFAULT_TEXTURES = ("No default texture comes from common_shader_tex.pac: its black, white and normaldef (entries 0..2) "
                    "are never bound, because the only reader of the manager array (0xe04098 +0xb8) is 0x241690, always "
                    "at index + 3 (the cell entries, for character tCellLookAt). The engine's missing-texture defaults are "
                    "its own builtin textures (0x452bd0: white, black, gray, normalmap_default, transparencyWhite/Black, "
                    "environmentCube_default); the material loader presets material slots 0 and 2-5 to builtin white "
                    "(0x460b4a..0x460b78), and slots 2-5 feed tBuiltin* samplers, which no sh_custom program declares.")
FILELESS_RECORD = ("A MAD texture record without a file name (+4 = 0) sets sampler state only, no texture "
                   "(0x462bf0..0x462bf9); what such a sampler reads when a variant samples it is open (ANALYSIS2 4.3).")


def texture_source(name, mad_slots, mad_filled):
    if name == "tColorMap0":
        return {"from": "MATE texture stage 0", "detail": "0x46ecc0: stage list 0x63dfc0, stage 0 -> 0x482740 stores "
                "ctx+0x5b8+8*slot, slot 0 = tColorMap0 (registry 0x48e182); key bit0 = M+0xf0 != 0 (C19, NOTES 1). "
                "Material slot 0 is preset to builtin white (0x460b4a); the reader of id 0x34 is open (ANALYSIS2 4.3)."}
    if name in mad_slots:
        d = {"from": "MAD texture table by slot name", "detail": "MAD texture row 0x30: +0 file hash (0 = empty slot), "
             "+4 file name ptr, +0xc slot name ptr, +0x10.. sampler bytes; bound by sampler name (0x462721), a type-1 "
             "record also fills material slot 6 (tBuiltinNormalMap). " + FILELESS_RECORD,
             "stagesListingSlot": mad_slots[name], "stagesWithNonEmptySlot": mad_filled.get(name, [])}
        if name == "tCellLookAt":
            d["alsoEngine"] = ("characters only: 0x2f0a0 binds common_shader_tex.pac cell[index + 3] (0x241690; index 0 "
                               "= 'cell' in normal play, cell1..cell3 only in the debug character viewer 0x2feb0) as "
                               "tCellLookAt in material slot 0xa (0x2f396). Stages never sample it: it is sampled only with "
                               "key bit 0x10, no stage program declares it, and all 1,188 stage MAD tCellLookAt records "
                               "have no file, so they set sampler state only.")
        return d
    if name in REGISTRY:
        cat = next((c for p, c in ENGINE_CAT if re.match(p, name)), "engine")
        return {"from": cat, "registry": REGISTRY[name]}
    return {"from": "UNRESOLVED", "detail": "sampler name is neither MATE stage 0, a MAD slot of the scanned stages, nor in "
            "the eboot registry. " + DEFAULT_TEXTURES}


# eboot 0x4eef60 (rdi = ctx+0x30, R18 d1/shading/f_4eef60.asm); names from the registry fields
KEY_BITS = {
    0: "texture stage 0 bound ([rdi+0x480] = ctx+0x4b0; M+0xf0 != 0)",
    1: "texture stage 1 bound ([rdi+0x481] = ctx+0x4b1; M+0xf0 > 1)",
    2: "fog enabled ([rdi+0x8f6] = ctx+0x926; MAD render bit F 0x04)",
    3: "shadow receive ([rdi+0x970] = ctx+0x9a0)",
    4: "lighting on and sLightCount != 0 ([rdi+0x6e0] && [rdi+0x6e4]; MAD render bit F 0x02)",
    5: "skin weight class bit 0 (table[nRefPallet [rdi+0x8cc]] << 5)",
    6: "skin weight class bit 1",
    7: "skin weight class bit 2",
    8: "alpha test enabled ([rdi+0x8e8] = ctx+0x918; MAD w3/w4 bit 0x08)",
    9: "[rdi+0x9d2] = ctx+0xa02 (setter not traced)",
    10: "[rdi+0x9b4] = ctx+0x9e4 (next to vMorphWeights 0x9b8; setter not traced)",
    11: "[rdi+0x9d0] != 0 = ctx+0xa00 (setter not traced)",
    12: "[rdi+0x482] = ctx+0x4b2 (third texture-stage flag; setter not traced)",
    15: "blend preset 4 (only when blend on)", 16: "blend preset 5 (only when blend on)", 17: "blend preset 6 (only when blend on)",
    18: "[rdi+0x9d4] = ctx+0xa04 (setter not traced)",
    19: "[rdi+0x9d5] = ctx+0xa05 (setter not traced)",
    20: "[rdi+0x9d6] = ctx+0xa06 (setter not traced)",
    21: "[rdi+0x9d3] = ctx+0xa03 (setter not traced)",
    22: "[rdi+0x9d1] = ctx+0xa01 (setter not traced)",
    23: "blending on ([rdi+0x8f4] = ctx+0x924; MAD preset != 1)",
}

BINDING = {
    "programSelection": [
        "MAD material row (0x60 B, table at MAD+0x18 u32, count MAD+0x0a u16): +0x00 u32 material name hash (equals BML MATE "
        "+0x20), +0x04 name ptr, +0x24 u16 first shader entry, +0x26 u8 shader entry count (0 = no program -> eboot builtin "
        "unlit, 0x462184 / 0x46218d; DECISIONS 1.1).",
        "MAD shader entry (0x30 B, table at MAD+0x34, count MAD+0x2a): +0x00 u32 program name hash (= sh_custom.pac SHG name "
        "record hash, e.g. 0xccb2c027 ll3model-000, 0x4e7616a4 ll3model-10000000), +0x04 program name ptr, +0x10 i16 first "
        "property, +0x12 i16 first texture, +0x14 kind (0 vertex, 2 fragment; read at 0x4621d7), +0x15 property count, "
        "+0x16 texture count, +0x18 u32 group hash (0xa963989d = 'll3model' ARC name record). Program lookup 0x4622dd -> "
        "0x4ecea0 -> 0x490e90 (c19 RESULTS).",
        "Variant: renderer 0x46cda4..0x46ce0f takes key = 0x4eef60() & SARC mask (SHG child SARC +0x104 u32; +0x100 = variant "
        "count) and binds the SHP whose u32 @0 equals the key. Key bits: see variantKeyBits.",
    ],
    "variantKeyBits": {"0x%x" % (1 << b): t for b, t in sorted(KEY_BITS.items())},
    "renderStateFeedingKeyBits": [
        "MAD row +0x0c w3 (mask) / +0x10 w4 (values): 0x01 -> F 0x04 fog (key bit 2), 0x08 -> alpha test (key bit 8), "
        "0x10 -> F 0x02 lighting (key bit 4) (0x461ca9..0x461d0f; DECISIONS 1.3).",
        "MAD row +0x08 w2 & 2: blend preset = +0x1c byte 1, else preset 1 (off); preset != 1 sets key bit 23 (0x47b140). "
        "w2 & 0xc: alpha compare/ref = +0x1c bytes 3/2, else 6 ('>') / 127 -> vAtest.",
    ],
    "mateFields": {
        "+0x00": "u64 name ptr (matches the MAD material name)",
        "+0x08": "u64 ptr to the texture stage list (stage 0 -> tColorMap0 slot 0; M+0x100/M+0x118, M+0xf0 count -> key bits 0/1)",
        "+0x10": "RGBA8 emission -> vEmissionColor (" + MATE_FED["vEmissionColor"] + ")",
        "+0x14": "raw RGBA8 (150,150,150,255 on st011) -> M+0x6c at BML load (0x460b09/0x460b0c); default white "
                 "(0xffffffff from 0xe8bc90, 0x460889). No reader: material apply 0x46c130 never reads M+0x6c and never "
                 "calls the vDiffuseColor setter (vfunc+0xb0), so it reaches no shader constant. The only other writer "
                 "is BMA code 8, which stage data does not have (the gate fails on it). Do not map it to vDiffuseColor "
                 "or any tint (ANALYSIS2 3.1; the missing reader is absence of evidence, 3.3).",
        "+0x18": "RGBA8 modifier -> vModifierColor (" + MATE_FED["vModifierColor"] + ")",
        "+0x1c": "RGB8 specular + pad, +0x24 f32 exponent -> vSpecularParam (" + MATE_FED["vSpecularParam"] + ")",
        "+0x20": "u32 = MAD material row +0x00 hash",
        "+0x28": "2xf32 UV offset -> vTexCoordOfs (" + MATE_FED["vTexCoordOfs"] + ")",
        "+0x30": "2xf32 UV scale -> vTexCoordScl (" + MATE_FED["vTexCoordScl"] + ")",
        "+0x40/+0x41": "wrap U/V -> M+0x108 -> sampler word (0x46ede9..0x46ee04); table 0x92d160 (0 Repeat, 4 Mirror, 1/2 Clamp)",
    },
    "madPropertiesAndTextures": [
        "Every MAD shader entry lists its own properties (0x20 B rows: +0 name ptr, +0x10 4xf32) and textures (0x30 B rows: "
        "+0 file hash, 0 = empty; +4 file name; +0xc slot name). Their names equal the program's OrbShdr constant/sampler "
        "names (gEmissionColor, gEnvironmentColor, gRimLightColor, gRimLightParameter, gTestParameter, vSpecularParamFs; "
        "tEnvMap, tMaskMap, tSpecularMap, tNormalMap, tLightMap, tSssTexture, tCellLookAt). Binding is by name: a MAD value "
        "whose name the bound program does not declare has no effect (e.g. syanderia_mt tEnvMap/gEnvironmentColor 0.3).",
        "Copy (ANALYSIS2 3.1): once at load (0x462c20..0x462cfc -> 0x46eb60), each property row's name hash is looked up "
        "in the program's non-registry parameter map (map0); a name it does not declare is ignored, and a declared one "
        "gets the program's declared size from the row's +0x10 data, per material. A registry constant goes to map2 "
        "and no MAD row overrides it (0x492068..0x4920df). A declared parameter no row gives stays zero (0x49385b; see "
        "ABSENT_PARAMS). The gate reports the dropped rows and fails on a registry name or a non-zero default.",
    ],
    "materialCurves": "BMA ANMT material curves write engine material fields only, never a MAD parameter slot (jump "
                      "table 0x63891c): " + "; ".join("%d -> %s" % kv for kv in sorted(BMA_MATERIAL_CODES.items())) +
                      ". Stage data has only 4, 5, 6, 9 and 10; the gate fails on 7, 8, 13 and 14.",
    "engineUniforms": "eboot uniform registry 0x48d590 (sifac_shader_table.REGISTRY): name -> ctx field.",
}

METHOD = ("Every SHP of every SHG was decoded (sifac_shader_gcn) and walked once (sifac_shader_table.Analysis): each value "
          "is tracked to its leaves - uniforms (U:), texture channels (T:), interpolated/vertex inputs (I:). A feature is "
          "present when its leaf reaches a colour export, a kill or an output. Branch regions merge the values written in "
          "them with the values before the branch (phi), so dependencies are a superset only where a branch skips code. "
          "LDS spills (ds_*) are not modelled; an independent re-decode that models them found the same sample lists, kills "
          "and features in every variant. Offsets: shp/code are absolute byte offsets into sh_custom.pac; 'at'/'exp'/@x in "
          "formulas are relative to the variant's code start.")


# ====================================================================== table build
def _gate_of(present, keys):
    """Describe which variant keys have a feature, in terms of single mask bits."""
    if present == keys:
        return "all variants"
    if not present:
        return "none"
    allbits = 0
    for k in keys:
        allbits |= k
    for b in range(32):
        bit = 1 << b
        if not allbits & bit:
            continue
        if present == {k for k in keys if k & bit}:
            return "iff key bit %d (0x%x)" % (b, bit)
        if present == {k for k in keys if not k & bit}:
            return "iff key bit %d (0x%x) clear" % (b, bit)
    for b in range(32):
        for c in range(b + 1, 32):
            x, y = 1 << b, 1 << c
            if present == {k for k in keys if k & x and k & y}:
                return "iff key bits 0x%x and 0x%x" % (x, y)
            if present == {k for k in keys if k & x or k & y}:
                return "iff key bit 0x%x or 0x%x" % (x, y)
            if present == {k for k in keys if k & x and not k & y}:
                return "iff key bit 0x%x set and 0x%x clear" % (x, y)
    return "keys " + ",".join("%#x" % k for k in sorted(present))


def _short_formula(lines, keep=("mrt0.r", "mrt0.a", "KILL")):
    if not lines:
        return None
    out, on = [], False
    for ln in lines:
        if not ln.startswith(" "):
            on = ln.startswith(keep) or not ln.startswith(("mrt", "KILL"))
        if on:
            out.append(ln if len(ln) < 2000 else ln[:2000] + " ...")
    return out


def _decode_program(pac, pack, ai, g, used_by, formula_dir, written):
    """Decode every SHP of one SHG. Returns (program, per-variant declared names, decode errors).
    Formula files are started afresh once per name (written) and appended to by a second SHG of that name."""
    prog = {"name": g["name"], "pack": pack, "archive": ai, "nameHash": g["hash"],
            "shgRecord": "%#x" % g["record"], "shgData": "%#x" % g["offset"], "shgSize": "%#x" % g["size"],
            "usedByStages": sorted(used_by.get(g["name"], ()))}
    variants, declared, errors = [], {}, []
    for c in g.get("children") or []:
        blob = bytes(pac[c["offset"]:c["offset"] + c["size"]])
        if c["type"] == "SARC":
            if len(blob) < 0x108:
                raise ValueError("Truncated SIFAC shader program variant table (%s)." % g["name"])
            nvar, mask = struct.unpack_from("<II", blob, 0x100)
            prog.update(sarc="%#x" % c["offset"], sarcVariants=nvar, sarcMask="%#x" % mask,
                        sarcMaskAt="%#x" % (c["offset"] + 0x104))
            continue
        if c["type"] != "SHP":
            continue
        try:
            rec, ana = variant_record(blob, c["offset"])
        except Exception as e:  # noqa: BLE001 - recorded in the table, never guessed
            errors.append({"program": g["name"], "shp": "%#x" % c["offset"], "error": "%s: %s" % (type(e).__name__, e)})
            continue
        variants.append(rec)
        declared[rec["key"]] = set(rec["declared"]["samplers"]) | set(rec["declared"]["constants"])
        if formula_dir is not None and prog["usedByStages"]:
            mode = "a" if g["name"] in written else "w"
            written.add(g["name"])
            with open(Path(formula_dir) / ("%s.txt" % g["name"]), mode, encoding="utf-8") as f:
                f.write("== %s key %s SHP @%s code @%s sha %s\n" % (g["name"], rec["key"], rec["shpOffset"],
                                                                  rec["codeStart"], rec["sha256"]))
                f.write("\n".join(formula(ana)) + "\n\n")
        if rec["key"] in ("0x0", "0x10"):
            prog["formula_" + rec["key"]] = formula(ana)
    prog["stage"] = variants[0]["type"] if variants else None
    prog["variants"] = variants
    return prog, declared, errors


def _table_program(p, mad_props, mad_slots, mad_filled):
    """Program record of the table from its decoded variants. Returns (record, {bit: Counter of +/- features})."""
    keys = set()
    pf = {}
    declared_s, declared_c, inputs, outputs = {}, collections.defaultdict(set), {}, {}
    declared_d = collections.defaultdict(set)
    vrows = []
    for v in p["variants"]:
        k = int(v["key"], 16)
        keys.add(k)
        f = variant_features(v)
        for name, ev in f.items():
            e = pf.setdefault(name, {"keys": set(), "evidence": None})
            e["keys"].add(k)
            if e["evidence"] is None or k == 0:
                e["evidence"] = {"key": v["key"], "shp": v["shpOffset"], "codeStart": v["codeStart"], **ev}
        for n, sl in v["declared"]["samplers"].items():
            declared_s[n] = sl
        for n, (o, z) in v["declared"]["constants"].items():
            declared_c[n].add(o)
        for n, d in v["declared"]["constantDefaults"].items():
            declared_d[n].add(d)
        for n, sem in v["declared"]["inputs"]:
            inputs[n] = sem
        for n, sem in v["declared"]["outputs"]:
            outputs[n] = sem
        vrows.append({"key": v["key"], "shp": v["shpOffset"], "code": v["codeStart"], "sha256_16": v["sha256"],
                      "features": sorted(f),
                      "samples": ["%s@%s:%s:%s" % (s["tex"], s["at"], s["chans"], s["kind"]) for s in v["samples"]],
                      **({"kill": [x["at"] for x in v["kill"]]} if v["kill"] else {}),
                      **({"branches": v["branches"]} if v.get("branches") else {}),
                      **({"exports": sorted(v["exports"])} if p["stage"] == "fragment" else {})})
    byk = {int(r["key"], 16): set(r["features"]) for r in vrows}
    mask = int(p.get("sarcMask", "0x0"), 16)
    bits, changes = {}, {}
    for b in range(32):
        bit = 1 << b
        if not mask & bit:
            continue
        add, rem, pairs, same = collections.Counter(), collections.Counter(), 0, 0
        for k in byk:
            if k & bit or (k | bit) not in byk:
                continue
            pairs += 1
            a, c = byk[k], byk[k | bit]
            for x in sorted(c - a):
                add[x] += 1
            for x in sorted(a - c):
                rem[x] += 1
            if a == c:
                same += 1
        bits["0x%x" % bit] = {"bit": b, "engineCondition": KEY_BITS.get(b, "not decoded"), "pairs": pairs,
                              "pairsWithoutFeatureChange": same, "adds": dict(add), "removes": dict(rem)}
        cnt = collections.Counter()
        for x in add:
            cnt["+" + x] += add[x]
        for x in rem:
            cnt["-" + x] += rem[x]
        changes[b] = cnt
    feats = {}
    for name, e in sorted(pf.items()):
        feats[name] = {"gate": _gate_of(e["keys"], keys), "variants": len(e["keys"]), "evidence": e["evidence"]}
    prog = {
        "name": p["name"], "pack": p["pack"], "stage": p["stage"], "archive": p["archive"], "nameHash": p["nameHash"],
        "shgRecord": p["shgRecord"], "shgData": p["shgData"], "sarc": p.get("sarc"), "sarcMask": p.get("sarcMask"),
        "sarcMaskAt": p.get("sarcMaskAt"), "variantCount": len(p["variants"]), "usedByStages": p["usedByStages"],
        "samplers": {n: {"slot": sl, "source": texture_source(n, mad_slots, mad_filled)} for n, sl in sorted(declared_s.items())},
        "constants": {n: {"cbOffsets": sorted(o), "defaults": sorted(declared_d.get(n, ())),
                          "source": constant_source(n, mad_props)} for n, o in sorted(declared_c.items())},
        "inputs": inputs, "outputs": outputs,
        "features": feats, "variantBits": bits,
        "formula_key0": _short_formula(p.get("formula_0x0")) if p["stage"] == "fragment" else p.get("formula_0x0"),
        "formula_key0x10": _short_formula(p.get("formula_0x10")) if p["stage"] == "fragment" else None,
        "variants": vrows,
    }
    return prog, changes


def _name_digits(programs):
    """What each digit of a numbered program name (ll3model-00003000) goes with, from the decoded features."""
    digits = {}
    for (pack, stage) in sorted({(p["pack"], p["stage"]) for p in programs.values()}, key=lambda x: (x[0], x[1] or "")):
        group = [p for p in programs.values() if p["pack"] == pack and p["stage"] == stage and "-" in p["name"]]
        if len(group) < 2:
            continue
        width = {len(p["name"].rsplit("-", 1)[1]) for p in group}
        if len(width) != 1:
            continue
        w = width.pop()
        rows = []
        for pos in range(w):
            vals = sorted({p["name"].rsplit("-", 1)[1][pos] for p in group})
            if len(vals) < 2:
                continue
            per = {}
            for val in vals:
                mem = [p for p in group if p["name"].rsplit("-", 1)[1][pos] == val]
                inter = set.intersection(*[set(p["features"]) for p in mem])
                union = set.union(*[set(p["features"]) for p in mem])
                per[val] = {"programs": len(mem), "alwaysHas": inter, "someHave": union}
            for val in vals:
                others = set.union(*[per[o]["someHave"] for o in vals if o != val])
                only = per[val]["alwaysHas"] - set.intersection(*[per[o]["alwaysHas"] for o in vals if o != val]) \
                    if len(vals) > 1 else set()
                rows.append({"position": pos, "value": val, "programs": per[val]["programs"],
                             "alwaysHas": sorted(per[val]["alwaysHas"]),
                             "featuresOnlyWithThisValue": sorted(per[val]["alwaysHas"] - others),
                             "alwaysHereNotAlwaysElsewhere": sorted(only)})
        digits["%s/%s" % (pack, stage)] = {"width": w, "rows": rows}
    return digits


def _common_shader_tex(ct, programs):
    """Rows of common_shader_tex.pac (btx header: +8 u16 width, u16 height, +0x10 format byte, 0x40-byte header)."""
    declaring = sum(1 for p in programs.values() if "tCellLookAt" in p["samplers"])
    rows = []
    for e in _arc_entries(ct):
        b = ct[e["offset"]:e["offset"] + e["size"]]
        if len(b) < 0x40:
            raise ValueError("Truncated SIFAC common shader texture %s." % e["name"])
        w, h = struct.unpack_from("<HH", b, 8)
        row = {"name": e["name"], "index": e["index"], "record": "%#x" % e["record"], "data": "%#x" % e["offset"],
               "bytes": e["size"], "sha256": hashlib.sha256(b).hexdigest(), "magic": bytes(b[:4]).decode("latin1"),
               "width": w, "height": h, "formatByte@0x10": b[0x10], "pixelBytes": e["size"] - 0x40,
               "bytesPerPixel": (e["size"] - 0x40) / (w * h) if w and h else None}
        if e["name"].startswith("cell"):
            row["referencedBy"] = {"sampler": "tCellLookAt", "programsDeclaringIt": declaring,
                                   "binding": "characters only: 0x2f0a0 binds cell[index + 3] (0x241690, callers 0x2f378 / "
                                              "0x2ff27) to tCellLookAt in material slot 0xa (0x2f396); 'cell' in normal "
                                              "play, cell1..cell3 only in the debug character viewer (0x2feb0)"}
        else:
            row["referencedBy"] = {"sampler": None, "binding": "never bound (ANALYSIS2 4.1). " + DEFAULT_TEXTURES}
        rows.append(row)
    return rows


def _validations(programs, declared):
    """The R18b checks (st011 materials), when the programs are in the table."""
    def has_tex(prog, tex):
        return [v["key"] for v in programs[prog]["variants"] if any(s.startswith(tex + "@") for s in v["samples"])]

    val = []
    if "ll3model-10000000" in programs:
        p = programs["ll3model-10000000"]
        env_keys = has_tex("ll3model-10000000", "tEnvMap")
        decl = [k for k, names in declared["ll3model-10000000"].items() if names & {"tEnvMap", "gEnvironmentColor"}]
        val.append({"check": "ll3model-10000000 (syanderia_mt) has no tEnvMap in any variant",
                    "result": "confirmed" if not env_keys and not decl else "contradicted",
                    "variants": p["variantCount"], "variantsSamplingTEnvMap": env_keys,
                    "variantsDeclaringTEnvMapOrGEnvironmentColor": decl,
                    "samplersDeclared": sorted(p["samplers"]), "nameRecordHash": p["nameHash"], "shgData": p["shgData"],
                    "features": sorted(p["features"])})
    for prog, mats in (("ll3model-00000100", "kaidan_mt, sakudark_mt"), ("ll3model-10000100", "saku_A_mt")):
        if prog not in programs:
            continue
        q = programs[prog]
        rim = q["features"].get("rim_light")
        val.append({"check": "%s (%s) has a rim-light term" % (prog, mats),
                    "result": "confirmed" if rim and rim["gate"] == "all variants" else ("partly" if rim else "contradicted"),
                    "gate": rim and rim["gate"], "evidence": rim and rim["evidence"], "formula_key0": q["formula_key0"]})
    if "ll3model-00000010" in programs:
        q = programs["ll3model-00000010"]
        mk = q["features"].get("mask_map")
        val.append({"check": "ll3model-00000010 (stndgrass_mt) samples tMaskMap", "result": "confirmed" if mk else "contradicted",
                    "gate": mk and mk["gate"], "evidence": mk and mk["evidence"], "formula_key0": q["formula_key0"]})
    return val


def stage_inputs(mad):
    """What one decoded stage MAD (read_mad) contributes to the table: programs its materials use, MAD property names,
    listed texture slot names and filled (file hash != 0) texture slot names."""
    programs, props, slots, filled = set(), set(), set(), set()
    for m in mad["materials"]:
        for si in m["shaders"]:
            sh = mad["shaders"][si]
            programs.add(sh["name"])
            props.update(p["name"] for p in sh["props"])
            for t in sh["textures"]:
                if t["slot"]:
                    slots.add(t["slot"])
                    if t["hash"] != "00000000":
                        filled.add(t["slot"])
    return {"programs": programs, "properties": props, "slots": slots, "filledSlots": filled}


def build_table(sh_custom, *, common_tex=None, stages=None, coverage=None, programs=None, formula_dir=None):
    """Build the shader table (schema sifac-shader-table/1).

    sh_custom: bytes of shader/ps4/sh_custom.pac. common_tex: bytes of shader/common_shader_tex.pac (optional).
    stages: {stage id: stage_inputs(mad)} (optional; gives usedByStages and the MAD sources of constants/samplers).
    coverage: coverage map (default: load_coverage()). programs: decode only these program names (default: all).
    formula_dir: write the full per-variant formulas of the stage-used programs there (optional)."""
    if not 0 < len(sh_custom) <= _MAX_PAC_BYTES:
        raise ValueError("The SIFAC shader archive exceeds the import limit.")
    cov = load_coverage() if coverage is None else coverage
    stages = stages or {}
    used_by, mad_props, mad_slots, mad_filled = (collections.defaultdict(set), collections.defaultdict(list),
                                                 collections.defaultdict(list), collections.defaultdict(list))
    for sid in sorted(stages):
        st = stages[sid]
        for p in st["programs"]:
            used_by[p].add(sid)
        for p in sorted(st["properties"]):
            mad_props[p].append(sid)
        for p in sorted(st["slots"]):
            mad_slots[p].append(sid)
        for p in sorted(st["filledSlots"]):
            mad_filled[p].append(sid)
    if formula_dir is not None:
        Path(formula_dir).mkdir(parents=True, exist_ok=True)

    groups = list(_shader_groups(_arc_tree(sh_custom)))
    name_count = collections.Counter(g["name"] for _, _, g in groups)

    def pkey(name, stage):
        """Table key: the program name; name@stage when a fragment and a vertex SHG share one name."""
        return name if name_count[name] == 1 else "%s@%s" % (name, stage)

    table_programs, declared, errors = {}, {}, []
    feat_index = collections.defaultdict(lambda: {"programs": [], "stagePrograms": []})
    bit_global = collections.defaultdict(collections.Counter)
    nvariants, written = 0, set()
    for pack, ai, g in groups:
        if programs is not None and g["name"] not in programs:
            continue
        p, decl, errs = _decode_program(sh_custom, pack, ai, g, used_by, formula_dir, written)
        errors.extend(errs)
        nvariants += len(p["variants"])
        rec, changes = _table_program(p, mad_props, mad_slots, mad_filled)
        key = pkey(p["name"], p["stage"])
        for name in rec["features"]:
            feat_index[name]["programs"].append(key)
            if p["usedByStages"]:
                feat_index[name]["stagePrograms"].append(key)
        for b, cnt in changes.items():
            if cnt:
                bit_global[(p["pack"], p["stage"], b)].update(cnt)
        table_programs[key] = rec
        declared[key] = decl

    catalogue = {}
    for name, e in sorted(feat_index.items()):
        c = cov["features"].get(name, cov["default"])
        plain = FEATURES.get(name, (name.split(":", 1)[-1], "other uniform/texture/input read by the program"))
        catalogue[name] = {"plain": plain[0], "evidenceRule": plain[1], "programs": len(e["programs"]),
                           "stagePrograms": sorted(e["stagePrograms"]), "coverage": c["status"], "new": c.get("new", True),
                           "coverageRefs": c.get("refs", []), **({"note": c["note"]} if c.get("note") else {})}
    bit_summary = {}
    for (pack, stage, b), cnt in sorted(bit_global.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2])):
        bit_summary.setdefault("%s/%s" % (pack, stage), {})["0x%x" % (1 << b)] = {
            "engineCondition": KEY_BITS.get(b, "not decoded"), "featureChanges": dict(cnt.most_common(12))}

    inputs = {"sh_custom.pac": {"sha256": hashlib.sha256(sh_custom).hexdigest(), "bytes": len(sh_custom)},
              "common_shader_tex.pac": None if common_tex is None else
              {"sha256": hashlib.sha256(common_tex).hexdigest(), "bytes": len(common_tex)},
              "stages": sorted(stages),
              "programFilter": None if programs is None else sorted(programs),
              "coverageMap": {"schema": cov.get("schema"), "sha256": hashlib.sha256(
                  json.dumps(cov, sort_keys=True).encode()).hexdigest()},
              "decoders": ["webtools/core/sifac_shader_gcn.py", "webtools/core/sifac_shader_orb.py",
                           "webtools/core/sifac_shader_table.py"]}
    if formula_dir is not None:
        inputs["formulaFiles"] = {"note": "full per-variant formulas (every output, kill) of the stage-used programs"}
    new_feats = sorted(n for n, c in catalogue.items() if c["new"])
    return {
        "schema": SCHEMA,
        "inputs": inputs,
        "method": METHOD,
        "counts": {"programs": len(table_programs), "variants": nvariants, "decodeErrors": errors,
                   "byPackStage": dict(collections.Counter("%s/%s" % (p["pack"], p["stage"]) for p in table_programs.values()))},
        "binding": BINDING,
        "validation": _validations(table_programs, declared),
        "featureCatalogue": catalogue,
        "newFeatures": new_feats,
        "variantBitSummary": bit_summary,
        "nameDigits": _name_digits(table_programs),
        "commonShaderTex": None if common_tex is None else _common_shader_tex(common_tex, table_programs),
        "programs": table_programs,
    }


def dump_table(table, path):
    """Write a table as compact JSON (sets are written sorted)."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(table, f, indent=None, separators=(",", ":"),
                  default=lambda o: sorted(o) if isinstance(o, set) else str(o))


# ====================================================================== stage MAD
def _mad_str(d, o):
    e = d.find(b"\0", o, o + 256) if 0 < o < len(d) else -1
    if e < 0:
        raise ValueError("Invalid SIFAC stage MAD name.")
    return d[o:e].decode("utf-8", "replace")


def read_mad(d):
    """Decode a stage MAD: materials -> shader entries (program name, kind, properties, texture slots).
    Layout: header 'mad\\0200\\0'; +0x0a u16 material count, +0x18 u32 material table (0x60 B rows: +4 name ptr,
    +0x24 u16 first shader entry, +0x26 u8 count); +0x28 u16 texture/shader/property counts, +0x30 u32 tables
    (shader 0x30 B: +4 name ptr, +0x10 i16 first property, +0x12 i16 first texture, +0x14 kind, +0x15 property
    count, +0x16 texture count; property 0x20 B: +0 name ptr, +0x10 4xf32; texture 0x30 B: +0 file hash, +4 file
    name ptr, +0xc slot name ptr). Same output as the R18 refute-src mad_dump.py."""
    d = bytes(d)
    if not 60 <= len(d) <= _MAX_MAD_BYTES or d[:8] != _MAD_MAGIC:
        raise ValueError("Invalid SIFAC stage MAD.")
    mc, = struct.unpack_from("<H", d, 10)
    mo, = struct.unpack_from("<I", d, 24)
    tc, sc, pc = struct.unpack_from("<HHH", d, 40)
    to, so, po = struct.unpack_from("<III", d, 48)
    for count, offset, width in ((mc, mo, 0x60), (sc, so, 0x30), (pc, po, 0x20), (tc, to, 0x30)):
        if count and (offset < 60 or offset + count * width > len(d)):
            raise ValueError("Invalid SIFAC stage MAD table bounds.")
    shaders = []
    for i in range(sc):
        r = so + i * 0x30
        name = _mad_str(d, struct.unpack_from("<I", d, r + 4)[0])
        first, ftex = struct.unpack_from("<hh", d, r + 16)
        kind, cnt, ntex = d[r + 20], d[r + 21], d[r + 22]
        if (cnt and (first < 0 or first + cnt > pc)) or (ntex and (ftex < 0 or ftex + ntex > tc)):
            raise ValueError("Invalid SIFAC stage MAD shader entry range.")
        props = []
        for p in range(first, first + cnt):
            q = po + p * 0x20
            props.append({"i": p, "name": _mad_str(d, struct.unpack_from("<I", d, q)[0]), "head": d[q + 4:q + 16].hex(),
                          "v": list(struct.unpack_from("<4f", d, q + 16))})
        texs = []
        for t in range(ftex, ftex + ntex):
            q = to + t * 0x30
            h, fn, _, slot = struct.unpack_from("<4I", d, q)
            texs.append({"i": t, "hash": "%08x" % h, "file": _mad_str(d, fn) if fn else None,
                         "slot": _mad_str(d, slot) if slot else None, "rest": d[q + 16:q + 0x30].hex()})
        shaders.append({"i": i, "name": name, "kind": kind, "raw": d[r:r + 0x30].hex(), "props": props, "textures": texs})
    mats = []
    for i in range(mc):
        r = mo + i * 0x60
        name = _mad_str(d, struct.unpack_from("<I", d, r + 4)[0])
        first, cnt = struct.unpack_from("<HB", d, r + 0x24)
        if cnt and first + cnt > sc:
            raise ValueError("Invalid SIFAC stage MAD material shader range.")
        mats.append({"i": i, "name": name, "row": r, "raw": d[r:r + 0x60].hex(), "shaders": list(range(first, first + cnt))})
    # Header flag block (sifac_stage_emission.read_mad_header_flags): offset u32 +0x10, mask +4, value +8; 0 = none.
    block, = struct.unpack_from("<I", d, 0x10)
    if block and (block < 60 or block + 12 > len(d)):
        raise ValueError("Invalid SIFAC stage MAD header flag block.")
    mask, value = struct.unpack_from("<II", d, block + 4) if block else (0, 0)
    return {"header": d[:60].hex(), "headerFlags": {"block": "%#x" % block, "mask": "%#x" % mask, "value": "%#x" % value},
            "counts": [mc, tc, sc, pc], "offsets": [mo, to, so, po], "materials": mats, "shaders": shaders}


# ====================================================================== stage BML draws (engine key bits per mesh)
# Skin weight class table 0x92d0d0, indexed by the MESH payload byte +0x5d (0x4720e0 -> slot +0x130 0x482c50,
# R+0x8fc); 0x4eef60 shifts the class into key bits 5-7.
SKIN_CLASS = (0, 1, 2, 2, 2, 4, 4, 0)
_BML_MAGIC = b"BML\0\x10\0\0\0"
_MESH_SKIN, _MESH_FLAGS = 0x5d, 0x61
_MAX_BML_RECORDS = 1 << 16


def read_bml_draws(bml):
    """The DRAW records of a stage BML with the MESH bytes that set engine variant key bits.

    A DRAW payload names its MESH with the u16 at +4 and its MATE with the u16 at +8 (0x46053e / 0x46051d, as in
    sifac_stage_cull); MESH and MATE records count in chunk order and a MATE starts with its u64 name offset. Per draw:
    {"draw", "mesh", "material" (MATE name), "format" (MESH +0x48), "weights" (MESH +0x5d: skin weights per vertex),
    "meshFlags" (MESH +0x61; bit 2 = second UV set, 0x472305..0x472311)}."""
    from .sifac_stage_cull import _chunks
    from .sifac_stage_emission import _name
    bml = bytes(bml)
    if not 28 <= len(bml) <= _MAX_PAC_BYTES or bml[:8] != _BML_MAGIC:
        raise ValueError("Invalid SIFAC stage BML.")
    mates, meshes, draws = [], [], []
    for tag, start, size in _chunks(bml):
        if tag == b"MATE":
            if size < 8:
                raise ValueError("Invalid SIFAC stage BML material record.")
            mates.append(_name(bml, struct.unpack_from("<Q", bml, start)[0]))
        elif tag == b"MESH":
            if size <= _MESH_FLAGS:
                raise ValueError("Invalid SIFAC stage BML mesh record.")
            meshes.append((struct.unpack_from("<I", bml, start + 0x48)[0], bml[start + _MESH_SKIN], bml[start + _MESH_FLAGS]))
        elif tag == b"DRAW":
            if size < 12:
                raise ValueError("Invalid SIFAC stage BML draw record.")
            draws.append((struct.unpack_from("<H", bml, start + 4)[0], struct.unpack_from("<H", bml, start + 8)[0]))
        if max(len(mates), len(meshes), len(draws)) > _MAX_BML_RECORDS:
            raise ValueError("The SIFAC stage BML has too many records.")
    out = []
    for i, (mesh, mate) in enumerate(draws):
        if mesh >= len(meshes) or mate >= len(mates):
            raise ValueError("A SIFAC stage BML draw has an invalid mesh or material index.")
        fmt, weights, flags = meshes[mesh]
        out.append({"draw": i, "mesh": mesh, "material": mates[mate], "format": "%#010x" % fmt, "weights": weights,
                    "meshFlags": flags})
    return out


def material_curve_codes(motions):
    """BMA material curve channel codes of a stage's motions ({key: BMA bytes}, sifac_stage_source.read_motion_members):
    {"bma": members, "withMaterialTracks": members with an ANMT chunk, "codes": {"<code>": {"channels", "materials"}}}."""
    from .sifac_stage_material_curves import parse_bma_material_curves
    codes, with_tracks = {}, 0
    for _, data in sorted(motions.items()):
        curves = parse_bma_material_curves(data)
        if curves is None:
            continue
        with_tracks += 1
        for track in curves["tracks"]:
            for channel in track["channels"]:
                row = codes.setdefault(channel["code"], {"channels": 0, "materials": set()})
                row["channels"] += 1
                row["materials"].add(track["material"])
    return {"bma": len(motions), "withMaterialTracks": with_tracks,
            "codes": {str(c): {"channels": r["channels"], "materials": sorted(r["materials"])}
                      for c, r in sorted(codes.items())}}


def read_stage_mad(path, *, expected_sha256=None):
    """Decoded MAD (read_mad) of the visible stage model of a SIFAC stage PAC, with its source in 'source', the
    model BML's DRAW records in 'draws' (read_bml_draws) and the BMA material curve codes of the PAC's motion.pac and
    model.pac in 'materialCurves' (material_curve_codes). The members are found by sifac_stage_source
    (read_model_members, read_motion_members), which needs the noesis-llsifac decoders (SIFAC_TOOLS_DIR)."""
    from . import sifac_stage_source as src
    path = Path(path)
    members = src.read_model_members(path, expected_sha256=expected_sha256)
    if members["mad"] is None:
        raise ValueError("The SIFAC stage model has no MAD member.")
    motions = src.read_motion_members(path, expected_sha256=members["sha256"])
    try:
        out = read_mad(members["mad"])
        out["draws"] = read_bml_draws(members["bml"])
        out["materialCurves"] = material_curve_codes(motions)
    except (IndexError, struct.error) as error:
        raise ValueError("The SIFAC stage MAD contains invalid or truncated data.") from error
    out["source"] = {"pac": path.name, "pacSha256": members["sha256"], "model": members["model"]}
    return out


# ====================================================================== coverage map and gate
def load_coverage(path=None):
    """The converter coverage map (default resources/sifac_shader_coverage.json): per feature id, status handled /
    ledgered / unhandled, whether it is new to the plan and ledgers, and the references."""
    with open(COVERAGE_PATH if path is None else path, encoding="utf-8") as f:
        cov = json.load(f)
    if not isinstance(cov.get("features"), dict) or "status" not in cov.get("default", {}):
        raise ValueError("Invalid SIFAC shader coverage map.")
    return cov


def load_table(path):
    with open(path, encoding="utf-8") as f:
        table = json.load(f)
    if table.get("schema") != SCHEMA or not isinstance(table.get("programs"), dict):
        raise ValueError("Not a SIFAC shader table (%s)." % SCHEMA)
    return table


def _header_flags(mad):
    hf = mad.get("headerFlags")
    if not isinstance(hf, dict) or "mask" not in hf or "value" not in hf:
        raise ValueError("The decoded MAD has no header flag block (headerFlags): decode it again with read_mad, "
                         "its fog default is unknown.")
    return int(hf["mask"], 16), int(hf["value"], 16)


def render_state(raw, header_flags):
    """MAD material row render bits (R18 DECISIONS 1.3). A row bit (w3) takes its value from w4; otherwise the model
    default holds: sifac_stage_emission.model_render_flags (0x1a = lighting on, fog off, with fog on when the MAD
    header flag block (mask, value) has 0x40, eboot 0x4616ad -> 0x46341d..0x463435). Alpha test is off by default."""
    w2, w3, w4 = struct.unpack_from("<III", raw, 0x08)
    w7 = raw[0x1c:0x20]
    default = model_render_flags(*header_flags)
    fog = bool(w4 & 0x01) if w3 & 0x01 else bool(default & 0x04)
    lighting = bool(w4 & 0x10) if w3 & 0x10 else bool(default & 0x02)
    alpha = bool(w4 & 0x08) if w3 & 0x08 else False
    preset = w7[1] if w2 & 2 else 1
    return {"w2": "%#x" % w2, "w3": "%#x" % w3, "w4": "%#x" % w4, "fog": fog,
            "fogFrom": "row" if w3 & 0x01 else ("MAD header" if header_flags[0] & 0x40 else "model default"),
            "lighting": lighting, "alphaTest": alpha, "blendPreset": preset, "blend": preset != 1}


# Engine variant key bits (eboot 0x4eef60; ANALYSIS2 2026-12-11 section 1). Bits 0, 1, 12 and 13-22 are masked off in
# every sh_custom program (union of all masks 0x800ffc), so these rules cover every bit a stage variant can depend on.
SHADOW_RECEIVE_NOTE = ("key bit 3 (shadow receive, R+0x9a0) = 0 for every stage material on a valid shadow record "
                       "(0x46cb67..0x46cbb0): model flag 0x2000000 comes from MAD header flag 0x04, set on all 30 "
                       "stages (0x4633dc..0x463409), and mat+0x7c bit 1 is set only for w3 & 0x40 without w4 & 0x40 "
                       "(0x461dc8..0x461de9), which no stage row has. The port needs no shadow-receive substitute. "
                       "Open (ledger): the shadow record -1 path, which leaves R+0x9a0 unchanged (0x46cb86), and the "
                       "writer of pass+0x24 bit 0x20000.")
GLOBAL_ENGINE_SET, GLOBAL_ENGINE_CLEAR = 0x200, 0x408


def engine_key_bits(rs, mesh=None):
    """Allowed values of the engine variant key bits for one draw: {bit: (allowed key values of that bit, rule)}.

    rs is the material's render_state; mesh is one read_bml_draws row (its MESH bytes), or None when the draw's MESH
    is not known (global fallback: bits 5-7 and 11 stay open, the rest is the same as --assume-set 0x200
    --assume-clear 0x408 plus the MAD row bits).
    - bit 2 fog = render_state fog (MAD row w3/w4 0x01, else the MAD header default; 0x46c220..0x46c269).
    - bit 3 shadow receive = 0 (SHADOW_RECEIVE_NOTE).
    - bit 4 lighting: 0 when lighting is off; when on, set only if the directional light count is not 0
      (0x482880 / 0x4831b0), which is not traced, so 0 and 1 both stay reachable.
    - bits 5-7 = SKIN_CLASS[MESH +0x5d] << 5 (0x4720e0 -> 0x482c50).
    - bit 8 alpha test (MAD w3/w4 0x08 -> mat+0x47 -> R+0x918, 0x46ca1b).
    - bit 9 light pre-pass = 1: INFERRED. R+0xa02 is written only by 0x4890a8 from view+0xe0, which both known
      paths leave at 1 for view 0 (0x44f870, scSetup OnLeave 0x7ee95); that the stage is drawn in that view pass
      before Live is not proven (ANALYSIS2 7.1).
    - bit 10 morph = 0 (mesh+0x110 is only ever written 0: 0x47066f, 0x4717b3; no stage BML has morph chunks).
    - bit 11 second UV set = MESH +0x61 bit 2 (0x472305..0x472311).
    - bit 23 blending = MAD blend preset != 1 (0x47b173, R+0x924).
    """
    lit = "lighting on: 1 only when the directional light count != 0 (not traced), so 0 or 1"
    rules = {
        0x4: ({0x4 if rs["fog"] else 0}, "bit 2 fog = %s (%s)" % (rs["fog"], rs.get("fogFrom", "row"))),
        0x8: ({0}, "bit 3 shadow receive = 0 (valid shadow record; see engineKeyBits.shadowReceive)"),
        0x10: ({0, 0x10}, "bit 4 = 0 or 1 (%s)" % lit) if rs["lighting"] else ({0}, "bit 4 = 0 (lighting off)"),
        0x100: ({0x100 if rs["alphaTest"] else 0}, "bit 8 alpha test = %s" % rs["alphaTest"]),
        0x200: ({0x200}, "bit 9 light pre-pass = 1 (view 0; INFERRED, ANALYSIS2 7.1)"),
        0x400: ({0}, "bit 10 morph = 0"),
        0x800000: ({0x800000 if rs["blend"] else 0}, "bit 23 blend = %s (preset %d)" % (rs["blend"], rs["blendPreset"])),
    }
    if mesh is not None:
        if not 0 <= mesh["weights"] < len(SKIN_CLASS):
            raise ValueError("MESH %d skin weight count %d is outside the eboot weight class table 0x92d0d0."
                             % (mesh["mesh"], mesh["weights"]))
        skin = SKIN_CLASS[mesh["weights"]] << 5
        for bit in (0x20, 0x40, 0x80):
            rules[bit] = ({skin & bit}, "bits 5-7 skin class = %d (MESH +0x5d = %d weights)"
                          % (skin >> 5, mesh["weights"]))
        uv1 = mesh["meshFlags"] & 4
        rules[0x800] = ({0x800 if uv1 else 0}, "bit 11 second UV set = %d (MESH +0x61 = %#x)" % (bool(uv1), mesh["meshFlags"]))
    return rules


def reachable(prog, rs, assume_set=0, assume_clear=0, mesh=None):
    """Variant rows of the program a draw can reach: every key bit in the program mask is fixed by engine_key_bits
    (rs, mesh) unless the command line assumes it (assume_set / assume_clear win over the engine rule). Returns the
    rows and the constraints used, as text."""
    mask = int(prog["sarcMask"] or "0x0", 16)
    engine = engine_key_bits(rs, mesh)
    rules = []
    for b in range(32):
        bit = 1 << b
        if not mask & bit:
            continue
        if (assume_set | assume_clear) & bit:
            rules.append((bit, {bit if assume_set & bit else 0}, "ASSUMED bit %d = %d (command line)" % (b, bool(assume_set & bit))))
        elif bit in engine:
            rules.append((bit, *engine[bit]))
    keys = [v for v in prog["variants"] if all(int(v["key"], 16) & m in allowed for m, allowed, _ in rules)]
    return keys, list(dict.fromkeys(r[2] for r in rules))


def describe(present, keys):
    """Say which reachable variant keys carry a feature, as a condition on at most three key bits."""
    if present == keys:
        return "always"
    bits = [1 << b for b in range(32) if any(k & (1 << b) for k in keys)]
    for n in (1, 2, 3):
        for combo in itertools.combinations(bits, n):
            for states in itertools.product((1, 0), repeat=n):
                if {k for k in keys if all(bool(k & b) == bool(st) for b, st in zip(combo, states))} == present:
                    return "only when key " + " and ".join("bit %d (%#x) %s" % (b.bit_length() - 1, b, "set" if st else "clear")
                                                          for b, st in zip(combo, states))
            m = sum(combo)
            if n > 1 and {k for k in keys if k & m} == present:
                return "only when any of key bits %#x is set" % m
    return "only in keys " + ",".join("%#x" % k for k in sorted(present))


def find_program(table, name, kind):
    stage = KIND.get(kind)
    for k in ("%s@%s" % (name, stage), name):
        p = table["programs"].get(k)
        if p is not None and p["stage"] == stage:
            return k, p
    return None, None


def _engine_constant(name):
    return name in REGISTRY or name in MATE_FED or name == "__GLOBAL_CB__" or name.startswith("no_name")


def _mad_binding(key, sh, prog, problems, binding):
    """MAD properties of one shader entry against the constants its program declares (ANALYSIS2 3.1, A10). Returns
    (dropped property names, absent declared parameter names); adds to the report totals in 'binding' and appends a
    problem for a property that names a registry constant or an absent parameter without an engine write whose
    program default (table constants[n]["defaults"]) is non-zero."""
    declared = prog.get("constants", {})
    names = [p["name"] for p in sh["props"]]
    binding["shaderEntries"] += 1
    binding["properties"] += len(names)
    for n in names:
        if n in REGISTRY:
            binding["registryNamed"][n] += 1
            problems.append("MAD property %s of %s names a registry constant: the engine fills it and no MAD row "
                            "overrides it (0x492068..0x4920df)" % (n, key))
        elif n not in declared:
            binding["dropped"][n] += 1
    absent = sorted(n for n in declared if n not in names and not _engine_constant(n))
    for n in absent:
        source = absent_param(n, declared[n].get("defaults"))
        row = binding["absent"].setdefault(n, {"entries": 0, "programs": set(), "from": source["from"],
                                               "value": source["value"], "programDefaults": set()})
        row["entries"] += 1
        row["programs"].add(key)
        if source["programDefaults"] is None:
            binding["defaultsUnrecorded"].add(key)
        else:
            row["programDefaults"].update(tuple(d) for d in source["programDefaults"])
        if source["nonZeroDefault"]:
            problems.append("%s declares %s, which no MAD row gives and no engine code writes: the source draws the zero "
                            "fill (0x49385b), but the program default is %s (copied only with descriptor +0x59, which "
                            "nothing is seen to set: ANALYSIS2 3.3)" % (key, n, source["programDefaults"]))
    return sorted(n for n in names if n not in REGISTRY and n not in declared), absent


def _fileless_samplers(sh, prog, rows, binding):
    """Samplers the program declares that the MAD shader entry gives no file (ANALYSIS2 4.1, A11): a record without a
    file name (+4 = 0) sets sampler state only (0x462bf0..0x462bf9), and with no record nothing binds the name. Engine
    samplers (tColorMap0, registry names) are left out. 'sampled' = a reachable variant samples it, whose value is
    open (ANALYSIS2 4.3); the gate counts these and does not fail on them."""
    files = {}
    for t in sh["textures"]:
        if t["slot"]:
            files[t["slot"]] = files.get(t["slot"], False) or t["file"] is not None
    sampled = {s.split("@", 1)[0] for v in rows for s in v["samples"]}
    out = []
    for name in sorted(prog["samplers"]):
        if name == "tColorMap0" or name in REGISTRY or files.get(name):
            continue
        row = {"sampler": name, "record": "no file" if name in files else "no record", "sampled": name in sampled}
        binding["filelessSamplers"]["sampled" if row["sampled"] else "declaredOnly"][name] += 1
        out.append(row)
    return out


def _material_curve_check(curves, problems):
    """BMA material curve codes of the stage (read_stage_mad 'materialCurves'): a problem per code 7, 8, 13 or 14."""
    if curves is None:
        return {"checked": False, "note": "the decoded MAD carries no BMA material curve codes (read_stage_mad of the "
                                          "stage .pac adds them), so codes 7, 8, 13 and 14 were not checked"}
    codes = {int(c): r for c, r in curves["codes"].items()}
    for c in sorted(codes):
        if c in UNPORTED_BMA_CODES:
            problems.append("BMA material curve code %d (%s) on %s: the converter does not port it (stage data has only "
                            "codes 4, 5, 6, 9 and 10)" % (c, BMA_MATERIAL_CODES[c], ", ".join(codes[c]["materials"])))
    return {"checked": True, "bma": curves["bma"], "withMaterialTracks": curves["withMaterialTracks"],
            "codes": {str(c): {"channels": r["channels"], "writes": BMA_MATERIAL_CODES.get(c, "not in jump table 0x63891c")}
                      for c, r in sorted(codes.items())}}


def gate(mad, table, cov=None, assume_set=0, assume_clear=0):
    """Per material of a decoded MAD: bound programs, reachable variants, needed features with when/status, MAD slots
    that no reachable variant declares, and problems. A material with no shader entry draws with the eboot builtin
    unlit program (feature builtin_unlit).

    The reachable variants are taken per (material, MESH) of the stage BML DRAW records (mad["draws"], see
    read_stage_mad) with engine_key_bits, and a feature's 'when' is over the union of a material's draws. A MAD without
    'draws' falls back to the global engine bits (bits 5-7 and 11 open). A material no DRAW uses is never drawn
    ('draws' 0): it reaches no variant and needs no feature; its MAD shader entries still count in 'madBinding'.

    'madBinding' (ANALYSIS2 3.1, A10): MAD property rows dropped because the program does not declare them, declared
    parameters no row gives (absent_param, with the program defaults the table records) and the BMA material curve
    codes. A property that names a registry constant, an absent parameter without an engine write whose program
    default is non-zero, and BMA code 7, 8, 13 or 14 are problems. A table without recorded defaults (built before
    they were read) leaves that check undone: 'programDefaultsChecked' is False. It also counts
    the declared samplers the MAD gives no file (ANALYSIS2 4.1, A11; _fileless_samplers), without failing on them."""
    cov = load_coverage() if cov is None else cov
    feats_cov = cov["features"]
    default = cov["default"]
    mats_out, errors = [], []
    binding = {"shaderEntries": 0, "properties": 0, "dropped": collections.Counter(),
               "registryNamed": collections.Counter(), "absent": {}, "defaultsUnrecorded": set(),
               "filelessSamplers": {"sampled": collections.Counter(), "declaredOnly": collections.Counter()}}
    shaders = mad["shaders"]
    header_flags = _header_flags(mad)
    by_material = None
    if mad.get("draws") is not None:
        by_material = {}
        for d in mad["draws"]:
            meshes = by_material.setdefault(d["material"], {})
            meshes.setdefault((d["weights"], d["meshFlags"]), []).append(d)
    for m in mad["materials"]:
        raw = bytes.fromhex(m["raw"])
        rs = render_state(raw, header_flags)
        mo = {"material": m["name"], "madRow": "%#x" % m["row"], "nameHash": "%#010x" % struct.unpack_from("<I", raw, 0)[0],
              "renderState": rs, "programs": [], "features": {}, "madSlotsNotUsedByProgram": [], "problems": []}
        meshes = [None]
        if by_material is None:
            mo["engineBits"] = "global fallback: the decoded MAD has no BML draws, so key bits 5-7 and 11 stay open"
        elif m["name"] not in by_material:
            mo["draws"], meshes = 0, []
            mo["engineBits"] = "not drawn: no BML DRAW uses this material, so it reaches no variant and needs no feature"
        else:
            meshes = []
            mo["draws"], mo["meshKeys"] = 0, []
            for (weights, flags), ds in sorted(by_material[m["name"]].items()):
                mo["draws"] += len(ds)
                skin = SKIN_CLASS[weights] if weights < len(SKIN_CLASS) else None
                mo["meshKeys"].append({"weights": weights, "meshFlags": "%#x" % flags, "skinClass": skin,
                                       "uv1": bool(flags & 4), "draws": len(ds)})
                if skin is None:
                    errors.append("%s: MESH %d skin weight count %d is outside the eboot weight class table 0x92d0d0"
                                  % (m["name"], ds[0]["mesh"], weights))
                    continue
                meshes.append(ds[0])
            mo["engineBits"] = "per mesh"
        need = {}
        if not m["shaders"] and meshes:
            need["builtin_unlit"] = {"when": "always", "program": "eboot builtin unlit (0 shader entries; DECISIONS 1.1)"}
        for si in m["shaders"]:
            sh = shaders[si]
            sraw = bytes.fromhex(sh["raw"])
            key, prog = find_program(table, sh["name"], sh["kind"])
            if prog is None:
                errors.append("%s: program %s (kind %d) not in the shader table" % (m["name"], sh["name"], sh["kind"]))
                continue
            h = "%#010x" % struct.unpack_from("<I", sraw, 0)[0]
            if int(h, 16) != int(prog["nameHash"], 16):
                errors.append("%s: MAD shader entry hash %s != %s name-record hash %s" % (m["name"], h, key, prog["nameHash"]))
            rv, rules, seen = [], [], set()
            for mesh in meshes:
                rows, texts = reachable(prog, rs, assume_set, assume_clear, mesh)
                rules.extend(t for t in texts if t not in rules)
                for v in rows:
                    if v["key"] not in seen:
                        seen.add(v["key"])
                        rv.append(v)
            keys = {int(v["key"], 16) for v in rv}
            dropped, absent = _mad_binding(key, sh, prog, mo["problems"], binding)
            mo["programs"].append({"program": key, "kind": KIND.get(sh["kind"]), "madShaderEntry": si, "hash": h,
                                   "shgData": prog["shgData"], "sarcMask": prog["sarcMask"],
                                   "variants": prog["variantCount"], "reachableVariants": len(rv), "constraints": rules,
                                   "madProperties": len(sh["props"]), "madPropertiesDropped": dropped,
                                   "absentParams": absent,
                                   "filelessSamplers": _fileless_samplers(sh, prog, rv, binding)})
            per = {}
            for v in rv:
                for f in v["features"]:
                    per.setdefault(f, set()).add(int(v["key"], 16))
            for f, ks in per.items():
                when = describe(ks, keys)
                e = need.setdefault(f, {"when": when, "program": key})
                if e["when"] != "always" and when == "always":
                    e.update(when=when, program=key)
            if sh["kind"] == 2:
                for t in sh["textures"]:
                    if t["hash"] != "00000000" and t["slot"] and t["slot"] not in prog["samplers"]:
                        slot = {"slot": t["slot"], "file": t["file"], "program": key,
                                "note": "filled in the MAD, not declared by any variant of the program: never sampled in the source"}
                        for fname, fc in feats_cov.items():
                            if fc.get("realizesFromMadSlot") == t["slot"]:
                                slot["converterFeature"] = fname
                                if fc.get("programGatedBy"):
                                    slot["converter"] = "program-gated: " + fc["programGatedBy"]
                                else:
                                    slot["converter"] = "realized from the MAD slot alone: the port would draw it"
                                    mo["problems"].append("MAD %s would be drawn by the converter but %s never samples it"
                                                          % (t["slot"], key))
                        mo["madSlotsNotUsedByProgram"].append(slot)
        for f, e in sorted(need.items()):
            c = feats_cov.get(f, default)
            mo["features"][f] = {"status": c["status"], "new": c.get("new", True), "when": e["when"], "program": e["program"],
                                 **({"gap": c["gap"]} if c.get("gap") else {})}
        mo["unhandled"] = sorted(f for f, x in mo["features"].items() if x["status"] == "unhandled")
        mo["verdict"] = "fail" if mo["unhandled"] or mo["problems"] else "ok"
        mats_out.append(mo)
    summary = {}
    for mo in mats_out:
        for f, x in mo["features"].items():
            s = summary.setdefault(f, {"status": x["status"], "new": x["new"], "materials": [], "always": 0})
            s["materials"].append(mo["material"])
            s["always"] += x["when"] == "always"
    engine = {"mode": "per mesh (BML DRAW records)" if by_material is not None else
              "global fallback (no BML draws): key bit 9 = 1, bits 3 and 10 = 0 (= --assume-set %#x --assume-clear %#x), "
              "bits 5-7 and 11 open" % (GLOBAL_ENGINE_SET, GLOBAL_ENGINE_CLEAR),
              "inferred": ["key bit 9 (light pre-pass) = 1: the view-0 pass order is not proven (ANALYSIS2 7.1)",
                           "key bit 4 = 0 or 1 for lit materials: whether the directional light count can be 0 is open"],
              "shadowReceive": SHADOW_RECEIVE_NOTE,
              "assumed": {"set": "%#x" % assume_set, "clear": "%#x" % assume_clear}}
    problems = [p for mo in mats_out for p in mo["problems"]]
    mad_binding = {"shaderEntries": binding["shaderEntries"], "properties": binding["properties"],
                   "dropped": dict(sorted(binding["dropped"].items(), key=lambda kv: (-kv[1], kv[0]))),
                   "registryNamed": dict(sorted(binding["registryNamed"].items())),
                   "absent": {n: {**r, "programs": sorted(r["programs"]),
                                  "programDefaults": [list(d) for d in sorted(r["programDefaults"])]}
                              for n, r in sorted(binding["absent"].items())},
                   "programDefaultsChecked": not binding["defaultsUnrecorded"],
                   **({"programDefaultsUnrecorded": sorted(binding["defaultsUnrecorded"])}
                      if binding["defaultsUnrecorded"] else {}),
                   "filelessSamplers": {k: dict(sorted(c.items())) for k, c in binding["filelessSamplers"].items()},
                   "materialCurves": _material_curve_check(mad.get("materialCurves"), problems)}
    return {"schema": GATE_SCHEMA, "source": mad.get("source"), "table": table["inputs"]["sh_custom.pac"],
            "coverageMap": cov.get("ledgers"), "engineKeyBits": engine, "materials": mats_out, "features": summary,
            "madBinding": mad_binding, "errors": errors,
            "unhandled": sorted(f for f, s in summary.items() if s["status"] == "unhandled"),
            "unhandledAlways": sorted(f for f, s in summary.items() if s["status"] == "unhandled" and s["always"]),
            "problems": problems}


def gate_exit_code(report):
    """0 = every needed feature is handled or ledgered; 1 = unhandled features or problems; 2 = errors."""
    if report["errors"]:
        return 2
    return 1 if report["unhandled"] or report["problems"] else 0


# ====================================================================== command line
def _read_file(path, limit):
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("%s is empty or exceeds the import limit." % path)
    return data


def _cmd_build(a):
    sh_custom = _read_file(a.sh_custom, _MAX_PAC_BYTES)
    common_tex = _read_file(a.common_tex, _MAX_PAC_BYTES) if a.common_tex else None
    stages = {}
    if a.stage_dir:
        for pac in sorted(Path(a.stage_dir).glob("st*.pac")):
            stages[pac.stem] = stage_inputs(read_stage_mad(pac))
    table = build_table(sh_custom, common_tex=common_tex, stages=stages,
                        coverage=load_coverage(a.coverage) if a.coverage else None,
                        programs=set(a.program) if a.program else None, formula_dir=a.formula_dir)
    dump_table(table, a.out)
    print("programs", table["counts"]["programs"], "variants", table["counts"]["variants"],
          "decode errors", len(table["counts"]["decodeErrors"]), "features", len(table["featureCatalogue"]))
    for v in table["validation"]:
        print("VALIDATION", v["result"], "-", v["check"])
    return 0 if not table["counts"]["decodeErrors"] else 1


def _cmd_gate(a):
    mad = read_stage_mad(a.pac) if a.pac else None
    if a.mad_json:
        with open(a.mad_json, encoding="utf-8") as f:
            mad = json.load(f)
        mad["source"] = {"madJson": Path(a.mad_json).name}
    table = load_table(a.table)
    cov = load_coverage(a.coverage)
    rep = gate(mad, table, cov, int(a.assume_set, 16), int(a.assume_clear, 16))
    rep["assumptions"] = {"set": a.assume_set, "clear": a.assume_clear}
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
    if not a.quiet:
        for mo in rep["materials"]:
            progs = " + ".join("%s(%s %d/%d)" % (p["program"], p["kind"][0], p["reachableVariants"], p["variants"])
                               for p in mo["programs"]) or "builtin unlit"
            print("%-20s %s  %s" % (mo["material"], mo["verdict"].upper(), progs))
            for f, x in mo["features"].items():
                print("    %-22s %-9s %s%s" % (f, x["status"], x["when"], " [NEW]" if x["new"] else ""))
            for s in mo["madSlotsNotUsedByProgram"]:
                print("    MAD slot %s=%s not declared by %s%s" % (s["slot"], s["file"], s["program"],
                                                                   (" -> " + s["converter"]) if s.get("converter") else ""))
            for p in mo["problems"]:
                print("    PROBLEM", p)
        print("engine key bits:", rep["engineKeyBits"]["mode"])
        print("features:", ", ".join("%s=%s" % (f, s["status"]) for f, s in sorted(rep["features"].items())))
        print("unhandled (not ledgered):", ", ".join(rep["unhandled"]) or "none")
        print("  of these, needed in every reachable variant of some material:", ", ".join(rep["unhandledAlways"]) or "none")
        b = rep["madBinding"]
        print("MAD properties: %d rows in %d shader entries; dropped (not declared): %s" % (
            b["properties"], b["shaderEntries"], ", ".join("%s %d" % kv for kv in b["dropped"].items()) or "none"))
        print("absent declared parameters:", ", ".join("%s %d (%s)" % (n, r["entries"], r["from"])
                                                       for n, r in b["absent"].items()) or "none")
        if not b["programDefaultsChecked"]:
            print("program defaults: not recorded in the table for %s; not checked"
                  % ", ".join(b["programDefaultsUnrecorded"]))
        fileless = b["filelessSamplers"]
        print("declared samplers with no MAD file: sampled by a reachable variant %s; declared only %s" % tuple(
            ", ".join("%s %d" % kv for kv in fileless[k].items()) or "none" for k in ("sampled", "declaredOnly")))
        curves = b["materialCurves"]
        print("BMA material curve codes:", ", ".join("%s x%d" % (c, r["channels"]) for c, r in curves["codes"].items())
              if curves["checked"] else "not checked")
        for e in rep["errors"]:
            print("ERROR", e)
    return gate_exit_code(rep)


def main(argv=None):
    ap = argparse.ArgumentParser(description="SIFAC shader table (code-derived) and per-material feature gate.")
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="decode sh_custom.pac into the shader table")
    b.add_argument("sh_custom", help="shader/ps4/sh_custom.pac")
    b.add_argument("--out", required=True, help="table JSON to write")
    b.add_argument("--common-tex", help="shader/common_shader_tex.pac")
    b.add_argument("--stage-dir", help="directory of SIFAC stage PACs (st*.pac); needs SIFAC_TOOLS_DIR")
    b.add_argument("--coverage", help="coverage map JSON (default: the bundled map)")
    b.add_argument("--program", action="append", help="decode only this program (repeatable)")
    b.add_argument("--formula-dir", help="write per-variant formulas of stage-used programs here")
    g = sub.add_parser("gate", help="needed features and converter coverage per material of one stage")
    src = g.add_mutually_exclusive_group(required=True)
    src.add_argument("pac", nargs="?", help="SIFAC stage .pac (needs SIFAC_TOOLS_DIR)")
    src.add_argument("--mad-json", help="decoded MAD (read_mad JSON) instead of a .pac")
    g.add_argument("--table", required=True, help="shader table JSON (build)")
    g.add_argument("--coverage", help="coverage map JSON (default: the bundled map)")
    g.add_argument("--json", help="write the full report here")
    g.add_argument("--assume-set", default="0", help="key bits (hex mask) to assume set; overrides the engine rule "
                   "(engine_key_bits) for those bits")
    g.add_argument("--assume-clear", default="0", help="key bits (hex mask) to assume clear; overrides the engine rule")
    g.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args(argv)
    try:
        return _cmd_build(a) if a.command == "build" else _cmd_gate(a)
    except (OSError, ValueError) as e:
        print("input error:", e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
