"""Keep expensive bundle compression out of intermediate transplant passes.

The geometry/physics helpers intentionally reopen their completed predecessor.
Their temporary representation can be uncompressed. Published UnityFS
bundles keep the original compression when it can use bounded data blocks.
"""
import os
from pathlib import Path
import tempfile

MAX_UNCHUNKED_BYTES = 64 * 1024 * 1024


def original_packer(bundle):
    if getattr(bundle, "signature", None) == "UnityFS":
        # UnityPy's tuple is passed directly to save_fs(data_flag, block_info_flag).
        return int(bundle.dataflags), int(bundle._block_info_flags)
    return None


def write_working_bundle(bundle, path):
    flags = original_packer(bundle)
    with open(path, "wb") as stream:
        stream.write(bundle.save(packer="none" if flags is not None else "original"))
    return flags


def finish_working_bundle(path, flags):
    if flags is None:
        return
    path = Path(path)
    # UnityPy writes uncompressed and LZMA data as one block. A large edited
    # texture could make that block unreadable in the bounded model preview.
    needs_chunks = (flags[1] & 0x3F) in (0, 1) and path.stat().st_size > MAX_UNCHUNKED_BYTES
    if flags == (64, 64) and not needs_chunks:
        return
    import UnityPy
    environment = UnityPy.load(str(path))
    encoded = environment.file.save(packer="lz4" if needs_chunks else flags)
    # Final compression cannot leave a truncated output if encoding/writing fails.
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
