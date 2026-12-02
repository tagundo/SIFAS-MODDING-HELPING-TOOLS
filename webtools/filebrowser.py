"""A jailed file browser that replaces the tools' tkinter file
dialogs. All access is confined to a small set of allowed roots (the sukusta
library + the user's home), and every path is realpath-normalised and checked so
the browser can never read or write outside those roots.
"""
import hashlib
import io
import os
from pathlib import Path
import tempfile
from threading import BoundedSemaphore

from webtools.core.sukusta import default_sukusta_dir, is_unity_bundle


MAX_DEVICE_FILE_BYTES = 512 * 1024 * 1024
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
_PREVIEW_SLOTS = BoundedSemaphore(2)


def allowed_roots() -> dict:
    """Named starting points the UI may browse from."""
    roots = {}
    roots["extracted"] = default_sukusta_dir("extracted")
    # The asset extractor groups member models here. Fall back for libraries
    # made by older extractors, which wrote directly under extracted/.
    models = os.path.join(roots["extracted"], "3d_model")
    roots["models"] = models if os.path.isdir(models) else roots["extracted"]
    roots["modded"] = default_sukusta_dir("modded")
    roots["mods"] = default_sukusta_dir("mods")
    # The costume installer's drop folder — the packer writes finished .zip packs
    # here so Install Costume picks them up without a manual move.
    roots["suit"] = default_sukusta_dir("suit")
    base = os.environ.get("SUKUSTA_DIR")
    if base:
        roots["sukusta"] = os.path.expanduser(base)
    roots["home"] = os.path.expanduser("~")
    return roots


def _real(path) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def is_within_allowed(path) -> bool:
    rp = _real(path)
    for root in allowed_roots().values():
        rr = _real(root)
        if rp == rr or rp.startswith(rr + os.sep):
            return True
    return False


def roots_listing() -> dict:
    """The roots, annotated with whether they currently exist on disk."""
    out = []
    for name, path in allowed_roots().items():
        rp = _real(path)
        out.append({"name": name, "path": rp, "exists": os.path.isdir(rp)})
    return {"roots": out}


def image_preview(path) -> bytes:
    from PIL import Image, ImageOps, UnidentifiedImageError

    source = Path(_real(path))
    if not is_within_allowed(source):
        raise PermissionError("path is outside the allowed roots")
    missing = "Image preview is unavailable."
    if source.suffix.lower() not in _IMAGE_EXTENSIONS or not source.is_file() or source.stat().st_size > 32 * 1024 * 1024:
        raise FileNotFoundError(missing)
    try:
        with _PREVIEW_SLOTS, Image.open(source, formats=("PNG", "JPEG", "WEBP", "GIF", "BMP")) as image:
            if image.width * image.height > 4096 * 4096:
                raise FileNotFoundError(missing)
            image.thumbnail((240, 240), Image.Resampling.LANCZOS)
            with ImageOps.exif_transpose(image) as oriented, oriented.convert("RGBA") as rgba, io.BytesIO() as output:
                rgba.save(output, format="PNG")
                return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise FileNotFoundError(missing) from exc


def import_device_file(stream, length, name, directory) -> str:
    if (not name or name in (".", "..") or len(name.encode("utf-8")) > 240
            or any(character in "/\\" or ord(character) < 32 or ord(character) == 127 for character in name)):
        raise ValueError("Choose a file with a valid name.")
    if not 0 < length <= MAX_DEVICE_FILE_BYTES:
        raise ValueError("Choose a file smaller than 512 MiB.")
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=directory) as temporary:
        copy = Path(temporary) / "data"
        with copy.open("wb") as output:
            remaining = length
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("The file copy was interrupted.")
                output.write(block)
                digest.update(block)
                remaining -= len(block)
        folder = directory / digest.hexdigest()
        folder.mkdir(exist_ok=True)
        if folder.is_symlink():
            raise PermissionError("The import folder is outside the allowed folders.")
        target = folder / name
        os.replace(copy, target)
        return str(target)


def list_dir(path, *, directories_only=False) -> dict:
    """List one directory (jailed). `path` blank/None falls back to home."""
    if not path:
        path = os.path.expanduser("~")
    rp = _real(path)
    if not is_within_allowed(rp):
        raise PermissionError("path is outside the allowed roots")
    if not os.path.isdir(rp):
        raise NotADirectoryError(rp)

    if directories_only:
        try:
            with os.scandir(rp) as children:
                entries = [{"name": entry.name, "path": entry.path, "is_dir": True}
                           for entry in children if not entry.name.startswith(".") and entry.is_dir()]
        except OSError as exc:
            raise PermissionError(str(exc)) from exc
        entries.sort(key=lambda entry: entry["name"].lower())
    else:
        entries = _file_entries(rp)

    parent = os.path.dirname(rp)
    return {
        "path": rp,
        "parent": parent if (parent != rp and is_within_allowed(parent)) else None,
        "entries": entries,
    }


def _file_entries(rp):
    entries = []
    try:
        names = sorted(os.listdir(rp), key=lambda s: s.lower())
    except OSError as exc:
        raise PermissionError(str(exc))

    for name in names:
        if name.startswith("."):
            continue
        full = os.path.join(rp, name)
        try:
            is_dir = os.path.isdir(full)
        except OSError:
            continue
        item = {"name": name, "path": full, "is_dir": is_dir}
        if not is_dir:
            try:
                item["size"] = os.path.getsize(full)
            except OSError:
                item["size"] = 0
            item["is_bundle"] = is_unity_bundle(full)
            item["is_image"] = os.path.splitext(name)[1].lower() in _IMAGE_EXTENSIONS
        entries.append(item)

    return entries
