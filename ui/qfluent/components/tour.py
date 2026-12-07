# -*- coding: utf-8 -*-
"""Fluent spotlight guided tour overlay with animated ACGGR SVG mascot.

Renders an in-window translucent scrim with an animated rounded spotlight cutout,
a borderless feathered-aura ACGGR SVG mascot (prefers ``:/tour_mascot.svg``, falls
back to ``:/splash.svg``), and a Fluent 2 speech bubble. Supports switching hosts
for steps that open a live child/tool window (such as the Danbooru image viewer).
Uses widget-scoped ``QShortcut`` and host ``resizeEvent`` hooks for event safety.
"""
from __future__ import annotations

import contextlib
import html
import os
import typing as t
from dataclasses import dataclass

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QFile,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
    qtTrId,
)
from PySide6.QtGui import (
    QColor,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TransparentPushButton,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)

from core import ori_path
from core.variables import APP_SPLASH_RESOURCE
from ui.core.theme import theme_mgr

try:
    from shiboken6 import isValid as _qt_is_valid
except ImportError:  # pragma: no cover - PySide6 always ships shiboken6
    def _qt_is_valid(obj) -> bool:
        return obj is not None


_SPOTLIGHT_PAD = 6
_SPOTLIGHT_RADIUS = 10
_BEAK_SIZE = 10
_BEAK_GAP = 12
_HOST_MARGIN = 14
_BUBBLE_MAX_WIDTH = 448
_BUBBLE_MIN_WIDTH = 260
_MASCOT_SIZE = 128
_MASCOT_GAP = 0

TOUR_MASCOT_RESOURCE = ":/tour_mascot.svg"


def format_tour_body_html(text: str, *, dark: bool, accent_hex: str) -> str:
    """Format multi-line ``+ `` bullet copy into hanging-indent rich HTML."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    body_color = "#d6d9e0" if dark else "#374151"
    rows: list[str] = []
    for idx, line in enumerate(lines):
        pad_bottom = "5px" if idx < len(lines) - 1 else "0px"
        if line.startswith(("+ ", "- ")):
            content = html.escape(line[2:].strip())
            rows.append(
                f"<tr>"
                f"<td valign='top' style='color:{accent_hex};font-weight:700;"
                f"padding:0 6px {pad_bottom} 0;white-space:nowrap;'>+</td>"
                f"<td valign='top' style='color:{body_color};line-height:1.48;"
                f"padding:0 0 {pad_bottom} 0;'>{content}</td>"
                f"</tr>"
            )
        else:
            content = html.escape(line)
            rows.append(
                f"<tr><td colspan='2' style='color:{body_color};line-height:1.48;"
                f"padding:0 0 {pad_bottom} 0;'>{content}</td></tr>"
            )
    return f"<table cellspacing='0' cellpadding='0' border='0'>{''.join(rows)}</table>"


def is_auto_tour_suppressed() -> bool:
    """Return True when first-run auto-tour should stay quiet (offscreen or env opt-out)."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    flag = str(os.environ.get("ACGGR_DISABLE_AUTO_TOUR", "")).strip().lower()
    return flag in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class TourStep:
    """Declarative step bound to one or more live widgets inside a host interface."""

    step_id: str
    title: str
    body: str
    target_resolver: t.Callable[[], t.Any]
    icon: t.Any = None
    hint: str = ""
    preferred_placement: str = "auto"
    host_resolver: t.Callable[[], QWidget | None] | None = None
    on_enter: t.Callable[[], None] | None = None
    on_leave: t.Callable[[], None] | None = None


def resolve_target_rect(host: QWidget, target: t.Any) -> QRect | None:
    """Compute the union bounding rect of one or more visible widgets in ``host`` coords."""
    if target is None or not _qt_is_valid(host):
        return None
    widgets = target if isinstance(target, (tuple, list)) else (target,)

    union: QRect | None = None
    for widget in widgets:
        if not isinstance(widget, QWidget) or not _qt_is_valid(widget):
            continue
        if not widget.isVisible():
            continue
        size = widget.size()
        if size.width() <= 0 or size.height() <= 0:
            continue
        top_left = widget.mapTo(host, QPoint(0, 0))
        rect = QRect(top_left, size)
        union = rect if union is None else union.united(rect)

    if union is None:
        return None
    clamped = union.intersected(host.rect())
    if clamped.isEmpty():
        return None
    return clamped


def choose_bubble_placement(
    host_rect: QRect,
    spotlight_rect: QRect | None,
    bubble_size: QSize,
    preferred: str = "auto",
) -> tuple[QPoint, str, int]:
    """Choose ``(top_left, tail_side, tail_offset)`` keeping a rect inside ``host_rect``."""
    bw = min(bubble_size.width(), max(120, host_rect.width() - 2 * _HOST_MARGIN))
    bh = min(bubble_size.height(), max(100, host_rect.height() - 2 * _HOST_MARGIN))

    if spotlight_rect is None or spotlight_rect.isEmpty():
        x = host_rect.x() + max(_HOST_MARGIN, (host_rect.width() - bw) // 2)
        y = host_rect.y() + max(_HOST_MARGIN, (host_rect.height() - bh) // 2)
        return QPoint(x, y), "none", 0

    gap = _BEAK_GAP
    space = {
        "bottom": host_rect.bottom() - spotlight_rect.bottom() - _HOST_MARGIN,
        "top": spotlight_rect.top() - host_rect.top() - _HOST_MARGIN,
        "right": host_rect.right() - spotlight_rect.right() - _HOST_MARGIN,
        "left": spotlight_rect.left() - host_rect.left() - _HOST_MARGIN,
    }
    needed = {
        "bottom": bh + gap,
        "top": bh + gap,
        "right": bw + gap,
        "left": bw + gap,
    }
    order = ["bottom", "top", "left", "right"]
    if preferred in order:
        order.remove(preferred)
        order.insert(0, preferred)

    side = next((s for s in order if space[s] >= needed[s]), None)
    if side is None:
        side = max(order, key=lambda s: space[s] - needed[s])

    cx = spotlight_rect.center().x()
    cy = spotlight_rect.center().y()
    min_x = host_rect.left() + _HOST_MARGIN
    max_x = max(min_x, host_rect.right() - bw - _HOST_MARGIN)
    min_y = host_rect.top() + _HOST_MARGIN
    max_y = max(min_y, host_rect.bottom() - bh - _HOST_MARGIN)

    if side == "bottom":
        x = max(min_x, min(cx - bw // 2, max_x))
        y = max(min_y, min(spotlight_rect.bottom() + gap, max_y))
        tail_side = "top"
        tail_offset = max(24, min(cx - x, bw - 24))
    elif side == "top":
        x = max(min_x, min(cx - bw // 2, max_x))
        y = max(min_y, min(spotlight_rect.top() - gap - bh, max_y))
        tail_side = "bottom"
        tail_offset = max(24, min(cx - x, bw - 24))
    elif side == "left":
        x = max(min_x, min(spotlight_rect.left() - gap - bw, max_x))
        y = max(min_y, min(cy - bh // 2, max_y))
        tail_side = "right"
        tail_offset = max(24, min(cy - y, bh - 24))
    else:
        x = max(min_x, min(spotlight_rect.right() + gap, max_x))
        y = max(min_y, min(cy - bh // 2, max_y))
        tail_side = "left"
        tail_offset = max(24, min(cy - y, bh - 24))

    return QPoint(int(x), int(y)), tail_side, int(tail_offset)


def choose_mascot_bubble_placement(
    host_rect: QRect,
    spotlight_rect: QRect | None,
    bubble_size: QSize,
    mascot_size: int = _MASCOT_SIZE,
    preferred: str = "auto",
) -> tuple[QPoint, QPoint, str, int]:
    """Place ``(mascot_pos, bubble_pos, tail_side, tail_offset)`` as a paired speech group.

    The speech-bubble beak always points horizontally toward the animated mascot,
    while the mascot leans on the side closest to right-edge spotlights.
    """
    group_w = mascot_size + _MASCOT_GAP + bubble_size.width()
    group_h = max(mascot_size, bubble_size.height())
    group_pos, _rel_side, _rel_off = choose_bubble_placement(
        host_rect, spotlight_rect, QSize(group_w, group_h), preferred=preferred
    )

    mascot_on_right = False
    if spotlight_rect is not None and not spotlight_rect.isEmpty():
        if spotlight_rect.center().x() > host_rect.left() + int(host_rect.width() * 0.62):
            mascot_on_right = True

    bubble_y = group_pos.y() + max(0, (group_h - bubble_size.height()) // 2)
    mascot_y = bubble_y + min(bubble_size.height() // 2, 70) - mascot_size // 2
    min_y = host_rect.top() + _HOST_MARGIN
    max_y = max(min_y, host_rect.bottom() - mascot_size - _HOST_MARGIN)
    mascot_y = max(min_y, min(mascot_y, max_y))

    if mascot_on_right:
        bubble_x = group_pos.x()
        mascot_x = bubble_x + bubble_size.width() + _MASCOT_GAP
        tail_side = "right"
    else:
        mascot_x = group_pos.x()
        bubble_x = mascot_x + mascot_size + _MASCOT_GAP
        tail_side = "left"

    mascot_cy = mascot_y + mascot_size // 2
    tail_offset = max(28, min(mascot_cy - bubble_y, bubble_size.height() - 28))
    return QPoint(int(mascot_x), int(mascot_y)), QPoint(int(bubble_x), int(bubble_y)), tail_side, int(tail_offset)


class _TourMascotWidget(QWidget):
    """Animated ACGGR SVG mascot badge rendered with ``QSvgRenderer``."""

    def __init__(self, parent: QWidget | None = None, *, size: int = _MASCOT_SIZE):
        super().__init__(parent)
        self.setObjectName("AcggrTourMascot")
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._renderer: QSvgRenderer | None = None
        self._bounce_y = 0.0
        self._load_svg()
        self._bounce_anim = QVariantAnimation(self)
        self._bounce_anim.setDuration(260)
        self._bounce_anim.setKeyValueAt(0.0, 0.0)
        self._bounce_anim.setKeyValueAt(0.42, -7.0)
        self._bounce_anim.setKeyValueAt(1.0, 0.0)
        self._bounce_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._bounce_anim.valueChanged.connect(self._on_bounce)

    def _read_svg_bytes(self) -> QByteArray | None:
        with contextlib.suppress(ImportError):
            import res.material_ct  # noqa: F401
        for res_path in (TOUR_MASCOT_RESOURCE, APP_SPLASH_RESOURCE):
            qfile = QFile(res_path)
            if qfile.open(QFile.OpenModeFlag.ReadOnly):
                data = qfile.readAll()
                qfile.close()
                if not data.isEmpty():
                    return data
        for disk_rel in ("res/tour_mascot.svg", "res/splash.svg"):
            disk_path = ori_path.joinpath(disk_rel)
            if disk_path.is_file():
                return QByteArray(disk_path.read_bytes())
        return None

    def _load_svg(self) -> None:
        data = self._read_svg_bytes()
        if data is None:
            return
        renderer = QSvgRenderer(data, self)
        if not renderer.isValid():
            return
        renderer.repaintNeeded.connect(self.update)
        self._renderer = renderer

    @property
    def has_svg(self) -> bool:
        return self._renderer is not None and self._renderer.isValid()

    def play_greeting(self) -> None:
        """Restart the SVG animation clock and play a light vertical hop."""
        if self._renderer is not None:
            self._renderer.setCurrentFrame(0)
        self._bounce_anim.stop()
        self._bounce_anim.start()
        self.update()

    def _on_bounce(self, value) -> None:
        self._bounce_y = float(value)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_greeting()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        if not self.has_svg:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0 + self._bounce_y
        aura_r = min(w, h) * 0.49

        dark = isDarkTheme()
        accent = themeColor()

        # Layer 1: borderless Gaussian-like radial diffusion veil that keeps light/dark strokes legible.
        veil = QRadialGradient(QPointF(cx, cy), aura_r)
        if dark:
            veil.setColorAt(0.0, QColor(34, 39, 52, 210))
            veil.setColorAt(0.42, QColor(30, 35, 48, 168))
            veil.setColorAt(0.68, QColor(24, 29, 42, 82))
            veil.setColorAt(0.88, QColor(18, 22, 34, 20))
            veil.setColorAt(1.0, QColor(18, 22, 34, 0))
        else:
            veil.setColorAt(0.0, QColor(255, 255, 255, 220))
            veil.setColorAt(0.42, QColor(246, 249, 255, 178))
            veil.setColorAt(0.68, QColor(238, 243, 252, 84))
            veil.setColorAt(0.88, QColor(230, 238, 250, 20))
            veil.setColorAt(1.0, QColor(230, 238, 250, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(veil)
        painter.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # Layer 2: subtle off-center accent mist (liquid-glass ambient glow, zero hard rim).
        glow_center = QPointF(cx - aura_r * 0.10, cy - aura_r * 0.12)
        glow = QRadialGradient(glow_center, aura_r * 0.92)
        c0 = QColor(accent)
        c0.setAlpha(68 if dark else 48)
        c1 = QColor(accent)
        c1.setAlpha(24 if dark else 16)
        c2 = QColor(accent)
        c2.setAlpha(0)
        glow.setColorAt(0.0, c0)
        glow.setColorAt(0.55, c1)
        glow.setColorAt(1.0, c2)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # Render the animated SVG cleanly inside the diffused core with sway headroom.
        svg_w = w * 0.94
        svg_h = h * 0.94
        svg_rect = QRectF(
            cx - svg_w / 2.0,
            cy - svg_h * 0.54,
            svg_w,
            svg_h,
        )
        self._renderer.render(painter, svg_rect)


class _TourStepDots(QWidget):
    """Compact Fluent pips indicator; clicking any dot jumps directly to that step."""

    step_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._count = 0
        self._current = 0
        self._dot_rects: list[QRectF] = []
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_progress(self, current: int, count: int) -> None:
        self._count = max(0, int(count))
        self._current = max(0, min(int(current), max(0, self._count - 1)))
        width = max(20, self._count * 12 + 16)
        self.setFixedWidth(width)
        self.update()

    def paintEvent(self, _event) -> None:
        if self._count <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = themeColor()
        inactive = QColor(255, 255, 255, 72) if isDarkTheme() else QColor(15, 23, 42, 52)

        x = 2.0
        cy = self.height() / 2.0
        self._dot_rects = []
        for idx in range(self._count):
            active = idx == self._current
            w = 18.0 if active else 6.0
            h = 6.0
            rect = QRectF(x, cy - h / 2.0, w, h)
            self._dot_rects.append(rect.adjusted(-3, -5, 3, 5))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent if active else inactive)
            painter.drawRoundedRect(rect, 3.0, 3.0)
            x += w + 6.0

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for idx, hit_rect in enumerate(self._dot_rects):
                if hit_rect.contains(pos):
                    self.step_clicked.emit(idx)
                    return
        super().mouseReleaseEvent(event)


class _TourBubbleCard(QWidget):
    """Fluent 2 speech bubble card with directional beak, step pips, and action bar."""

    prev_clicked = Signal()
    next_clicked = Signal()
    skip_clicked = Signal()
    step_selected = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("AcggrTourBubbleCard")
        self._tail_side = "none"
        self._tail_offset = 0
        self._raw_body = ""
        self._build_ui()
        self._apply_shadow()
        self.apply_theme()

    def _build_ui(self) -> None:
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(_BEAK_SIZE, _BEAK_SIZE, _BEAK_SIZE, _BEAK_SIZE)
        self._outer.setSpacing(0)

        self._body_container = QWidget(self)
        self._body_container.setObjectName("AcggrTourCardBody")
        layout = QVBoxLayout(self._body_container)
        layout.setContentsMargins(16, 14, 14, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)

        self.step_badge = QLabel("1 / 1", self._body_container)
        self.step_badge.setObjectName("AcggrTourStepBadge")
        self.step_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon_widget = IconWidget(FIF.INFO, self._body_container)
        self.icon_widget.setFixedSize(16, 16)

        self.title_label = StrongBodyLabel("", self._body_container)
        self.title_label.setObjectName("AcggrTourTitle")
        self.title_label.setWordWrap(True)

        self.close_btn = TransparentToolButton(FIF.CLOSE, self._body_container)
        self.close_btn.setObjectName("AcggrTourCloseBtn")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setIconSize(QSize(11, 11))
        self.close_btn.setToolTip(qtTrId("tour.action.skip"))
        self.close_btn.clicked.connect(self.skip_clicked.emit)

        header.addWidget(self.step_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)

        self.body_label = BodyLabel("", self._body_container)
        self.body_label.setObjectName("AcggrTourBody")
        self.body_label.setTextFormat(Qt.TextFormat.RichText)
        self.body_label.setWordWrap(True)
        layout.addWidget(self.body_label)

        self.hint_box = QWidget(self._body_container)
        self.hint_box.setObjectName("AcggrTourHintBox")
        self.hint_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hint_row = QHBoxLayout(self.hint_box)
        hint_row.setContentsMargins(10, 7, 10, 7)
        hint_row.setSpacing(6)
        self._hint_icon = IconWidget(FIF.INFO, self.hint_box)
        self._hint_icon.setFixedSize(13, 13)
        self.hint_label = CaptionLabel("", self.hint_box)
        self.hint_label.setObjectName("AcggrTourHintLabel")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.hint_label.setWordWrap(True)
        self.hint_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        hint_row.addWidget(self._hint_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        hint_row.addWidget(self.hint_label, 1)
        self.hint_box.hide()
        layout.addWidget(self.hint_box)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(6)

        self.dots = _TourStepDots(self._body_container)
        self.dots.step_clicked.connect(self.step_selected.emit)

        self.skip_btn = TransparentPushButton(qtTrId("tour.action.skip"), self._body_container)
        self.skip_btn.setObjectName("AcggrTourSkipBtn")
        self.skip_btn.setFixedHeight(30)
        self.skip_btn.clicked.connect(self.skip_clicked.emit)

        self.prev_btn = PushButton(qtTrId("tour.action.prev"), self._body_container)
        self.prev_btn.setObjectName("AcggrTourPrevBtn")
        self.prev_btn.setFixedHeight(30)
        self.prev_btn.clicked.connect(self.prev_clicked.emit)

        self.next_btn = PrimaryPushButton(qtTrId("tour.action.next"), self._body_container)
        self.next_btn.setObjectName("AcggrTourNextBtn")
        self.next_btn.setFixedHeight(30)
        self.next_btn.clicked.connect(self.next_clicked.emit)

        footer.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addStretch(1)
        footer.addWidget(self.skip_btn)
        footer.addWidget(self.prev_btn)
        footer.addWidget(self.next_btn)
        layout.addLayout(footer)

        self._outer.addWidget(self._body_container)

    def _apply_shadow(self) -> None:
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 110 if isDarkTheme() else 42))
        self.setGraphicsEffect(shadow)
        self._shadow = shadow

    def set_tail(self, side: str, offset: int) -> None:
        self._tail_side = side
        self._tail_offset = offset
        self.update()

    def set_step(self, step: TourStep, index: int, total: int) -> None:
        self.step_badge.setText(f"{index + 1} / {total}")
        if step.icon is not None:
            self.icon_widget.setIcon(step.icon)
            self.icon_widget.show()
        else:
            self.icon_widget.hide()
        self.title_label.setText(step.title)
        self._raw_body = step.body
        self._render_body()
        if step.hint:
            self.hint_label.setText(step.hint)
            self.hint_box.show()
        else:
            self.hint_label.setText("")
            self.hint_box.hide()
        self.dots.set_progress(index, total)
        self.prev_btn.setVisible(index > 0)
        is_last = index >= total - 1
        self.skip_btn.setVisible(not is_last)
        self.next_btn.setText(qtTrId("tour.action.finish") if is_last else qtTrId("tour.action.next"))

    def apply_theme(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_rgba = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, {0.22 if dark else 0.13})"
        accent_text = accent.lighter(135).name() if dark else accent.darker(115).name()
        hint_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(15, 23, 42, 0.045)"
        hint_border = "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.08)"
        body_color = "#d6d9e0" if dark else "#374151"
        hint_color = "#a5adbd" if dark else "#526071"
        title_color = "#f6f7f9" if dark else "#111827"

        self.setStyleSheet(
            f"""
            QWidget#AcggrTourCardBody {{
                background: transparent;
            }}
            QLabel#AcggrTourStepBadge {{
                background: {accent_rgba};
                color: {accent_text};
                border-radius: 10px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#AcggrTourTitle {{
                color: {title_color};
                font-size: 14px;
            }}
            QLabel#AcggrTourBody {{
                color: {body_color};
                font-size: 13px;
            }}
            QWidget#AcggrTourHintBox {{
                background: {hint_bg};
                border: 1px solid {hint_border};
                border-radius: 8px;
            }}
            QLabel#AcggrTourHintLabel {{
                color: {hint_color};
                font-size: 12px;
            }}
            """
        )
        if getattr(self, "_shadow", None) is not None:
            self._shadow.setColor(QColor(0, 0, 0, 110 if dark else 42))
        self._render_body()
        self.dots.update()
        self.update()

    def _render_body(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.lighter(135).name() if dark else accent.darker(110).name()
        self.body_label.setText(format_tour_body_html(self._raw_body, dark=dark, accent_hex=accent_hex))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        dark = isDarkTheme()
        fill = QColor(42, 42, 46) if dark else QColor(252, 252, 253)
        border = QColor(255, 255, 255, 52) if dark else QColor(15, 23, 42, 28)

        m = float(_BEAK_SIZE)
        card = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        path = QPainterPath()
        path.addRoundedRect(card, 14.0, 14.0)

        if self._tail_side != "none":
            beak = self._beak_polygon(card)
            if beak is not None:
                beak_path = QPainterPath()
                beak_path.addPolygon(beak)
                path = path.united(beak_path)

        painter.setPen(QPen(border, 1.2 if dark else 1.0))
        painter.setBrush(fill)
        painter.drawPath(path)

    def _beak_polygon(self, card: QRectF) -> QPolygonF | None:
        s = float(_BEAK_SIZE)
        half = s * 0.85
        if self._tail_side == "top":
            cx = max(card.left() + 22.0, min(float(self._tail_offset), card.right() - 22.0))
            return QPolygonF([
                QPointF(cx - half, card.top() + 1.0),
                QPointF(cx, card.top() - s + 1.0),
                QPointF(cx + half, card.top() + 1.0),
            ])
        if self._tail_side == "bottom":
            cx = max(card.left() + 22.0, min(float(self._tail_offset), card.right() - 22.0))
            return QPolygonF([
                QPointF(cx - half, card.bottom() - 1.0),
                QPointF(cx, card.bottom() + s - 1.0),
                QPointF(cx + half, card.bottom() - 1.0),
            ])
        if self._tail_side == "left":
            cy = max(card.top() + 22.0, min(float(self._tail_offset), card.bottom() - 22.0))
            return QPolygonF([
                QPointF(card.left() + 1.0, cy - half),
                QPointF(card.left() - s + 1.0, cy),
                QPointF(card.left() + 1.0, cy + half),
            ])
        if self._tail_side == "right":
            cy = max(card.top() + 22.0, min(float(self._tail_offset), card.bottom() - 22.0))
            return QPolygonF([
                QPointF(card.right() - 1.0, cy - half),
                QPointF(card.right() + s - 1.0, cy),
                QPointF(card.right() - 1.0, cy + half),
            ])
        return None


class CoachmarkTourOverlay(QWidget):
    """In-window spotlight guided tour overlay with animated SVG mascot and speech bubble."""

    step_changed = Signal(int, str)
    finished = Signal(str)  # "completed" | "skipped"

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("AcggrTourOverlay")
        self._primary_host = host
        self._host = host
        self._steps: list[TourStep] = []
        self._index = -1
        self._spotlight_rect: QRectF | None = None
        self._target_spotlight: QRectF | None = None
        self._on_complete: t.Callable[[str], None] | None = None

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.mascot = _TourMascotWidget(self)
        self.bubble = _TourBubbleCard(self)
        self.bubble.prev_clicked.connect(self.prev_step)
        self.bubble.next_clicked.connect(self.next_step)
        self.bubble.skip_clicked.connect(self.skip)
        self.bubble.step_selected.connect(self.go_to_step)

        self._spot_anim = QVariantAnimation(self)
        self._spot_anim.setDuration(180)
        self._spot_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._spot_anim.valueChanged.connect(self._on_spot_anim_value)

        self._install_shortcuts()
        theme_mgr.subscribe(self._on_theme_changed)
        self.destroyed.connect(lambda _obj=None: self._unsubscribe_theme())
        self.hide()

    def _install_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        bindings = (
            (Qt.Key.Key_Escape, self.skip),
            (Qt.Key.Key_Left, self.prev_step),
            (Qt.Key.Key_Right, self.next_step),
            (Qt.Key.Key_Return, self.next_step),
            (Qt.Key.Key_Enter, self.next_step),
        )
        self._shortcuts = []
        for key, slot in bindings:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(ctx)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _unsubscribe_theme(self) -> None:
        theme_mgr.unsubscribe(self._on_theme_changed)

    def _on_theme_changed(self, _theme=None) -> None:
        if not _qt_is_valid(self):
            return
        self.bubble.apply_theme()
        self.mascot.update()
        self.update()

    @property
    def is_running(self) -> bool:
        return self.isVisible() and 0 <= self._index < len(self._steps)

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def step_count(self) -> int:
        return len(self._steps)

    @property
    def current_step(self) -> TourStep | None:
        if 0 <= self._index < len(self._steps):
            return self._steps[self._index]
        return None

    def _attach_to_host(self, target_host: QWidget | None, *, reveal: bool = True) -> None:
        host = target_host if (target_host is not None and _qt_is_valid(target_host)) else self._primary_host
        if not _qt_is_valid(host):
            return
        if self._host is not host or self.parentWidget() is not host:
            self._host = host
            self.setParent(host)
        self.setGeometry(host.rect())
        if reveal:
            self.show()
            self.raise_()
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def start(
        self,
        steps: t.Sequence[TourStep],
        *,
        on_complete: t.Callable[[str], None] | None = None,
    ) -> bool:
        """Start the tour from step 0. Returns False if ``steps`` is empty."""
        step_list = list(steps)
        if not step_list or not _qt_is_valid(self._primary_host):
            return False
        self._leave_current_step()
        self._attach_to_host(self._primary_host, reveal=False)
        self._steps = step_list
        self._index = -1
        self._spotlight_rect = None
        self._target_spotlight = None
        self._on_complete = on_complete
        self.setGeometry(self._host.rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.go_to_step(0, animate=False)
        return True

    def go_to_step(self, index: int, *, animate: bool = True) -> None:
        if not (0 <= index < len(self._steps)):
            return
        if index == self._index:
            self.sync_geometry(animate=False)
            return
        prev_host = self._host
        prev_step = self.current_step
        next_step = self._steps[index]
        # Re-parent back to primary host before leaving a custom host when switching away.
        if prev_host is not self._primary_host and next_step.host_resolver is None:
            self._attach_to_host(self._primary_host, reveal=False)
        if prev_step is not None and prev_step.on_leave is not None:
            prev_step.on_leave()
        self._index = index
        if next_step.on_enter is not None:
            next_step.on_enter()
        resolved_host = next_step.host_resolver() if next_step.host_resolver is not None else None
        if resolved_host is None or not _qt_is_valid(resolved_host) or not resolved_host.isVisible():
            resolved_host = self._primary_host
        host_switched = resolved_host is not prev_host
        self._attach_to_host(resolved_host, reveal=True)
        self.bubble.set_step(next_step, index, len(self._steps))
        self.sync_geometry(animate=animate and not host_switched)
        if self.mascot.has_svg:
            self.mascot.play_greeting()
        self.step_changed.emit(index, next_step.step_id)

    def next_step(self) -> None:
        if not self.is_running:
            return
        if self._index + 1 >= len(self._steps):
            self._finish("completed")
            return
        self.go_to_step(self._index + 1)

    def prev_step(self) -> None:
        if not self.is_running or self._index <= 0:
            return
        self.go_to_step(self._index - 1)

    def skip(self) -> None:
        if not self.is_running:
            return
        self._finish("skipped")

    def dismiss(self) -> None:
        """Close silently without triggering completion persistence (used on teardown)."""
        self._spot_anim.stop()
        self.hide()
        self._attach_to_host(self._primary_host, reveal=False)
        self._leave_current_step()
        self._index = -1
        self._steps = []
        self._on_complete = None

    def _finish(self, reason: str) -> None:
        self._spot_anim.stop()
        self.hide()
        self._attach_to_host(self._primary_host, reveal=False)
        self._leave_current_step()
        callback = self._on_complete
        self._index = -1
        self._steps = []
        self._on_complete = None
        if callback is not None:
            callback(reason)
        self.finished.emit(reason)

    def _leave_current_step(self) -> None:
        step = self.current_step
        if step is not None and step.on_leave is not None:
            step.on_leave()

    def sync_geometry(self, *, animate: bool = False) -> None:
        """Re-fit the overlay to the host and reposition spotlight, mascot, and bubble."""
        if not _qt_is_valid(self) or not _qt_is_valid(self._host):
            return
        self.setGeometry(self._host.rect())
        if not self.isVisible():
            return
        self.raise_()
        step = self.current_step
        if step is None:
            return

        raw_rect = resolve_target_rect(self._host, step.target_resolver())
        padded: QRect | None = None
        if raw_rect is not None:
            padded = raw_rect.adjusted(
                -_SPOTLIGHT_PAD, -_SPOTLIGHT_PAD, _SPOTLIGHT_PAD, _SPOTLIGHT_PAD
            ).intersected(self.rect().adjusted(6, 6, -6, -6))

        new_spot = QRectF(padded) if padded is not None else None
        self._target_spotlight = new_spot
        if animate and self._spotlight_rect is not None and new_spot is not None:
            self._spot_anim.stop()
            self._spot_anim.setStartValue(self._spotlight_rect)
            self._spot_anim.setEndValue(new_spot)
            self._spot_anim.start()
        else:
            self._spot_anim.stop()
            self._spotlight_rect = new_spot

        show_mascot = self.mascot.has_svg and self.width() >= 480
        avail_w = self.width() - 2 * _HOST_MARGIN
        if show_mascot:
            avail_w -= _MASCOT_SIZE + _MASCOT_GAP
        max_w = min(_BUBBLE_MAX_WIDTH, max(_BUBBLE_MIN_WIDTH, avail_w))
        self.bubble.setFixedWidth(max_w)
        self.bubble.adjustSize()
        bubble_size = QSize(max_w, self.bubble.sizeHint().height())
        self.bubble.resize(bubble_size)

        if show_mascot:
            mascot_pos, bubble_pos, tail_side, tail_offset = choose_mascot_bubble_placement(
                self.rect(), padded, bubble_size, _MASCOT_SIZE, preferred=step.preferred_placement
            )
            self.mascot.move(mascot_pos)
            self.mascot.show()
            self.mascot.raise_()
            self.bubble.set_tail(tail_side, tail_offset)
            self.bubble.move(bubble_pos)
        else:
            self.mascot.hide()
            pos, tail_side, tail_offset = choose_bubble_placement(
                self.rect(), padded, bubble_size, preferred=step.preferred_placement
            )
            self.bubble.set_tail(tail_side, tail_offset)
            self.bubble.move(pos)

        self.bubble.show()
        self.bubble.raise_()
        QTimer.singleShot(0, self, self._keep_on_top)
        self.update()

    def _keep_on_top(self) -> None:
        if _qt_is_valid(self) and self.isVisible():
            self.raise_()

    def _on_spot_anim_value(self, value) -> None:
        if isinstance(value, QRectF):
            self._spotlight_rect = value
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        scrim_color = QColor(10, 14, 22, 150) if isDarkTheme() else QColor(15, 23, 42, 108)
        scrim_path = QPainterPath()
        scrim_path.setFillRule(Qt.FillRule.OddEvenFill)
        scrim_path.addRect(QRectF(self.rect()))

        spot = self._spotlight_rect
        if spot is not None and not spot.isEmpty():
            scrim_path.addRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(scrim_color)
        painter.drawPath(scrim_path)

        if spot is not None and not spot.isEmpty():
            accent = themeColor()
            halo = QColor(accent)
            halo.setAlpha(60)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(halo, 6.0))
            painter.drawRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

            ring = QColor(accent)
            ring.setAlpha(235)
            painter.setPen(QPen(ring, 2.0))
            painter.drawRoundedRect(spot, _SPOTLIGHT_RADIUS, _SPOTLIGHT_RADIUS)

    def mousePressEvent(self, event) -> None:
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()
