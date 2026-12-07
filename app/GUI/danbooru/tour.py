# -*- coding: utf-8 -*-
"""Danbooru 8-step guided tour with live demo Viewer preview and persistence."""
from __future__ import annotations

import typing as t

from PySide6.QtCore import QRectF, Qt, qtTrId
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap
from qfluentwidgets import FluentIcon as FIF, isDarkTheme

from core.config.qc import danbooru_cfg
from core.script.image.danbooru.models import DanbooruPost
from core.variables import APP_LOGO_RESOURCE
from ui.qfluent.components.tour import TourStep, is_auto_tour_suppressed

if t.TYPE_CHECKING:
    from app.GUI.danbooru.interface import DanbooruInterface

DANBOORU_TOUR_VERSION = 1
_DEMO_POST_ID = -1


def should_auto_start_danbooru_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current tour version has not been completed or skipped yet."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(danbooru_cfg.tourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < DANBOORU_TOUR_VERSION


def mark_danbooru_tour_seen() -> None:
    """Persist the current tour version so first-run auto-tour stays quiet."""
    danbooru_cfg.tourCompletedVersion.value = DANBOORU_TOUR_VERSION
    danbooru_cfg.save()


def _active_tab(interface: "DanbooruInterface"):
    return interface._active_tab_widget()


def _fav_target(interface: "DanbooruInterface"):
    if interface.favMgrBtn.isVisible():
        return interface.favMgrBtn
    return interface.favTranslateRingHost


def _download_target(interface: "DanbooruInterface"):
    primary = interface.batch_download_btn
    if not primary.isVisible() and interface.download_ring_host.isVisible():
        primary = interface.download_ring_host
    return (interface.funcBtn, interface.openBtn, primary)


def _build_demo_post() -> DanbooruPost:
    return DanbooruPost(
        post_id=_DEMO_POST_ID,
        md5="acggr-tour-demo",
        preview_file_url="local://acggr-tour-demo.png",
        file_ext="png",
        tag_string_character="acggr_mascot",
        tag_string_artist="acggr_studio",
        tag_string_copyright="acggr_guide",
        tag_string_general="1girl solo looking_at_viewer sparkle",
        image_width=640,
        image_height=420,
        score=100,
    )


def _build_demo_pixmap() -> QPixmap:
    pix = QPixmap(640, 420)
    dark = isDarkTheme()
    grad = QLinearGradient(0.0, 0.0, 640.0, 420.0)
    if dark:
        grad.setColorAt(0.0, QColor(34, 38, 52))
        grad.setColorAt(1.0, QColor(24, 28, 38))
    else:
        grad.setColorAt(0.0, QColor(244, 247, 253))
        grad.setColorAt(1.0, QColor(232, 238, 248))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillRect(pix.rect(), grad)
    logo = QPixmap(APP_LOGO_RESOURCE)
    if not logo.isNull():
        scaled = logo.scaled(
            220, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        x = (pix.width() - scaled.width()) // 2
        y = (pix.height() - scaled.height()) // 2
        painter.drawPixmap(x, y, scaled)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(92, 84, 255, 64))
        painter.drawRoundedRect(QRectF(220, 110, 200, 200), 28, 28)
    painter.end()
    return pix


class DanbooruTourViewerSession:
    """Manages a zero-network demo ``DanbooruImageViewer`` during Viewer tour steps."""

    def __init__(self, interface: "DanbooruInterface"):
        self._interface = interface
        self._opened_demo = False

    def viewer(self):
        return getattr(self._interface, "image_viewer", None)

    def ensure_open(self) -> None:
        viewer = self.viewer()
        if viewer is None:
            return
        if self._opened_demo and viewer.isVisible():
            return
        if viewer.isVisible() and viewer.post is not None and viewer.post.post_id != _DEMO_POST_ID:
            return
        # Mirror host offscreen attribute so headless/screenshot tests never flash a desktop window.
        if self._interface.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            viewer.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        post = _build_demo_post()
        viewer.show_post(post, already_downloaded=False)
        viewer.set_image(post.post_id, _build_demo_pixmap())
        viewer.set_navigation_enabled(True, True)
        self._opened_demo = True

    def close_if_demo(self) -> None:
        if not self._opened_demo:
            return
        self._opened_demo = False
        viewer = self.viewer()
        if viewer is None:
            return
        viewer._suppress_closed = True
        try:
            viewer.hide()
            if getattr(viewer, "post", None) is not None and viewer.post.post_id == _DEMO_POST_ID:
                viewer.post = None
        finally:
            viewer._suppress_closed = False


def build_danbooru_tour_steps(
    interface: "DanbooruInterface",
) -> tuple[list[TourStep], DanbooruTourViewerSession]:
    """Build the 8-step Danbooru tour (including live Viewer & Tag Export steps)."""
    session = DanbooruTourViewerSession(interface)

    def _viewer_host():
        viewer = session.viewer()
        if viewer is not None and viewer.isVisible():
            return viewer
        return interface

    steps = [
        TourStep(
            step_id="search",
            icon=FIF.SEARCH,
            title=qtTrId("tour.danbooru.step_search_title"),
            body=qtTrId("tour.danbooru.step_search_body"),
            hint=qtTrId("tour.danbooru.step_search_hint"),
            preferred_placement="bottom",
            on_enter=session.close_if_demo,
            target_resolver=lambda: (
                getattr(_active_tab(interface), "query_frame", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="tabs",
            icon=FIF.PIN,
            title=qtTrId("tour.danbooru.step_tabs_title"),
            body=qtTrId("tour.danbooru.step_tabs_body"),
            hint=qtTrId("tour.danbooru.step_tabs_hint"),
            preferred_placement="bottom",
            on_enter=session.close_if_demo,
            target_resolver=lambda: interface.pivot_shell,
        ),
        TourStep(
            step_id="grid",
            icon=FIF.PHOTO,
            title=qtTrId("tour.danbooru.step_grid_title"),
            body=qtTrId("tour.danbooru.step_grid_body"),
            hint=qtTrId("tour.danbooru.step_grid_hint"),
            preferred_placement="top",
            on_enter=session.close_if_demo,
            target_resolver=lambda: (
                getattr(_active_tab(interface), "scroll_area", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="viewer_preview",
            icon=FIF.VIEW,
            title=qtTrId("tour.danbooru.step_viewer_title"),
            body=qtTrId("tour.danbooru.step_viewer_body"),
            hint=qtTrId("tour.danbooru.step_viewer_hint"),
            preferred_placement="bottom",
            host_resolver=_viewer_host,
            on_enter=session.ensure_open,
            target_resolver=lambda: getattr(session.viewer(), "top_bar", None) or interface.content_shell,
        ),
        TourStep(
            step_id="viewer_export",
            icon=FIF.TAG,
            title=qtTrId("tour.danbooru.step_export_title"),
            body=qtTrId("tour.danbooru.step_export_body"),
            hint=qtTrId("tour.danbooru.step_export_hint"),
            preferred_placement="right",
            host_resolver=_viewer_host,
            on_enter=session.ensure_open,
            target_resolver=lambda: (
                getattr(session.viewer(), "left_column", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="favorites",
            icon=FIF.HEART,
            title=qtTrId("tour.danbooru.step_favorites_title"),
            body=qtTrId("tour.danbooru.step_favorites_body"),
            hint=qtTrId("tour.danbooru.step_favorites_hint"),
            preferred_placement="bottom",
            on_enter=session.close_if_demo,
            target_resolver=lambda: _fav_target(interface),
        ),
        TourStep(
            step_id="page_nav",
            icon=FIF.PAGE_RIGHT,
            title=qtTrId("tour.danbooru.step_page_nav_title"),
            body=qtTrId("tour.danbooru.step_page_nav_body"),
            hint=qtTrId("tour.danbooru.step_page_nav_hint"),
            preferred_placement="top",
            on_enter=session.close_if_demo,
            target_resolver=lambda: getattr(interface.page_nav, "fab", None),
        ),
        TourStep(
            step_id="download",
            icon=FIF.DOWNLOAD,
            title=qtTrId("tour.danbooru.step_download_title"),
            body=qtTrId("tour.danbooru.step_download_body"),
            hint=qtTrId("tour.danbooru.step_download_hint"),
            preferred_placement="bottom",
            on_enter=session.close_if_demo,
            target_resolver=lambda: _download_target(interface),
        ),
    ]
    return steps, session
