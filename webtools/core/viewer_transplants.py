"""Source-bound costume operations for the shared 3D editing workspace.

The existing transplant tools do the actual Unity work. This adapter gives them
an immutable donor and a copy of the current body edits, and replaces only the
displayed model member when the wearer came from an archive.
"""
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time
import zipfile

from webtools import filebrowser
from webtools.core import model_edits, model_platforms, viewer_archive
from webtools.core.sukusta import default_sukusta_dir

MAX_DONOR_BYTES = 96 * 1024 * 1024
COMPANION_HINT = "viewer-companions.json"
OPERATIONS = {"costume", "part", "lower"}
MAX_PART_BONES = 512
MAX_PART_TRIANGLES = 200000
FACE_PREVIEW_BYTES = 16 * 1024 * 1024
PART_SELECTION_FIELDS = {"partSelectionMode", "partRoots", "includeDescendants", "triangleIndices", "donorSha256", "donorMesh", "donorSelectionFingerprint"}
OPTIONAL_FIELDS = {"matchSkin", "skinOnly", "excludeAccessories", "selectionScope", "donorRenderer", "targetRenderer", "mesh_state", "reuseEmptyUV", "relocateEmptyUV", "upscaleTexturesForUVReuse", "uvPlacement"} | PART_SELECTION_FIELDS
_OS_PATH_ALIASES = (("/var", "/private/var"), ("/tmp", "/private/tmp"),
                    ("/data/user/0", "/data/data"))


def _geometry(model, renderer=None, *, environment=None):
    import UnityPy
    import numpy as np
    import lower_body_swap as lower
    environment = environment if environment is not None else UnityPy.load(model)
    if renderer is not None and any(obj.path_id == int(renderer) and obj.type.name == "MeshRenderer"
                                    for obj in environment.objects):
        import costume_part_transplant as cpt
        rigid = cpt.rigid_donor_geometry(environment, renderer)
        return {"renderer": str(rigid["renderer"].path_id), "mesh": str(rigid["mesh"].path_id),
                "rigid": True, "anchor": rigid["anchor"], "triangles": rigid["triangles"].tolist()}
    body = lower.BodyMesh(environment, model, renderer)
    if body.n > 100000 or len(body.tris()) > 200000:
        raise ValueError("The donor mesh exceeds the transplant preview limits.")
    _, positions = lower.band_selection(body, -10, 10, "central", False, "mesh")
    triangles = body.tris()
    names = body.dom_names()
    if not np.isfinite(body.bw).all() or np.any(body.bw < 0):
        raise ValueError("The donor has invalid skin weights.")
    if np.any((body.bw > 0) & ((body.bi < 0) | (body.bi >= len(body.bones)))):
        raise ValueError("The donor skin refers to a missing bone.")
    return {"renderer": str(body.smr_obj.path_id), "mesh": str(body.mesh_obj.path_id),
            "positions": positions.tolist(), "triangles": triangles.tolist(),
            "boneNames": body.bones,
            "skin": [[[int(i), float(w)] for i, w in zip(ids, weights)]
                     for ids, weights in zip(body.bi, body.bw)],
            "anatomy": np.isin(names, list(lower.ANATOMY)).tolist(),
            "regions": {key: np.isin(names, list(value)).tolist() for key, value in lower.REGIONS.items()},
            "components": lower._components(body.pos, triangles, body.n).tolist()}


def _read_donor(path):
    if not isinstance(path, str) or len(path) > 4096:
        raise ValueError("Choose a donor costume file.")
    supplied = Path(path).expanduser().absolute()
    if supplied.is_symlink():
        raise ValueError("Choose a real donor file, not a symbolic link.")
    # Native pickers return canonical roots, but an earlier caller can still
    # hold an OS spelling of the same path. Only these actual system aliases
    # may cross a configured boundary; arbitrary selected links may not.
    for alias, destination in _OS_PATH_ALIASES:
        alias, destination = Path(alias), Path(destination)
        if supplied.is_relative_to(alias) and alias.is_symlink() and alias.resolve() == destination:
            supplied = destination / supplied.relative_to(alias)
            break
    roots = [Path(value).expanduser().absolute() for value in
             (*filebrowser.allowed_roots().values(), default_sukusta_dir(""))]
    # Check from the outer configured boundary so a derived picker subfolder
    # cannot make an interior symlink into a new trusted root. A selected file
    # root authorizes only itself, never its parent or sibling files.
    boundaries = sorted({root for value in roots for root in (value, value.resolve())},
                        key=lambda value: len(value.parts))
    for boundary in boundaries:
        try:
            relative = supplied.relative_to(boundary)
        except ValueError:
            continue
        if relative.parts and boundary.is_file():
            continue
        cursor = boundary
        for component in relative.parts:
            cursor /= component
            if cursor.is_symlink():
                raise ValueError("Choose a real donor file, not a symbolic link.")
        break
    else:
        raise PermissionError("The donor costume is outside the allowed folders.")
    value = supplied.resolve()
    if not filebrowser.is_within_allowed(value):
        raise PermissionError("The donor costume is outside the allowed folders.")
    if not value.is_file() or not 0 < value.stat().st_size <= MAX_DONOR_BYTES:
        raise ValueError("Choose a donor costume smaller than 96 MiB.")
    from . import viewer_mod_sources
    raw = viewer_mod_sources._read(value)
    return value, raw


def _platform(path, *, environment=None):
    import UnityPy
    environment = environment if environment is not None else UnityPy.load(str(path))
    return model_platforms.from_environment(environment, path)


def _donor_model(expanded, *, environments=None):
    import UnityPy
    candidates = []
    for path in expanded.paths:
        environment = UnityPy.load(path)
        if environments is not None:
            environments[path] = environment
        if any(obj.type.name == "SkinnedMeshRenderer" for obj in environment.objects):
            candidates.append(path)
    if len(candidates) != 1:
        raise ValueError("Choose a donor containing one costume model, or select its Unity bundle directly.")
    return candidates[0]


def _selection_fingerprint(model, donor_sha256, variant, geometry):
    values = [donor_sha256, variant, hashlib.sha256(Path(model).read_bytes()).hexdigest(),
              geometry["renderer"], geometry["mesh"]]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _donor_renderers(environment, *, allow_rigid):
    import costume_part_transplant as cpt
    renderers = []
    for obj in environment.objects:
        kind = obj.type.name
        if kind == "SkinnedMeshRenderer":
            tree = obj.read_typetree()
            if not tree.get("m_Bones"):
                continue
            pointer = tree.get("m_Mesh", {})
            mesh = obj.assets_file.objects.get(pointer.get("m_PathID")) if pointer.get("m_FileID", 0) == 0 else None
            if mesh is not None and mesh.type.name == "Mesh":
                renderers.append({"value": str(obj.path_id), "label": mesh.read_typetree().get("m_Name", "Mesh")})
        elif allow_rigid and kind == "MeshRenderer":
            row = {"value": str(obj.path_id), "rigid": True}
            try:
                row["label"] = cpt.rigid_donor_geometry(environment, obj)["name"]
            except ValueError as error:
                pointer = obj.read_typetree().get("m_GameObject", {})
                owner = obj.assets_file.objects.get(pointer.get("m_PathID")) if pointer.get("m_FileID", 0) == 0 else None
                row["label"] = owner.read_typetree().get("m_Name", "Mesh") if owner is not None and owner.type.name == "GameObject" else "Mesh"
                row["reason"] = str(error)
            renderers.append(row)
    return renderers


def inspect_donor(path, variant="primary", *, cache_root, renderer=None, operation="part"):
    """Return verified donor meshes and part choices without editing the model."""
    if variant not in ("primary", "unmasked"):
        raise ValueError("Choose a valid donor costume variant.")
    if operation not in OPERATIONS:
        raise ValueError("Choose a costume transplant operation.")
    donor, raw = _read_donor(path)
    root = model_edits._safe_root(cache_root)
    with tempfile.TemporaryDirectory(prefix="transplant-inspect-", dir=root) as directory:
        original = Path(directory) / donor.name
        original.write_bytes(raw)
        choices = {str(original): variant} if zipfile.is_zipfile(original) and variant == "unmasked" else None
        with viewer_archive.expand_inputs([str(original)], root, choices) as expanded:
            environments = {}
            model = _donor_model(expanded, environments=environments)
            import costume_part_transplant as cpt
            env = environments[model]
            renderers = _donor_renderers(env, allow_rigid=operation == "part")
            if renderer is not None:
                options = [row for row in renderers if row["value"] == renderer]
                if len(options) != 1:
                    raise ValueError("Choose a valid donor mesh.")
                if options[0].get("reason"):
                    raise ValueError(options[0]["reason"])
            geometry = _geometry(model, renderer, environment=env)
            parts = [] if geometry.get("rigid") else cpt.part_hierarchy(model, renderer=geometry["renderer"], environment=env)
            digest = hashlib.sha256(raw).hexdigest()
            return {"name": donor.name, "parts": parts, "platform": _platform(model, environment=env), "geometry": geometry,
                    "renderers": renderers,
                    "sha256": digest,
                    "selectionFingerprint": _selection_fingerprint(model, digest, variant, geometry),
                    "cutPresets": [
                        {"value": "hip_fix", "label": "Knee to waist", "low": .5, "high": .92},
                        {"value": "calf", "label": "Calf to waist", "low": .3, "high": .96},
                        {"value": "ankle", "label": "Ankle to waist", "low": .11, "high": .96},
                        {"value": "whole", "label": "Whole lower body", "low": -.05, "high": 1.06},
                        {"value": "custom", "label": "Custom range"}]}


def _part_selection(model, params):
    """Resolve a checked UI selection against the immutable donor model."""
    import UnityPy
    import costume_part_transplant as cpt
    environment = UnityPy.load(model)
    geometry = _geometry(model, params["donorRenderer"] or None, environment=environment)
    if params["donorMesh"] and geometry["mesh"] != params["donorMesh"]:
        raise ValueError("The selected donor mesh changed. Load the donor again.")
    fingerprint = _selection_fingerprint(model, params["donorSha256"], params["variant"], geometry)
    if params["donorSelectionFingerprint"] and params["donorSelectionFingerprint"] != fingerprint:
        raise ValueError("The selected donor variant or mesh changed. Load it again.")
    selected = {"donorRenderer": geometry["renderer"], "donorMesh": geometry["mesh"], "donorSelectionFingerprint": fingerprint}
    if params["partSelectionMode"] == "triangles":
        if any(index >= len(geometry["triangles"]) for index in params["triangleIndices"]):
            raise ValueError("A selected triangle is outside the original donor mesh.")
        return {**selected, "partBones": [], "triangleIndices": params["triangleIndices"]}
    if geometry.get("rigid"):
        raise ValueError("Select donor faces for a rigid accessory.")
    choices = cpt.part_hierarchy(model, renderer=geometry["renderer"], environment=environment)
    available = {item["value"]: item for item in choices}
    roots = params["partRoots"] or [params["partRoot"]]
    if any(root not in available for root in roots):
        raise ValueError("The selected part no longer exists in the donor costume.")
    names = set()
    for root in roots:
        names.update(available[root]["bones"] if params["includeDescendants"] else [root])
    return {**selected, "partBones": [name for name in geometry["boneNames"] if name in names], "triangleIndices": []}


def _resolve_snapshot_selection(raw, name, params):
    with tempfile.TemporaryDirectory(prefix="transplant-selection-") as directory:
        root = Path(directory)
        donor = root / name
        donor.write_bytes(raw)
        choices = {str(donor): params["variant"]} if zipfile.is_zipfile(donor) and params["variant"] == "unmasked" else None
        with viewer_archive.expand_inputs([str(donor)], root / "cache", choices) as expanded:
            return _part_selection(_donor_model(expanded), {**params, "donorSha256": hashlib.sha256(raw).hexdigest()})


def _face_export_raw(source, previews, containers):
    ci, member = source["container"], source["member"]
    if type(ci) is not int or not 0 <= ci < len(containers):
        raise ValueError("A facial companion is outside its original export.")
    raw = model_edits._read(Path(previews[ci]))
    if member is not None:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entry = archive.getinfo(member)
            if not 0 < entry.file_size <= FACE_PREVIEW_BYTES:
                raise ValueError("The edited facial companion exceeds the face preview limit.")
            raw = archive.read(entry)
    if not 0 < len(raw) <= FACE_PREVIEW_BYTES:
        raise ValueError("The edited facial companion exceeds the face preview limit.")
    return raw


def _prepare_face_companions(context, saved, body, body_index, body_platform, directory):
    """Verify and stage separate facial inputs before running the graft."""
    from . import face_platforms, model_faces, model_viewer

    sources, containers = context["sources"], context["containers"]
    indices = context.get("outline_only_sources", [])
    if (not isinstance(indices, list) or len(indices) > model_faces.MAX_AUTO_FILES
            or any(type(index) is not int or not 0 <= index < len(sources) for index in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("The edited facial companions lost their original source identities.")
    bound = set(indices)
    wearer = sources[body_index]
    # A ZIP keeps its declared face in the archive. Explicitly selected loose
    # face files also belong to the result, even with auto-face turned off.
    selected = {index for index, source in enumerate(sources) if index not in bound
                and source["container"] != wearer["container"] and source["member"] is None}
    if not bound and not selected:
        return []
    recipe = saved.get("recipe", {})
    if recipe.get("tool") == "mesh-tools":
        recipe = recipe.get("bodyRecipe", {})
    previews = saved.get("preview_paths", [])
    if len(previews) != len(containers) or recipe.get("sources") != sources:
        raise ValueError("The edited facial companions lost their original source identities.")
    original_records = [{"name": row["name"], "sha256": row["sha256"]} for row in containers]
    if recipe.get("originals") != original_records:
        raise ValueError("The edited facial companions do not match their original files.")
    deadline = time.monotonic() + model_faces.FACE_SECONDS
    directory.mkdir()
    owner = None
    prepared = []
    for index in sorted(bound | selected):
        source = sources[index]
        name = str(source["name"])
        if index in selected and Path(previews[source["container"]]).stat().st_size > model_faces.MAX_PACK_BYTES:
            continue  # A large separately selected model or motion is not a face candidate.
        if not name or name in (".", "..") or len(name) > 256 or any(char in name for char in ("/", "\\", "\0")):
            raise ValueError("The facial companion has an invalid original filename.")
        raw = _face_export_raw(source, previews, containers)
        staged_path = directory / f"face-{index}.unity"
        staged_path.write_bytes(raw)
        environment = model_viewer._environment([str(staged_path)], deadline)
        scene = model_viewer._Scene(environment, deadline)
        if index in selected and not face_platforms.is_face(scene):
            staged_path.unlink()
            continue
        platform = _platform(name, environment=environment)
        matches_platform = model_platforms.compatible(body_platform, platform)
        if index in selected or not matches_platform:
            if owner is None:
                wearer_scene = model_viewer._Scene(model_viewer._environment([str(body)], deadline), deadline)
                owners = model_faces.source_owner(wearer_scene, str(body))
                owner = next(iter(owners)) if len(owners) == 1 else 0
            if not owner or not face_platforms.is_face(scene, owner):
                model_platforms.require_compatible(body_platform, platform,
                    wearer_name=wearer["name"], other_name=name, role="facial companion")
                raise ValueError(f"The facial companion '{name}' does not match the wearer's character.")
        copy_raw = raw
        if not matches_platform:
            copy_raw = face_platforms.copy_for_platform(raw, scene, body_platform, name)
            staged_path.write_bytes(copy_raw)
            platform = body_platform
        if len(prepared) >= model_faces.MAX_AUTO_FILES:
            raise ValueError("The costume has too many separate facial companions.")
        prepared.append({"index": index, "source": dict(source), "name": name,
            "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "platform": platform,
            "path": staged_path, "copy_sha256": hashlib.sha256(copy_raw).hexdigest()})
    return prepared


def _archive_face_inputs(context, saved, body_index, directory):
    """Read-only copies of the facial bundles packed in the wearer's own archive.

    The result archive keeps these members unchanged, so they are never
    republished here. A part graft onto a head mesh only reads their eye and
    mouth UVs, which sample the costume's head texture in game; the graft asks
    for them only then (see _head_face_inputs). Members above the face preview
    limit are not faces and are skipped.
    """
    from . import face_platforms, model_faces, model_viewer

    sources, containers = context["sources"], context["containers"]
    wearer = sources[body_index]
    if wearer["member"] is None:
        return []
    members = [index for index, source in enumerate(sources)
               if index != body_index and source["container"] == wearer["container"] and source["member"] is not None]
    if not members:
        return []
    previews = saved.get("preview_paths", [])
    if len(previews) != len(containers):
        raise ValueError("The edited facial companions lost their original source identities.")
    deadline = time.monotonic() + model_faces.FACE_SECONDS
    directory.mkdir()
    paths = []
    with zipfile.ZipFile(Path(previews[wearer["container"]])) as archive:
        sizes = {info.filename: info.file_size for info in archive.infolist()}
    for index in members:
        if not 0 < sizes.get(sources[index]["member"], 0) <= FACE_PREVIEW_BYTES:
            continue  # A large model or motion in the archive is not a face.
        path = directory / f"archive-face-{index}.unity"
        path.write_bytes(_face_export_raw(sources[index], previews, containers))
        scene = model_viewer._Scene(model_viewer._environment([str(path)], deadline), deadline)
        if not face_platforms.is_face(scene):
            path.unlink()  # A thumbnail or another model in the archive.
            continue
        paths.append(path)
    return paths


def _head_face_inputs(prepared, context, saved, body_index, directory):
    """The part graft's facial inputs, read only if the receiving mesh is a head mesh.

    ``prepared`` are the separately loaded faces, already staged for the
    result. Faces packed in the wearer's archive are staged on the first call,
    so a Body graft never extracts or parses them.
    """
    staged = [str(item["path"]) for item in prepared]
    archived = []

    def paths():
        if not archived:
            archived.append([str(path) for path in _archive_face_inputs(context, saved, body_index, directory)])
        return staged + archived[0]
    return paths


def _preserve_face_companions(context, saved, models, body, body_platform, *, prepared):
    """Publish source-bound face copies alongside the transplanted body."""
    if not prepared:
        return []
    import unicodedata
    def key(name):
        return unicodedata.normalize("NFC", name).casefold()
    used = {key(path.name) for path in models.iterdir()} | {key(COMPANION_HINT)}
    copied = []
    for record in prepared:
        model_platforms.require_compatible(body_platform, record["platform"],
            wearer_name=body.name, other_name=record["name"], role="facial companion")
        raw = _face_export_raw(record["source"], saved["preview_paths"], context["containers"])
        digest = hashlib.sha256(raw).hexdigest()
        if len(raw) != record["bytes"] or digest != record["sha256"]:
            raise ValueError(f"The verified facial companion '{record['name']}' changed during transplanting. Reopen it before retrying; no result was published.")
        raw = record["path"].read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != record["copy_sha256"]:
            raise ValueError("The prepared facial companion changed during transplanting.")
        name, index = record["name"], record["index"]
        original_name, ordinal = name, 0
        while key(name) in used:
            ordinal += 1
            name = f"face-{index + 1}-{ordinal}-" + original_name
        used.add(key(name))
        destination = models / name
        with destination.open("xb") as stream:
            stream.write(raw)
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError("The edited facial companion changed while publishing.")
        copied.append({"file": name, "sha256": digest})
    hint = models / COMPANION_HINT
    if hint.exists():
        raise ValueError("The costume uses a reserved facial companion metadata filename.")
    hint.write_text(json.dumps({"version": 1,
        "body": {"file": unicodedata.normalize("NFC", body.name),
                 "sha256": hashlib.sha256(body.read_bytes()).hexdigest()},
        "companions": copied}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return copied


def validate_request(params):
    from graft_uv_reuse import UV_PLACEMENTS

    required = {
            "token", "state", "donor", "variant", "operation", "partRoot", "cutLow", "cutHigh", "region"}
    if not isinstance(params, dict) or not required <= set(params) or set(params) - required - OPTIONAL_FIELDS:
        raise ValueError("Unsupported costume transplant request.")
    if "uvPlacement" in params and (not isinstance(params["uvPlacement"], str) or
                                     params["uvPlacement"] not in UV_PLACEMENTS):
        raise ValueError("Choose a supported UV placement strategy.")
    source_bound = bool(set(params) & PART_SELECTION_FIELDS)
    params = {"matchSkin": False, "skinOnly": True, "excludeAccessories": True, "reuseEmptyUV": True, "relocateEmptyUV": False, "upscaleTexturesForUVReuse": True, "uvPlacement": None,
              "selectionScope": "skin", "donorRenderer": "", "targetRenderer": "",
              "partSelectionMode": "bones", "partRoots": [], "includeDescendants": True,
              "triangleIndices": [], "donorSha256": "", "donorMesh": "", "donorSelectionFingerprint": "", **params}
    for key in ("matchSkin", "skinOnly", "excludeAccessories", "reuseEmptyUV", "relocateEmptyUV", "upscaleTexturesForUVReuse"):
        if not isinstance(params[key], bool): raise ValueError("Transplant options must be true or false.")
    if params["uvPlacement"] is None and params["relocateEmptyUV"] and not params["reuseEmptyUV"]:
        raise ValueError("Enable empty UV reuse before moving to another empty UV area.")
    if params["selectionScope"] not in ("skin", "mesh"):
        raise ValueError("Choose body skin or the selected whole mesh.")
    for key in ("donorRenderer", "targetRenderer", "donorMesh"):
        value = params[key]
        if not isinstance(value, str) or value and (len(value) > 21 or not value.lstrip("-").isdigit()):
            raise ValueError("Choose a valid donor or wearer mesh.")
    operation = params.get("operation")
    if operation not in OPERATIONS:
        raise ValueError("Choose a costume transplant operation.")
    if params.get("variant") not in ("primary", "unmasked"):
        raise ValueError("Choose a valid donor costume variant.")
    part = params.get("partRoot")
    if not isinstance(part, str) or len(part) > 256:
        raise ValueError("Choose the donor part root bone.")
    if params["partSelectionMode"] not in ("bones", "triangles"):
        raise ValueError("Choose bone or donor surface selection.")
    if type(params["includeDescendants"]) is not bool:
        raise ValueError("Choose whether to include child bones.")
    roots = params["partRoots"]
    if (not isinstance(roots, list) or len(roots) > MAX_PART_BONES or
            any(not isinstance(root, str) or not root or len(root) > 256 for root in roots) or len(set(roots)) != len(roots)):
        raise ValueError("Choose valid donor part bones.")
    triangles = params["triangleIndices"]
    if (not isinstance(triangles, list) or len(triangles) > MAX_PART_TRIANGLES or
            any(type(index) is not int or not 0 <= index < MAX_PART_TRIANGLES for index in triangles) or len(set(triangles)) != len(triangles)):
        raise ValueError("Choose valid original donor triangles.")
    for key in ("donorSha256", "donorSelectionFingerprint"):
        if not isinstance(params[key], str) or params[key] and not re.fullmatch(r"[a-f0-9]{64}", params[key]):
            raise ValueError("The donor selection has no valid source identity.")
    if operation == "part":
        if params["partSelectionMode"] == "bones" and not (roots or part):
            raise ValueError("Choose one or more donor part bones.")
        if params["partSelectionMode"] == "triangles" and not triangles:
            raise ValueError("Select donor faces on the model or texture first.")
        if source_bound and not all(params[key] for key in ("donorSha256", "donorRenderer", "donorMesh", "donorSelectionFingerprint")):
            raise ValueError("Load the donor before selecting parts or faces.")
    if params.get("region") not in ("lower", "lower_belly", "central"):
        raise ValueError("Choose a valid lower-body region.")
    for key in ("cutLow", "cutHigh"):
        value = params.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 10:
            raise ValueError("Cut heights must be finite numbers between -10 and 10.")
    if params["cutLow"] >= params["cutHigh"]:
        raise ValueError("The lower cut must be below the upper cut.")
    model_edits.require_body_editing(params["token"])
    from .viewer_mod_flow import normalize_mesh_state
    mesh_state = normalize_mesh_state(params.get("mesh_state"))
    state = model_edits.validate_state(params["token"], params["state"], allow_empty=True)
    context = model_edits.mod_source_context(params["token"])
    # Separate face/motion inputs have no body joints and are retained by export.
    candidates = {node["sourceIndex"] for node in context["nodes"]
                  if node["name"] in ("Hips", "HipsSize", "Spine", "BreastSize")}
    if len(candidates) != 1:
        raise ValueError("Open one wearer costume model before transplanting.")
    source_index = next(iter(candidates))
    if source_index >= len(context["sources"]):
        raise ValueError("The wearer model editing identity is invalid.")
    source = context["sources"][source_index]
    container = context["containers"][source["container"]]
    if zipfile.is_zipfile(io.BytesIO(container["raw"])):
        # Different platforms and Rina variants need independently matched
        # donors. Never emit a ZIP whose other installer models remain stale.
        with zipfile.ZipFile(io.BytesIO(container["raw"])) as archive:
            if not viewer_archive.has_one_transplant_body(archive, source["member"]):
                raise ValueError("For transplanting, open a single Unity costume bundle or a ZIP with one model. Paired platform and Rina ZIPs need separate donor models.")
    donor, raw = _read_donor(params["donor"])
    digest = hashlib.sha256(raw).hexdigest()
    if params["donorSha256"] and params["donorSha256"] != digest:
        raise ValueError("The donor changed after selection. Load it again.")
    selection = _resolve_snapshot_selection(raw, donor.name, params) if operation == "part" else {}
    return {**copy.deepcopy(params), **selection, "state": state, "mesh_state": mesh_state,
            "donor": str(donor), "donorSha256": digest, "donorName": donor.name,
            "donorRaw": raw, "sourceIndex": source_index, "context": context}


def run_transplant(job, request, *, output_root, cache_root, export_fn=None, repo_root=None,
                   physics_cache_root=None):
    """Save the present edits, graft on a copy, and publish completed outputs.

    ``export_fn`` may replace the pre-exporter. It receives ``mesh_state`` when
    mesh edits are present; its return shape matches model_edits.export.
    """
    # Keep the last concrete phase alongside the original exception. In
    # particular, do not wrap failures: callers still receive the same error
    # object, class and message from validation, Unity readers or the graft.
    diagnostic_context = request.get("context", {})
    diagnostic_sources = diagnostic_context.get("sources", [])
    source_index = request.get("sourceIndex")
    diagnostic_source = (diagnostic_sources[source_index]
                         if type(source_index) is int and 0 <= source_index < len(diagnostic_sources) else {})

    def stage(name, filename=None):
        filename = Path(str(filename if filename is not None else diagnostic_source.get("name", ""))).name
        operation = request.get("operation", "")
        emit = getattr(job, "emit", None)
        if callable(emit):
            emit({"type": "transplant-stage", "operation": operation, "stage": name,
                  "filename": filename, "donor": Path(str(request.get("donorName", ""))).name,
                  "source_index": source_index, "container_index": diagnostic_source.get("container"),
                  "member": diagnostic_source.get("member")})
        log = getattr(job, "log", None)
        if callable(log):
            log(f"[{operation} · {name} · {filename}]")

    stage("validate_wearer")
    model_edits.require_body_editing(request["token"])
    stage("prepare_output_folders")
    root = model_edits._safe_root(output_root)
    cache = model_edits._safe_root(cache_root)
    context = request["context"]
    operation = request["operation"]
    source = context["sources"][request["sourceIndex"]]
    if job.should_stop():
        return "Cancelled"
    job.progress(0, 3)
    job.log("Saving current model edits before transplanting…")
    mesh_state = request.get("mesh_state")
    export_options = {"log": job.log, "allow_empty": True}
    if mesh_state is not None:
        from .viewer_mod_flow import export_current
        exporter = export_fn or export_current
        export_options["mesh_state"] = mesh_state
        if export_fn is None:
            export_options.update(repo_root=repo_root if repo_root is not None else Path.cwd(),
                cache_root=physics_cache_root if physics_cache_root is not None else cache)
    else:
        exporter = export_fn or model_edits.export
    stage("save_current_edits")
    saved = exporter(request["token"], request["state"], str(root), **export_options)
    stage("locate_edited_wearer")
    saved_path = Path(saved["preview_paths"][source["container"]])
    stage("prepare_transplant_files", saved_path)
    pending = Path(tempfile.mkdtemp(prefix=".viewer-transplant-", dir=root))
    try:
        inputs = pending / "inputs"
        models = pending / "models"
        inputs.mkdir(); models.mkdir()
        donor = inputs / request["donorName"]
        donor.write_bytes(request["donorRaw"])
        choices = {str(donor): request["variant"]} if zipfile.is_zipfile(donor) and request["variant"] == "unmasked" else None
        stage("expand_donor", donor)
        with viewer_archive.expand_inputs([str(donor)], cache, choices) as expanded:
            donor_environments = {}
            stage("select_donor_model", donor)
            donor_model = _donor_model(expanded, environments=donor_environments)
            donor_member = expanded.archive_members.get(donor_model)
            wearer = inputs / "wearer.unity"
            stage("extract_wearer", saved_path)
            if source["member"] is None:
                shutil.copyfile(saved_path, wearer)
            else:
                with zipfile.ZipFile(saved_path) as archive:
                    wearer.write_bytes(archive.read(source["member"]))
            stage("check_platforms", saved_path)
            wearer_platform = _platform(wearer)
            donor_platform = _platform(donor_model, environment=donor_environments[donor_model])
            model_platforms.require_compatible(wearer_platform, donor_platform,
                wearer_name=source["name"], other_name=request["donorName"], role="donor")
            # Exact face/source checks belong before the potentially long graft.
            face_companions = _prepare_face_companions(context, saved, wearer, request["sourceIndex"],
                                                       wearer_platform, inputs / "facial-companions")
            # A wearer archive keeps its face inside; a head-mesh part graft
            # still has to read it to protect the eye and mouth texels. The
            # graft asks for it only when the receiving mesh is a head mesh.
            head_faces = _head_face_inputs(face_companions, context, saved, request["sourceIndex"],
                                           inputs / "archive-faces")
            if job.should_stop():
                return "Cancelled"
            job.progress(1, 3)
            from webtools.tools import costume
            physics_provenance = {}
            params = {"mode": "single", "donor": donor_model, "target": str(wearer),
                      "out_dir": str(models), "suffix": "_transplant", "preserve_physics": True,
                      "restore_collision": True, "worldspace": True, "fix_nodescaling": True,
                      "match_skin": request["matchSkin"], "skin_only": request["skinOnly"],
                      "skin_colour_guard": request["skinOnly"], "match_thigh": False,
                      "_physics_provenance": physics_provenance}
            stage("graft_model", saved_path)
            if operation == "costume":
                costume.run_costume_transplant(job, params)
            elif operation == "part":
                costume.run_costume_part_transplant(job, {**params,
                    "part_bones": request["partBones"] or None,
                    "triangle_indices": request["triangleIndices"] if request["partSelectionMode"] == "triangles" else None,
                    "donor_renderer": request["donorRenderer"],
                    "target_renderer": request["targetRenderer"] or None, "new_submesh": "atlas",
                    # Read-only, and only for a head-mesh target: it protects the
                    # face's eye/mouth texels.
                    "face_companions": head_faces,
                    "reuse_empty_uv": request["reuseEmptyUV"], "relocate_empty_uv": request["relocateEmptyUV"],
                    "upscale_textures_for_uv_reuse": request["upscaleTexturesForUVReuse"],
                    **({"uv_placement": request["uvPlacement"]} if request["uvPlacement"] is not None else {})})
            else:
                costume.run_lower_body_swap(job, {**params, "cut": "custom", "region": request["region"],
                    "cut_low": request["cutLow"], "cut_high": request["cutHigh"],
                    "exclude_accessories": request["excludeAccessories"], "selection_scope": request["selectionScope"],
                    "uv_placement": request["uvPlacement"],
                    "donor_renderer": request["donorRenderer"] or None, "target_renderer": request["targetRenderer"] or None})
        changed = models / "wearer_transplant.unity"
        stage("validate_output", changed)
        if not changed.is_file() or not changed.stat().st_size:
            raise ValueError("The costume operation did not create a model.")
        # Actual Unity deserialization verifies the resulting bundle before it
        # becomes a selectable viewer output.
        output_platform = _platform(changed)
        if output_platform != wearer_platform:
            raise ValueError(f"The transplant changed the Unity build target of '{source['name']}' from "
                f"{model_platforms.label(wearer_platform)} to {model_platforms.label(output_platform)}. "
                "No result was published; reopen the original costume before retrying.")
        from costume_transplant import validate as validate_model
        if not validate_model(str(changed), verbose=False):
            raise ValueError("The transplanted model has unresolved mesh or bone references. No result was published.")
        result = models / saved_path.name
        stage("package_output", result)
        if source["member"] is None:
            if result != changed:
                changed.rename(result)
        else:
            with zipfile.ZipFile(saved_path) as incoming, zipfile.ZipFile(result, "w") as outgoing:
                outgoing.comment = incoming.comment
                for entry in incoming.infolist():
                    outgoing.writestr(copy.copy(entry), changed.read_bytes() if entry.filename == source["member"] else incoming.read(entry))
            changed.unlink()
        stage("preserve_face_companions", result)
        companions = _preserve_face_companions(context, saved, models, result, output_platform, prepared=face_companions)
        shutil.rmtree(inputs)
        if job.should_stop():
            return "Cancelled"
        final = root / ("transplant-" + secrets.token_hex(8))
        stage("publish_output", result)
        pending.rename(final); pending = None
        output = str(final / "models" / result.name)
        if repo_root is not None:
            from webtools.core import viewer_physics_runtime
            try:
                stage("record_runtime_receipt", output)
                viewer_physics_runtime.record_transplant(output, wearer_context=context,
                    wearer_source=request["sourceIndex"], donor_path=request["donor"], donor_member=donor_member,
                    donor_sha256=request["donorSha256"], operation=operation,
                    component_origins=physics_provenance.get("components", []),
                    repo_root=repo_root, cache_root=physics_cache_root if physics_cache_root is not None else cache)
            except Exception:
                # No source-bound runtime receipt means this result has not
                # completed. Never leave a selectable half-published graft.
                shutil.rmtree(final, ignore_errors=True)
                raise
        stage("publish_output", output)
        job.add_output(output)
        job.progress(3, 3)
        job.emit({"type": "transplant", "path": output,
                  "variant": context.get("variants", {}).get(str(source["container"]), "primary"),
                  "archived": source["member"] is not None,
                  "operation": operation,
                  "preserved_face_companions": len(companions),
                  "body_recipe": saved.get("recipe_path")})
        return "Costume transplanted onto the displayed model."
    finally:
        if pending is not None:
            shutil.rmtree(pending, ignore_errors=True)
