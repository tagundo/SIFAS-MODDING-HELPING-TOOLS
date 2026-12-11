"""Per-frame SIFAC stage depth of field, simulated in exact f32 from the PS4 eboot.

The scene timeline ``scene_NNNN_000_default.btlb`` drives the stage DoF object
through ops 105-112 and 135/136. This module replays the eboot's own code paths
(addresses are eboot VAs, file offset - 0x59f0) and returns the DoF parameter
block the renderer reads on every frame:

- Timeline player (0x4ac660 loader, 0x4ac0b0 seek, 0x4ac330 advance, 0x503ee0
  exact-frame query, 0x4ac230 dispatch). Entries keep the order of the track's
  reference list; a reference with a zero first word is an end entry. The DoF
  player is loaded with mask 1 (0xbf551), so only start entries reach the
  listener. A fresh track holds time -1.0 (0x4ac769).
- Listener 0xc1c50 (thunk 0xc2540), commands 105, 106, 107, 109, 110, 111,
  112, 135 and 136. Ops 100 and 101 (flare) do not touch the DoF fields.
- Per-frame update 0xbfd80 in state 0 (stage camera modes 0, 1 and 5), the
  autofocus path 0xbfdc1 and the submit 0x80bc0 (rates clamped to [0, 1]).
- Stage init 0xbf605: blocks from the defaults, enable = 1, seek(0, 0.0),
  seek(1, t0), update(dt = 0).

Every value is an IEEE binary32 computed one SSE operation at a time; the
easing curves come from ``sifac_ps4_easing``. ``tests/test_sifac_stage_dof_schedule``
compares the result bit for bit with the eboot's machine code.

Output channels (``CHANNELS``): the six floats the submit 0x80bc0 writes to
params +0x368 (near start, end, rate; far start, end, rate; the rates are the
blur amounts, clamped to [0, 1]) and ``enable``, the DoF on flag at params +0x3a.
There is no other blur value: the 112 strength only scales the autofocus rates,
and the camera flag of 135/136 is not read in state 0. ``reduce_keys`` keeps a
key only where hold or linear reconstruction would not reproduce every frame
bit for bit.

The caller must supply what the source does not prove (nothing is guessed):

- ``defaults``: the six floats the stage init copies from the global DoF
  parameter block (nearStart, nearEnd, nearRate, farStart, farEnd, farRate).
  Which stage record fills that block is not traced.
- ``init_time`` (t0 = startPos + lead at 0xbf808) and the camera time of every
  rendered frame. The eboot's camera time is floor(audio seconds * 60) + lead
  (scene+0x2498, read from data); the value of lead is not proven.
  ``camera_clock`` builds the ideal 60 fps clock for a given lead.
- ``inputs``: per-frame camera position (camera +0x3d4), camera FOV in radians
  (camera +0x420, which BSCAM axis feeds it is not traced), the world position
  of the Camera_Interest node, and the bone position of every member that the
  member lookup (0xb9740) resolves. They are read only while autofocus (112
  with a nonzero flag) or a member target (106) is active; the simulation
  stops with an error when they are needed and not given.
- ``env_p``: the 12 floats of ``s_camera_common_env_datas`` (``read_camera_env_p``).

Not modeled: ops 130 and 131 (they call the camera controller, whose effect on
the DoF state is not traced; the simulation refuses them with an error), the
camera states 1, 2 and 3 of +0xf34 (this module runs state 0, the stage camera),
and the second player at +0xd70, which 0xc0c00 advances instead of +0xd48 when
0x93d40 answers true and +0xd88 is set (that condition is not traced).
"""
from dataclasses import dataclass
import math
import struct

import numpy as np

from . import sifac_ps4_easing as easing
from .sifac_stage_timeline import read_timeline


F = np.float32
_ONE = F(1.0)
_ZERO = F(0.0)
_NEG_ONE = F(-1.0)
_RAD2DEG = F(57.2957763671875)          # 0x5e93a0
_EVENT = struct.Struct("<IIHHI")
_STOP_OPCODE = 0x7FA6
_LAST_LISTENER_OPCODE = 0x752F
_START_MASK = 1                          # [track+0x44]; 0x4ac660 edx = 1 at 0xbf551
_PAYLOADS = {105: ("<ffffi", 20), 106: ("<iffffffi", 32), 107: ("<ffffi", 20), 109: ("<f", 4),
             110: ("<f", 4), 111: ("<f", 4), 112: ("<B3xf", 8), 135: (None, 0), 136: (None, 0)}
_UNMODELED_OPS = {130: "op 130", 131: "op 131"}
CHANNELS = ("nearStart", "nearEnd", "nearRate", "farStart", "farEnd", "farRate", "enable")


def _minss(a, b):
    return a if a < b else b


def _maxss(a, b):
    return a if a > b else b


def _int32(value):
    return easing.int32(value)


def _bits(value):
    return easing.f32_bits(value)


# ---------------------------------------------------------------------- timeline player
@dataclass
class TimelineEntry:
    """One runtime entry (0x18 bytes): event, fired byte (+8), type (+0xc)."""
    frame: int
    duration: int
    end: bool
    opcode: int
    payload: bytes
    one_shot: bool
    fired: bool = False

    @property
    def time(self):
        return _int32(self.frame + (self.duration if self.end else 0))


class TimelineTrack:
    """A track of the timeline player (0xb0 bytes), as 0x4ac0b0/0x4ac330/0x503ee0 use it."""

    def __init__(self, entries, mask=_START_MASK):
        self.entries = entries
        self.mask = mask
        self.prev = _NEG_ONE        # +0x58
        self.cur = _NEG_ONE         # +0x5c
        self.index = 0              # +0x40
        self.stopped = False        # +0x60

    def _fire(self, entry, listener):
        """0x4ac230: returns whether the caller may go on (al)."""
        if entry.opcode <= _LAST_LISTENER_OPCODE:
            if not entry.end:
                listener(entry.opcode, entry.payload)
        elif entry.opcode == _STOP_OPCODE:
            self.stopped = True
            if not entry.end:
                listener(entry.opcode, entry.payload)
        if entry.one_shot:
            entry.fired = True
        return not self.stopped

    def _query(self, frame):
        """0x503ee0(track+0x20, frame, 0): the next unfired start entry at exactly ``frame``."""
        while self.index < len(self.entries):
            entry = self.entries[self.index]
            if entry.time > frame:
                return None
            self.index += 1
            if entry.duration == 0 and entry.end or entry.fired or entry.end:
                continue
            if _int32(entry.frame) == frame:
                return entry
        return None

    def _forward(self, frame, listener, *, seek):
        while self.index < len(self.entries):
            entry = self.entries[self.index]
            if seek and entry.duration == 0 and entry.end:      # 0x4ac131 (before the time test)
                self.index += 1
                continue
            if entry.time > frame:
                return
            self.index += 1
            if entry.duration == 0 and entry.end or entry.fired or not (self.mask >> int(entry.end)) & 1:
                continue
            if not self._fire(entry, listener) and not seek:    # the seek ignores the result
                return

    def seek(self, mode, time, listener):
        """0x4ac0b0(track, mode, time)."""
        time = F(time)
        if self.cur == time:
            return
        self.prev = F(time + _NEG_ONE)
        self.cur = time
        self.index = 0
        frame = easing.cvttss2si32(time)
        if mode:
            self._forward(frame, listener, seek=True)
            return
        while (entry := self._query(frame)) is not None:
            self._fire(entry, listener)

    def advance(self, time, listener):
        """0x4ac330(track, time)."""
        if self.stopped:
            return
        time = F(time)
        if self.prev > time:                                    # rewind: refire the exact frame
            if self.cur == time:
                return
            self.prev = F(time + _NEG_ONE)
            self.cur = time
            self.index = 0
            frame = easing.cvttss2si32(time)
            while (entry := self._query(frame)) is not None:
                self._fire(entry, listener)
            return
        frame = easing.cvttss2si32(time)
        self.prev = self.cur
        self.cur = time
        self._forward(frame, listener, seek=False)


class TimelinePlayer:
    """The DoF timeline player at +0xd48: every track of the file, in file order."""

    def __init__(self, tracks):
        self.tracks = tracks

    def seek(self, mode, time, listener):           # 0x4acb00
        for track in self.tracks:
            track.seek(mode, time, listener)

    def advance(self, time, listener):              # 0x4acbd0
        for track in self.tracks:
            track.advance(time, listener)


def read_timeline_player(raw):
    """Build the runtime entries of every track as the loader 0x4ab630 does."""
    read_timeline(raw)                                  # header, bounds and reference checks
    _, track_count, reference_count, event_count, _, _ = struct.unpack_from("<4s5I", raw)
    refs_start = 24 + track_count * 16
    events_start = refs_start + reference_count * 8
    events, position = {}, events_start
    for _ in range(event_count):
        frame, duration, opcode, size, flags = _EVENT.unpack_from(raw, position)
        start = position + _EVENT.size
        events[position - events_start] = (frame, duration, opcode, raw[start:start + size], flags & 0xFF)
        position = start + size
    tracks = []
    for index in range(track_count):
        _, _, count, offset = struct.unpack_from("<4I", raw, 24 + index * 16)
        entries = []
        for mark, relative in struct.iter_unpack("<2I", raw[refs_start + offset:refs_start + offset + count * 8]):
            frame, duration, opcode, payload, one_shot = events[relative]
            entries.append(TimelineEntry(frame, duration, mark == 0, opcode, payload, bool(one_shot)))
        tracks.append(TimelineTrack(entries))
    return TimelinePlayer(tracks)


# ---------------------------------------------------------------------- DoF blocks
class Block:
    """A 0x40-byte transition block: start, cur, tgt (4 lanes), elapsed, time, curve, changed, force."""

    __slots__ = ("start", "cur", "tgt", "elapsed", "time", "curve", "changed", "force")

    def __init__(self, value):
        self.snap(value)
        self.curve = 0

    def snap(self, value):
        value = [F(v) for v in value]
        self.start, self.cur, self.tgt = list(value), list(value), list(value)
        self.elapsed = _ZERO
        self.time = _ZERO
        self.changed = 1
        self.force = 1

    def begin(self, start, target, time, curve):
        self.start = [F(v) for v in start]
        self.tgt = [F(v) for v in target]
        self.elapsed = _ZERO
        self.time = F(time)
        if self.time == _ZERO:
            self.cur = list(self.tgt)
        self.changed = 1
        self.force = 1
        self.curve = curve

    def step(self, dt, table, libc):
        """One block of 0xbfd80 (0xc03b1 / 0xc04bb / 0xc05c5 / 0xc06cf)."""
        time = self.time
        if time == _ZERO:
            if self.force:
                self.force = 0
            else:
                self.changed = 0
            return
        previous = self.elapsed
        elapsed = _maxss(_minss(F(previous + dt), time), _ZERO)
        self.elapsed = elapsed
        if previous == elapsed and not self.force:
            self.changed = 0
            return
        if time > _ZERO:
            if _ZERO >= elapsed:
                f = _ZERO
            elif elapsed >= time:
                f = _ONE
            else:
                f = easing.ease(F(elapsed / time), self.curve, table=table, libc_5ddd90=libc)
        elif _ZERO > time:
            if elapsed >= _ZERO:
                f = _ZERO
            elif time >= elapsed:
                f = _ONE
            else:
                f = easing.ease(F(_ONE - F(elapsed / time)), self.curve, table=table, libc_5ddd90=libc)
        else:
            f = _ONE
        g = F(_ONE - f)
        self.cur = [easing.addss(F(f * self.tgt[i]), F(g * self.start[i])) for i in range(4)]
        self.changed = 1
        self.force = 0

    def raw(self):
        return tuple(_bits(v) for v in (*self.start, *self.cur, *self.tgt, self.elapsed, self.time)) + (
            self.curve, self.changed, self.force)


def distance(a, b):
    """vsubps, vmulps, two vhaddps, vsqrtss: sqrt(((x^2 + y^2) + (z^2 + 0)))."""
    dx, dy, dz = (F(F(a[i]) - F(b[i])) for i in range(3))
    return F(np.sqrt(easing.addss(easing.addss(F(dx * dx), F(dy * dy)), F(F(dz * dz) + _ZERO))))


@dataclass
class FrameInputs:
    """What 0xbfd80 reads from the engine on one frame (see the module notes)."""
    camera_position: tuple = None        # camera +0x3d4 (x, y, z)
    camera_fov: float = None             # camera +0x420, radians
    interest_position: tuple = None      # Camera_Interest world translation; None = no Camera_Interest
    member_bones: dict = None            # member id -> bone position, for ids the lookup resolves


class MissingInputError(ValueError):
    """The simulation needs an engine value that the caller did not give."""


class DofSimulator:
    """The stage DoF object's fields used by the listener and state 0 of 0xbfd80."""

    def __init__(self, defaults, *, env_p=None, table=None, libc_5ddd90=None):
        if len(defaults) != 6:
            raise ValueError("The SIFAC DoF defaults are six floats.")
        self.defaults = [F(v) for v in defaults]
        self.env_p = None if env_p is None else [F(v) for v in env_p]
        self.table = table or easing.trig_table()
        self.libc = libc_5ddd90
        self.inputs = None                    # FrameInputs of the frame being simulated
        d = self.defaults
        self.near_base = Block([d[0], d[1], d[2], _ONE])        # +0xe00
        self.far_base = Block([d[3], d[4], d[5], _ONE])         # +0xe40
        self.near_cmd = Block([d[0], d[1], _ZERO, _ZERO])       # +0xe80
        self.far_cmd = Block([d[0], d[1], _ZERO, _ZERO])        # +0xec0 (near x/y, as the eboot writes)
        self.near_mode = 0                    # +0xf4f
        self.far_mode = 0                     # +0xf50
        self.autofocus = 0                    # +0xf4e
        self.autofocus_k = _ZERO              # +0xf48
        self.member = 0                       # +0xf00
        self.offset_far = (_ZERO, _ZERO)      # +0xf08
        self.offset_near = (_ZERO, _ZERO)     # +0xf10
        self.camera_flag = 1                  # +0xf51 (constructor 0xbef33)
        self.out = list(d)                    # +0xdd0
        self.params = list(d)                 # params +0x368: the block the defaults were copied from
        self.enable = 1                       # params +0x3a (0x80b90 at init)
        self.submitted = False

    # -- engine reads -------------------------------------------------------
    def _need(self, what):
        if self.inputs is None or getattr(self.inputs, what) is None:
            raise MissingInputError(f"The SIFAC DoF simulation needs {what} for this frame (see FrameInputs).")
        return getattr(self.inputs, what)

    def _member_distance(self, member):
        """0xb9740 lookup, 0x31500 bone, 0xb6c80 camera +0x3d4: None when the lookup fails."""
        bones = self._need("member_bones")
        bone = bones.get(member)
        if bone is None:
            return None
        return distance(self._need("camera_position"), bone)

    # -- 0xc1810 and the inline near setter --------------------------------------
    def _set_far(self, x, y, rate, time, curve, mode):
        target = [F(x), F(y), F(rate), _ONE if mode else _ZERO]
        if self.member:
            d = self._member_distance(self.member)
            if d is not None:
                target[0] = easing.addss(d, self.offset_far[0])
                target[1] = easing.addss(d, self.offset_far[1])
        self._set_block(self.far_cmd, self.far_base, target, time, curve, mode, "far_mode", 5)

    def _set_near(self, target, time, curve, mode):
        self._set_block(self.near_cmd, self.near_base, [F(v) for v in target], time, curve, mode, "near_mode", 2)

    def _set_block(self, command, base, target, time, curve, mode, mode_name, rate_index):
        time = F(time)
        if _ZERO >= time:
            command.snap(target)
        else:
            if getattr(self, mode_name) == mode:
                start = list(command.cur)
            else:
                start = [target[0], target[1], command.cur[2], command.cur[3]]
                command.snap(start)
            command.begin(start, target, time, curve)
        old = list(base.tgt)
        if mode:
            new = [old[0], old[1], _ZERO, _ZERO]
        else:
            new = [old[0], old[1], self.defaults[rate_index], _ONE]
        base.begin(old, new, time, 0)
        setattr(self, mode_name, mode)

    # -- listener 0xc1c50 -------------------------------------------------------
    def command(self, opcode, payload):
        if opcode in _UNMODELED_OPS:
            raise ValueError(f"The SIFAC DoF simulation does not model {_UNMODELED_OPS[opcode]} "
                             "(it calls the camera controller; its effect is not traced).")
        if opcode not in _PAYLOADS:
            return                            # ignored by the jump table, or not a DoF field (100, 101)
        layout, size = _PAYLOADS[opcode]
        if len(payload) != size:
            raise ValueError(f"The SIFAC DoF command {opcode} has an unexpected payload size.")
        p = struct.unpack(layout, payload) if layout else ()
        if opcode == 105:
            self.enable = 1
            self.member = 0
            self._set_far(p[0], p[1], p[2], p[3], p[4], 1)
        elif opcode == 106:
            self.member = p[0]
            self.offset_far = (F(p[1]), F(p[2]))
            self.offset_near = (F(p[4]), F(p[4]))
            self._set_far(_ZERO, _ZERO, p[3], p[6], p[7], 1)
            self._set_near([_ZERO, _ZERO, p[5], _ONE], p[6], p[7], 1)
        elif opcode == 107:
            self.enable = 1
            self.member = 0
            self._set_near([p[0], p[1], p[2], _ONE], p[3], p[4], 1)
        elif opcode in (109, 110, 111):
            if opcode == 109:
                self.member = 0
            if opcode != 111:
                target = self.far_cmd.tgt
                self._set_far(target[0], target[1], _ZERO, p[0], 0, 0)
            if opcode != 110:
                target = self.near_cmd.tgt
                self._set_near([target[0], target[1], _ZERO, _ZERO], p[0], 0, 0)
        elif opcode == 112:
            self.autofocus = 1 if p[0] else 0
            self.autofocus_k = F(p[1])
            d = self.defaults
            self.near_base.snap([d[0], d[1], d[2], _ONE])
            self.far_base.snap([d[3], d[4], d[5], _ONE])
            self.near_cmd.snap([d[0], d[1], _ZERO, _ZERO])
            self.far_cmd.snap([d[0], d[1], _ZERO, _ZERO])
            self.near_mode = 0
            self.far_mode = 0
        elif opcode == 135:
            self.camera_flag = 1
        else:
            self.camera_flag = 0

    # -- 0xbfd80, state 0 ----------------------------------------------------------
    def update(self, dt):
        dt = F(dt)
        self.submitted = False
        if self.autofocus:
            self._autofocus()
            return
        if self.member:
            for block, offsets, near in ((self.near_cmd, self.offset_near, True),
                                         (self.far_cmd, self.offset_far, False)):
                d = self._member_distance(self.member)
                if d is None:
                    continue
                if near:
                    target = [_ZERO, easing.addss(d, offsets[0]), block.tgt[2], block.tgt[3]]
                else:
                    target = [easing.addss(d, offsets[0]), easing.addss(d, offsets[1]), block.tgt[2], block.tgt[3]]
                block.tgt = target
                if block.elapsed >= block.time:
                    block.snap(target)
        for block in (self.near_cmd, self.near_base, self.far_cmd, self.far_base):
            block.step(dt, self.table, self.libc)
        near = self.near_cmd.cur if self.near_mode else self.near_base.cur
        far = self.far_cmd.cur if self.far_mode else self.far_base.cur
        self.out = [near[0], near[1], easing.addss(self.near_cmd.cur[2], self.near_base.cur[2]),
                    far[0], far[1], easing.addss(self.far_cmd.cur[2], self.far_base.cur[2])]
        self._submit(self.out)

    def _autofocus(self):
        """0xbfdc1: no submit without Camera_Interest; 0xc0211 when the FOV is not below P0."""
        if self.inputs is None:
            raise MissingInputError("The SIFAC DoF autofocus needs FrameInputs for this frame.")
        interest = self.inputs.interest_position
        if interest is None:
            return
        if self.env_p is None:
            raise MissingInputError("The SIFAC DoF autofocus needs env_p (s_camera_common_env_datas).")
        p = self.env_p
        fov = F(F(self._need("camera_fov")) * _RAD2DEG)
        if not p[0] > fov:
            d = self.defaults
            self.out = [d[0], d[1], _ZERO, d[3], d[4], _ZERO]
            self._submit(d)
            return
        dist = distance(interest, self._need("camera_position"))
        k = easing.mulss(_minss(_ONE, F(F(p[0] - fov) / F(p[0] - p[1]))), self.autofocus_k)
        add, mul = easing.addss, easing.mulss
        self.out = [_ZERO, add(dist, p[6]), mul(k, p[3]), add(dist, p[4]), add(dist, p[5]), mul(k, p[2])]
        self._submit(self.out)

    def _submit(self, values):
        """0x80bc0: copy the six floats, then clamp both rates to [0, 1]."""
        values = [F(v) for v in values]
        for i in (2, 5):
            values[i] = _maxss(_minss(values[i], _ONE), _ZERO)
        self.params = values
        self.submitted = True

    def snapshot(self):
        """Every field as bit patterns, for comparisons with the eboot."""
        return {
            "out": tuple(_bits(v) for v in self.out),
            "near_base": self.near_base.raw(), "far_base": self.far_base.raw(),
            "near_cmd": self.near_cmd.raw(), "far_cmd": self.far_cmd.raw(),
            "member": self.member,
            "offsets": tuple(_bits(v) for v in (*self.offset_far, *self.offset_near)),
            "autofocus_k": _bits(self.autofocus_k),
            "flags": (self.autofocus, self.near_mode, self.far_mode, self.camera_flag),
            "params": tuple(_bits(v) for v in self.params),
            "enable": self.enable,
        }


# ---------------------------------------------------------------------- schedule
@dataclass
class FrameRecord:
    frame: int                 # 0 = after the stage init; k = after the k-th rendered frame
    camera_time: float
    params: tuple              # nearStart, nearEnd, nearRate, farStart, farEnd, farRate (f32)
    enable: int
    submitted: bool

    def channel(self, name):
        return F(self.enable) if name == "enable" else self.params[CHANNELS.index(name)]


def camera_clock(frames, *, lead):
    """Camera times of rendered frames 1..frames on an ideal 60 fps audio clock: f32(k + lead)."""
    lead = F(lead)
    if type(frames) is not int or frames < 0 or not math.isfinite(float(lead)):
        raise ValueError("Choose a frame count and a finite lead.")
    return [F(F(k) + lead) for k in range(1, frames + 1)]


def simulate(raw, *, defaults, init_time, camera_times, dt=1.0, env_p=None, inputs=None, libc_5ddd90=None,
             observer=None):
    """Return a FrameRecord for the init and for every camera time.

    ``inputs(frame, camera_time)`` returns the FrameInputs of a frame (frame 0 is
    the init). ``dt`` is the per-frame step of 0xbfd80 in 60 fps frame units
    (1.0 for an offline 60 fps simulation). ``observer(frame, simulator, player)``
    sees the simulator and the timeline player after every frame.
    """
    player = raw if isinstance(raw, TimelinePlayer) else read_timeline_player(raw)
    sim = DofSimulator(defaults, env_p=env_p, libc_5ddd90=libc_5ddd90)
    records = []

    def frame_inputs(frame, time):
        sim.inputs = inputs(frame, time) if inputs else None

    init_time = F(init_time)
    frame_inputs(0, init_time)
    player.seek(0, _ZERO, sim.command)                  # 0xbf819
    player.seek(1, init_time, sim.command)              # 0xbf82b
    sim.update(_ZERO)                                   # 0xbf837
    records.append(FrameRecord(0, float(init_time), tuple(sim.params), sim.enable, sim.submitted))
    if observer:
        observer(0, sim, player)
    for frame, time in enumerate(camera_times, 1):
        time = F(time)
        frame_inputs(frame, time)
        player.advance(time, sim.command)               # 0xc0c00 -> 0x4acbd0
        sim.update(dt)                                  # 0xbfd80
        records.append(FrameRecord(frame, float(time), tuple(sim.params), sim.enable, sim.submitted))
        if observer:
            observer(frame, sim, player)
    return records


# ---------------------------------------------------------------------- camera_env_datas
_SYMBOL = b"SYM\0\x18\0\0\0"
_COMMON_ENV = b"s_camera_common_env_datas\0"


def read_camera_env_p(data):
    """The 12 floats of ``s_camera_common_env_datas`` in camera_env_datas.bin (BLBN).

    The eboot copies this row to 0xe40138; autofocus reads P0..P6.
    """
    if not isinstance(data, bytes) or data[:4] != b"BLBN" or len(data) > 1024 * 1024:
        raise ValueError("Choose the SIFAC camera_env_datas.bin file.")
    found = None
    symbol = data.find(_SYMBOL, 12)
    while 0 <= symbol <= len(data) - 36:
        if symbol % 4 == 0:
            start, name, size = struct.unpack_from("<QQ4xI", data, symbol + 12)
            if data[name:name + len(_COMMON_ENV)] == _COMMON_ENV:
                if found is not None or size < 48 or start + 48 > len(data):
                    raise ValueError("Invalid s_camera_common_env_datas symbol.")
                found = start
        symbol = data.find(_SYMBOL, symbol + len(_SYMBOL))
    if found is None:
        raise ValueError("camera_env_datas.bin has no s_camera_common_env_datas.")
    return [F(v) for v in struct.unpack_from("<12f", data, found)]


# ---------------------------------------------------------------------- exact key reduction
def _lerp_interior(a, b, span):
    """The reconstruction of a linear segment at offsets 1..span-1: t = f32(offset)/f32(span), t*b + (1 - t)*a.

    One f32 operation per step, element by element. ``reduce_keys`` and ``expand_keys`` both use it, so
    they agree bit for bit (NaN payloads included).
    """
    t = np.arange(1, span, dtype=np.float32) / np.float32(span)
    with np.errstate(all="ignore"):
        return t * np.float32(b) + (np.float32(1.0) - t) * np.float32(a)


def expand_keys(keys, count):
    """Rebuild ``count`` frames from (frame, value, mode) keys; mode 'hold' or 'linear' to the next key.

    A key's own frame always gets the key value; a linear key fills the frames up
    to the next key with ``_lerp_interior``.
    """
    if not keys or keys[0][0] != 0:
        raise ValueError("Keys must start at frame 0.")
    values = []
    with np.errstate(all="ignore"):
        for index, (frame, value, mode) in enumerate(keys):
            end = keys[index + 1][0] if index + 1 < len(keys) else count
            if not frame < end:
                raise ValueError("Key frames must increase.")
            if mode == "linear":
                if index + 1 >= len(keys):
                    raise ValueError("A linear key needs a following key.")
                target = keys[index + 1][1]
                values.append(F(value))
                values.extend(_lerp_interior(F(value), F(target), end - frame))
            elif mode == "hold":
                values.extend(F(value) for _ in range(frame, end))
            else:
                raise ValueError("Key modes are 'hold' and 'linear'.")
    if len(values) != count:
        raise ValueError("The keys do not cover the frames.")
    return values


def reduce_keys(values, *, max_linear_span=4096):
    """Drop every key that hold or linear reconstruction reproduces bit for bit.

    Greedy: a run of equal values is one hold key; otherwise a linear key reaches
    as far as every frame in between is reproduced exactly (the search stops at
    the first frame that is not). The last frame of a hold may start a linear key.
    Returns [(frame, f32 value, mode)], checked against the input before it is returned.
    """
    array = np.array([F(v) for v in values], dtype=np.float32)
    bits = array.view(np.uint32)
    count = len(array)
    reach = {}

    def linear_end(start):
        if start not in reach:
            best = None
            for end in range(start + 2, min(count, start + max_linear_span + 1)):
                rebuilt = _lerp_interior(array[start], array[end], end - start).view(np.uint32)
                if not np.array_equal(rebuilt, bits[start + 1:end]):
                    break
                best = end
            reach[start] = best
        return reach[start]

    keys, i = [], 0
    while i < count:
        j = i + 1
        while j < count and bits[j] == bits[i]:
            j += 1
        if j > i + 1 or j >= count:
            keys.append((i, array[i], "hold"))
            i = j - 1 if j < count and linear_end(j - 1) is not None else j
            continue
        end = linear_end(i)
        if end is None:
            keys.append((i, array[i], "hold"))
            i += 1
        else:
            keys.append((i, array[i], "linear"))
            i = end
    rebuilt = expand_keys(keys, count) if keys else []
    if not np.array_equal(np.array(rebuilt, dtype=np.float32).view(np.uint32), bits):
        raise AssertionError("The SIFAC DoF key reduction lost a value.")
    return keys


def schedule_keys(records):
    """Exact keys per channel (CHANNELS) for a list of FrameRecord."""
    return {name: reduce_keys([record.channel(name) for record in records]) for name in CHANNELS}
