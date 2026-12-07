# -*- coding: utf-8 -*-
"""Pawchive 7-step guided tour definition and persistence helpers."""
from __future__ import annotations

import typing as t

from PySide6.QtCore import qtTrId
from qfluentwidgets import FluentIcon as FIF

from core.config.qc import pawchive_cfg
from ui.qfluent.components.tour import TourStep, is_auto_tour_suppressed

if t.TYPE_CHECKING:
    from app.GUI.pawchive import PawchiveInterface

PAWCHIVE_TOUR_VERSION = 1


def should_auto_start_pawchive_tour(*, allow_offscreen: bool = False) -> bool:
    """True when the current tour version has not been completed or skipped yet."""
    if not allow_offscreen and is_auto_tour_suppressed():
        return False
    try:
        completed = int(pawchive_cfg.tourCompletedVersion.value or 0)
    except (TypeError, ValueError):
        completed = 0
    return completed < PAWCHIVE_TOUR_VERSION


def mark_pawchive_tour_seen() -> None:
    """Persist the current tour version so first-run auto-tour stays quiet."""
    pawchive_cfg.tourCompletedVersion.value = PAWCHIVE_TOUR_VERSION
    pawchive_cfg.save()


def _download_target(interface: "PawchiveInterface"):
    primary = interface.download_btn
    if not primary.isVisible() and interface.download_ring_host.isVisible():
        primary = interface.download_ring_host
    return (interface.openBtn, primary)


def _ensure_l1_visible(interface: "PawchiveInterface") -> None:
    if interface.is_l2_active():
        interface._switch_to_l1()


def build_pawchive_tour_steps(interface: "PawchiveInterface") -> list[TourStep]:
    """Build the 7-step Pawchive onboarding tour bound to live widgets."""
    return [
        TourStep(
            step_id="author_search",
            icon=FIF.SEARCH,
            title=qtTrId("tour.pawchive.step_search_title"),
            body=qtTrId("tour.pawchive.step_search_body"),
            hint=qtTrId("tour.pawchive.step_search_hint"),
            preferred_placement="bottom",
            on_enter=lambda: _ensure_l1_visible(interface),
            target_resolver=lambda: (
                getattr(interface.table_window, "query_frame", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="services",
            icon=FIF.TAG,
            title=qtTrId("tour.pawchive.step_services_title"),
            body=qtTrId("tour.pawchive.step_services_body"),
            preferred_placement="bottom",
            on_enter=lambda: _ensure_l1_visible(interface),
            target_resolver=lambda: (
                getattr(interface.table_window, "service_scroll", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="author_table",
            icon=FIF.TILES,
            title=qtTrId("tour.pawchive.step_table_title"),
            body=qtTrId("tour.pawchive.step_table_body"),
            hint=qtTrId("tour.pawchive.step_table_hint"),
            preferred_placement="top",
            on_enter=lambda: _ensure_l1_visible(interface),
            target_resolver=lambda: (
                getattr(interface.table_window, "tableView", None) or interface.content_shell
            ),
        ),
        TourStep(
            step_id="toggle_authors",
            icon=FIF.PEOPLE,
            title=qtTrId("tour.pawchive.step_toggle_title"),
            body=qtTrId("tour.pawchive.step_toggle_body"),
            preferred_placement="bottom",
            target_resolver=lambda: interface.showTbBtn,
        ),
        TourStep(
            step_id="filter",
            icon=FIF.FILTER,
            title=qtTrId("tour.pawchive.step_filter_title"),
            body=qtTrId("tour.pawchive.step_filter_body"),
            hint=qtTrId("tour.pawchive.step_filter_hint"),
            preferred_placement="bottom",
            target_resolver=lambda: interface.extraFilterBtn,
        ),
        TourStep(
            step_id="works_controls",
            icon=FIF.CHECKBOX,
            title=qtTrId("tour.pawchive.step_controls_title"),
            body=qtTrId("tour.pawchive.step_controls_body"),
            hint=qtTrId("tour.pawchive.step_controls_hint"),
            preferred_placement="bottom",
            target_resolver=lambda: (
                interface.sort_box,
                interface.zoom_in_btn,
                interface.zoom_out_btn,
                interface.select_visible_btn,
            ),
        ),
        TourStep(
            step_id="download",
            icon=FIF.DOWNLOAD,
            title=qtTrId("tour.pawchive.step_download_title"),
            body=qtTrId("tour.pawchive.step_download_body"),
            hint=qtTrId("tour.pawchive.step_download_hint"),
            preferred_placement="bottom",
            target_resolver=lambda: _download_target(interface),
        ),
    ]
