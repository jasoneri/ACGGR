"""Fluent horizontal page separator with GSAP-style timeline motion for Danbooru."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6 import QtCore, QtGui
from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget
from qfluentwidgets import FlowLayout, isDarkTheme, themeColor

from .style import get_danbooru_qss_tokens, qcolor_from_css

SEPARATOR_HEIGHT = 44
_PILL_HEIGHT = 26.0
_PILL_RADIUS = 13.0
_PILL_PAD_X = 12.0
_CHEVRON_W = 7.0
_CHEVRON_H = 3.8
_CHEVRON_GAP = 5.0
_DIVIDER_GAP = 9.0
_DIVIDER_H = 10.0
_WING_GAP = 14.0
_OUTER_MARGIN = 10.0
_SHOULDER_DOT_RADIUS = 2.1

ENTRANCE_DURATION_MS = 620
HOVER_DURATION_MS = 240
SHEEN_DURATION_MS = 520


def clamp01(value: float) -> float:
    """Clamp a floating-point progress value into ``[0.0, 1.0]``."""
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    return float(value)


def window_progress(progress: float, start: float, end: float) -> float:
    """Map global timeline progress into a sub-window ``[start, end] -> [0, 1]``."""
    if end <= start:
        return 1.0 if progress >= end else 0.0
    return clamp01((progress - start) / (end - start))


def gsap_expo_out(u: float) -> float:
    """GSAP ``expo.out`` curve for crisp, fast-launch horizontal rule draw-out."""
    x = clamp01(u)
    return 1.0 if x >= 1.0 else 1.0 - math.pow(2.0, -10.0 * x)


def gsap_power3_out(u: float) -> float:
    """GSAP ``power3.out`` cubic deceleration."""
    x = clamp01(u)
    inv = 1.0 - x
    return 1.0 - inv * inv * inv


def gsap_power2_in_out(u: float) -> float:
    """GSAP ``power2.inOut`` symmetric acceleration/deceleration for sheen sweep."""
    x = clamp01(u)
    if x < 0.5:
        return 2.0 * x * x
    inv = -2.0 * x + 2.0
    return 1.0 - (inv * inv) / 2.0


def gsap_back_out(u: float, overshoot: float = 1.35) -> float:
    """GSAP ``back.out`` subtle overshoot curve for Fluent capsule entrance."""
    x = clamp01(u)
    c1 = float(overshoot)
    c3 = c1 + 1.0
    d = x - 1.0
    return 1.0 + c3 * (d * d * d) + c1 * (d * d)


def _mix_color(base: QColor, target: QColor, ratio: float) -> QColor:
    t = clamp01(ratio)
    return QColor.fromRgbF(
        base.redF() + (target.redF() - base.redF()) * t,
        base.greenF() + (target.greenF() - base.greenF()) * t,
        base.blueF() + (target.blueF() - base.blueF()) * t,
        base.alphaF() + (target.alphaF() - base.alphaF()) * t,
    )


def _with_alpha(color: QColor, alpha: float) -> QColor:
    result = QColor(color)
    result.setAlphaF(clamp01(alpha))
    return result


@dataclass(frozen=True, slots=True)
class DanbooruPageSeparatorTheme:
    line: QColor
    line_edge: QColor
    pill_bg: QColor
    pill_border: QColor
    pill_highlight: QColor
    upper_text: QColor
    lower_text: QColor
    divider: QColor
    accent: QColor
    shadow: QColor
    dark: bool

    @classmethod
    def current(cls) -> "DanbooruPageSeparatorTheme":
        tokens = get_danbooru_qss_tokens()
        dark = bool(isDarkTheme())
        raw_accent = themeColor()
        accent = raw_accent.lighter(122) if dark else raw_accent.darker(108)
        shadow = QColor(0, 0, 0, 68) if dark else QColor(24, 24, 27, 22)
        return cls(
            line=qcolor_from_css(tokens["PAGE_SEP_LINE"]),
            line_edge=qcolor_from_css(tokens["PAGE_SEP_LINE_EDGE"]),
            pill_bg=qcolor_from_css(tokens["PAGE_SEP_PILL_BG"]),
            pill_border=qcolor_from_css(tokens["PAGE_SEP_PILL_BORDER"]),
            pill_highlight=qcolor_from_css(tokens["PAGE_SEP_PILL_HIGHLIGHT"]),
            upper_text=qcolor_from_css(tokens["PAGE_SEP_UPPER_TEXT"]),
            lower_text=qcolor_from_css(tokens["PAGE_SEP_LOWER_TEXT"]),
            divider=qcolor_from_css(tokens["PAGE_SEP_DIVIDER"]),
            accent=accent,
            shadow=shadow,
            dark=dark,
        )


class DanbooruPageSeparator(QWidget):
    """Full-width horizontal page boundary divider between upper and lower pages."""

    def __init__(self, upper_page: int, lower_page: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("DanbooruPageSeparator")
        self.setProperty("danbooruFullWidthRow", True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(SEPARATOR_HEIGHT)

        self._upper_page = max(1, int(upper_page))
        self._lower_page = max(1, int(lower_page))
        self._theme = DanbooruPageSeparatorTheme.current()
        self._entrance_progress = 0.0
        self._hover_progress = 0.0
        self._sheen_progress = 0.0
        self._has_played_entrance = False

        self._entrance_anim = QVariantAnimation(self)
        self._entrance_anim.setDuration(ENTRANCE_DURATION_MS)
        self._entrance_anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._entrance_anim.setStartValue(0.0)
        self._entrance_anim.setEndValue(1.0)
        self._entrance_anim.valueChanged.connect(self._on_entrance_tick)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(HOVER_DURATION_MS)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_tick)

        self._sheen_anim = QVariantAnimation(self)
        self._sheen_anim.setDuration(SHEEN_DURATION_MS)
        self._sheen_anim.setEasingCurve(QEasingCurve.Type.OutQuart)
        self._sheen_anim.setStartValue(0.0)
        self._sheen_anim.setEndValue(1.0)
        self._sheen_anim.valueChanged.connect(self._on_sheen_tick)
        self._sheen_anim.finished.connect(self._on_sheen_finished)

    @property
    def upper_page(self) -> int:
        return self._upper_page

    @property
    def lower_page(self) -> int:
        return self._lower_page

    @property
    def entrance_progress(self) -> float:
        return self._entrance_progress

    @property
    def hover_progress(self) -> float:
        return self._hover_progress

    @property
    def sheen_progress(self) -> float:
        return self._sheen_progress

    @property
    def has_played_entrance(self) -> bool:
        return self._has_played_entrance

    def set_pages(self, upper_page: int, lower_page: int) -> None:
        upper = max(1, int(upper_page))
        lower = max(1, int(lower_page))
        if upper == self._upper_page and lower == self._lower_page:
            return
        self._upper_page = upper
        self._lower_page = lower
        self.update()

    def play_entrance(self, *, force: bool = False) -> None:
        """Start the GSAP-style entrance timeline once when entering viewport."""
        if self._has_played_entrance and not force:
            return
        self._has_played_entrance = True
        self._entrance_anim.stop()
        self._entrance_progress = 0.0
        self._entrance_anim.start()
        self.update()

    def finish_entrance_immediately(self) -> None:
        """Snap entrance timeline to its settled resting state."""
        self._has_played_entrance = True
        self._entrance_anim.stop()
        self._entrance_progress = 1.0
        self.update()

    def set_entrance_progress(self, value: float) -> None:
        """Set timeline progress explicitly for deterministic verification."""
        self._entrance_anim.stop()
        self._has_played_entrance = True
        self._entrance_progress = clamp01(value)
        self.update()

    def apply_theme(self) -> None:
        self._theme = DanbooruPageSeparatorTheme.current()
        self.update()

    def cleanup(self) -> None:
        """Stop all running animations before removal or destruction."""
        self._entrance_anim.stop()
        self._hover_anim.stop()
        self._sheen_anim.stop()

    def sizeHint(self) -> QSize:
        return QSize(260, SEPARATOR_HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, SEPARATOR_HEIGHT)

    def _on_entrance_tick(self, value) -> None:
        self._entrance_progress = clamp01(float(value))
        self.update()

    def _on_hover_tick(self, value) -> None:
        self._hover_progress = clamp01(float(value))
        self.update()

    def _on_sheen_tick(self, value) -> None:
        self._sheen_progress = clamp01(float(value))
        self.update()

    def _on_sheen_finished(self) -> None:
        self._sheen_progress = 0.0
        self.update()

    def enterEvent(self, event) -> None:
        self._animate_hover(1.0)
        if self._entrance_progress >= 0.85:
            self._sheen_anim.stop()
            self._sheen_progress = 0.0
            self._sheen_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(clamp01(target))
        self._hover_anim.start()

    def _make_label_font(self, *, bold: bool) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
        return font

    def _measure_pill_width(self, upper_label: str, lower_label: str) -> tuple[float, float, float, float]:
        upper_w = QFontMetricsF(self._make_label_font(bold=False)).horizontalAdvance(upper_label)
        lower_w = QFontMetricsF(self._make_label_font(bold=True)).horizontalAdvance(lower_label)
        content_w = (
            _CHEVRON_W * 2.0
            + _CHEVRON_GAP * 2.0
            + upper_w
            + lower_w
            + _DIVIDER_GAP * 2.0
            + 1.0
        )
        total = content_w + _PILL_PAD_X * 2.0
        return max(92.0, total), content_w, upper_w, lower_w

    @staticmethod
    def _draw_chevron(painter: QPainter, cx: float, cy: float, *, point_up: bool, color: QColor) -> None:
        half_w = _CHEVRON_W / 2.0
        half_h = _CHEVRON_H / 2.0
        path = QPainterPath()
        if point_up:
            path.moveTo(cx - half_w, cy + half_h)
            path.lineTo(cx, cy - half_h)
            path.lineTo(cx + half_w, cy + half_h)
        else:
            path.moveTo(cx - half_w, cy - half_h)
            path.lineTo(cx, cy + half_h)
            path.lineTo(cx + half_w, cy - half_h)
        pen = QPen(color, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _paint_wing(
        self,
        painter: QPainter,
        *,
        shoulder_x: float,
        outer_x: float,
        center_y: float,
        line_scale: float,
        hover_p: float,
        sheen_pos: float,
        sheen_alpha: float,
    ) -> None:
        wing_len = abs(outer_x - shoulder_x)
        if wing_len < 4.0 or line_scale <= 0.001:
            return

        direction = -1.0 if outer_x < shoulder_x else 1.0
        tip_x = shoulder_x + direction * (wing_len * line_scale)
        theme = self._theme

        base_inner = _mix_color(theme.line, theme.accent, 0.20 * hover_p)
        base_inner = _with_alpha(base_inner, min(1.0, base_inner.alphaF() + 0.12 * hover_p))
        base_grad = QLinearGradient(QPointF(shoulder_x, center_y), QPointF(tip_x, center_y))
        base_grad.setColorAt(0.0, base_inner)
        base_grad.setColorAt(0.80, _with_alpha(base_inner, base_inner.alphaF() * 0.78))
        base_grad.setColorAt(1.0, theme.line_edge)
        painter.setPen(QPen(QtGui.QBrush(base_grad), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawLine(QPointF(shoulder_x, center_y), QPointF(tip_x, center_y))

        # Fluent accent filament anchored at the capsule shoulder.
        accent_span = min(wing_len * line_scale, 56.0 + 76.0 * hover_p)
        if accent_span > 2.0:
            accent_end_x = shoulder_x + direction * accent_span
            accent_grad = QLinearGradient(QPointF(shoulder_x, center_y), QPointF(accent_end_x, center_y))
            accent_grad.setColorAt(0.0, _with_alpha(theme.accent, 0.62 + 0.30 * hover_p))
            accent_grad.setColorAt(0.55, _with_alpha(theme.accent, 0.22 + 0.18 * hover_p))
            accent_grad.setColorAt(1.0, _with_alpha(theme.accent, 0.0))
            painter.setPen(QPen(QtGui.QBrush(accent_grad), 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(shoulder_x, center_y), QPointF(accent_end_x, center_y))

        # Precision anchor dot at the shoulder start of the wing.
        dot_alpha = clamp01(line_scale * 1.4) * (0.76 + 0.24 * hover_p)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_with_alpha(theme.accent, dot_alpha))
        painter.drawEllipse(QPointF(shoulder_x, center_y), _SHOULDER_DOT_RADIUS, _SHOULDER_DOT_RADIUS)

        # GSAP luminous sheen sweep travelling outward along the drawn wing.
        if sheen_alpha > 0.01 and wing_len * line_scale > 12.0:
            travel = wing_len * line_scale
            half_band = min(56.0, max(26.0, travel * 0.24))
            pulse_center = shoulder_x + direction * (travel * sheen_pos)
            band_start = pulse_center - direction * half_band
            band_end = pulse_center + direction * half_band
            sheen_grad = QLinearGradient(QPointF(band_start, center_y), QPointF(band_end, center_y))
            sheen_core = _mix_color(theme.accent, QColor(255, 255, 255), 0.52 if theme.dark else 0.28)
            sheen_grad.setColorAt(0.0, _with_alpha(theme.accent, 0.0))
            sheen_grad.setColorAt(0.35, _with_alpha(theme.accent, 0.58 * sheen_alpha))
            sheen_grad.setColorAt(0.50, _with_alpha(sheen_core, 0.92 * sheen_alpha))
            sheen_grad.setColorAt(0.65, _with_alpha(theme.accent, 0.58 * sheen_alpha))
            sheen_grad.setColorAt(1.0, _with_alpha(theme.accent, 0.0))

            painter.save()
            clip_left = min(shoulder_x, tip_x)
            clip_right = max(shoulder_x, tip_x)
            painter.setClipRect(QRectF(clip_left, center_y - 3.0, clip_right - clip_left, 6.0))
            painter.setPen(QPen(QtGui.QBrush(sheen_grad), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(band_start, center_y), QPointF(band_end, center_y))
            painter.restore()

    def paintEvent(self, event) -> None:
        _ = event
        width = float(self.width())
        height = float(self.height())
        if width <= 4.0 or height <= 4.0:
            return

        t = self._entrance_progress
        hover_p = self._hover_progress
        pill_u = window_progress(t, 0.00, 0.42)
        line_u = window_progress(t, 0.12, 0.76)
        entrance_sheen_u = window_progress(t, 0.24, 1.00)
        chevron_u = window_progress(t, 0.18, 0.68)

        pill_alpha = gsap_power3_out(pill_u)
        pill_scale = 0.90 + 0.10 * gsap_back_out(pill_u, 1.35)
        pill_dy = 6.0 * (1.0 - gsap_power3_out(pill_u))
        line_scale = gsap_expo_out(line_u)
        chevron_nudge = 1.1 * (1.0 - gsap_power3_out(chevron_u))

        sheen_pos = 0.0
        sheen_alpha = 0.0
        if 0.0 < entrance_sheen_u < 1.0:
            sheen_pos = gsap_power2_in_out(entrance_sheen_u)
            sheen_alpha = math.sin(math.pi * entrance_sheen_u) * 0.92
        elif 0.0 < self._sheen_progress < 1.0:
            sheen_pos = self._sheen_progress
            sheen_alpha = math.sin(math.pi * self._sheen_progress) * 0.78

        upper_label = f"P{self._upper_page}"
        lower_label = f"P{self._lower_page}"
        pill_w, content_w, upper_w, lower_w = self._measure_pill_width(upper_label, lower_label)
        center_x = width / 2.0
        center_y = height / 2.0
        pill_rect = QRectF(
            center_x - pill_w / 2.0,
            center_y - _PILL_HEIGHT / 2.0,
            pill_w,
            _PILL_HEIGHT,
        )

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        # Symmetric left & right horizontal wings.
        left_shoulder = pill_rect.left() - _WING_GAP
        right_shoulder = pill_rect.right() + _WING_GAP
        if left_shoulder > _OUTER_MARGIN + 4.0:
            self._paint_wing(
                painter,
                shoulder_x=left_shoulder,
                outer_x=_OUTER_MARGIN,
                center_y=center_y,
                line_scale=line_scale,
                hover_p=hover_p,
                sheen_pos=sheen_pos,
                sheen_alpha=sheen_alpha,
            )
        if width - _OUTER_MARGIN > right_shoulder + 4.0:
            self._paint_wing(
                painter,
                shoulder_x=right_shoulder,
                outer_x=width - _OUTER_MARGIN,
                center_y=center_y,
                line_scale=line_scale,
                hover_p=hover_p,
                sheen_pos=sheen_pos,
                sheen_alpha=sheen_alpha,
            )

        if pill_alpha <= 0.005:
            return

        theme = self._theme
        painter.save()
        painter.setOpacity(pill_alpha)
        painter.translate(center_x, center_y + pill_dy)
        painter.scale(pill_scale, pill_scale)
        painter.translate(-center_x, -center_y)

        # Soft Fluent surface elevation shadow.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.shadow)
        painter.drawRoundedRect(pill_rect.translated(0.0, 1.5), _PILL_RADIUS, _PILL_RADIUS)

        # Center Fluent capsule body + hairline border.
        border_color = _mix_color(theme.pill_border, theme.accent, 0.18 * hover_p)
        painter.setBrush(theme.pill_bg)
        painter.setPen(QPen(border_color, 1.0))
        painter.drawRoundedRect(pill_rect, _PILL_RADIUS, _PILL_RADIUS)

        # Subtle top inner rim highlight.
        rim_rect = pill_rect.adjusted(1.0, 1.0, -1.0, -1.0)
        rim_grad = QLinearGradient(rim_rect.topLeft(), rim_rect.bottomLeft())
        rim_grad.setColorAt(0.0, theme.pill_highlight)
        rim_grad.setColorAt(0.45, _with_alpha(theme.pill_highlight, 0.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QtGui.QBrush(rim_grad), 1.0))
        painter.drawRoundedRect(rim_rect, _PILL_RADIUS - 1.0, _PILL_RADIUS - 1.0)

        # Capsule content: [ ^ P{upper} | P{lower} v ], optically centered on capHeight.
        cursor_x = center_x - content_w / 2.0
        upper_chev_cx = cursor_x + _CHEVRON_W / 2.0
        upper_chev_color = _mix_color(theme.upper_text, theme.accent, 0.18 * hover_p)
        self._draw_chevron(
            painter, upper_chev_cx, center_y + chevron_nudge, point_up=True, color=upper_chev_color
        )
        cursor_x += _CHEVRON_W + _CHEVRON_GAP

        upper_font = self._make_label_font(bold=False)
        upper_fm = QFontMetricsF(upper_font)
        upper_baseline = center_y + upper_fm.capHeight() / 2.0
        painter.setFont(upper_font)
        painter.setPen(theme.upper_text)
        painter.drawText(QPointF(cursor_x, upper_baseline), upper_label)
        cursor_x += upper_w + _DIVIDER_GAP

        # Center micro-divider matching Fluent VerticalSeparator proportions.
        div_x = cursor_x + 0.5
        painter.setPen(QPen(theme.divider, 1.0))
        painter.drawLine(QPointF(div_x, center_y - _DIVIDER_H / 2.0), QPointF(div_x, center_y + _DIVIDER_H / 2.0))
        cursor_x += 1.0 + _DIVIDER_GAP

        lower_font = self._make_label_font(bold=True)
        lower_fm = QFontMetricsF(lower_font)
        lower_baseline = center_y + lower_fm.capHeight() / 2.0
        painter.setFont(lower_font)
        painter.setPen(theme.lower_text)
        painter.drawText(QPointF(cursor_x, lower_baseline), lower_label)
        cursor_x += lower_w + _CHEVRON_GAP

        lower_chev_cx = cursor_x + _CHEVRON_W / 2.0
        self._draw_chevron(
            painter, lower_chev_cx, center_y - chevron_nudge, point_up=False, color=theme.accent
        )

        painter.restore()


class DanbooruPageFlowLayout(FlowLayout):
    """FlowLayout with full-width horizontal page-break rows."""

    @staticmethod
    def _is_full_width_item(item) -> bool:
        widget = item.widget() if hasattr(item, "widget") else None
        return widget is not None and (
            isinstance(widget, DanbooruPageSeparator)
            or bool(widget.property("danbooruFullWidthRow"))
        )

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            if self._is_full_width_item(item):
                size = size.expandedTo(QSize(0, item.minimumSize().height()))
            else:
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _doLayout(self, rect: QRect, move: bool) -> int:
        ani_restart = False
        margin = self.contentsMargins()
        left = rect.x() + margin.left()
        available_width = max(1, rect.width() - margin.left() - margin.right())
        x = left
        y = rect.y() + margin.top()
        row_height = 0
        space_x = self.horizontalSpacing()
        space_y = self.verticalSpacing()

        for i, item in enumerate(self._items):
            widget = item.widget()
            if widget is not None and not widget.isVisible() and self.isTight:
                continue

            if self._is_full_width_item(item):
                if row_height > 0:
                    x = left
                    y += row_height + space_y
                    row_height = 0
                sep_height = max(1, item.sizeHint().height())
                if move:
                    target = QRect(QPoint(left, y), QSize(available_width, sep_height))
                    if not self.needAni:
                        item.setGeometry(target)
                    elif i < len(self._anis) and target != self._anis[i].endValue():
                        self._anis[i].stop()
                        self._anis[i].setEndValue(target)
                        ani_restart = True
                x = left
                y += sep_height + space_y
                row_height = 0
                continue

            item_hint = item.sizeHint()
            next_x = x + item_hint.width() + space_x
            if next_x - space_x > rect.right() - margin.right() and row_height > 0:
                x = left
                y += row_height + space_y
                next_x = x + item_hint.width() + space_x
                row_height = 0

            if move:
                target = QRect(QPoint(x, y), item_hint)
                if not self.needAni:
                    item.setGeometry(target)
                elif i < len(self._anis) and target != self._anis[i].endValue():
                    self._anis[i].stop()
                    self._anis[i].setEndValue(target)
                    ani_restart = True

            x = next_x
            row_height = max(row_height, item_hint.height())

        if self.needAni and ani_restart:
            self._aniGroup.stop()
            self._aniGroup.start()

        return y + row_height + margin.bottom() - rect.y()
