from __future__ import annotations

import math
import weakref
from typing import ClassVar

import shiboken6
from PySide6.QtCore import (
    QAbstractAnimation,
    QFile,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
    qtTrId,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIconBase,
    IconWidget,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    ToolButton,
)
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets.common.font import getFont
from qfluentwidgets.common.style_sheet import setCustomStyleSheet, styleSheetManager

from core.script import conf as script_conf
from core.variables import JSONERI_PALACES_PROBE_API_URL
from ui.core.theme import CustTheme, theme_mgr
from ui.qfluent.components.icons import AcggrIcon

from .browser import JsoneriServicesStatusBrowserController
from .client import JsoneriPalacesProbeApiClient
from .dashboard import (
    DashboardConnection,
    DashboardViewModel,
    JsoneriPalacesDashboardStore,
    ServiceViewModel,
)
from .models import ServiceCardState
from .preview_cache import JsoneriPreviewCache, load_preview_pixmap
from .stickers import (
    resolve_palace_archetype,
    resolve_palace_sticker_state,
    resolve_palace_sticker_trilayers,
)
from .style import (
    build_connection_dot_stylesheet,
    build_interface_stylesheet,
    build_primary_cta_stylesheet,
    build_secondary_button_stylesheet,
    current_theme_tokens,
    polaroid_frame_tokens,
    qcolor_from_css,
    status_pill_tokens,
)

CARD_MIN_WIDTH = 280
CARD_HEIGHT = 268
TICKET_CORNER_RADIUS = 12
TICKET_NOTCH_RADIUS = 8
TICKET_STUB_HEIGHT = 54
CARD_HEADER_HEIGHT = 28
CARD_ICON_CHIP_SIZE = 28
CARD_STAGE_HEIGHT = 158
ACTION_BUTTON_HEIGHT = 30
POLAROID_TILT_DEGREES = -2.0
POLAROID_BADGE_TEXT = "LIVE PREVIEW"
STICKER_VIEWBOX_WIDTH = 380.0
STICKER_VIEWBOX_HEIGHT = 296.0
STICKER_ASPECT_RATIO = STICKER_VIEWBOX_WIDTH / STICKER_VIEWBOX_HEIGHT
STAGE_STICKER_TARGET_HEIGHT = 138.0
BREAKOUT_STICKER_WIDTH = 112.0
BREAKOUT_STICKER_HEIGHT = BREAKOUT_STICKER_WIDTH / STICKER_ASPECT_RATIO
TEAR_WAVE_INTERVAL_MS = 33
TEAR_WAVE_PHASE_STEP = 0.28
TEAR_WAVE_AMPLITUDE = 4.2
LOADER_RING_SIZE = 42
LOADER_RING_STROKE = 4
HEADER_RING_SIZE = 14
HEADER_RING_STROKE = 2
LOADER_RING_FIRST_FRAME_MS = 450
BRAND_CTA_HEX = "#5c54ff"
CARD_LAYOUT_MARGINS = (16, 14, 16, 16)
CARD_LAYOUT_SPACING = 12

_TR_FALLBACKS = {
    "jsoneri.header.title": "Jsoneri Palaces Probe",
    "jsoneri.header.refresh_status": "Refresh status",
    "jsoneri.gate.open": "Open",
    "jsoneri.gate.check": "Check",
    "jsoneri.gate.recheck": "Recheck",
    "settings.jsoneri.token_saved": "Token saved",
}

_JSONERI_ARCHETYPE_ICONS: dict[str, FluentIconBase] = {
    "image": AcggrIcon.JSONERI_STATION_IMAGE,
    "music": AcggrIcon.JSONERI_STATION_MUSIC,
    "bedroom": FIF.GAME,
    "activity": AcggrIcon.JSONERI_STATION_ACTIVITY,
    "bot": AcggrIcon.JSONERI_STATION_BOT,
}


def _resolve_tr(translated: str) -> str:
    if not translated:
        return ""
    return _TR_FALLBACKS.get(translated, translated)


def jsoneri_service_icon(icon_token: str, service_name: str = "", label: str = "") -> FluentIconBase:
    token = str(icon_token or "").strip().casefold().replace("_", "-")
    if token == "lock":
        return AcggrIcon.JSONERI_LOCK
    if token in {"bedroom", "cozy", "game"}:
        return FIF.GAME
    if not token and not service_name and not label:
        return AcggrIcon.SCRIPT_API
    archetype = resolve_palace_archetype(icon_token, service_name, label)
    return _JSONERI_ARCHETYPE_ICONS.get(archetype, AcggrIcon.SCRIPT_API)


def build_pass_ticket_path(
    width: float,
    height: float,
    *,
    corner_radius: float = float(TICKET_CORNER_RADIUS),
    notch_radius: float = float(TICKET_NOTCH_RADIUS),
    stub_height: float = float(TICKET_STUB_HEIGHT),
    inset: float = 0.5,
) -> QPainterPath:
    """Build closed outer 12px rounded pass-ticket path with true inward r=8px semicircular cutouts."""
    left = inset
    top = inset
    right = max(left + 2.0, width - inset)
    bottom = max(top + 2.0, height - inset)
    span_w = right - left
    span_h = bottom - top
    r = max(1.0, min(corner_radius, span_w * 0.25, span_h * 0.25))
    y_split = max(top + r + notch_radius + 1.0, min(bottom - r - notch_radius - 1.0, height - stub_height))
    rn = max(0.0, min(notch_radius, y_split - top - r, bottom - r - y_split))
    d = 2.0 * r
    dn = 2.0 * rn

    path = QPainterPath()
    path.moveTo(left + r, top)
    path.lineTo(right - r, top)
    path.arcTo(QRectF(right - d, top, d, d), 90.0, -90.0)
    if rn > 0.0:
        path.lineTo(right, y_split - rn)
        path.arcTo(QRectF(right - rn, y_split - rn, dn, dn), 90.0, 180.0)
    path.lineTo(right, bottom - r)
    path.arcTo(QRectF(right - d, bottom - d, d, d), 0.0, -90.0)
    path.lineTo(left + r, bottom)
    path.arcTo(QRectF(left, bottom - d, d, d), 270.0, -90.0)
    if rn > 0.0:
        path.lineTo(left, y_split + rn)
        path.arcTo(QRectF(left - rn, y_split - rn, dn, dn), -90.0, 180.0)
    path.lineTo(left, top + r)
    path.arcTo(QRectF(left, top, d, d), 180.0, -90.0)
    path.closeSubpath()
    return path


class _ElidedStrongLabel(StrongBodyLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None):
        self._full_text = str(text or "")
        super().__init__(parent)
        self.setText(self._full_text)
        self.setMinimumWidth(0)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def full_text(self) -> str:
        return self._full_text

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self._sync_elision()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_elision()

    def _sync_elision(self) -> None:
        avail = max(24, self.width())
        elided = QFontMetrics(self.font()).elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


class _ElidedCaptionLabel(CaptionLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None, *, bold: bool = False):
        self._full_text = str(text or "")
        self._bold = bold
        super().__init__(parent)
        self.setText(self._full_text)
        self.setMinimumWidth(0)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def getFont(self):
        weight = QFont.Weight.DemiBold if getattr(self, "_bold", False) else QFont.Weight.Normal
        size = 12 if getattr(self, "_bold", False) else 11
        return getFont(size, weight)

    @property
    def full_text(self) -> str:
        return self._full_text

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self._sync_elision()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_elision()

    def _sync_elision(self) -> None:
        avail = max(24, self.width())
        elided = QFontMetrics(self.font()).elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)
        self.setToolTip(self._full_text if elided != self._full_text else "")


class JsoneriStatusPill(QWidget):
    _LABELS: ClassVar[dict[ServiceCardState, str]] = {
        ServiceCardState.SUCCESS: "Online",
        ServiceCardState.INVALID: "Unreachable",
        ServiceCardState.PLACEHOLDER: "Locked",
        ServiceCardState.NORMAL: "Standby",
    }

    def __init__(self, state: ServiceCardState, *, checking: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state
        self._checking = checking
        self._font = getFont(11, QFont.Weight.DemiBold)
        self.setObjectName("JsoneriStatusPill")
        self.setProperty("cardState", state.value)
        self.setProperty("checking", checking)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._update_metrics()

    @property
    def status_text(self) -> str:
        if self._checking:
            return "Checking"
        return self._LABELS.get(self.state, "Standby")

    def set_checking(self, checking: bool) -> None:
        if self._checking == checking:
            return
        self._checking = checking
        self.setProperty("checking", checking)
        self._update_metrics()
        self.update()

    def _update_metrics(self) -> None:
        text_width = QFontMetrics(self._font).horizontalAdvance(self.status_text)
        width = max(64, 9 + 6 + 6 + text_width + 10)
        self.setFixedSize(width, 22)

    def paintEvent(self, _event) -> None:
        tokens = status_pill_tokens(self.state.value, checking=self._checking)
        bg = qcolor_from_css(tokens["bg"])
        dot = qcolor_from_css(tokens["dot"])
        fg = qcolor_from_css(tokens["fg"])
        border = QColor(dot)
        border.setAlpha(52)

        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)

        pill_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = pill_rect.height() / 2.0
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(pill_rect, radius, radius)

        dot_rect = QRectF(9.0, (self.height() - 6.0) / 2.0, 6.0, 6.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot)
        painter.drawEllipse(dot_rect)

        painter.setFont(self._font)
        painter.setPen(fg)
        text_rect = QRectF(21.0, 0.0, max(0.0, self.width() - 29.0), float(self.height()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.status_text)


class JsoneriBrandPrimaryButton(PrimaryPushButton):
    """Brand #5C54FF indigo-violet non-checkable capsule CTA button with crisp #FFFFFF text & icon."""

    def __init__(self, icon: FluentIconBase, text: str, parent: QWidget | None = None):
        super().__init__(parent=parent)
        self.setText(text)
        self.setIcon(icon)
        self._capsule_font = getFont(12, QFont.Weight.DemiBold)
        self.setFont(self._capsule_font)
        self.setCheckable(False)
        setCustomStyleSheet(
            self,
            build_primary_cta_stylesheet("light"),
            build_primary_cta_stylesheet("dark"),
        )

    def current_fill_color(self) -> QColor:
        tokens = current_theme_tokens()
        if not self.isEnabled():
            return qcolor_from_css(tokens["CTA_PRIMARY_DISABLED_BG"])
        if self.isPressed:
            return qcolor_from_css(tokens["CTA_PRIMARY_BG_PRESSED"])
        if self.isHover:
            return qcolor_from_css(tokens["CTA_PRIMARY_BG_HOVER"])
        return qcolor_from_css(tokens["CTA_PRIMARY_BG"])

    def current_foreground_color(self) -> QColor:
        tokens = current_theme_tokens()
        if not self.isEnabled():
            return qcolor_from_css(tokens["CTA_PRIMARY_DISABLED_FG"])
        return qcolor_from_css(tokens["CTA_PRIMARY_FG"])

    def icon_draw_rect(self) -> QRect:
        fm = QFontMetrics(self._capsule_font)
        label = self.text()
        text_w = fm.horizontalAdvance(label)
        icon_w = self.iconSize().width()
        icon_h = self.iconSize().height()
        has_icon = isinstance(self._icon, FluentIconBase) or not self.icon().isNull()
        if not has_icon:
            return QRect()
        gap = 6.0 if label else 0.0
        total_w = float(icon_w) + gap + float(text_w)
        start_x = max(10.0, (float(self.width()) - total_w) / 2.0)
        icon_y = (float(self.height()) - float(icon_h)) / 2.0
        return QRect(round(start_x), round(icon_y), icon_w, icon_h)

    def label_draw_rect(self) -> QRectF:
        icon_rect = self.icon_draw_rect()
        label = self.text()
        if not icon_rect.isNull():
            gap = 6.0 if label else 0.0
            start_x = float(icon_rect.x() + icon_rect.width()) + gap
        else:
            fm = QFontMetrics(self._capsule_font)
            text_w = fm.horizontalAdvance(label)
            start_x = max(10.0, (float(self.width()) - float(text_w)) / 2.0)
        return QRectF(start_x, 0.0, max(0.0, float(self.width()) - start_x - 8.0), float(self.height()))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0
        fill = self.current_fill_color()
        fg = self.current_foreground_color()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        icon_rect = self.icon_draw_rect()
        if not icon_rect.isNull():
            if isinstance(self._icon, FluentIconBase):
                self._icon.icon(color=fg).paint(painter, icon_rect)
            else:
                self.icon().paint(painter, icon_rect)

        painter.setFont(self._capsule_font)
        painter.setPen(fg)
        painter.drawText(
            self.label_draw_rect(),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


class JsoneriSecondaryPillButton(PushButton):
    """Fluent secondary capsule button for Check / Recheck / Locked stub actions."""

    def __init__(self, icon: FluentIconBase, text: str, parent: QWidget | None = None, *, locked: bool = False):
        self._locked = locked
        super().__init__(parent=parent)
        self.setText(text)
        self.setIcon(icon)
        self._capsule_font = getFont(12, QFont.Weight.DemiBold)
        self.setFont(self._capsule_font)
        self.setCheckable(False)
        setCustomStyleSheet(
            self,
            build_secondary_button_stylesheet("light"),
            build_secondary_button_stylesheet("dark"),
        )

    def current_colors(self) -> tuple[QColor, QColor, QColor]:
        tokens = current_theme_tokens()
        if self._locked:
            return (
                qcolor_from_css(tokens["BTN_LOCKED_BG"]),
                qcolor_from_css(tokens["BTN_LOCKED_BORDER"]),
                qcolor_from_css(tokens["BTN_LOCKED_FG"]),
            )
        if not self.isEnabled():
            return (
                qcolor_from_css(tokens["BTN_SECONDARY_DISABLED_BG"]),
                qcolor_from_css(tokens["BTN_SECONDARY_DISABLED_BORDER"]),
                qcolor_from_css(tokens["BTN_SECONDARY_DISABLED_FG"]),
            )
        if self.isPressed:
            bg = qcolor_from_css(tokens["BTN_SECONDARY_BG_PRESSED"])
        elif self.isHover:
            bg = qcolor_from_css(tokens["BTN_SECONDARY_BG_HOVER"])
        else:
            bg = qcolor_from_css(tokens["BTN_SECONDARY_BG"])
        return (
            bg,
            qcolor_from_css(tokens["BTN_SECONDARY_BORDER"]),
            qcolor_from_css(tokens["BTN_SECONDARY_FG"]),
        )

    def icon_draw_rect(self) -> QRect:
        fm = QFontMetrics(self._capsule_font)
        label = self.text()
        text_w = fm.horizontalAdvance(label)
        icon_w = self.iconSize().width()
        icon_h = self.iconSize().height()
        has_icon = isinstance(self._icon, FluentIconBase) or not self.icon().isNull()
        if not has_icon:
            return QRect()
        gap = 6.0 if label else 0.0
        total_w = float(icon_w) + gap + float(text_w)
        start_x = max(10.0, (float(self.width()) - total_w) / 2.0)
        icon_y = (float(self.height()) - float(icon_h)) / 2.0
        return QRect(round(start_x), round(icon_y), icon_w, icon_h)

    def label_draw_rect(self) -> QRectF:
        icon_rect = self.icon_draw_rect()
        label = self.text()
        if not icon_rect.isNull():
            gap = 6.0 if label else 0.0
            start_x = float(icon_rect.x() + icon_rect.width()) + gap
        else:
            fm = QFontMetrics(self._capsule_font)
            text_w = fm.horizontalAdvance(label)
            start_x = max(10.0, (float(self.width()) - float(text_w)) / 2.0)
        return QRectF(start_x, 0.0, max(0.0, float(self.width()) - start_x - 8.0), float(self.height()))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0
        bg, border, fg = self.current_colors()

        painter.setPen(QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, radius, radius)

        icon_rect = self.icon_draw_rect()
        if not icon_rect.isNull():
            if isinstance(self._icon, FluentIconBase):
                self._icon.icon(color=fg).paint(painter, icon_rect)
            else:
                self.icon().paint(painter, icon_rect)

        painter.setFont(self._capsule_font)
        painter.setPen(fg)
        painter.drawText(
            self.label_draw_rect(),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


class JsoneriMascotSvgStage(QWidget):
    """True tri-layer synchronized QtSvg EDT border + mascot + vtraced prop stage with -2.0 deg Polaroid breakout."""

    _LAYER_PRESETS: ClassVar[dict[str, tuple[bool, bool, bool]]] = {
        "border": (True, False, False),
        "base": (False, True, False),
        "prop": (False, False, True),
        "border_base": (True, True, False),
        "base_prop": (False, True, True),
        "composite": (True, True, True),
    }

    def __init__(
        self,
        service: ServiceViewModel,
        *,
        checking: bool = False,
        preview_pixmap: QPixmap | None = None,
        fallback_icon: AcggrIcon = AcggrIcon.SCRIPT_API,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.service = service
        self._card_state = service.card_state
        self._checking = bool(checking)
        self.fallback_icon = fallback_icon
        self.polaroid_angle_deg = POLAROID_TILT_DEGREES
        self.polaroid_badge_text = POLAROID_BADGE_TEXT
        self._badge_font = getFont(9, QFont.Weight.Bold)
        self._badge_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.35)
        self._preview_source = preview_pixmap if (preview_pixmap is not None and not preview_pixmap.isNull()) else None
        self._cached_photo_key: tuple[int, int, float] | None = None
        self._cached_photo_pixmap: QPixmap | None = None

        self.archetype = resolve_palace_archetype(service.icon, service.name, service.label)
        self.sticker_state = resolve_palace_sticker_state(self._card_state, checking=self._checking)
        self.border_source, self.base_source, self.prop_source = resolve_palace_sticker_trilayers(
            self.archetype,
            self.sticker_state,
        )
        self.sticker_source = self.base_source

        self.setObjectName("JsoneriCardStage")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(CARD_STAGE_HEIGHT)

        self._border_renderer = QSvgRenderer(self)
        self._base_renderer = QSvgRenderer(self)
        self._prop_renderer = QSvgRenderer(self)
        self._border_renderer.repaintNeeded.connect(self._on_svg_repaint)
        self._base_renderer.repaintNeeded.connect(self._on_svg_repaint)
        self._prop_renderer.repaintNeeded.connect(self._on_svg_repaint)
        self._reload_renderers()
        self.destroyed.connect(self._on_stage_destroyed)

    @property
    def border_renderer(self) -> QSvgRenderer:
        return self._border_renderer

    @property
    def base_renderer(self) -> QSvgRenderer:
        return self._base_renderer

    @property
    def prop_renderer(self) -> QSvgRenderer:
        return self._prop_renderer

    @property
    def renderer(self) -> QSvgRenderer:
        return self._base_renderer

    @property
    def is_trilayer_animated(self) -> bool:
        return (
            shiboken6.isValid(self._border_renderer)
            and self._border_renderer.isValid()
            and self._border_renderer.animated()
            and shiboken6.isValid(self._base_renderer)
            and self._base_renderer.isValid()
            and self._base_renderer.animated()
            and shiboken6.isValid(self._prop_renderer)
            and self._prop_renderer.isValid()
            and self._prop_renderer.animated()
        )

    @property
    def is_dual_layer_animated(self) -> bool:
        return self.is_trilayer_animated

    @property
    def has_site_preview(self) -> bool:
        return self._preview_source is not None and not self._preview_source.isNull()

    def _on_stage_destroyed(self, *_args) -> None:
        self.pause_animation()

    def _on_svg_repaint(self) -> None:
        if not shiboken6.isValid(self):
            return
        if self.isVisible():
            self.update()

    def _reload_renderers(self) -> None:
        self.sticker_state = resolve_palace_sticker_state(self._card_state, checking=self._checking)
        self.border_source, self.base_source, self.prop_source = resolve_palace_sticker_trilayers(
            self.archetype,
            self.sticker_state,
        )
        self.sticker_source = self.base_source
        should_animate = self.isVisible()
        for svg_renderer, source in (
            (self._border_renderer, self.border_source),
            (self._base_renderer, self.base_source),
            (self._prop_renderer, self.prop_source),
        ):
            if QFile.exists(source):
                svg_renderer.load(source)
                if svg_renderer.isValid() and svg_renderer.animated():
                    svg_renderer.setAnimationEnabled(should_animate)
                else:
                    svg_renderer.setAnimationEnabled(False)
            else:
                svg_renderer.setAnimationEnabled(False)

    def set_checking(self, checking: bool) -> None:
        flag = bool(checking)
        if self._checking == flag:
            return
        self._checking = flag
        self._reload_renderers()
        if not self.isVisible():
            self.pause_animation()
        self.update()

    def pause_animation(self) -> None:
        for svg_renderer in (self._border_renderer, self._base_renderer, self._prop_renderer):
            if shiboken6.isValid(svg_renderer):
                svg_renderer.setAnimationEnabled(False)

    def resume_animation(self) -> None:
        resumed = False
        for svg_renderer in (self._border_renderer, self._base_renderer, self._prop_renderer):
            if shiboken6.isValid(svg_renderer) and svg_renderer.isValid() and svg_renderer.animated():
                svg_renderer.setAnimationEnabled(True)
                resumed = True
        if resumed:
            self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.resume_animation()

    def hideEvent(self, event) -> None:
        self.pause_animation()
        super().hideEvent(event)

    @staticmethod
    def _breakout_sticker_size(w: float, h: float) -> tuple[float, float]:
        target_w = min(BREAKOUT_STICKER_WIDTH, max(64.0, w * 0.44))
        target_h = target_w / STICKER_ASPECT_RATIO
        max_h = max(50.0, h - 16.0)
        if target_h > max_h:
            target_h = max_h
            target_w = target_h * STICKER_ASPECT_RATIO
        return target_w, target_h

    def polaroid_frame_rect(self) -> QRectF:
        w = float(max(1, self.width()))
        h = float(max(1, self.height()))
        sticker_w, _sticker_h = self._breakout_sticker_size(w, h)
        overlap_x = sticker_w * 0.35
        avail_for_polaroid = w - (sticker_w - overlap_x) - 14.0
        pol_w = min(240.0, max(148.0, avail_for_polaroid))
        pol_h = min(134.0, max(96.0, h - 22.0))
        group_w = pol_w + sticker_w - overlap_x
        pol_x = max(8.0, (w - group_w) / 2.0 - 2.0)
        pol_y = (h - pol_h) / 2.0 - 1.0
        return QRectF(pol_x, pol_y, pol_w, pol_h)

    def mascot_target_rect(self) -> QRectF:
        w = float(max(1, self.width()))
        h = float(max(1, self.height()))
        if not self.has_site_preview:
            target_h = min(STAGE_STICKER_TARGET_HEIGHT, max(38.0, h - 18.0))
            target_w = target_h * STICKER_ASPECT_RATIO
            max_w = max(48.0, w - 12.0)
            if target_w > max_w:
                target_w = max_w
                target_h = target_w / STICKER_ASPECT_RATIO
            x = (w - target_w) / 2.0
            y = max(0.0, (h - target_h) / 2.0 - 1.0)
            return QRectF(x, y, target_w, target_h)

        pol_rect = self.polaroid_frame_rect()
        sticker_w, sticker_h = self._breakout_sticker_size(w, h)
        overlap_x = sticker_w * 0.35
        x = max(0.0, min(w - sticker_w - 2.0, pol_rect.right() - overlap_x))
        y = max(0.0, min(h - sticker_h - 1.0, pol_rect.bottom() - sticker_h + 10.0))
        return QRectF(x, y, sticker_w, sticker_h)

    def _local_polaroid_rects(self, pol_w: float, pol_h: float) -> tuple[QRectF, QRectF, QRectF, QRectF]:
        local_frame = QRectF(-pol_w / 2.0, -pol_h / 2.0, pol_w, pol_h)
        local_photo = QRectF(
            -pol_w / 2.0 + 5.5,
            -pol_h / 2.0 + 5.5,
            max(8.0, pol_w - 11.0),
            max(8.0, pol_h - 17.0),
        )
        tape_w = min(40.0, max(26.0, pol_w * 0.17))
        local_tape = QRectF(-tape_w / 2.0, local_frame.top() - 2.6, tape_w, 6.2)
        text_w = float(QFontMetrics(self._badge_font).horizontalAdvance(self.polaroid_badge_text))
        badge_w = min(max(44.0, local_photo.width() - 10.0), 14.0 + text_w + 6.5)
        local_badge = QRectF(local_photo.left() + 5.0, local_photo.top() + 5.0, badge_w, 15.0)
        return local_frame, local_photo, local_tape, local_badge

    def polaroid_badge_stage_rect(self) -> QRectF:
        if not self.has_site_preview:
            return QRectF()
        pol_rect = self.polaroid_frame_rect()
        _frame, _photo, _tape, local_badge = self._local_polaroid_rects(pol_rect.width(), pol_rect.height())
        xf = QTransform()
        xf.translate(pol_rect.center().x(), pol_rect.center().y())
        xf.rotate(self.polaroid_angle_deg)
        return xf.mapRect(local_badge)

    def render_layer_image(
        self,
        layer: str = "composite",
        *,
        size: QSize | None = None,
        include_border: bool | None = None,
        include_base: bool | None = None,
        include_prop: bool | None = None,
    ) -> QImage:
        key = str(layer or "composite").strip().casefold().replace("+", "_").replace("-", "_")
        if key not in self._LAYER_PRESETS:
            raise ValueError(f"Unsupported sticker render layer: {layer!r}")
        preset_border, preset_base, preset_prop = self._LAYER_PRESETS[key]
        if include_border is not None or include_base is not None or include_prop is not None:
            draw_border = bool(include_border) if include_border is not None else False
            draw_base = bool(include_base) if include_base is not None else True
            draw_prop = bool(include_prop) if include_prop is not None else True
        else:
            draw_border, draw_base, draw_prop = preset_border, preset_base, preset_prop

        if size is not None:
            w = max(1, size.width())
            h = max(1, size.height())
            fit_h = min(float(h), float(w) / STICKER_ASPECT_RATIO)
            fit_w = fit_h * STICKER_ASPECT_RATIO
            target = QRectF((float(w) - fit_w) / 2.0, (float(h) - fit_h) / 2.0, fit_w, fit_h)
        else:
            w = max(1, self.width())
            h = max(1, self.height())
            target = self.mascot_target_rect()

        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if draw_border and self._border_renderer.isValid():
            self._border_renderer.render(painter, target)
        if draw_base and self._base_renderer.isValid():
            self._base_renderer.render(painter, target)
        if draw_prop and self._prop_renderer.isValid():
            self._prop_renderer.render(painter, target)
        painter.end()
        return img

    def _cropped_polaroid_photo(self, photo_w: float, photo_h: float) -> QPixmap | None:
        if not self.has_site_preview or self._preview_source is None:
            return None
        eff_dpr = max(2.0, float(self.devicePixelRatioF()))
        target_w = max(1, round(photo_w * eff_dpr))
        target_h = max(1, round(photo_h * eff_dpr))
        key = (target_w, target_h, eff_dpr)
        if self._cached_photo_key != key or self._cached_photo_pixmap is None:
            scaled = self._preview_source.scaled(
                QSize(target_w, target_h),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            crop_x = max(0, (scaled.width() - target_w) // 2)
            crop_y = max(0, (scaled.height() - target_h) // 2)
            cropped = scaled.copy(crop_x, crop_y, target_w, target_h)
            cropped.setDevicePixelRatio(eff_dpr)
            self._cached_photo_key = key
            self._cached_photo_pixmap = cropped
        return self._cached_photo_pixmap

    def _paint_polaroid(self, painter: QPainter) -> None:
        pol_rect = self.polaroid_frame_rect()
        local_frame, local_photo, local_tape, local_badge = self._local_polaroid_rects(
            pol_rect.width(),
            pol_rect.height(),
        )
        photo_pm = self._cropped_polaroid_photo(local_photo.width(), local_photo.height())
        if photo_pm is None:
            return

        pol_tokens = polaroid_frame_tokens()

        painter.save()
        painter.translate(pol_rect.center())
        painter.rotate(self.polaroid_angle_deg)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_css(pol_tokens["shadow"]))
        painter.drawRoundedRect(local_frame.translated(1.2, 2.8), 6.0, 6.0)

        painter.setBrush(qcolor_from_css(pol_tokens["bg"]))
        painter.setPen(QPen(qcolor_from_css(pol_tokens["border"]), 1.0))
        painter.drawRoundedRect(local_frame, 5.5, 5.5)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(local_photo, 3.0, 3.0)
        painter.save()
        painter.setClipPath(clip_path)
        painter.drawPixmap(local_photo, photo_pm, QRectF(0.0, 0.0, float(photo_pm.width()), float(photo_pm.height())))
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(qcolor_from_css(pol_tokens["inner_border"]), 1.0))
        painter.drawRoundedRect(local_photo, 3.0, 3.0)

        # Subtle masking-tape tab pinning the top center of the Polaroid
        painter.setBrush(qcolor_from_css(pol_tokens["tape_bg"]))
        painter.setPen(QPen(qcolor_from_css(pol_tokens["tape_border"]), 0.8))
        painter.drawRoundedRect(local_tape, 1.6, 1.6)

        # Crisp top-left LIVE PREVIEW badge inside the Polaroid frame
        painter.setBrush(qcolor_from_css(pol_tokens["badge_bg"]))
        painter.setPen(QPen(qcolor_from_css(pol_tokens["badge_border"]), 0.9))
        painter.drawRoundedRect(local_badge, 4.5, 4.5)

        dot_rect = QRectF(local_badge.left() + 5.5, local_badge.center().y() - 2.25, 4.5, 4.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor_from_css(pol_tokens["badge_dot"]))
        painter.drawEllipse(dot_rect)

        painter.setFont(self._badge_font)
        painter.setPen(qcolor_from_css(pol_tokens["badge_fg"]))
        text_rect = QRectF(
            local_badge.left() + 13.5,
            local_badge.top(),
            max(0.0, local_badge.width() - 17.5),
            local_badge.height(),
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.polaroid_badge_text,
        )
        painter.restore()

    def _paint_mascot(self, painter: QPainter, tokens: dict[str, str]) -> None:
        target = self.mascot_target_rect()
        if self.has_site_preview:
            scrim_center = QPointF(
                target.left() + target.width() * 0.36,
                target.top() + target.height() * 0.62,
            )
            scrim_radius = max(target.width(), target.height()) * 0.56
            base_bg = qcolor_from_css(tokens["CARD_BG"])
            center_c = QColor(base_bg)
            center_c.setAlpha(155)
            mid_c = QColor(base_bg)
            mid_c.setAlpha(72)
            edge_c = QColor(base_bg)
            edge_c.setAlpha(0)
            grad = QRadialGradient(scrim_center, scrim_radius)
            grad.setColorAt(0.0, center_c)
            grad.setColorAt(0.55, mid_c)
            grad.setColorAt(1.0, edge_c)
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawEllipse(scrim_center, scrim_radius, scrim_radius * 0.78)
            painter.restore()
        rendered_any = False
        if self._border_renderer.isValid():
            self._border_renderer.render(painter, target)
            rendered_any = True
        if self._base_renderer.isValid():
            self._base_renderer.render(painter, target)
            rendered_any = True
        if self._prop_renderer.isValid():
            self._prop_renderer.render(painter, target)
            rendered_any = True
        if rendered_any:
            return

        fallback_color = qcolor_from_css(tokens["ICON_CHIP_FG"])
        fallback_size = QSize(52, 52)
        icon_rect = QRect(0, 0, fallback_size.width(), fallback_size.height())
        icon_rect.moveCenter(target.toRect().center())
        self.fallback_icon.icon(color=fallback_color).paint(painter, icon_rect)

    def paintEvent(self, _event) -> None:
        if self.width() <= 0 or self.height() <= 0:
            return
        tokens = current_theme_tokens()
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        if self.has_site_preview:
            self._paint_polaroid(painter)

        self._paint_mascot(painter, tokens)


class JsoneriServiceCard(CardWidget):
    check_requested = Signal(str)
    open_requested = Signal(str)

    def __init__(
        self,
        service: ServiceViewModel,
        *,
        checking: bool = False,
        animate_checking: bool = False,
        preview_pixmap: QPixmap | None = None,
        parent: QWidget | None = None,
    ):
        self.stage: JsoneriMascotSvgStage | None = None
        self.mascot_stage: JsoneriMascotSvgStage | None = None
        self.service = service
        self._preview_pixmap = preview_pixmap
        self._is_checking = bool(checking)
        self._animate_checking = bool(animate_checking)
        self._tear_wave_phase = 0.0
        super().__init__(parent)

        self.setObjectName("JsoneriServiceCard")
        self.setProperty("cardState", service.card_state.value)
        self.setAutoFillBackground(False)
        self.setBorderRadius(TICKET_CORNER_RADIUS)
        self.setMinimumSize(CARD_MIN_WIDTH, CARD_HEIGHT)
        self.setFixedHeight(CARD_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.archetype = resolve_palace_archetype(service.icon, service.name, service.label)
        self.service_icon = jsoneri_service_icon(service.icon, service.name, service.label)

        self._tear_wave_timer = QTimer(self)
        self._tear_wave_timer.setInterval(TEAR_WAVE_INTERVAL_MS)
        self._tear_wave_timer.timeout.connect(self._on_tear_wave_tick)

        self._setup_ui()
        self._snap_background_color()
        self_ref = weakref.ref(self)

        def _theme_cb(_theme: CustTheme) -> None:
            card = self_ref()
            if card is None or not shiboken6.isValid(card):
                theme_mgr.unsubscribe(_theme_cb)
                return
            card.refresh_theme()

        self._theme_listener = _theme_cb
        theme_mgr.subscribe(_theme_cb)
        self.destroyed.connect(lambda *_args, cb=_theme_cb: theme_mgr.unsubscribe(cb))

        if self._is_checking:
            self.show_checking(animated=animate_checking)

    @property
    def is_checking(self) -> bool:
        return self._is_checking

    @property
    def tear_wave_phase(self) -> float:
        return self._tear_wave_phase

    def tear_split_y(self) -> float:
        return float(self.height() - TICKET_STUB_HEIGHT)

    def ticket_path(self) -> QPainterPath:
        return build_pass_ticket_path(
            float(self.width()),
            float(self.height()),
            corner_radius=float(self.borderRadius),
            notch_radius=float(TICKET_NOTCH_RADIUS),
            stub_height=float(TICKET_STUB_HEIGHT),
        )

    def dispose(self) -> None:
        theme_mgr.unsubscribe(self._theme_listener)
        self._tear_wave_timer.stop()
        if self.stage is not None and shiboken6.isValid(self.stage):
            self.stage.pause_animation()
        if shiboken6.isValid(self.backgroundColorAni):
            self.backgroundColorAni.stop()
        styleSheetManager.deregister(self)
        for child in self.findChildren(QWidget):
            styleSheetManager.deregister(child)
        self.hide()
        self.setParent(None)
        self.deleteLater()

    def _is_invalid_state(self) -> bool:
        return self.service.card_state == ServiceCardState.INVALID and not self._is_checking

    def _normalBackgroundColor(self) -> QColor:
        tokens = current_theme_tokens()
        key = "CARD_BG_INVALID" if self._is_invalid_state() else "CARD_BG"
        return qcolor_from_css(tokens[key])

    def _hoverBackgroundColor(self) -> QColor:
        tokens = current_theme_tokens()
        key = "CARD_BG_INVALID_HOVER" if self._is_invalid_state() else "CARD_BG_HOVER"
        return qcolor_from_css(tokens[key])

    def _pressedBackgroundColor(self) -> QColor:
        tokens = current_theme_tokens()
        key = "CARD_BG_INVALID_PRESSED" if self._is_invalid_state() else "CARD_BG_PRESSED"
        return qcolor_from_css(tokens[key])

    def _target_background_color(self) -> QColor:
        if not self.isEnabled():
            return self._disabledBackgroundColor()
        if self.isPressed:
            return self._pressedBackgroundColor()
        if self.isHover:
            return self._hoverBackgroundColor()
        return self._normalBackgroundColor()

    def _snap_background_color(self) -> None:
        if not shiboken6.isValid(self) or not shiboken6.isValid(self.backgroundColorAni):
            return
        self.backgroundColorAni.stop()
        self.setBackgroundColor(self._target_background_color())

    def _chip_icon(self) -> FluentIconBase:
        raw_icon = str(self.service.icon or "").strip().casefold()
        if self.service.card_state == ServiceCardState.PLACEHOLDER and raw_icon in {"", "lock"}:
            return AcggrIcon.JSONERI_LOCK
        return self.service_icon

    def _update_chip_pixmap(self) -> None:
        tokens = current_theme_tokens()
        fg = qcolor_from_css(tokens["ICON_CHIP_FG"])
        dpr = max(1.0, float(self.devicePixelRatioF()))
        px_side = max(16, round(16 * dpr))
        pm = QPixmap(px_side, px_side)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        icon_painter = QPainter(pm)
        icon_painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self._chip_icon().icon(color=fg).paint(icon_painter, QRect(0, 0, 16, 16))
        icon_painter.end()
        self.icon_label.setPixmap(pm)

    def refresh_theme(self) -> None:
        if not shiboken6.isValid(self):
            return
        self._snap_background_color()
        tokens = current_theme_tokens()
        title_c = qcolor_from_css(tokens["TITLE_TEXT"])
        msg_c = qcolor_from_css(tokens["RESPONSE_MESSAGE"])
        detail_c = qcolor_from_css(tokens["RESPONSE_DETAIL"])
        self.title_label.setTextColor(title_c, title_c)
        self.response_message_label.setTextColor(msg_c, msg_c)
        self.response_detail_label.setTextColor(detail_c, detail_c)
        self._update_chip_pixmap()
        if self.stage is not None:
            self.stage.update()
        self.status_pill.update()
        self.action_button.update()
        self.update()

    def _sync_tear_wave_timer(self) -> None:
        if self._is_checking and self.isVisible():
            if not self._tear_wave_timer.isActive():
                self._tear_wave_timer.start()
        elif self._tear_wave_timer.isActive():
            self._tear_wave_timer.stop()

    def _on_tear_wave_tick(self) -> None:
        if not shiboken6.isValid(self) or not self._is_checking:
            self._tear_wave_timer.stop()
            return
        self.advance_tear_wave(TEAR_WAVE_PHASE_STEP)

    def advance_tear_wave(self, delta: float = TEAR_WAVE_PHASE_STEP) -> None:
        self._tear_wave_phase = (self._tear_wave_phase + delta) % (2.0 * math.pi)
        y_band = max(0, int(self.tear_split_y() - 10.0))
        self.update(QRect(0, y_band, self.width(), 20))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_tear_wave_timer()

    def hideEvent(self, event) -> None:
        self._tear_wave_timer.stop()
        super().hideEvent(event)

    def _paint_tear_divider(self, painter: QPainter, w: float, y_split: float, tokens: dict[str, str]) -> None:
        x0 = 0.5 + float(TICKET_NOTCH_RADIUS) + 4.5
        x1 = w - 0.5 - float(TICKET_NOTCH_RADIUS) - 4.5
        if x1 <= x0 + 4.0:
            return

        if not self._is_checking:
            tear_key = "TEAR_LINE_INVALID" if self._is_invalid_state() else "TEAR_LINE"
            pen = QPen(qcolor_from_css(tokens[tear_key]), 1.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setDashPattern([3.5, 4.0])
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(x0, y_split), QPointF(x1, y_split))
            return

        span = x1 - x0
        steps = max(56, int(span / 2.0))
        wave_path = QPainterPath(QPointF(x0, y_split))
        for idx in range(1, steps + 1):
            u = idx / float(steps)
            envelope = 0.5 * (1.0 - math.cos(2.0 * math.pi * u))
            harmonic = (
                0.80 * math.sin(2.0 * math.pi * 3.0 * u - self._tear_wave_phase)
                + 0.20 * math.sin(2.0 * math.pi * 6.0 * u - 1.65 * self._tear_wave_phase)
            )
            y = y_split + TEAR_WAVE_AMPLITUDE * envelope * harmonic
            wave_path.lineTo(x0 + u * span, y)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        glow_color = qcolor_from_css(tokens["TEAR_WAVE_GLOW"])
        glow_zero = QColor(glow_color)
        glow_zero.setAlpha(0)
        glow_grad = QLinearGradient(x0, y_split, x1, y_split)
        glow_grad.setColorAt(0.0, glow_zero)
        glow_grad.setColorAt(0.14, glow_color)
        glow_grad.setColorAt(0.86, glow_color)
        glow_grad.setColorAt(1.0, glow_zero)
        glow_pen = QPen(glow_grad, 4.0)
        glow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(wave_path, glow_pen)

        core_color = qcolor_from_css(tokens["TEAR_WAVE_CORE"])
        accent_color = qcolor_from_css(tokens["TEAR_WAVE_ACCENT"])
        edge_color = QColor(accent_color)
        edge_color.setAlpha(40)
        core_grad = QLinearGradient(x0, y_split, x1, y_split)
        core_grad.setColorAt(0.0, edge_color)
        core_grad.setColorAt(0.12, accent_color)
        core_grad.setColorAt(0.50, core_color)
        core_grad.setColorAt(0.88, accent_color)
        core_grad.setColorAt(1.0, edge_color)
        core_pen = QPen(core_grad, 1.85)
        core_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        core_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(wave_path, core_pen)

    def paintEvent(self, _event) -> None:
        w = float(self.width())
        h = float(self.height())
        if w <= 2.0 or h <= 2.0:
            return

        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)

        path = self.ticket_path()
        tokens = current_theme_tokens()

        painter.fillPath(path, self.backgroundColor)

        y_split = self.tear_split_y()
        painter.save()
        painter.setClipPath(path)
        self._paint_tear_divider(painter, w, y_split, tokens)
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._is_invalid_state():
            painter.strokePath(path, QPen(qcolor_from_css(tokens["CARD_BORDER_INVALID"]), 1.0))
            return
        if self.isHover:
            painter.strokePath(path, QPen(qcolor_from_css(tokens["CARD_BORDER_HOVER"]), 1.0))
            return

        r = float(self.borderRadius)
        painter.strokePath(path, QPen(qcolor_from_css(tokens["CARD_BORDER"]), 1.0))

        painter.save()
        painter.setClipRect(QRectF(0.0, 0.0, w, r + 1.5))
        painter.strokePath(path, QPen(qcolor_from_css(tokens["CARD_BORDER_TOP"]), 1.0))
        painter.restore()

        painter.save()
        painter.setClipRect(QRectF(0.0, max(0.0, h - r - 1.5), w, r + 1.5))
        painter.strokePath(path, QPen(qcolor_from_css(tokens["CARD_BORDER_BOTTOM"]), 1.0))
        painter.restore()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        tokens = current_theme_tokens()

        # Zone 1: Header (12px top + 28px header + 6px gap = 46px)
        header_wrap = QWidget(self)
        header_wrap.setObjectName("JsoneriServiceCardHeader")
        header_wrap.setFixedHeight(12 + CARD_HEADER_HEIGHT + 6)
        header_layout = QHBoxLayout(header_wrap)
        header_layout.setContentsMargins(16, 12, 16, 6)
        header_layout.setSpacing(10)

        self.icon_chip = QFrame(header_wrap)
        self.icon_chip.setObjectName("JsoneriServiceIconChip")
        self.icon_chip.setFixedSize(CARD_ICON_CHIP_SIZE, CARD_ICON_CHIP_SIZE)
        chip_layout = QHBoxLayout(self.icon_chip)
        chip_layout.setContentsMargins(0, 0, 0, 0)
        chip_layout.setSpacing(0)
        self.icon_label = QLabel(self.icon_chip)
        self.icon_label.setObjectName("JsoneriServiceCardIcon")
        self.icon_label.setFixedSize(16, 16)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._update_chip_pixmap()
        chip_layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignCenter)

        self.title_label = _ElidedStrongLabel(self.service.label, header_wrap)
        self.title_label.setObjectName("JsoneriServiceCardTitle")
        title_c = qcolor_from_css(tokens["TITLE_TEXT"])
        self.title_label.setTextColor(title_c, title_c)

        self.status_pill = JsoneriStatusPill(self.service.card_state, checking=self._is_checking, parent=header_wrap)

        header_layout.addWidget(self.icon_chip)
        header_layout.addWidget(self.title_label, 1)
        header_layout.addWidget(self.status_pill)
        root.addWidget(header_wrap)

        # Zone 2: Pure Negative-Space Mascot + Optional -2.0 deg Polaroid Breakout Stage (158px)
        stage_wrap = QWidget(self)
        stage_wrap.setFixedHeight(CARD_STAGE_HEIGHT)
        stage_wrap_layout = QHBoxLayout(stage_wrap)
        stage_wrap_layout.setContentsMargins(14, 0, 14, 0)
        stage_wrap_layout.setSpacing(0)

        self.stage = JsoneriMascotSvgStage(
            self.service,
            checking=self._is_checking,
            preview_pixmap=self._preview_pixmap,
            fallback_icon=self._chip_icon(),
            parent=stage_wrap,
        )
        self.mascot_stage = self.stage
        stage_wrap_layout.addWidget(self.stage, 1)
        root.addWidget(stage_wrap)

        # 10px tear-line clearance band (46 + 158 + 10 = 214 == y_split = 268 - 54)
        root.addSpacing(10)

        # Zone 3: Ticket Stub Footer (54px below y_split)
        self.footer = QWidget(self)
        self.footer.setObjectName("JsoneriServiceCardFooter")
        self.footer.setFixedHeight(TICKET_STUB_HEIGHT)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(16, 7, 16, 9)
        footer_layout.setSpacing(10)

        caption_col = QVBoxLayout()
        caption_col.setContentsMargins(0, 0, 0, 0)
        caption_col.setSpacing(2)

        primary_caption = self.service.response_message or self.service.description or self.service.card_state_label
        secondary_caption = self.service.response_detail or " · ".join(
            part for part in (self.service.available_ratio, self.service.freshness_label)
            if part and part != "not refreshed"
        )

        msg_c = qcolor_from_css(tokens["RESPONSE_MESSAGE"])
        detail_c = qcolor_from_css(tokens["RESPONSE_DETAIL"])

        self.response_message_label = _ElidedCaptionLabel(primary_caption, self.footer, bold=True)
        self.response_message_label.setObjectName("JsoneriCardResponseMessage")
        self.response_message_label.setTextColor(msg_c, msg_c)

        self.response_detail_label = _ElidedCaptionLabel(secondary_caption, self.footer, bold=False)
        self.response_detail_label.setObjectName("JsoneriCardResponseDetail")
        self.response_detail_label.setTextColor(detail_c, detail_c)
        self.response_detail_label.setVisible(bool(secondary_caption))

        caption_col.addStretch(1)
        caption_col.addWidget(self.response_message_label)
        if secondary_caption:
            caption_col.addWidget(self.response_detail_label)
        caption_col.addStretch(1)

        self.action_button = self._build_action_button(self.footer)
        footer_layout.addLayout(caption_col, 1)
        footer_layout.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self.footer)

    def _build_action_button(self, parent: QWidget) -> PushButton:
        state = self.service.card_state
        if state == ServiceCardState.SUCCESS:
            open_label = _resolve_tr(qtTrId("jsoneri.gate.open"))
            button: PushButton = JsoneriBrandPrimaryButton(AcggrIcon.JSONERI_EXPAND, open_label, parent)
            button.setObjectName("JsoneriActionButton_expandBtn")
            button.setToolTip(open_label)
            button.setEnabled(self.service.can_open and not self._is_checking)
            button.clicked.connect(lambda: self.open_requested.emit(self.service.name))
        elif state == ServiceCardState.INVALID:
            recheck_label = _resolve_tr(qtTrId("jsoneri.gate.recheck"))
            button = JsoneriSecondaryPillButton(AcggrIcon.JSONERI_RECHECK, recheck_label, parent)
            button.setObjectName("JsoneriActionButton_reCheckBtn")
            button.setToolTip(recheck_label)
            button.setEnabled(not self._is_checking)
            button.clicked.connect(lambda: self.check_requested.emit(self.service.name))
        elif state == ServiceCardState.NORMAL:
            check_label = _resolve_tr(qtTrId("jsoneri.gate.check"))
            button = JsoneriSecondaryPillButton(AcggrIcon.JSONERI_CHECK, check_label, parent)
            button.setObjectName("JsoneriActionButton_checkBtn")
            button.setToolTip(check_label)
            button.setEnabled(not self._is_checking)
            button.clicked.connect(lambda: self.check_requested.emit(self.service.name))
        else:
            button = JsoneriSecondaryPillButton(AcggrIcon.JSONERI_LOCK, "Locked", parent, locked=True)
            button.setObjectName("JsoneriActionButton_lockPlaceholder")
            button.setEnabled(False)

        button.setFixedHeight(ACTION_BUTTON_HEIGHT)
        button.setIconSize(QSize(15, 15))
        label_w = QFontMetrics(button.font()).horizontalAdvance(button.text())
        button.setMinimumWidth(max(88, 12 + 15 + 6 + label_w + 14))
        if button.isEnabled():
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def show_checking(self, *, animated: bool = False) -> None:
        self._is_checking = True
        self._animate_checking = bool(animated)
        self._snap_background_color()
        self.status_pill.set_checking(True)
        self.action_button.setEnabled(False)
        self.action_button.setCursor(Qt.CursorShape.ArrowCursor)
        if self.stage is not None:
            self.stage.set_checking(True)
        self._sync_tear_wave_timer()
        self.update()


class JsoneriPalacesProbeInterface(QFrame):
    info_bar_orient = Qt.Orientation.Horizontal

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.parent_window = parent
        self.setObjectName("JsoneriPalacesProbeInterface")
        self.store = JsoneriPalacesDashboardStore()
        self.client = JsoneriPalacesProbeApiClient(parent=self)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(30_000)
        self.poll_timer.timeout.connect(self.refresh_status)
        self._cards: dict[str, JsoneriServiceCard] = {}
        self._checking_service_names: set[str] = set()
        self._checking_animate_once: set[str] = set()
        self._last_column_count = 0
        self._render_pending = False
        self._ui_ready = False
        self._resize_render_timer = QTimer(self)
        self._resize_render_timer.setSingleShot(True)
        self._resize_render_timer.setInterval(0)
        self._resize_render_timer.timeout.connect(self._render)
        self.preview_cache = JsoneriPreviewCache()
        self._setup_ui()
        self.browser_controller = JsoneriServicesStatusBrowserController(
            self, self.client, preview_cache=self.preview_cache,
            window_factory=self._open_in_web_interface,
        )
        self._connect_runtime()
        self_ref = weakref.ref(self)

        def _iface_theme_cb(theme: CustTheme) -> None:
            iface = self_ref()
            if iface is None or not shiboken6.isValid(iface):
                theme_mgr.unsubscribe(_iface_theme_cb)
                return
            iface._on_theme_changed(theme)

        self._theme_listener = _iface_theme_cb
        theme_mgr.subscribe(_iface_theme_cb)
        self.destroyed.connect(lambda *_args, cb=_iface_theme_cb: theme_mgr.unsubscribe(cb))
        self.refresh_config(fetch=False)

    def _on_theme_changed(self, _theme: CustTheme) -> None:
        if not self._ui_ready or not shiboken6.isValid(self):
            return
        self.setStyleSheet(build_interface_stylesheet())
        tokens = current_theme_tokens()
        title_c = qcolor_from_css(tokens["TITLE_TEXT"])
        subtle_c = qcolor_from_css(tokens["SUBTLE_TEXT"])
        self.title_label.setTextColor(title_c, title_c)
        self.connection_label.setTextColor(subtle_c, subtle_c)
        self.loading_label.setTextColor(subtle_c, subtle_c)
        self.state_message_label.setTextColor(subtle_c, subtle_c)
        view_model = self.store.view_model()
        self._render_header(view_model)
        for card in tuple(self._cards.values()):
            card.refresh_theme()
        self.update()

    def _open_in_web_interface(self, service_name: str = "", url: str = ""):
        """window_factory for the station browser controller: land the tab in the
        web interface's tab strip instead of a popup BrowserWindow."""
        script_window = self.parent_window
        if script_window is None:
            raise RuntimeError("jsoneriPalacesProbe requires the main window as parent_window.")
        web_interface = script_window._materialize_interface("web")
        return web_interface.open_service_tab(service_name, url)

    def refresh_config(self, *, fetch: bool = True) -> None:
        config = script_conf.jsoneriPalacesProbe or {}
        token = str(config.get("token") or "")
        self.client.configure(base_url=JSONERI_PALACES_PROBE_API_URL, token=token)
        self.store.set_configured(self.client.is_configured)
        if self.client.is_configured:
            if self.isVisible() and not self.poll_timer.isActive():
                self.poll_timer.start()
            if fetch:
                self.refresh_status()
            else:
                self._render()
            return
        self.poll_timer.stop()
        self._render()

    def save_token(self, token: str) -> None:
        token = str(token or "").strip()
        script_conf.update(jsoneriPalacesProbe={"token": token})
        self.refresh_config(fetch=True)
        InfoBar.success(
            title="", content=_resolve_tr(qtTrId("settings.jsoneri.token_saved")), orient=self.info_bar_orient,
            isClosable=True, position=InfoBarPosition.BOTTOM, duration=2500, parent=self,
        )

    def refresh_status(self) -> None:
        if not self.client.is_configured:
            self.refresh_config(fetch=False)
            return
        if self.client.status_in_flight:
            self._render()
            return
        generation = self.store.begin_poll()
        self._render()
        self.client.fetch_status(generation)

    def close_service_window(self) -> None:
        self.browser_controller.close_window()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.client.is_configured:
            self.refresh_status()
            self.poll_timer.start()

    def hideEvent(self, event) -> None:
        self.poll_timer.stop()
        self.loading_ring.stop()
        self.connection_ring.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._ui_ready and self._grid_columns() != self._last_column_count and not self._render_pending:
            self._render_pending = True
            self._resize_render_timer.start()

    def _setup_ui(self) -> None:
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(*CARD_LAYOUT_MARGINS)
        self.root_layout.setSpacing(CARD_LAYOUT_SPACING)

        tokens = current_theme_tokens()
        title_c = qcolor_from_css(tokens["TITLE_TEXT"])
        subtle_c = qcolor_from_css(tokens["SUBTLE_TEXT"])

        self.header = QFrame(self)
        self.header.setObjectName("JsoneriPalacesProbeHeader")
        self.header.setFixedHeight(52)
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(14, 10, 14, 10)
        header_layout.setSpacing(10)

        self.header_chip = QFrame(self.header)
        self.header_chip.setObjectName("JsoneriPalacesHeaderChip")
        self.header_chip.setFixedSize(32, 32)
        header_chip_layout = QHBoxLayout(self.header_chip)
        header_chip_layout.setContentsMargins(0, 0, 0, 0)
        header_chip_layout.setSpacing(0)
        self.header_icon = IconWidget(FIF.CLOUD, self.header_chip)
        self.header_icon.setFixedSize(18, 18)
        header_chip_layout.addWidget(self.header_icon, 0, Qt.AlignmentFlag.AlignCenter)

        self.title_label = StrongBodyLabel(_resolve_tr(qtTrId("jsoneri.header.title")), self.header)
        self.title_label.setObjectName("JsoneriPalacesTitle")
        self.title_label.pixelFontSize = 16
        self.title_label.setTextColor(title_c, title_c)
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        self.connection_pill = QFrame(self.header)
        self.connection_pill.setObjectName("JsoneriPalacesConnectionPill")
        self.connection_pill.setFixedHeight(28)
        self.connection_pill.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        pill_layout = QHBoxLayout(self.connection_pill)
        pill_layout.setContentsMargins(10, 4, 10, 4)
        pill_layout.setSpacing(6)
        self.connection_ring = IndeterminateProgressRing(self.connection_pill, start=False)
        self.connection_ring.setObjectName("JsoneriPalacesConnectionRing")
        self.connection_ring.setFixedSize(HEADER_RING_SIZE, HEADER_RING_SIZE)
        self.connection_ring.setStrokeWidth(HEADER_RING_STROKE)
        self.connection_ring.setCustomBarColor("#d97706", "#fbbf24")
        self.connection_ring.hide()
        self.connection_dot = QLabel(self.connection_pill)
        self.connection_dot.setObjectName("JsoneriPalacesConnectionDot")
        self.connection_dot.setFixedSize(8, 8)
        self.connection_label = CaptionLabel("", self.connection_pill)
        self.connection_label.setObjectName("JsoneriPalacesConnectionLabel")
        self.connection_label.setTextColor(subtle_c, subtle_c)
        self.connection_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.connection_label.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        pill_layout.addWidget(self.connection_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        pill_layout.addWidget(self.connection_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        pill_layout.addWidget(self.connection_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.refresh_button = ToolButton(FIF.SYNC, self.header)
        self.refresh_button.setFixedSize(32, 32)
        self.refresh_button.setToolTip(_resolve_tr(qtTrId("jsoneri.header.refresh_status")))
        self.refresh_button.clicked.connect(self.refresh_status)

        header_layout.addWidget(self.header_chip)
        header_layout.addWidget(self.title_label)
        header_layout.addStretch(1)
        header_layout.addWidget(self.connection_pill)
        header_layout.addWidget(self.refresh_button)
        self.root_layout.addWidget(self.header)

        self.card_surface = QFrame(self)
        self.card_surface.setObjectName("JsoneriPalacesCardSurface")
        card_surface_layout = QVBoxLayout(self.card_surface)
        card_surface_layout.setContentsMargins(0, 0, 0, 0)
        card_surface_layout.setSpacing(10)

        self.loading_shell = QFrame(self.card_surface)
        self.loading_shell.setObjectName("JsoneriPalacesLoadingShell")
        loading_layout = QVBoxLayout(self.loading_shell)
        loading_layout.setContentsMargins(0, 0, 0, 0)
        loading_layout.setSpacing(12)
        loading_layout.addStretch(1)
        self.loading_ring = IndeterminateProgressRing(self.loading_shell, start=False)
        self.loading_ring.setObjectName("JsoneriPalacesLoadingRing")
        self.loading_ring.setFixedSize(LOADER_RING_SIZE, LOADER_RING_SIZE)
        self.loading_ring.setStrokeWidth(LOADER_RING_STROKE)
        self.loading_label = BodyLabel("", self.loading_shell)
        self.loading_label.setObjectName("JsoneriPalacesLoadingLabel")
        self.loading_label.setTextColor(subtle_c, subtle_c)
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        loading_layout.addWidget(self.loading_ring, 0, Qt.AlignmentFlag.AlignHCenter)
        loading_layout.addWidget(self.loading_label, 0, Qt.AlignmentFlag.AlignHCenter)
        loading_layout.addStretch(1)
        self.loading_shell.hide()
        card_surface_layout.addWidget(self.loading_shell, 1)

        self.state_message_label = CaptionLabel("", self.card_surface)
        self.state_message_label.setObjectName("JsoneriPalacesStateMessage")
        self.state_message_label.setTextColor(subtle_c, subtle_c)
        self.state_message_label.setWordWrap(True)
        self.state_message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_message_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        card_surface_layout.addWidget(self.state_message_label)

        self.card_scroll = SmoothScrollArea(self.card_surface)
        self.card_scroll.setObjectName("JsoneriPalacesCardScroll")
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.card_scroll.enableTransparentBackground()

        self.card_grid_host = QWidget(self.card_scroll)
        self.card_grid_host.setObjectName("JsoneriPalacesCardGridHost")
        self.card_grid_layout = QGridLayout(self.card_grid_host)
        self.card_grid_layout.setContentsMargins(2, 2, 10, 16)
        self.card_grid_layout.setHorizontalSpacing(16)
        self.card_grid_layout.setVerticalSpacing(16)
        self.card_grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.card_scroll.setWidget(self.card_grid_host)
        card_surface_layout.addWidget(self.card_scroll, 1)

        self.root_layout.addWidget(self.card_surface, 1)
        self._ui_ready = True
        self.setStyleSheet(build_interface_stylesheet())

    def reload_station_window(self) -> int:
        """Reload open station tabs after storage directory changes."""
        return self.browser_controller.reload_service_window()

    def _connect_runtime(self) -> None:
        self.client.status_received.connect(self._on_status_received)
        self.client.status_unreachable.connect(self._on_status_unreachable)
        self.client.route_received.connect(self._on_route_received)
        self.client.route_failed.connect(self._on_route_failed)
        self.client.suspect_reported.connect(self._on_suspect_reported)
        self.client.suspect_failed.connect(self._on_suspect_failed)
        self.browser_controller.preview_captured.connect(self._on_preview_captured)

    def _trigger_service_check(self, service_name: str) -> None:
        service = str(service_name or "").strip()
        if not service:
            raise ValueError("service_name must be a non-empty string.")
        self._checking_service_names.add(service)
        self._checking_animate_once.add(service)
        self.refresh_status()

    def _open_service(self, service_name: str) -> None:
        service = self._service_vm_by_name(service_name)
        if service.card_state != ServiceCardState.SUCCESS or not service.can_open:
            InfoBar.warning(
                title="", content=service.response_message, orient=self.info_bar_orient, isClosable=True,
                position=InfoBarPosition.BOTTOM, duration=3000, parent=self,
            )
            return
        self.store.select_service(service.name)
        self.store.begin_route(service.name)
        known_route_url = service.route_url or ""
        if known_route_url:
            self.store.route_received(service.name, known_route_url)
        self.browser_controller.open_service(service.name, url=known_route_url or None)
        self._render()

    def _service_vm_by_name(self, service_name: str) -> ServiceViewModel:
        service = str(service_name or "").strip()
        for entry in self.store.view_model().services:
            if entry.name == service:
                return entry
        raise ValueError(f"Unknown Jsoneri service: {service}")

    def _on_status_received(self, generation: int, snapshot) -> None:
        self._checking_service_names.clear()
        self._checking_animate_once.clear()
        if self.store.accept_status(generation, snapshot):
            self._render()

    def _on_status_unreachable(self, generation: int, message: str) -> None:
        self._checking_service_names.clear()
        self._checking_animate_once.clear()
        if self.store.fail_status(generation, message):
            self._render()
        InfoBar.warning(
            title="", content=message, orient=self.info_bar_orient, isClosable=True, position=InfoBarPosition.BOTTOM,
            duration=3500, parent=self,
        )

    def _on_route_received(self, service_name: str, url: object) -> None:
        if self.store.route_received(service_name, url):
            self._render()

    def _on_route_failed(self, service_name: str, message: str) -> None:
        if self.store.route_failed(service_name, message):
            self._render()

    def _on_suspect_reported(self, service_name: str, url: str) -> None:
        if self.store.suspect_reported(service_name, url):
            self._render()
        InfoBar.warning(
            title="", content=f"Suspect instance reported: {service_name}", orient=self.info_bar_orient, isClosable=True,
            position=InfoBarPosition.BOTTOM, duration=3500, parent=self,
        )

    def _on_suspect_failed(self, service_name: str, url: str, message: str) -> None:
        if self.store.suspect_failed(service_name, url, message):
            self._render()
        InfoBar.error(
            title="", content=f"Suspect report failed: {message}", orient=self.info_bar_orient, isClosable=True,
            position=InfoBarPosition.BOTTOM, duration=5000, parent=self,
        )

    def _on_preview_captured(self, _service_name: str, _route_url: str) -> None:
        if self._ui_ready:
            self._render()

    def _preview_pixmap_for(self, service: ServiceViewModel) -> QPixmap | None:
        path = self.preview_cache.resolve(
            service.name,
            service.route_url,
            can_open=service.can_open,
            success=service.card_state == ServiceCardState.SUCCESS,
        )
        return load_preview_pixmap(path)

    def _render(self) -> None:
        self._resize_render_timer.stop()
        self._render_pending = False
        view_model = self.store.view_model()
        self._render_header(view_model)
        self._render_cards(view_model)
        self.header.show()

    @staticmethod
    def _set_ring_spinning(ring: IndeterminateProgressRing, *, active: bool) -> None:
        if active:
            if ring.aniGroup.state() != QAbstractAnimation.State.Running:
                ring.start()
                ring.aniGroup.setCurrentTime(LOADER_RING_FIRST_FRAME_MS)
        else:
            ring.stop()

    def _render_header(self, view_model: DashboardViewModel) -> None:
        is_checking = view_model.connection == DashboardConnection.CHECKING
        self.connection_dot.setVisible(not is_checking)
        self.connection_ring.setVisible(is_checking)
        self._set_ring_spinning(self.connection_ring, active=is_checking and self.isVisible())
        self.connection_dot.setStyleSheet(build_connection_dot_stylesheet(view_model.connection_color))
        self.connection_label.setText(view_model.connection_label)
        self.connection_label.adjustSize()
        self.connection_pill.adjustSize()
        if (header_layout := self.header.layout()) is not None:
            header_layout.activate()
        self.refresh_button.setEnabled(view_model.configured)

    def _render_cards(self, view_model: DashboardViewModel) -> None:
        self._clear_cards()
        for col in range(3):
            self.card_grid_layout.setColumnStretch(col, 0)
        services = view_model.services
        self._checking_service_names.intersection_update({service.name for service in services})
        is_initial_loading = view_model.connection == DashboardConnection.CHECKING and not services
        self.state_message_label.setText(view_model.state_message)
        self.loading_label.setText(view_model.state_message)
        if is_initial_loading:
            self.state_message_label.hide()
            self.card_scroll.hide()
            self.loading_shell.show()
            self._set_ring_spinning(self.loading_ring, active=self.isVisible())
        else:
            self._set_ring_spinning(self.loading_ring, active=False)
            self.loading_shell.hide()
            self.state_message_label.setVisible(bool(view_model.state_message))
            self.card_scroll.setVisible(bool(services) or not view_model.state_message)
        columns = self._grid_columns()
        self._last_column_count = columns
        if not services:
            return
        for col in range(columns):
            self.card_grid_layout.setColumnStretch(col, 1)
        for index, service in enumerate(services):
            animate = service.name in self._checking_animate_once
            checking = service.name in self._checking_service_names
            card = JsoneriServiceCard(
                service,
                checking=checking,
                animate_checking=animate,
                preview_pixmap=self._preview_pixmap_for(service),
                parent=self.card_grid_host,
            )
            card.check_requested.connect(self._trigger_service_check)
            card.open_requested.connect(self._open_service)
            row = index // columns
            column = index % columns
            self.card_grid_layout.addWidget(card, row, column)
            card.show()
            self._cards[service.name] = card
        self._checking_animate_once.clear()

    def _clear_cards(self) -> None:
        self._cards.clear()
        while self.card_grid_layout.count():
            item = self.card_grid_layout.takeAt(0)
            widget = item.widget()
            if isinstance(widget, JsoneriServiceCard):
                widget.dispose()
            elif widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _grid_columns(self) -> int:
        if not self._ui_ready:
            width = self.width()
        else:
            width = max(
                self.card_scroll.viewport().width(),
                self.card_scroll.width(),
                self.card_surface.width(),
                self.width() - (CARD_LAYOUT_MARGINS[0] + CARD_LAYOUT_MARGINS[2]),
            )
        if width < 620:
            return 1
        if width < 940:
            return 2
        return 3
