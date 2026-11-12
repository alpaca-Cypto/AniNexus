import hashlib
import io
import json
import zipfile
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

import pytest

from aninexus_backend.importers import sync_bangumi_archive as sync


def test_latest_asset_rejects_unexpected_download_host(monkeypatch):
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    payload = {
        "browser_download_url": "https://example.com/archive.zip",
        "digest": "sha256:" + "a" * 64,
    }
    monkeypatch.setattr(
        sync, "urlopen", lambda *_args, **_kwargs: Response(json.dumps(payload).encode())
    )
    with pytest.raises(ValueError, match="Unexpected"):
        sync.latest_asset()


def test_download_checks_checksum_and_extracts_only_subjects(monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("dump/subject.jsonlines", '{"id":1}\n')
        package.writestr("dump/other.jsonlines", "ignored")
    data = archive.getvalue()

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    monkeypatch.setattr(sync, "urlopen", lambda *_args, **_kwargs: Response(data))
    asset = {
        "browser_download_url": (
            "https://github.com/bangumi/Archive/releases/download/archive/test.zip"
        ),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    destination = Path(__file__).with_name("test-sync-archive.tmp.zip")
    subject_file = Path(__file__).with_name("test-sync-subject.tmp.jsonlines")
    try:
        sync.download_archive(asset, destination)
        sync.extract_subjects(destination, subject_file)
        assert subject_file.read_text() == '{"id":1}\n'
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            sync.download_archive({**asset, "digest": "sha256:" + "0" * 64}, destination)
    finally:
        destination.unlink(missing_ok=True)
        subject_file.unlink(missing_ok=True)


def test_unchanged_digest_skips_download(monkeypatch, tmp_path):
    state = tmp_path / "latest-digest"
    try:
        state.write_text(sync.SYNC_VERSION + ":sha256:" + "a" * 64 + "\n")
        index = sync.create_hash_index(
            tmp_path / "subject-hashes.sqlite3", state.read_text().strip()
        )
        index.commit()
        index.close()
        monkeypatch.setattr(
            sync, "latest_asset", lambda: {"digest": "sha256:" + "a" * 64, "name": "dump.zip"}
        )
        monkeypatch.setattr(
            sync, "download_archive", lambda *_args: pytest.fail("unexpected download")
        )
        assert sync.sync_once(None, state) is False
    finally:
        state.unlink(missing_ok=True)


def test_subject_hash_ignores_download_time_but_detects_content_change():
    row = {
        "source_id": "1", "subject_type": 2, "name": "A",
        "source_updated_at": datetime(2026, 1, 1),
    }
    assert sync.subject_hash(row) == sync.subject_hash(
        {**row, "source_updated_at": datetime(2026, 2, 1)}
    )
    assert sync.subject_hash(row) != sync.subject_hash({**row, "name": "B"})


def test_new_archive_only_applies_new_and_changed_subjects(tmp_path, monkeypatch):
    old_marker = sync.SYNC_VERSION + ":sha256:" + "a" * 64
    new_marker = sync.SYNC_VERSION + ":sha256:" + "b" * 64
    state = tmp_path / "latest-digest"
    state.write_text(old_marker)
    index_path = tmp_path / "subject-hashes.sqlite3"
    old_row = {
        "source_id": "1", "subject_type": 2, "name": "same",
        "source_updated_at": datetime(2026, 1, 1),
    }
    changed_row = {
        "source_id": "2", "subject_type": 2, "name": "old",
        "source_updated_at": datetime(2026, 1, 1),
    }
    index = sync.create_hash_index(index_path, old_marker)
    index.executemany(
        "INSERT INTO subjects VALUES (?, ?, ?)",
        [
            (row["source_id"], row["subject_type"], sync.subject_hash(row))
            for row in (old_row, changed_row)
        ],
    )
    index.commit()
    index.close()
    incoming = [
        {**old_row, "source_updated_at": datetime(2026, 2, 1)},
        {**changed_row, "name": "changed"},
        {"source_id": "3", "subject_type": 2, "name": "new"},
        {"source_id": "4", "subject_type": 2, "name": "needs review"},
    ]
    applied = []
    monkeypatch.setattr(
        sync, "latest_asset", lambda: {"digest": "sha256:" + "b" * 64, "name": "new.zip"}
    )
    monkeypatch.setattr(sync, "download_archive", lambda *_args: None)
    monkeypatch.setattr(sync, "extract_subjects", lambda *_args: None)

    def batches(_source, report, _types, _batch_size):
        report.accepted = len(incoming)
        yield incoming

    def apply(_connection, rows):
        applied.extend(rows)
        return {"created": 1, "updated": 1, "linked": 0, "review": 1}, {("4", 2)}

    monkeypatch.setattr(sync, "iter_archive_batches", batches)
    monkeypatch.setattr(sync, "apply_batch", apply)

    class Engine:
        def begin(self):
            return nullcontext(object())

    assert sync.sync_once(Engine(), state) is True
    assert [row["source_id"] for row in applied] == ["2", "3", "4"]
    assert state.read_text().strip() == new_marker
    new_index = sync.open_hash_index(index_path, new_marker)
    assert new_index is not None
    assert new_index.execute("SELECT COUNT(*) FROM subjects").fetchone()[0] == 3
    new_index.close()


def test_existing_archive_bootstraps_hashes_without_database_writes(tmp_path, monkeypatch):
    marker = sync.SYNC_VERSION + ":sha256:" + "a" * 64
    state = tmp_path / "latest-digest"
    state.write_text(marker)
    monkeypatch.setattr(
        sync, "latest_asset", lambda: {"digest": "sha256:" + "a" * 64, "name": "same.zip"}
    )
    monkeypatch.setattr(sync, "download_archive", lambda *_args: None)
    monkeypatch.setattr(sync, "extract_subjects", lambda *_args: None)
    monkeypatch.setattr(
        sync, "apply_batch", lambda *_args: pytest.fail("unexpected database write")
    )

    def batches(_source, report, _types, _batch_size):
        report.accepted = 1
        yield [{"source_id": "1", "subject_type": 2, "name": "same"}]

    monkeypatch.setattr(sync, "iter_archive_batches", batches)
    assert sync.sync_once(None, state) is False
    index = sync.open_hash_index(tmp_path / "subject-hashes.sqlite3", marker)
    assert index is not None
    assert index.execute("SELECT COUNT(*) FROM subjects").fetchone()[0] == 1
    index.close()
