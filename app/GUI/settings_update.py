"""Update prompts for the Settings page: the "new version" banner and the manual
"check for update" row.

UI-only module: ``core.update`` owns the version decision and ``core.updater`` owns
the install command. Nothing here touches the network, the config store or a thread --
the checker, install launch, "skip this version" persistence and InfoBar feedback
belong to ``SettingInterface``; keeping the widgets dumb makes them smoke-testable.

The banner is a ``PrimaryPushSettingCard`` whose trailing (accent) button opens a
custom modal with the release notes, "skip this version" parked on the left. The
primary action *installs*: ``on_install`` launches ``core.updater`` (detached process
that waits for this interpreter to exit); the dialog itself never runs a command.
"""
from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, qtTrId
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon as FIF,
    HyperlinkButton,
    InfoBadge,
    PrimaryPushSettingCard,
    PushButton,
    SubtitleLabel,
    TextBrowser,
    TransparentToolButton,
    isDarkTheme,
    setCustomStyleSheet,
)

import res
from ui.qfluent.components.icons import AcggrIcon
from ui.qfluent.components.in_window_dialog import InWindowModalLayer
from ui.qfluent.components.setting_cards import WidgetSettingCard

if TYPE_CHECKING:
    # Type-only import: ``core.update`` pulls httpx + the network stack on
    # import, and a settings widget must not pay that (nor a cycle risk) just to
    # be imported. ``UpdateInfo`` is consumed as attributes only.
    from core.update import UpdateInfo


#: ``published_at`` -> ``YYYY-MM-DD``. Matched rather than blindly sliced: a
#: non-ISO value ("unknown", "2026") must stay readable instead of losing its
#: tail to a fixed 10-char cut.
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

#: Commit SHA suffix the release tooling appends to every generated note, e.g.
#: ``... (0123456789abcdef0123456789abcdef01234567)``.
_COMMIT_SUFFIX_RE = re.compile(r"\s*\(\s*[0-9a-f]{40}.*\)")
#: Redundant top-level version heading (``## acggr-py `v0.1.3```), already shown in the modal title.
_LEADING_VERSION_HEADING_RE = re.compile(
    r"^\s*##\s+(?:acggr(?:-py)?\s+)?`?v?\d+(?:\.\d+)*[^`\n]*`?\s*(?:\([^)\n]+\))?\s*\n*",
    re.IGNORECASE,
)
_INLINE_TOKEN_RE = re.compile(r"`([^`\n]+)`|\[([^\]\n]+)\]\((https?://[^\s)]+)\)|\*\*([^*\n]+)\*\*")


def _is_prerelease_version(version: str) -> bool:
    """Channel of ``version`` (beta/rc vs final), from the version policy.

    Imported lazily and failure-tolerant: the classifier lives in
    ``core.update``, which pulls httpx at import time, and this module is
    imported while the settings page is built (startup path). A miss only
    downgrades the dialog heading to the stable wording.
    """
    try:
        from core.update import is_prerelease

        return bool(is_prerelease(version))
    except Exception:  # noqa: BLE001 - a heading must not break the dialog
        return False


def _resolve_update_channel(info: UpdateInfo) -> str:
    """Resolve release channel as ``"preview"`` or ``"stable"`` from metadata/version."""
    raw_channel = str(getattr(info, "channel", "") or "").strip().lower()
    if raw_channel in {"preview", "pre", "prerelease", "beta", "alpha", "rc", "nightly", "canary"}:
        return "preview"
    if raw_channel in {"stable", "release", "final"}:
        return "stable"
    raw_prerelease = getattr(info, "prerelease", None)
    if isinstance(raw_prerelease, bool):
        return "preview" if raw_prerelease else "stable"
    return "preview" if _is_prerelease_version(str(getattr(info, "version", "") or "")) else "stable"


def _display_version(version: str) -> str:
    cleaned = str(version or "").strip()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith(("v", "V")) else f"v{cleaned}"


def _release_day(published_at: str) -> str:
    """``2026-11-30T12:00:00Z`` -> ``2026-11-30``; anything else left as-is."""
    raw = str(published_at or "").strip()
    match = _ISO_DAY_RE.match(raw)
    return match.group(0) if match else raw


def _hint_text(current_version: str, published_at: str) -> str:
    """One hint, two keys: an empty date must not leave a dangling separator.

    ``"当前 1.0.0 · 发布于 "`` reads as a rendering bug, so the no-date variant
    is a separate translatable string instead of a conditional suffix glued at
    runtime (translators own the whole sentence, both branches).
    """
    day = _release_day(published_at)
    if not day:
        return qtTrId("settings.update.available_hint_no_date").format(current=current_version)
    return qtTrId("settings.update.available_hint").format(current=current_version, date=day)


def _clean_notes(notes: str) -> str:
    """Release body -> the part a user wants to read in a compact dialog box.

    - strips a redundant leading ``## acggr-py vX.Y.Z`` heading (already in the dialog header);
    - drops everything after a ``---`` rule (asset list / checksum footer);
    - strips trailing ``(40-hex-sha)`` bookkeeping suffixes.
    """
    note = str(notes or "").strip()
    note = note.split("\n---")[0]
    note = _LEADING_VERSION_HEADING_RE.sub("", note, count=1)
    note = _COMMIT_SUFFIX_RE.sub("", note)
    return note.strip()


def _format_inline_md(text: str, *, code_bg: str, code_fg: str, link_fg: str) -> str:
    parts: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            parts.append(html.escape(text[pos:match.start()]))
        code_span, link_label, link_url, bold_span = match.groups()
        if code_span is not None:
            escaped_code = html.escape(code_span)
            parts.append(
                f"<span style=\"font-family:'Cascadia Mono','Consolas','Segoe UI',monospace;"
                f" font-size:12px; font-weight:600; background-color:{code_bg};"
                f" color:{code_fg};#\">&nbsp;{escaped_code}&nbsp;</span>".replace(";#\"", "\"")
            )
        elif link_label is not None and link_url is not None:
            parts.append(
                f"<a href=\"{html.escape(link_url, quote=True)}\""
                f" style=\"color:{link_fg}; text-decoration:none; font-weight:600;\">"
                f"{html.escape(link_label)}</a>"
            )
        elif bold_span is not None:
            parts.append(f"<b>{html.escape(bold_span)}</b>")
        pos = match.end()
    if pos < len(text):
        parts.append(html.escape(text[pos:]))
    return "".join(parts)


def _render_notes_html(notes: str, *, dark: bool) -> str:
    """Render cleaned Markdown release notes as spaced, Fluent-styled Qt rich HTML."""
    heading_fg = "#f8fafc" if dark else "#0f172a"
    group_fg = "#38bdf8" if dark else "#0369a1"
    body_fg = "#e2e8f0" if dark else "#1e293b"
    bullet_fg = "#2dd4bf" if dark else "#0d9488"
    code_bg = "#334155" if dark else "#dbeafe"
    code_fg = "#f8fafc" if dark else "#0c4a6e"
    link_fg = "#38bdf8" if dark else "#0284c7"

    blocks: list[str] = []
    first_group = True
    for raw in notes.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("### "):
            label = _format_inline_md(
                stripped[4:].strip(), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg
            )
            blocks.append(
                f"<div style=\"margin-top:2px; margin-bottom:8px; font-size:14px;"
                f" font-weight:700; color:{heading_fg};\">{label}</div>"
            )
            continue
        if stripped.startswith("## "):
            label = _format_inline_md(
                stripped[3:].strip(), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg
            )
            blocks.append(
                f"<div style=\"margin-top:4px; margin-bottom:8px; font-size:15px;"
                f" font-weight:700; color:{heading_fg};\">{label}</div>"
            )
            continue
        sub_match = re.match(r"^\s{2,}[+*-]\s+(.+)$", raw)
        if sub_match:
            item = _format_inline_md(
                sub_match.group(1).strip(), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg
            )
            blocks.append(
                f"<div style=\"margin-left:12px; margin-top:3px; margin-bottom:6px;"
                f" font-size:13px; line-height:145%; color:{body_fg};\">"
                f"<span style=\"color:{bullet_fg}; font-weight:700;\">•</span>&nbsp; {item}</div>"
            )
            continue
        top_match = re.match(r"^[+*-]\s+(.+)$", raw)
        if top_match:
            top_margin = "4px" if first_group else "12px"
            first_group = False
            group = _format_inline_md(
                top_match.group(1).strip(), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg
            )
            blocks.append(
                f"<div style=\"margin-top:{top_margin}; margin-bottom:4px; font-size:13.5px;"
                f" font-weight:700; color:{group_fg};\">{group}</div>"
            )
            continue
        para = _format_inline_md(stripped, code_bg=code_bg, code_fg=code_fg, link_fg=link_fg)
        blocks.append(
            f"<div style=\"margin-top:4px; margin-bottom:6px; font-size:13px;"
            f" line-height:145%; color:{body_fg};\">{para}</div>"
        )

    inner = "\n".join(blocks)
    return (
        "<div style=\"font-family:'Segoe UI','Microsoft YaHei UI','Microsoft YaHei','PingFang SC',sans-serif;"
        " padding-bottom:6px;\">"
        f"{inner}</div>"
    )


class UpdateAvailableCard(PrimaryPushSettingCard):
    """Top-of-page banner: "a newer acggr exists" plus a details button.

    Hidden by default so an offline launch, an up-to-date build and a skipped
    version look identical: no banner, no placeholder row.
    """

    def __init__(
        self,
        parent=None,
        *,
        on_skip: Callable[[str], None] | None = None,
        on_install: Callable[[str], None] | None = None,
    ):
        super().__init__(
            text=qtTrId("settings.update.view_details"),
            icon=FIF.UPDATE,
            title="",
            content="",
            parent=parent,
        )
        self.setObjectName("UpdateAvailableCard")
        self._on_skip = on_skip
        self._on_install = on_install
        self._info: UpdateInfo | None = None
        self._dialog: UpdateDetailsDialog | None = None
        # ``clicked`` (not ``button.clicked``): PushSettingCard already forwards
        # the trailing button's signal, so the card stays wireable even if qfw
        # ever swaps the widget behind that button.
        self.clicked.connect(self._show_details)
        # The cleared state *is* the initial state (hidden + empty texts), so a
        # later clear_update cannot drift from what construction looks like.
        self.clear_update()

    def apply_update(self, info: UpdateInfo, *, current_version: str) -> None:
        """Fill the banner from ``info`` and reveal it.

        Idempotent: a re-check (the user pressed "检查更新" again) only rewrites
        the two texts. The widget, its layout and the button signal are never
        rebuilt, so repeat calls cannot double-connect the details button.
        """
        self._info = info
        self.setTitle(qtTrId("settings.update.available_title").format(version=info.version))
        self.setContent(_hint_text(current_version, info.published_at))
        self.show()

    def clear_update(self) -> None:
        """Hide and forget the last result (up to date, skipped, offline).

        The texts are blanked, not just the widget hidden: a hidden widget can
        still be read by accessibility tooling (and by the screenshot helper),
        and it must not advertise a version the user already dismissed.
        """
        self._info = None
        self.setTitle("")
        self.setContent("")
        self.hide()

    def _show_details(self) -> None:
        """Open one modal details box, and never two.

        The button is disabled for the whole ``exec()``: a modal box does not
        block the rest of the UI in a way that prevents a second click landing
        on this button, and two boxes would stack two masks over the window.
        """
        info = self._info
        if info is None or self._dialog is not None:
            return
        self.button.setEnabled(False)
        dialog = UpdateDetailsDialog(
            info,
            self.window(),
            on_skip=self._on_skip,
            on_install=self._on_install,
        )
        # Held in an attribute for the lifetime of the modal loop: a local-only
        # reference lets PySide6 drop the Python wrapper while C++ still shows
        # the box.
        self._dialog = dialog

        def _on_closed(_code: int = 0, dlg=dialog) -> None:
            if self._dialog is dlg:
                self._dialog = None
            self.button.setEnabled(True)
            dlg.deleteLater()

        dialog.finished.connect(_on_closed)
        dialog.open()


class UpdateDetailsDialog(InWindowModalLayer):
    """In-window release-notes scrim box for one ``UpdateInfo``.

    ``InWindowModalLayer`` rather than ``QMessageBox``: the notes need a
    scrollable read-only area rendered as Markdown, and the third action ("skip
    this version") has no place in a stock message box.

    ``parent`` is positional and required: the scrim is sized from the host
    window (``parent.width()``), so ``None`` fails immediately here.
    """

    #: Preferred and maximum dialog body width; clamps dynamically to narrow host windows.
    WIDTH = 560
    MAX_WIDTH = 680
    #: Notes reading area: never a one-line sliver, never taller than the host allows.
    MIN_NOTES_HEIGHT = 120
    MAX_NOTES_HEIGHT = 380

    def __init__(
        self,
        info: UpdateInfo,
        parent,
        *,
        on_skip: Callable[[str], None] | None = None,
        on_unskip: Callable[[str], None] | None = None,
        on_install: Callable[[str], None] | None = None,
        is_skipped: bool = False,
        lang: str | None = None,
    ):
        super().__init__(parent)
        self._info = info
        self._on_skip = on_skip
        self._on_unskip = on_unskip
        self._on_install = on_install
        self._is_skipped = bool(is_skipped)
        self._channel = _resolve_update_channel(info)

        # Two literal calls, not a computed key: the i18n scanner reads
        # ``qtTrId("...")`` literals by AST, so a ``title_key`` variable would
        # silently drop both wordings from the tables.
        if self._channel == "preview":
            title = qtTrId("settings.update.dialog_preview").format(version=info.version)
            badge_text = qtTrId("settings_ux.update.channel_preview")
            badge_light, badge_dark = QColor("#d97706"), QColor("#b45309")
        else:
            title = qtTrId("settings.update.dialog_stable").format(version=info.version)
            badge_text = qtTrId("settings_ux.update.channel_stable")
            badge_light, badge_dark = QColor("#15803d"), QColor("#166534")
        self.titleLabel = SubtitleLabel(title, self)

        self.channelBadge = InfoBadge.custom(badge_text, badge_light, badge_dark, parent=self)
        self.channelBadge.setObjectName("UpdateChannelBadge")
        self.channelBadge.setProperty("channel", self._channel)
        self.channelBadge.setAlignment(Qt.AlignCenter)
        self.channelBadge.setFixedHeight(22)
        badge_qss = (
            "InfoBadge#UpdateChannelBadge {"
            " color: #ffffff; font-weight: 600; padding: 2px 8px;"
            " }"
        )
        setCustomStyleSheet(self.channelBadge, badge_qss, badge_qss)
        self.channelBadge.adjustSize()

        # Dismissal is an icon affordance, not a third text button: "稍后"-style
        # wording made the user ask what it even means, and the banner behind the
        # mask already carries the decision (it stays until acted on).
        self.closeButton = TransparentToolButton(AcggrIcon.CLOSE, self)
        self.closeButton.setToolTip(qtTrId("settings.update.close"))
        self.closeButton.clicked.connect(self.reject)
        self.headerLayout = QHBoxLayout()
        self.headerLayout.setContentsMargins(0, 0, 0, 0)
        self.headerLayout.setSpacing(8)
        self.headerLayout.addWidget(self.titleLabel, 1)
        self.headerLayout.addWidget(self.channelBadge, 0, Qt.AlignVCenter)
        self.headerLayout.addWidget(self.closeButton, 0, Qt.AlignVCenter)

        self.browser = TextBrowser(self)
        self.browser.setObjectName("UpdateNotesBrowser")
        # Notes carry links (compare-URL, issue refs). Handing them to the OS
        # browser keeps this box a read-only summary instead of turning it into
        # an embedded browser with no back button.
        self.browser.setOpenExternalLinks(True)
        self._apply_browser_chrome()
        active_lang = res.resolve_language(lang or res.lang)
        self._raw_notes = (
            info.notes_for(active_lang)
            if hasattr(info, "notes_for")
            else str(info.notes or "")
        )
        self._fill_notes(self._raw_notes)

        self.viewLayout.addLayout(self.headerLayout)
        self.viewLayout.addWidget(self.browser)

        # The primary action is the update itself, not a page to read. Dismissal is
        # covered by the close icon above; there is no separate "later" button.
        self.yesButton.setText(qtTrId("settings.update.install_now"))
        self.cancelButton.hide()
        # Skipping/unskipping a version is a decision, not a way to close the
        # box, so it stays parked on the far left.
        skip_label = (
            qtTrId("settings_ux.update.unskip_version")
            if self._is_skipped and self._on_unskip is not None
            else qtTrId("settings.update.skip_version")
        )
        self.skipButton = PushButton(skip_label, self.buttonGroup)
        self.skipButton.clicked.connect(self._on_skip_clicked)
        self.buttonLayout.insertWidget(0, self.skipButton, 0, Qt.AlignVCenter)
        # Hiding the cancel button leaves qfw's stretch on the primary, which
        # made "立即更新" fill half the footer. Keep it a normal-width button on
        # the right: skip | <space> | primary.
        primary_index = self.buttonLayout.indexOf(self.yesButton)
        self.buttonLayout.setStretch(primary_index, 0)
        self.buttonLayout.insertStretch(primary_index, 1)

        self._sync_card_size()

    def _apply_browser_chrome(self) -> None:
        light_qss = (
            "TextBrowser#UpdateNotesBrowser {"
            " background-color: rgba(248, 250, 252, 0.92);"
            " border: 1px solid rgba(15, 23, 42, 0.10);"
            " border-radius: 8px;"
            " padding: 6px 10px;"
            " }"
        )
        dark_qss = (
            "TextBrowser#UpdateNotesBrowser {"
            " background-color: rgba(15, 23, 42, 0.45);"
            " border: 1px solid rgba(255, 255, 255, 0.09);"
            " border-radius: 8px;"
            " padding: 6px 10px;"
            " }"
        )
        setCustomStyleSheet(self.browser, light_qss, dark_qss)

    def _apply_theme(self, _theme=None) -> None:
        if hasattr(self, "browser"):
            self._apply_browser_chrome()
            self._fill_notes(getattr(self, "_raw_notes", ""))
            self._sync_card_size()

    def sync_host_geometry(self) -> None:
        super().sync_host_geometry()
        if hasattr(self, "browser"):
            self._sync_card_size()

    def _sync_card_size(self) -> None:
        parent = self.parentWidget()
        host_w = parent.width() if parent is not None and parent.width() > 0 else (self.WIDTH + 48)
        host_h = parent.height() if parent is not None and parent.height() > 0 else 760
        avail_w = max(300, host_w - 48)
        preferred_w = min(self.MAX_WIDTH, max(self.WIDTH, int(host_w * 0.62)))
        width = min(avail_w, preferred_w)
        self.widget.setMinimumWidth(width)
        self.widget.setMaximumWidth(width)
        self.widget.setFixedWidth(width)
        avail_notes_h = max(self.MIN_NOTES_HEIGHT, min(self.MAX_NOTES_HEIGHT, host_h - 215))
        self._fit_notes_height(width, max_height=avail_notes_h)

    def _fill_notes(self, notes: str) -> None:
        """Render cleaned Markdown notes into Fluent-styled rich HTML."""
        note = _clean_notes(notes)
        if not note:
            self.browser.setPlainText(qtTrId("settings.update.notes_empty"))
            return
        self.browser.setHtml(_render_notes_html(note, dark=isDarkTheme()))

    def _fit_notes_height(self, width: int, *, max_height: int | None = None) -> None:
        """Grow to the content, clamped to the current viewport height."""
        cap = self.MAX_NOTES_HEIGHT if max_height is None else max_height
        document = self.browser.document()
        document.setTextWidth(max(220, width - 76))
        needed = int(document.size().height()) + 16
        self.browser.setFixedHeight(
            max(self.MIN_NOTES_HEIGHT, min(needed, cap)))

    def validate(self) -> bool:
        """Hand the install off, then let the box accept.

        Hooked into ``validate`` (called by ``InWindowModalLayer`` before
        ``accept``) instead of ``yesButton.clicked``: the qfw click handler is
        private, and validate runs inside it -- the launch happens before the
        dialog closes, without re-wiring the accept path.

        The callback is fire-and-forget: it spawns the detached updater and asks
        the app to quit. Returning ``True`` only means "close this box".
        """
        version = str(self._info.version or "")
        if self._on_install is not None and version:
            self._on_install(version)
        return True

    def _on_skip_clicked(self) -> None:
        # Disabled before the callback so a double click cannot persist the same
        # skip twice (or persist a version the dialog is about to forget).
        self.skipButton.setEnabled(False)
        version = str(self._info.version)
        if self._is_skipped and self._on_unskip is not None:
            self._on_unskip(version)
        elif self._on_skip is not None:
            self._on_skip(version)
        self.accept()


class UpdateCheckCard(WidgetSettingCard):
    """The "版本 / 检查更新" row, typically last in the settings page.

    ``current_version`` is a parameter rather than a read of
    ``core.variables``: the caller already knows the running build, and the row
    should not pull the version module just to print one line.
    """

    def __init__(
        self,
        parent=None,
        *,
        current_version: str = "",
        on_check: Callable[[], None] | None = None,
        on_view_skipped: Callable[[UpdateInfo], None] | None = None,
    ):
        self._actions = QWidget()
        self._actions.setObjectName("UpdateCheckActions")
        actions_layout = QHBoxLayout(self._actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(8)

        self.skippedButton = HyperlinkButton("", "", self._actions, icon=FIF.INFO)
        self.skippedButton.setObjectName("UpdateSkippedNoticeButton")
        self.skippedButton.hide()

        self.button = PushButton(qtTrId("settings.update.check_button"), self._actions)
        actions_layout.addWidget(self.skippedButton, 0, Qt.AlignVCenter)
        actions_layout.addWidget(self.button, 0, Qt.AlignVCenter)

        super().__init__(
            FIF.SYNC,
            qtTrId("settings.update.check_title"),
            qtTrId("settings.update.check_hint").format(version=current_version),
            self._actions,
            parent,
        )
        self.setObjectName("UpdateCheckCard")
        self._on_check = on_check
        self._on_view_skipped = on_view_skipped
        self._checking = False
        self._skipped_info: UpdateInfo | None = None
        if on_check is not None:
            # ``clicked`` emits a bool; routed through a slot so ``on_check``
            # keeps its documented zero-argument signature.
            self.button.clicked.connect(self._request_check)
        self.skippedButton.clicked.connect(self._request_view_skipped)

    @property
    def skipped_info(self) -> UpdateInfo | None:
        return self._skipped_info

    def show_skipped_update(self, info: UpdateInfo) -> None:
        """Reveal the inline skipped-version link next to the manual check button."""
        self._skipped_info = info
        display_ver = _display_version(str(getattr(info, "version", "") or ""))
        self.skippedButton.setText(
            qtTrId("settings_ux.update.skipped_notice").format(version=display_ver)
        )
        self.skippedButton.show()

    def clear_skipped_update(self) -> None:
        """Hide and blank the inline skipped-version link."""
        self._skipped_info = None
        self.skippedButton.setText("")
        self.skippedButton.hide()

    def _request_view_skipped(self) -> None:
        if self._skipped_info is None or self._on_view_skipped is None:
            return
        self._on_view_skipped(self._skipped_info)

    def _request_check(self) -> None:
        if self._checking or self._on_check is None:
            return
        self._on_check()

    def set_checking(self, checking: bool) -> None:
        """Busy state: disabled button plus "checking..." label.

        Both parts matter -- the label explains the wait, the disabled button is
        what actually stops a second request from being queued.
        """
        self._checking = bool(checking)
        self.button.setText(
            qtTrId("settings.update.checking") if self._checking
            else qtTrId("settings.update.check_button")
        )
        self.button.setEnabled(not self._checking)
