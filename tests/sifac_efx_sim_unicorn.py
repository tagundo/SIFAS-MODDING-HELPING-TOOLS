"""The eboot's own effect runtime in unicorn: the reference that ``sifac_efx_sim`` is tested against.

Test helper (pytest does not collect it). It loads a real .efx file with the eboot's
instance factory 0x4cd990 and record/curve loader 0x4c4690, runs the post-load
0x4c41f0, builds emitters (pool constructor 0x4bd7e0) and particles (0x4bde10) and
then drives the eboot's emitter init 0x4d52b0, play 0x4d6bc0, tick 0x4d58c0
(which calls the spawn 0x4d7cf0, the particle update 0x4dd120 with its jump tables
0x638e50/0x638ee0/0x638f08, the emitter shape code at 0x4d7e94 with table 0x638da8
and the modifier vtables 0xc15c30 + 0x30*k) and stop 0x4d6e20, all unchanged.
The effect level runs the effect object's own play 0x41d140 and stop 0x41d4d0, the
all-emitters-done check 0x41ea43..0x41ea7a at the end of the effect tick 0x41d8f0, and
the update's state handlers 0x41d750 (fade), 0x41d7d7 (state 4) and 0x41d80f (state 5),
dispatched by state as the jump table 0x638540 of the update 0x41d700 does.

Memory: segment 1 (code) as ``sifac_eboot_unicorn.Machine`` maps it; the relro segment
(VA 0xc00000, SELF file offset 0xa255a0) and the data segment (VA 0xe00000, SELF file
offset 0xa47a20, bss zeroed) are written at their real addresses, then the eboot's static
initializer 0x49d2e0 (.init_array) runs, which sets the bss vectors the emitter code
reads (0xeae294 = 0, 0xeae2a0 = 1, 0xeae2ac.. = the unit axes). Every relro word equals
the eboot's own relocation addend (checked by the tests).

What is not the eboot here, and so not proven by these runs:
- the pools at 0xeb0af8 (emitter) / 0xeb0b00 (particle) hand out pre-constructed objects
  in order (the game's free-list order is not modelled; it does not change any value);
- the effect context: the effect transform is identity (position 0, angles 0, scale 1),
  60 fps (effect+0x318 = 1.0), dt = 1 frame, dt2 = 1/60;
- top-level emitters are listed in file order (root +0x88 head, +0x90 tail, +0x98 count,
  emitter +8 next / +0x10 previous), as the append of 0x4d4c60 builds a child list; the
  game's own creation of the root's list is not run;
- the effect tick 0x41d8f0 is not run whole: of it, only the children's ticks (vt+0x20,
  0x41e9af..0x41e9d3) and the end check run; its colour, clock and skip paths do not;
- the effect object's fields are written as its constructor 0x41eaa0 writes them, with
  +0x68/+0x6c = 0xffffffff (the colour global 0xe8bc90 as the static initializer 0x42a970
  sets it at 0x42a9bf) and the frame step +0x84 = 1.0; the root's generator copy (root
  +0x360 = 0 path of 0x41d140) is skipped (+0x360 = 1): the caller gives the seed;
- the camera [0xe8bb58]+0x18 is a zeroed block, so that a path that calls into the camera code
  (e.g. 0x442ed0 from the emitter transform 0x4d3851) stops the run as unmodelled code;
- the libm imports: fmodf (exact by IEEE), the acos-like import 0x5dde00 (stand-in given by
  the caller; only shapes 2 and 8 call it), sincosf (msun stand-in, ``sifac_ps4_easing``).
"""
import math
import struct

import numpy as np

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu

try:
    import unicorn
    from unicorn import x86_const as UX
except ImportError:                                  # pragma: no cover - reported by emu.available()
    unicorn = UX = None


F = np.float32
_U64 = struct.Struct("<Q")
RELRO_VA, RELRO_FILE, RELRO_SIZE = 0xC00000, 0xA255A0, 0x22458
DATA_VA, DATA_FILE, DATA_FILESZ, DATA_MEMSZ = 0xE00000, 0xA47A20, 0x2A30, 0xFCC30
ARENA, ARENA_SIZE = 0x50000000, 0x4000000

FACTORY_ALLOCATOR = 0xEB0AC0          # [0x4cd9c8 + 0x9e30f1]
POOL_TABLE = 0xEB0AF0                 # [0x4d4d10 + 0x9dbdd9 + 8*type]; type 1 = instance emitter
PARTICLE_POOL = 0xEB0B00              # [0x4d8de3 + 0x9d7d1d]
POOL_LOCK = 0xE8BB58                  # [0x4d8dc7 + 0x9b2d91] -> spin lock byte at +0xd0
EMITTER_VTABLE, PARTICLE_VTABLE = 0xC16308, 0xC163A8
MODIFIER_VTABLES = 0xC15C30           # + 0x30 * k, k = bit of rec 0x13e8

FACTORY, LOAD, POST_LOAD = 0x4CD990, 0x4C4690, 0x4C41F0
EMITTER_POOL_INIT, PARTICLE_POOL_INIT = 0x4BD7E0, 0x4BDE10
INIT, PLAY, TICK, STOP = 0x4D52B0, 0x4D6BC0, 0x4D58C0, 0x4D6E20
SPAWN, UPDATE = 0x4D7CF0, 0x4DD120
STATIC_INIT = 0x49D2E0                # .init_array entry: the bss vectors 0xeae294..0xeae2cf
EFFECT_PLAY, EFFECT_STOP = 0x41D140, 0x41D4D0          # effect vtable 0xc11f48 +0x10 / +0x20
EFFECT_VTABLE, EFFECT_UPDATE, EFFECT_STATES = 0xC11F48, 0x41D700, 0x638540   # update: jump table by state
DONE_CHECK = (0x41EA43, 0x41EA7A)     # the end of the effect tick 0x41d8f0: all children in state 3
STATE_CODE, STATE_END = 0x41D750, 0x41D8E7             # the update's handlers (covered), its epilogue
STATE_4, STATE_5 = 0x41D7D7, 0x41D80F
EFFECT_SIZE, ROOT_SIZE = 0x100, 0x400
EMITTER_SIZE, PARTICLE_SIZE, INSTANCE_RECORD = 0x610, 0x8C0, 0x100

FUNCTIONS = (
    0x4C41B0, FACTORY, 0x4C65E0, LOAD, 0x4C8E90, 0x4C3E00, 0x4CD5B0, 0x508DA0, 0x5089C0, 0x508B20,
    EMITTER_POOL_INIT, PARTICLE_POOL_INIT, POST_LOAD, INIT, PLAY, TICK, UPDATE, 0x4D74A0, 0x4D7B30, SPAWN,
    0x4D2410, 0x4D3980, 0x4D1D90, 0x4D2920, 0x4D4A60, 0x4BCCB0, 0x23AE0, 0x49D260, 0x49CF70, 0x49CE10,
    0x4CC760, 0x4CC580, 0x4DCC00, 0x4D4C60, 0x4D1A80, 0x4CCFE0, 0x4CFA90, 0x4CB690, 0x4BCE10,
    STOP, 0x4D6D40, 0x4D56E0, 0x4D4B90, 0x4DCED0, 0x4CA530,
    0x4E0920,                      # particle vt+0x58: the stop of one particle (called by STOP)
    STATIC_INIT, EFFECT_PLAY, EFFECT_STOP,
    # modifier vtables: init, phase A, phase B, phase C
    0x4BF750, 0x4BF940, 0x4BFB50, 0x4BFB60, 0x4BFB70, 0x4BFC30, 0x4BFDC0, 0x4BFDE0, 0x4BFFC0, 0x4C0030,
    0x4C0CB0, 0x4C0FC0, 0x4C0FD0, 0x4C1620, 0x4C1640, 0x4C1830, 0x4C1CA0, 0x4C1D20, 0x4C20C0, 0x4C2140,
    0x4C2640, 0x4C2670,
)
# jmp -> (table, entries); the bound and table are read from the code (cmp/lea before each jmp).
JUMP_TABLES = {
    0x4D2A9B: (0x638D2C, 4), 0x4D3A67: (0x638D3C, 13), 0x4D7C10: (0x638D8C, 7),
    0x4D7E94: (0x638DA8, 10),              # emitter shape (rec 0x17c - 1)
    0x4D8512: (0x638E40, 4), 0x4DD66D: (0x638E50, 0x24),   # particle curve channels 0x100..0x123
    0x4DDB02: (0x638EE0, 10), 0x4DECAC: (0x638F08, 12),
}
FMODF, FREE, ACOS_LIKE, MEMSET = 0x5DFC80, 0x49EB70, 0x5DDE00, 0x5DDD70
LAYER_POOL, LAYER_SIZE, LAYER_VTABLE = 0xEB0AB8, 0x120, 0xC16228
# Render-resource releases on the particle reset 0x4dced0 (model handle, ring/trail buffers):
# no simulation state; replaced by no-ops.
RENDER_RELEASES = (0x457C80, 0x4CB7A0, 0x4CB490)
LCG_MUL = 0x343FD


class _Machine(emu.Machine):
    def _jump_table(self, run, ins):
        known = JUMP_TABLES.get(ins.address)
        if known is None:
            return super()._jump_table(run, ins)
        table, count = known
        return [(table + struct.unpack_from("<i", self.image, table + 4 * i)[0]) & (2**64 - 1)
                for i in range(count)]


def _fmodf(machine):
    a, b = float(machine.farg(0)), float(machine.farg(1))
    machine.set_return(fvalue=F(math.fmod(a, b)) if b != 0 and math.isfinite(a) else F("nan"))


class EfxRuntime:
    """One effect, run by the eboot's code: ``create`` / ``start`` / ``play`` / ``tick`` / ``stop`` drive
    the emitters directly, ``effect_play`` / ``effect_stop`` / ``effect_update`` the effect object."""

    def __init__(self, eboot, data, *, seed=1, particles=1024, emitters=128, layers=4096, sincosf,
                 acos_like=None):
        machine = self.machine = _Machine(eboot, FUNCTIONS, stubs=emu._libc_stubs(sincosf, None))
        machine.write(RELRO_VA, eboot[RELRO_FILE:RELRO_FILE + RELRO_SIZE])
        machine.write(DATA_VA, eboot[DATA_FILE:DATA_FILE + DATA_FILESZ] + bytes(DATA_MEMSZ - DATA_FILESZ))
        machine.write(emu.STACK_GUARD_GOT, _U64.pack(emu.SCRATCH))
        machine.write(emu.SCRATCH, _U64.pack(0x1122334455667788))
        machine.call(STATIC_INIT)                       # stores only: the bss vectors 0xeae294..
        machine.stub(FMODF, _fmodf)
        machine.stub(FREE, lambda m: None)
        machine.stub(MEMSET, lambda m: m.write(m.arg(0), bytes([m.arg(1) & 0xFF]) * m.arg(2)))
        for address in RENDER_RELEASES:
            machine.stub(address, lambda m: None)

        def acos(m):
            if acos_like is None:
                raise emu.EmulationError("the eboot called the acos-like import 0x5dde00 (no stand-in given)")
            m.set_return(fvalue=acos_like(m.farg(0)))
        machine.stub(ACOS_LIKE, acos)
        machine.uc.mem_map(ARENA, ARENA_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
        self._next = ARENA
        allocator, table = self.alloc(0x20), self.alloc(0x20)
        machine.write(allocator, _U64.pack(table))
        machine.write(table + 0x10, _U64.pack(machine.new_stub(
            lambda m: m.set_return(self.alloc(m.arg(1), max(16, m.arg(2)))))))
        machine.write(FACTORY_ALLOCATOR, _U64.pack(allocator))
        scene = self.alloc(0x100)                       # [0xe8bb58]: spin lock +0xd0, camera +0x18
        machine.write(POOL_LOCK, _U64.pack(scene))
        machine.write(scene + 0x18, _U64.pack(self.alloc(0x1000)))
        self.particle_slots = self._pool(PARTICLE_POOL_INIT, particles, PARTICLE_SIZE, allocator)
        self.emitter_slots = self._pool(EMITTER_POOL_INIT, emitters, EMITTER_SIZE, allocator)
        self._free_particles = list(self.particle_slots)
        self._free_emitters = list(self.emitter_slots)
        machine.write(PARTICLE_POOL, _U64.pack(self._pool_object(self._free_particles)))
        machine.write(POOL_TABLE + 8, _U64.pack(self._pool_object(self._free_emitters)))
        machine.write(LAYER_POOL, _U64.pack(self._layer_pool(layers)))
        self.draws = None                              # [(site, state before)] while tracing
        self._load(data)
        self._context(seed)

    # -- memory ------------------------------------------------------------------------------
    def alloc(self, size, align=16):
        address = (self._next + align - 1) & -align
        if address + size > ARENA + ARENA_SIZE:
            raise emu.EmulationError("the emulated arena is full")
        self._next = address + size
        self.machine.write(address, bytes(size))
        return address

    def u32(self, address):
        return struct.unpack("<I", self.machine.read(address, 4))[0]

    def f32(self, address, count=1):
        values = np.frombuffer(self.machine.read(address, 4 * count), F)
        return values[0] if count == 1 else values.copy()

    def _pool(self, constructor, count, size, allocator):
        pool = self.alloc(0x20)
        self.machine.call(constructor, pool, count, allocator)
        first = self.machine.u64(pool + 0x10)
        return [first + size * i for i in range(count)]

    def _pool_object(self, free):
        obj, table = self.alloc(0x20), self.alloc(0x40)
        self.machine.write(obj, _U64.pack(table))

        def take(m):
            if not free:
                raise emu.EmulationError("the emulated pool is empty")
            m.set_return(free.pop(0))

        def give(m):
            free.append(m.arg(1))
        self.machine.write(table + 0x10, _U64.pack(self.machine.new_stub(take)))
        self.machine.write(table + 0x18, _U64.pack(self.machine.new_stub(give)))
        return obj

    def _layer_pool(self, count):
        """The texture-layer free list [0xeb0ab8]: back +0x20, front +0x28, count +0x30; prev +0x18, next +0x20.

        Elements are built as the inline constructor at 0x435c30 does; its last 32 bytes come from
        the bss global 0xeb44a0, which is set at run time and taken as zero here (not proven).
        """
        m = self.machine
        pool = self.alloc(0x40)
        base = self.alloc(LAYER_SIZE * count)
        one2 = struct.pack("<ff", 1.0, 1.0)
        tail = bytes(m.read(0x6333D0, 16))              # [0x435c07 + 0x1fd7c9]
        for i in range(count):
            e = base + LAYER_SIZE * i
            m.write(e, _U64.pack(LAYER_VTABLE))
            m.write(e + 0x50, one2)
            m.write(e + 0xA0, tail)
            m.write(e + 0xDC, struct.pack("<f", 1.0))
            m.write(e + 0x18, _U64.pack(base + LAYER_SIZE * (i - 1) if i else 0))
            m.write(e + 0x20, _U64.pack(base + LAYER_SIZE * (i + 1) if i + 1 < count else 0))
        # +0x28 is the front (0x4ca570 pushes there), +0x20 the back (0x4d9449 pops there).
        m.write(pool + 0x20, _U64.pack(base + LAYER_SIZE * (count - 1)) + _U64.pack(base))
        m.write(pool + 0x30, struct.pack("<I", count))
        return pool

    # -- load ----------------------------------------------------------------------------------
    def _load(self, data):
        from webtools.core import sifac_efx_v0805 as efx
        effect = efx.decode(data)
        if any(node.kind != "instance" for node in effect.root.children):
            raise ValueError("only top-level instance nodes are modelled")
        m = self.machine
        self.data = self.alloc(len(data) + 16)
        m.write(self.data, data)
        owner, root = self.alloc(0x400), self.alloc(0x400)
        m.write(owner + 0x30, _U64.pack(root))
        reader = self.alloc(0x40)
        at = effect.root.offset + efx.ROOT_SIZE + sum(len(c.to_bytes()) for c in effect.root.curves)
        self.instances = []
        for _ in effect.root.children:
            m.write(reader, _U64.pack(self.data + at))
            instance = m.call(FACTORY, owner, data[at], 0)[0]
            m.call(m.u64(m.u64(instance) + 0x48), instance, reader)
            at = m.u64(reader) - self.data
            self.instances.append(instance)
        fps = self.alloc(0x200)
        m.write(fps + 0x1D4, struct.pack("<i", 60))
        holder = self.alloc(0x40)
        m.write(holder + 0x30, _U64.pack(fps))
        self._post_load = self.alloc(0x40)
        m.write(self._post_load + 0x10, _U64.pack(holder))
        for instance in self._all_instances():
            m.call(POST_LOAD, instance, self._post_load)
        self.effect_def = effect

    def _all_instances(self):
        out, work = [], list(self.instances)
        while work:
            instance = work.pop(0)
            out.append(instance)
            child = self.machine.u64(instance + 0x38)
            while child:
                work.append(child)
                child = self.machine.u64(child + 8)
        return out

    def record(self, instance):
        return self.machine.read(instance + INSTANCE_RECORD, 0x1880)

    # -- context ---------------------------------------------------------------------------------
    def _context(self, seed):
        m = self.machine
        self.effect = effect = self.alloc(ROOT_SIZE)       # the root object (effect object +0x58)
        m.write(effect + 0x318, F(1.0).tobytes())          # 60 / source fps
        m.write(effect + 0x31C, struct.pack("<I", 0xFFFFFFFF))
        m.write(effect + 0x28, _U64.pack(self.alloc(0x400)))
        identity = np.eye(4, dtype=F).tobytes()
        m.write(effect + 0x78, identity)
        m.write(effect + 0xC8, identity)
        self.rng = self.alloc(16)
        m.write(self.rng, struct.pack("<I", seed & 0xFFFFFFFF))
        transform = self.alloc(0x40)                        # position, angles, scale of the effect
        m.write(transform, np.array([0, 0, 0, 0, 0, 0, 1, 1, 1], F).tobytes())
        head = _U64.pack(effect) + _U64.pack(self.rng) + _U64.pack(self.alloc(0x100))
        # The tick context (0x41e46c..0x41e4a1 builds it from root +0x368.. for each tick).
        self.ctx = ctx = self.alloc(0x40)
        m.write(ctx, head + F(1.0).tobytes() + F(1.0 / 60.0).tobytes() + _U64.pack(effect + 0xC8)
                + _U64.pack(transform) + _U64.pack(effect + 0x78) + b"\x01" + bytes(7))
        # The root: +0x368.. is the context its play / stop pass to the children; +0x360 = 1 skips
        # the generator copy of 0x41d140; vt+0x60 is the render release state 4 calls (no state).
        m.write(effect + 0x360, struct.pack("<I", 1))
        m.write(effect + 0x368, head)
        self.releases = 0
        table = self.alloc(0x80)

        def release(_):
            self.releases += 1
        m.write(table + 0x60, _U64.pack(m.new_stub(release)))
        m.write(effect, _U64.pack(table))
        # The effect object, as its constructor 0x41eaa0 leaves it.
        self.manager = manager = self.alloc(EFFECT_SIZE)
        m.write(manager + 0x58, _U64.pack(effect))
        m.write(manager + 0x60, _U64.pack(2**64 - 1))
        m.write(manager + 0x68, struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF))
        # +0x70..: 1 x4; +0x80 state 0, +0x84 the frame step (the constructor's 0; the update is
        # given 1 frame), +0x88 1, +0x94 / +0x98 / +0x9c (fade from / value / to) 1.
        m.write(manager + 0x70, np.array([1, 1, 1, 1, 0, 1, 1, 0, 0, 1, 1, 1], F).tobytes())
        m.write(manager + 0xAC, struct.pack("<H", 0x101))
        for start, stop in ((DONE_CHECK[0], DONE_CHECK[1]), (STATE_CODE, STATE_END)):
            m.cover(start, stop)

    # -- the emitter API -------------------------------------------------------------------------
    def _vcall(self, obj, slot, *args):
        return self.machine.call(self.machine.u64(self.machine.u64(obj) + slot), obj, *args)

    def create(self):
        """Create and init one emitter per top-level instance (file order) and list them on the root."""
        m = self.machine
        self.emitters = []
        for instance in self.instances:
            emitter = self._free_emitters.pop(0)
            self._vcall(emitter, 0x10, self.ctx, instance, 0)
            self.emitters.append(emitter)
        for i, emitter in enumerate(self.emitters):
            following = self.emitters[i + 1] if i + 1 < len(self.emitters) else 0
            m.write(emitter + 8, _U64.pack(following) + _U64.pack(self.emitters[i - 1] if i else 0))
        m.write(self.effect + 0x88, _U64.pack(self.emitters[0] if self.emitters else 0)
                + _U64.pack(self.emitters[-1] if self.emitters else 0)
                + struct.pack("<I", len(self.emitters)))

    def start(self):
        """Create and init the emitters, then play each (vt+0x40, edx = 0)."""
        self.create()
        self.play()

    def play(self):
        for emitter in self.emitters:
            self._vcall(emitter, 0x40, self.ctx, 0)

    def tick(self):
        for emitter in self.emitters:
            self._vcall(emitter, 0x20, self.ctx)

    def stop(self):
        """The window end's emitter stop: vt+0x50(ctx, 0, 1), as 0x41d4d0 calls it."""
        for emitter in self.emitters:
            self._vcall(emitter, 0x50, self.ctx, 0, 1)

    # -- the effect object ---------------------------------------------------------------------
    def effect_play(self):
        """The effect's play 0x41d140 (call ``create`` first)."""
        self.machine.call(EFFECT_PLAY, self.manager)

    def effect_stop(self, duration=30.0):
        """The effect's stop 0x41d4d0(xmm0 = duration); the window end gives 30.0 (0x22ec6c)."""
        self.machine.call(EFFECT_STOP, self.manager, floats=(duration,))

    def effect_update(self):
        """One update 0x41d700: the state's handler from the jump table 0x638540."""
        m, state = self.machine, self.u32(self.manager + 0x80)
        registers = [(UX.UC_X86_REG_RBX, self.manager), (UX.UC_X86_REG_RSP, emu.STACK + emu.STACK_SIZE - 0x200)]
        if state in (1, 2, 3):                              # 0x41d72a / 0x41d740: the tick 0x41d8f0
            self.tick()
            m.run(*DONE_CHECK, registers=[(UX.UC_X86_REG_R13, self.manager)])
            if state == 2:                                  # 0x41d750: the fade
                m.run(STATE_CODE, STATE_END, registers=registers)
        elif state == 4:
            m.run(STATE_4, STATE_END, registers=registers)
        elif state == 5:
            m.run(STATE_5, STATE_END, registers=registers)

    def effect_fields(self):
        """(state +0x80, value +0x98, alpha byte +0x6f, t +0xa0) of the effect object."""
        m = self.manager
        return (self.u32(m + 0x80), float(self.f32(m + 0x98)), self.machine.read(m + 0x6F, 1)[0],
                float(self.f32(m + 0xA0)))

    def state(self, obj):
        return self.u32(obj + 0x48)

    def particles(self, emitter):
        """The live particles of an emitter, in its list order (+0x88 head, link +0x8)."""
        out, node = [], self.machine.u64(emitter + 0x88)
        while node:
            out.append(node)
            node = self.machine.u64(node + 8)
        return out

    def trace_draws(self):
        """Record the address of every generator step from now on (in ``self.draws``)."""
        self.draws = []
        sites = [a for a in sorted(self.machine.code) if self._is_lcg(a)]

        def hook(uc, address, size, _):
            self.draws.append(address)
        for site in sites:
            self.machine.uc.hook_add(unicorn.UC_HOOK_CODE, hook, begin=site, end=site)
        return sites

    def _is_lcg(self, address):
        ins = self.machine._decode(address)
        return ins.mnemonic == "imul" and ins.op_str.endswith(hex(LCG_MUL))
