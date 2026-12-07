#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Derive single GitHub Release notes and ``update.json`` from ``docs/changelog*.md``.

``docs/changelog.md`` (zh_CN) and ``docs/changelog_en.md`` (en_US) are the sole
human-edited changelog sources. Separate ``docs/_github/release_notes*.md``
files MUST NOT exist. Stdlib-only so CI can run checks before installing deps.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
TAG_PREFIX = "pyapp-"
TAG_RE = re.compile(
    r"""^(?:pyapp-)?v?\d+(?:\.\d+)*
    (?:[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview|dev|post)[-_.]?\d*)?
    $""",
    re.IGNORECASE | re.VERBOSE,
)
PRE_TOKEN_RE = re.compile(r"(?:a|b|c|rc|alpha|beta|pre|preview|dev)[-_.]?\d*$", re.IGNORECASE)
VERSION_HEADING_RE = re.compile(
    r"^##\s+(?:acggr-py\s+)?`?v?(\d+(?:\.\d+)*(?:[-_.]?(?:a|b|c|rc|alpha|beta|pre|preview|dev|post)[-_.]?\d*)?)`?\s*$",
    re.IGNORECASE,
)
CORE_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ALLOWED_GITHUB_DOC_FILES = frozenset({"preset_stable.md", "preset_preview.md"})


def normalize_tag(tag: str) -> str:
    raw = str(tag or "").strip()
    if not raw or not TAG_RE.match(raw):
        raise SystemExit(f"invalid tag: {tag!r} (expected pyapp-vX.Y.Z[-pre])")
    return raw


def version_of(tag: str) -> str:
    raw = normalize_tag(tag)
    if raw.lower().startswith(TAG_PREFIX):
        raw = raw[len(TAG_PREFIX):]
    return raw.lstrip("vV")


def channel_of(tag: str) -> str:
    return "preview" if PRE_TOKEN_RE.search(version_of(tag)) else "stable"


def read_core_version(root: pathlib.Path = ROOT) -> str:
    var_file = root / "core" / "variables.py"
    if not var_file.is_file():
        return ""
    match = CORE_VERSION_RE.search(var_file.read_text(encoding="utf-8"))
    return match.group(1).strip() if match else ""


def parse_changelog_versions(markdown: str) -> list[str]:
    versions: list[str] = []
    for line in str(markdown or "").splitlines():
        match = VERSION_HEADING_RE.match(line.strip())
        if match:
            versions.append(match.group(1))
    return versions


def extract_changelog_section(markdown: str, version: str) -> str:
    """Extract the body under ``## `v<version>``` up to the next version, ``---``, or ``::: details``."""
    wanted = str(version or "").strip().lstrip("vV").lower()
    if not wanted:
        raise ValueError("target version cannot be empty")
    lines = str(markdown or "").splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        match = VERSION_HEADING_RE.match(line.strip())
        if match and match.group(1).lower() == wanted:
            start_idx = idx + 1
            break
    if start_idx is None:
        raise ValueError(f"version section v{version} not found")

    collected: list[str] = []
    for line in lines[start_idx:]:
        stripped = line.strip()
        if stripped.startswith("## ") or stripped == "---" or stripped.startswith("::: details"):
            break
        collected.append(line)

    body = "\n".join(collected).strip()
    if not body:
        raise ValueError(f"version section v{version} is empty")
    return body


def section_structure(section_md: str) -> tuple[int, int, list[tuple[str, int]]]:
    """Return ``(h3_count, intro_paragraphs, [(group_label, sub_bullet_count), ...])``."""
    h3_count = 0
    intro_paragraphs = 0
    in_paragraph = False
    in_fence = False
    seen_group = False
    groups: list[tuple[str, int]] = []

    for raw in str(section_md or "").splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            in_paragraph = False
            continue
        if in_fence or stripped.startswith("<!--"):
            continue
        if not stripped:
            in_paragraph = False
            continue
        if stripped.startswith("### "):
            h3_count += 1
            in_paragraph = False
            continue
        top_match = re.match(r"^[+-]\s+(.+)$", raw)
        if top_match:
            seen_group = True
            in_paragraph = False
            groups.append((top_match.group(1).strip(), 0))
            continue
        sub_match = re.match(r"^\s{2,}[+-]\s+(.+)$", raw)
        if sub_match and groups:
            label, count = groups[-1]
            groups[-1] = (label, count + 1)
            in_paragraph = False
            continue
        if not seen_group and not in_paragraph:
            intro_paragraphs += 1
            in_paragraph = True

    return h3_count, intro_paragraphs, groups


def verify_changelog_parity(
    root: pathlib.Path = ROOT,
    *,
    expected_version: str = "",
) -> list[str]:
    """Validate single-source changelog i18n rules; empty list means compliant."""
    errors: list[str] = []
    gh_docs = root / "docs" / "_github"
    if gh_docs.is_dir():
        for entry in sorted(gh_docs.iterdir()):
            if entry.is_file() and entry.name not in ALLOWED_GITHUB_DOC_FILES:
                errors.append(
                    f"forbidden file docs/_github/{entry.name}: release notes MUST NOT be stored "
                    "separately; edit docs/changelog.md and docs/changelog_en.md instead"
                )

    zh_path = root / "docs" / "changelog.md"
    en_path = root / "docs" / "changelog_en.md"
    if not zh_path.is_file():
        errors.append("missing docs/changelog.md")
    if not en_path.is_file():
        errors.append("missing docs/changelog_en.md")
    if errors:
        return errors

    zh_text = zh_path.read_text(encoding="utf-8")
    en_text = en_path.read_text(encoding="utf-8")
    if "[English](changelog_en.md)" not in zh_text:
        errors.append("docs/changelog.md: missing language link '[English](changelog_en.md)'")
    if "[简体中文](changelog.md)" not in en_text:
        errors.append("docs/changelog_en.md: missing language link '[简体中文](changelog.md)'")

    zh_vers = parse_changelog_versions(zh_text)
    en_vers = parse_changelog_versions(en_text)
    if not zh_vers:
        errors.append("docs/changelog.md: no '## `vX.Y.Z`' version heading found")
    if not en_vers:
        errors.append("docs/changelog_en.md: no '## `vX.Y.Z`' version heading found")
    if not zh_vers or not en_vers:
        return errors

    if [v.lower() for v in zh_vers] != [v.lower() for v in en_vers]:
        errors.append(
            f"changelog version list mismatch: docs/changelog.md={zh_vers} vs docs/changelog_en.md={en_vers}"
        )
        return errors

    core_ver = read_core_version(root)
    if expected_version:
        target_ver = version_of(expected_version)
        if target_ver.lower() not in {v.lower() for v in zh_vers}:
            errors.append(
                f"version v{target_ver} missing from docs/changelog.md and docs/changelog_en.md"
            )
            return errors
    else:
        target_ver = core_ver or zh_vers[0]
        if core_ver and zh_vers[0].lower() != core_ver.lower():
            errors.append(
                f"top changelog version v{zh_vers[0]} does not match core/variables.py __version__={core_ver!r}"
            )
            return errors

    zh_sec = extract_changelog_section(zh_text, target_ver)
    en_sec = extract_changelog_section(en_text, target_ver)
    if not CJK_RE.search(zh_sec):
        errors.append(f"docs/changelog.md: v{target_ver} section contains no Chinese text")

    in_comment = False
    for lineno, line in enumerate(en_text.splitlines(), start=1):
        stripped = line.strip()
        if "<!--" in stripped:
            if "-->" not in stripped.split("<!--", 1)[1]:
                in_comment = True
            continue
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        scrubbed = line.replace("[简体中文](changelog.md)", "")
        if CJK_RE.search(scrubbed):
            errors.append(
                f"docs/changelog_en.md:L{lineno} contains untranslated CJK text: {stripped!r}"
            )

    zh_h3, zh_intro, zh_groups = section_structure(zh_sec)
    en_h3, en_intro, en_groups = section_structure(en_sec)
    if zh_h3 != en_h3:
        errors.append(
            f"v{target_ver} '###' subheading count mismatch: docs/changelog.md={zh_h3} vs docs/changelog_en.md={en_h3}"
        )
    if zh_intro != en_intro:
        errors.append(
            f"v{target_ver} intro paragraph count mismatch: docs/changelog.md={zh_intro} vs docs/changelog_en.md={en_intro}"
        )
    if len(zh_groups) != len(en_groups):
        errors.append(
            f"v{target_ver} category group count mismatch: docs/changelog.md={len(zh_groups)} vs docs/changelog_en.md={len(en_groups)}"
        )
    else:
        for idx, ((zh_label, zh_cnt), (en_label, en_cnt)) in enumerate(zip(zh_groups, en_groups), start=1):
            if zh_cnt != en_cnt:
                errors.append(
                    f"v{target_ver} group #{idx} bullet count mismatch: "
                    f"docs/changelog.md ({zh_label!r}) has {zh_cnt} item(s), "
                    f"docs/changelog_en.md ({en_label!r}) has {en_cnt} item(s)"
                )

    return errors


def split_bilingual_preset(preset_text: str) -> tuple[str, str]:
    zh_lines: list[str] = []
    en_lines: list[str] = []
    for raw in str(preset_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if CJK_RE.search(line):
            zh_lines.append(line)
        else:
            en_lines.append(line)
    zh = "\n".join(zh_lines)
    en = "\n".join(en_lines)
    return (zh or en), (en or zh)


def _join_blocks(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if str(p or "").strip())


def compose_release_from_changelogs(
    tag: str,
    *,
    root: pathlib.Path = ROOT,
) -> tuple[str, dict[str, str]]:
    """Derive the single bilingual GitHub Release body and per-locale notes from ``docs/changelog*.md``."""
    errors = verify_changelog_parity(root, expected_version=tag)
    if errors:
        raise ValueError("\n".join(errors))

    ver = version_of(tag)
    preset_name = "preset_preview.md" if channel_of(tag) == "preview" else "preset_stable.md"
    preset_path = root / "docs" / "_github" / preset_name
    preset_raw = preset_path.read_text(encoding="utf-8") if preset_path.is_file() else ""
    zh_extra, en_extra = split_bilingual_preset(preset_raw)

    zh_sec = extract_changelog_section((root / "docs" / "changelog.md").read_text(encoding="utf-8"), ver)
    en_sec = extract_changelog_section((root / "docs" / "changelog_en.md").read_text(encoding="utf-8"), ver)

    en_note = _join_blocks(f"## acggr-py `v{ver}`", en_sec, en_extra)
    zh_note = _join_blocks(f"## acggr-py `v{ver}`", zh_sec, zh_extra)
    zh_release_block = _join_blocks(f"## acggr-py `v{ver}` (简体中文)", zh_sec, zh_extra)
    release_body = f"{en_note}\n\n{zh_release_block}\n"
    return release_body, {"en_US": en_note, "zh_CN": zh_note}


def read_body(args) -> str:
    if args.body_file:
        return pathlib.Path(args.body_file).read_text(encoding="utf-8")
    if args.body is not None:
        return args.body
    if args.body_stdin:
        return sys.stdin.read()
    return ""


def build_feed(
    tag: str,
    body: str,
    *,
    repo: str,
    published_at: str,
    notes_i18n: dict[str, str] | None = None,
) -> dict:
    version = version_of(tag)
    normalized_tag = normalize_tag(tag)
    clean_i18n: dict[str, str] = {}
    if notes_i18n:
        for code, text in notes_i18n.items():
            norm = str(code or "").strip().replace("-", "_")
            cleaned = str(text or "").strip()
            if norm and cleaned:
                clean_i18n[norm] = cleaned

    primary_notes = clean_i18n.get("en_US") if clean_i18n else body
    if primary_notes is None:
        primary_notes = next(iter(clean_i18n.values()), body)

    payload: dict = {
        "version": version,
        "channel": channel_of(tag),
        "published_at": published_at,
        "notes": primary_notes,
        "release_url": f"https://github.com/{repo}/releases/tag/{normalized_tag}",
    }
    if clean_i18n:
        payload["notes_i18n"] = clean_i18n
    return payload


def default_published_at() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_published_at(value: str) -> str:
    """ISO-8601 in, ``...Z`` out; empty means "now", junk is a hard error."""
    raw = str(value or "").strip()
    if not raw:
        return default_published_at()
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"invalid --published-at: {raw!r} (expected ISO-8601, e.g. 2026-11-30T12:00:00Z)")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify changelogs, compose release notes, and build update.json.")
    parser.add_argument("--verify-changelog", action="store_true", help="validate docs/changelog*.md 1:1 i18n parity")
    parser.add_argument("--compose-release-body", action="store_true", help="compose single GitHub Release body from docs/changelog*.md")
    parser.add_argument("--from-changelog", action="store_true", help="populate update.json notes + notes_i18n from docs/changelog*.md")
    parser.add_argument("--fallback-body-file", help="fallback release body file when backfilling historical tags")
    parser.add_argument("--root", default=str(ROOT), help="repository root directory")
    parser.add_argument("--tag", help="release tag, e.g. pyapp-v0.1.2 or pyapp-v0.1.2-beta")
    parser.add_argument("--body-file", help="file with explicit release body (markdown)")
    parser.add_argument("--body", help="explicit release body passed inline")
    parser.add_argument("--body-stdin", action="store_true", help="read explicit release body from stdin")
    parser.add_argument("--repo", default="jasoneri/acggr", help="owner/name for the release URL")
    parser.add_argument("--published-at", default="", help="ISO timestamp; defaults to now (UTC)")
    parser.add_argument("--output", help="output path (required unless --dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="print output instead of writing a file")
    args = parser.parse_args()

    repo_root = pathlib.Path(args.root).resolve()
    raw_tag = str(args.tag or "").strip()
    expected_tag = raw_tag if (raw_tag and TAG_RE.match(raw_tag)) else ""

    if args.verify_changelog:
        errors = verify_changelog_parity(repo_root, expected_version=expected_tag)
        if errors:
            for err in errors:
                print(f"FAIL changelog i18n: {err}", file=sys.stderr)
            return 1
        checked_ver = version_of(expected_tag) if expected_tag else read_core_version(repo_root)
        print(f"changelog i18n parity: ok (v{checked_ver})")
        return 0

    if not raw_tag:
        parser.error("--tag is required")

    if args.compose_release_body:
        try:
            composed, _ = compose_release_from_changelogs(raw_tag, root=repo_root)
        except ValueError as exc:
            print(f"FAIL compose release body:\n{exc}", file=sys.stderr)
            return 1
        if args.dry_run:
            sys.stdout.write(composed)
            return 0
        if not args.output:
            parser.error("--output is required unless --dry-run")
        out_path = pathlib.Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(composed, encoding="utf-8")
        print(f"composed release body {out_path} tag={raw_tag} chars={len(composed)}")
        return 0

    notes_i18n: dict[str, str] | None = None
    if args.from_changelog:
        try:
            _, notes_i18n = compose_release_from_changelogs(raw_tag, root=repo_root)
            body = notes_i18n["en_US"]
        except ValueError as exc:
            if args.fallback_body_file and pathlib.Path(args.fallback_body_file).is_file():
                print(f"warning: historical tag fallback ({exc})", file=sys.stderr)
                body = pathlib.Path(args.fallback_body_file).read_text(encoding="utf-8")
            else:
                print(f"FAIL feed changelog check:\n{exc}", file=sys.stderr)
                return 1
    else:
        body = read_body(args)
        if not body.strip():
            print("warning: release body is empty; the feed will carry no notes", file=sys.stderr)

    published_at = normalize_published_at(args.published_at)
    feed = build_feed(raw_tag, body, repo=args.repo, published_at=published_at, notes_i18n=notes_i18n)
    text = json.dumps(feed, ensure_ascii=False, indent=2) + "\n"

    if args.dry_run:
        sys.stdout.write(text)
        return 0
    if not args.output:
        parser.error("--output is required unless --dry-run")
    path = pathlib.Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"wrote {path} version={feed['version']} channel={feed['channel']} i18n={sorted((notes_i18n or {}).keys())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
