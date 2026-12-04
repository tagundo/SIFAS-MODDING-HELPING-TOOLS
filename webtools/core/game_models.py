"""Open a selected game costume without changing its catalogs or source packs.

Catalog identities come from this server's GL/JP databases. Selected bundles
are decrypted with the same extractor as Server content, into a separate,
verified extraction cache. Requests never supply filesystem paths or URLs.
"""
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import secrets
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

MAX_MODEL_BYTES = 64 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_OPTIONS = 200
IMPORT_SECONDS = 90
_PACK = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_SUIT = re.compile(r"suit:([1-9][0-9]{0,11})\Z")
_IMPORT_SLOT = threading.BoundedSemaphore(1)


class ImportCancelled(Exception):
    pass


def _extractor():
    try:
        import llas_asset_extractor
        return llas_asset_extractor
    except ImportError as exc:
        raise ValueError("Game assets are unavailable. Start or prepare the server data first.") from exc


def _readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _installed_scene(root, suit_id):
    """The application owns this resolver; requests never provide its path."""
    root = Path(root).resolve()
    if (root / "costume_scene_installer.py").is_file() and str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from costume_scene_installer import installed_scene_source
    except ImportError:
        return None
    return installed_scene_source(suit_id, root=root)


def _regions(root):
    return [region for region in ("gl", "jp")
            if (Path(root) / "assets/db" / region / "masterdata.db").is_file()]


def _region(root, requested, language):
    regions = _regions(root)
    if requested and requested not in ("gl", "jp"):
        raise ValueError("Choose a valid game region.")
    if not regions:
        raise ValueError("Game assets are unavailable. Start or prepare the server data first.")
    if requested:
        if requested not in regions:
            raise ValueError("The selected game region is unavailable.")
        return requested, regions
    # The app language controls the initial picker, independently of the game
    # server's configured data locale. Explicit choices above always win.
    preferred = "jp" if language == "ja" else "gl"
    return preferred if preferred in regions else regions[0], regions


def _names(extractor):
    try:
        import character_names
        return character_names.CHARACTERS
    except ImportError:
        return extractor.CHARACTERS


def _dictionary(root, region, language):
    directory = Path(root) / "assets/db" / region
    for code in dict.fromkeys([language, "ja" if region == "jp" else "en", "ko", "en", "ja", "zh"]):
        path = directory / f"dictionary_{code}_k.db"
        if path.is_file():
            return _readonly(path)
    return None


def _views(db, suit_id, owner, canonical_candidates=()):
    result = [{"value": "primary", "label": "Default costume"}]
    if owner == 209:
        try:
            model = db.execute("SELECT model_asset_path FROM m_suit WHERE id=?", (suit_id,)).fetchone()
            original_id, _ = _attachment(db, suit_id, owner, model[0])
            row = db.execute("SELECT model_asset_path FROM m_suit_view WHERE suit_master_id IN (?,?) AND view_status=2 LIMIT 1", (suit_id, original_id)).fetchone()
            if row and row[0]:
                result.append({"value": "unmasked", "label": "Without mask"})
        except sqlite3.Error:
            pass
    elif suit_id in canonical_candidates:
        try:
            row = db.execute("SELECT model_asset_path FROM m_suit_view WHERE suit_master_id=? AND view_status=2", (suit_id,)).fetchone()
            if row and row[0]:
                result.append({"value": "unmasked", "label": "Without mask"})
        except sqlite3.Error:
            pass  # Selection still verifies and reports invalid provenance.
    return result


def catalog(root, *, language="en", region="", character="", search=""):
    """Bounded character/costume picker, using source-region dictionaries."""
    if not isinstance(search, str) or len(search) > 120 or not isinstance(character, str) or len(character) > 8:
        raise ValueError("The costume search is too long.")
    if character and (not character.isascii() or not character.isdigit()):
        raise ValueError("Choose a valid character.")
    region, regions = _region(root, region, language)
    extractor = _extractor()
    names = _names(extractor)
    source_root = Path(root).resolve()
    if (source_root / "costume_scene_clones.py").is_file() and str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))
    try:
        from costume_scene_clones import canonical_clone_candidates
    except ImportError:
        canonical_candidates = set()
    else:
        canonical_candidates = canonical_clone_candidates(root=source_root)
    with closing(_readonly(Path(root) / "assets/db" / region / "masterdata.db")) as db:
        members = [int(row[0]) for row in db.execute("SELECT DISTINCT member_m_id FROM m_suit WHERE model_asset_path IS NOT NULL AND model_asset_path<>'' ORDER BY member_m_id") if isinstance(row[0], int) and 0 < row[0] < 10000]
        try:
            oldest = db.execute("SELECT display_order FROM m_suit WHERE id=100011001").fetchone()
            median = db.execute("SELECT display_order FROM m_suit ORDER BY display_order LIMIT 1 OFFSET (SELECT COUNT(*)/2 FROM m_suit)").fetchone()
            order = "ASC" if oldest and median and oldest[0] > median[0] else "DESC"
        except sqlite3.Error:
            order = "DESC"
        rows = []
        if search.strip() or character:
            condition, values = ("", ()) if search.strip() else ("AND member_m_id=?", (int(character),))
            rows = db.execute("SELECT id,member_m_id,name FROM m_suit WHERE model_asset_path IS NOT NULL AND model_asset_path<>'' " + condition + f" ORDER BY (name LIKE '%_cloned') DESC,display_order {order},id DESC LIMIT 20000", values).fetchall()
        options = []
        dictionary = _dictionary(root, region, language)
        from . import model_labels
        code = language if language in model_labels.LANGUAGES else "en"
        lookups = model_labels._Names(root)
        # The game's own member names in the page language, after the
        # member's three-digit number: "004 소노다 우미".
        localized = {}
        def member_name(owner):
            if owner not in localized:
                found = model_labels.member_names(root, owner, region=region, names=lookups)
                localized[owner] = ((found[code], model_labels._aliases(owner, found)) if found
                                    else (names.get(owner, str(owner)), ()))
            return localized[owner]
        def titled(owner, text):
            member, aliases = member_name(owner)
            return model_labels.titled(owner, member, text, aliases) or member
        try:
            query = search.strip().casefold()
            for suit, owner, key in rows:
                name = model_labels._clean(model_labels.dictionary_text(extractor.real_costume_name(dictionary, key)), key)
                if name is None:
                    # An empty or missing row (an added costume whose Mod ZIP
                    # named only some languages) uses another language's
                    # name, never the raw dictionary key.
                    name = lookups.localized(region, "m_suit", suit, code) or model_labels._tr("Costume #{id}", code).replace("{id}", str(suit))
                if model_labels.DISPLAY_HINT.search(name):
                    # Installed from an older Mod ZIP with a code-like name:
                    # the game costume that code names, in the page language.
                    hint = model_labels.declared_hint(root, {language: name for language in model_labels.LANGUAGES}, owner,
                                                      names=lookups)
                    name = hint["text"][code] if hint and hint["text"][code] else name
                label = titled(owner, name)
                if query and all(query not in text.casefold() for text in (label, member_name(owner)[0], names.get(owner, ""))):
                    continue
                if not query:
                    # One member's list names only costumes, also an added
                    # costume installed with that member's number and name.
                    member, aliases = member_name(owner)
                    name = model_labels.untitled(owner, member, name, aliases) or name
                # A search spans members, so its results name the member too.
                options.append({"value": f"suit:{suit}", "label": label if query else name,
                                "variants": _views(db, suit, owner, canonical_candidates), "_owner": owner})
                if len(options) >= MAX_OPTIONS:
                    break
            characters = [{"value": str(owner), "label": titled(owner, "")} for owner in members]
        finally:
            lookups.close()
            if dictionary:
                dictionary.close()
        if query:
            # Results start with the member's number: list them by member
            # (001…212), each member's costumes in the game's own order.
            options.sort(key=lambda option: option["_owner"] if type(option["_owner"]) is int else 1 << 30)
        # Two costumes with the same name for one member (two copies of an
        # added Mod) are told apart by their costume number only.
        counts = {}
        for option in options:
            counts[(option["_owner"], option["label"])] = counts.get((option["_owner"], option["label"]), 0) + 1
        for option in options:
            if counts[(option["_owner"], option["label"])] > 1:
                option["label"] += " #" + option["value"].split(":", 1)[1]
            del option["_owner"]
    return {"region": region, "regions": [{"value": r, "label": "Global (GL)" if r == "gl" else "Japan (JP)"} for r in regions],
            "characters": characters, "costumes": options, "limit": MAX_OPTIONS}


def _attachment(db, suit_id, owner, model):
    """Resolve the game's exact colour attachment, never infer it from suit IDs."""
    original, key, seen = suit_id, None, set()
    for _ in range(8):
        if original in seen:
            raise ValueError("The costume colour mapping contains a loop.")
        seen.add(original)
        try:
            row = db.execute("SELECT original_suit_master_id,attach_key FROM m_suit_attach WHERE suit_master_id=?", (original,)).fetchone()
        except sqlite3.Error:
            row = None
        if row is None:
            return original, key
        source_id, next_key = row
        if not isinstance(source_id, int) or not isinstance(next_key, str) or not re.fullmatch(r"c[1-9][0-9]{0,2}", next_key):
            raise ValueError("The costume colour mapping is invalid.")
        source = db.execute("SELECT member_m_id,model_asset_path FROM m_suit WHERE id=?", (source_id,)).fetchone()
        if source is None or source != (owner, model) or key is not None and key != next_key:
            raise ValueError("The costume colour mapping does not match its original model.")
        original, key = source_id, next_key
    raise ValueError("The costume colour mapping is too deep.")


def _descriptor(db, model, suit_id):
    found = db.execute("SELECT pack_name,head,size,key1,key2 FROM member_model WHERE asset_path=? LIMIT 1", (model,)).fetchone()
    if not found:
        return None
    record = dict(zip(("pack_name", "head", "size", "key1", "key2"), found))
    if not isinstance(record["pack_name"], str) or not _PACK.fullmatch(record["pack_name"]) or any(not isinstance(record[key], int) for key in ("head", "size", "key1", "key2")) or record["head"] < 0 or not 0 < record["size"] <= MAX_MODEL_BYTES:
        raise ValueError("The selected game asset has invalid package metadata.")
    record.update(model=model, pack_size=None, metapack=None)
    try:
        mapping = db.execute("SELECT file_size,metapack_name,metapack_offset FROM m_asset_package_mapping WHERE package_key=? AND pack_name=? LIMIT 1", (f"suit:{suit_id}", record["pack_name"])).fetchone()
    except sqlite3.Error:
        mapping = None
    if mapping is None:
        try:
            mapping = db.execute("SELECT file_size,metapack_name,metapack_offset FROM m_asset_package_mapping WHERE pack_name=? LIMIT 1", (record["pack_name"],)).fetchone()
        except sqlite3.Error:
            try:
                size = db.execute("SELECT file_size FROM m_asset_package_mapping WHERE pack_name=? LIMIT 1", (record["pack_name"],)).fetchone()
                mapping = (size[0], None, 0) if size else None
            except sqlite3.Error:
                mapping = None
    if mapping:
        size, name, offset = mapping
        if not isinstance(size, int) or size < record["head"] + record["size"]:
            raise ValueError("The selected game asset has an invalid package size.")
        record["pack_size"] = size
        if name:
            if not isinstance(name, str) or not _PACK.fullmatch(name) or not isinstance(offset, int) or offset < 0:
                raise ValueError("The game metapack mapping is invalid.")
            record["metapack"] = {"name": name, "offset": offset, "size": size}
    return record


def validate_selection(root, params, language="en"):
    required = {"region", "suit", "variant", "download"}
    if not isinstance(params, dict) or not required <= set(params) or set(params) - required - {"purpose", "platform"}:
        raise ValueError("Unsupported game asset request.")
    purpose = params.get("purpose")
    explicit = "purpose" in params
    if (explicit and purpose not in ("transplant", "viewer")) or (not explicit and "platform" in params):
        raise ValueError("Choose a supported game asset purpose.")
    platform = params.get("platform", None if purpose == "viewer" else "android")
    if platform not in ("android", "ios"):
        raise ValueError("Choose Android or iOS game assets.")
    # Only an explicit selection changes the catalog. Legacy Viewer requests
    # keep their Android descriptor and cache identity across all host OSes.
    intent = {"purpose": purpose, "platform": platform, "selection_language": language} if explicit else {}
    if not isinstance(params["download"], bool) or not isinstance(params["region"], str) or not isinstance(params["suit"], str):
        raise ValueError("Choose a valid costume and download option.")
    match = _SUIT.fullmatch(params["suit"])
    if not match or params["variant"] not in ("primary", "unmasked"):
        raise ValueError("Choose a valid costume variant.")
    region, _ = _region(root, params["region"], language)
    suit_id = int(match.group(1))
    with closing(_readonly(Path(root) / "assets/db" / region / "masterdata.db")) as db:
        row = db.execute("SELECT member_m_id,name,model_asset_path FROM m_suit WHERE id=?", (suit_id,)).fetchone()
        if not row or not row[2] or not isinstance(row[0], int):
            raise ValueError("The selected costume is no longer available. Refresh the list.")
        owner, name, model = row
        scene = _installed_scene(root, suit_id)
        if scene is not None:
            if scene.get("target_member_id", 209) != owner:
                raise ValueError("The canonical costume owner does not match its installed archive.")
            return {"region": region, "suit_id": suit_id, "owner": owner, "variant": params["variant"],
                    "download": params["download"], "scene_source": scene, "model": model,
                    "attach_key": None, "recolours": [], **intent}
        if owner == 209:
            try:
                board = db.execute("SELECT model_asset_path FROM m_suit_view WHERE suit_master_id=? AND view_status=1", (suit_id,)).fetchone()
            except sqlite3.Error:
                board = None
            if board and board[0] != model:
                raise ValueError("This costume has separate Navi/MV models but no verified canonical archive. Open its original scene Mod ZIP to edit it.")
        original_id, attach_key = _attachment(db, suit_id, owner, model)
        base_model = model
        if params["variant"] == "unmasked":
            if owner != 209:
                raise ValueError("This costume has no unmasked model.")
            try:
                unmasked = db.execute("SELECT model_asset_path FROM m_suit_view WHERE suit_master_id IN (?,?) AND view_status=2 ORDER BY CASE WHEN suit_master_id=? THEN 0 ELSE 1 END LIMIT 1", (suit_id, original_id, suit_id)).fetchone()
            except sqlite3.Error:
                unmasked = None
            if not unmasked or not unmasked[0]:
                raise ValueError("This costume has no unmasked model.")
            model = unmasked[0]
    directory = Path(root) / "assets/db" / region
    prefix = "asset_i_" if platform == "ios" else "asset_a_"
    catalogs = sorted(directory.glob(prefix + "*.db"), key=lambda p: (p.name != f"{prefix}{language}.db", p.name != prefix + "en.db", p.name))
    for path in catalogs:
        with closing(_readonly(path)) as db:
            record = _descriptor(db, model, suit_id)
            if record is None:
                continue
            record.update(region=region, suit_id=suit_id, owner=owner, variant=params["variant"], download=params["download"], attach_key=attach_key, recolours=[])
            record.update(intent)
            if attach_key:
                from adminui.tools.assets_extract import _recolour_dep_paths
                # Unmasked bodies can share the primary body's colour bundle.
                dependencies = list(dict.fromkeys(_recolour_dep_paths(db, model) + (_recolour_dep_paths(db, base_model) if model != base_model else [])))
                if not dependencies or len(dependencies) > 4:
                    raise ValueError("The selected costume colour assets are unavailable.")
                record["recolours"] = [_descriptor(db, dependency, suit_id) for dependency in dependencies]
                if any(item is None for item in record["recolours"]) or sum(item["size"] for item in record["recolours"]) + record["size"] > 128 * 1024 * 1024:
                    raise ValueError("The selected costume colour exceeds the model import limit.")
            return record
    raise ValueError("This costume is missing from the " + ("iOS" if platform == "ios" else "Android") + " asset catalog.")


def _tool_selection_unchanged(root, record):
    params = {"region": record["region"], "suit": "suit:" + str(record["suit_id"]),
              "variant": record["variant"], "download": record["download"],
              "purpose": "transplant", "platform": record["platform"]}
    if validate_selection(root, params, record["selection_language"]) != record:
        raise ValueError("The costume catalog changed. Select the game costume again.")


def _native_bundle(raw, platform):
    """Verify the asset's serialized target, independent of the host."""
    from .model_viewer import _preflight_bundle
    import UnityPy
    raw = bytes(raw)
    _preflight_bundle(raw)
    env = UnityPy.load(raw)
    platforms = {int(asset.target_platform) for asset in env.assets}
    if platforms != {13 if platform == "android" else 9}:
        raise ValueError("The selected costume body does not match its requested native platform.")
    return env


def _tool_body(raw, platform):
    """Validate one native costume body, excluding texture/face/motion bundles."""
    if not bytes(raw).startswith(b"UnityFS\0"):
        raise ValueError("Transplanting requires an original UnityFS costume bundle.")
    env = _native_bundle(raw, platform)
    names = {obj.read_typetree().get("m_Name") for obj in env.objects if obj.type.name == "GameObject"}
    types = {obj.type.name for obj in env.objects}
    if (not {"Mesh", "SkinnedMeshRenderer"} <= types or "Move" not in names or
            not names.intersection({"Hips", "BreastSize", "HipsSize", "Spine", "Spine1", "Spine2", "LeftUpLeg", "RightUpLeg"})):
        raise ValueError("The selected asset is not a skinned costume body for transplanting.")
    return env


def _tool_name(record):
    # Preserve actual game naming used by transplant's character/body inference.
    model = record["model"]
    if record.get("scene_source") is not None:
        model = (record["scene_source"].get("canonical_model_paths", {}).get(record["region"], {})
                 .get(record["variant"]))
        if not isinstance(model, str) or not model:
            model = f"ch{record['owner']:04}_suit{record['suit_id']}_{record['variant']}"
    if not isinstance(model, str):
        raise ValueError("The costume model has an invalid source identity.")
    name = model.replace("\\", "/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", name) or name in (".", ".."):
        name = f"ch{record['owner']:04}_suit{record['suit_id']}_{record['variant']}"
    return name if name.lower().endswith(".unity") else name + ".unity"


def _scene_platform(job, scene, platform, deadline):
    from . import viewer_scene_format as fmt
    source = Path(scene["archive_path"])
    raw = fmt._raw(source)
    if hashlib.sha256(raw).hexdigest() != scene["sha256"]:
        raise ValueError("The canonical costume archive changed while loading.")
    _check(job, deadline)
    decoded = fmt.read_package(raw)
    family = decoded["manifest"]["canonical_goldens"].get(platform)
    if family is None:
        raise ValueError("The selected costume has no canonical body for that platform.")
    return decoded, family


def _tool_scene_import(job, *, repo_root, root, record, scene, deadline, reimport=False):
    decoded, family = _scene_platform(job, scene, record["platform"], deadline)
    role = "mv_board" if record["variant"] == "primary" else "mv_unmasked"
    body = decoded["files"][family[role]["member"]]
    if not 0 < len(body) <= MAX_MODEL_BYTES:
        raise ValueError("The canonical costume body exceeds the model import limit.")
    _tool_body(body, record["platform"])
    signature = [{"archive_sha256": scene["sha256"]}]
    identity = _selection_identity(record)
    cached, _ = (None, None) if reimport else _cached_model(root, identity, signature, record)
    if cached and Path(cached).name != _tool_name(record):
        cached = None
    if cached:
        _tool_body(Path(cached).read_bytes(), record["platform"])
        _tool_selection_unchanged(repo_root, record)
        _check(job, deadline)
        job.add_output(cached); job.progress(1, 1)
        return "Native costume body ready for transplanting."
    temporary = Path(tempfile.mkdtemp(prefix="scene-tool-", dir=root))
    part = None
    try:
        output = temporary / _tool_name(record)
        output.write_bytes(body)
        manifest = {"model": str(output.relative_to(root)), "sha256": _sha(output),
                    "source": signature, "selection_record": record}
        fd, name = tempfile.mkstemp(prefix=".selection-", suffix=".part", dir=root)
        part = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, allow_nan=False)
        destination = root / (".selection-" + identity + ".json")
        if destination.is_symlink():
            raise ValueError("The game body cache contains a linked receipt.")
        _tool_selection_unchanged(repo_root, record)
        _check(job, deadline)
        os.replace(part, destination); part = None
        job.add_output(output); job.progress(1, 1)
        temporary = None
        return "Native costume body ready for transplanting."
    finally:
        if temporary is not None:
            shutil.rmtree(temporary, ignore_errors=True)
        if part is not None:
            part.unlink(missing_ok=True)


def _check(job, deadline):
    if job.should_stop():
        raise ImportCancelled()
    if time.monotonic() >= deadline:
        from .transient_failures import note
        note()
        raise ValueError("Loading the game asset took too long. Try again.")


def _safe_directory(path):
    path = Path(path)
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("The game model cache must use its real folder path.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _sha(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _selection_identity(record):
    value = {key: item for key, item in record.items() if key != "download"}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:32]


def _source(root, record, extractor, job, deadline):
    game = [path for path, status in extractor.detect_game_candidates() if status == "found"]
    for directory in extractor.build_pack_roots(str(root), None, game):
        _check(job, deadline)
        real_root = Path(directory).resolve()
        candidates = [(record["pack_name"], 0, record.get("pack_size"), False)]
        meta = record.get("metapack")
        if meta:
            candidates.append((meta["name"], meta["offset"], None, True))
        for name, offset, exact_size, is_meta in candidates:
            find = getattr(extractor, "indexed_pack_file", None)
            if find is not None:
                candidate = find(str(real_root), name)
            else:
                # Standalone webtools can also meet an older extractor. Keep
                # its index fallback while still preferring fresh flat packs.
                flat = real_root / name
                candidate = flat if flat.is_file() else extractor.build_pack_index(str(real_root)).get(name)
            if not candidate:
                continue
            candidate = Path(candidate).resolve()
            if not candidate.is_relative_to(real_root) or not candidate.is_file():
                continue
            stat = candidate.stat()
            required = offset + (meta["size"] if is_meta else record["head"] + record["size"])
            if stat.st_size < required or exact_size is not None and stat.st_size != exact_size:
                continue
            return candidate, {"path": str(candidate), "size": stat.st_size,
                               "mtime_ns": stat.st_mtime_ns, "pack_offset": offset}
    return None, None


def _cache_hit(root, identity, signature, record=None):
    manifest = root / (".selection-" + identity + ".json")
    try:
        if manifest.is_symlink() or manifest.stat().st_size > 8192:
            return None
        value = json.loads(manifest.read_text())
        if record is not None:
            stored = value.get("selection_record")
            if (not isinstance(stored, dict) or
                    {key: item for key, item in stored.items() if key != "download"} !=
                    {key: item for key, item in record.items() if key != "download"}):
                return None
        relative = value["model"]
        if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
            return None
        model = root / relative
        if model.is_symlink() or not model.resolve().is_relative_to(root) or not model.is_file() or not 0 < model.stat().st_size <= MAX_MODEL_BYTES:
            return None
        if signature is not None and value.get("source") != signature:
            return None
        if _sha(model) != value.get("sha256"):
            return None
        return model
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _cached_model(root, identity, signature, record):
    from .viewer_cache import legacy_cache_roots
    for candidate_root in (root, *legacy_cache_roots(root, "models")):
        cached = _cache_hit(candidate_root, identity, signature, record=record)
        if cached:
            return cached, candidate_root
    return None, None


def _metapack_download(url, offset, size, deadline, *, cancelled=None):
    """Fetch only the selected pack's bounded HTTP byte range when possible."""
    from urllib.request import Request, urlopen
    from webtools.core.model_faces import FaceUnavailable, _DOWNLOAD_SLOT
    # Share the existing global socket slot: timed-out DNS can never grow an
    # unbounded queue of late workers or publish files after cancellation.
    if not _DOWNLOAD_SLOT.acquire(blocking=False):
        raise ValueError("Another asset download is still finishing. Try again shortly.")
    result, done, stopped = {}, threading.Event(), threading.Event()
    def worker():
        try:
            request = Request(url, headers={"User-Agent": "Elichika model viewer", "Range": f"bytes={offset}-{offset + size - 1}", "Accept-Encoding": "identity"})
            with urlopen(request, timeout=min(8, max(1, deadline - time.monotonic()))) as response:
                final = urlsplit(response.geturl())
                if final.scheme != "https" or not final.netloc or final.username or final.password:
                    raise ValueError("The game asset server redirected to an invalid address.")
                partial = response.status == 206
                if partial:
                    header = response.headers.get("Content-Range", "")
                    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", header)
                    if not match or int(match[1]) != offset or int(match[2]) != offset + size - 1 or int(match[3]) < offset + size:
                        raise ValueError("The game asset server returned an invalid package range.")
                bound = size if partial else MAX_DOWNLOAD_BYTES
                length = response.headers.get("Content-Length")
                if length is not None and (int(length) > bound or partial and int(length) != size):
                    raise ValueError("The game metapack exceeds the model download limit.")
                chunks, total = [], 0
                while True:
                    if stopped.is_set():
                        return
                    if time.monotonic() >= deadline:
                        from .transient_failures import note
                        note()
                        raise ValueError("Loading the game asset took too long. Try again.")
                    block = response.read(min(65536, bound - total + 1))
                    if not block:
                        break
                    total += len(block)
                    if total > bound:
                        raise ValueError("The game metapack exceeds the model download limit.")
                    chunks.append(block)
                packed = b"".join(chunks)
                value = packed if partial else packed[offset:offset + size]
                if len(value) != size:
                    raise ValueError("The game metapack section is incomplete.")
                result["value"] = value
        except Exception as exc:
            result["error"] = exc
        finally:
            _DOWNLOAD_SLOT.release(); done.set()
    threading.Thread(target=worker, name="game-metapack-download", daemon=True).start()
    while True:
        remaining = max(0, deadline - time.monotonic())
        finished = done.wait(remaining if cancelled is None else min(remaining, .1))
        if cancelled is not None and cancelled():
            stopped.set()
            raise InterruptedError("Original asset preparation was cancelled.")
        if finished:
            break
        if time.monotonic() >= deadline:
            stopped.set()
            raise ValueError("Loading the game asset took too long. Try again.")
    if "error" in result:
        raise result["error"]
    return result["value"]


def _remote_pack(record, extractor, job, deadline, *, cancelled=None):
    from urllib.error import HTTPError
    from webtools.core.model_faces import _download_with_deadline
    base = extractor.DEFAULT_CDN_BASE
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The original game asset server must use HTTPS.")
    expected = record.get("pack_size")
    if expected is not None and expected > MAX_DOWNLOAD_BYTES:
        raise ValueError("The game pack exceeds the model download limit.")
    options = {"cancelled": cancelled} if cancelled is not None else {}
    try:
        return _download_with_deadline(base.rstrip("/") + "/" + record["pack_name"], expected, deadline, MAX_DOWNLOAD_BYTES, **options)
    except HTTPError as exc:
        if exc.code != 404 or not record.get("metapack"):
            raise
    _check(job, deadline)
    mapping = record["metapack"]
    job.log("Reading the selected pack from its metapack…")
    return _metapack_download(base.rstrip("/") + "/" + mapping["name"], mapping["offset"], mapping["size"], deadline, **options)


def _plain_section(job, record, source, signature, extractor, deadline):
    if source:
        job.log("Reading the downloaded game pack…")
        with open(source, "rb") as handle:
            handle.seek(signature["pack_offset"] + record["head"])
            section = handle.read(record["size"])
        stat = source.stat()
        if {"path": str(source), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                "pack_offset": signature["pack_offset"]} != signature:
            raise ValueError("The game pack changed while reading. Try again.")
    else:
        job.log("Downloading the missing game pack…")
        packed = _remote_pack(record, extractor, job, deadline)
        section = packed[record["head"]:record["head"] + record["size"]]
    _check(job, deadline)
    if len(section) != record["size"]:
        raise ValueError("The game model section is incomplete.")
    data = bytearray(section)
    extractor.decrypt_section(data, extractor.FIXED_KEY0, record["key1"], record["key2"])
    from webtools.core.model_viewer import _preflight_bundle
    _preflight_bundle(data)
    return data


def run_import(job, *, repo_root, output_root, record, reimport=False, source_lookup=None):
    """One exact selected costume, with colour and unmasked variants preserved."""
    if not isinstance(reimport, bool):
        raise ValueError("Reimport must be on or off.")
    if not _IMPORT_SLOT.acquire(blocking=False):
        raise ValueError("Another game model is being prepared. Try again shortly.")
    temporary, temporary_manifest = None, None
    try:
        deadline = time.monotonic() + IMPORT_SECONDS
        root = _safe_directory(Path(output_root))
        _check(job, deadline)
        tool = record.get("purpose") == "transplant"
        viewer_platform = record["platform"] if record.get("purpose") == "viewer" else None
        if tool:
            _tool_selection_unchanged(repo_root, record)
        if record.get("scene_source") is not None:
            scene = _installed_scene(repo_root, record["suit_id"])
            if scene is None or scene != record["scene_source"]:
                raise ValueError("The installed scene costume changed. Refresh the game asset list.")
            if tool:
                return _tool_scene_import(job, repo_root=repo_root, root=root, record=record, scene=scene, deadline=deadline,
                                          **({"reimport": True} if reimport else {}))
            if viewer_platform:
                _scene_platform(job, scene, viewer_platform, deadline)
                _check(job, deadline)
            source = Path(scene["archive_path"])
            destination = root / ("scene-" + scene["sha256"] + "-" + record["variant"] + ".zip")
            if not reimport and not destination.exists():
                from .viewer_cache import legacy_cache_roots
                for legacy in legacy_cache_roots(root, "models"):
                    old = legacy / destination.name
                    if (old.is_file() and not old.is_symlink() and old.stat().st_size == source.stat().st_size
                            and _sha(old) == scene["sha256"]):
                        _check(job, deadline)
                        job.add_output(str(old)); job.progress(1, 1)
                        return "Verified canonical scene costume cache ready for re-editing."
            if reimport:
                destination = root / (destination.stem + "-" + secrets.token_hex(4) + ".zip")
            if destination.is_symlink():
                raise ValueError("The canonical scene cache cannot be a symbolic link.")
            if destination.exists():
                if _sha(destination) != scene["sha256"]:
                    raise ValueError("The cached canonical scene package changed.")
            else:
                with source.open("rb") as incoming, destination.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
            if _sha(destination) != scene["sha256"]:
                destination.unlink(missing_ok=True)
                raise ValueError("The canonical scene package changed while copying.")
            _check(job, deadline)
            job.add_output(str(destination))
            job.progress(1, 1)
            return "Canonical Rina scene costume prepared for re-editing."
        extractor = _extractor()
        source_lookup = source_lookup or _source
        resources = [record] + record["recolours"]
        found = [source_lookup(repo_root, item, extractor, job, deadline) for item in resources]
        signatures = [signature for _, signature in found]
        identity = _selection_identity(record)
        cached, cached_root = (None, None) if reimport else _cached_model(root, identity, signatures, record)
        if tool and cached and Path(cached).name != _tool_name(record):
            cached = None
        if cached:
            _check(job, deadline)
            if tool:
                _tool_body(Path(cached).read_bytes(), record["platform"])
                _tool_selection_unchanged(repo_root, record)
                current = [source_lookup(repo_root, item, extractor, job, deadline)[1] for item in resources]
                if current != signatures:
                    raise ValueError("A game source pack changed while preparing the costume body.")
                _check(job, deadline)
                job.add_output(cached)
                return "Native costume body ready for transplanting."
            if viewer_platform:
                _native_bundle(cached.read_bytes(), viewer_platform)
                _check(job, deadline)
            from webtools.core.viewer_mod_sources import register_game_import
            # Upgrade an existing cache receipt without changing the model.
            receipt_path = cached_root / (".selection-" + identity + ".json")
            receipt = json.loads(receipt_path.read_text())
            register_game_import(cached, record, expected_sha256=receipt["sha256"])
            if cached_root != root:
                job.log("Using the verified legacy game model cache without moving or changing it.")
                job.add_output(cached)
                return "Game model ready."
            receipt["selection_record"] = record
            fd, receipt_name = tempfile.mkstemp(prefix=".selection-", suffix=".part", dir=root)
            temporary_manifest = Path(receipt_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(receipt, handle, allow_nan=False)
            _check(job, deadline)
            os.replace(temporary_manifest, receipt_path)
            temporary_manifest = None
            job.log("Using the previously extracted game model.")
            job.add_output(cached)
            return "Game model ready."
        if not record["download"] and any(source is None for source, _ in found):
            raise ValueError("The game pack is missing. Enable Download missing assets or download the game data first.")
        total = len(resources) + 2
        job.progress(0, total)
        temporary = Path(tempfile.mkdtemp(prefix=f"{record['region']}-{record['suit_id']}-", dir=root))
        source, signature = found[0]
        data = _plain_section(job, record, source, signature, extractor, deadline)
        if tool:
            _tool_body(data, record["platform"])
        elif viewer_platform and record["attach_key"]:
            _native_bundle(data, viewer_platform)
        name = _tool_name(record) if tool else f"ch{record['owner']:04}_suit{record['suit_id']}_{record['variant']}.unity"
        output = temporary / name
        if record["attach_key"]:
            from adminui.tools.assets_extract import _composite_recolour
            base = temporary / ".base.unity"
            base.write_bytes(data)
            variants = []
            for index, dependency in enumerate(record["recolours"], 1):
                _check(job, deadline)
                job.progress(index, total)
                source, signature = found[index]
                variant_data = _plain_section(job, dependency, source, signature, extractor, deadline)
                if tool or viewer_platform:
                    _native_bundle(variant_data, record["platform"])
                variant_file = temporary / f".colour-{index}.unity"
                variant_file.write_bytes(variant_data)
                variants.append(variant_file)
            def log(line):
                _check(job, deadline)
                job.log(line)
            if _composite_recolour(base, variants, output, attach_key=record["attach_key"], log=log) <= 0:
                raise ValueError("The selected costume colour could not be applied. The base colour was not substituted.")
            for path in temporary.iterdir():
                if path != output:
                    path.unlink()
        else:
            with open(output, "xb") as handle:
                handle.write(data)
        _check(job, deadline)
        if tool:
            _tool_body(output.read_bytes(), record["platform"])
            _tool_selection_unchanged(repo_root, record)
            current = [source_lookup(repo_root, item, extractor, job, deadline)[1] for item in resources]
            if current != signatures:
                raise ValueError("A game source pack changed while preparing the costume body.")
        elif viewer_platform:
            _native_bundle(output.read_bytes(), viewer_platform)
        else:
            from webtools.core.model_viewer import _preflight_bundle
            _preflight_bundle(output.read_bytes())
        manifest = {"model": str(output.relative_to(root)), "sha256": _sha(output),
                    "source": signatures, "selection_record": record}
        descriptor, temporary_name = tempfile.mkstemp(prefix=".selection-", suffix=".part", dir=root)
        temporary_manifest = Path(temporary_name)
        destination_manifest = root / (".selection-" + identity + ".json")
        if destination_manifest.is_symlink():
            os.close(descriptor)
            raise ValueError("The game model cache contains a linked file.")
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle)
        _check(job, deadline)
        os.replace(temporary_manifest, destination_manifest)
        temporary_manifest = None
        if not tool:
            from webtools.core.viewer_mod_sources import register_game_import
            register_game_import(output, record, expected_sha256=manifest["sha256"])
        job.progress(total, total)
        job.add_output(output)
        temporary = None
        job.log("Game model ready.")
        return "Game model ready."
    except ImportCancelled:
        job.log("Cancelled")
        return "Cancelled"
    finally:
        if temporary is not None:
            shutil.rmtree(temporary, ignore_errors=True)
        if temporary_manifest is not None:
            temporary_manifest.unlink(missing_ok=True)
        _IMPORT_SLOT.release()
