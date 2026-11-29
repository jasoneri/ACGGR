# -*- coding: utf-8 -*-
"""Idle OS page-cache prewarmer for cold-disk QtWebEngine binaries.

Reads heavy PySide6 WebEngine binaries sequentially in small paced chunks on a
low-priority daemon thread so cold-HDD page faults occur during post-splash
idle instead of blocking the first navigation to Web. Pure standard library:
never imports ``PySide6.QtWebEngine*`` or spawns ``aria2c``.
"""
from __future__ import annotations

import ctypes
import importlib.util
import logging
import os
import pathlib
import sys
import threading
import time
import typing as t

_logger = logging.getLogger(__name__)

_WEBENGINE_REL_PATHS: tuple[str, ...] = (
    "Qt6WebEngineCore.dll",
    "QtWebEngineProcess.exe",
    "resources/icudtl.dat",
    "resources/qtwebengine_resources.pak",
    "resources/qtwebengine_resources_100p.pak",
    "resources/qtwebengine_resources_200p.pak",
    "QtWebEngineCore.pyd",
    "QtWebEngineWidgets.pyd",
)
_ARIANG_HTML_NAME = "AriaNg.html"
_DEFAULT_CHUNK_SIZE = 1024 * 1024
_DEFAULT_PACE_SLEEP_S = 0.002
_THREAD_PRIORITY_LOWEST = -2
_SKIP_ENV_VARS: tuple[tuple[str, str], ...] = (
    ("QT_QPA_PLATFORM", "offscreen"),
    ("ACGG_CHECK_MODE", "1"),
    ("ACGG_DISABLE_WEBENGINE_PREWARM", "1"),
)


def _default_conf_dir() -> pathlib.Path:
    """Resolve Acggr's per-user config directory without importing Qt."""
    config_mod = sys.modules.get("core.config")
    mod_conf_dir = getattr(config_mod, "conf_dir", None) if config_mod is not None else None
    if mod_conf_dir is not None:
        return pathlib.Path(mod_conf_dir)
    if sys.platform == "win32":
        root = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home().joinpath("AppData", "Local"))
    elif sys.platform == "darwin":
        root = pathlib.Path.home().joinpath("Library", "Application Support")
    else:
        root = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home().joinpath(".config"))
    return root.joinpath("Acggr")


def _pyside6_root() -> pathlib.Path | None:
    """Locate the PySide6 package directory via ``find_spec`` without importing it."""
    spec = importlib.util.find_spec("PySide6")
    if spec is None:
        return None
    locations = getattr(spec, "submodule_search_locations", None)
    if locations:
        for loc in locations:
            candidate = pathlib.Path(loc)
            if candidate.is_dir():
                return candidate
    if spec.origin:
        parent = pathlib.Path(spec.origin).parent
        if parent.is_dir():
            return parent
    return None


def resolve_webengine_prewarm_paths(conf_dir: pathlib.Path | str | None = None) -> tuple[pathlib.Path, ...]:
    """Return existing cold WebEngine binaries and cached AriaNg page in priority order."""
    candidates: list[pathlib.Path] = []
    pyside_dir = _pyside6_root()
    if pyside_dir is not None:
        candidates.extend(pyside_dir.joinpath(rel) for rel in _WEBENGINE_REL_PATHS)
    target_conf_dir = pathlib.Path(conf_dir) if conf_dir is not None else _default_conf_dir()
    candidates.append(target_conf_dir.joinpath(_ARIANG_HTML_NAME))

    resolved: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for path in candidates:
        if path in seen:
            continue
        try:
            if not path.is_file():
                continue
        except OSError as exc:
            _logger.debug("webengine prewarm stat skipped %s: %s", path, exc)
            continue
        seen.add(path)
        resolved.append(path)
    return tuple(resolved)


def prewarm_files(
    paths: t.Iterable[pathlib.Path | str],
    *,
    stop_event: threading.Event | None = None,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    pace_sleep_s: float = _DEFAULT_PACE_SLEEP_S,
) -> int:
    """Sequentially read ``paths`` into the OS page cache without retaining buffers."""
    read_size = max(1, int(chunk_size))
    total_bytes = 0
    if stop_event is not None and stop_event.is_set():
        return 0

    for raw_path in paths:
        if stop_event is not None and stop_event.is_set():
            break
        path = pathlib.Path(raw_path)
        try:
            with path.open("rb") as fh:
                while True:
                    if stop_event is not None and stop_event.is_set():
                        return total_bytes
                    buf = fh.read(read_size)
                    if not buf:
                        break
                    total_bytes += len(buf)
                    del buf
                    if stop_event is not None and stop_event.is_set():
                        return total_bytes
                    if pace_sleep_s > 0:
                        time.sleep(pace_sleep_s)
        except OSError as exc:
            _logger.debug("webengine prewarm skipped %s: %s", path, exc)
    return total_bytes


def _lower_thread_priority() -> None:
    """Drop the current Windows thread to ``THREAD_PRIORITY_LOWEST``; ignore errors."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), _THREAD_PRIORITY_LOWEST)
    except (AttributeError, OSError) as exc:
        _logger.debug("webengine prewarm SetThreadPriority skipped: %s", exc)


class WebEngineDiskPrewarmer:
    """Process-idempotent, cancellable daemon runner for WebEngine disk prewarm."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._started = False
        self._thread: threading.Thread | None = None
        self._total_bytes = 0

    @staticmethod
    def should_skip() -> bool:
        """Skip prewarm in offscreen, check, or explicitly disabled environments."""
        return any(os.environ.get(key) == val for key, val in _SKIP_ENV_VARS)

    def start(self) -> bool:
        """Start the daemon prewarm thread at most once per process."""
        with self._lock:
            if self._started or self._stop_event.is_set() or self.should_skip():
                return False
            self._started = True
            thread = threading.Thread(
                target=self._run,
                name="WebEngineDiskPrewarm",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def cancel(self) -> None:
        """Signal the background reader to exit on its next chunk boundary."""
        self._stop_event.set()

    def _run(self) -> None:
        _lower_thread_priority()
        try:
            paths = resolve_webengine_prewarm_paths()
            if not paths or self._stop_event.is_set():
                return
            self._total_bytes = prewarm_files(paths, stop_event=self._stop_event)
        except Exception as exc:  # noqa: BLE001 - background prewarm must never crash app
            _logger.debug("webengine prewarm aborted: %s", exc)


_DEFAULT_PREWARMER = WebEngineDiskPrewarmer()


def schedule_webengine_disk_prewarm() -> bool:
    """Start the process-idempotent background OS page-cache prewarm once."""
    return _DEFAULT_PREWARMER.start()


def cancel_webengine_disk_prewarm() -> None:
    """Signal any active prewarm thread to stop reading immediately."""
    _DEFAULT_PREWARMER.cancel()
