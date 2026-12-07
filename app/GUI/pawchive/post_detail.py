"""Pawchive post detail flyout: compact HTML sanitizer and paginated comments view.

Keeps post detail text clean (strips stacked empty spacer paragraphs and overrides
Qt QTextDocument's huge default `<p>` margins) and hosts non-intrusive, lazy-loaded,
paginated comments behind a two-tab `SegmentedWidget` (`Post` / `Comments`).
"""

from __future__ import annotations

import html
import math
import re
import typing as t

from PySide6.QtCore import Qt, Signal, qtTrId
from PySide6.QtWidgets import (
    QHBoxLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon as FIF,
    FlyoutViewBase,
    SegmentedWidget,
    TextBrowser,
    TransparentPushButton,
    TransparentToolButton,
    themeColor,
)

from ui.core.theme import CustTheme, theme_mgr

from .style import PawchiveUiPalette

COMMENTS_PAGE_SIZE = 5

#: All i18n keys referenced via ``_tr_or`` in this module.
#: Required so ``res/i18n/build.py --check`` AST scanner recognizes every key.
_POST_DETAIL_I18N_KEYS = (
    "pawchive.grid.post_meta",
    "pawchive.post.comments_edited",
    "pawchive.post.comments_empty",
    "pawchive.post.comments_error",
    "pawchive.post.comments_loading",
    "pawchive.post.comments_page",
    "pawchive.post.comments_reply",
    "pawchive.post.comments_retry",
    "pawchive.post.no_content",
    "pawchive.post.tab_body",
    "pawchive.post.tab_comments",
    "pawchive.post.tab_comments_count",
    "pawchive.post.tags",
)

_HTML_TAG_RE = re.compile(
    r"</?(?:p|br|a|div|ul|ol|li|h[1-6]|blockquote|hr|strong|em|b|i|span|img)\b[^>]*>",
    re.IGNORECASE,
)

_BLANK_ATOM = (
    r"(?:\s|&nbsp;|&#160;|&#x0*a0;|\u00a0|\u200b|<br\s*/?>)"
)
_BLANK_UNIT = (
    rf"(?:{_BLANK_ATOM}|<span\b[^>]*>{_BLANK_ATOM}*</span>)"
)
_EMPTY_BLOCK_PATTERN = (
    rf"(?:<p\b[^>]*>{_BLANK_UNIT}*</p>|<div\b[^>]*>{_BLANK_UNIT}*</div>)"
)

_LEADING_SPACER_RE = re.compile(
    rf"^(?:{_BLANK_ATOM}|{_EMPTY_BLOCK_PATTERN})+",
    re.IGNORECASE,
)
_TRAILING_SPACER_RE = re.compile(
    rf"(?:{_BLANK_ATOM}|{_EMPTY_BLOCK_PATTERN})+$",
    re.IGNORECASE,
)
_EMPTY_BLOCK_RUN_RE = re.compile(
    rf"(?:{_EMPTY_BLOCK_PATTERN}\s*)+",
    re.IGNORECASE,
)
_OPEN_BLOCK_BR_RE = re.compile(
    r"(<(?:p|div)\b[^>]*>)(?:\s|<br\s*/?>)+",
    re.IGNORECASE,
)
_CLOSE_BLOCK_BR_RE = re.compile(
    r"(?:\s|<br\s*/?>)+(</(?:p|div)>)",
    re.IGNORECASE,
)
_MULTI_BR_RE = re.compile(
    r"(?:<br\s*/?>\s*){3,}",
    re.IGNORECASE,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_PRESERVE_TAG_RE = re.compile(r"<(?:a|img)\b", re.IGNORECASE)
_INVISIBLE_TEXT_RE = re.compile(r"(?:\s|&nbsp;|&#160;|&#x0*a0;|\u00a0|\u200b)+", re.IGNORECASE)
_TIMESTAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})")


def _tr_or(key: str, fallback: str) -> str:
    """Resolve ``qtTrId(key)``, falling back when translations are not loaded."""
    text = qtTrId(key)
    return fallback if text == key else text


def _is_dark_theme() -> bool:
    try:
        return theme_mgr.get_theme() == CustTheme.DARK
    except Exception:  # noqa: BLE001
        return False


def _current_accent_color(is_dark: bool) -> str:
    try:
        color = themeColor()
        if color is not None and color.isValid():
            return color.name()
    except Exception:  # noqa: BLE001
        pass
    return "#60cdff" if is_dark else "#0067c0"


def sanitize_post_html(raw: str) -> str:
    """Normalize plain text or HTML post content for compact Qt TextBrowser display."""
    if not isinstance(raw, str) or not raw:
        return ""

    text = raw.replace("\r\n", "\n").replace("\r", "\n")

    if not _HTML_TAG_RE.search(text):
        lines = text.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            return ""
        normalized = "\n".join(lines)
        normalized = re.sub(r"(?:\n[ \t]*){3,}", "\n\n", normalized)
        return html.escape(normalized).replace("\n", "<br>")

    # Strip all leading/trailing empty spacer blocks and standalone <br> tags.
    cleaned = _LEADING_SPACER_RE.sub("", text)
    cleaned = _TRAILING_SPACER_RE.sub("", cleaned)

    # Collapse any consecutive run of empty spacer blocks inside content into one compact gap.
    cleaned = _EMPTY_BLOCK_RUN_RE.sub('<div class="post-gap">&nbsp;</div>', cleaned)

    # Strip leading/trailing <br> immediately inside <p> / <div> open/close tags.
    cleaned = _OPEN_BLOCK_BR_RE.sub(r"\1", cleaned)
    cleaned = _CLOSE_BLOCK_BR_RE.sub(r"\1", cleaned)

    # Collapse 3+ consecutive <br> tags to at most 2.
    cleaned = _MULTI_BR_RE.sub("<br><br>", cleaned)
    cleaned = cleaned.strip()

    if not cleaned:
        return ""

    # Treat tag-only empty payloads (e.g. '<p></p>', '<p>&nbsp;</p>') as empty unless they hold <a>/<img>.
    plain = _INVISIBLE_TEXT_RE.sub("", _ANY_TAG_RE.sub("", cleaned))
    if not plain and not _PRESERVE_TAG_RE.search(cleaned):
        return ""

    return cleaned


def build_detail_document_css(*, is_dark: bool, accent: str = "") -> str:
    """Compact Qt QTextDocument stylesheet overriding huge default `<p>` margins."""
    link_color = accent or _current_accent_color(is_dark)
    return (
        "body { margin: 0; line-height: 1.38; }\n"
        "p { margin: 0 0 4px 0; }\n"
        "h1, h2, h3, h4 { margin: 4px 0 4px 0; }\n"
        "ul, ol { margin: 2px 0 4px 0; padding-left: 18px; }\n"
        "li { margin: 1px 0; }\n"
        "li p { margin: 0; }\n"
        "blockquote { margin: 4px 0; padding-left: 8px; }\n"
        "hr { margin: 6px 0; }\n"
        ".post-gap { margin: 2px 0; font-size: 3px; line-height: 3px; }\n"
        f"a {{ color: {link_color}; }}\n"
    )


def build_post_detail_html(
    group: t.Any,
    *,
    muted_color: str = "",
    accent_color: str = "",
) -> str:
    """Build compact HTML for a post group's detail view."""
    _ = accent_color
    items = list(getattr(group, "items", None) or ())
    post = getattr(items[0], "post", None) if items else None
    raw = dict(getattr(post, "raw", None) or {})

    body_html = ""
    for key in ("content", "description", "body", "text"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            sanitized = sanitize_post_html(value)
            if sanitized:
                body_html = sanitized
                break

    title = str(getattr(post, "title", "") or getattr(group, "title", "") or "")
    muted = muted_color or PawchiveUiPalette.current().muted_text
    parts: list[str] = []

    if title:
        parts.append(f'<h3 style="margin:0 0 3px 0;">{html.escape(title)}</h3>')

    meta_text = _tr_or("pawchive.grid.post_meta", "{published} · {count}").format(
        published=getattr(group, "published", "") or "-",
        count=getattr(group, "count", 0),
    )
    parts.append(f'<p style="margin:0 0 5px 0; color:{muted};">{html.escape(meta_text)}</p>')

    tags = str(getattr(post, "tags", "") or "").strip()
    if tags:
        tags_label = _tr_or("pawchive.post.tags", "Tags")
        parts.append(
            f'<p style="margin:0 0 6px 0;"><b>{html.escape(tags_label)}:</b> '
            f"{html.escape(tags)}</p>"
        )

    if body_html:
        parts.append(f"<div>{body_html}</div>")
    else:
        no_content = _tr_or("pawchive.post.no_content", "No text content")
        parts.append(f'<p style="margin:0; color:{muted};">{html.escape(no_content)}</p>')

    return "".join(parts)


def paginate_comments(
    comments: t.Sequence[t.Any],
    page: int,
    page_size: int = COMMENTS_PAGE_SIZE,
) -> tuple[list[t.Any], int, int]:
    """Slice ``comments`` for a 1-based page number.

    Returns ``(slice_items, clamped_1_based_page, total_pages)``.
    When ``comments`` is empty, returns ``([], 0, 0)``.
    """
    items = list(comments or ())
    total = len(items)
    if total == 0:
        return ([], 0, 0)
    size = max(1, int(page_size))
    total_pages = max(1, math.ceil(total / size))
    clamped = max(1, min(int(page), total_pages))
    start = (clamped - 1) * size
    return (items[start : start + size], clamped, total_pages)


def format_comment_timestamp(published: str) -> str:
    """Format ISO-8601 comment timestamps into compact ``YYYY-MM-DD HH:MM``."""
    raw = str(published or "").strip()
    if not raw:
        return ""
    match = _TIMESTAMP_RE.match(raw)
    if match is not None:
        return f"{match.group(1)} {match.group(2)}"
    return raw


def sanitize_comment_text(text: str) -> str:
    """Normalize and HTML-escape comment body text for safe compact display."""
    if not isinstance(text, str) or not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    collapsed = re.sub(r"(?:\n[ \t]*){3,}", "\n\n", "\n".join(lines))
    return html.escape(collapsed).replace("\n", "<br>")


def build_comments_page_html(
    comments_slice: t.Sequence[t.Any],
    *,
    is_dark: bool = False,
    muted_color: str = "",
    divider_color: str = "",
    accent_color: str = "",
    reply_text: str = "",
    edited_text: str = "",
) -> str:
    """Render a single page of comments into compact, understated HTML."""
    _ = accent_color
    palette = PawchiveUiPalette.current()
    muted = muted_color or palette.muted_text
    divider = divider_color or ("#3a3a40" if is_dark else "#e4e4e7")
    reply_label = reply_text or _tr_or("pawchive.post.comments_reply", "Reply")
    edited_label = edited_text or _tr_or("pawchive.post.comments_edited", "Edited")

    items = list(comments_slice or ())
    if not items:
        return ""

    blocks: list[str] = []
    last_idx = len(items) - 1
    for idx, item in enumerate(items):
        author = (
            getattr(item, "display_author", None)
            or getattr(item, "commenter_name", None)
            or getattr(item, "commenter_id", None)
            or "Anonymous"
        )
        content_raw = getattr(item, "display_content", None)
        if content_raw is None:
            content_raw = getattr(item, "content", "")
        published = format_comment_timestamp(str(getattr(item, "published", "") or ""))
        parent_id = getattr(item, "parent_id", None)
        is_edited = bool(getattr(item, "is_edited", False))

        meta_parts: list[str] = [f"<b>{html.escape(str(author))}</b>"]
        if published:
            meta_parts.append(
                f'<span style="color:{muted}; font-size:11px;">{html.escape(published)}</span>'
            )
        if parent_id:
            meta_parts.append(
                f'<span style="color:{muted}; font-size:11px;">↩ {html.escape(reply_label)}</span>'
            )
        if is_edited:
            meta_parts.append(
                f'<span style="color:{muted}; font-size:11px;">({html.escape(edited_label)})</span>'
            )

        body_html = sanitize_comment_text(str(content_raw or ""))
        header_html = " &nbsp; ".join(meta_parts)
        blocks.append(
            f'<div style="margin:0;">'
            f'<p style="margin:0;">{header_html}</p>'
            f'<p style="margin:2px 0 0 0;">{body_html}</p>'
            f"</div>"
        )
        if idx < last_idx:
            blocks.append(
                '<table width="100%" cellspacing="0" cellpadding="0" '
                'style="margin:6px 0;"><tr>'
                f'<td height="1" style="background-color:{divider}; '
                'font-size:1px; line-height:1px;"></td>'
                "</tr></table>"
            )

    return "".join(blocks)


class PawchivePostDetailView(FlyoutViewBase):
    """Reusable post detail flyout with compact Post body and paginated Comments tab."""

    comments_requested = Signal(object)
    comments_retry_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._post_key: tuple[str, str, str] | None = None
        self._post_html: str = ""
        self._comments_state: str = "idle"
        self._comments: list[t.Any] = []
        self._comments_page: int = 1
        self._comments_error: str = ""
        self._suppress_segment_signal: bool = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        self.segment = SegmentedWidget(self)
        self.segment.addItem(
            "post",
            _tr_or("pawchive.post.tab_body", "Post"),
        )
        self.segment.addItem(
            "comments",
            _tr_or("pawchive.post.tab_comments", "Comments"),
        )
        self.segment.currentItemChanged.connect(self._on_segment_changed)
        layout.addWidget(self.segment)

        self.pages = QStackedWidget(self)
        layout.addWidget(self.pages)

        self.browser = TextBrowser(self.pages)
        self.browser.setReadOnly(True)
        self.browser.setOpenExternalLinks(True)
        self.browser.setMinimumWidth(400)
        self.browser.setMinimumHeight(220)
        self.browser.setMaximumHeight(320)
        self.pages.addWidget(self.browser)

        self.comments_page = QWidget(self.pages)
        comments_layout = QVBoxLayout(self.comments_page)
        comments_layout.setContentsMargins(0, 0, 0, 0)
        comments_layout.setSpacing(6)

        self.comments_browser = TextBrowser(self.comments_page)
        self.comments_browser.setReadOnly(True)
        self.comments_browser.setOpenExternalLinks(True)
        self.comments_browser.setMinimumWidth(400)
        self.comments_browser.setMinimumHeight(220)
        self.comments_browser.setMaximumHeight(320)
        comments_layout.addWidget(self.comments_browser)

        self.comments_footer = QWidget(self.comments_page)
        footer_layout = QHBoxLayout(self.comments_footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(6)
        footer_layout.addStretch(1)

        self.prev_page_btn = TransparentToolButton(FIF.LEFT_ARROW, self.comments_footer)
        self.prev_page_btn.setFixedSize(26, 26)
        self.prev_page_btn.clicked.connect(self._on_prev_page)
        footer_layout.addWidget(self.prev_page_btn)

        self.page_label = CaptionLabel("", self.comments_footer)
        self.page_label.setAlignment(Qt.AlignCenter)
        footer_layout.addWidget(self.page_label)

        self.next_page_btn = TransparentToolButton(FIF.RIGHT_ARROW, self.comments_footer)
        self.next_page_btn.setFixedSize(26, 26)
        self.next_page_btn.clicked.connect(self._on_next_page)
        footer_layout.addWidget(self.next_page_btn)

        self.retry_btn = TransparentPushButton(
            _tr_or("pawchive.post.comments_retry", "Retry"),
            self.comments_footer,
        )
        self.retry_btn.clicked.connect(self._on_retry_clicked)
        self.retry_btn.hide()
        footer_layout.addWidget(self.retry_btn)

        footer_layout.addStretch(1)
        self.comments_footer.hide()
        comments_layout.addWidget(self.comments_footer)

        self.pages.addWidget(self.comments_page)

        self._select_tab_silently("post")
        self.apply_theme()

    # ---- Public API ----
    def set_text(self, text: str) -> None:
        """Backwards-compatible entry point: update post HTML and reset scroll."""
        self._post_html = text or ""
        self.browser.setHtml(self._post_html)
        self._reset_scroll(self.browser)

    def set_post(
        self,
        post_key: tuple[str, str, str],
        post_html: str,
        *,
        cached_comments: list | None = None,
    ) -> None:
        """Bind a post to the flyout, defaulting to the Post tab."""
        self._post_key = post_key
        self._select_tab_silently("post")
        self.set_text(post_html)

        if cached_comments is not None:
            self._comments = list(cached_comments)
            self._comments_state = "loaded"
            self._comments_error = ""
            self._update_comments_tab_label(len(self._comments))
            self.set_comments_page(1)
        else:
            self._comments = []
            self._comments_state = "idle"
            self._comments_page = 1
            self._comments_error = ""
            self._update_comments_tab_label(0)
            self.comments_browser.setHtml("")
            self._reset_scroll(self.comments_browser)
            self.comments_footer.hide()

    def set_comments_loading(self) -> None:
        self._comments_state = "loading"
        self._comments_error = ""
        self._render_comments_loading()

    def set_comments(self, comments: t.Sequence[t.Any]) -> None:
        self._comments = list(comments or ())
        self._comments_state = "loaded"
        self._comments_error = ""
        self._update_comments_tab_label(len(self._comments))
        self.set_comments_page(1)

    def set_comments_error(self, message: str) -> None:
        self._comments_state = "error"
        self._comments_error = str(message or "")
        self._render_comments_error()

    def set_comments_page(self, page: int) -> None:
        page_items, clamped_page, total_pages = paginate_comments(
            self._comments, page, COMMENTS_PAGE_SIZE
        )
        if total_pages == 0:
            self._comments_page = 1
            muted = PawchiveUiPalette.current().muted_text
            empty_text = _tr_or("pawchive.post.comments_empty", "No comments")
            self.comments_browser.setHtml(
                f'<p style="margin:0; color:{muted};">{html.escape(empty_text)}</p>'
            )
            self._reset_scroll(self.comments_browser)
            self.comments_footer.hide()
            return

        self._comments_page = clamped_page
        is_dark = _is_dark_theme()
        palette = PawchiveUiPalette.current()
        accent = _current_accent_color(is_dark)
        self.comments_browser.setHtml(
            build_comments_page_html(
                page_items,
                is_dark=is_dark,
                muted_color=palette.muted_text,
                accent_color=accent,
            )
        )
        self._reset_scroll(self.comments_browser)

        if total_pages > 1:
            self.prev_page_btn.setVisible(True)
            self.page_label.setVisible(True)
            self.next_page_btn.setVisible(True)
            self.retry_btn.setVisible(False)
            self.page_label.setText(
                _tr_or("pawchive.post.comments_page", "{current} / {total}").format(
                    current=clamped_page, total=total_pages
                )
            )
            self.prev_page_btn.setEnabled(clamped_page > 1)
            self.next_page_btn.setEnabled(clamped_page < total_pages)
            self.comments_footer.setVisible(True)
        else:
            self.comments_footer.hide()

    def apply_theme(self) -> None:
        is_dark = _is_dark_theme()
        accent = _current_accent_color(is_dark)
        css = build_detail_document_css(is_dark=is_dark, accent=accent)
        self.browser.document().setDefaultStyleSheet(css)
        self.comments_browser.document().setDefaultStyleSheet(css)

        if self._post_html:
            pos = self.browser.verticalScrollBar().value()
            self.browser.setHtml(self._post_html)
            self.browser.verticalScrollBar().setValue(pos)

        if self._comments_state == "loading":
            self._render_comments_loading()
        elif self._comments_state == "error":
            self._render_comments_error()
        elif self._comments_state == "loaded":
            pos = self.comments_browser.verticalScrollBar().value()
            self.set_comments_page(self._comments_page)
            self.comments_browser.verticalScrollBar().setValue(pos)

    # ---- Internal helpers ----
    def _select_tab_silently(self, route_key: str) -> None:
        self._suppress_segment_signal = True
        try:
            self.segment.setCurrentItem(route_key)
        finally:
            self._suppress_segment_signal = False
        self.pages.setCurrentIndex(0 if route_key == "post" else 1)

    def _on_segment_changed(self, route_key: str) -> None:
        if self._suppress_segment_signal:
            return
        self._on_tab_selected(route_key)

    def _on_tab_selected(self, route_key: str) -> None:
        if route_key == "post":
            self.pages.setCurrentIndex(0)
            return
        self.pages.setCurrentIndex(1)
        if self._comments_state == "idle" and self._post_key is not None:
            self.comments_requested.emit(self._post_key)

    def _on_prev_page(self) -> None:
        if self._comments_page > 1:
            self.set_comments_page(self._comments_page - 1)

    def _on_next_page(self) -> None:
        self.set_comments_page(self._comments_page + 1)

    def _on_retry_clicked(self) -> None:
        if self._post_key is not None:
            self.comments_retry_requested.emit(self._post_key)

    def _update_comments_tab_label(self, count: int) -> None:
        if count > 0:
            label = _tr_or("pawchive.post.tab_comments_count", "Comments ({count})").format(
                count=count
            )
        else:
            label = _tr_or("pawchive.post.tab_comments", "Comments")
        self.segment.setItemText("comments", label)

    def _render_comments_loading(self) -> None:
        muted = PawchiveUiPalette.current().muted_text
        loading_text = _tr_or("pawchive.post.comments_loading", "Loading comments…")
        self.comments_browser.setHtml(
            f'<p style="margin:0; color:{muted};">{html.escape(loading_text)}</p>'
        )
        self._reset_scroll(self.comments_browser)
        self.comments_footer.hide()

    def _render_comments_error(self) -> None:
        muted = PawchiveUiPalette.current().muted_text
        error_text = _tr_or("pawchive.post.comments_error", "Failed to load comments: {error}").format(
            error=self._comments_error
        )
        self.comments_browser.setHtml(
            f'<p style="margin:0; color:{muted};">{html.escape(error_text)}</p>'
        )
        self._reset_scroll(self.comments_browser)
        self.prev_page_btn.setVisible(False)
        self.page_label.setVisible(False)
        self.next_page_btn.setVisible(False)
        self.retry_btn.setVisible(True)
        self.comments_footer.setVisible(True)

    @staticmethod
    def _reset_scroll(browser: TextBrowser) -> None:
        bar = browser.verticalScrollBar()
        if bar is not None:
            bar.setValue(0)


__all__ = [
    "COMMENTS_PAGE_SIZE",
    "PawchivePostDetailView",
    "build_comments_page_html",
    "build_detail_document_css",
    "build_post_detail_html",
    "format_comment_timestamp",
    "paginate_comments",
    "sanitize_comment_text",
    "sanitize_post_html",
]
