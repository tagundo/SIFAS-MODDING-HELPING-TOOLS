"""Minimal AMD GCN gen2 (Sea Islands / CI, PS4 'Liverpool') instruction decoder for SIFAC shader programs.

LLVM 18 has no SI/CI disassembler, so the SIFAC shader table (sifac_shader_table) decodes the PS4 programs of
shader/ps4/sh_custom.pac with this module. Covers SOP1/SOP2/SOPC/SOPK/SOPP, SMRD, VOP1/VOP2/VOPC/VOP3, VINTRP,
MIMG, MUBUF, MTBUF, EXP (DS is named only). Encodings and opcode numbers follow the AMD "Sea Islands Series
Instruction Set Architecture" manual.

Taken over unchanged from the R18 st011 research decoder (d1/shading/scripts/gcn.py), which was validated against
CLRX listings of three PS4 shaders; an independent re-decoder agreed on offsets and mnemonics of 107,212
instructions in 302 sh_custom.pac variants. Data only: nothing is executed.
"""
import struct

VOP2 = {0: "v_cndmask_b32", 1: "v_readlane_b32", 2: "v_writelane_b32", 3: "v_add_f32", 4: "v_sub_f32",
        5: "v_subrev_f32", 6: "v_mac_legacy_f32", 7: "v_mul_legacy_f32", 8: "v_mul_f32",
        9: "v_mul_i32_i24", 10: "v_mul_hi_i32_i24", 11: "v_mul_u32_u24", 12: "v_mul_hi_u32_u24",
        13: "v_min_legacy_f32", 14: "v_max_legacy_f32", 15: "v_min_f32", 16: "v_max_f32", 17: "v_min_i32",
        18: "v_max_i32", 19: "v_min_u32", 20: "v_max_u32", 21: "v_lshr_b32", 22: "v_lshrrev_b32",
        23: "v_ashr_i32", 24: "v_ashrrev_i32", 25: "v_lshl_b32", 26: "v_lshlrev_b32", 27: "v_and_b32",
        28: "v_or_b32", 29: "v_xor_b32", 30: "v_bfm_b32", 31: "v_mac_f32", 32: "v_madmk_f32",
        33: "v_madak_f32", 34: "v_bcnt_u32_b32", 35: "v_mbcnt_lo_u32_b32", 36: "v_mbcnt_hi_u32_b32",
        37: "v_add_i32", 38: "v_sub_i32", 39: "v_subrev_i32", 40: "v_addc_u32", 41: "v_subb_u32",
        42: "v_subbrev_u32", 43: "v_ldexp_f32", 44: "v_cvt_pkaccum_u8_f32", 45: "v_cvt_pknorm_i16_f32",
        46: "v_cvt_pknorm_u16_f32", 47: "v_cvt_pkrtz_f16_f32", 48: "v_cvt_pk_u16_u32", 49: "v_cvt_pk_i16_i32"}
VOP1 = {0: "v_nop", 1: "v_mov_b32", 2: "v_readfirstlane_b32", 3: "v_cvt_i32_f64", 4: "v_cvt_f64_i32",
        5: "v_cvt_f32_i32", 6: "v_cvt_f32_u32", 7: "v_cvt_u32_f32", 8: "v_cvt_i32_f32", 9: "v_mov_fed_b32",
        10: "v_cvt_f16_f32", 11: "v_cvt_f32_f16", 12: "v_cvt_rpi_i32_f32", 13: "v_cvt_flr_i32_f32",
        14: "v_cvt_off_f32_i4", 15: "v_cvt_f32_f64", 16: "v_cvt_f64_f32", 17: "v_cvt_f32_ubyte0",
        18: "v_cvt_f32_ubyte1", 19: "v_cvt_f32_ubyte2", 20: "v_cvt_f32_ubyte3", 21: "v_cvt_u32_f64",
        22: "v_cvt_f64_u32", 23: "v_trunc_f64", 24: "v_ceil_f64", 25: "v_rndne_f64", 26: "v_floor_f64",
        32: "v_fract_f32", 33: "v_trunc_f32", 34: "v_ceil_f32", 35: "v_rndne_f32", 36: "v_floor_f32",
        37: "v_exp_f32", 38: "v_log_clamp_f32", 39: "v_log_f32", 40: "v_rcp_clamp_f32",
        41: "v_rcp_legacy_f32", 42: "v_rcp_f32", 43: "v_rcp_iflag_f32", 44: "v_rsq_clamp_f32",
        45: "v_rsq_legacy_f32", 46: "v_rsq_f32", 47: "v_rcp_f64", 48: "v_rcp_clamp_f64", 49: "v_rsq_f64",
        50: "v_rsq_clamp_f64", 51: "v_sqrt_f32", 52: "v_sqrt_f64", 53: "v_sin_f32", 54: "v_cos_f32",
        55: "v_not_b32", 56: "v_bfrev_b32", 57: "v_ffbh_u32", 58: "v_ffbl_b32", 59: "v_ffbh_i32",
        60: "v_frexp_exp_i32_f64", 61: "v_frexp_mant_f64", 62: "v_fract_f64", 63: "v_frexp_exp_i32_f32",
        64: "v_frexp_mant_f32", 65: "v_clrexcp", 66: "v_movreld_b32", 67: "v_movrels_b32",
        68: "v_movrelsd_b32", 69: "v_log_legacy_f32", 70: "v_exp_legacy_f32"}
VOP3ONLY = {320: "v_mad_legacy_f32", 321: "v_mad_f32", 322: "v_mad_i32_i24", 323: "v_mad_u32_u24",
            324: "v_cubeid_f32", 325: "v_cubesc_f32", 326: "v_cubetc_f32", 327: "v_cubema_f32",
            328: "v_bfe_u32", 329: "v_bfe_i32", 330: "v_bfi_b32", 331: "v_fma_f32", 332: "v_fma_f64",
            333: "v_lerp_u8", 334: "v_alignbit_b32", 335: "v_alignbyte_b32", 336: "v_mullit_f32",
            337: "v_min3_f32", 338: "v_min3_i32", 339: "v_min3_u32", 340: "v_max3_f32", 341: "v_max3_i32",
            342: "v_max3_u32", 343: "v_med3_f32", 344: "v_med3_i32", 345: "v_med3_u32", 346: "v_sad_u8",
            347: "v_sad_hi_u8", 348: "v_sad_u16", 349: "v_sad_u32", 350: "v_cvt_pk_u8_f32",
            351: "v_div_fixup_f32", 352: "v_div_fixup_f64", 353: "v_lshl_b64", 354: "v_lshr_b64",
            355: "v_ashr_i64", 356: "v_add_f64", 357: "v_mul_f64", 358: "v_min_f64", 359: "v_max_f64",
            360: "v_ldexp_f64", 361: "v_mul_lo_u32", 362: "v_mul_hi_u32", 363: "v_mul_lo_i32",
            364: "v_mul_hi_i32", 365: "v_div_scale_f32", 366: "v_div_scale_f64", 367: "v_div_fmas_f32",
            368: "v_div_fmas_f64", 369: "v_msad_u8", 370: "v_qsad_pk_u16_u8", 371: "v_mqsad_pk_u16_u8",
            372: "v_trig_preop_f64", 373: "v_mqsad_u32_u8", 374: "v_mad_u64_u32", 375: "v_mad_i64_i32"}
CMPF = ["f", "lt", "eq", "le", "gt", "lg", "ge", "o", "u", "nge", "nlg", "ngt", "nle", "neq", "nlt", "tru"]
CMPI = ["f", "lt", "eq", "le", "gt", "ne", "ge", "t"]


def vopc_name(op):
    g, i = op >> 4, op & 15
    if g == 0:
        return "v_cmp_%s_f32" % CMPF[i]
    if g == 1:
        return "v_cmpx_%s_f32" % CMPF[i]
    if g == 2:
        return "v_cmp_%s_f64" % CMPF[i]
    if g == 3:
        return "v_cmpx_%s_f64" % CMPF[i]
    if g == 4:
        return "v_cmps_%s_f32" % CMPF[i]
    if g == 5:
        return "v_cmpsx_%s_f32" % CMPF[i]
    if op == 0x88:
        return "v_cmp_class_f32"
    if op == 0x98:
        return "v_cmpx_class_f32"
    if op == 0xa8:
        return "v_cmp_class_f64"
    if op == 0xb8:
        return "v_cmpx_class_f64"
    kind = {8: ("cmp", "i32"), 9: ("cmpx", "i32"), 10: ("cmp", "i64"), 11: ("cmpx", "i64"),
            12: ("cmp", "u32"), 13: ("cmpx", "u32"), 14: ("cmp", "u64"), 15: ("cmpx", "u64")}.get(g)
    if kind and i < 8:
        return "v_%s_%s_%s" % (kind[0], CMPI[i], kind[1])
    return "vopc_%d" % op


SOP2 = {0: "s_add_u32", 1: "s_sub_u32", 2: "s_add_i32", 3: "s_sub_i32", 4: "s_addc_u32", 5: "s_subb_u32",
        6: "s_min_i32", 7: "s_min_u32", 8: "s_max_i32", 9: "s_max_u32", 10: "s_cselect_b32",
        11: "s_cselect_b64", 14: "s_and_b32", 15: "s_and_b64", 16: "s_or_b32", 17: "s_or_b64",
        18: "s_xor_b32", 19: "s_xor_b64", 20: "s_andn2_b32", 21: "s_andn2_b64", 22: "s_orn2_b32",
        23: "s_orn2_b64", 24: "s_nand_b32", 25: "s_nand_b64", 26: "s_nor_b32", 27: "s_nor_b64",
        28: "s_xnor_b32", 29: "s_xnor_b64", 30: "s_lshl_b32", 31: "s_lshl_b64", 32: "s_lshr_b32",
        33: "s_lshr_b64", 34: "s_ashr_i32", 35: "s_ashr_i64", 36: "s_bfm_b32", 37: "s_bfm_b64",
        38: "s_mul_i32", 39: "s_bfe_u32", 40: "s_bfe_i32", 41: "s_bfe_u64", 42: "s_bfe_i64",
        43: "s_cbranch_g_fork", 44: "s_absdiff_i32"}
SOP2_64 = {11, 15, 17, 19, 21, 23, 25, 27, 29, 31, 33, 35, 37, 41, 42}
SOP1 = {3: "s_mov_b32", 4: "s_mov_b64", 5: "s_cmov_b32", 6: "s_cmov_b64", 7: "s_not_b32", 8: "s_not_b64",
        9: "s_wqm_b32", 10: "s_wqm_b64", 11: "s_brev_b32", 12: "s_brev_b64", 31: "s_getpc_b64",
        32: "s_setpc_b64", 33: "s_swappc_b64", 34: "s_rfe_b64", 36: "s_and_saveexec_b64",
        37: "s_or_saveexec_b64", 38: "s_xor_saveexec_b64", 39: "s_andn2_saveexec_b64",
        40: "s_orn2_saveexec_b64", 41: "s_nand_saveexec_b64", 42: "s_nor_saveexec_b64",
        43: "s_xnor_saveexec_b64", 44: "s_quadmask_b32", 45: "s_quadmask_b64", 46: "s_movrels_b32",
        47: "s_movrels_b64", 48: "s_movreld_b32", 49: "s_movreld_b64", 52: "s_abs_i32",
        53: "s_mov_fed_b32"}
SOP1_64 = {4, 6, 8, 10, 12, 31, 32, 33, 34, 36, 37, 38, 39, 40, 41, 42, 43, 45, 47, 49}
SOPC = {0: "s_cmp_eq_i32", 1: "s_cmp_lg_i32", 2: "s_cmp_gt_i32", 3: "s_cmp_ge_i32", 4: "s_cmp_lt_i32",
        5: "s_cmp_le_i32", 6: "s_cmp_eq_u32", 7: "s_cmp_lg_u32", 8: "s_cmp_gt_u32", 9: "s_cmp_ge_u32",
        10: "s_cmp_lt_u32", 11: "s_cmp_le_u32", 12: "s_bitcmp0_b32", 13: "s_bitcmp1_b32",
        14: "s_bitcmp0_b64", 15: "s_bitcmp1_b64", 16: "s_setvskip"}
SOPK = {0: "s_movk_i32", 2: "s_cmovk_i32", 3: "s_cmpk_eq_i32", 4: "s_cmpk_lg_i32", 5: "s_cmpk_gt_i32",
        6: "s_cmpk_ge_i32", 7: "s_cmpk_lt_i32", 8: "s_cmpk_le_i32", 9: "s_cmpk_eq_u32",
        10: "s_cmpk_lg_u32", 11: "s_cmpk_gt_u32", 12: "s_cmpk_ge_u32", 13: "s_cmpk_lt_u32",
        14: "s_cmpk_le_u32", 15: "s_addk_i32", 16: "s_mulk_i32", 17: "s_cbranch_i_fork",
        18: "s_getreg_b32", 19: "s_setreg_b32", 21: "s_setreg_imm32_b32"}
SOPP = {0: "s_nop", 1: "s_endpgm", 2: "s_branch", 4: "s_cbranch_scc0", 5: "s_cbranch_scc1",
        6: "s_cbranch_vccz", 7: "s_cbranch_vccnz", 8: "s_cbranch_execz", 9: "s_cbranch_execnz",
        10: "s_barrier", 12: "s_waitcnt", 13: "s_sethalt", 14: "s_sleep", 15: "s_setprio",
        16: "s_sendmsg", 17: "s_sendmsghalt", 18: "s_trap", 19: "s_icache_inv", 20: "s_incperflevel",
        21: "s_decperflevel", 22: "s_ttracedata"}
SMRD = {0: "s_load_dword", 1: "s_load_dwordx2", 2: "s_load_dwordx4", 3: "s_load_dwordx8",
        4: "s_load_dwordx16", 8: "s_buffer_load_dword", 9: "s_buffer_load_dwordx2",
        10: "s_buffer_load_dwordx4", 11: "s_buffer_load_dwordx8", 12: "s_buffer_load_dwordx16",
        29: "s_dcache_inv_vol", 30: "s_memtime", 31: "s_dcache_inv"}
SMRD_N = {0: 1, 1: 2, 2: 4, 3: 8, 4: 16, 8: 1, 9: 2, 10: 4, 11: 8, 12: 16, 30: 2}
MIMG = {0: "image_load", 1: "image_load_mip", 8: "image_store", 0x0e: "image_get_resinfo",
        0x20: "image_sample", 0x21: "image_sample_cl", 0x22: "image_sample_d", 0x23: "image_sample_d_cl",
        0x24: "image_sample_l", 0x25: "image_sample_b", 0x26: "image_sample_b_cl", 0x27: "image_sample_lz",
        0x28: "image_sample_c", 0x29: "image_sample_c_cl", 0x2a: "image_sample_c_d",
        0x2b: "image_sample_c_d_cl", 0x2c: "image_sample_c_l", 0x2d: "image_sample_c_b",
        0x2e: "image_sample_c_b_cl", 0x2f: "image_sample_c_lz", 0x30: "image_sample_o",
        0x37: "image_sample_lz_o", 0x40: "image_gather4", 0x47: "image_gather4_lz",
        0x60: "image_get_lod"}
MUBUF = {0: "buffer_load_format_x", 1: "buffer_load_format_xy", 2: "buffer_load_format_xyz",
         3: "buffer_load_format_xyzw", 4: "buffer_store_format_x", 12: "buffer_load_dword",
         13: "buffer_load_dwordx2", 14: "buffer_load_dwordx4", 15: "buffer_load_dwordx3",
         28: "buffer_store_dword"}
INLINE_F = {240: "0.5", 241: "-0.5", 242: "1.0", 243: "-1.0", 244: "2.0", 245: "-2.0", 246: "4.0",
            247: "-4.0"}
SPECIAL = {104: "flat_scratch_lo", 105: "flat_scratch_hi", 106: "vcc_lo", 107: "vcc_hi", 108: "tba_lo",
           109: "tba_hi", 110: "tma_lo", 111: "tma_hi", 124: "m0", 126: "exec_lo", 127: "exec_hi",
           251: "vccz", 252: "execz", 253: "scc", 254: "lds_direct"}
SPECIAL64 = {104: "flat_scratch", 106: "vcc", 108: "tba", 110: "tma", 126: "exec"}


def sreg(n, w=1):
    if w == 2 and n in SPECIAL64:
        return SPECIAL64[n]
    if n < 104:
        return "s%d" % n if w == 1 else "s[%d:%d]" % (n, n + w - 1)
    if 112 <= n < 124:
        return "ttmp%d" % (n - 112) if w == 1 else "ttmp[%d:%d]" % (n - 112, n - 112 + w - 1)
    return SPECIAL.get(n, "?%d" % n)


def src(n, lit=None, w=1):
    if n >= 256:
        r = n - 256
        return "v%d" % r if w == 1 else "v[%d:%d]" % (r, r + w - 1)
    if n == 128:
        return "0"
    if 129 <= n <= 192:
        return str(n - 128)
    if 193 <= n <= 208:
        return str(-(n - 192))
    if n in INLINE_F:
        return INLINE_F[n]
    if n == 255:
        return "0x%x" % lit
    return sreg(n, w)


class Ins:
    def __init__(self, off, size, words, text, op=None, dst=None, srcs=(), mods=None):
        self.off, self.size, self.words, self.text = off, size, words, text
        self.op, self.dst, self.srcs, self.mods = op, dst, list(srcs), mods or {}

    def __repr__(self):
        return "%04x: %-40s %s" % (self.off, self.text, " ".join("%08x" % w for w in self.words))


def decode_one(code, off):
    w0, = struct.unpack_from("<I", code, off)

    def lit():
        return struct.unpack_from("<I", code, off + 4)[0]

    # scalar ALU / control
    if (w0 >> 30) == 0b10:
        if (w0 >> 23) == 0x17D:  # SOP1
            op = (w0 >> 8) & 0xFF
            sdst, s0 = (w0 >> 16) & 0x7F, w0 & 0xFF
            name = SOP1.get(op, "sop1_%d" % op)
            wd = 2 if op in SOP1_64 else 1
            size = 8 if s0 == 255 else 4
            l = lit() if s0 == 255 else None
            if op in (31,):
                t = "%s %s" % (name, sreg(sdst, 2))
            elif op == 32:
                t = "%s %s" % (name, src(s0, l, 2))
            else:
                t = "%s %s, %s" % (name, sreg(sdst, wd), src(s0, l, wd))
            return Ins(off, size, [w0] + ([l] if l is not None else []), t, name, sreg(sdst, wd), [src(s0, l, wd)])
        if (w0 >> 23) == 0x17E:  # SOPC
            op = (w0 >> 16) & 0x7F
            s0, s1 = w0 & 0xFF, (w0 >> 8) & 0xFF
            size = 8 if 255 in (s0, s1) else 4
            l = lit() if size == 8 else None
            name = SOPC.get(op, "sopc_%d" % op)
            return Ins(off, size, [w0], "%s %s, %s" % (name, src(s0, l), src(s1, l)), name)
        if (w0 >> 23) == 0x17F:  # SOPP
            op = (w0 >> 16) & 0x7F
            imm = w0 & 0xFFFF
            name = SOPP.get(op, "sopp_%d" % op)
            if op in (2, 4, 5, 6, 7, 8, 9):
                tgt = off + 4 + 4 * (imm - 0x10000 if imm & 0x8000 else imm)
                t = "%s 0x%x" % (name, tgt)
            elif op == 12:
                vm, exp, lgkm = imm & 0xF, (imm >> 4) & 7, (imm >> 8) & 0xF
                parts = []
                if vm != 15:
                    parts.append("vmcnt(%d)" % vm)
                if exp != 7:
                    parts.append("expcnt(%d)" % exp)
                if lgkm != 15:
                    parts.append("lgkmcnt(%d)" % lgkm)
                t = "%s %s" % (name, " & ".join(parts))
            elif op in (1, 10):
                t = name
            else:
                t = "%s 0x%x" % (name, imm)
            return Ins(off, 4, [w0], t, name)
        if (w0 >> 28) == 0b1011:  # SOPK
            op = (w0 >> 23) & 0x1F
            sdst = (w0 >> 16) & 0x7F
            name = SOPK.get(op, "sopk_%d" % op)
            return Ins(off, 4, [w0], "%s %s, 0x%x" % (name, sreg(sdst), w0 & 0xFFFF), name)
        # SOP2
        op = (w0 >> 23) & 0x7F
        sdst, s0, s1 = (w0 >> 16) & 0x7F, w0 & 0xFF, (w0 >> 8) & 0xFF
        size = 8 if 255 in (s0, s1) else 4
        l = lit() if size == 8 else None
        name = SOP2.get(op, "sop2_%d" % op)
        wd = 2 if op in SOP2_64 else 1
        w1 = 1 if op in (31, 33, 35) else wd  # shifts take 32-bit amount
        return Ins(off, size, [w0], "%s %s, %s, %s" % (name, sreg(sdst, wd), src(s0, l, wd), src(s1, l, w1)), name)
    top5 = w0 >> 27
    top6 = w0 >> 26
    if top5 == 0b11000:  # SMRD
        op = (w0 >> 22) & 0x1F
        sdst, sbase, imm, ofs = (w0 >> 15) & 0x7F, ((w0 >> 9) & 0x3F) * 2, (w0 >> 8) & 1, w0 & 0xFF
        name = SMRD.get(op, "smrd_%d" % op)
        n = SMRD_N.get(op, 1)
        base = sreg(sbase, 4 if op >= 8 else 2)
        size = 4
        if op in (30,):
            return Ins(off, 4, [w0], "%s %s" % (name, sreg(sdst, 2)), name)
        if imm:
            o = "0x%x" % ofs
        elif ofs == 0xFF:
            o = "0x%x" % lit()
            size = 8
        else:
            o = sreg(ofs)
        t = "%s %s, %s, %s" % (name, sreg(sdst, n), base, o)
        return Ins(off, size, [w0], t, name, sreg(sdst, n), [base, o])
    if (w0 >> 31) == 0:
        if (w0 >> 25) == 0b0111111:  # VOP1
            op = (w0 >> 9) & 0xFF
            vdst, s0 = (w0 >> 17) & 0xFF, w0 & 0x1FF
            name = VOP1.get(op, "vop1_%d" % op)
            size = 8 if s0 == 255 else 4
            l = lit() if size == 8 else None
            if op == 0:
                return Ins(off, 4, [w0], name, name)
            d = ("s%d" % vdst) if op == 2 else "v%d" % vdst
            return Ins(off, size, [w0], "%s %s, %s" % (name, d, src(s0, l)), name, d, [src(s0, l)])
        if (w0 >> 25) == 0b0111110:  # VOPC
            op = (w0 >> 17) & 0xFF
            s0, v1 = w0 & 0x1FF, (w0 >> 9) & 0xFF
            size = 8 if s0 == 255 else 4
            l = lit() if size == 8 else None
            name = vopc_name(op)
            return Ins(off, size, [w0], "%s vcc, %s, v%d" % (name, src(s0, l), v1), name, "vcc",
                       [src(s0, l), "v%d" % v1])
        # VOP2
        op = (w0 >> 25) & 0x3F
        vdst, v1, s0 = (w0 >> 17) & 0xFF, (w0 >> 9) & 0xFF, w0 & 0x1FF
        name = VOP2.get(op, "vop2_%d" % op)
        size = 8 if (s0 == 255 or op in (32, 33)) else 4
        l = lit() if size == 8 else None
        if op == 32:  # madmk: d = s0 * K + v1
            t = "%s v%d, %s, 0x%x, v%d" % (name, vdst, src(s0), l, v1)
            return Ins(off, 8, [w0, l], t, name, "v%d" % vdst, [src(s0), "0x%x" % l, "v%d" % v1])
        if op == 33:  # madak: d = s0 * v1 + K
            t = "%s v%d, %s, v%d, 0x%x" % (name, vdst, src(s0), v1, l)
            return Ins(off, 8, [w0, l], t, name, "v%d" % vdst, [src(s0), "v%d" % v1, "0x%x" % l])
        if op == 0:
            t = "%s v%d, %s, v%d, vcc" % (name, vdst, src(s0, l), v1)
            return Ins(off, size, [w0], t, name, "v%d" % vdst, [src(s0, l), "v%d" % v1, "vcc"])
        if op in (37, 38, 39, 40, 41, 42):
            t = "%s v%d, vcc, %s, v%d" % (name, vdst, src(s0, l), v1)
        elif op == 1:
            t = "%s s%d, %s, %s" % (name, vdst, src(s0, l), sreg(v1))
        else:
            t = "%s v%d, %s, v%d" % (name, vdst, src(s0, l), v1)
        return Ins(off, size, [w0], t, name, "v%d" % vdst, [src(s0, l), "v%d" % v1])
    if top6 == 0b110100:  # VOP3
        w1, = struct.unpack_from("<I", code, off + 4)
        op = (w0 >> 17) & 0x1FF
        vdst = w0 & 0xFF
        absm, clamp = (w0 >> 8) & 7, (w0 >> 11) & 1
        s = [w1 & 0x1FF, (w1 >> 9) & 0x1FF, (w1 >> 18) & 0x1FF]
        omod, neg = (w1 >> 27) & 3, (w1 >> 29) & 7
        if op < 256:
            name = vopc_name(op)
            nsrc = 2
            d = sreg(vdst, 2)
        elif op < 320:
            name = VOP2.get(op - 256, "vop2_%d" % (op - 256))
            nsrc = 3 if op - 256 == 0 else 2
            d = "v%d" % vdst
            if op - 256 in (37, 38, 39, 40, 41, 42):
                d = "v%d, %s" % (vdst, sreg((w0 >> 8) & 0x7F, 2))
            if op - 256 == 0:
                nsrc = 3
        elif op < 384:
            name = VOP3ONLY.get(op, "vop3_%d" % op)
            nsrc = 3 if op not in (353, 354, 355, 356, 357, 358, 359, 360, 361, 362, 363, 364, 372) else 2
            d = "v%d" % vdst
            if op in (365, 366):
                d = "v%d, %s" % (vdst, sreg((w0 >> 8) & 0x7F, 2))
        else:
            name = VOP1.get(op - 384, "vop1_%d" % (op - 384))
            nsrc = 1
            d = "v%d" % vdst
        ops = []
        for i in range(nsrc):
            o = src(s[i])
            if op < 256 or op >= 320 or True:
                if absm >> i & 1 and op not in (365, 366):
                    o = "|%s|" % o
                if neg >> i & 1:
                    o = "-" + o
            ops.append(o)
        if op - 256 == 0 and 256 <= op < 320:
            ops[2] = sreg(s[2], 2)
        t = "%s %s, %s" % (name, d, ", ".join(ops))
        mods = {}
        if clamp:
            t += " clamp"
            mods["clamp"] = 1
        if omod:
            t += " " + {1: "mul:2", 2: "mul:4", 3: "div:2"}[omod]
            mods["omod"] = omod
        return Ins(off, 8, [w0, w1], t, name, d, ops, mods)
    if top6 == 0b110010:  # VINTRP
        vdst = (w0 >> 18) & 0xFF
        op = (w0 >> 16) & 3
        attr, chan, vsrc = (w0 >> 10) & 0x3F, (w0 >> 8) & 3, w0 & 0xFF
        name = ["v_interp_p1_f32", "v_interp_p2_f32", "v_interp_mov_f32"][op] if op < 3 else "vintrp3"
        c = "xyzw"[chan]
        if op == 2:
            s0 = ["p10", "p20", "p0"][vsrc] if vsrc < 3 else str(vsrc)
            t = "%s v%d, %s, attr%d.%s" % (name, vdst, s0, attr, c)
        else:
            t = "%s v%d, v%d, attr%d.%s" % (name, vdst, vsrc, attr, c)
        return Ins(off, 4, [w0], t, name, "v%d" % vdst, ["attr%d.%s" % (attr, c)])
    if top6 == 0b111100:  # MIMG
        w1, = struct.unpack_from("<I", code, off + 4)
        op = (w0 >> 18) & 0x7F
        dmask = (w0 >> 8) & 0xF
        n = bin(dmask).count("1")
        vaddr, vdata, srsrc, ssamp = w1 & 0xFF, (w1 >> 8) & 0xFF, ((w1 >> 16) & 0x1F) * 4, ((w1 >> 21) & 0x1F) * 4
        name = MIMG.get(op, "mimg_%d" % op)
        t = "%s v[%d:%d], v%d, s[%d:%d], s[%d:%d] dmask:%d%s%s" % (
            name, vdata, vdata + n - 1, vaddr, srsrc, srsrc + 7, ssamp, ssamp + 3, dmask,
            " unorm" if (w0 >> 12) & 1 else "", " da" if (w0 >> 14) & 1 else "")
        return Ins(off, 8, [w0, w1], t, name, "v[%d:%d]" % (vdata, vdata + n - 1),
                   ["v%d" % vaddr, "s[%d:%d]" % (srsrc, srsrc + 7), "s[%d:%d]" % (ssamp, ssamp + 3)],
                   {"dmask": dmask})
    if top6 == 0b111000:  # MUBUF
        w1, = struct.unpack_from("<I", code, off + 4)
        op = (w0 >> 18) & 0x7F
        name = MUBUF.get(op, "mubuf_%d" % op)
        t = "%s v%d, v%d, s[%d:%d], %s offset:%d%s%s" % (
            name, (w1 >> 8) & 0xFF, w1 & 0xFF, ((w1 >> 16) & 0x1F) * 4, ((w1 >> 16) & 0x1F) * 4 + 3,
            src((w1 >> 24) & 0xFF), w0 & 0xFFF, " offen" if (w0 >> 12) & 1 else "", " idxen" if (w0 >> 13) & 1 else "")
        return Ins(off, 8, [w0, w1], t, name)
    if top6 == 0b111010:  # MTBUF
        w1, = struct.unpack_from("<I", code, off + 4)
        op = (w0 >> 16) & 7
        names = ["tbuffer_load_format_x", "tbuffer_load_format_xy", "tbuffer_load_format_xyz",
                 "tbuffer_load_format_xyzw", "tbuffer_store_format_x", "tbuffer_store_format_xy",
                 "tbuffer_store_format_xyz", "tbuffer_store_format_xyzw"]
        name = names[op]
        nreg = (op & 3) + 1
        vdata = (w1 >> 8) & 0xFF
        srs = ((w1 >> 16) & 0x1F) * 4
        t = "%s v[%d:%d], v%d, s[%d:%d], %s offset:%d%s%s dfmt:%d nfmt:%d" % (
            name, vdata, vdata + nreg - 1, w1 & 0xFF, srs, srs + 3, src((w1 >> 24) & 0xFF), w0 & 0xFFF,
            " offen" if (w0 >> 12) & 1 else "", " idxen" if (w0 >> 13) & 1 else "", (w0 >> 19) & 0xF, (w0 >> 23) & 7)
        return Ins(off, 8, [w0, w1], t, name)
    if top6 == 0b111110:  # EXP
        w1, = struct.unpack_from("<I", code, off + 4)
        en, tgt = w0 & 0xF, (w0 >> 4) & 0x3F
        compr, done, vm = (w0 >> 10) & 1, (w0 >> 11) & 1, (w0 >> 12) & 1
        if tgt < 8:
            tn = "mrt%d" % tgt
        elif tgt == 8:
            tn = "mrtz"
        elif tgt == 9:
            tn = "null"
        elif 12 <= tgt < 16:
            tn = "pos%d" % (tgt - 12)
        elif 32 <= tgt < 64:
            tn = "param%d" % (tgt - 32)
        else:
            tn = "tgt%d" % tgt
        regs = [(w1 >> (8 * i)) & 0xFF for i in range(4)]
        if compr:
            vs = ["v%d" % regs[0] if en & 3 else "off", "v%d" % regs[1] if en & 12 else "off"]
        else:
            vs = ["v%d" % regs[i] if en >> i & 1 else "off" for i in range(4)]
        t = "exp %s, %s%s%s%s" % (tn, ", ".join(vs), " done" if done else "", " compr" if compr else "",
                                   " vm" if vm else "")
        return Ins(off, 8, [w0, w1], t, "exp", tn, vs)
    if top6 == 0b110110:  # DS
        w1, = struct.unpack_from("<I", code, off + 4)
        return Ins(off, 8, [w0, w1], "ds_op_%d" % ((w0 >> 18) & 0xFF), "ds")
    raise ValueError("unknown encoding %08x at %x" % (w0, off))


def decode(code, start=0, stop_at_endpgm=True, end=None):
    out = []
    off = start
    end = len(code) if end is None else end
    while off + 4 <= end:
        ins = decode_one(code, off)
        # attach literal word for listing
        if ins.size == 8 and len(ins.words) == 1:
            ins.words.append(struct.unpack_from("<I", code, off + 4)[0])
        out.append(ins)
        off += ins.size
        if stop_at_endpgm and ins.op == "s_endpgm":
            break
    return out


PROLOGUE = bytes.fromhex("ff03ebbe")  # s_mov_b32 vcc_hi, literal (PS4 shader prologue)


def find_start(blob):
    i = blob.find(PROLOGUE)
    return 0 if i < 0 else i

