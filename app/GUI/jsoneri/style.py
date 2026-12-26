from __future__ import annotations

import re

from PySide6.QtGui import QColor

from core import ori_path
from ui.core.theme import CustTheme, theme_mgr
from ui.core.theme.qss_template import (
    read_templated_qss_tokens,
    render_templated_qss_section,
)

_JSONERI_QSS_PATH = ori_path.joinpath("ui/core/theme/jsoneri.qss")
_RESOLVED_JSONERI_QSS_PATH = _JSONERI_QSS_PATH.resolve()

_RGB_COLOR_RE = re.compile(
    r"(?P<fn>rgb|rgba)\(\s*(?P<r>\d{1,3})\s*,\s*(?P<g>\d{1,3})\s*,\s*(?P<b>\d{1,3})"
    r"(?:\s*,\s*(?P<a>[\d.]+))?\s*\)$",
    re.IGNORECASE,
)


def current_theme_name() -> str:
    return "dark" if theme_mgr.get_theme() == CustTheme.DARK else "light"


_current_theme_name = current_theme_name


def theme_tokens_for(theme_name: str) -> dict[str, str]:
    return read_templated_qss_tokens(_RESOLVED_JSONERI_QSS_PATH, theme_name)


def current_theme_tokens() -> dict[str, str]:
    return theme_tokens_for(current_theme_name())


def status_pill_tokens(state_value: str, *, checking: bool = False, theme_name: str | None = None) -> dict[str, str]:
    tokens = theme_tokens_for(theme_name) if theme_name else current_theme_tokens()
    raw = str(getattr(state_value, "value", state_value) or "").strip().casefold()
    if checking or raw == "checking":
        prefix = "PILL_CHECKING"
    elif raw in {"successcard", "success"}:
        prefix = "PILL_SUCCESS"
    elif raw in {"invalidcard", "invalid"}:
        prefix = "PILL_INVALID"
    elif raw in {"lockcard", "lock", "placeholder"}:
        prefix = "PILL_LOCK"
    else:
        prefix = "PILL_NORMAL"
    return {
        "fg": tokens[f"{prefix}_FG"],
        "bg": tokens[f"{prefix}_BG"],
        "dot": tokens[f"{prefix}_DOT"],
    }


def polaroid_frame_tokens(theme_name: str | None = None) -> dict[str, str]:
    tokens = theme_tokens_for(theme_name) if theme_name else current_theme_tokens()
    return {
        "bg": tokens["POLAROID_BG"],
        "border": tokens["POLAROID_BORDER"],
        "inner_border": tokens["POLAROID_INNER_BORDER"],
        "shadow": tokens["POLAROID_SHADOW"],
        "tape_bg": tokens["POLAROID_TAPE_BG"],
        "tape_border": tokens["POLAROID_TAPE_BORDER"],
        "badge_bg": tokens["POLAROID_BADGE_BG"],
        "badge_border": tokens["POLAROID_BADGE_BORDER"],
        "badge_dot": tokens["POLAROID_BADGE_DOT"],
        "badge_fg": tokens["POLAROID_BADGE_FG"],
    }


def qcolor_from_css(color: str) -> QColor:
    qcolor = QColor(color)
    if qcolor.isValid():
        return qcolor

    match = _RGB_COLOR_RE.fullmatch(color.strip())
    if match is None:
        raise ValueError(f"Unsupported QSS color literal: {color}")

    red = min(255, int(match.group("r")))
    green = min(255, int(match.group("g")))
    blue = min(255, int(match.group("b")))
    alpha_group = match.group("a")
    if alpha_group is None:
        return QColor(red, green, blue)

    alpha_value = float(alpha_group)
    if alpha_value <= 1.0:
        return QColor.fromRgbF(red / 255.0, green / 255.0, blue / 255.0, alpha_value)
    return QColor(red, green, blue, min(255, round(alpha_value)))


def build_interface_stylesheet() -> str:
    return render_templated_qss_section(_RESOLVED_JSONERI_QSS_PATH, current_theme_name(), "interface")


def build_primary_cta_stylesheet(theme_name: str | None = None) -> str:
    return render_templated_qss_section(
        _RESOLVED_JSONERI_QSS_PATH,
        theme_name or current_theme_name(),
        "primary_cta_button",
    )


def build_secondary_button_stylesheet(theme_name: str | None = None) -> str:
    return render_templated_qss_section(
        _RESOLVED_JSONERI_QSS_PATH,
        theme_name or current_theme_name(),
        "secondary_action_button",
    )


def build_checking_layer_stylesheet(accent_color: str = "") -> str:
    return render_templated_qss_section(
        _RESOLVED_JSONERI_QSS_PATH, current_theme_name(), "checking_layer", CHECKING_ACCENT=accent_color,
    )


def build_connection_dot_stylesheet(connection_color: str) -> str:
    return render_templated_qss_section(
        _RESOLVED_JSONERI_QSS_PATH, current_theme_name(), "connection_dot", CONNECTION_COLOR=connection_color,
    )


def build_site_preview_shell_stylesheet() -> str:
    return render_templated_qss_section(_RESOLVED_JSONERI_QSS_PATH, current_theme_name(), "site_preview_shell")
