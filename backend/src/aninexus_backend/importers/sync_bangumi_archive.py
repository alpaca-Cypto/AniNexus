from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from sqlalchemy import func, select, update

from aninexus_backend.config import Settings
from aninexus_backend.db import build_engine
from aninexus_backend.importers.bangumi_archive import ArchiveReport, iter_archive_batches
from aninexus_backend.importers.catalog_matching import plan_subject_matches
from aninexus_backend.importers.external_ids import link_subject_external_ids
from aninexus_backend.importers.search_manga import upsert_subjects
from aninexus_backend.models import Subject

LOGGER = logging.getLogger("aninexus.import.sync_bangumi_archive")
LATEST_URL = "https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json"
RELEASE_URL = "https://api.github.com/repos/bangumi/Archive/releases/tags/archive"
ARCHIVE_TYPES = {1, 2, 3, 4, 6}
SYNC_VERSION = "all-types-v2"


def subject_hash(row: dict) -> str:
    """Hash only fields supplied by Archive, independent of download time."""
    content = {key: value for key, value in row.items() if key != "source_updated_at"}
    encoded = json.dumps(
        content, default=str, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def open_hash_index(path: Path, marker: str) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    connection = sqlite3.connect(path)
    try:
        version = connection.execute("SELECT marker FROM archive_version").fetchone()
        if version and version[0] == marker:
            return connection
    except sqlite3.DatabaseError:
        pass
    connection.close()
    return None


def create_hash_index(path: Path, marker: str) -> sqlite3.Connection:
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE archive_version (marker TEXT NOT NULL)")
    connection.execute("INSERT INTO archive_version VALUES (?)", (marker,))
    connection.execute(
        "CREATE TABLE subjects (source_id TEXT NOT NULL, subject_type INTEGER NOT NULL, "
        "content_hash TEXT NOT NULL, PRIMARY KEY (source_id, subject_type)) WITHOUT ROWID"
    )
    return connection


def latest_asset() -> dict:
    try:
        request = Request(LATEST_URL, headers={"User-Agent": "AniNexus archive sync"})
        with urlopen(request, timeout=30) as response:
            asset = json.load(response)
    except OSError:
        LOGGER.warning("Archive latest.json unavailable; using GitHub Release API")
        request = Request(RELEASE_URL, headers={"User-Agent": "AniNexus archive sync"})
        with urlopen(request, timeout=30) as response:
            release = json.load(response)
        assets = [
            item for item in release.get("assets", [])
            if isinstance(item, dict) and str(item.get("name", "")).endswith(".zip")
        ]
        if not assets:
            raise ValueError("Bangumi Release has no ZIP archive")
        asset = max(assets, key=lambda item: str(item["name"]))
        asset = {**asset, "browser_download_url": asset["url"]}
    if not isinstance(asset, dict):
        raise ValueError("Bangumi latest.json is invalid")
    url = asset.get("browser_download_url")
    parsed = urlparse(url) if isinstance(url, str) else None
    if (
        parsed is None
        or parsed.scheme != "https"
        or not (
            (parsed.hostname == "github.com" and parsed.path.startswith("/bangumi/Archive/releases/download/archive/"))
            or (parsed.hostname == "api.github.com" and parsed.path.startswith("/repos/bangumi/Archive/releases/assets/"))
        )
        or (parsed.hostname == "github.com" and not parsed.path.endswith(".zip"))
    ):
        raise ValueError("Unexpected Bangumi archive URL")
    digest = asset.get("digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError("Bangumi archive SHA-256 is missing")
    int(digest[7:], 16)
    return asset


def download_archive(asset: dict, destination: Path) -> None:
    digest = hashlib.sha256()
    request = Request(
        asset["browser_download_url"], headers={
            "User-Agent": "AniNexus archive sync", "Accept": "application/octet-stream"
        }
    )
    with urlopen(request, timeout=120) as response, destination.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != asset["digest"][7:].lower():
        raise ValueError("Bangumi archive SHA-256 mismatch")


def extract_subjects(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as package:
        candidates = [name for name in package.namelist() if Path(name).name == "subject.jsonlines"]
        if len(candidates) != 1:
            raise ValueError("Expected one subject.jsonlines in Bangumi archive")
        with package.open(candidates[0]) as source, destination.open("wb") as output:
            shutil.copyfileobj(source, output)


def apply_batch(connection, batch: list[dict]) -> tuple[dict[str, int], set[tuple[str, int]]]:
    counts = {"created": 0, "updated": 0, "linked": 0, "review": 0}
    reviews: set[tuple[str, int]] = set()
    ids = [row["source_id"] for row in batch]
    existing = set(
        connection.execute(
            select(Subject.source_id, Subject.subject_type).where(
                Subject.source == "bangumi", Subject.source_id.in_(ids)
            )
        )
    )
    unmatched = [
        row for row in batch
        if (row["source_id"], row["subject_type"]) not in existing
    ]
    decisions = iter(plan_subject_matches(connection, unmatched) if unmatched else [])
    bangumi_rows = []
    links = []
    for row in batch:
        key = (row["source_id"], row["subject_type"])
        if key in existing:
            bangumi_rows.append(row)
            counts["updated"] += 1
            continue
        decision = next(decisions)
        if decision.status == "review":
            counts["review"] += 1
            reviews.add(key)
        elif decision.subject_id is not None:
            links.append((decision.subject_id, row))
            # Preserve existing translations and user-edited data.
            connection.execute(
                update(Subject)
                .where(Subject.id == decision.subject_id)
                .values(
                    name_cn=func.coalesce(func.nullif(Subject.name_cn, ""), row["name_cn"]),
                    summary=func.coalesce(func.nullif(Subject.summary, ""), row["summary"]),
                )
            )
            counts["linked"] += 1
        else:
            bangumi_rows.append(row)
            counts["created"] += 1
    if bangumi_rows:
        upsert_subjects(connection, bangumi_rows)
    if links:
        link_subject_external_ids(connection, links)
    return counts, reviews


def sync_once(engine, state_path: Path, *, batch_size: int = 500) -> bool:
    asset = latest_asset()
    marker = f"{SYNC_VERSION}:{asset['digest']}"
    previous_marker = state_path.read_text(encoding="utf-8").strip() if state_path.exists() else ""
    index_path = state_path.with_name("subject-hashes.sqlite3")
    previous_index = open_hash_index(index_path, previous_marker) if previous_marker else None
    bootstrapping = previous_marker == marker and previous_index is None
    if previous_marker == marker and previous_index is not None:
        previous_index.close()
        LOGGER.info("Bangumi archive already imported: %s", asset["name"])
        return False
    next_index_path = index_path.with_suffix(".next.sqlite3")
    try:
        with tempfile.TemporaryDirectory(dir=state_path.parent) as directory:
            workspace = Path(directory)
            archive = workspace / "archive.zip"
            subjects = workspace / "subject.jsonlines"
            download_archive(asset, archive)
            extract_subjects(archive, subjects)
            report = ArchiveReport()
            totals = {"created": 0, "updated": 0, "linked": 0, "review": 0, "unchanged": 0}
            next_index = create_hash_index(next_index_path, marker)
            try:
                for batch in iter_archive_batches(subjects, report, ARCHIVE_TYPES, batch_size):
                    fingerprints = {
                        (row["source_id"], row["subject_type"]): subject_hash(row)
                        for row in batch
                    }
                    changed = []
                    for row in batch:
                        key = (row["source_id"], row["subject_type"])
                        old_hash = (
                            previous_index.execute(
                                "SELECT content_hash FROM subjects "
                                "WHERE source_id=? AND subject_type=?", key
                            ).fetchone()
                            if previous_index is not None else None
                        )
                        if previous_marker != marker and (
                            old_hash is None or old_hash[0] != fingerprints[key]
                        ):
                            changed.append(row)
                        else:
                            totals["unchanged"] += 1
                    reviews: set[tuple[str, int]] = set()
                    if changed:
                        with engine.begin() as connection:
                            counts, reviews = apply_batch(connection, changed)
                        for key, value in counts.items():
                            totals[key] += value
                    next_index.executemany(
                        "INSERT INTO subjects VALUES (?, ?, ?)",
                        (
                            (source_id, subject_type, fingerprint)
                            for (source_id, subject_type), fingerprint in fingerprints.items()
                            if (source_id, subject_type) not in reviews
                        ),
                    )
                if report.accepted == 0:
                    raise ValueError("Bangumi archive contains no subjects")
                next_index.commit()
            finally:
                next_index.close()
        if previous_index is not None:
            previous_index.close()
            previous_index = None
        next_index_path.replace(index_path)
    finally:
        if previous_index is not None:
            previous_index.close()
        next_index_path.unlink(missing_ok=True)
    if bootstrapping:
        LOGGER.info(
            "Bangumi archive hash index initialized: %s subjects=%s",
            asset["name"], report.accepted,
        )
        return False
    temporary = state_path.with_suffix(".tmp")
    temporary.write_text(marker + "\n", encoding="utf-8")
    temporary.replace(state_path)
    LOGGER.info(
        "Bangumi archive imported: %s scanned=%s accepted=%s "
        "skipped_missing_name=%s totals=%s at=%s",
        asset["name"],
        report.scanned,
        report.accepted,
        report.skipped_missing_name,
        totals,
        datetime.now(UTC).isoformat(),
    )
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Periodically import the latest Bangumi Archive")
    parser.add_argument("--state-dir", type=Path, default=Path("/catalog-state"))
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_environment()
    if not settings.database_url:
        parser.error("DATABASE_URL is required")
    args.state_dir.mkdir(parents=True, exist_ok=True)
    engine = build_engine(settings.database_url)
    try:
        while True:
            try:
                sync_once(engine, args.state_dir / "latest-digest", batch_size=args.batch_size)
                delay = 24 * 60 * 60
            except Exception:
                LOGGER.exception("Bangumi archive sync failed")
                if not args.loop:
                    raise
                delay = 60 * 60
            if not args.loop:
                break
            time.sleep(delay)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
