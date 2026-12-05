"""Shared viewer video player primitives (danbooru / pawchive).

Lazy-imported ONLY inside ``_ensure_video_backend()`` so ``PySide6.QtMultimedia``
and ``qfluentwidgets.multimedia`` never load during application startup.
"""

from __future__ import annotations

import typing as t

from PySide6 import QtCore
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGraphicsView, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, IndeterminateProgressRing, Slider
from qfluentwidgets.multimedia import SimpleMediaPlayBar, VideoWidget

from ui.core.theme import CustTheme, theme_mgr


def default_progress_colors() -> tuple[QColor, QColor, QColor]:
    """Return ``(track_color, buffer_color, played_color)`` for the current theme."""
    if theme_mgr.get_theme() == CustTheme.DARK:
        return (
            QColor(244, 244, 245, 46),
            QColor(244, 244, 245, 107),
            QColor(226, 232, 240, 235),
        )
    return (
        QColor(39, 39, 42, 82),
        QColor(39, 39, 42, 143),
        QColor(24, 24, 27, 224),
    )


class BufferedProgressSlider(Slider):
    """Progress slider painting background, buffered, and played tracks."""

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Horizontal,
        parent: t.Optional[QWidget] = None,
        *,
        color_resolver: t.Optional[t.Callable[[], tuple[QColor, QColor, QColor]]] = None,
    ):
        self._color_resolver = color_resolver
        self._buffered_ratio = 0.0
        self._track_color = QColor()
        self._buffer_color = QColor()
        self._played_color = QColor()
        super().__init__(orientation, parent)
        self.apply_theme()
        self.setObjectName("BufferedProgressSlider")

    def bufferedRatio(self) -> float:
        return self._buffered_ratio

    def setBufferedRatio(self, ratio: float) -> None:
        normalized = max(0.0, min(1.0, float(ratio)))
        if abs(normalized - self._buffered_ratio) < 0.001:
            return
        self._buffered_ratio = normalized
        self.update()

    def setBufferedRange(self, loaded: int, total: int) -> None:
        self.setBufferedRatio(0.0 if total <= 0 else loaded / total)

    def apply_theme(self) -> None:
        resolver = self._color_resolver or default_progress_colors
        track_color, buffer_color, played_color = resolver()
        self._track_color = QColor(track_color)
        self._buffer_color = QColor(buffer_color)
        self._played_color = QColor(played_color)
        self.update()

    def _drawHorizonGroove(self, painter: QPainter) -> None:
        width, radius = self.width(), self.handle.width() / 2
        groove_width = max(0.0, width - radius * 2)
        groove = QtCore.QRectF(radius, radius - 2, groove_width, 4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track_color)
        painter.drawRoundedRect(groove, 2, 2)
        if groove_width <= 0:
            return
        buffered_width = groove_width * self._buffered_ratio
        if buffered_width > 0:
            painter.setBrush(self._buffer_color)
            painter.drawRoundedRect(
                QtCore.QRectF(radius, radius - 2, buffered_width, 4), 2, 2
            )
        total = self.maximum() - self.minimum()
        if total <= 0:
            return
        played_width = (self.value() - self.minimum()) / total * groove_width
        if played_width > 0:
            painter.setBrush(self._played_color)
            painter.drawRoundedRect(
                QtCore.QRectF(radius, radius - 2, played_width, 4), 2, 2
            )


class BufferedMediaPlayBar(SimpleMediaPlayBar):
    """Simple media play bar backed by :class:`BufferedProgressSlider`."""

    def __init__(
        self,
        parent: t.Optional[QWidget] = None,
        *,
        color_resolver: t.Optional[t.Callable[[], tuple[QColor, QColor, QColor]]] = None,
    ):
        super().__init__(parent)
        legacy_slider = self.progressSlider
        self.hBoxLayout.removeWidget(legacy_slider)
        legacy_slider.hide()
        legacy_slider.blockSignals(True)
        self.player.durationChanged.disconnect(legacy_slider.setMaximum)
        self.progressSlider = BufferedProgressSlider(
            Qt.Horizontal, self, color_resolver=color_resolver
        )
        self.hBoxLayout.insertWidget(1, self.progressSlider, 1)
        self.player.durationChanged.connect(self.progressSlider.setMaximum)
        self.progressSlider.sliderMoved.connect(self.player.setPosition)
        self.progressSlider.clicked.connect(self.player.setPosition)
        self.progressSlider.setMaximum(max(0, self.player.duration()))
        self.progressSlider.setValue(max(0, self.player.position()))
        legacy_slider.deleteLater()

    def setBufferedRatio(self, ratio: float) -> None:
        self.progressSlider.setBufferedRatio(ratio)

    def setBufferedRange(self, loaded: int, total: int) -> None:
        self.progressSlider.setBufferedRange(loaded, total)

    def apply_theme(self) -> None:
        self.progressSlider.apply_theme()


class VideoBufferingIndicator(QWidget):
    """Centered indeterminate spinner and label displayed while video buffers."""

    def __init__(
        self,
        parent: t.Optional[QWidget] = None,
        *,
        default_text: str = "Loading...",
        object_name: str = "ViewerVideoBufferingIndicator",
        label_object_name: str = "ViewerVideoBufferingLabel",
    ):
        super().__init__(parent)
        self._default_text = str(default_text or "Loading...")
        self._active = False
        self.setObjectName(object_name)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.ring = IndeterminateProgressRing(self, start=False)
        self.ring.setFixedSize(42, 42)
        self.ring.setStrokeWidth(4)
        self.label = BodyLabel(self._default_text, self)
        self.label.setObjectName(label_object_name)
        self.label.setAlignment(Qt.AlignCenter)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.ring, 0, Qt.AlignCenter)
        layout.addWidget(self.label, 0, Qt.AlignCenter)
        self.hide()

    def setActive(self, active: bool, text: str = "") -> None:
        """Toggle buffering spinner visibility without restarting an active spin."""
        label_text = text or self._default_text
        if self.label.text() != label_text:
            self.label.setText(label_text)
        want = bool(active)
        if want:
            if self._active:
                return
            self._active = True
            self.show()
            self.raise_()
            self.ring.start()
            return
        if not self._active:
            return
        self._active = False
        self.ring.stop()
        self.hide()


class ExternalPlayBarVideoWidget(VideoWidget):
    """VideoWidget bound to an external play bar instead of its hover overlay."""

    def __init__(self, parent: t.Optional[QWidget] = None):
        super().__init__(parent)
        self._using_external_play_bar = False

    def bind_external_play_bar(self, play_bar: SimpleMediaPlayBar) -> None:
        """Detach the built-in hover play bar and route video output to ``play_bar``."""
        if self._using_external_play_bar and self.playBar is play_bar:
            return
        self.timer.stop()
        legacy_play_bar = self.playBar
        legacy_play_bar.hide()
        legacy_play_bar.player.setVideoOutput(None)
        self.playBar = play_bar
        self._using_external_play_bar = True
        self.player.setVideoOutput(self.videoItem)
        legacy_play_bar.deleteLater()

    def enterEvent(self, e) -> None:
        if not self._using_external_play_bar:
            super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        if not self._using_external_play_bar:
            super().leaveEvent(e)

    def resizeEvent(self, e) -> None:
        if not self._using_external_play_bar:
            super().resizeEvent(e)
            return
        QGraphicsView.resizeEvent(self, e)
        self.videoItem.setSize(QtCore.QSizeF(self.size()))
        self.fitInView(self.videoItem, Qt.KeepAspectRatio)


__all__ = [
    "BufferedMediaPlayBar",
    "BufferedProgressSlider",
    "ExternalPlayBarVideoWidget",
    "VideoBufferingIndicator",
    "default_progress_colors",
]
