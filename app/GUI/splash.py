"""Startup splash that renders an animated SVG instead of a static icon.

The stock ``qfluentwidgets.SplashScreen`` paints whatever icon it is given once.
``SvgStage`` keeps a ``QSvgRenderer`` alive and repaints on ``repaintNeeded``, so
the same splash shell can play CSS-keyframe animation while it is on screen.

The SVG resource must stay within the subset QtSvg animates: one rule per
keyframe offset (selector lists are dropped), element ``transform`` as an
attribute, and no ``steps()`` timing. ``harness/splash/gen_splash_svg.cjs``
emits that subset.
"""
import time

from PySide6.QtCore import QByteArray, QFile, QRectF, QSize
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget
from qfluentwidgets import SplashScreen


class SvgStage(QWidget):
    """Paint one SVG resource, its animation included, into this widget's rect."""

    def __init__(self, resource: str, parent=None):
        super().__init__(parent)
        self._renderer = QSvgRenderer(self._read(resource), self)
        if not self._renderer.isValid():
            raise ValueError(f"invalid SVG resource: {resource}")
        self._renderer.repaintNeeded.connect(self.update)
        self._restarted = False
        self.first_paint_at: float | None = None
        self.restart_at: float | None = None

    @staticmethod
    def _read(resource: str) -> QByteArray:
        file = QFile(resource)
        if not file.open(QFile.OpenModeFlag.ReadOnly):
            raise FileNotFoundError(f"missing SVG resource: {resource}")
        return file.readAll()

    def restart_cycle(self) -> None:
        """Reset the SVG animation clock to frame zero and schedule a repaint."""
        self._renderer.setCurrentFrame(0)
        self.restart_at = time.monotonic()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._restarted:
            # The renderer clock starts when it loads, which is before the window
            # is shown; restart it so the first visible frame is frame zero.
            self._restarted = True
            self.restart_cycle()

    def paintEvent(self, event):
        if self.first_paint_at is None:
            self.first_paint_at = time.monotonic()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._renderer.render(painter, QRectF(self.rect()))


class AnimatedSplashScreen(SplashScreen):
    """``SplashScreen`` whose icon slot is an :class:`SvgStage`."""

    def __init__(self, resource: str, parent=None, stage_edge: int = 360):
        super().__init__(QIcon(), parent)
        self._stage = SvgStage(resource, self)
        self.iconWidget.deleteLater()
        self.iconWidget = self._stage
        self.setIconSize(QSize(stage_edge, stage_edge))
