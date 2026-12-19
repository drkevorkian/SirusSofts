"""Verify a batch from an authenticated producer before replacing local knowledge."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import BinaryIO

from knowledge import KnowledgeIndex

MAX_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 3000
HEADER_BYTES = 512


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in knowledge manifest")
        result[key] = value
    return result


def install_batch(source: BinaryIO, destination: Path) -> int:
    """Stage in destination's private directory; never supply a remote-chosen path.

    The caller is responsible for transport identity, authorization, deadlines,
    and ordering of publication requests. A checksum alone is not authentication.
    """
    if not destination.is_absolute() or destination.is_symlink():
        raise ValueError("Knowledge destination must be absolute and not a symlink")
    header = source.readline(HEADER_BYTES + 1)
    if len(header) > HEADER_BYTES or not header.endswith(b"\n"):
        raise ValueError("Missing or oversized knowledge manifest")
    manifest = json.loads(header, object_pairs_hook=_unique_object)
    if not isinstance(manifest, dict) or set(manifest) != {"kind", "size", "records", "sha256"}:
        raise ValueError("Invalid knowledge manifest")
    size, count, digest = manifest["size"], manifest["records"], manifest["sha256"]
    if (manifest["kind"] != "sirus-ai-knowledge-batch-v1" or
            type(size) is not int or not 0 < size <= MAX_BYTES or
            type(count) is not int or not 0 < count <= MAX_RECORDS or
            not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None):
        raise ValueError("Invalid knowledge batch bounds or checksum")

    stage = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent,
                                         prefix=".knowledge-stage-", delete=False) as handle:
            stage = Path(handle.name)
            checksum = hashlib.sha256()
            remaining = size
            last = b""
            while remaining:
                chunk = source.read(min(remaining, 65536))
                if not chunk:
                    raise ValueError("Incomplete knowledge batch")
                remaining -= len(chunk)
                last = chunk[-1:]
                checksum.update(chunk)
                handle.write(chunk)
            if source.read(1) or last != b"\n" or checksum.hexdigest() != digest:
                raise ValueError("Knowledge batch data does not match manifest")
            handle.flush()
            os.fsync(handle.fileno())
        index = KnowledgeIndex.from_file(stage)
        if len(index.records) != count:
            raise ValueError("Knowledge batch record count does not match manifest")
        os.replace(stage, destination)
        return count
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
