"""Prepare the raw logical packs the original Android MV player opens."""

from collections import deque
from contextlib import closing
import io
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from threading import Lock
import time

from . import game_models as game
from . import mv_studio_game as studio
from . import mv_studio_suits as suits


_PREPARE = Lock()
_PREPARE_SECONDS = 180
_LOADING_BACKGROUND = 45  # Stock GL MV loading-screen UI texture.
_MV_SHADER_VARIANT_TYPE = 2  # Original Live3DDM's shared 3D MV shader collection.
_CUTIN_TABLES = ("skill_timeline", "skill_effect", "skill_wipe")
_CUTIN_DEPENDENCIES = ("skill_effect", "skill_wipe")


class _Job:
    def __init__(self, cancelled):
        self.deadline = time.monotonic() + _PREPARE_SECONDS
        self.cancelled = cancelled

    def should_stop(self):
        return self.cancelled is not None and self.cancelled()

    def check(self):
        if self.should_stop():
            raise InterruptedError("Original asset preparation was cancelled.")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Preparing original Android MV assets took too long.")

    def log(self, _):
        pass


def _descriptors(value):
    if isinstance(value, dict):
        if value.get("available") and "pack_name" in value:
            yield value
        for child in value.values():
            yield from _descriptors(child)
    elif isinstance(value, list):
        for child in value:
            yield from _descriptors(child)


def _section(catalog, table, asset):
    # Table names come exclusively from the stock clients' asset tables.
    row = catalog.execute(f"SELECT pack_name,head,size,key1,key2 FROM {table} WHERE asset_path=?",
                          (asset,)).fetchone()
    if row is None:
        return None
    name, head, size, key1, key2 = row
    return {"table": table, "pack_name": name, "head": head, "size": size, "key1": key1, "key2": key2, "format": "unity"}


def _loading_sections(master, catalog, live_id):
    jacket = master.execute("SELECT jacket_asset_path FROM m_live WHERE live_id=?", (live_id,)).fetchone()
    backdrop = master.execute("SELECT asset_path FROM m_ui_texture WHERE id=?", (_LOADING_BACKGROUND,)).fetchone()
    for asset in (jacket and jacket[0], backdrop and backdrop[0]):
        section = _section(catalog, "texture", asset) if asset else None
        if section is None:
            raise ValueError("The original MV loading screen assets are missing from the installed catalog.")
        yield section


def _variant_shader_sections(master, catalog):
    if not studio._columns(master, "m_shader_variant"):
        return []
    row = master.execute("SELECT asset_path FROM m_shader_variant WHERE type=?", (_MV_SHADER_VARIANT_TYPE,)).fetchone()
    missing = []
    shader = studio._required(catalog, ("shader",), row[0] if row else None, "shader", missing)
    dependencies = studio._dependencies(catalog, [shader], missing)
    if shader is None or missing:
        raise ValueError("The original MV shared shader collection or a shader it uses is missing from the installed catalog.")
    return [shader, *dependencies]


def _cutin_sections(master, catalog):
    pending = deque((table, name) for row in master.execute(
        "SELECT timeline_asset_path,effect_asset_path,wipe_asset_path FROM m_live_cutin LIMIT ?", (studio.MAX_ASSETS + 1,))
        for table, name in zip(_CUTIN_TABLES, row) if name)
    visited = set()
    while pending:
        table, name = pending.popleft()
        if (table, name) in visited:
            continue
        visited.add((table, name))
        if len(visited) > studio.MAX_ASSETS:
            raise ValueError("The original MV has too many common cut-in assets.")
        item = _section(catalog, table, name)
        if item is None:
            raise ValueError("The original MV common cut-in assets are missing from the installed catalog.")
        yield item
        if table in _CUTIN_DEPENDENCIES:
            for child, in catalog.execute(f"SELECT dependency FROM {table}_dependency WHERE asset_path=? LIMIT ?",
                                          (name, studio.MAX_ASSETS + 1)):
                for child_table in (table, *_CUTIN_TABLES, *studio.ASSET_TABLES):
                    if _section(catalog, child_table, child) is not None:
                        pending.append((child_table, child))
                        break
                else:
                    raise ValueError("A linked original MV cut-in asset is missing from the installed catalog.")


def _lineup_selection(lineup, deck_type):
    deck = {"deckType": deck_type}
    if lineup is None:
        return deck, None, {}
    if type(lineup) is not list or not 0 < len(lineup) <= suits.SLOTS:
        raise ValueError("Choose a valid original MV lineup.")
    requested = {}
    costumes = {}
    by_member = {}
    members = [None] * suits.SLOTS
    selected_suits = [None] * suits.SLOTS
    previous = 0
    for row in lineup:
        if (type(row) is not dict or set(row) != {"position", "memberId", "suitId", "viewStatus"} or
                any(type(value) is not int for value in row.values())):
            raise ValueError("Choose valid original MV lineup members and costumes.")
        position, member, suit, view = (row[key] for key in ("position", "memberId", "suitId", "viewStatus"))
        if (not previous < position <= suits.SLOTS or not 0 < member < 1 << 31 or
                not 0 < suit < 1 << 31 or view not in (1, 2)):
            raise ValueError("Choose valid original MV lineup members and costumes in position order.")
        first_suit, first_view = by_member.setdefault(member, (suit, view))
        if first_view != view or deck_type == suits.DECK_ORIGINAL and first_suit != suit:
            raise ValueError("The original MV lineup has conflicting costumes or faces for one member.")
        requested[position] = (member, suit, view)
        costumes[position] = {"suit": suit, "viewStatus": view}
        members[position - 1], selected_suits[position - 1] = member, suit
        previous = position
    if deck_type == suits.DECK_CUSTOM:
        deck["custom"] = {"members": members, "suits": selected_suits}
    return deck, costumes, requested


def _lineup_sections(master, catalog, performers, live_id):
    missing = []
    roots = [performer["model"] for performer in performers]
    for performer in performers:
        if master.execute("SELECT 1 FROM m_member WHERE id=?", (performer["memberId"],)).fetchone() is None:
            raise ValueError("The selected original MV lineup has an unavailable playable member.")
        asset = performer["model"]["asset"]
        if asset.startswith("elichika_mv_suit_") and not asset.startswith(f"elichika_mv_suit_{live_id}_"):
            raise ValueError("The selected original MV costume belongs to another song.")
        faces = master.execute("SELECT DISTINCT animation_asset_path FROM m_member_override_facial_animation "
                               "WHERE member_id=? AND view_status=? AND animation_type IN (1,2)",
                               (performer["memberId"], performer["viewStatus"]))
        roots.extend(studio._required(catalog, ("member_facial_animation",), asset, "face", missing)
                     for asset, in faces if asset)
    dependencies = studio._dependencies(catalog, roots, missing)
    if missing:
        raise ValueError("The selected original MV costume has missing model or facial dependencies.")
    return roots + dependencies


def _catalogue_packs(repo_root, live_id, asset_id, stage_id, master_path, catalog_path, *,
                     deck_type=suits.DEFAULT_DECK, lineup=None):
    deck, costumes, requested = _lineup_selection(lineup, deck_type)
    chosen = studio.resolve(repo_root, region="gl", platform="android", language="en",
                            live_id=live_id, asset_id=asset_id, picker_stage_id=stage_id,
                            deck=deck, costumes=costumes, catalog_path=master_path.parent)
    if (chosen["assetCatalog"] != catalog_path.name or not chosen["timeline"]["available"] or
            not chosen["stage"]["model"]["available"] or not chosen["audio"]["acb"]):
        raise ValueError("The selected original GL Android MV assets are unavailable.")
    for performer in chosen["performers"]:
        member = performer["memberId"]
        model = performer["model"]
        if type(member) is int and member > 0 and not (model and model["available"]):
            raise ValueError(f"The original MV model for member {member} is unavailable in the selected GL Android catalog.")
    keys = [f"live:{asset_id}", f"live:{chosen['stage']['id']}", f"music:{live_id}"]
    keys.extend(f"suit:{performer['costumeId']}" for performer in chosen["performers"] if performer["costumeId"])

    selected = [row for row in chosen["performers"] if requested and not row.get("nonPlayable")]
    if {row["position"]: (row["memberId"], row["costumeId"], row["viewStatus"]) for row in selected} != requested:
        raise ValueError("The selected original MV lineup no longer matches the installed catalog.")

    with closing(game._readonly(master_path)) as master, closing(game._readonly(catalog_path)) as catalog:
        sections = [*_descriptors(chosen), *_loading_sections(master, catalog, live_id),
                    *_variant_shader_sections(master, catalog), *_cutin_sections(master, catalog)]
        if selected:
            sections.extend(_lineup_sections(master, catalog, selected, live_id))
        names = {section["pack_name"] for section in sections}
        for key in dict.fromkeys(keys):
            rows = catalog.execute("SELECT pack_name FROM m_asset_package_mapping WHERE package_key=? LIMIT ?",
                                   (key, studio.MAX_ASSETS + 1)).fetchall()
            names.update(name for name, in rows)
        if not names or len(names) > studio.MAX_ASSETS:
            raise ValueError("The original MV has an invalid number of asset packs.")

        mapping = studio._pack_rows(catalog, tuple(sorted(names)))
        if mapping.keys() != names:
            raise ValueError("The original MV asset pack is missing from the installed catalog.")
        packs = {name: {"pack_name": name, "head": 0, "size": row[0], "probes": set(), **studio._mapping_info(row, 0)}
                 for name, row in mapping.items()}
        for section in sections:
            pack = packs[section["pack_name"]]
            head, length = section["head"], section["size"]
            if (type(head) is not int or type(length) is not int or head < 0 or
                    not 0 < length <= pack["size"] - head or section.get("pack_size") not in (None, pack["size"])):
                raise ValueError("The original MV asset section differs from its pack catalog.")
            kind = section["format"]
            if kind == "unity":
                magic = (b"UnityFS\0",)
                if section["table"] in ("texture", "background"):
                    magic += (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")
                pack["probes"].add((head, magic, section["key1"], section["key2"]))
            elif kind == "acb" or kind == "awb":
                pack["probes"].add((head, (b"@UTF" if kind == "acb" else b"AFS2",), None, None))
        return packs


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _catalog_stamp(paths):
    stamp = []
    for path in paths:
        stamp.append(_identity(path.stat()))
        for suffix in ("-wal", "-journal"):
            sidecar = path.with_name(path.name + suffix)
            try:
                stamp.append(_identity(sidecar.stat()))
            except FileNotFoundError:
                stamp.append(None)
    return stamp


def _regular(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")


def _verify_sections(source, offset, pack, extractor):
    for start, signatures, key1, key2 in pack["probes"]:
        source.seek(offset + start)
        raw = bytearray(source.read(max(map(len, signatures))))
        if key1 is not None:
            extractor.decrypt_section(raw, extractor.FIXED_KEY0, key1, key2)
        if not raw.startswith(signatures):
            raise ValueError("An original MV pack did not match its catalogued asset header.")


def _cache_hit(path, pack, extractor):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("The original MV cache contains a linked or invalid pack path.")
    if info.st_size != pack["size"]:
        return False
    with _regular(path) as raw:
        if _identity(os.fstat(raw.fileno())) != _identity(info):
            return False
        try:
            _verify_sections(raw, 0, pack, extractor)
        except ValueError:
            return False
        return _identity(os.fstat(raw.fileno())) == _identity(info)


def _write_pack(staged, repo_root, pack, extractor, job):
    job.check()
    path, signature = game._source(repo_root, pack, extractor, job, job.deadline)
    if path is not None:
        with _regular(path) as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != signature["size"] or before.st_mtime_ns != signature["mtime_ns"]:
                raise ValueError("An original MV pack changed during preparation. Try again.")
            offset = signature["pack_offset"]
            try:
                _verify_sections(source, offset, pack, extractor)
            except ValueError:
                pass  # Leave damaged shared copies in place and fetch verified raw bytes.
            else:
                source.seek(offset)
                remaining = pack["size"]
                with staged.open("xb") as output:
                    while remaining:
                        job.check()
                        chunk = source.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ValueError("An original MV pack is incomplete.")
                        output.write(chunk)
                        remaining -= len(chunk)
                if _identity(os.fstat(source.fileno())) != _identity(before):
                    raise ValueError("An original MV pack changed during preparation. Try again.")
                return
    raw = game._remote_pack(pack, extractor, job, job.deadline, cancelled=job.should_stop)
    job.check()
    if len(raw) != pack["size"]:
        raise ValueError("An original MV pack has an unexpected downloaded size.")
    _verify_sections(io.BytesIO(raw), 0, pack, extractor)
    staged.write_bytes(raw)


def prepare_native_mv_packs(repo_root, *, live_id, asset_id, stage_id, destination, cancelled=None,
                            deck_type=suits.DEFAULT_DECK, catalog_path=None, lineup=None):
    """Install a GL Android English selection into the app-owned Unity pack root."""
    if (any(type(value) is not int or not 0 < value < 1 << 31 for value in (live_id, asset_id)) or
            type(stage_id) is not int or not 0 <= stage_id < 1 << 31 or type(deck_type) is not int or
            deck_type not in (suits.DECK_ORIGINAL, suits.DECK_CUSTOM)):
        raise ValueError("Choose a valid original MV selection and costume deck.")
    root = Path(repo_root).resolve(strict=True)
    target = Path(destination)
    if target.resolve(strict=True) != target or not target.is_dir() or target == root:
        raise ValueError("The original MV cache must use the real app-owned directory.")

    job = _Job(cancelled)
    job.check()
    while not _PREPARE.acquire(timeout=.1):
        job.check()
    try:
        job.check()
        catalog = root / "assets/db/gl" if catalog_path is None else studio._gl_android_catalog_path(catalog_path)
        paths = tuple(catalog / name for name in ("masterdata.db", "asset_a_en.db"))
        before = _catalog_stamp(paths)
        options = {"deck_type": deck_type}
        if lineup is not None:
            options["lineup"] = lineup
        packs = _catalogue_packs(root, live_id, asset_id, stage_id, *paths, **options)
        extractor = game._extractor()
        installed = cache_hits = 0
        with TemporaryDirectory(dir=target, prefix=".native-mv-") as temporary:
            waiting = []
            for name, pack in packs.items():
                job.check()
                bucket = target / f"pkg{name[0]}"
                if bucket.resolve() != bucket or bucket.exists() and not bucket.is_dir():
                    raise ValueError("The original MV pack directory is linked or invalid.")
                destination = bucket / name
                if _cache_hit(destination, pack, extractor):
                    cache_hits += 1
                    continue
                staged = Path(temporary) / name
                _write_pack(staged, root, pack, extractor, job)
                waiting.append((staged, destination, pack))
            if _catalog_stamp(paths) != before:
                raise ValueError("The installed MV catalogs changed during preparation. Try again.")
            for staged, destination, pack in waiting:
                job.check()
                destination.parent.mkdir(exist_ok=True)
                if destination.parent.resolve(strict=True) != destination.parent:
                    raise ValueError("The original MV pack directory is linked or invalid.")
                if _cache_hit(destination, pack, extractor):
                    cache_hits += 1
                    continue
                os.replace(staged, destination)
                installed += 1
        job.check()
        return {"packCount": len(packs), "cacheHits": cache_hits, "installed": installed}
    except game.ImportCancelled as exc:
        raise InterruptedError("Original asset preparation was cancelled.") from exc
    finally:
        _PREPARE.release()
