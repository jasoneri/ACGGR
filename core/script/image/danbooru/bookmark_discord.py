from __future__ import annotations

"""Discord Components V2 webhook upload and SSRF-guarded remote pack fetch.

Pure core module: never imports PySide6.QtWidgets, app, or ui.
"""

from dataclasses import dataclass
import ipaddress
import json
import re
from urllib.parse import urljoin, urlsplit

import httpx

from core import get_httpx_verify

from .bookmark_share import (
    DEFAULT_GROUP_KEY,
    DISCORD_INLINE_CODE_BUDGET,
    MAX_RAW_BYTES,
    BookmarkShareFormatError,
    BookmarkShareLimitError,
    BookmarkShareNetworkError,
    DanbooruBookmarkPack,
    decode_share_code,
    dumps_json,
    encode_share_code,
    extract_share_code,
    parse_bookmark_input,
)

DISCORD_COMPONENTS_V2_FLAG = 1 << 15
DISCORD_ACCENT_COLOR = 0x5865F2
DEFAULT_ATTACHMENT_FILENAME = "danbooru-bookmarks.acggr-bookmarks.json"

_DISCORD_WEBHOOK_HOSTS = frozenset({
    "discord.com",
    "discordapp.com",
    "ptb.discord.com",
    "canary.discord.com",
})
_DISCORD_WEBHOOK_PATH_RE = re.compile(r"^/api(?:/v\d+)?/webhooks/(\d+)/([A-Za-z0-9_.-]+)$")
_MASK_WEBHOOK_RE = re.compile(r"(/webhooks/\d+/)([^/?#\s]+)")
_DISCORD_SNOWFLAKE_RE = re.compile(r"^\d{15,22}$")
_DISCORD_MSG_URL_RE = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?:@me|\d+)/\d+/(\d{15,22})(?:[/?#].*)?$",
    re.IGNORECASE,
)
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_MAX_REDIRECTS = 3


@dataclass(slots=True)
class DiscordWebhookPublishResult:
    message_id: str
    channel_id: str
    attachment_url: str
    filename: str
    posted_at: str


def _extract_webhook_token(url: str) -> str:
    match = _MASK_WEBHOOK_RE.search(str(url or ""))
    return match.group(2) if match else ""


def _sanitize_error_detail(detail: str, secret_token: str) -> str:
    cleaned = _MASK_WEBHOOK_RE.sub(r"\1***", str(detail or ""))
    if secret_token:
        cleaned = cleaned.replace(secret_token, "***")
    return cleaned


def validate_discord_webhook_url(url: str) -> str:
    """Validate and normalize a Discord webhook URL, stripping query and fragment."""
    if not isinstance(url, str):
        raise BookmarkShareFormatError("Discord webhook URL must be a string")
    raw = url.strip()
    if not raw:
        raise BookmarkShareFormatError("Discord webhook URL is empty")

    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise BookmarkShareFormatError("Discord webhook URL must use https://")
    if parsed.username is not None or parsed.password is not None or parsed.port is not None:
        raise BookmarkShareFormatError("Discord webhook URL must not contain credentials or custom ports")

    host = (parsed.hostname or "").lower()
    if host not in _DISCORD_WEBHOOK_HOSTS:
        raise BookmarkShareFormatError("Discord webhook URL host is not an official Discord domain")

    path = parsed.path.rstrip("/")
    if not _DISCORD_WEBHOOK_PATH_RE.fullmatch(path):
        raise BookmarkShareFormatError("Discord webhook URL path must match /api/webhooks/<id>/<token>")

    return f"https://{host}{path}"


def mask_webhook_url(url: str) -> str:
    """Mask the secret token segment of a Discord webhook URL for logs and UI."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    masked_path = _MASK_WEBHOOK_RE.sub(r"\1***", parsed.path)
    if parsed.scheme and parsed.hostname:
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}{port}{masked_path}"
    return _MASK_WEBHOOK_RE.sub(r"\1***", raw)


def build_discord_v2_payload(
    pack: DanbooruBookmarkPack,
    *,
    filename: str = DEFAULT_ATTACHMENT_FILENAME,
) -> dict[str, object]:
    """Build a Discord Components V2 payload (flags=32768) with inline code and file."""
    safe_filename = str(filename or "").strip() or DEFAULT_ATTACHMENT_FILENAME
    heading = pack.title or "Danbooru Bookmarks"

    header_lines = [f"### {heading}"]
    if pack.note:
        header_lines.append(pack.note)
    stats = [
        f"Groups: **{pack.group_count}**",
        f"Tags: **{pack.total_tag_count}**",
    ]
    if pack.translations:
        stats.append(f"Translations: **{len(pack.translations)}**")
    if pack.pin_tabs:
        stats.append(f"Pin Tabs: **{len(pack.pin_tabs)}**")
    header_lines.append(" · ".join(stats))

    body_lines: list[str] = []
    if pack.default_tags:
        sample = ", ".join(pack.default_tags[:6])
        more = f" (+{len(pack.default_tags) - 6})" if len(pack.default_tags) > 6 else ""
        body_lines.append(f"- **{DEFAULT_GROUP_KEY}** ({len(pack.default_tags)}): `{sample}`{more}")
    for idx, (group_name, tags) in enumerate(pack.custom_groups.items()):
        if idx >= 8:
            body_lines.append(f"- ... and {len(pack.custom_groups) - 8} more group(s)")
            break
        sample = ", ".join(tags[:6])
        more = f" (+{len(tags) - 6})" if len(tags) > 6 else ""
        body_lines.append(
            f"- **{group_name}** ({len(tags)}): `{sample}`{more}" if tags else f"- **{group_name}** (0)"
        )

    code = encode_share_code(pack)
    if body_lines:
        body_lines.append("")
    if len(code) <= DISCORD_INLINE_CODE_BUDGET:
        body_lines.append("```")
        body_lines.append(code)
        body_lines.append("```")
    else:
        body_lines.append(
            "Share code omitted (exceeds inline budget). "
            "Import the attached `.acggr-bookmarks.json` file directly in Acggr."
        )

    container: dict[str, object] = {
        "type": 17,
        "accent_color": DISCORD_ACCENT_COLOR,
        "components": [
            {"type": 10, "content": "\n".join(header_lines)},
            {"type": 14, "divider": True, "spacing": 1},
            {"type": 10, "content": "\n".join(body_lines)},
            {"type": 14, "divider": True, "spacing": 1},
            {"type": 13, "file": {"url": f"attachment://{safe_filename}"}},
        ],
    }
    return {
        "flags": DISCORD_COMPONENTS_V2_FLAG,
        "components": [container],
        "attachments": [{"id": 0, "filename": safe_filename}],
    }


def extract_discord_message_id(ref: str) -> str | None:
    """Extract a Discord message snowflake from a message ID or channel message URL."""
    if not isinstance(ref, str):
        return None
    raw = ref.strip()
    if not raw:
        return None
    if _DISCORD_SNOWFLAKE_RE.fullmatch(raw):
        return raw
    match = _DISCORD_MSG_URL_RE.fullmatch(raw)
    return match.group(1) if match else None


def _extract_attachment_url_from_components(components: object) -> str:
    if not isinstance(components, list):
        return ""
    for comp in components:
        if not isinstance(comp, dict):
            continue
        if comp.get("type") == 13:
            file_obj = comp.get("file")
            if isinstance(file_obj, dict):
                url = str(file_obj.get("url") or "").strip()
                if url:
                    return url
        nested = _extract_attachment_url_from_components(comp.get("components"))
        if nested:
            return nested
    return ""


def _extract_attachment_url_from_message(body: dict[str, object]) -> str:
    comp_url = _extract_attachment_url_from_components(body.get("components"))
    if comp_url:
        return comp_url
    attachments = body.get("attachments")
    if isinstance(attachments, list):
        for att in attachments:
            if isinstance(att, dict):
                url = str(att.get("url") or "").strip()
                if url:
                    return url
    return ""


def _extract_share_code_from_components(components: object) -> str | None:
    if not isinstance(components, list):
        return None
    for comp in components:
        if not isinstance(comp, dict):
            continue
        content = comp.get("content")
        if isinstance(content, str):
            code = extract_share_code(content)
            if code:
                return code
        nested = _extract_share_code_from_components(comp.get("components"))
        if nested:
            return nested
    return None


def _extract_share_code_from_message(body: dict[str, object]) -> str | None:
    top_content = body.get("content")
    if isinstance(top_content, str):
        code = extract_share_code(top_content)
        if code:
            return code
    return _extract_share_code_from_components(body.get("components"))


def _build_async_client(
    *,
    timeout: float,
    proxy: str | None,
    transport: httpx.AsyncBaseTransport | None,
) -> httpx.AsyncClient:
    if transport is not None:
        return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False)
    kwargs: dict[str, object] = {
        "verify": get_httpx_verify(),
        "timeout": timeout,
        "follow_redirects": False,
    }
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.AsyncClient(**kwargs)


async def upload_pack_to_discord_webhook(
    webhook_url: str,
    pack: DanbooruBookmarkPack,
    *,
    timeout: float = 30.0,
    proxy: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> DiscordWebhookPublishResult:
    """Publish a bookmark pack to a Discord webhook using Components V2 + file attachment."""
    clean_url = validate_discord_webhook_url(webhook_url)
    masked_url = mask_webhook_url(clean_url)
    secret_token = _extract_webhook_token(clean_url)

    filename = DEFAULT_ATTACHMENT_FILENAME
    json_bytes = dumps_json(pack, indent=2).encode("utf-8")
    payload = build_discord_v2_payload(pack, filename=filename)
    endpoint = f"{clean_url}?wait=true&with_components=true"

    try:
        async with _build_async_client(timeout=timeout, proxy=proxy, transport=transport) as client:
            response = await client.post(
                endpoint,
                data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                files={"files[0]": (filename, json_bytes, "application/json; charset=utf-8")},
            )
    except httpx.HTTPError as exc:
        detail = _sanitize_error_detail(f"{type(exc).__name__}: {exc}", secret_token)
        raise BookmarkShareNetworkError(f"Discord webhook upload failed ({masked_url}): {detail}") from exc

    if response.status_code >= 400:
        detail = _sanitize_error_detail((response.text or "")[:300], secret_token)
        raise BookmarkShareNetworkError(
            f"Discord webhook returned HTTP {response.status_code} ({masked_url}): {detail}"
        )

    try:
        body = response.json()
    except ValueError as exc:
        raise BookmarkShareNetworkError(
            f"Discord webhook returned invalid JSON ({masked_url})"
        ) from exc

    if not isinstance(body, dict):
        raise BookmarkShareNetworkError(f"Discord webhook returned unexpected payload ({masked_url})")

    attachment_url = _extract_attachment_url_from_message(body)

    return DiscordWebhookPublishResult(
        message_id=str(body.get("id") or ""),
        channel_id=str(body.get("channel_id") or ""),
        attachment_url=attachment_url,
        filename=filename,
        posted_at=str(body.get("timestamp") or ""),
    )


async def fetch_pack_from_discord_webhook_message(
    webhook_url: str,
    message_ref: str,
    *,
    timeout: float = 20.0,
    proxy: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_private: bool = False,
) -> DanbooruBookmarkPack:
    """Fetch a bookmark pack from a Discord webhook message ID or message link."""
    clean_url = validate_discord_webhook_url(webhook_url)
    masked_url = mask_webhook_url(clean_url)
    secret_token = _extract_webhook_token(clean_url)
    message_id = extract_discord_message_id(message_ref)
    if not message_id:
        raise BookmarkShareFormatError("Invalid Discord message ID or message link")

    endpoint = f"{clean_url}/messages/{message_id}"
    try:
        async with _build_async_client(timeout=timeout, proxy=proxy, transport=transport) as client:
            response = await client.get(endpoint)
    except httpx.HTTPError as exc:
        detail = _sanitize_error_detail(f"{type(exc).__name__}: {exc}", secret_token)
        raise BookmarkShareNetworkError(
            f"Discord webhook fetch failed ({masked_url}): {detail}"
        ) from exc

    if response.status_code >= 400:
        detail = _sanitize_error_detail((response.text or "")[:300], secret_token)
        raise BookmarkShareNetworkError(
            f"Discord webhook returned HTTP {response.status_code} ({masked_url}): {detail}"
        )

    try:
        body = response.json()
    except ValueError as exc:
        raise BookmarkShareNetworkError(
            f"Discord webhook returned invalid JSON ({masked_url})"
        ) from exc

    if not isinstance(body, dict):
        raise BookmarkShareNetworkError(
            f"Discord webhook returned unexpected payload ({masked_url})"
        )

    attachment_url = _extract_attachment_url_from_message(body)
    if attachment_url:
        return await fetch_pack_from_url(
            attachment_url,
            timeout=timeout,
            proxy=proxy,
            transport=transport,
            allow_private=allow_private,
        )

    inline_code = _extract_share_code_from_message(body)
    if inline_code:
        return decode_share_code(inline_code)

    raise BookmarkShareFormatError(
        "Discord message does not contain a bookmark attachment or share code"
    )


def validate_remote_pack_url(url: str, *, allow_private: bool = False) -> str:
    """Validate a remote bookmark pack URL with SSRF restrictions on private hosts."""
    if not isinstance(url, str):
        raise BookmarkShareFormatError("Remote pack URL must be a string")
    raw = url.strip()
    if not raw:
        raise BookmarkShareFormatError("Remote pack URL is empty")

    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise BookmarkShareFormatError("Remote pack URL must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise BookmarkShareFormatError("Remote pack URL must not contain credentials")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise BookmarkShareFormatError("Remote pack URL must include a host")

    if not allow_private:
        if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
            raise BookmarkShareFormatError(f"Remote pack host is blocked: {host}")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or not ip.is_global
        ):
            raise BookmarkShareFormatError(f"Remote pack IP address is not public: {host}")

    return raw


async def fetch_pack_from_url(
    url: str,
    *,
    timeout: float = 20.0,
    proxy: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_private: bool = False,
) -> DanbooruBookmarkPack:
    """Fetch and parse a bookmark pack from an HTTPS URL within MAX_RAW_BYTES."""
    current_url = validate_remote_pack_url(url, allow_private=allow_private)

    try:
        async with _build_async_client(timeout=timeout, proxy=proxy, transport=transport) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                async with client.stream("GET", current_url) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location", "").strip()
                        if not location:
                            raise BookmarkShareNetworkError("Remote pack redirect missing Location header")
                        current_url = validate_remote_pack_url(
                            urljoin(current_url, location),
                            allow_private=allow_private,
                        )
                        continue

                    if response.status_code >= 400:
                        raise BookmarkShareNetworkError(
                            f"Remote pack fetch failed with HTTP {response.status_code}"
                        )

                    content_length = response.headers.get("content-length")
                    if content_length is not None:
                        try:
                            declared = int(content_length)
                        except ValueError:
                            declared = 0
                        if declared > MAX_RAW_BYTES:
                            raise BookmarkShareLimitError(
                                f"Remote pack exceeds {MAX_RAW_BYTES} bytes"
                            )

                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > MAX_RAW_BYTES:
                            raise BookmarkShareLimitError(
                                f"Remote pack exceeds {MAX_RAW_BYTES} bytes"
                            )

                    try:
                        text = bytes(buf).decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise BookmarkShareFormatError("Remote pack response is not valid UTF-8") from exc
                    return parse_bookmark_input(text)

            raise BookmarkShareNetworkError("Remote pack fetch exceeded maximum redirects")
    except httpx.HTTPError as exc:
        raise BookmarkShareNetworkError(f"Remote pack fetch failed: {type(exc).__name__}: {exc}") from exc
