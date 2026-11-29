from __future__ import annotations

from contextlib import suppress
import threading

from loguru import logger
from PySide6.QtCore import QObject, Qt, Signal, qtTrId
from qfluentwidgets import InfoBar, InfoBarPosition

from core.config.qc import acggr_cfg
from core.network.doh_policy import normalize_doh_url


class ScriptDoHStubRuntime(QObject):
    _async_failed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._doh_url = ""
        self._pending_warning = False
        self._async_failed.connect(self._on_async_failed, Qt.QueuedConnection)

    def ensure_from_config(self, *, wait_ready: bool = True) -> bool:
        return self.ensure(acggr_cfg.doh.get_url(), wait_ready=wait_ready)

    def ensure(self, doh_url: object, *, wait_ready: bool = True) -> bool:
        raw_value = str(doh_url or "").strip()
        self._doh_url = normalize_doh_url(raw_value) if raw_value else ""
        if not self._doh_url:
            return False
        if not wait_ready:
            return self._ensure_async(self._doh_url)
        from core.network.extra import ensure_doh_dns_stub_started

        try:
            ensure_doh_dns_stub_started(self._doh_url)
        except Exception:
            self._log_failure()
            self._show_or_queue_warning()
            return False
        self._pending_warning = False
        return True

    def _ensure_async(self, doh_url: str) -> bool:
        def _worker():
            from core.network.extra import ensure_doh_dns_stub_started

            try:
                ensure_doh_dns_stub_started(doh_url, wait_ready=True)
            except Exception:
                self._log_failure()
                with suppress(RuntimeError):
                    self._async_failed.emit()
            else:
                self._pending_warning = False

        threading.Thread(
            target=_worker,
            name="DoHStubStarter",
            daemon=True,
        ).start()
        return True

    def _on_async_failed(self) -> None:
        self._show_or_queue_warning()

    def flush_warning(self) -> None:
        if not self._pending_warning:
            return
        self._pending_warning = False
        self._show_warning()

    def _show_or_queue_warning(self) -> None:
        if self._window.isVisible():
            self._show_warning()
            return
        self._pending_warning = True

    def _show_warning(self) -> None:
        InfoBar.warning(
            title="",
            content=qtTrId("settings.general.doh_stub_failed"),
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.BOTTOM,
            duration=8000,
            parent=self._window,
        )

    def _log_failure(self) -> None:
        gui_logger = getattr(getattr(self._window, "gui", None), "log", None)
        if gui_logger is not None:
            gui_logger.exception("[ScriptWindow] DoH DNS stub startup failed")
            return
        logger.exception("[ScriptWindow] DoH DNS stub startup failed")
