"""Read the depth-of-field commands in a SIFAC scene timeline (read-only).

The commands live on the kind-0 track of ``scene_NNNN_000_default.btlb``. The
field layout follows the stage listener in the PS4 eboot (0xc1c50, jump table
0x5e9494); the payload starts 0x10 bytes into each event. Names reuse the static
``dofData`` block read by ``sifac_stage_lighting`` (nearStart, nearEnd,
nearRate, farStart, farEnd, farRate).

Certain from the eboot:
- 105 and 107 switch DOF on with no tracked member (targetChr 0) and move the far
  (105) or near (107) values over ``time`` (a duration in 60 fps frames, not
  seconds: the original songs hold 10-150, mostly 20 and 30; the engine's dt unit
  is not traced here); 106 sets targetChr from its
  first word and adds the far start/end offsets to the camera-target distance;
  its near offset is stored to both near offset slots (this+0xf10 and +0xf14).
- 109 fades the far and near rates to 0 over ``time`` (frames, as above), 110 only far,
  111 only near; all three read one float at the payload start. 112 resets the
  four DOF vectors at once, sets a flag from a nonzero first byte and stores the
  32-bit word at payload +4 (meaning unknown).
- 135 and 136 set and clear a camera flag of unknown meaning; they are listed
  separately as ``cameraFlag`` events. The listener's jump table covers ops
  100-136: 102-104, 108, 113-129 and 132-134 are ignored by the game, and 100,
  101, 130 and 131 are handled but not decoded here (130 and 131 call into
  another object at this+0x28, not the DOF fields).

Inferred, not proven:
- ``curve`` is the easing kind passed to the transition routine (0xc1810).
- The start/end/rate order inside the 4-float vectors, and the base of the
  106 member index (the original songs use 1-19, never 0).
- The 112 word is a float (the original songs hold values such as 1.0, 1.2
  and 2.0).
"""
import math
from struct import Struct

from .sifac_stage_timeline import read_timeline


# Opcode -> command name, payload layout, field names and payload size. 112 reads one byte, then a float.
_COMMANDS = {
    105: ("far", "<ffffi", ("farStart", "farEnd", "farRate", "time", "curve"), 20),
    106: ("member", "<iffffffi",
          ("targetChr", "farStartOffset", "farEndOffset", "farRate", "nearOffset", "nearRate", "time",
           "curve"), 32),
    107: ("near", "<ffffi", ("nearStart", "nearEnd", "nearRate", "time", "curve"), 20),
    109: ("fade", "<f", ("time",), 4),
    110: ("fade", "<f", ("time",), 4),
    111: ("fade", "<f", ("time",), 4),
    112: ("reset", "<B3xf", ("flag", "value"), 8),
}
_FADES = {109: (True, True), 110: (True, False), 111: (False, True)}
_CAMERA_FLAGS = {135: True, 136: False}


def _fields(opcode, payload):
    command, layout, names, size = _COMMANDS[opcode]
    if len(payload) != size:
        raise ValueError(f"The SIFAC DOF command {opcode} has an unexpected payload size.")
    values = Struct(layout).unpack(payload)
    if not all(math.isfinite(value) for value in values):
        raise ValueError(f"The SIFAC DOF command {opcode} has an invalid number.")
    fields = dict(zip(names, values))
    if opcode in (105, 107):
        fields["targetChr"] = 0
    elif opcode in _FADES:
        fields["far"], fields["near"] = _FADES[opcode]
    return command, fields


def read_dof(raw, *, fps):
    """Return the timed DOF commands and camera flag events of a scene timeline.

    ``seconds`` is the source frame on the timeline's own clock at ``fps``.
    """
    if type(fps) not in (int, float) or not math.isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("Choose a valid frame rate for the SIFAC scene timeline.")
    tracks = [track for track in read_timeline(raw) if track["kind"] == 0]
    if len(tracks) != 1:
        raise ValueError("The SIFAC scene timeline must have exactly one kind-0 track.")
    dof, camera_flags = [], []
    for event in tracks[0]["events"]:
        opcode = event["opcode"]
        timing = {"index": event["index"], "sourceFrame": event["sourceFrame"],
                  "sourceDuration": event["sourceDuration"], "seconds": event["sourceFrame"] / fps,
                  "opcode": opcode}
        if opcode in _COMMANDS:
            command, fields = _fields(opcode, bytes.fromhex(event["payload"]))
            dof.append({**timing, "command": command, **fields})
        elif opcode in _CAMERA_FLAGS:
            if event["payload"]:
                raise ValueError(f"The SIFAC camera flag command {opcode} has an unexpected payload size.")
            camera_flags.append({**timing, "set": _CAMERA_FLAGS[opcode]})
    return {"dof": dof, "cameraFlag": camera_flags}
