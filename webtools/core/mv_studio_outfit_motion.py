"""Transfer an MV's authored body clips to a compatible replacement skeleton."""
import base64
import json
import struct
from collections import Counter, defaultdict

from .model_viewer import _Glb

INCOMPATIBLE = "The replacement model cannot play this performer's dance. Choose a model with a compatible skeleton."
PARTIAL = "The replacement model is dancing. Some animation channels have no matching bones."
_TRANSFORMS = frozenset({"translation", "rotation", "scale"})


def _unpack(raw):
    size, = struct.unpack_from("<I", raw, 12)
    document = json.loads(raw[20:20 + size])
    offset = 20 + size
    binary = b""
    if offset < len(raw):
        length, kind = struct.unpack_from("<I4s", raw, offset)
        if kind == b"BIN\0" and length <= len(raw) - offset - 8:
            binary = memoryview(raw)[offset + 8:offset + 8 + length]
    return document, binary


def _paths(doc):
    """Canonical bone paths, using the Unity name when the GLB exporter supplied it."""
    nodes = doc.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) > 8192:
        raise ValueError(INCOMPATIBLE)
    parents = {}
    for index, node in enumerate(nodes):
        for child in node.get("children", ()):
            if type(child) is not int or not 0 <= child < len(nodes) or child in parents:
                raise ValueError(INCOMPATIBLE)
            parents[child] = index

    result = {}
    for index in range(len(nodes)):
        chain, seen, current = [], set(), index
        while current is not None and current not in result:
            if current in seen or len(seen) >= 256:
                raise ValueError(INCOMPATIBLE)
            seen.add(current)
            node = nodes[current]
            extras = node.get("extras")
            name = (extras.get("originalName") if isinstance(extras, dict) else None) or node.get("name", "")
            chain.append((current, name))
            current = parents.get(current)
        path = result.get(current, ())
        for current, name in reversed(chain):
            path = (*path, name) if isinstance(name, str) and name else path
            if len(path) > 256:
                raise ValueError(INCOMPATIBLE)
            result[current] = path
    return result


def _matching_nodes(source, target):
    def offsets(path):
        # Ignore up to four exporter/group roots, but require a matching parent.
        return range(min(5, len(path) - 1))

    def suffixes(paths):
        counts, indices = Counter(), {}
        for node, path in paths.items():
            for offset in offsets(path):
                suffix = path[offset:]
                counts[suffix] += 1
                indices[suffix] = node
        return counts, indices

    original = _paths(source)
    ours, _ = suffixes(original)
    target_paths = _paths(target)
    theirs, indices = suffixes(target_paths)
    matches = {}
    for node, path in original.items():
        for offset in offsets(path):
            suffix = path[offset:]
            if ours[suffix] == theirs[suffix] == 1:
                matches[node] = indices[suffix]
                break
    # A GLB exporter may make the animated Move bone itself the scene root.
    # Infer its match from children that have already matched their full bone paths.
    def full_paths(paths):
        result = defaultdict(list)
        for node, path in paths.items():
            result[path].append(node)
        return result

    source_full, target_full = full_paths(original), full_paths(target_paths)
    root_matches = defaultdict(set)
    for left, right in matches.items():
        a, b = original[left][:-1], target_paths[right][:-1]
        if not a or not b or min(len(a), len(b)) != 1 or a[-1] != b[-1]:
            continue
        if len(source_full[a]) == len(target_full[b]) == 1:
            root_matches[source_full[a][0]].add(target_full[b][0])
    for node, candidates in root_matches.items():
        if node not in matches and len(candidates) == 1:
            matches[node] = next(iter(candidates))
    return matches


def transfer(source_raw, target_raw, clips):
    """Return a destination GLB and the clip metadata for its timeline controller."""
    try:
        return _transfer(source_raw, target_raw, clips)
    except (AttributeError, IndexError, KeyError, OverflowError, struct.error, TypeError) as error:
        raise ValueError(INCOMPATIBLE) from error


def _transfer(source_raw, target_raw, clips):
    source, data = _unpack(source_raw)
    target, binary = _unpack(target_raw)
    match = _matching_nodes(source, target)
    glb = _Glb()
    glb.doc, glb.data = target, bytearray(binary)
    buffers = target.setdefault("buffers", [])
    if not buffers:
        buffers.append({})
    if uri := buffers[0].pop("uri", None):
        # GLBs can also keep buffer zero in an embedded data URL.
        content = uri.partition(",")[2]
        try:
            glb.data = bytearray(base64.b64decode(content, validate=True))
        except ValueError as error:
            raise ValueError(INCOMPATIBLE) from error
    if not 0 <= buffers[0].get("byteLength", 0) <= len(glb.data):
        raise ValueError(INCOMPATIBLE)
    views = target.setdefault("bufferViews", [])
    accessors = target.setdefault("accessors", [])
    copied_views, copied_accessors = {}, {}

    def copy_accessor(index):
        if index in copied_accessors:
            return copied_accessors[index]
        original = source["accessors"][index]
        if not isinstance(original, dict) or "sparse" in original:
            raise ValueError(INCOMPATIBLE)
        view_index = original["bufferView"]
        if view_index not in copied_views:
            view = source["bufferViews"][view_index]
            start, length = view.get("byteOffset", 0), view["byteLength"]
            if view.get("buffer") != 0 or view.get("extensions") or min(start, length) < 0 or start + length > len(data):
                raise ValueError(INCOMPATIBLE)
            mapped = glb.view(data[start:start + length])
            if "byteStride" in view:
                views[mapped]["byteStride"] = view["byteStride"]
            copied_views[view_index] = mapped
        copied_accessors[index] = len(accessors)
        accessors.append({**original, "bufferView": copied_views[view_index]})
        return copied_accessors[index]

    animations = target.setdefault("animations", [])
    by_name = {item["name"]: item for item in source.get("animations", []) if "name" in item}
    names = {item.get("name") for item in animations}
    metadata, partial = [], False
    for clip in clips:
        animation = by_name.get(clip["name"])
        if animation is None:
            raise ValueError(INCOMPATIBLE)
        name, suffix = clip["name"], 1
        while name in names:
            name = f"{clip['name']}__mv{suffix}"
            suffix += 1
        names.add(name)
        extras = animation.get("extras", {})
        euler = {row["channel"]: row for row in extras.get("unityEuler", [])}
        output = {"name": name, "samplers": [], "channels": [],
                  "extras": {key: value for key, value in extras.items() if key != "unityEuler"}}
        for index, channel in enumerate(animation["channels"]):
            node, path = channel["target"]["node"], channel["target"]["path"]
            if path not in _TRANSFORMS or node not in match:
                partial = True
                continue
            sampler = animation["samplers"][channel["sampler"]]
            sampler_index = len(output["samplers"])
            output["samplers"].append({**sampler, "input": copy_accessor(sampler["input"]),
                                       "output": copy_accessor(sampler["output"])})
            output["channels"].append({"sampler": sampler_index, "target": {"node": match[node], "path": path}})
            if row := euler.get(index):
                output["extras"].setdefault("unityEuler", []).append({
                    **row, "channel": len(output["channels"]) - 1, "input": copy_accessor(row["input"]),
                    "output": copy_accessor(row["output"]),
                })
        if not output["channels"]:
            raise ValueError(INCOMPATIBLE)
        metadata.append({**clip, "name": name, "index": len(animations), "channels": len(output["channels"]),
                         "bindingComplete": clip.get("bindingComplete") is not False
                         and len(output["channels"]) == len(animation["channels"])})
        animations.append(output)
    return glb.finish(), metadata, partial
