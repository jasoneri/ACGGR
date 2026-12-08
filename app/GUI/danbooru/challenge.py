from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import typing as t

import httpx
from PySide6 import QtCore
from PySide6.QtCore import QSize, Qt, qtTrId
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TeachingTipTailPosition,
    setFont,
)

from ui.async_task import TaskError
from ui.browser_window import BrowserWindow
from ui.core.browser import (
    BrowserChallengeCoordinator,
    BrowserChallengeResult,
    BrowserChallengeSpec,
    BrowserRequestCaptureConfig,
)
from ui.qfluent.components import CustomTeachingTip
from core.config.qc import acggr_cfg
from core.script.image.danbooru.constants import DANBOORU_BASE_URL
from core.script.image.danbooru.http import DanbooruChallengeRequired, DanbooruResponseInspector
from core.script.image.danbooru.session import DanbooruBrowserSession, danbooru_browser_session_store

from .style import build_challenge_pill_stylesheet, is_danbooru_dark_theme

if t.TYPE_CHECKING:
    from .interface import DanbooruInterface

DANBOORU_HTTPX_VERIFY_LIMIT = 3
DANBOORU_HTTPX_VERIFY_TIMEOUT = 20.0
DANBOORU_HTTPX_BLOCKED_STATUS = "httpx blocked"

_TIMEOUT_EXCEPTION_NAMES = frozenset({
    "TimeoutException",
    "ConnectTimeout",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "TimeoutError",
})
_ANTIBOT_STATUS_CODES = frozenset({403, 429, 503})


class DanbooruChallengeFailureStage(str, Enum):
    MISSING_CLEARANCE = "missing_clearance"
    HTTPX_TIMEOUT = "httpx_timeout"
    ANTIBOT_BLOCKED = "antibot_blocked"
    HTTPX_ERROR = "httpx_error"


@dataclass(frozen=True, slots=True)
class DanbooruChallengeFailure:
    stage: DanbooruChallengeFailureStage
    detail: str = ""
    verify_url: str = DANBOORU_BASE_URL
    status_code: t.Optional[int] = None

    def reason_text(self) -> str:
        if self.stage == DanbooruChallengeFailureStage.MISSING_CLEARANCE:
            return qtTrId("danbooru_ux.challenge.reason_missing_clearance")
        if self.stage == DanbooruChallengeFailureStage.HTTPX_TIMEOUT:
            return qtTrId("danbooru_ux.challenge.reason_httpx_timeout")
        if self.stage == DanbooruChallengeFailureStage.ANTIBOT_BLOCKED:
            return qtTrId("danbooru_ux.challenge.reason_antibot_blocked")
        detail = str(self.detail or "").strip() or "unknown"
        return qtTrId("danbooru_ux.challenge.reason_httpx_error").format(detail=detail)


@dataclass(frozen=True, slots=True)
class _HttpxVerificationOutcome:
    posts: t.Optional[list] = None
    failure: t.Optional[DanbooruChallengeFailure] = None


@dataclass(slots=True)
class _TabChallengeContext:
    challenge: DanbooruChallengeRequired
    retry_callbacks: dict[str, t.Callable[[], None]] = field(default_factory=dict)
    failure: t.Optional[DanbooruChallengeFailure] = None


def classify_httpx_verification_exception(exc: BaseException) -> DanbooruChallengeFailure:
    """Classify a real Python exception from httpx session verification into a failure stage."""
    if isinstance(exc, DanbooruChallengeRequired):
        return DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.ANTIBOT_BLOCKED,
            detail=str(exc),
            verify_url=exc.verify_url,
            status_code=exc.status_code,
        )
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.HTTPX_TIMEOUT,
            detail=str(exc) or type(exc).__name__,
        )
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else None
        if status in _ANTIBOT_STATUS_CODES:
            return DanbooruChallengeFailure(
                stage=DanbooruChallengeFailureStage.ANTIBOT_BLOCKED,
                detail=str(exc),
                status_code=status,
            )
        return DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.HTTPX_ERROR,
            detail=str(exc),
            status_code=status,
        )
    return DanbooruChallengeFailure(
        stage=DanbooruChallengeFailureStage.HTTPX_ERROR,
        detail=str(exc) or type(exc).__name__,
    )


def classify_httpx_verification_error(error: object) -> DanbooruChallengeFailure:
    """Classify a TaskError / exception / error text from the verification error path."""
    if isinstance(error, BaseException):
        return classify_httpx_verification_exception(error)
    if isinstance(error, TaskError):
        exc_type = str(error.exception_type or "")
        status = error.status
        if exc_type in _TIMEOUT_EXCEPTION_NAMES:
            return DanbooruChallengeFailure(
                stage=DanbooruChallengeFailureStage.HTTPX_TIMEOUT,
                detail=error.summary or str(error),
            )
        if exc_type == "DanbooruChallengeRequired" or status in _ANTIBOT_STATUS_CODES:
            return DanbooruChallengeFailure(
                stage=DanbooruChallengeFailureStage.ANTIBOT_BLOCKED,
                detail=error.summary or str(error),
                status_code=status,
            )
    text = str(error or "").strip()
    lower = text.casefold()
    if any(marker in lower for marker in ("timed out", "timeout", "readtimeout", "connecttimeout")):
        return DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.HTTPX_TIMEOUT,
            detail=text,
        )
    if any(
        marker in lower
        for marker in ("browser verification", "cf-mitigated", "cloudflare", "challenge", "403", "429", "503")
    ):
        return DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.ANTIBOT_BLOCKED,
            detail=text,
        )
    return DanbooruChallengeFailure(
        stage=DanbooruChallengeFailureStage.HTTPX_ERROR,
        detail=text,
    )


class DanbooruChallengeStatusPill(QPushButton):
    """Clickable status pill replacing the static red 'httpx blocked' label."""

    def __init__(self, parent=None):
        super().__init__(DANBOORU_HTTPX_BLOCKED_STATUS, parent)
        self.setObjectName("DanbooruChallengeStatusPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setIconSize(QSize(12, 12))
        setFont(self, 12, QFont.Weight.DemiBold)
        self.setToolTip(qtTrId("danbooru_ux.challenge.pill_tooltip"))
        self.apply_theme()
        self.hide()

    def apply_theme(self) -> None:
        dark = is_danbooru_dark_theme()
        self.setStyleSheet(build_challenge_pill_stylesheet(is_dark=dark))
        icon_color = QColor("#fca5a5") if dark else QColor("#b91c1c")
        self.setIcon(FIF.INFO.icon(color=icon_color))


class DanbooruHttpxSessionVerification:
    def __init__(
        self,
        interface: "DanbooruInterface",
        tab_ids: list[str],
        retry_callbacks: list[t.Callable[[], None]],
        *,
        controller: t.Optional["DanbooruChallengeController"] = None,
    ):
        self.interface = interface
        self.tab_ids = tuple(tab_ids)
        self.retry_callbacks = tuple(retry_callbacks)
        self.controller = controller

    def submit(self) -> None:
        for tab_id in self.tab_ids:
            self.interface.tab_mgr.clear_challenge_failure(tab_id)
            self.interface.tab_mgr.set_httpx_status(tab_id, "httpx verifying", cls="theme-tip")
        self.interface.task_mgr.execute_simple_task(
            self.run,
            success_callback=self.accept,
            error_callback=self.reject,
            show_success_info=False,
            show_error_info=False,
            show_tooltip=False,
            task_id=f"danbooru-httpx-verify-{','.join(self.tab_ids)}-{id(self)}",
        )

    def run(self) -> _HttpxVerificationOutcome:
        try:
            posts = self.interface.request_client.search_posts(
                "",
                page=1,
                limit=DANBOORU_HTTPX_VERIFY_LIMIT,
                timeout=DANBOORU_HTTPX_VERIFY_TIMEOUT,
            )
            return _HttpxVerificationOutcome(posts=posts)
        except (DanbooruChallengeRequired, httpx.HTTPError, TimeoutError) as exc:
            return _HttpxVerificationOutcome(failure=classify_httpx_verification_exception(exc))

    def accept(self, result) -> None:
        if isinstance(result, _HttpxVerificationOutcome):
            if result.failure is not None:
                self.reject_with_failure(result.failure)
                return
            posts = result.posts
        else:
            posts = result

        for tab_id in self.tab_ids:
            self.interface.tab_mgr.clear_challenge_failure(tab_id)
            self.interface.tab_mgr.set_httpx_status(tab_id, f"httpx 200/{len(posts or [])}", cls="theme-success")
        if self.controller is not None:
            self.controller.on_verification_succeeded(self.tab_ids)
        for retry_callback in self.retry_callbacks:
            retry_callback()

    def reject(self, error: str) -> None:
        failure = classify_httpx_verification_error(error)
        self.reject_with_failure(failure)

    def reject_with_failure(self, failure: DanbooruChallengeFailure) -> None:
        from loguru import logger

        logger.warning(
            f"[Danbooru] browser session did not pass Python httpx verification "
            f"stage={failure.stage.value} status={failure.status_code} detail={failure.detail}"
        )
        for tab_id in self.tab_ids:
            if self.controller is not None:
                self.controller.record_tab_failure(tab_id, failure)
            self.interface.tab_mgr.set_challenge_failure(tab_id, failure)


class DanbooruChallengeController(QtCore.QObject):
    def __init__(self, interface: "DanbooruInterface"):
        super().__init__(interface)
        self.interface = interface
        self._tab_contexts: dict[str, _TabChallengeContext] = {}
        self._blocked_tip = None
        self._blocked_tip_tab_id: t.Optional[str] = None
        self.coordinator = BrowserChallengeCoordinator(
            # CGS002: BrowserWindow starts WebEngine DoH synchronously on the app thread.
            window_factory=lambda spec: BrowserWindow(
                skip_env_mode=True,
                persistent_profile=False,
            ),
            on_success=self._handle_success,
            on_missing=self._handle_missing,
            parent=self,
        )

    def submit(
        self,
        tab_id: str,
        challenge: DanbooruChallengeRequired,
        retry_callback: t.Callable[[], None],
        retry_key: str,
    ) -> None:
        ctx = self._tab_contexts.get(tab_id)
        if ctx is None:
            ctx = _TabChallengeContext(challenge=challenge)
            self._tab_contexts[tab_id] = ctx
        else:
            ctx.challenge = challenge
            ctx.failure = None
        ctx.retry_callbacks[str(retry_key)] = retry_callback
        self.close_blocked_tip()
        self.interface.tab_mgr.clear_challenge_failure(tab_id)
        self.interface.tab_mgr.set_httpx_status(tab_id, DANBOORU_HTTPX_BLOCKED_STATUS, cls="theme-tip")
        self.coordinator.submit(
            self._build_spec(challenge),
            tab_id=tab_id,
            retry_key=str(retry_key),
            retry_callback=retry_callback,
        )

    def record_tab_failure(self, tab_id: str, failure: DanbooruChallengeFailure) -> None:
        ctx = self._tab_contexts.get(tab_id)
        if ctx is None:
            ctx = _TabChallengeContext(
                challenge=DanbooruChallengeRequired(
                    verify_url=failure.verify_url or DANBOORU_BASE_URL,
                    status_code=failure.status_code or 403,
                ),
            )
            self._tab_contexts[tab_id] = ctx
        ctx.failure = failure

    def failure_for_tab(self, tab_id: str) -> t.Optional[DanbooruChallengeFailure]:
        ctx = self._tab_contexts.get(tab_id)
        return ctx.failure if ctx is not None else None

    def on_verification_succeeded(self, tab_ids: t.Iterable[str]) -> None:
        for tab_id in tab_ids:
            ctx = self._tab_contexts.get(tab_id)
            if ctx is not None:
                ctx.failure = None
                ctx.retry_callbacks.clear()
            if self._blocked_tip_tab_id == tab_id:
                self.close_blocked_tip()

    def forget_tab(self, tab_id: str) -> None:
        self._tab_contexts.pop(tab_id, None)
        if self._blocked_tip_tab_id == tab_id:
            self.close_blocked_tip()

    def reverify_httpx(self, tab_id: str) -> None:
        self.close_blocked_tip()
        ctx = self._tab_contexts.get(tab_id)
        retry_callbacks = list(ctx.retry_callbacks.values()) if ctx is not None else []
        DanbooruHttpxSessionVerification(
            self.interface,
            [tab_id],
            retry_callbacks,
            controller=self,
        ).submit()

    def reopen_challenge(self, tab_id: str) -> None:
        self.close_blocked_tip()
        ctx = self._tab_contexts.get(tab_id)
        if ctx is not None:
            challenge = ctx.challenge
            saved_items = list(ctx.retry_callbacks.items())
        else:
            challenge = DanbooruChallengeRequired(verify_url=DANBOORU_BASE_URL, status_code=403)
            saved_items = []

        if saved_items:
            first_key, first_cb = saved_items[0]
            self.submit(tab_id, challenge, first_cb, retry_key=first_key)
            for extra_key, extra_cb in saved_items[1:]:
                self.submit(tab_id, challenge, extra_cb, retry_key=extra_key)
        else:
            self.submit(tab_id, challenge, lambda: None, retry_key=f"reopen:{tab_id}")

    def close_blocked_tip(self) -> None:
        tip = self._blocked_tip
        self._blocked_tip = None
        self._blocked_tip_tab_id = None
        if tip is not None:
            tip.close()

    def toggle_blocked_tip(self, tab_id: str, target: QWidget):
        if self._blocked_tip is not None and self._blocked_tip.isVisible() and self._blocked_tip_tab_id == tab_id:
            self.close_blocked_tip()
            return None
        return self.show_blocked_tip(tab_id, target)

    def show_blocked_tip(self, tab_id: str, target: QWidget):
        failure = self.interface.tab_mgr.challenge_failure(tab_id) or self.failure_for_tab(tab_id)
        if failure is None:
            return None
        self.close_blocked_tip()

        panel = QWidget(self.interface)
        panel.setObjectName("DanbooruChallengeBlockedTipPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(2, 2, 2, 2)
        panel_layout.setSpacing(8)

        title_label = StrongBodyLabel(qtTrId("danbooru_ux.challenge.blocked_title"), panel)
        title_label.setObjectName("DanbooruChallengeBlockedTipTitle")
        reason_label = BodyLabel(failure.reason_text(), panel)
        reason_label.setObjectName("DanbooruChallengeBlockedTipReason")
        reason_label.setWordWrap(True)
        reason_label.setMaximumWidth(340)

        hint_label = CaptionLabel(qtTrId("danbooru_ux.challenge.blocked_hint"), panel)
        hint_label.setObjectName("DanbooruChallengeBlockedTipHint")
        hint_label.setWordWrap(True)
        hint_label.setMaximumWidth(340)

        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, 4, 0, 0)
        actions_row.setSpacing(8)
        reverify_btn = PrimaryPushButton(FIF.SYNC, qtTrId("danbooru_ux.challenge.reverify_httpx"), panel)
        reverify_btn.setObjectName("DanbooruChallengeReverifyBtn")
        reopen_btn = PushButton(FIF.GLOBE, qtTrId("danbooru_ux.challenge.reopen_browser"), panel)
        reopen_btn.setObjectName("DanbooruChallengeReopenBtn")
        reverify_btn.clicked.connect(lambda _checked=False, tid=tab_id: self.reverify_httpx(tid))
        reopen_btn.clicked.connect(lambda _checked=False, tid=tab_id: self.reopen_challenge(tid))
        actions_row.addWidget(reverify_btn)
        actions_row.addWidget(reopen_btn)
        actions_row.addStretch(1)

        panel_layout.addWidget(title_label)
        panel_layout.addWidget(reason_label)
        panel_layout.addWidget(hint_label)
        panel_layout.addLayout(actions_row)

        tip = CustomTeachingTip.create(
            [panel],
            target=target,
            parent=self.interface,
            tailPosition=TeachingTipTailPosition.TOP_LEFT,
            isClosable=True,
            duration=-1,
        )
        self._blocked_tip = tip
        self._blocked_tip_tab_id = tab_id
        tip.destroyed.connect(lambda *_args, current_tip=tip: self._clear_blocked_tip_ref(current_tip))
        return tip

    def _clear_blocked_tip_ref(self, tip) -> None:
        if self._blocked_tip is tip:
            self._blocked_tip = None
            self._blocked_tip_tab_id = None

    def _build_spec(self, challenge: DanbooruChallengeRequired) -> BrowserChallengeSpec:
        return BrowserChallengeSpec(
            challenge.verify_url,
            domain_filter="danbooru.donmai.us",
            source_url=challenge.verify_url,
            doh_url=acggr_cfg.doh.get_url(),
            window_size=QtCore.QSize(980, 760),
            window_title=qtTrId("danbooru.challenge.title"),
            completion_detector=DanbooruResponseInspector.is_verification_completion_url,
            request_capture=BrowserRequestCaptureConfig(host_filter="danbooru.donmai.us"),
            poll_interval_ms=500,
            result_validator=self._has_syncable_session,
        )

    @staticmethod
    def _build_session(result: BrowserChallengeResult) -> DanbooruBrowserSession:
        merged_cookies = DanbooruBrowserSession.merge_cookies(list(result.live_cookies), list(result.snapshot_cookies))
        headers = dict(result.headers or {})
        effective_source_url = result.source_url or result.current_url or DANBOORU_BASE_URL
        if effective_source_url and "referer" not in {name.casefold() for name in headers}:
            headers["Referer"] = effective_source_url
        return DanbooruBrowserSession.from_browser_capture(
            cookies=merged_cookies,
            user_agent=result.user_agent,
            headers=headers,
            source_url=effective_source_url,
        )

    def _has_syncable_session(self, result: BrowserChallengeResult) -> bool:
        return self._build_session(result).has_clearance_cookie

    def _handle_missing(self, result: BrowserChallengeResult, tab_ids: list[str]) -> None:
        from loguru import logger

        logger.warning(
            f"[Danbooru] browser verification transfer missing trigger={result.trigger} "
            f"current_url={result.current_url or '<unknown>'}"
        )
        failure = DanbooruChallengeFailure(
            stage=DanbooruChallengeFailureStage.MISSING_CLEARANCE,
            detail=f"trigger={result.trigger} current_url={result.current_url or '<unknown>'}",
            verify_url=result.source_url or result.current_url or DANBOORU_BASE_URL,
        )
        for tab_id in tab_ids:
            self.record_tab_failure(tab_id, failure)
            self.interface.tab_mgr.set_challenge_failure(tab_id, failure)

    def _handle_success(
        self,
        result: BrowserChallengeResult,
        retry_callbacks: list[t.Callable[[], None]],
        tab_ids: list[str],
    ) -> None:
        from loguru import logger

        browser_session = self._build_session(result)
        session = danbooru_browser_session_store.update(
            cookies=browser_session.cookies,
            user_agent=browser_session.user_agent,
            headers=browser_session.headers,
            source_url=browser_session.source_url,
        )
        logger.info(
            f"[Danbooru] browser verification session synced cookies={len(session.cookies)} "
            f"headers={len(session.headers)} retries={len(retry_callbacks)} "
            f"current_url={result.current_url or '<unknown>'}"
        )
        DanbooruHttpxSessionVerification(
            self.interface,
            tab_ids,
            retry_callbacks,
            controller=self,
        ).submit()
