from __future__ import annotations

"""Danbooru local bookmark share codec, preview/merge engine, and Markdown formatter.

Pure core module: never imports PySide6.QtWidgets, app, or ui.
"""

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Iterable
import zlib

BOOKMARK_PACK_SCHEMA = "acggr.danbooru.bookmarks"
BOOKMARK_PACK_VERSION = 1
SHARE_CODE_PREFIX = "acggr-db1:"
DEFAULT_GROUP_KEY = "normal"
LEGACY_DEFAULT_GROUP_KEY = "Favorites"
RESERVED_HISTORY_KEY = "History"
VALID_GROUP_SECTIONS = frozenset({"body", "character", "artist", "series"})

MAX_RAW_BYTES = 2 * 1024 * 1024
MAX_GROUPS = 200
MAX_TOTAL_TAGS = 5000
MAX_PIN_TABS = 200
MAX_TITLE_LEN = 120
MAX_NOTE_LEN = 500
DISCORD_INLINE_CODE_BUDGET = 1400

_SHARE_CODE_RE = re.compile(r"acggr-db1:[A-Za-z0-9_-]+")
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_VALID_CONFLICT_MODES = frozenset({"merge", "rename"})
_VALID_TRANSLATION_MODES = frozenset({"fill_missing", "overwrite"})


class BookmarkShareError(RuntimeError):
    """Base error for Danbooru bookmark share operations."""


class BookmarkShareFormatError(BookmarkShareError):
    """Raised when bookmark share input has invalid syntax, schema, or values."""


class BookmarkShareChecksumError(BookmarkShareError):
    """Raised when a bookmark pack checksum is missing or does not match."""


class BookmarkShareLimitError(BookmarkShareError):
    """Raised when a bookmark pack exceeds safety size or count limits."""


class BookmarkShareNetworkError(BookmarkShareError):
    """Raised when remote bookmark upload or download fails."""


@dataclass(slots=True)
class DanbooruBookmarkPack:
    default_tags: list[str] = field(default_factory=list)
    custom_groups: dict[str, list[str]] = field(default_factory=dict)
    translations: dict[str, str] = field(default_factory=dict)
    pin_tabs: list[str] = field(default_factory=list)
    group_sections: dict[str, str] = field(default_factory=dict)
    title: str = ""
    note: str = ""
    exported_at: str = ""
    schema: str = BOOKMARK_PACK_SCHEMA
    version: int = BOOKMARK_PACK_VERSION

    @property
    def group_count(self) -> int:
        return len(self.custom_groups) + (1 if self.default_tags else 0)

    @property
    def total_tag_count(self) -> int:
        unique: set[str] = set(self.default_tags)
        for tags in self.custom_groups.values():
            unique.update(tags)
        return len(unique)

    def is_empty(self) -> bool:
        return not self.default_tags and not self.custom_groups and not self.pin_tabs


@dataclass(slots=True)
class GroupImportDiff:
    source_name: str
    target_name: str
    is_default: bool
    status: str
    added_tags: list[str]
    skipped_tags: list[str]


@dataclass(slots=True)
class BookmarkImportPreview:
    pack: DanbooruBookmarkPack
    group_diffs: list[GroupImportDiff]
    added_tags_count: int
    skipped_tags_count: int
    new_groups_count: int
    merged_groups_count: int
    renamed_groups_count: int
    added_translations: dict[str, str]
    overwritten_translations: dict[str, str]
    added_pin_tabs: list[str]
    skipped_pin_tabs: list[str]
    added_group_sections: dict[str, str]


@dataclass(slots=True)
class BookmarkImportResult:
    favorites_payload: dict[str, list[str]]
    translations: dict[str, str]
    pin_tabs: list[str]
    group_sections: dict[str, str]
    preview: BookmarkImportPreview


def canonicalize_term(term: object) -> str:
    """Collapse whitespace and trim a tag, query, or group name."""
    if term is None:
        return ""
    return " ".join(str(term).split())


def _dedupe_terms(items: Iterable[object], *, strict_str: bool = False) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if strict_str and not isinstance(raw, str):
            raise BookmarkShareFormatError("Tag and pin tab entries must be strings")
        canonical = canonicalize_term(raw)
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        ordered.append(canonical)
    return ordered


def _extend_unique(target: list[str], items: Iterable[str]) -> None:
    seen = set(target)
    for item in items:
        if item not in seen:
            seen.add(item)
            target.append(item)


def _normalize_local_favorites(
    payload: dict[str, list[str]] | None,
) -> tuple[list[str], dict[str, list[str]]]:
    default_tags: list[str] = []
    custom_groups: dict[str, list[str]] = {}
    if not isinstance(payload, dict):
        return default_tags, custom_groups
    for raw_name, raw_tags in payload.items():
        name = canonicalize_term(raw_name)
        if not name or name == RESERVED_HISTORY_KEY or not isinstance(raw_tags, list):
            continue
        tags = _dedupe_terms(raw_tags)
        if name in (DEFAULT_GROUP_KEY, LEGACY_DEFAULT_GROUP_KEY):
            _extend_unique(default_tags, tags)
        else:
            existing = custom_groups.setdefault(name, [])
            _extend_unique(existing, tags)
    return default_tags, custom_groups


def _normalize_translations(raw: dict[str, str] | None) -> dict[str, str]:
    normalized: dict[str, str] = {}
    if not isinstance(raw, dict):
        return normalized
    for raw_origin, raw_translated in raw.items():
        origin = canonicalize_term(raw_origin)
        translated = canonicalize_term(raw_translated)
        if origin and translated:
            normalized[origin] = translated
    return normalized


def _normalize_group_sections(raw: dict[str, str] | None) -> dict[str, str]:
    normalized: dict[str, str] = {}
    if not isinstance(raw, dict):
        return normalized
    for raw_group, raw_section in raw.items():
        group = canonicalize_term(raw_group)
        section = str(raw_section or "").strip()
        if group and section in VALID_GROUP_SECTIONS:
            normalized[group] = section
    return normalized


def _validate_pack_limits(pack: DanbooruBookmarkPack) -> None:
    if len(pack.title) > MAX_TITLE_LEN:
        raise BookmarkShareLimitError(f"Title exceeds {MAX_TITLE_LEN} characters")
    if len(pack.note) > MAX_NOTE_LEN:
        raise BookmarkShareLimitError(f"Note exceeds {MAX_NOTE_LEN} characters")
    if pack.group_count > MAX_GROUPS:
        raise BookmarkShareLimitError(f"Group count exceeds {MAX_GROUPS}")
    if pack.total_tag_count > MAX_TOTAL_TAGS:
        raise BookmarkShareLimitError(f"Unique tag count exceeds {MAX_TOTAL_TAGS}")
    if len(pack.pin_tabs) > MAX_PIN_TABS:
        raise BookmarkShareLimitError(f"Pin tab count exceeds {MAX_PIN_TABS}")


def _compute_checksum(body: dict[str, object]) -> str:
    canonical = json.dumps(
        body,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _now_iso_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_bookmark_pack(
    favorites_payload: dict[str, list[str]],
    *,
    translations: dict[str, str] | None = None,
    pin_tabs: list[str] | None = None,
    group_sections: dict[str, str] | None = None,
    include_default: bool = True,
    selected_groups: Iterable[str] | None = None,
    include_translations: bool = True,
    include_pin_tabs: bool = False,
    title: str = "",
    note: str = "",
    exported_at: str | None = None,
) -> DanbooruBookmarkPack:
    """Build a scoped, canonicalized bookmark pack from local Danbooru state."""
    local_default, local_custom = _normalize_local_favorites(favorites_payload)
    default_tags = list(local_default) if include_default else []

    custom_groups: dict[str, list[str]] = {}
    if selected_groups is None:
        for group_name, tags in local_custom.items():
            custom_groups[group_name] = list(tags)
    else:
        seen_groups: set[str] = set()
        for raw_group in selected_groups:
            group_name = canonicalize_term(raw_group)
            if not group_name or group_name in seen_groups:
                continue
            seen_groups.add(group_name)
            if group_name in local_custom:
                custom_groups[group_name] = list(local_custom[group_name])

    all_tags: set[str] = set(default_tags)
    for tags in custom_groups.values():
        all_tags.update(tags)

    scoped_translations: dict[str, str] = {}
    if include_translations and translations:
        for origin, translated in _normalize_translations(translations).items():
            if origin in all_tags:
                scoped_translations[origin] = translated

    scoped_pin_tabs = _dedupe_terms(pin_tabs) if (include_pin_tabs and pin_tabs) else []

    scoped_sections: dict[str, str] = {}
    if group_sections:
        for group_name, section in _normalize_group_sections(group_sections).items():
            if group_name in custom_groups:
                scoped_sections[group_name] = section

    pack = DanbooruBookmarkPack(
        default_tags=default_tags,
        custom_groups=custom_groups,
        translations=scoped_translations,
        pin_tabs=scoped_pin_tabs,
        group_sections=scoped_sections,
        title=str(title or "").strip(),
        note=str(note or "").strip(),
        exported_at=_now_iso_utc() if exported_at is None else str(exported_at).strip(),
    )
    _validate_pack_limits(pack)
    return pack


def pack_to_dict(pack: DanbooruBookmarkPack) -> dict[str, object]:
    """Serialize a bookmark pack to a dict with a canonical SHA-256 checksum."""
    _validate_pack_limits(pack)
    body: dict[str, object] = {
        "schema": pack.schema,
        "version": pack.version,
        "title": pack.title,
        "note": pack.note,
        "exported_at": pack.exported_at,
        "default_tags": list(pack.default_tags),
        "custom_groups": {name: list(tags) for name, tags in pack.custom_groups.items()},
        "translations": dict(pack.translations),
        "pin_tabs": list(pack.pin_tabs),
        "group_sections": dict(pack.group_sections),
    }
    body["checksum"] = _compute_checksum(body)
    return body


def pack_from_dict(data: object, *, verify_checksum: bool = True) -> DanbooruBookmarkPack:
    """Validate and deserialize a bookmark pack dict."""
    if not isinstance(data, dict):
        raise BookmarkShareFormatError("Bookmark pack payload must be a JSON object")

    schema = data.get("schema")
    if schema != BOOKMARK_PACK_SCHEMA:
        raise BookmarkShareFormatError(f"Unsupported bookmark pack schema: {schema!r}")

    version = data.get("version")
    if isinstance(version, bool) or version != BOOKMARK_PACK_VERSION:
        raise BookmarkShareFormatError(f"Unsupported bookmark pack version: {version!r}")

    has_checksum = "checksum" in data and data.get("checksum") is not None
    if verify_checksum or has_checksum:
        raw_checksum = data.get("checksum")
        if not isinstance(raw_checksum, str) or not raw_checksum.startswith("sha256:"):
            raise BookmarkShareChecksumError("Missing or invalid bookmark pack checksum")
        body = {k: v for k, v in data.items() if k != "checksum"}
        expected = _compute_checksum(body)
        if not hmac.compare_digest(raw_checksum, expected):
            raise BookmarkShareChecksumError("Bookmark pack checksum mismatch")

    raw_title = data.get("title", "")
    raw_note = data.get("note", "")
    raw_exported_at = data.get("exported_at", "")
    if not isinstance(raw_title, str) or not isinstance(raw_note, str) or not isinstance(raw_exported_at, str):
        raise BookmarkShareFormatError("Pack metadata fields must be strings")

    raw_default = data.get("default_tags", [])
    if not isinstance(raw_default, list):
        raise BookmarkShareFormatError("default_tags must be a list")
    default_tags = _dedupe_terms(raw_default, strict_str=True)

    raw_custom = data.get("custom_groups", {})
    if not isinstance(raw_custom, dict):
        raise BookmarkShareFormatError("custom_groups must be an object")

    custom_groups: dict[str, list[str]] = {}
    for raw_name, raw_tags in raw_custom.items():
        if not isinstance(raw_name, str):
            raise BookmarkShareFormatError("Group names must be strings")
        name = canonicalize_term(raw_name)
        if not name:
            raise BookmarkShareFormatError("Group name cannot be empty")
        if name == RESERVED_HISTORY_KEY:
            raise BookmarkShareFormatError("Reserved group name 'History' is not allowed")
        if not isinstance(raw_tags, list):
            raise BookmarkShareFormatError(f"Group {name!r} tags must be a list")
        tags = _dedupe_terms(raw_tags, strict_str=True)
        if name in (DEFAULT_GROUP_KEY, LEGACY_DEFAULT_GROUP_KEY):
            _extend_unique(default_tags, tags)
        else:
            existing = custom_groups.setdefault(name, [])
            _extend_unique(existing, tags)

    raw_pins = data.get("pin_tabs", [])
    if not isinstance(raw_pins, list):
        raise BookmarkShareFormatError("pin_tabs must be a list")
    pin_tabs = _dedupe_terms(raw_pins, strict_str=True)

    all_tags: set[str] = set(default_tags)
    for tags in custom_groups.values():
        all_tags.update(tags)

    raw_translations = data.get("translations", {})
    if not isinstance(raw_translations, dict):
        raise BookmarkShareFormatError("translations must be an object")
    translations: dict[str, str] = {}
    for raw_origin, raw_translated in raw_translations.items():
        if not isinstance(raw_origin, str) or not isinstance(raw_translated, str):
            raise BookmarkShareFormatError("Translation keys and values must be strings")
        origin = canonicalize_term(raw_origin)
        translated = canonicalize_term(raw_translated)
        if origin and translated and origin in all_tags:
            translations[origin] = translated

    raw_sections = data.get("group_sections", {})
    if not isinstance(raw_sections, dict):
        raise BookmarkShareFormatError("group_sections must be an object")
    group_sections: dict[str, str] = {}
    for raw_group, raw_section in raw_sections.items():
        if not isinstance(raw_group, str) or not isinstance(raw_section, str):
            raise BookmarkShareFormatError("group_sections keys and values must be strings")
        group = canonicalize_term(raw_group)
        section = raw_section.strip()
        if group in custom_groups and section in VALID_GROUP_SECTIONS:
            group_sections[group] = section

    pack = DanbooruBookmarkPack(
        default_tags=default_tags,
        custom_groups=custom_groups,
        translations=translations,
        pin_tabs=pin_tabs,
        group_sections=group_sections,
        title=raw_title.strip(),
        note=raw_note.strip(),
        exported_at=raw_exported_at.strip(),
        schema=BOOKMARK_PACK_SCHEMA,
        version=BOOKMARK_PACK_VERSION,
    )
    _validate_pack_limits(pack)
    return pack


def dumps_json(pack: DanbooruBookmarkPack, *, indent: int | None = 2) -> str:
    """Serialize a bookmark pack to UTF-8 JSON within MAX_RAW_BYTES."""
    payload = pack_to_dict(pack)
    if indent is None:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=indent)
    if len(text.encode("utf-8")) > MAX_RAW_BYTES:
        raise BookmarkShareLimitError(f"Serialized JSON exceeds {MAX_RAW_BYTES} bytes")
    return text


def loads_json(raw: str | bytes, *, verify_checksum: bool = True) -> DanbooruBookmarkPack:
    """Parse and validate a bookmark pack from JSON text or UTF-8 bytes."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_RAW_BYTES:
            raise BookmarkShareLimitError(f"Bookmark JSON exceeds {MAX_RAW_BYTES} bytes")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BookmarkShareFormatError("Bookmark JSON must be valid UTF-8") from exc
    elif isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_RAW_BYTES:
            raise BookmarkShareLimitError(f"Bookmark JSON exceeds {MAX_RAW_BYTES} bytes")
        text = raw
    else:
        raise BookmarkShareFormatError("Bookmark JSON input must be str or bytes")

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BookmarkShareFormatError(f"Invalid bookmark JSON: {exc.msg}") from exc
    return pack_from_dict(parsed, verify_checksum=verify_checksum)


def encode_share_code(pack: DanbooruBookmarkPack) -> str:
    """Encode a bookmark pack into an acggr-db1: compressed share code."""
    compact = dumps_json(pack, indent=None).encode("utf-8")
    compressed = zlib.compress(compact, level=9)
    encoded = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    return f"{SHARE_CODE_PREFIX}{encoded}"


def extract_share_code(text: str) -> str | None:
    """Extract the first acggr-db1: share code token from arbitrary text."""
    if not isinstance(text, str):
        return None
    match = _SHARE_CODE_RE.search(text)
    return match.group(0) if match else None


def decode_share_code(code: str) -> DanbooruBookmarkPack:
    """Decode and verify an acggr-db1: share code with bounded zlib inflation."""
    if not isinstance(code, str):
        raise BookmarkShareFormatError("Share code must be a string")
    stripped = code.strip()
    if not stripped.startswith(SHARE_CODE_PREFIX):
        raise BookmarkShareFormatError("Share code must start with 'acggr-db1:'")
    body = stripped[len(SHARE_CODE_PREFIX):]
    if not body or not _BASE64URL_RE.fullmatch(body):
        raise BookmarkShareFormatError("Share code contains invalid base64url characters")

    padded = body + ("=" * ((4 - len(body) % 4) % 4))
    try:
        compressed = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise BookmarkShareFormatError("Share code base64 decoding failed") from exc

    if len(compressed) > MAX_RAW_BYTES:
        raise BookmarkShareLimitError(f"Compressed share code exceeds {MAX_RAW_BYTES} bytes")

    decompressor = zlib.decompressobj()
    try:
        raw_json = decompressor.decompress(compressed, MAX_RAW_BYTES + 1)
    except zlib.error as exc:
        raise BookmarkShareFormatError(f"Invalid compressed share code: {exc}") from exc

    if len(raw_json) > MAX_RAW_BYTES or decompressor.unconsumed_tail:
        raise BookmarkShareLimitError(f"Decompressed share code exceeds {MAX_RAW_BYTES} bytes")

    try:
        tail = decompressor.flush(MAX_RAW_BYTES - len(raw_json) + 1)
    except zlib.error as exc:
        raise BookmarkShareFormatError(f"Corrupted compressed share code: {exc}") from exc

    if len(raw_json) + len(tail) > MAX_RAW_BYTES:
        raise BookmarkShareLimitError(f"Decompressed share code exceeds {MAX_RAW_BYTES} bytes")
    if not decompressor.eof:
        raise BookmarkShareFormatError("Truncated compressed share code")

    return loads_json(raw_json + tail, verify_checksum=True)


def parse_bookmark_input(raw_text: str) -> DanbooruBookmarkPack:
    """Parse either a raw JSON bookmark pack or text containing an acggr-db1: code."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise BookmarkShareFormatError("Bookmark share input is empty")
    stripped = raw_text.strip()
    if stripped.startswith("{"):
        return loads_json(stripped, verify_checksum=True)
    code = extract_share_code(raw_text)
    if code is not None:
        return decode_share_code(code)
    raise BookmarkShareFormatError("Input does not contain a valid share code or JSON pack")


def looks_like_remote_url(text: str) -> bool:
    """Return True if stripped text starts with https:// or http://."""
    if not isinstance(text, str):
        return False
    lowered = text.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")


def format_discord_markdown(pack: DanbooruBookmarkPack) -> str:
    """Format a bookmark pack as a Discord-ready Markdown summary."""
    heading = pack.title or "Danbooru Bookmarks"
    lines: list[str] = [f"### {heading}"]
    if pack.note:
        lines.append(pack.note)

    stats = [
        f"Groups: **{pack.group_count}**",
        f"Tags: **{pack.total_tag_count}**",
    ]
    if pack.translations:
        stats.append(f"Translations: **{len(pack.translations)}**")
    if pack.pin_tabs:
        stats.append(f"Pin Tabs: **{len(pack.pin_tabs)}**")
    lines.append(" · ".join(stats))

    preview_lines: list[str] = []
    if pack.default_tags:
        sample = ", ".join(pack.default_tags[:6])
        more = f" (+{len(pack.default_tags) - 6})" if len(pack.default_tags) > 6 else ""
        preview_lines.append(f"- **{DEFAULT_GROUP_KEY}** ({len(pack.default_tags)}): `{sample}`{more}")
    for idx, (group_name, tags) in enumerate(pack.custom_groups.items()):
        if idx >= 8:
            remaining = len(pack.custom_groups) - 8
            preview_lines.append(f"- ... and {remaining} more group(s)")
            break
        sample = ", ".join(tags[:6])
        more = f" (+{len(tags) - 6})" if len(tags) > 6 else ""
        preview_lines.append(f"- **{group_name}** ({len(tags)}): `{sample}`{more}" if tags else f"- **{group_name}** (0)")

    if preview_lines:
        lines.append("")
        lines.extend(preview_lines)

    code = encode_share_code(pack)
    lines.append("")
    if len(code) <= DISCORD_INLINE_CODE_BUDGET:
        lines.append("```")
        lines.append(code)
        lines.append("```")
    else:
        lines.append(
            "Share code omitted (too long for inline Discord message). "
            "Import using the attached `.acggr-bookmarks.json` file."
        )
    return "\n".join(lines)


def _resolve_unique_group_name(base_name: str, occupied: set[str]) -> str:
    candidate = f"{base_name} (imported)"
    if candidate not in occupied:
        return candidate
    suffix = 2
    while True:
        candidate = f"{base_name} (imported {suffix})"
        if candidate not in occupied:
            return candidate
        suffix += 1


def preview_import(
    local_favorites: dict[str, list[str]],
    local_translations: dict[str, str],
    local_pin_tabs: list[str],
    local_group_sections: dict[str, str],
    pack: DanbooruBookmarkPack,
    *,
    include_default: bool = True,
    selected_groups: Iterable[str] | None = None,
    include_translations: bool = True,
    include_pin_tabs: bool = True,
    conflict_mode: str = "merge",
    translation_mode: str = "fill_missing",
) -> BookmarkImportPreview:
    """Compute a non-mutating preview of importing a bookmark pack into local state."""
    if conflict_mode not in _VALID_CONFLICT_MODES:
        raise BookmarkShareFormatError(f"Unsupported conflict_mode: {conflict_mode!r}")
    if translation_mode not in _VALID_TRANSLATION_MODES:
        raise BookmarkShareFormatError(f"Unsupported translation_mode: {translation_mode!r}")

    local_default, local_custom = _normalize_local_favorites(local_favorites)
    norm_local_trans = _normalize_translations(local_translations)
    norm_local_pins = _dedupe_terms(local_pin_tabs or [])
    norm_local_sections = _normalize_group_sections(local_group_sections)

    group_diffs: list[GroupImportDiff] = []
    imported_tags: set[str] = set()

    if include_default and pack.default_tags:
        local_default_set = set(local_default)
        added = [t for t in pack.default_tags if t not in local_default_set]
        skipped = [t for t in pack.default_tags if t in local_default_set]
        status = "merge" if local_default else "new"
        group_diffs.append(
            GroupImportDiff(
                source_name=DEFAULT_GROUP_KEY,
                target_name=DEFAULT_GROUP_KEY,
                is_default=True,
                status=status,
                added_tags=added,
                skipped_tags=skipped,
            )
        )
        imported_tags.update(pack.default_tags)

    if selected_groups is None:
        source_group_names = list(pack.custom_groups.keys())
    else:
        source_group_names = []
        seen_req: set[str] = set()
        for raw_name in selected_groups:
            name = canonicalize_term(raw_name)
            if name and name not in seen_req and name in pack.custom_groups:
                seen_req.add(name)
                source_group_names.append(name)

    occupied_names = set(local_custom.keys()) | {
        DEFAULT_GROUP_KEY,
        LEGACY_DEFAULT_GROUP_KEY,
        RESERVED_HISTORY_KEY,
    }

    for src_name in source_group_names:
        src_tags = list(pack.custom_groups[src_name])
        imported_tags.update(src_tags)
        if src_name not in local_custom:
            occupied_names.add(src_name)
            group_diffs.append(
                GroupImportDiff(
                    source_name=src_name,
                    target_name=src_name,
                    is_default=False,
                    status="new",
                    added_tags=src_tags,
                    skipped_tags=[],
                )
            )
        elif conflict_mode == "merge":
            existing_set = set(local_custom[src_name])
            added = [t for t in src_tags if t not in existing_set]
            skipped = [t for t in src_tags if t in existing_set]
            group_diffs.append(
                GroupImportDiff(
                    source_name=src_name,
                    target_name=src_name,
                    is_default=False,
                    status="merge",
                    added_tags=added,
                    skipped_tags=skipped,
                )
            )
        else:
            target_name = _resolve_unique_group_name(src_name, occupied_names)
            occupied_names.add(target_name)
            group_diffs.append(
                GroupImportDiff(
                    source_name=src_name,
                    target_name=target_name,
                    is_default=False,
                    status="rename",
                    added_tags=src_tags,
                    skipped_tags=[],
                )
            )

    added_translations: dict[str, str] = {}
    overwritten_translations: dict[str, str] = {}
    if include_translations:
        for origin, translated in pack.translations.items():
            if origin not in imported_tags:
                continue
            if origin not in norm_local_trans:
                added_translations[origin] = translated
            elif translation_mode == "overwrite" and norm_local_trans[origin] != translated:
                overwritten_translations[origin] = translated

    added_pin_tabs: list[str] = []
    skipped_pin_tabs: list[str] = []
    if include_pin_tabs:
        local_pin_set = set(norm_local_pins)
        for pin in pack.pin_tabs:
            if pin in local_pin_set:
                skipped_pin_tabs.append(pin)
            else:
                added_pin_tabs.append(pin)

    added_group_sections: dict[str, str] = {}
    for diff in group_diffs:
        if diff.is_default:
            continue
        section = pack.group_sections.get(diff.source_name)
        if section in VALID_GROUP_SECTIONS and diff.target_name not in norm_local_sections:
            added_group_sections[diff.target_name] = section

    return BookmarkImportPreview(
        pack=pack,
        group_diffs=group_diffs,
        added_tags_count=sum(len(d.added_tags) for d in group_diffs),
        skipped_tags_count=sum(len(d.skipped_tags) for d in group_diffs),
        new_groups_count=sum(1 for d in group_diffs if d.status == "new"),
        merged_groups_count=sum(1 for d in group_diffs if d.status == "merge"),
        renamed_groups_count=sum(1 for d in group_diffs if d.status == "rename"),
        added_translations=added_translations,
        overwritten_translations=overwritten_translations,
        added_pin_tabs=added_pin_tabs,
        skipped_pin_tabs=skipped_pin_tabs,
        added_group_sections=added_group_sections,
    )


def apply_import(
    local_favorites: dict[str, list[str]],
    local_translations: dict[str, str],
    local_pin_tabs: list[str],
    local_group_sections: dict[str, str],
    pack: DanbooruBookmarkPack,
    *,
    include_default: bool = True,
    selected_groups: Iterable[str] | None = None,
    include_translations: bool = True,
    include_pin_tabs: bool = True,
    conflict_mode: str = "merge",
    translation_mode: str = "fill_missing",
) -> BookmarkImportResult:
    """Apply a bookmark pack import and return normalized payloads ready to persist."""
    preview = preview_import(
        local_favorites,
        local_translations,
        local_pin_tabs,
        local_group_sections,
        pack,
        include_default=include_default,
        selected_groups=selected_groups,
        include_translations=include_translations,
        include_pin_tabs=include_pin_tabs,
        conflict_mode=conflict_mode,
        translation_mode=translation_mode,
    )

    local_default, local_custom = _normalize_local_favorites(local_favorites)
    favorites_payload: dict[str, list[str]] = {}
    if local_default:
        favorites_payload[DEFAULT_GROUP_KEY] = list(local_default)
    for group_name, tags in local_custom.items():
        favorites_payload[group_name] = list(tags)

    for diff in preview.group_diffs:
        bucket = favorites_payload.setdefault(diff.target_name, [])
        _extend_unique(bucket, diff.added_tags)

    translations = _normalize_translations(local_translations)
    translations.update(preview.added_translations)
    translations.update(preview.overwritten_translations)

    pin_tabs = _dedupe_terms(local_pin_tabs or [])
    _extend_unique(pin_tabs, preview.added_pin_tabs)

    group_sections = _normalize_group_sections(local_group_sections)
    group_sections.update(preview.added_group_sections)

    return BookmarkImportResult(
        favorites_payload=favorites_payload,
        translations=translations,
        pin_tabs=pin_tabs,
        group_sections=group_sections,
        preview=preview,
    )
