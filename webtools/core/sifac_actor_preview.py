"""Attach one authored SIFAC motion to a SIFAS actor's temporary GLB preview."""

import base64
import hashlib
import lzma
import math
from pathlib import Path
import struct
import zlib

import numpy as np

from webtools import filebrowser

from . import model_viewer, mv_studio_outfit_motion, sifac_actor_motion, sifac_stage_source


_BMARC = b"BMAR104\0"
_CHANNEL_WIDTHS = {"translation": 3, "rotation": 4, "scale": 3}


def _read_source(value, expected_sha256, role):
    chosen = Path(value).expanduser()
    path = chosen.resolve()
    if chosen.is_symlink() or not filebrowser.is_within_allowed(path):
        raise PermissionError("The SIFAC actor source is outside the allowed folders.")
    if path.suffix.casefold() not in {".bmarc", ".pac"} or not path.is_file():
        raise ValueError("Choose an existing SIFAC actor PAC or BMARC.")
    limit = sifac_stage_source.MAX_SOURCE_BYTES
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("The SIFAC actor source is empty or exceeds the import limit.")
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ValueError(f"The SIFAC {role} source has changed since this project was saved.")
    return path, data, digest


def _member(data, member, directory, native):
    if data.startswith(_BMARC):
        if member is not None:
            raise ValueError("A standalone BMARC does not have an enclosing PAC member path.")
        return data, None

    entry = sifac_stage_source._arc(data, native)
    if member is not None:
        if not isinstance(member, str) or not 0 < len(member) <= 1024:
            raise ValueError("The SIFAC actor archive member path is invalid.")
        parts = member.casefold().split("/")
        if (len(parts) > 4 or not parts[-1].endswith(".bmarc") or any(not part.endswith(".pac") for part in parts[:-1])
                or any(part in {"", ".", ".."} or "\\" in part for part in parts)):
            raise ValueError("The SIFAC actor archive member path is invalid.")
        for part in parts[:-1]:
            entry = sifac_stage_source._arc(entry[part], native)
        return entry[parts[-1]], "/".join(parts)

    nested = f"{directory}.pac"
    prefix = ""
    if nested in entry:
        entry = sifac_stage_source._arc(entry[nested], native)
        prefix = nested + "/"
    candidates = [name for name, raw in entry.items() if name.endswith(".bmarc") and raw.startswith(_BMARC)]
    if len(candidates) != 1:
        raise ValueError("Choose the exact BMARC member in the SIFAC actor PAC.")
    name = candidates[0]
    return entry[name], prefix + name


def _samples(clip, first_frame, max_duration):
    fps, last_frame = float(clip.fps), clip.end_frame
    if (not 1 <= fps <= 240 or type(last_frame) is not int
            or type(first_frame) is not int or not 0 <= first_frame < last_frame):
        raise ValueError("Choose a first frame inside the SIFAC motion.")
    if max_duration is not None:
        if type(max_duration) not in (int, float) or not 0 < max_duration <= 3600:
            raise ValueError("Choose a SIFAC motion preview duration between 0 and 3600 seconds.")
        last_frame = min(last_frame, first_frame + math.floor(max_duration * fps))
    if last_frame <= first_frame or (last_frame - first_frame) / fps > 3600:
        raise ValueError("Choose a SIFAC motion range with at least two frames and no more than one hour.")
    return fps, last_frame


def _glb(raw):
    doc, binary = mv_studio_outfit_motion._unpack(raw)
    buffers = doc.setdefault("buffers", [])
    if not buffers:
        buffers.append({})
    if uri := buffers[0].pop("uri", None):
        binary = base64.b64decode(uri.partition(",")[2], validate=True)
    size = buffers[0].get("byteLength", 0)
    if type(size) is not int or not 0 <= size <= len(binary):
        raise ValueError("The SIFAS actor's model buffer is invalid.")
    glb = model_viewer._Glb()
    glb.doc = doc
    glb.data = bytearray(binary[:size])
    doc.setdefault("bufferViews", [])
    doc.setdefault("accessors", [])
    return glb


def _append(glb, clip_name, keys):
    times = np.asarray(keys["times"], dtype=np.float32)
    if (times.ndim != 1 or len(times) < 2 or times[0] != 0
            or not np.isfinite(times).all() or (np.diff(times) <= 0).any()):
        raise ValueError("The SIFAC motion has an invalid preview clock.")
    animations = glb.doc.setdefault("animations", [])
    names = {clip.get("name") for clip in animations}
    name = clip_name
    for suffix in range(1, len(animations) + 2):
        if name not in names:
            break
        name = f"{clip_name}__sifac{suffix}"
    clock = glb.attribute(times.reshape(-1, 1), "SCALAR", bounds=True, target=None)
    animation = {"name": name, "samplers": [], "channels": []}
    destinations = set()
    for channel in keys["channels"]:
        node, path = channel["node"], channel["path"]
        width = _CHANNEL_WIDTHS.get(path)
        values = np.asarray(channel["values"], dtype=np.float32)
        if (type(node) is not int or not 0 <= node < len(glb.doc["nodes"]) or width is None
                or (node, path) in destinations or values.shape != (len(times), width)):
            raise ValueError("The SIFAC motion has an invalid destination channel.")
        destinations.add((node, path))
        animation["channels"].append({"sampler": len(animation["samplers"]), "target": {"node": node, "path": path}})
        animation["samplers"].append({"input": clock, "output": glb.attribute(values, f"VEC{width}", target=None),
                                      "interpolation": "LINEAR"})
    if not destinations:
        raise ValueError("The SIFAC motion has no matching SIFAS channels.")
    animations.append(animation)
    return {"name": name, "index": len(animations) - 1, "duration": float(times[-1])}


def load_preview(rest_path, motion_path, *, target_raw, target_bones, first_frame, max_duration=None,
                 expected_rest_sha256=None, expected_motion_sha256=None, rest_member=None, motion_member=None,
                 clip_name=None, source_to_target=None, aliases=None):
    """Return an ephemeral actor preview and the exact local source references for reopening.

    The caller supplies the validated base actor GLB and its rig records. The
    first frame is an explicit source frame and becomes time zero. The default
    retargeting basis is inferred from the source and target anatomical rests.
    """
    rest_path, rest, rest_sha256 = _read_source(rest_path, expected_rest_sha256, "rest model")
    motion_path, motion, motion_sha256 = _read_source(motion_path, expected_motion_sha256, "motion")
    if aliases is not None and (not isinstance(aliases, dict) or len(aliases) > 4096 or
                                any(not isinstance(name, str) or not isinstance(source, str) or not name or not source
                                    for name, source in aliases.items())):
        raise ValueError("The SIFAC joint aliases are invalid.")
    native, bmarc, _, _ = sifac_stage_source.decoder_modules()
    try:
        rest, rest_member = _member(rest, rest_member, "model", native)
        motion, motion_member = _member(motion, motion_member, "motion", native)
        rest_name = Path(rest_member).stem if rest_member else rest_path.stem
        motion_name = Path(motion_member).stem if motion_member else motion_path.stem
        model = sifac_stage_source._parse_bmarc(rest, rest_name, bmarc).model
        archive = sifac_stage_source._parse_bmarc(motion, motion_name, bmarc)
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC actor source contains invalid, missing or truncated archive data.") from error
    if model is None or not model.bones:
        raise ValueError("The SIFAC rest source does not contain an actor skeleton.")
    clips = [clip for clip in archive.animations if clip_name is None or clip_name == clip.name]
    if len(clips) != 1:
        raise ValueError("Choose one named SIFAC actor motion in the source BMARC.")
    clip = clips[0]
    fps, last_frame = _samples(clip, first_frame, max_duration)
    glb = _glb(target_raw)
    keys = sifac_actor_motion.build_keys(model, clip, glb.doc.get("nodes", []), target_bones,
                                        first_frame=first_frame, last_frame=last_frame,
                                        source_to_target=source_to_target, aliases=aliases)
    keys = sifac_actor_motion.apply_affine_scales(glb.doc, keys)
    animation = _append(glb, clip.name, keys)
    token = model_viewer.cache_preview(glb.finish())
    source = {"kind": "sifac-actor-bma", "restPath": str(rest_path), "restSha256": rest_sha256, "restMember": rest_member,
              "motionPath": str(motion_path), "motionSha256": motion_sha256, "motionMember": motion_member, "clipName": clip.name,
              "firstFrame": first_frame, "maxDuration": max_duration, "sourceToTarget": keys["basis"] if source_to_target is not None else None,
              "aliases": dict(aliases or {})}
    coverage = {**keys["coverage"], "firstFrame": first_frame, "lastFrame": last_frame, "fps": fps,
                "basis": keys["basis"], "basisMode": "explicit" if source_to_target is not None else "anatomical",
                "channels": len(keys["channels"])}
    return {"glb": f"/api/viewer/model/{token}.glb", "animation": animation, "motionSource": source, "sourceCoverage": coverage}
