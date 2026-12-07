from __future__ import annotations

from pathlib import Path
import typing as t

from PySide6.QtCore import QEvent, QSize, Qt, qtTrId
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qframelesswindow import FramelessDialog
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    EditableComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SegmentedWidget,
    StrongBodyLabel,
    TransparentToolButton,
)

from core.config.qc import danbooru_cfg
from core.script.image.danbooru.models import DanbooruRuntimeConfig
from ui.async_task import AsyncTaskManager, summarize_error_message
from ui.core.theme import theme_mgr
from ui.qfluent.components.icons import AcggrIcon

from ..style import DanbooruUiPalette

if t.TYPE_CHECKING:
    from core.script.image.danbooru.bookmark_discord import DiscordWebhookPublishResult
    from core.script.image.danbooru.bookmark_share import (
        BookmarkImportPreview,
        BookmarkImportResult,
        DanbooruBookmarkPack,
        GroupImportDiff,
    )

_DEFAULT_FAV_KEYS = frozenset({"normal", "Favorites"})
_BOOKMARK_FILE_FILTER = "ACGGR Bookmarks (*.acggr-bookmarks.json);;JSON (*.json)"
_TAB_SHARE = "share"
_TAB_IMPORT = "import"


def _build_dialog_stylesheet(palette: DanbooruUiPalette, object_name: str) -> str:
    """Build theme-aware Fluent 2 surface styling for the bookmark share/import dialog."""
    return f"""
        #{object_name} {{
            background-color: {palette.canvas};
            color: {palette.text};
        }}
        #BookmarkShareHeader {{
            background-color: {palette.shell};
            border: 1px solid {palette.shell_border};
            border-radius: 10px;
        }}
        #BookmarkShareCard {{
            background-color: {palette.section};
            border: 1px solid {palette.section_border};
            border-radius: 10px;
        }}
        #BookmarkShareBanner {{
            background-color: {palette.shell};
            border: 1px solid {palette.shell_border};
            border-radius: 8px;
        }}
        #BookmarkShareScrollHost {{
            background: transparent;
        }}
    """


def _resolve_proxy() -> str | None:
    proxies = DanbooruRuntimeConfig.from_conf().proxies
    return proxies[0] if proxies else None


def _normalize_payload_groups(
    favorites_payload: dict[str, list[str]] | None,
) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Split raw favorites payload into (default_tags, [(custom_name, tags), ...])."""
    default_tags: list[str] = []
    custom_groups: list[tuple[str, list[str]]] = []
    if not isinstance(favorites_payload, dict):
        return default_tags, custom_groups
    for raw_name, raw_tags in favorites_payload.items():
        name = str(raw_name or "").strip()
        if not name or name == "History" or not isinstance(raw_tags, list):
            continue
        tags = [str(tag).strip() for tag in raw_tags if str(tag or "").strip()]
        if name in _DEFAULT_FAV_KEYS:
            for tag in tags:
                if tag not in default_tags:
                    default_tags.append(tag)
            continue
        custom_groups.append((name, tags))
    return default_tags, custom_groups


class DanbooruBookmarkShareDialog(FramelessDialog):
    """Single-window two-pivot Fluent 2 dialog for Danbooru bookmark share and import."""

    def __init__(
        self,
        favorites_payload: dict[str, list[str]],
        *,
        translations: dict[str, str] | None = None,
        pin_tabs: list[str] | None = None,
        group_sections: dict[str, str] | None = None,
        initial_tab: str = _TAB_SHARE,
        parent=None,
    ):
        super().__init__(parent)
        self._dialog_object_name = "DanbooruBookmarkShareDialog"
        title = qtTrId("danbooru.bookmark_share.dialog_title")
        self.setObjectName(self._dialog_object_name)
        self.setWindowTitle(title)
        self.titleBar.minBtn.hide()
        self.titleBar.maxBtn.hide()
        self.titleBar.closeBtn.hide()
        self._task_mgr = AsyncTaskManager(self)

        self._favorites_payload = dict(favorites_payload or {})
        self._translations = dict(translations or {})
        self._pin_tabs = [str(item).strip() for item in (pin_tabs or []) if str(item or "").strip()]
        self._group_sections = dict(group_sections or {})
        self._default_tags, self._custom_groups = _normalize_payload_groups(self._favorites_payload)

        self.default_checkbox: CheckBox | None = None
        self.group_checkboxes: dict[str, CheckBox] = {}
        self._uploading = False

        self._pack: "DanbooruBookmarkPack | None" = None
        self._current_preview: "BookmarkImportPreview | None" = None
        self._import_result: "BookmarkImportResult | None" = None
        self._fetching = False
        self.import_default_checkbox: CheckBox | None = None
        self.import_group_checkboxes: dict[str, CheckBox] = {}

        self.setMinimumSize(680, 660)
        self.resize(700, 680)
        self._setup_chrome(title)
        self._setup_share_page()
        self._setup_import_page()
        self._reload_webhook_histories()
        self.set_current_tab(initial_tab if initial_tab in {_TAB_SHARE, _TAB_IMPORT} else _TAB_SHARE)

        self._theme_callback = self._apply_theme
        theme_mgr.subscribe(self._theme_callback)
        self.destroyed.connect(self._unsubscribe_theme)
        self._apply_theme()
        self._update_summary()

    @property
    def import_result(self) -> "BookmarkImportResult | None":
        return self._import_result

    def current_tab(self) -> str:
        return _TAB_IMPORT if self.pages.currentWidget() is self.import_page else _TAB_SHARE

    def set_current_tab(self, route_key: str) -> None:
        target = _TAB_IMPORT if route_key == _TAB_IMPORT else _TAB_SHARE
        self.pivot.setCurrentItem(target)
        self.pages.setCurrentWidget(self.import_page if target == _TAB_IMPORT else self.share_page)

    def _on_pivot_changed(self, route_key: str) -> None:
        self.pages.setCurrentWidget(
            self.import_page if route_key == _TAB_IMPORT else self.share_page
        )

    def _setup_chrome(self, title: str):
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(14, 10, 14, 16)
        self.root_layout.setSpacing(10)

        self.header_shell = QFrame(self)
        self.header_shell.setObjectName("BookmarkShareHeader")
        self.header_shell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header_shell.installEventFilter(self)
        header_layout = QHBoxLayout(self.header_shell)
        header_layout.setContentsMargins(14, 6, 8, 6)
        header_layout.setSpacing(10)
        self.header_title = StrongBodyLabel(title, self.header_shell)
        self.header_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.pivot = SegmentedWidget(self.header_shell)
        self.pivot.setObjectName("BookmarkSharePivot")
        self.pivot.addItem(_TAB_SHARE, qtTrId("danbooru.bookmark_share.tab_share"))
        self.pivot.addItem(_TAB_IMPORT, qtTrId("danbooru.bookmark_share.tab_import"))
        self.pivot.currentItemChanged.connect(self._on_pivot_changed)
        self.close_btn = TransparentToolButton(AcggrIcon.CLOSE, self.header_shell)
        self.close_btn.setIconSize(QSize(16, 16))
        self.close_btn.clicked.connect(self.reject)
        header_layout.addWidget(self.header_title)
        header_layout.addStretch(1)
        header_layout.addWidget(self.pivot)
        header_layout.addStretch(1)
        header_layout.addWidget(self.close_btn)
        self.root_layout.addWidget(self.header_shell, 0)

        self.pages = QStackedWidget(self)
        self.root_layout.addWidget(self.pages, 1)

    def _setup_share_page(self):
        self.share_page = QWidget(self.pages)
        page_layout = QVBoxLayout(self.share_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)

        meta_card = QFrame(self.share_page)
        meta_card.setObjectName("BookmarkShareCard")
        meta_layout = QHBoxLayout(meta_card)
        meta_layout.setContentsMargins(12, 10, 12, 10)
        meta_layout.setSpacing(8)
        self.title_edit = LineEdit(meta_card)
        self.title_edit.setPlaceholderText(qtTrId("danbooru.bookmark_share.title_placeholder"))
        self.title_edit.setMaxLength(120)
        self.title_edit.textChanged.connect(self._update_summary)
        self.note_edit = LineEdit(meta_card)
        self.note_edit.setPlaceholderText(qtTrId("danbooru.bookmark_share.note_placeholder"))
        self.note_edit.setMaxLength(500)
        self.note_edit.textChanged.connect(self._update_summary)
        meta_layout.addWidget(self.title_edit, 1)
        meta_layout.addWidget(self.note_edit, 2)
        page_layout.addWidget(meta_card, 0)

        scope_card = QFrame(self.share_page)
        scope_card.setObjectName("BookmarkShareCard")
        scope_layout = QVBoxLayout(scope_card)
        scope_layout.setContentsMargins(12, 10, 12, 10)
        scope_layout.setSpacing(8)

        scope_header = QHBoxLayout()
        scope_header.setContentsMargins(0, 0, 0, 0)
        scope_header.setSpacing(8)
        scope_label = StrongBodyLabel(qtTrId("danbooru.bookmark_share.scope_header"), scope_card)
        self.select_all_btn = PushButton(qtTrId("danbooru.bookmark_share.select_all"), scope_card)
        self.select_all_btn.clicked.connect(lambda: self._set_all_groups(True))
        self.clear_all_btn = PushButton(qtTrId("danbooru.bookmark_share.clear_all"), scope_card)
        self.clear_all_btn.clicked.connect(lambda: self._set_all_groups(False))
        scope_header.addWidget(scope_label)
        scope_header.addStretch(1)
        scope_header.addWidget(self.select_all_btn)
        scope_header.addWidget(self.clear_all_btn)
        scope_layout.addLayout(scope_header)

        self.scope_scroll = ScrollArea(scope_card)
        self.scope_scroll.setWidgetResizable(True)
        self.scope_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scope_scroll.enableTransparentBackground()
        scope_host = QWidget(self.scope_scroll)
        scope_host.setObjectName("BookmarkShareScrollHost")
        host_layout = QVBoxLayout(scope_host)
        host_layout.setContentsMargins(4, 4, 4, 4)
        host_layout.setSpacing(6)

        if self._default_tags:
            cb = CheckBox(
                qtTrId("danbooru.bookmark_share.group_item").format(
                    name=qtTrId("danbooru.favorites.default_group"),
                    count=len(self._default_tags),
                ),
                scope_host,
            )
            cb.setChecked(True)
            cb.stateChanged.connect(self._update_summary)
            self.default_checkbox = cb
            host_layout.addWidget(cb)

        for group_name, tags in self._custom_groups:
            cb = CheckBox(
                qtTrId("danbooru.bookmark_share.group_item").format(
                    name=group_name,
                    count=len(tags),
                ),
                scope_host,
            )
            cb.setChecked(True)
            cb.stateChanged.connect(self._update_summary)
            self.group_checkboxes[group_name] = cb
            host_layout.addWidget(cb)

        if not self._default_tags and not self._custom_groups:
            empty_label = CaptionLabel(qtTrId("danbooru.bookmark_share.empty_favorites"), scope_host)
            host_layout.addWidget(empty_label)
        host_layout.addStretch(1)
        self.scope_scroll.setWidget(scope_host)
        scope_layout.addWidget(self.scope_scroll, 1)

        options_row = QHBoxLayout()
        options_row.setContentsMargins(0, 0, 0, 0)
        options_row.setSpacing(16)
        self.include_translations_cb = CheckBox(
            qtTrId("danbooru.bookmark_share.include_translations").format(
                count=len(self._translations),
            ),
            scope_card,
        )
        self.include_translations_cb.setChecked(bool(self._translations))
        self.include_translations_cb.setEnabled(bool(self._translations))
        self.include_translations_cb.stateChanged.connect(self._update_summary)

        self.include_pin_tabs_cb = CheckBox(
            qtTrId("danbooru.bookmark_share.include_pin_tabs").format(
                count=len(self._pin_tabs),
            ),
            scope_card,
        )
        self.include_pin_tabs_cb.setChecked(bool(self._pin_tabs))
        self.include_pin_tabs_cb.setEnabled(bool(self._pin_tabs))
        self.include_pin_tabs_cb.stateChanged.connect(self._update_summary)

        options_row.addWidget(self.include_translations_cb)
        options_row.addWidget(self.include_pin_tabs_cb)
        options_row.addStretch(1)
        scope_layout.addLayout(options_row)
        page_layout.addWidget(scope_card, 1)

        summary_banner = QFrame(self.share_page)
        summary_banner.setObjectName("BookmarkShareBanner")
        summary_layout = QHBoxLayout(summary_banner)
        summary_layout.setContentsMargins(12, 8, 12, 8)
        self.summary_label = CaptionLabel("", summary_banner)
        self.summary_label.setWordWrap(True)
        summary_layout.addWidget(self.summary_label, 1)
        page_layout.addWidget(summary_banner, 0)

        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(8)
        self.copy_code_btn = PrimaryPushButton(
            FIF.COPY, qtTrId("danbooru.bookmark_share.copy_code"), self.share_page
        )
        self.copy_code_btn.clicked.connect(self._copy_share_code)
        self.copy_discord_btn = PushButton(
            AcggrIcon.DISCORD, qtTrId("danbooru.bookmark_share.copy_discord"), self.share_page
        )
        self.copy_discord_btn.clicked.connect(self._copy_discord_card)
        self.export_json_btn = PushButton(
            FIF.SAVE, qtTrId("danbooru.bookmark_share.export_json"), self.share_page
        )
        self.export_json_btn.clicked.connect(self._export_json_file)
        actions_row.addWidget(self.copy_code_btn, 1)
        actions_row.addWidget(self.copy_discord_btn, 1)
        actions_row.addWidget(self.export_json_btn, 1)
        page_layout.addLayout(actions_row)

        discord_card = QFrame(self.share_page)
        discord_card.setObjectName("BookmarkShareCard")
        discord_layout = QVBoxLayout(discord_card)
        discord_layout.setContentsMargins(12, 10, 12, 10)
        discord_layout.setSpacing(6)
        discord_title = CaptionLabel(qtTrId("danbooru.bookmark_share.discord_section"), discord_card)
        discord_row = QHBoxLayout()
        discord_row.setContentsMargins(0, 0, 0, 0)
        discord_row.setSpacing(8)
        self.webhook_combo = EditableComboBox(discord_card)
        self.webhook_combo.setPlaceholderText(qtTrId("danbooru.bookmark_share.webhook_placeholder"))
        self.send_discord_btn = PushButton(
            AcggrIcon.MAIN_SHARE, qtTrId("danbooru.bookmark_share.send_discord"), discord_card
        )
        self.send_discord_btn.clicked.connect(self._send_to_discord)
        discord_row.addWidget(self.webhook_combo, 1)
        discord_row.addWidget(self.send_discord_btn, 0)
        discord_layout.addWidget(discord_title)
        discord_layout.addLayout(discord_row)
        page_layout.addWidget(discord_card, 0)

        self.pages.addWidget(self.share_page)

    def _setup_import_page(self):
        self.import_page = QWidget(self.pages)
        page_layout = QVBoxLayout(self.import_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)

        source_card = QFrame(self.import_page)
        source_card.setObjectName("BookmarkShareCard")
        source_layout = QVBoxLayout(source_card)
        source_layout.setContentsMargins(12, 10, 12, 10)
        source_layout.setSpacing(8)

        self.source_edit = PlainTextEdit(source_card)
        self.source_edit.setFixedHeight(88)
        self.source_edit.setPlaceholderText(qtTrId("danbooru.bookmark_share.source_placeholder"))
        source_layout.addWidget(self.source_edit)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        self.paste_btn = PushButton(
            FIF.PASTE, qtTrId("danbooru.bookmark_share.paste_clipboard"), source_card
        )
        self.paste_btn.clicked.connect(self._read_clipboard_and_parse)
        self.open_file_btn = PushButton(
            FIF.FOLDER, qtTrId("danbooru.bookmark_share.open_file"), source_card
        )
        self.open_file_btn.clicked.connect(self._open_json_file)
        self.parse_btn = PrimaryPushButton(
            FIF.SEARCH, qtTrId("danbooru.bookmark_share.parse_preview"), source_card
        )
        self.parse_btn.clicked.connect(self.parse_source)
        toolbar.addWidget(self.paste_btn)
        toolbar.addWidget(self.open_file_btn)
        toolbar.addStretch(1)
        toolbar.addWidget(self.parse_btn)
        source_layout.addLayout(toolbar)

        discord_pull_title = CaptionLabel(
            qtTrId("danbooru.bookmark_share.discord_import_section"), source_card
        )
        discord_pull_row = QHBoxLayout()
        discord_pull_row.setContentsMargins(0, 0, 0, 0)
        discord_pull_row.setSpacing(6)
        self.discord_webhook_combo = EditableComboBox(source_card)
        self.discord_webhook_combo.setPlaceholderText(
            qtTrId("danbooru.bookmark_share.webhook_placeholder")
        )
        self.discord_msg_edit = LineEdit(source_card)
        self.discord_msg_edit.setPlaceholderText(
            qtTrId("danbooru.bookmark_share.discord_msg_placeholder")
        )
        self.fetch_discord_btn = PushButton(
            AcggrIcon.DISCORD,
            qtTrId("danbooru.bookmark_share.discord_fetch_btn"),
            source_card,
        )
        self.fetch_discord_btn.clicked.connect(self._fetch_from_discord_webhook)
        discord_pull_row.addWidget(self.discord_webhook_combo, 2)
        discord_pull_row.addWidget(self.discord_msg_edit, 2)
        discord_pull_row.addWidget(self.fetch_discord_btn, 0)
        source_layout.addWidget(discord_pull_title)
        source_layout.addLayout(discord_pull_row)
        page_layout.addWidget(source_card, 0)

        preview_card = QFrame(self.import_page)
        preview_card.setObjectName("BookmarkShareCard")
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(12, 10, 12, 10)
        preview_layout.setSpacing(8)

        self.pack_meta_label = CaptionLabel(
            qtTrId("danbooru.bookmark_share.no_pack_loaded"), preview_card
        )
        self.pack_meta_label.setWordWrap(True)
        preview_layout.addWidget(self.pack_meta_label)

        self.diff_banner = QFrame(preview_card)
        self.diff_banner.setObjectName("BookmarkShareBanner")
        banner_layout = QHBoxLayout(self.diff_banner)
        banner_layout.setContentsMargins(10, 6, 10, 6)
        self.diff_summary_label = StrongBodyLabel("", self.diff_banner)
        self.diff_summary_label.setWordWrap(True)
        banner_layout.addWidget(self.diff_summary_label, 1)
        self.diff_banner.hide()
        preview_layout.addWidget(self.diff_banner)

        self.preview_scroll = ScrollArea(preview_card)
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.preview_scroll.enableTransparentBackground()
        self._preview_host = QWidget(self.preview_scroll)
        self._preview_host.setObjectName("BookmarkShareScrollHost")
        self._preview_host_layout = QVBoxLayout(self._preview_host)
        self._preview_host_layout.setContentsMargins(4, 4, 4, 4)
        self._preview_host_layout.setSpacing(6)
        self._preview_host_layout.addStretch(1)
        self.preview_scroll.setWidget(self._preview_host)
        preview_layout.addWidget(self.preview_scroll, 1)

        options_row = QHBoxLayout()
        options_row.setContentsMargins(0, 0, 0, 0)
        options_row.setSpacing(16)
        self.import_translations_cb = CheckBox(
            qtTrId("danbooru.bookmark_share.import_translations").format(count=0),
            preview_card,
        )
        self.import_translations_cb.setEnabled(False)
        self.import_translations_cb.stateChanged.connect(self._refresh_preview)

        self.import_pin_tabs_cb = CheckBox(
            qtTrId("danbooru.bookmark_share.import_pin_tabs").format(count=0),
            preview_card,
        )
        self.import_pin_tabs_cb.setEnabled(False)
        self.import_pin_tabs_cb.stateChanged.connect(self._refresh_preview)
        options_row.addWidget(self.import_translations_cb)
        options_row.addWidget(self.import_pin_tabs_cb)
        options_row.addStretch(1)
        preview_layout.addLayout(options_row)

        strategy_row = QHBoxLayout()
        strategy_row.setContentsMargins(0, 0, 0, 0)
        strategy_row.setSpacing(8)
        conflict_label = CaptionLabel(
            qtTrId("danbooru.bookmark_share.conflict_mode_label"), preview_card
        )
        self.conflict_combo = ComboBox(preview_card)
        self.conflict_combo.addItem(
            qtTrId("danbooru.bookmark_share.conflict_merge"), userData="merge"
        )
        self.conflict_combo.addItem(
            qtTrId("danbooru.bookmark_share.conflict_rename"), userData="rename"
        )
        self.conflict_combo.currentIndexChanged.connect(self._refresh_preview)

        translation_label = CaptionLabel(
            qtTrId("danbooru.bookmark_share.translation_mode_label"), preview_card
        )
        self.translation_combo = ComboBox(preview_card)
        self.translation_combo.addItem(
            qtTrId("danbooru.bookmark_share.translation_fill_missing"), userData="fill_missing"
        )
        self.translation_combo.addItem(
            qtTrId("danbooru.bookmark_share.translation_overwrite"), userData="overwrite"
        )
        self.translation_combo.currentIndexChanged.connect(self._refresh_preview)

        strategy_row.addWidget(conflict_label)
        strategy_row.addWidget(self.conflict_combo, 1)
        strategy_row.addWidget(translation_label)
        strategy_row.addWidget(self.translation_combo, 1)
        preview_layout.addLayout(strategy_row)
        page_layout.addWidget(preview_card, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        footer.addStretch(1)
        self.cancel_btn = PushButton(qtTrId("danbooru.bookmark_share.cancel"), self.import_page)
        self.cancel_btn.clicked.connect(self.reject)
        self.apply_btn = PrimaryPushButton(
            FIF.ACCEPT, qtTrId("danbooru.bookmark_share.apply_import"), self.import_page
        )
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply_import)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.apply_btn)
        page_layout.addLayout(footer)

        self.pages.addWidget(self.import_page)

    def _unsubscribe_theme(self, *_args):
        theme_mgr.unsubscribe(self._theme_callback)

    def _apply_theme(self, _theme=None):
        palette = DanbooruUiPalette.current()
        self.setStyleSheet(_build_dialog_stylesheet(palette, self._dialog_object_name))

    def _header_hits_interactive(self, position) -> bool:
        hit = self.header_shell.childAt(position)
        while hit is not None and hit is not self.header_shell:
            if isinstance(hit, QAbstractButton) or hit is self.pivot:
                return True
            hit = hit.parentWidget()
        return False

    def eventFilter(self, watched, event):
        if (
            watched is self.header_shell
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
            and not self._header_hits_interactive(event.position().toPoint())
        ):
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                return True
        return super().eventFilter(watched, event)

    def _show_info(self, factory, content: str, duration: int = 3200):
        return factory(
            title="",
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=duration,
            parent=self,
        )

    def closeEvent(self, event):
        self._task_mgr.cleanup()
        super().closeEvent(event)

    def _reload_webhook_histories(self, current_text: str | None = None):
        history_getter = getattr(danbooru_cfg, "get_discord_webhook_history", None)
        history = list(history_getter()) if callable(history_getter) else []
        for combo in (self.webhook_combo, self.discord_webhook_combo):
            combo.clear()
            if history:
                combo.addItems(history)
            if current_text is not None:
                combo.setText(current_text)
            elif not history:
                combo.setText("")

    # ---- Share tab actions ------------------------------------------------

    def _set_all_groups(self, checked: bool):
        if self.default_checkbox is not None:
            self.default_checkbox.setChecked(checked)
        for checkbox in self.group_checkboxes.values():
            checkbox.setChecked(checked)

    def build_current_pack(self) -> "DanbooruBookmarkPack":
        """Build a DanbooruBookmarkPack reflecting the current checkbox and metadata state."""
        from core.script.image.danbooru.bookmark_share import build_bookmark_pack

        include_default = bool(self.default_checkbox and self.default_checkbox.isChecked())
        selected_groups = [
            name for name, checkbox in self.group_checkboxes.items() if checkbox.isChecked()
        ]
        return build_bookmark_pack(
            self._favorites_payload,
            translations=self._translations,
            pin_tabs=self._pin_tabs,
            group_sections=self._group_sections,
            include_default=include_default,
            selected_groups=selected_groups,
            include_translations=self.include_translations_cb.isChecked(),
            include_pin_tabs=self.include_pin_tabs_cb.isChecked(),
            title=self.title_edit.text().strip(),
            note=self.note_edit.text().strip(),
        )

    def _update_summary(self, *_args):
        from core.script.image.danbooru.bookmark_share import BookmarkShareError, encode_share_code

        try:
            pack = self.build_current_pack()
        except BookmarkShareError as exc:
            self.copy_code_btn.setEnabled(False)
            self.copy_discord_btn.setEnabled(False)
            self.export_json_btn.setEnabled(False)
            self.send_discord_btn.setEnabled(False)
            self.summary_label.setText(str(exc))
            return
        has_content = not pack.is_empty()
        self.copy_code_btn.setEnabled(has_content)
        self.copy_discord_btn.setEnabled(has_content)
        self.export_json_btn.setEnabled(has_content)
        self.send_discord_btn.setEnabled(has_content and not self._uploading)
        if not has_content:
            self.summary_label.setText(qtTrId("danbooru.bookmark_share.summary_empty"))
            return
        code = encode_share_code(pack)
        self.summary_label.setText(
            qtTrId("danbooru.bookmark_share.summary_stats").format(
                groups=pack.group_count,
                tags=pack.total_tag_count,
                translations=len(pack.translations),
                pin_tabs=len(pack.pin_tabs),
                chars=len(code),
            )
        )

    def _copy_share_code(self):
        from core.script.image.danbooru.bookmark_share import encode_share_code

        pack = self.build_current_pack()
        if pack.is_empty():
            return
        code = encode_share_code(pack)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(code)
        self._show_info(InfoBar.success, qtTrId("danbooru.bookmark_share.code_copied"))

    def _copy_discord_card(self):
        from core.script.image.danbooru.bookmark_share import format_discord_markdown

        pack = self.build_current_pack()
        if pack.is_empty():
            return
        card = format_discord_markdown(pack)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(card)
        self._show_info(InfoBar.success, qtTrId("danbooru.bookmark_share.discord_copied"))

    def _export_json_file(self):
        from core.script.image.danbooru.bookmark_share import dumps_json

        pack = self.build_current_pack()
        if pack.is_empty():
            return
        path, _selected_filter = QFileDialog.getSaveFileName(
            self,
            qtTrId("danbooru.bookmark_share.export_dialog_title"),
            "danbooru-bookmarks.acggr-bookmarks.json",
            _BOOKMARK_FILE_FILTER,
        )
        if not path:
            return
        try:
            Path(path).write_text(dumps_json(pack), encoding="utf-8")
        except OSError as exc:
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.parse_failed").format(error=str(exc)),
                duration=5000,
            )
            return
        self._show_info(
            InfoBar.success,
            qtTrId("danbooru.bookmark_share.export_saved").format(path=path),
        )

    def _send_to_discord(self):
        from core.script.image.danbooru.bookmark_discord import (
            mask_webhook_url,
            upload_pack_to_discord_webhook,
            validate_discord_webhook_url,
        )
        from core.script.image.danbooru.bookmark_share import (
            BookmarkShareError,
            encode_share_code,
        )

        pack = self.build_current_pack()
        if pack.is_empty():
            return
        raw_url = self.webhook_combo.text().strip()
        if not raw_url:
            self._show_info(InfoBar.warning, qtTrId("danbooru.bookmark_share.webhook_empty"))
            return
        try:
            clean_url = validate_discord_webhook_url(raw_url)
        except BookmarkShareError as exc:
            safe_error = str(exc).replace(raw_url, mask_webhook_url(raw_url))
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.webhook_failed").format(error=safe_error),
                duration=5000,
            )
            return

        self._uploading = True
        self.send_discord_btn.setEnabled(False)
        self.send_discord_btn.setText(qtTrId("danbooru.bookmark_share.sending_discord"))
        proxy = _resolve_proxy()

        async def _upload():
            return await upload_pack_to_discord_webhook(clean_url, pack, proxy=proxy)

        def _on_success(result: "DiscordWebhookPublishResult"):
            self._uploading = False
            self.send_discord_btn.setText(qtTrId("danbooru.bookmark_share.send_discord"))
            self._update_summary()
            add_history = getattr(danbooru_cfg, "add_discord_webhook_history", None)
            if callable(add_history):
                add_history(clean_url)
            self._reload_webhook_histories(clean_url)
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(result.attachment_url or encode_share_code(pack))
            if result.message_id:
                sent_msg = qtTrId("danbooru.bookmark_share.discord_sent_with_id").format(
                    message_id=result.message_id,
                )
            else:
                sent_msg = qtTrId("danbooru.bookmark_share.discord_sent")
            self._show_info(InfoBar.success, sent_msg, duration=4500)

        def _on_error(error):
            self._uploading = False
            self.send_discord_btn.setText(qtTrId("danbooru.bookmark_share.send_discord"))
            self._update_summary()
            masked = mask_webhook_url(clean_url)
            summary = summarize_error_message(error).replace(clean_url, masked).replace(raw_url, masked)
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.webhook_failed").format(error=summary),
                duration=5000,
            )

        self._task_mgr.execute_simple_task(
            _upload,
            success_callback=_on_success,
            error_callback=_on_error,
            show_success_info=False,
            show_error_info=False,
            show_tooltip=False,
            task_id="danbooru-bookmark-discord-upload",
        )

    # ---- Import tab actions -----------------------------------------------

    def _read_clipboard_and_parse(self):
        clipboard = QApplication.clipboard()
        text = clipboard.text() if clipboard is not None else ""
        if not text.strip():
            self._show_info(InfoBar.warning, qtTrId("danbooru.bookmark_share.clipboard_empty"))
            return
        self.source_edit.setPlainText(text)
        self.parse_source()

    def _open_json_file(self):
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            qtTrId("danbooru.bookmark_share.import_dialog_title"),
            "",
            _BOOKMARK_FILE_FILTER,
        )
        if not path:
            return
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.parse_failed").format(error=str(exc)),
                duration=5000,
            )
            return
        self.source_edit.setPlainText(raw)
        self.parse_source()

    def _set_remote_busy(self, busy: bool):
        self._fetching = busy
        self.parse_btn.setEnabled(not busy)
        self.fetch_discord_btn.setEnabled(not busy)
        self.parse_btn.setText(
            qtTrId("danbooru.bookmark_share.fetching_remote")
            if busy
            else qtTrId("danbooru.bookmark_share.parse_preview")
        )

    def _fetch_from_discord_webhook(self, message_ref_override: str | None = None):
        from core.script.image.danbooru.bookmark_discord import (
            extract_discord_message_id,
            fetch_pack_from_discord_webhook_message,
            mask_webhook_url,
            validate_discord_webhook_url,
        )
        from core.script.image.danbooru.bookmark_share import BookmarkShareError

        raw_webhook = self.discord_webhook_combo.text().strip()
        if not raw_webhook:
            self._show_info(InfoBar.warning, qtTrId("danbooru.bookmark_share.webhook_empty"))
            return
        raw_ref = (
            message_ref_override
            if message_ref_override is not None
            else self.discord_msg_edit.text()
        ).strip()
        if not raw_ref:
            self._show_info(InfoBar.warning, qtTrId("danbooru.bookmark_share.discord_msg_empty"))
            return
        try:
            clean_webhook = validate_discord_webhook_url(raw_webhook)
        except BookmarkShareError as exc:
            safe_err = str(exc).replace(raw_webhook, mask_webhook_url(raw_webhook))
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.fetch_failed").format(error=safe_err),
                duration=5000,
            )
            return
        if not extract_discord_message_id(raw_ref):
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.discord_msg_empty"),
                duration=4000,
            )
            return

        self._set_remote_busy(True)
        proxy = _resolve_proxy()

        async def _fetch():
            return await fetch_pack_from_discord_webhook_message(
                clean_webhook, raw_ref, proxy=proxy
            )

        def _on_success(pack: "DanbooruBookmarkPack"):
            self._set_remote_busy(False)
            add_history = getattr(danbooru_cfg, "add_discord_webhook_history", None)
            if callable(add_history):
                add_history(clean_webhook)
            self._reload_webhook_histories(clean_webhook)
            self.load_pack(pack)

        def _on_error(error):
            self._set_remote_busy(False)
            masked = mask_webhook_url(clean_webhook)
            summary = (
                summarize_error_message(error)
                .replace(clean_webhook, masked)
                .replace(raw_webhook, masked)
            )
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.fetch_failed").format(error=summary),
                duration=5000,
            )

        self._task_mgr.execute_simple_task(
            _fetch,
            success_callback=_on_success,
            error_callback=_on_error,
            show_success_info=False,
            show_error_info=False,
            show_tooltip=False,
            task_id="danbooru-bookmark-discord-fetch",
        )

    def parse_source(self):
        """Parse pasted code/JSON directly or fetch a remote URL asynchronously."""
        from core.script.image.danbooru.bookmark_discord import (
            extract_discord_message_id,
            fetch_pack_from_url,
        )
        from core.script.image.danbooru.bookmark_share import (
            BookmarkShareError,
            looks_like_remote_url,
            parse_bookmark_input,
        )

        text = self.source_edit.toPlainText().strip()
        if not text:
            self._show_info(InfoBar.warning, qtTrId("danbooru.bookmark_share.empty_input"))
            return
        if extract_discord_message_id(text):
            self.discord_msg_edit.setText(text)
            self._fetch_from_discord_webhook(text)
            return
        if looks_like_remote_url(text):
            self._set_remote_busy(True)
            proxy = _resolve_proxy()

            async def _fetch():
                return await fetch_pack_from_url(text, proxy=proxy)

            def _on_success(pack: "DanbooruBookmarkPack"):
                self._set_remote_busy(False)
                self.load_pack(pack)

            def _on_error(error):
                self._set_remote_busy(False)
                self._show_info(
                    InfoBar.error,
                    qtTrId("danbooru.bookmark_share.fetch_failed").format(
                        error=summarize_error_message(error)
                    ),
                    duration=5000,
                )

            self._task_mgr.execute_simple_task(
                _fetch,
                success_callback=_on_success,
                error_callback=_on_error,
                show_success_info=False,
                show_error_info=False,
                show_tooltip=False,
                task_id="danbooru-bookmark-remote-fetch",
            )
            return

        try:
            pack = parse_bookmark_input(text)
        except (BookmarkShareError, ValueError) as exc:
            self._show_info(
                InfoBar.error,
                qtTrId("danbooru.bookmark_share.parse_failed").format(error=str(exc)),
                duration=5000,
            )
            return
        self.load_pack(pack)

    def _clear_preview_rows(self):
        self.import_default_checkbox = None
        self.import_group_checkboxes.clear()
        while self._preview_host_layout.count():
            item = self._preview_host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def load_pack(self, pack: "DanbooruBookmarkPack"):
        """Populate import preview controls from a parsed DanbooruBookmarkPack."""
        self._pack = pack
        self._clear_preview_rows()

        title = pack.title or qtTrId("danbooru.bookmark_share.pack_meta_untitled")
        meta_parts = [title]
        if pack.note:
            meta_parts.append(pack.note)
        if pack.exported_at:
            meta_parts.append(pack.exported_at)
        self.pack_meta_label.setText(" · ".join(meta_parts))

        if pack.default_tags:
            cb = CheckBox(qtTrId("danbooru.favorites.default_group"), self._preview_host)
            cb.setChecked(True)
            cb.stateChanged.connect(self._refresh_preview)
            self.import_default_checkbox = cb
            self._preview_host_layout.addWidget(cb)

        for group_name in pack.custom_groups:
            cb = CheckBox(group_name, self._preview_host)
            cb.setChecked(True)
            cb.stateChanged.connect(self._refresh_preview)
            self.import_group_checkboxes[group_name] = cb
            self._preview_host_layout.addWidget(cb)

        self._preview_host_layout.addStretch(1)

        trans_count = len(pack.translations)
        self.import_translations_cb.setText(
            qtTrId("danbooru.bookmark_share.import_translations").format(count=trans_count)
        )
        self.import_translations_cb.setEnabled(trans_count > 0)
        self.import_translations_cb.setChecked(trans_count > 0)

        pin_count = len(pack.pin_tabs)
        self.import_pin_tabs_cb.setText(
            qtTrId("danbooru.bookmark_share.import_pin_tabs").format(count=pin_count)
        )
        self.import_pin_tabs_cb.setEnabled(pin_count > 0)
        self.import_pin_tabs_cb.setChecked(pin_count > 0)

        self._refresh_preview()

    def _format_group_diff_label(self, diff: "GroupImportDiff") -> str:
        display_name = (
            qtTrId("danbooru.favorites.default_group") if diff.is_default else diff.source_name
        )
        if diff.status == "new":
            badge = qtTrId("danbooru.bookmark_share.diff_badge_new").format(
                added=len(diff.added_tags)
            )
        elif diff.status == "rename":
            badge = qtTrId("danbooru.bookmark_share.diff_badge_rename").format(
                target=diff.target_name,
                added=len(diff.added_tags),
            )
        else:
            badge = qtTrId("danbooru.bookmark_share.diff_badge_merge").format(
                added=len(diff.added_tags),
                skipped=len(diff.skipped_tags),
            )
        return f"{display_name} — {badge}"

    def _current_selection_args(self) -> dict[str, t.Any]:
        include_default = bool(
            self.import_default_checkbox and self.import_default_checkbox.isChecked()
        )
        selected_groups = [
            name
            for name, checkbox in self.import_group_checkboxes.items()
            if checkbox.isChecked()
        ]
        conflict_mode = str(self.conflict_combo.currentData() or "merge")
        translation_mode = str(self.translation_combo.currentData() or "fill_missing")
        return {
            "include_default": include_default,
            "selected_groups": selected_groups,
            "include_translations": self.import_translations_cb.isChecked(),
            "include_pin_tabs": self.import_pin_tabs_cb.isChecked(),
            "conflict_mode": conflict_mode,
            "translation_mode": translation_mode,
        }

    def _refresh_preview(self, *_args):
        if self._pack is None:
            self.diff_banner.hide()
            self.apply_btn.setEnabled(False)
            return

        from core.script.image.danbooru.bookmark_share import preview_import

        opts = self._current_selection_args()
        full_preview = preview_import(
            self._favorites_payload,
            self._translations,
            self._pin_tabs,
            self._group_sections,
            self._pack,
            include_default=True,
            selected_groups=None,
            include_translations=opts["include_translations"],
            include_pin_tabs=opts["include_pin_tabs"],
            conflict_mode=opts["conflict_mode"],
            translation_mode=opts["translation_mode"],
        )
        for diff in full_preview.group_diffs:
            if diff.is_default and self.import_default_checkbox is not None:
                self.import_default_checkbox.setText(self._format_group_diff_label(diff))
            elif not diff.is_default and diff.source_name in self.import_group_checkboxes:
                self.import_group_checkboxes[diff.source_name].setText(
                    self._format_group_diff_label(diff)
                )

        active_preview = preview_import(
            self._favorites_payload,
            self._translations,
            self._pin_tabs,
            self._group_sections,
            self._pack,
            **opts,
        )
        self._current_preview = active_preview
        trans_changes = len(active_preview.added_translations) + len(
            active_preview.overwritten_translations
        )
        self.diff_summary_label.setText(
            qtTrId("danbooru.bookmark_share.diff_summary").format(
                new_groups=active_preview.new_groups_count,
                added_tags=active_preview.added_tags_count,
                skipped_tags=active_preview.skipped_tags_count,
                translations=trans_changes,
                pin_tabs=len(active_preview.added_pin_tabs),
            )
        )
        self.diff_banner.show()

        has_selected_group = opts["include_default"] or bool(opts["selected_groups"])
        has_selected_pins = opts["include_pin_tabs"] and bool(self._pack.pin_tabs)
        self.apply_btn.setEnabled(has_selected_group or has_selected_pins)

    def _apply_import(self):
        if self._pack is None:
            return
        from core.script.image.danbooru.bookmark_share import apply_import

        self._import_result = apply_import(
            self._favorites_payload,
            self._translations,
            self._pin_tabs,
            self._group_sections,
            self._pack,
            **self._current_selection_args(),
        )
        self.accept()
