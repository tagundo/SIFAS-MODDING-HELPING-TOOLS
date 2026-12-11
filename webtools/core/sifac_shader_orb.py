"""PS4 SHP (Shdr + OrbShdr) metadata parser and a small symbolic evaluator for GCN VS/PS programs.

Taken over unchanged from the R18 st011 research parser (d1/d1c/c19/scripts/orb.py); it uses sifac_shader_gcn.
Data only: nothing is executed. Used by sifac_shader_table.

Layouts (derived from the sh_custom.pac ll3model-000 key 0 / ll3model-00000000 key 0 bytes, R18 D1c c19):
  SHP  : u32 key @0, u32 size @4, 'Shdr' @0x2c.
  Shdr VS (type byte @0x34 == 1): @0x60 u8 numInputSemantics, u8 numExportSemantics; then InputUsageSlot[]
         (4 B: usage, apiSlot, startSgpr, flags) up to the semantics; VertexInputSemantic (4 B: sem, vgpr, size, 0)
         x numIn; VertexExportSemantic (2 B: sem, paramIndex) x numExport.  The block ends right before the
         code (PS4 prologue s_mov_b32 vcc_hi), so the semantic tables are read backwards from the code start.
  Shdr PS (type byte @0x34 == 2): @0x74 u32 numInputSemantics; InputUsageSlot[]; PixelInputSemantic u16 x n
         (low byte = semantic), last before the code start.
  OrbShdr @o: +0x1c u32 numBuffers, +0x24 u32 numConstants, +0x28 u32 numSamplers, +0x2c u8 numInputs,
         +0x2d u8 numOutputs, arrays from o+0x38:
         buffer  0x18: u32 apiSlot, u32 size, u32 type, u32 nConst, u32 firstConst, u32 rel name(@+0x14)
         const   0x24: u32 type, u32 offset, u32 size, u32 arrayLen, u32 default dword index @+0x10 (0xffffffff =
                 none), ..., rel name @+0x1c, rel parent @+0x20
         sampler 0x10: u32, u32, u32 apiSlot @+8, rel name @+0xc
         attr    0x10: u8 type, u8 ?, u8 semIndex, u8 semId; u32 0; rel name @+8; rel semantic @+0xc
         (relative pointers are relative to the field's own address).
         default value block: u32 size @+0x30; the bytes sit right after the attribute arrays, before the strings.
         A constant's default is the block bytes from 4 x its index, its size long. Read from all 26,196 SHPs of
         sh_custom.pac: the block size always equals the extent of the indexed constants and the strings start right
         after it (ll3model gProgramParam (1, 1, 0, 0), ll3monitor gProgramEmissionParam (1, 0, 0, 0)). Which engine
         code, if any, copies these defaults is not traced here (sifac_shader_table ABSENT_PARAMS).
"""
import re
import struct

from . import sifac_shader_gcn as gcn


def cstr(b, o):
    e = b.find(b"\0", o)
    return b[o:e].decode("latin1")


def rel(b, at):
    return at + struct.unpack_from("<I", b, at)[0]


def orb(b):
    o = b.find(b"OrbShdr")
    nbuf, = struct.unpack_from("<I", b, o + 0x1c)
    ncon, nsam = struct.unpack_from("<II", b, o + 0x24)
    nin, nout = b[o + 0x2c], b[o + 0x2d]
    p = o + 0x38
    bufs, cons, sams, ins, outs = [], [], [], [], []
    for _ in range(nbuf):
        slot, size, typ, nc, fc = struct.unpack_from("<IIIII", b, p)
        bufs.append(dict(at=p, slot=slot, size=size, type=typ, nconst=nc, first=fc, name=cstr(b, rel(b, p + 0x14))))
        p += 0x18
    for _ in range(ncon):
        typ, off, size, arr, dflt = struct.unpack_from("<IIIII", b, p)
        cons.append(dict(at=p, type=typ, offset=off, size=size, array=arr, name=cstr(b, rel(b, p + 0x1c)),
                         parent=cstr(b, rel(b, p + 0x20)), default_index=None if dflt == 0xFFFFFFFF else dflt))
        p += 0x24
    for _ in range(nsam):
        a, c, slot = struct.unpack_from("<III", b, p)
        sams.append(dict(at=p, slot=slot, name=cstr(b, rel(b, p + 0xc))))
        p += 0x10
    for lst, n in ((ins, nin), (outs, nout)):
        for _ in range(n):
            t, f, si, sid = b[p], b[p + 1], b[p + 2], b[p + 3]
            lst.append(dict(at=p, type=t, flags=f, semindex=si, semid=sid, name=cstr(b, rel(b, p + 8)),
                            semantic=cstr(b, rel(b, p + 0xc))))
            p += 0x10
    dsize, = struct.unpack_from("<I", b, o + 0x30)
    if p + dsize > len(b):
        raise ValueError("Truncated OrbShdr default value block.")
    for c in cons:
        i = c["default_index"]
        if i is not None and 4 * i + c["size"] > dsize:
            raise ValueError("OrbShdr default of %s lies outside the default value block." % c["name"])
        c["default"] = None if i is None else bytes(b[p + 4 * i:p + 4 * i + c["size"]])
    return dict(at=o, buffers=bufs, constants=cons, samplers=sams, inputs=ins, outputs=outs, defaults_at=p,
                defaults_size=dsize)


def shdr(b):
    start = gcn.find_start(b)
    typ = b[0x34]
    r = dict(type=typ, code_start=start)
    nusage = b[0x3f]  # ShaderCommonData.m_numInputUsageSlots (bits 24-31 of the dword at 0x3c)
    r["num_usage"] = nusage
    if typ == 1:
        nin, nexp = b[0x60], b[0x61]
        usage_at = 0x64
        usage = [tuple(b[usage_at + 4 * k:usage_at + 4 * k + 4]) for k in range(nusage)]
        vin_at = usage_at + 4 * nusage
        vin = [tuple(b[vin_at + 4 * i:vin_at + 4 * i + 4]) for i in range(nin)]
        exp_at = vin_at + 4 * nin
        exp = [(b[exp_at + 2 * i], b[exp_at + 2 * i + 1]) for i in range(nexp)]
        r.update(num_in=nin, num_exp=nexp, usage_at=usage_at, usage=usage, vin_at=vin_at, vin=vin, exp_at=exp_at, exp=exp)
    elif typ == 2:
        n = b[0x74]
        usage_at = 0x78
        usage = [tuple(b[usage_at + 4 * k:usage_at + 4 * k + 4]) for k in range(nusage)]
        sem_at = usage_at + 4 * nusage
        sems = [struct.unpack_from("<H", b, sem_at + 2 * i)[0] for i in range(n)]
        r.update(num_in=n, usage_at=usage_at, usage=usage, sem_at=sem_at, sems=sems,
                 ps_input_ena=struct.unpack_from("<I", b, 0x5c)[0], ps_in_control=struct.unpack_from("<I", b, 0x64)[0])
    return r


FLOAT = {"0.5": 0.5, "-0.5": -0.5, "1.0": 1.0, "-1.0": -1.0, "2.0": 2.0, "-2.0": -2.0, "4.0": 4.0, "-4.0": -4.0}


def lit(s):
    if s in FLOAT:
        return repr(FLOAT[s])
    if s.startswith("0x"):
        return repr(struct.unpack("<f", struct.pack("<I", int(s, 16)))[0])
    if re.fullmatch(r"-?\d+", s):
        return s
    return None


class Eval:
    """Symbolic straight-line evaluation (no branches expected in these programs; reports any)."""

    def __init__(self, b, meta, sh):
        self.b, self.meta, self.sh = b, meta, sh
        self.r = {}
        self.cbmap = {}  # CB api slot -> {byte offset -> uniform element name}
        for bf in meta["buffers"]:
            if bf["nconst"] == 0:
                continue
            m = self.cbmap.setdefault(bf["slot"], {})
            for c in meta["constants"][bf["first"]:bf["first"] + bf["nconst"]]:
                n = (c["size"] + 3) // 4
                for k in range(n):
                    m[c["offset"] + 4 * k] = "%s[%d]" % (c["name"], k) if n > 4 else "%s.%s" % (c["name"], "xyzw"[k])
        self.lanes = {}
        self.exports = []
        self.samples = []
        self.notes = []
        # SGPR resource labels from the InputUsageSlot table (usage 0 = T#, 1 = S#, 2 = CB V#, 0x1b = EUD pointer)
        self.user_sgprs = (struct.unpack_from("<I", b, 0x50)[0] >> 1) & 0x1f
        self.eud = {}
        self.eud_ptr = None
        lab = {0: "T#", 1: "S#", 2: "CB#"}
        for u in sh.get("usage", []):
            typ, slot, reg = u[0], u[1], u[2]
            if typ in (0x13, 0x15):  # PtrResourceTable (T# stride 8 dwords) / PtrSamplerTable (S# stride 4 dwords)
                self.r["s%d" % reg] = "RTPTR" if typ == 0x13 else "STPTR"
                continue
            if typ == 0x1b:
                self.eud_ptr = "s[%d:%d]" % (reg, reg + 1)
                self.r["s%d" % reg] = "EUDPTR"
                self.r["s%d" % (reg + 1)] = "EUDPTR_hi"
                continue
            if typ not in lab:
                continue
            if reg < self.user_sgprs:
                self.r["s%d" % reg] = "%s%d" % (lab[typ], slot)
            else:
                self.eud[reg - 16] = "%s%d" % (lab[typ], slot)
        if sh["type"] == 1:
            names = {i["semid"]: i["name"] for i in meta["inputs"]}
            for sem, vg, size, _ in sh["vin"]:
                for k in range(size):
                    self.r["v%d" % (vg + k)] = "%s.%s" % (names.get(sem, "sem%d" % sem), "xyzw"[k])

    def get(self, s):
        s = s.strip()
        neg = s.startswith("-")
        if neg:
            s = s[1:]
        ab = s.startswith("|")
        if ab:
            s = s.strip("|")
        l = lit(s)
        v = l if l is not None else self.r.get(s, s)
        if ab:
            v = "abs(%s)" % v
        if neg:
            v = "-(%s)" % v
        return v

    def regs(self, s):
        m = re.fullmatch(r"([sv])\[(\d+):(\d+)\]", s)
        if m:
            return ["%s%d" % (m.group(1), k) for k in range(int(m.group(2)), int(m.group(3)) + 1)]
        return [s]

    def run(self, ins):
        for i in ins:
            t, op = i.text, i.op
            if op is None:
                continue
            if op.startswith("s_buffer_load"):
                dst = self.regs(i.dst)
                base_ofs = int(i.srcs[1], 16) * 4
                lab = self.r.get(self.regs(i.srcs[0])[0], "?")
                m = re.fullmatch(r"CB#(\d+)", lab)
                cmap = self.cbmap.get(int(m.group(1)), {}) if m else {}
                tag = "" if (m and m.group(1) == "0") else (lab + ":")
                for k, d in enumerate(dst):
                    self.r[d] = "CB[%s%s]" % (tag, cmap.get(base_ofs + 4 * k, "0x%x" % (base_ofs + 4 * k)))
                continue
            if op == "v_writelane_b32":
                mm = re.fullmatch(r"v_writelane_b32 (v\d+), (\S+), v(\d+)", t)
                assert mm, t
                self.lanes[(mm.group(1), int(mm.group(3)) - 128)] = self.get(mm.group(2))
                continue
            if op == "v_readlane_b32":
                mm = re.fullmatch(r"v_readlane_b32 (s\d+), (v\d+), \?(\d+)", t)
                assert mm, t
                self.r[mm.group(1)] = self.lanes.get((mm.group(2), int(mm.group(3)) - 128), "<lane?>")
                continue
            if op.startswith("s_load") and i.srcs and self.r.get(self.regs(i.srcs[0])[0]) in ("RTPTR", "STPTR") and i.srcs[1].startswith("0x"):
                dst = self.regs(i.dst)
                dw = int(i.srcs[1], 16)
                rt = self.r.get(self.regs(i.srcs[0])[0]) == "RTPTR"
                for k, d in enumerate(dst):
                    self.r[d] = (("T#%d" % (dw // 8)) if rt else ("S#%d" % (dw // 4))) if k == 0 else "TBL%d" % (dw + k)
                continue
            if op.startswith("s_load") and i.srcs and self.r.get(self.regs(i.srcs[0])[0]) == "EUDPTR" and i.srcs[1].startswith("0x"):
                dst = self.regs(i.dst)
                dw = int(i.srcs[1], 16)
                for k, d in enumerate(dst):
                    self.r[d] = (self.eud.get(dw, "EUD%d" % dw) if k == 0 else "EUD%d" % (dw + k))
                continue
            if op in ("s_mov_b32", "s_mov_b64") and i.dst and i.srcs:
                ds, ss = self.regs(i.dst), self.regs(i.srcs[0])
                if len(ss) == len(ds):
                    for d, x in zip(ds, ss):
                        self.r[d] = self.get(x)
                    continue
            if op.startswith("s_load") or op.startswith("s_"):
                if op in ("s_cbranch_scc0", "s_cbranch_scc1", "s_cbranch_vccz", "s_cbranch_vccnz",
                          "s_cbranch_execz", "s_cbranch_execnz", "s_branch"):
                    self.notes.append("branch at %#x: %s" % (i.off, t))
                if i.dst:
                    for d in self.regs(i.dst):
                        self.r[d] = "<%s>" % op
                continue
            if op == "exp":
                self.exports.append((i.dst, [self.get(v) if v != "off" else "off" for v in i.srcs], i.off))
                continue
            if op.startswith("v_interp"):
                a = i.srcs[0]
                self.r[i.dst] = a
                continue
            if op.startswith("image_"):
                addr = int(i.srcs[0][1:])
                r0 = self.regs(i.srcs[1])[0]
                s0 = self.regs(i.srcs[2])[0]
                self.samples.append(dict(off=i.off, text=t, rsrc=i.srcs[1], samp=i.srcs[2],
                                         rlabel=self.r.get(r0, "?"), slabel=self.r.get(s0, "?"),
                                         addr=[self.get("v%d" % (addr + k)) for k in range(3)]))
                for d in self.regs(i.dst):
                    self.r[d] = "TEX(%s)" % i.srcs[1]
                continue
            a = [self.get(x) for x in i.srcs]
            if op == "v_mov_b32":
                e = a[0]
            elif op == "v_add_f32":
                e = "(%s + %s)" % (a[0], a[1])
            elif op == "v_sub_f32":
                e = "(%s - %s)" % (a[0], a[1])
            elif op == "v_subrev_f32":
                e = "(%s - %s)" % (a[1], a[0])
            elif op in ("v_mul_f32", "v_mul_legacy_f32"):
                e = "(%s * %s)" % (a[0], a[1])
            elif op in ("v_mad_f32", "v_fma_f32", "v_mad_legacy_f32"):
                e = "(%s * %s + %s)" % (a[0], a[1], a[2])
            elif op in ("v_mac_f32", "v_mac_legacy_f32"):
                e = "(%s * %s + %s)" % (a[0], a[1], self.get(i.dst))
            elif op == "v_madak_f32":
                e = "(%s * %s + %s)" % (a[0], a[1], lit(i.srcs[2]))
            elif op == "v_madmk_f32":
                e = "(%s * %s + %s)" % (a[0], lit(i.srcs[1]), a[2])
            else:
                e = "%s(%s)" % (op, ", ".join(a))
            if i.mods.get("clamp"):
                e = "sat(%s)" % e
            if i.mods.get("omod"):
                e = "(%s)*%s" % (e, {1: "2", 2: "4", 3: "0.5"}[i.mods["omod"]])
            if i.dst:
                d = i.dst.split(",")[0].strip()
                if len(e) > 4000:
                    e = "<expr %d chars>" % len(e)
                self.r[d] = e
        return self

