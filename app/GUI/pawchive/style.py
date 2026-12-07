"""pawchive 主题层（P1）。

机制同 app/GUI/danbooru/style.py（qss_template 渲染 + theme_mgr 主题名），但不共用文件：
ui/core/theme/pawchive.qss 独立，避免 section 同名冲突。

依赖纪律：只依赖 PySide6 + ui.core.theme，不 import app.GUI.danbooru.*。
"""

import re
from dataclasses import dataclass

from PySide6 import QtGui

from core import ori_path
from ui.core.theme import CustTheme, theme_mgr
from ui.core.theme.qss_template import (
    read_templated_qss_tokens,
    render_templated_qss_section,
)

CARD_WIDTH_BASE = 228
CARD_PREVIEW_BASE_HEIGHT = 168
CARD_PREVIEW_WIDTH_PADDING = 20
CARD_BORDER_RADIUS = 20
CARD_PREVIEW_RADIUS = 16
PAWCHIVE_GRID_WIDTHS = (148, 188, 228, 268, 308, 348, 388, 428, 468)
DEFAULT_PAWCHIVE_ZOOM_INDEX = 2  # 228 档

_PAWCHIVE_QSS_PATH = ori_path.joinpath("ui/core/theme/pawchive.qss")
_RESOLVED_QSS_PATH = _PAWCHIVE_QSS_PATH.resolve()

_RGB_COLOR_RE = re.compile(
    r"(?P<fn>rgb|rgba)\(\s*(?P<r>\d{1,3})\s*,\s*(?P<g>\d{1,3})\s*,\s*(?P<b>\d{1,3})"
    r"(?:\s*,\s*(?P<a>[\d.]+))?\s*\)$",
    re.IGNORECASE,
)

#: 会话级 QSS 产物缓存（键 = 主题名；返回共享只读对象）。
_qss_tokens_cache: dict[str, dict[str, str]] = {}
_palette_cache: dict[str, "PawchiveUiPalette"] = {}
_card_theme_cache: dict[tuple[str, bool], "PawchiveCardTheme"] = {}
_card_stylesheet_cache: dict[tuple[str, bool], str] = {}
_grid_stylesheet_cache: dict[str, str] = {}
_shell_stylesheet_cache: dict[str, str] = {}
_section_stylesheet_cache: dict[tuple[str, str], str] = {}


@dataclass(frozen=True, slots=True)
class PawchiveCardMetrics:
    """卡片度量：预览边长来自缩放档，默认圆角对齐 Danbooru（20/16）。"""

    width: int
    card_width: int = 0
    card_height: int = 0
    border_radius: int = CARD_BORDER_RADIUS
    preview_radius: int = CARD_PREVIEW_RADIUS

    @property
    def preview_edge(self) -> int:
        return max(1, self.width)


def _build_card_metrics(edge: int) -> PawchiveCardMetrics:
    scale = edge / CARD_WIDTH_BASE
    margin = 8
    return PawchiveCardMetrics(
        width=edge,
        card_width=edge + margin,
        card_height=max(1, int(round(CARD_PREVIEW_BASE_HEIGHT * scale)) + margin),
        border_radius=CARD_BORDER_RADIUS,
        preview_radius=CARD_PREVIEW_RADIUS,
    )


PAWCHIVE_CARD_METRICS = tuple(_build_card_metrics(w) for w in PAWCHIVE_GRID_WIDTHS)
DEFAULT_PAWCHIVE_CARD_METRICS = PAWCHIVE_CARD_METRICS[DEFAULT_PAWCHIVE_ZOOM_INDEX]


def clamp_pawchive_zoom_index(index: object) -> int:
    """将缩放索引安全夹紧到有效档位范围，防止旧配置越界。"""
    try:
        value = int(index)
    except (TypeError, ValueError):
        value = DEFAULT_PAWCHIVE_ZOOM_INDEX
    return max(0, min(len(PAWCHIVE_CARD_METRICS) - 1, value))


def _normalize_theme_name(theme: object = None) -> str:
    if theme is None:
        return "dark" if theme_mgr.get_theme() == CustTheme.DARK else "light"
    if theme == CustTheme.DARK:
        return "dark"
    if theme == CustTheme.LIGHT:
        return "light"
    name = str(theme).strip().lower()
    return "dark" if name == "dark" else "light"


def _current_theme_name() -> str:
    return _normalize_theme_name(None)


def get_pawchive_qss_tokens(theme: object = None) -> dict[str, str]:
    theme_name = _normalize_theme_name(theme)
    cached = _qss_tokens_cache.get(theme_name)
    if cached is None:
        cached = read_templated_qss_tokens(_RESOLVED_QSS_PATH, theme_name)
        _qss_tokens_cache[theme_name] = cached
    return cached


def _render_qss_section(name: str, *, theme: object = None, **overrides: str) -> str:
    theme_name = _normalize_theme_name(theme)
    cache_key = (theme_name, name)
    if not overrides:
        cached = _section_stylesheet_cache.get(cache_key)
        if cached is None:
            cached = render_templated_qss_section(_RESOLVED_QSS_PATH, theme_name, name)
            _section_stylesheet_cache[cache_key] = cached
        return cached
    return render_templated_qss_section(_RESOLVED_QSS_PATH, theme_name, name, **overrides)


def qcolor_from_css(color: str) -> QtGui.QColor:
    """``rgba(r, g, b, a)`` / ``#rrggbb`` → QColor（与 danbooru 同口径，本模块自持）。"""
    qcolor = QtGui.QColor(color)
    if qcolor.isValid():
        return qcolor

    match = _RGB_COLOR_RE.fullmatch(color.strip())
    if match is None:
        raise ValueError(f"Unsupported color literal: {color}")

    red = min(255, int(match.group("r")))
    green = min(255, int(match.group("g")))
    blue = min(255, int(match.group("b")))
    alpha_group = match.group("a")
    if alpha_group is None:
        return QtGui.QColor(red, green, blue)
    alpha_value = float(alpha_group)
    if alpha_value <= 1:
        return QtGui.QColor.fromRgbF(red / 255, green / 255, blue / 255, alpha_value)
    return QtGui.QColor(red, green, blue, min(255, int(round(alpha_value))))


@dataclass(frozen=True, slots=True)
class PawchiveUiPalette:
    """网格/工具栏/组头用的颜色。三份：Card / Grid / Selection。"""

    canvas: str
    shell: str
    shell_border: str
    text: str
    muted_text: str
    card: str
    card_hover: str
    downloaded_card: str
    downloaded_hover: str
    preview: str
    preview_hover: str
    group_background: str
    group_border: str
    group_highlight: str
    group_badge_text: str
    toolbar_background: str
    toolbar_border: str
    selection_border: str
    selection_background: str
    page_nav_fab_bg: str
    page_nav_fab_fg: str
    page_nav_fab_border: str
    page_nav_fab_hover_border: str
    page_nav_fab_shadow: str

    @classmethod
    def current(cls) -> "PawchiveUiPalette":
        theme_name = _current_theme_name()
        cached = _palette_cache.get(theme_name)
        if cached is not None:
            return cached
        tokens = get_pawchive_qss_tokens(theme_name)
        cached = cls(
            canvas=tokens["CANVAS"],
            shell=tokens["SHELL"],
            shell_border=tokens["SHELL_BORDER"],
            text=tokens["TEXT"],
            muted_text=tokens["MUTED_TEXT"],
            card=tokens["CARD_BACKGROUND_IDLE"],
            card_hover=tokens["CARD_HOVER_BORDER_IDLE"],
            downloaded_card=tokens["CARD_BACKGROUND_DOWNLOADED"],
            downloaded_hover=tokens["CARD_HOVER_BORDER_DOWNLOADED"],
            preview=tokens["CARD_PREVIEW_BACKGROUND"],
            preview_hover=tokens["CARD_PREVIEW_BACKGROUND_HOVER"],
            group_background=tokens["GROUP_BACKGROUND"],
            group_border=tokens["GROUP_BORDER"],
            group_highlight=tokens["GROUP_HIGHLIGHT"],
            group_badge_text=tokens["GROUP_BADGE_TEXT"],
            toolbar_background=tokens["TOOLBAR_BACKGROUND"],
            toolbar_border=tokens["TOOLBAR_BORDER"],
            selection_border=tokens["SELECTION_BORDER"],
            selection_background=tokens["SELECTION_BACKGROUND"],
            page_nav_fab_bg=tokens["PAGE_NAV_FAB_BG"],
            page_nav_fab_fg=tokens["PAGE_NAV_FAB_FG"],
            page_nav_fab_border=tokens["PAGE_NAV_FAB_BORDER"],
            page_nav_fab_hover_border=tokens["PAGE_NAV_FAB_HOVER_BORDER"],
            page_nav_fab_shadow=tokens["PAGE_NAV_FAB_SHADOW"],
        )
        _palette_cache[theme_name] = cached
        return cached


@dataclass(frozen=True, slots=True)
class PawchiveCardTheme:
    """卡片像素级效果用的颜色/系数（灰度、选中渐变、视频徽标、进度环）。"""

    background: str
    border: str
    hover_border: str
    selection_border: str
    preview_background: str
    preview_background_hover: str
    preview_selected_overlay_start: str
    preview_selected_overlay_end: str
    preview_unsupported_text: str
    preview_downloaded_grayscale: float
    preview_downloaded_opacity: float
    glow_color: str
    video_badge_bg: str
    video_badge_text: str
    progress_plate: str
    progress_track: str
    progress_arc: str
    progress_failed: str


def get_pawchive_card_theme(already_downloaded: bool) -> PawchiveCardTheme:
    theme_name = _current_theme_name()
    cache_key = (theme_name, bool(already_downloaded))
    cached = _card_theme_cache.get(cache_key)
    if cached is not None:
        return cached
    tokens = get_pawchive_qss_tokens(theme_name)
    card_theme = PawchiveCardTheme(
        background=(
            tokens["CARD_BACKGROUND_DOWNLOADED"]
            if already_downloaded
            else tokens["CARD_BACKGROUND_IDLE"]
        ),
        border=(
            tokens["CARD_BORDER_DOWNLOADED"]
            if already_downloaded
            else tokens["CARD_BORDER_IDLE"]
        ),
        hover_border=(
            tokens["CARD_HOVER_BORDER_DOWNLOADED"]
            if already_downloaded
            else tokens["CARD_HOVER_BORDER_IDLE"]
        ),
        selection_border=tokens["CARD_SELECTION_BORDER"],
        preview_background=tokens["CARD_PREVIEW_BACKGROUND"],
        preview_background_hover=tokens["CARD_PREVIEW_BACKGROUND_HOVER"],
        preview_selected_overlay_start=tokens["CARD_PREVIEW_SELECTED_OVERLAY_START"],
        preview_selected_overlay_end=tokens["CARD_PREVIEW_SELECTED_OVERLAY_END"],
        preview_unsupported_text=tokens["CARD_PREVIEW_UNSUPPORTED_TEXT"],
        preview_downloaded_grayscale=max(
            0.0, min(1.0, float(tokens["CARD_PREVIEW_DOWNLOADED_GRAYSCALE"]))
        ),
        preview_downloaded_opacity=max(
            0.0, min(1.0, float(tokens["CARD_PREVIEW_DOWNLOADED_OPACITY"]))
        ),
        glow_color=tokens["CARD_GLOW_COLOR"],
        video_badge_bg=tokens["CARD_VIDEO_BADGE_BG"],
        video_badge_text=tokens["CARD_VIDEO_BADGE_TEXT"],
        progress_plate=tokens["CARD_PROGRESS_PLATE"],
        progress_track=tokens["CARD_PROGRESS_TRACK"],
        progress_arc=tokens["CARD_PROGRESS_ARC"],
        progress_failed=tokens["CARD_PROGRESS_FAILED"],
    )
    _card_theme_cache[cache_key] = card_theme
    return card_theme


def build_card_stylesheet(
    palette: PawchiveUiPalette | None, already_downloaded: bool
) -> str:
    _ = palette
    theme_name = _current_theme_name()
    cache_key = (theme_name, bool(already_downloaded))
    cached = _card_stylesheet_cache.get(cache_key)
    if cached is not None:
        return cached
    card_theme = get_pawchive_card_theme(already_downloaded)
    cached = _render_qss_section(
        "card",
        theme=theme_name,
        CARD_BACKGROUND=card_theme.background,
        CARD_BORDER=card_theme.border,
        CARD_HOVER_BORDER=card_theme.hover_border,
    )
    _card_stylesheet_cache[cache_key] = cached
    return cached


def build_grid_stylesheet(palette: PawchiveUiPalette | None = None) -> str:
    """分组容器 + 网格工具栏 + 滚动区样式（按主题缓存）。"""
    _ = palette
    theme_name = _current_theme_name()
    cached = _grid_stylesheet_cache.get(theme_name)
    if cached is not None:
        return cached
    cached = _render_qss_section("grid", theme=theme_name)
    _grid_stylesheet_cache[theme_name] = cached
    return cached


def build_selection_stylesheet(palette: PawchiveUiPalette) -> str:
    """拖选框样式：border/background 由 palette 直接给，不经过 section 模板。"""
    return (
        f"border: 2px dashed {palette.selection_border};"
        f" background: {palette.selection_background};"
    )


def build_selection_colors(palette: PawchiveUiPalette) -> tuple[str, str]:
    """``(border, background)``，供 ``selection.apply_theme`` 用。"""
    return (palette.selection_border, palette.selection_background)


def build_page_nav_stylesheet(palette: PawchiveUiPalette | None = None) -> str:
    _ = palette
    return _render_qss_section("page_nav")


def build_pawchive_shell_stylesheet(theme: object = None) -> str:
    """L1 外壳与底栏操作条组合样式（按主题缓存）。"""
    theme_name = _normalize_theme_name(theme)
    cached = _shell_stylesheet_cache.get(theme_name)
    if cached is not None:
        return cached
    cached = "\n".join(
        (
            _render_qss_section("shell", theme=theme_name),
            _render_qss_section("toolbar", theme=theme_name),
        )
    )
    _shell_stylesheet_cache[theme_name] = cached
    return cached


def build_pawchive_bottom_bar_stylesheet(theme: object = None) -> str:
    """兼容入口：返回 L1 外壳 + 底栏组合样式。"""
    return build_pawchive_shell_stylesheet(theme)


def build_bottom_bar_stylesheet(
    palette: PawchiveUiPalette | None = None, *, theme: object = None
) -> str:
    """页面贴底操作条样式（兼容既有的零参调用）。"""
    _ = palette
    return build_pawchive_shell_stylesheet(theme)


def build_viewer_stylesheet() -> str:
    """浮窗样式：**共享 chrome**（danbooru / pawchive 同一份）。"""
    from app.GUI.viewer import build_viewer_chrome_stylesheet

    return build_viewer_chrome_stylesheet()


def build_filter_help_stylesheet(theme: object = None) -> str:
    """Read-only Markdown help browser surface stylesheet for FilterRulesDialog."""
    return _render_qss_section("filter_help", theme=theme)


__all__ = [
    "CARD_BORDER_RADIUS",
    "CARD_PREVIEW_BASE_HEIGHT",
    "CARD_PREVIEW_RADIUS",
    "CARD_PREVIEW_WIDTH_PADDING",
    "CARD_WIDTH_BASE",
    "DEFAULT_PAWCHIVE_CARD_METRICS",
    "DEFAULT_PAWCHIVE_ZOOM_INDEX",
    "PAWCHIVE_CARD_METRICS",
    "PAWCHIVE_GRID_WIDTHS",
    "PawchiveCardMetrics",
    "PawchiveCardTheme",
    "PawchiveUiPalette",
    "build_bottom_bar_stylesheet",
    "build_card_stylesheet",
    "build_filter_help_stylesheet",
    "build_grid_stylesheet",
    "build_page_nav_stylesheet",
    "build_pawchive_bottom_bar_stylesheet",
    "build_pawchive_shell_stylesheet",
    "build_selection_colors",
    "build_selection_stylesheet",
    "build_viewer_stylesheet",
    "clamp_pawchive_zoom_index",
    "get_pawchive_card_theme",
    "get_pawchive_qss_tokens",
    "qcolor_from_css",
]
