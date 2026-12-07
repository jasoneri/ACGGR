"""In-app Markdown filter-rule guide widget for Pawchive FilterView.

Renders standard Markdown (headings, fenced YAML code blocks, ordered/unordered
lists, blockquotes, ``[!Warning]`` callouts, inline code, and bold spans) into
Qt Rich Text HTML aligned with Pawchive's light and dark theme tokens.
"""

from __future__ import annotations

import html as _html
import re
import weakref
from dataclasses import dataclass

from qfluentwidgets import TextBrowser, isDarkTheme, themeColor

from app.GUI.pawchive import style as pawchive_style
from ui.core.theme import theme_mgr

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_UNORDERED_RE = re.compile(r"^[-*]\s+(.*)$")
_FENCE_RE = re.compile(r"^```([A-Za-z0-9_-]*)\s*$")
_ALERT_RE = re.compile(r"^\[!(WARNING|NOTE|TIP|IMPORTANT|CAUTION)\]\s*(.*)$", re.IGNORECASE)
_INLINE_TOKEN_RE = re.compile(r"(`[^`]+`|\*\*[^*]+\*\*)")
_YAML_KV_RE = re.compile(r"^(\s*)([^:#\n]+?)(:)(\s*)(.*)$")

_MONO_FAMILY = "'Cascadia Mono', 'Consolas', 'Courier New', monospace"
_MIN_HELP_HEIGHT = 180
_MAX_HELP_HEIGHT = 400


@dataclass(frozen=True, slots=True)
class FilterHelpColors:
    """Theme-resolved color palette for rendered filter-rule Markdown."""

    text: str
    muted: str
    accent: str
    code_bg: str
    code_border: str
    inline_code_bg: str
    quote_bg: str
    warn_bg: str
    warn_border: str
    warn_text: str
    yaml_key: str
    yaml_str: str
    yaml_bool: str

    @classmethod
    def for_theme(cls, *, is_dark: bool, accent: str = "") -> "FilterHelpColors":
        """Resolve palette tokens from ``pawchive.qss`` for light or dark mode."""
        theme_name = "dark" if is_dark else "light"
        tokens = pawchive_style.get_pawchive_qss_tokens(theme_name)
        resolved_accent = accent or ("#60cdff" if is_dark else "#0078d4")
        return cls(
            text="#fafafa" if is_dark else "#18181b",
            muted="#a1a1aa" if is_dark else "#52525b",
            accent=resolved_accent,
            code_bg=tokens["FILTER_HELP_CODE_BG"],
            code_border=tokens["FILTER_HELP_CODE_BORDER"],
            inline_code_bg=tokens["FILTER_HELP_INLINE_CODE_BG"],
            quote_bg=tokens["FILTER_HELP_QUOTE_BG"],
            warn_bg=tokens["FILTER_HELP_WARN_BG"],
            warn_border=tokens["FILTER_HELP_WARN_BORDER"],
            warn_text=tokens["FILTER_HELP_WARN_TEXT"],
            yaml_key=tokens["FILTER_HELP_YAML_KEY"],
            yaml_str=tokens["FILTER_HELP_YAML_STR"],
            yaml_bool=tokens["FILTER_HELP_YAML_BOOL"],
        )


def _render_inline(text: str, colors: FilterHelpColors) -> str:
    """Render inline ``code`` and **bold** spans with safe HTML escaping."""
    parts: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            parts.append(_html.escape(text[pos : match.start()]))
        token = match.group(0)
        if token.startswith("`") and token.endswith("`"):
            inner = _html.escape(token[1:-1])
            parts.append(
                f'<code style="font-family:{_MONO_FAMILY}; font-size:12px;'
                f" background-color:{colors.inline_code_bg};"
                f' color:{colors.text};">&nbsp;{inner}&nbsp;</code>'
            )
        else:
            inner = _html.escape(token[2:-2])
            parts.append(f'<b style="font-weight:600; color:{colors.text};">{inner}</b>')
        pos = match.end()
    if pos < len(text):
        parts.append(_html.escape(text[pos:]))
    return "".join(parts)


def _highlight_yaml_line(line: str, colors: FilterHelpColors) -> str:
    """Apply subtle YAML key/string/boolean tinting while keeping exact spacing."""
    match = _YAML_KV_RE.match(line)
    if not match:
        return _html.escape(line)
    indent, key, colon, space, value = match.groups()
    out = [
        _html.escape(indent),
        f'<span style="color:{colors.yaml_key}; font-weight:600;">{_html.escape(key)}</span>',
        _html.escape(colon + space),
    ]
    stripped = value.strip()
    if not stripped:
        return "".join(out)
    if (stripped.startswith('"') and stripped.endswith('"')) or (
        stripped.startswith("'") and stripped.endswith("'")
    ):
        out.append(f'<span style="color:{colors.yaml_str};">{_html.escape(value)}</span>')
    elif stripped.lower() in ("true", "false", "null"):
        out.append(
            f'<span style="color:{colors.yaml_bool}; font-weight:600;">{_html.escape(value)}</span>'
        )
    else:
        out.append(_html.escape(value))
    return "".join(out)


def _render_code_block(lines: list[str], lang: str, colors: FilterHelpColors) -> str:
    """Render a fenced code block as a bordered, padded surface card."""
    is_yaml = lang.lower() in ("yaml", "yml")
    rendered = [
        _highlight_yaml_line(line, colors) if is_yaml else _html.escape(line)
        for line in lines
    ]
    body = "\n".join(rendered)
    return (
        '<table width="100%" cellspacing="0" cellpadding="0"'
        ' style="margin-top:4px; margin-bottom:7px; border-collapse:collapse;">'
        "<tr>"
        f'<td style="background-color:{colors.code_bg};'
        f" border:1px solid {colors.code_border};"
        ' padding:7px 10px;">'
        f'<pre style="margin:0; font-family:{_MONO_FAMILY}; font-size:12px;'
        f' line-height:1.38; color:{colors.text};">{body}</pre>'
        "</td>"
        "</tr></table>"
    )


def _render_blockquote(lines: list[str], colors: FilterHelpColors) -> str:
    """Render a blockquote or ``[!Warning]`` callout with a 3px left bar."""
    is_warning = False
    cleaned: list[str] = []
    for idx, raw in enumerate(lines):
        if idx == 0:
            alert_match = _ALERT_RE.match(raw.strip())
            if alert_match:
                is_warning = alert_match.group(1).upper() in ("WARNING", "CAUTION")
                rest = alert_match.group(2).strip()
                if rest:
                    cleaned.append(f"⚠️ {rest}" if is_warning and not rest.startswith("⚠") else rest)
                continue
        cleaned.append(raw)

    bar_color = colors.warn_border if is_warning else colors.accent
    bg_color = colors.warn_bg if is_warning else colors.quote_bg
    text_color = colors.warn_text if is_warning else colors.text
    rendered_lines = "<br/>".join(_render_inline(line.rstrip(), colors) for line in cleaned)
    return (
        '<table width="100%" cellspacing="0" cellpadding="0"'
        ' style="margin-top:4px; margin-bottom:7px; border-collapse:collapse;">'
        "<tr>"
        f'<td width="3" style="background-color:{bar_color};"></td>'
        f'<td style="background-color:{bg_color}; color:{text_color};'
        ' padding:6px 10px; line-height:1.42;">'
        f"{rendered_lines}"
        "</td>"
        "</tr></table>"
    )


def render_filter_help_html(
    markdown_text: str,
    *,
    is_dark: bool,
    accent: str = "",
) -> str:
    """Convert filter-rule Markdown text to theme-aligned Qt Rich Text HTML."""
    colors = FilterHelpColors.for_theme(is_dark=is_dark, accent=accent)
    lines = str(markdown_text or "").replace("\r\n", "\n").split("\n")
    blocks: list[str] = []
    index = 0
    total = len(lines)

    while index < total:
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue

        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            lang = fence_match.group(1)
            index += 1
            code_lines: list[str] = []
            while index < total and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            if index < total:
                index += 1
            blocks.append(_render_code_block(code_lines, lang, colors))
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            level = len(heading_match.group(1))
            size_px = 13.5 if level <= 3 else 12.5
            top_px = 0 if not blocks else 8
            heading_html = _render_inline(heading_match.group(2).strip(), colors)
            blocks.append(
                f'<p style="margin-top:{top_px}px; margin-bottom:4px;'
                f" font-size:{size_px}px; font-weight:600;"
                f' color:{colors.text};">{heading_html}</p>'
            )
            index += 1
            continue

        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while index < total and lines[index].strip().startswith(">"):
                content = lines[index].strip()[1:]
                if content.startswith(" "):
                    content = content[1:]
                quote_lines.append(content)
                index += 1
            blocks.append(_render_blockquote(quote_lines, colors))
            continue

        if _ORDERED_RE.match(stripped):
            items: list[str] = []
            while index < total:
                item_match = _ORDERED_RE.match(lines[index].strip())
                if not item_match:
                    break
                items.append(
                    '<li style="margin-top:1px; margin-bottom:3px; line-height:1.42;">'
                    f"{_render_inline(item_match.group(1).strip(), colors)}</li>"
                )
                index += 1
            blocks.append(
                '<ol style="margin-top:3px; margin-bottom:6px; margin-left:0px;'
                ' -qt-list-indent:1;">' + "".join(items) + "</ol>"
            )
            continue

        if _UNORDERED_RE.match(stripped):
            items = []
            while index < total:
                item_match = _UNORDERED_RE.match(lines[index].strip())
                if not item_match:
                    break
                items.append(
                    '<li style="margin-top:2px; margin-bottom:4px; line-height:1.5;">'
                    f"{_render_inline(item_match.group(1).strip(), colors)}</li>"
                )
                index += 1
            blocks.append(
                '<ul style="margin-top:4px; margin-bottom:8px; margin-left:0px;'
                ' -qt-list-indent:1;">' + "".join(items) + "</ul>"
            )
            continue

        para_lines: list[str] = []
        while index < total:
            cur = lines[index].strip()
            if (
                not cur
                or _FENCE_RE.match(cur)
                or _HEADING_RE.match(cur)
                or cur.startswith(">")
                or _ORDERED_RE.match(cur)
                or _UNORDERED_RE.match(cur)
            ):
                break
            para_lines.append(cur)
            index += 1
        para_html = "<br/>".join(_render_inline(part, colors) for part in para_lines)
        blocks.append(
            f'<p style="margin-top:4px; margin-bottom:6px; line-height:1.5;'
            f' color:{colors.muted}; font-size:12px;">{para_html}</p>'
        )

    body = "\n".join(blocks)
    return (
        "<html><body style=\"font-family:'Segoe UI', 'Microsoft YaHei UI', sans-serif;"
        f' font-size:13px; color:{colors.text}; margin:0;">{body}</body></html>'
    )


class FilterHelpBrowser(TextBrowser):
    """Read-only Fluent TextBrowser rendering filter-rule Markdown across themes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._markdown_source = ""
        self.setObjectName("PawchiveFilterHelpBrowser")
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        self.document().setDocumentMargin(8)
        weak_self = weakref.ref(self)

        def _on_theme(_theme) -> None:
            owner = weak_self()
            if owner is not None:
                owner.apply_theme()

        def _cleanup(_obj=None) -> None:
            theme_mgr.unsubscribe(_on_theme)

        self._theme_listener = _on_theme
        theme_mgr.subscribe(_on_theme)
        self.destroyed.connect(_cleanup)
        self.apply_theme()

    def set_markdown_content(self, markdown_text: str) -> None:
        """Store Markdown source and render theme-matched HTML."""
        self._markdown_source = str(markdown_text or "")
        self._render_document()

    def apply_theme(self) -> None:
        """Re-apply QSS surface and re-render HTML for the active theme."""
        self.setStyleSheet(pawchive_style.build_filter_help_stylesheet())
        if self._markdown_source:
            self._render_document()

    def _render_document(self) -> None:
        accent = themeColor().name()
        rendered = render_filter_help_html(
            self._markdown_source,
            is_dark=isDarkTheme(),
            accent=accent,
        )
        self.setHtml(rendered)

    def fit_height(self, content_width: int, *, max_height: int = _MAX_HELP_HEIGHT) -> int:
        """Clamp browser height to the document height within comfortable bounds."""
        doc = self.document()
        doc.setTextWidth(max(240, int(content_width) - 24))
        needed = int(doc.size().height()) + 18
        cap = max(_MIN_HELP_HEIGHT, int(max_height))
        height = max(_MIN_HELP_HEIGHT, min(needed, cap))
        self.setFixedHeight(height)
        return height
