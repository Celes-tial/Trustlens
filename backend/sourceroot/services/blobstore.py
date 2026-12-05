"""Content-addressed blob store: data/blobs/<sha256>.<pdf|html>.

Same bytes -> same SHA-256 -> same path. Writes are atomic (temp file in the
same directory, then os.replace) and idempotent: an existing blob is never
rewritten. Paths are derived from the hash and the DETECTED type only — never
from remote filenames. The directory is git-ignored (see repo .gitignore).

This is the whole v1 "cache": a caller holding a valid blob path can re-parse
without re-downloading. No database here.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

BLOB_EXTENSIONS: dict[str, str] = {"pdf": "pdf", "html": "html"}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BLOB_NAME = re.compile(r"^[0-9a-f]{64}\.(?:pdf|html)$")   # only our own files; never a temp file or a stranger's
BLOB_MAX_AGE_DAYS = 30


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class StoredBlob:
    sha256: str
    path: Path
    size: int
    reused: bool        # True when the blob already existed (no write happened)


def _discard(tmp: str) -> None:
    try:
        os.unlink(tmp)
    except OSError:
        pass


def _publish(tmp: str, path: Path) -> bool:
    """Give the finished temporary file its final, content-hash name. Returns True when that name
    already existed (the blob is reused and the existing file is never touched).

    A hard link creates the name only if it is free, atomically, so a reader that already has the
    blob open (a concurrently running parser) is never disturbed; replacing an open file is refused on
    Windows and can briefly hide the file there. Filesystems without hard links fall back to
    ``os.replace``, which is atomic on POSIX and NTFS."""
    try:
        os.link(tmp, path)
        return False
    except FileExistsError:
        return True
    except OSError:
        if path.is_file():
            return True
        os.replace(tmp, path)
        return False


class BlobStore:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)

    def path_for(self, sha256: str, kind: str) -> Path:
        if not _SHA256.match(sha256):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        ext = BLOB_EXTENSIONS.get(kind)
        if ext is None:
            raise ValueError(f"unsupported blob kind {kind!r}; expected one of {sorted(BLOB_EXTENSIONS)}")
        return self.root / f"{sha256}.{ext}"

    def prune(self, max_age_days: float) -> int:
        """Delete blobs last written more than ``max_age_days`` ago and return how many. A deleted blob is simply
        fetched again if it is ever needed; run it before a job starts, never during one."""
        if not self.root.is_dir():
            return 0
        oldest = time.time() - max_age_days * 86400
        removed = 0
        for path in self.root.iterdir():
            if path.is_file() and _BLOB_NAME.match(path.name) and path.stat().st_mtime < oldest:
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def exists(self, sha256: str, kind: str) -> bool:
        return self.path_for(sha256, kind).is_file()

    def put(self, data: bytes, kind: str, *, sha256: str | None = None) -> StoredBlob:
        """Store `data`; returns the blob (reused=True if identical content was already present).
        A caller-supplied sha256 is verified, never trusted."""
        digest = sha256_hex(data)
        if sha256 is not None and sha256 != digest:
            raise ValueError("supplied sha256 does not match the data")
        path = self.path_for(digest, kind)
        if path.is_file():
            return StoredBlob(digest, path, path.stat().st_size, reused=True)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            reused = _publish(tmp, path)
        except OSError:
            # Names are content hashes. If an identical file is already in place (another source with the
            # same bytes was stored a moment ago) this is a reuse, not a failure.
            _discard(tmp)
            if path.is_file() and path.stat().st_size == len(data):
                return StoredBlob(digest, path, len(data), reused=True)
            raise
        except BaseException:
            _discard(tmp)
            raise
        _discard(tmp)          # the blob has its final name now (or was already there); drop the temporary one
        return StoredBlob(digest, path, len(data), reused=reused)

    def get(self, sha256: str, kind: str) -> bytes | None:
        path = self.path_for(sha256, kind)
        return path.read_bytes() if path.is_file() else None

    def open_verified(self, sha256: str, kind: str) -> bytes:
        """Read a blob and verify its hash — a corrupted/edited file is not silently reused."""
        data = self.get(sha256, kind)
        if data is None:
            raise FileNotFoundError(self.path_for(sha256, kind))
        if sha256_hex(data) != sha256:
            raise ValueError(f"blob {sha256} failed hash verification")
        return data
