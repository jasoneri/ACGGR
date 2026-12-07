"""YAML filter rules parser and matcher for Pawchive posts and attachments.

- Pure stdlib + PyYAML; zero Qt, UI, or app dependencies.
- Invalid syntax or bad regexes return an error result rather than raising.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypeVar

import yaml

if TYPE_CHECKING:
    from core.website.pawchive.service import PawchiveAttachment, PawchivePost

T = TypeVar("T")

_SUPPORTED_ROOT_KEYS = frozenset({"TitleRe", "file", "keep"})


def _attachment_display_name(attachment: object) -> str:
    """Return ``name`` if present, otherwise the basename of ``attachment_path`` or ``path``."""
    name = str(getattr(attachment, "name", "") or "")
    if name:
        return name
    raw_path = str(
        getattr(attachment, "attachment_path", "") or getattr(attachment, "path", "") or ""
    )
    return PurePosixPath(raw_path).name if raw_path else ""


def _compile_regex(pattern: str, *, label: str) -> tuple[re.Pattern[str] | None, str | None]:
    """Compile a regex string, treating empty string as unset."""
    if pattern == "":
        return None, None
    try:
        return re.compile(pattern), None
    except re.error as exc:
        return None, f"Invalid regex for {label}: {exc}"


@dataclass(frozen=True, slots=True)
class PawchiveFilterRules:
    """Compiled Pawchive title and attachment filter rules."""

    keep: bool = False
    normal_title_re: re.Pattern[str] | None = None
    artist_title_res: dict[str, re.Pattern[str]] = field(default_factory=dict)
    file_re: re.Pattern[str] | None = None

    @classmethod
    def empty(cls) -> PawchiveFilterRules:
        """Return an inactive rules instance with default settings."""
        return cls()

    @property
    def is_active(self) -> bool:
        """Whether at least one title or file regex rule is configured."""
        return (
            self.normal_title_re is not None
            or bool(self.artist_title_res)
            or self.file_re is not None
        )

    @property
    def active_rule_count(self) -> int:
        """Total number of compiled title and file regex patterns."""
        return (
            (1 if self.normal_title_re is not None else 0)
            + len(self.artist_title_res)
            + (1 if self.file_re is not None else 0)
        )

    def matches_post_title(self, title: str, creator_name: str = "") -> bool:
        """Evaluate whether a post title passes ``TitleRe`` under ``keep`` semantics."""
        creator = str(creator_name or "")
        artist_re = self.artist_title_res.get(creator) if creator else None
        if self.normal_title_re is None and artist_re is None:
            return True
        text = str(title or "")
        normal_hit = (
            bool(self.normal_title_re.search(text))
            if self.normal_title_re is not None
            else False
        )
        artist_hit = bool(artist_re.search(text)) if artist_re is not None else False
        matched = normal_hit or artist_hit
        return matched if self.keep else not matched

    def matches_attachment_name(self, filename: str) -> bool:
        """Evaluate whether an attachment filename passes ``file`` under ``keep`` semantics."""
        if self.file_re is None:
            return True
        hit = bool(self.file_re.search(str(filename or "")))
        return hit if self.keep else not hit

    def filter_posts(
        self, posts: Sequence[PawchivePost], *, creator_name: str = ""
    ) -> list[PawchivePost]:
        """Filter ``PawchivePost`` items by title and attachment filename rules."""
        if not self.is_active:
            return list(posts)

        kept_posts: list[PawchivePost] = []
        for post in posts:
            effective_creator = creator_name or str(getattr(post, "creator_name", "") or "")
            if not self.matches_post_title(post.title, effective_creator):
                continue
            if self.file_re is None:
                kept_posts.append(post)
                continue

            had_attachments = post.file is not None or bool(post.attachments)
            kept_file: PawchiveAttachment | None = post.file
            if kept_file is not None and not self.matches_attachment_name(
                _attachment_display_name(kept_file)
            ):
                kept_file = None
            kept_attachments = [
                att
                for att in post.attachments
                if self.matches_attachment_name(_attachment_display_name(att))
            ]
            if had_attachments and kept_file is None and not kept_attachments:
                continue
            kept_posts.append(
                replace(post, file=kept_file, attachments=kept_attachments)
            )
        return kept_posts

    def filter_post_groups(
        self, groups: Sequence[T], *, creator_name: str = ""
    ) -> list[T]:
        """Filter post group dataclasses by title and attachment filename rules."""
        if not self.is_active:
            return list(groups)

        kept_groups: list[T] = []
        for group in groups:
            if not self.matches_post_title(getattr(group, "title", ""), creator_name):
                continue
            if self.file_re is None:
                kept_groups.append(group)
                continue

            original_items = tuple(getattr(group, "items", ()) or ())
            kept_items = tuple(
                item
                for item in original_items
                if self.matches_attachment_name(_attachment_display_name(item))
            )
            if original_items and not kept_items:
                continue
            kept_groups.append(
                replace(group, items=kept_items, count=len(kept_items))
            )
        return kept_groups


@dataclass(frozen=True, slots=True)
class PawchiveFilterParseResult:
    """Outcome of parsing raw YAML filter text."""

    rules: PawchiveFilterRules | None
    error: str | None = None


def parse_filter_rules(raw_text: str) -> PawchiveFilterParseResult:
    """Parse YAML filter configuration into ``PawchiveFilterRules`` without raising."""
    text = str(raw_text or "")
    if not text.strip():
        return PawchiveFilterParseResult(rules=PawchiveFilterRules.empty(), error=None)

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return PawchiveFilterParseResult(rules=None, error=f"Invalid YAML: {exc}")

    if data is None:
        return PawchiveFilterParseResult(rules=PawchiveFilterRules.empty(), error=None)

    if not isinstance(data, dict):
        return PawchiveFilterParseResult(
            rules=None,
            error=f"Filter rules root must be a YAML mapping, got {type(data).__name__}",
        )

    unknown_keys = set(data.keys()) - _SUPPORTED_ROOT_KEYS
    if unknown_keys:
        joined = ", ".join(sorted(str(k) for k in unknown_keys))
        return PawchiveFilterParseResult(
            rules=None,
            error=f"Unsupported filter key(s): {joined}",
        )

    keep = False
    if "keep" in data:
        raw_keep = data["keep"]
        if not isinstance(raw_keep, bool):
            return PawchiveFilterParseResult(
                rules=None,
                error=f"keep must be a boolean, got {type(raw_keep).__name__}",
            )
        keep = raw_keep

    file_re: re.Pattern[str] | None = None
    if "file" in data:
        raw_file = data["file"]
        if not isinstance(raw_file, str):
            return PawchiveFilterParseResult(
                rules=None,
                error=f"file must be a regex string, got {type(raw_file).__name__}",
            )
        file_re, err = _compile_regex(raw_file, label="file")
        if err is not None:
            return PawchiveFilterParseResult(rules=None, error=err)

    normal_title_re: re.Pattern[str] | None = None
    artist_title_res: dict[str, re.Pattern[str]] = {}
    if "TitleRe" in data:
        raw_title_re = data["TitleRe"]
        if not isinstance(raw_title_re, dict):
            return PawchiveFilterParseResult(
                rules=None,
                error=f"TitleRe must be a mapping, got {type(raw_title_re).__name__}",
            )
        for key, pattern in raw_title_re.items():
            if not isinstance(key, str) or not key.strip():
                return PawchiveFilterParseResult(
                    rules=None,
                    error="TitleRe keys must be non-empty strings",
                )
            if not isinstance(pattern, str):
                return PawchiveFilterParseResult(
                    rules=None,
                    error=f"TitleRe.{key} must be a regex string, got {type(pattern).__name__}",
                )
            compiled, err = _compile_regex(pattern, label=f"TitleRe.{key}")
            if err is not None:
                return PawchiveFilterParseResult(rules=None, error=err)
            if compiled is None:
                continue
            if key == "_normal":
                normal_title_re = compiled
            else:
                artist_title_res[key] = compiled

    rules = PawchiveFilterRules(
        keep=keep,
        normal_title_re=normal_title_re,
        artist_title_res=artist_title_res,
        file_re=file_re,
    )
    return PawchiveFilterParseResult(rules=rules, error=None)
