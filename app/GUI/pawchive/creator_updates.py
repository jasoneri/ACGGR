"""Lightweight local tracking of last-viewed Pawchive creator posts/updates.

Persists per-creator seen state to a compact JSON file inside the user's Acggr
config directory (``<conf_dir>/pawchive_creator_seen.json`` by default), never
polluting the repository or creating files on read-only queries.

Comparison uses two lightweight local signals (no background polling daemons):
1. ``latest_known_post_id`` vs ``last_viewed_post_id`` (when posts have been
   fetched or recorded).
2. ``PawchiveAuthor.updated`` (from ``pawchive.db``, silently refreshed in the
   background) vs ``last_viewed_updated``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from core.website.pawchive.db import PawchiveAuthor

_SCHEMA_VERSION = 1
_DEFAULT_FILENAME = "pawchive_creator_seen.json"


def default_creator_updates_path() -> Path:
    """Default per-user persistence file under Acggr's config directory."""
    from core.config import conf_dir

    return Path(conf_dir) / _DEFAULT_FILENAME


def creator_key(service: str, creator_id: str) -> str:
    """Canonical stable key for a Pawchive creator."""
    svc = str(service or "").strip().lower()
    cid = str(creator_id or "").strip()
    return f"{svc}:{cid}" if svc else cid


def parse_post_timestamp(published: object) -> int:
    """Parse a Pawchive post ``published`` value into Unix epoch seconds (0 if invalid)."""
    if isinstance(published, (int, float)):
        return max(0, int(published))
    raw = str(published or "").strip()
    if not raw:
        return 0
    if raw.isdigit():
        return max(0, int(raw))
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0, int(dt.timestamp()))


def extract_latest_post_info(posts: Sequence[object]) -> tuple[str, int]:
    """Return ``(latest_post_id, latest_timestamp)`` from a page of posts.

    Posts on page 0 are normally ordered newest-first; comparing parsed
    timestamps ensures we pick the truly newest post even if API ordering varies,
    falling back to the first post when timestamps are equal or absent.
    """
    best_id = ""
    best_ts = -1
    for post in posts or ():
        pid = str(getattr(post, "post_id", "") or "").strip()
        ts = parse_post_timestamp(getattr(post, "published", ""))
        if not pid and ts <= 0:
            continue
        if best_ts < 0 or ts > best_ts:
            best_ts = ts
            best_id = pid
    return best_id, max(0, best_ts)


@dataclass(frozen=True, slots=True)
class CreatorSeenRecord:
    """Per-creator local seen/latest snapshot."""

    last_viewed_post_id: str = ""
    last_viewed_updated: int = 0
    latest_known_post_id: str = ""
    latest_known_updated: int = 0

    def to_dict(self) -> dict[str, str | int]:
        return {
            "last_viewed_post_id": self.last_viewed_post_id,
            "last_viewed_updated": int(self.last_viewed_updated),
            "latest_known_post_id": self.latest_known_post_id,
            "latest_known_updated": int(self.latest_known_updated),
        }

    @classmethod
    def from_dict(cls, raw: object) -> CreatorSeenRecord | None:
        if not isinstance(raw, dict):
            return None
        try:
            last_upd = max(0, int(raw.get("last_viewed_updated", 0) or 0))
        except (TypeError, ValueError):
            last_upd = 0
        try:
            latest_upd = max(0, int(raw.get("latest_known_updated", 0) or 0))
        except (TypeError, ValueError):
            latest_upd = 0
        return cls(
            last_viewed_post_id=str(raw.get("last_viewed_post_id", "") or "").strip(),
            last_viewed_updated=last_upd,
            latest_known_post_id=str(raw.get("latest_known_post_id", "") or "").strip(),
            latest_known_updated=latest_upd,
        )


class CreatorUpdateStore:
    """Thread-safe persistence and evaluation of per-creator seen/unread state."""

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path is not None else default_creator_updates_path()
        self._records: dict[str, CreatorSeenRecord] = {}
        self._loaded = False
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
            loaded: dict[str, CreatorSeenRecord] = {}
            if self._path.is_file():
                try:
                    raw_text = self._path.read_text(encoding="utf-8")
                    payload = json.loads(raw_text)
                except (OSError, ValueError) as exc:
                    logger.warning(f"[pawchive] failed to read creator update state {self._path}: {exc}")
                else:
                    creators = payload.get("creators") if isinstance(payload, dict) else None
                    if isinstance(creators, dict):
                        for raw_key, raw_rec in creators.items():
                            key = str(raw_key or "").strip()
                            rec = CreatorSeenRecord.from_dict(raw_rec)
                            if key and rec is not None:
                                loaded[key] = rec
            self._records = loaded
            self._loaded = True

    def save(self) -> None:
        """Persist current records atomically to disk."""
        with self._lock:
            self._ensure_loaded()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": _SCHEMA_VERSION,
                "creators": {key: rec.to_dict() for key, rec in sorted(self._records.items())},
            }
            serialized = json.dumps(payload, ensure_ascii=False, indent=2)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self._path.parent),
                prefix=f".{self._path.name}.",
                suffix=".tmp",
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(serialized)
                os.replace(tmp_path, self._path)
            except OSError:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                raise

    def get_record(self, service: str, creator_id: str) -> CreatorSeenRecord | None:
        with self._lock:
            self._ensure_loaded()
            key = creator_key(service, creator_id)
            if not key:
                return None
            return self._records.get(key)

    def has_unread(
        self,
        author: PawchiveAuthor,
        *,
        latest_post_id: str | None = None,
    ) -> bool:
        """Return ``True`` when the creator has posts newer than last viewed."""
        with self._lock:
            self._ensure_loaded()
            rec = self.get_record(author.service, author.id)
            author_updated = max(0, int(getattr(author, "updated", 0) or 0))
            explicit_pid = str(latest_post_id or "").strip()

            if rec is None:
                return bool(explicit_pid) or author_updated > 0

            known_pid = explicit_pid or rec.latest_known_post_id
            if known_pid:
                if not rec.last_viewed_post_id:
                    return True
                if known_pid != rec.last_viewed_post_id:
                    return True

            effective_latest_updated = max(author_updated, rec.latest_known_updated)
            return bool(effective_latest_updated > 0 and effective_latest_updated > rec.last_viewed_updated)

    def mark_viewed(
        self,
        service: str,
        creator_id: str,
        *,
        post_id: str = "",
        updated: int = 0,
        persist: bool = True,
    ) -> CreatorSeenRecord:
        """Record that the user opened/viewed this creator up to ``post_id`` / ``updated``."""
        with self._lock:
            self._ensure_loaded()
            key = creator_key(service, creator_id)
            prev = self._records.get(key) or CreatorSeenRecord()
            cleaned_pid = str(post_id or "").strip()
            cleaned_updated = max(0, int(updated or 0))

            next_viewed_pid = cleaned_pid or prev.latest_known_post_id or prev.last_viewed_post_id
            next_latest_pid = cleaned_pid or prev.latest_known_post_id or next_viewed_pid
            next_viewed_updated = max(
                prev.last_viewed_updated,
                prev.latest_known_updated,
                cleaned_updated,
            )
            next_latest_updated = max(prev.latest_known_updated, next_viewed_updated)

            record = CreatorSeenRecord(
                last_viewed_post_id=next_viewed_pid,
                last_viewed_updated=next_viewed_updated,
                latest_known_post_id=next_latest_pid,
                latest_known_updated=next_latest_updated,
            )
            if key:
                self._records[key] = record
                if persist:
                    try:
                        self.save()
                    except OSError as exc:
                        logger.warning(f"[pawchive] failed to save creator update state {self._path}: {exc}")
            return record

    def record_latest_post(
        self,
        service: str,
        creator_id: str,
        *,
        post_id: str = "",
        updated: int = 0,
        persist: bool = True,
    ) -> CreatorSeenRecord:
        """Record latest fetched/known post metadata without marking it viewed."""
        with self._lock:
            self._ensure_loaded()
            key = creator_key(service, creator_id)
            prev = self._records.get(key) or CreatorSeenRecord()
            cleaned_pid = str(post_id or "").strip()
            cleaned_updated = max(0, int(updated or 0))

            next_latest_pid = cleaned_pid or prev.latest_known_post_id
            next_latest_updated = max(prev.latest_known_updated, cleaned_updated)

            record = CreatorSeenRecord(
                last_viewed_post_id=prev.last_viewed_post_id,
                last_viewed_updated=prev.last_viewed_updated,
                latest_known_post_id=next_latest_pid,
                latest_known_updated=next_latest_updated,
            )
            if key:
                self._records[key] = record
                if persist:
                    try:
                        self.save()
                    except OSError as exc:
                        logger.warning(f"[pawchive] failed to save creator update state {self._path}: {exc}")
            return record

    def filter_unread_authors(self, authors: Iterable[PawchiveAuthor]) -> list[PawchiveAuthor]:
        """Return only authors with unviewed updates."""
        with self._lock:
            return [author for author in authors if self.has_unread(author)]

    def unread_count(self, authors: Iterable[PawchiveAuthor]) -> int:
        """Count authors with unviewed updates."""
        with self._lock:
            return sum(1 for author in authors if self.has_unread(author))


__all__ = [
    "CreatorSeenRecord",
    "CreatorUpdateStore",
    "creator_key",
    "default_creator_updates_path",
    "extract_latest_post_info",
    "parse_post_timestamp",
]
