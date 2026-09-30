"""Content-addressed blob store: same bytes -> same SHA-256 -> same path; no duplicate writes."""

from __future__ import annotations

import hashlib

import pytest

from sourceroot.services.blobstore import BlobStore, sha256_hex

PDF = b"%PDF-1.4\n1 0 obj << >> endobj\n%%EOF\n"


def test_put_stores_by_sha256_with_detected_type_extension(tmp_path):
    store = BlobStore(tmp_path / "blobs")
    blob = store.put(PDF, "pdf")
    assert blob.sha256 == hashlib.sha256(PDF).hexdigest()
    assert blob.path == tmp_path / "blobs" / f"{blob.sha256}.pdf"
    assert blob.path.read_bytes() == PDF
    assert blob.size == len(PDF)
    assert blob.reused is False


def test_same_bytes_reuse_the_same_blob_without_rewriting(tmp_path):
    store = BlobStore(tmp_path)
    first = store.put(PDF, "pdf")
    mtime = first.path.stat().st_mtime_ns
    second = store.put(PDF, "pdf")
    assert second.path == first.path
    assert second.reused is True
    assert second.path.stat().st_mtime_ns == mtime
    assert len(list(tmp_path.iterdir())) == 1          # no temp files left behind


def test_different_bytes_get_different_blobs(tmp_path):
    store = BlobStore(tmp_path)
    a = store.put(PDF, "pdf")
    b = store.put(PDF + b"x", "pdf")
    assert a.sha256 != b.sha256 and a.path != b.path


def test_path_is_never_derived_from_remote_filename(tmp_path):
    store = BlobStore(tmp_path)
    blob = store.put(b"<html><body>hello world</body></html>", "html")
    assert blob.path.name == f"{blob.sha256}.html"
    assert "hello" not in blob.path.name


def test_supplied_sha_is_verified_not_trusted(tmp_path):
    store = BlobStore(tmp_path)
    with pytest.raises(ValueError):
        store.put(PDF, "pdf", sha256="0" * 64)
    assert list(tmp_path.iterdir()) == []


def test_unsupported_kind_and_bad_hash_rejected(tmp_path):
    store = BlobStore(tmp_path)
    with pytest.raises(ValueError):
        store.path_for(sha256_hex(PDF), "zip")
    with pytest.raises(ValueError):
        store.path_for("nothex", "pdf")


def test_open_verified_detects_tampered_blob(tmp_path):
    store = BlobStore(tmp_path)
    blob = store.put(PDF, "pdf")
    assert store.open_verified(blob.sha256, "pdf") == PDF
    blob.path.write_bytes(b"tampered")
    with pytest.raises(ValueError):
        store.open_verified(blob.sha256, "pdf")
    assert store.get("f" * 64, "pdf") is None
    with pytest.raises(FileNotFoundError):
        store.open_verified("f" * 64, "pdf")
