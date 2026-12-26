from dataclasses import dataclass
import typing as t

from PySide6 import QtCore
from PySide6.QtCore import Qt, qtTrId, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QCompleter, QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action, ComboBox, EditableComboBox, FluentIcon as FIF, PrimaryToolButton, ToolButton, 
    RoundMenu, ScrollArea, SearchLineEdit, TeachingTipTailPosition, TransparentToggleToolButton, TransparentToolButton
)
from qfluentwidgets.components.widgets.line_edit import CompleterMenu

from ui.qfluent import MonkeyPatch as FluentMonkeyPatch
from ui.qfluent.components import CustomTeachingTip
from ui.qfluent.components.icons import AcggrIcon
from core.config.qc import danbooru_cfg
from core.script.image.danbooru.constants import DANBOORU_SORT_OPTIONS
from core.script.image.danbooru.models import DanbooruAutocompleteCandidate, DanbooruPost, DanbooruSearchQuery

from .card import DanbooruCardWidget
from .core import DanbooruTabSelectionController, DanbooruTabState, delete_flow_item as _delete_flow_item, post_hidden_from_grid
from .page_separator import DanbooruPageFlowLayout, DanbooruPageSeparator
from .tag import (
    DanbooruCompleterItemDelegate,
    DanbooruCompleterMenu,
    DanbooruRelatedTagsStrip,
    DanbooruTagCatalog,
    DanbooruTagSearchLineEdit,
    ROLE_CATEGORY,
    ROLE_COUNT_TEXT,
    ROLE_ORIGIN,
    TagSuggestion,
    apply_completion_token,
    build_favorite_groups_state,
)
from .style import DanbooruCardMetrics, DanbooruUiPalette, DEFAULT_CARD_METRICS, build_tab_stylesheet


@dataclass(slots=True)
class _DanbooruPageChunk:
    page: int
    posts_count: int
    cards: list[DanbooruCardWidget]
    separator: t.Optional[DanbooruPageSeparator] = None


class _DanbooruCompleterReturnFilter(QtCore.QObject):
    """Select a highlighted completion before QFluentWidgets forwards Return."""

    def __init__(self, menu: CompleterMenu):
        super().__init__(menu)
        self._menu = menu

    def eventFilter(self, watched, event):
        is_return_key = (
            event.type() == QtCore.QEvent.KeyPress
            and event.key() in (Qt.Key_Enter, Qt.Key_Return)
        )
        if not is_return_key:
            return super().eventFilter(watched, event)

        return self._select_current_completion()

    def _select_current_completion(self) -> bool:
        current_row = self._menu.view.currentRow()
        current_item = self._menu.view.currentItem()
        if current_row < 0 or current_item is None:
            return False

        self._menu._onCompletionItemSelected(current_item.text(), current_row)
        self._menu.close()
        self._menu.lineEdit.search()
        return True


class DanbooruTabWidget(QFrame):
    selection_count_changed = Signal(int)
    request_search = Signal(str)
    request_conversion = Signal()
    request_single_download = Signal(object)
    request_tag_jump = Signal(str)
    request_next_page = Signal()
    detail_opened = Signal(object)
    request_close = Signal()
    request_extra_search = Signal(str)

    SORT_OPTIONS = list(DANBOORU_SORT_OPTIONS)

    def __init__(self, state: DanbooruTabState, parent=None):
        super().__init__(parent)
        self.interface = parent
        self.state = state
        self.card_metrics = DEFAULT_CARD_METRICS
        self.card_widgets: dict[int, DanbooruCardWidget] = {}
        self._page_chunks: list[_DanbooruPageChunk] = []
        self._extra_tip = None
        # Completer shows display labels; selection must insert origin search keys.
        self._completer_origin_by_label: dict[str, str] = {}
        self._completer_model: t.Optional[QStandardItemModel] = None
        self._completer: t.Optional[QCompleter] = None
        self._completer_return_filter: t.Optional[_DanbooruCompleterReturnFilter] = None
        self.tag_catalog: DanbooruTagCatalog = getattr(self.interface, "tag_catalog", None) or DanbooruTagCatalog()
        self._related_tags_timer = QtCore.QTimer(self)
        self._related_tags_timer.setSingleShot(True)
        self._related_tags_timer.setInterval(80)
        self._related_tags_timer.timeout.connect(self.refresh_related_tags)
        self._favorites_dirty = False
        self._downloads_dirty: set[str] = set()
        self.zoom_mgr = self._InnerZoomMgr(self)
        self._setup_ui()
        self.selection_controller = DanbooruTabSelectionController(self)
        self.selection_controller.selection_count_changed.connect(self.selection_count_changed.emit)
        self.apply_theme()

    class _InnerZoomMgr:
        def __init__(self, tab: "DanbooruTabWidget"):
            self.tab = tab
            self.hidden_target_metrics: t.Optional[DanbooruCardMetrics] = None
            self.hidden_dirty = False
            self.preview_refresh_ids: list[int] = []
            self.preview_refresh_index = 0
            self.preview_refresh_batch_size = 18
            self.preview_refresh_timer = QtCore.QTimer(tab)
            self.preview_refresh_timer.setSingleShot(True)
            self.preview_refresh_timer.timeout.connect(self._drain_preview_refresh_queue)

        def apply_immediate(self, *, metrics: DanbooruCardMetrics, refresh_preview: bool):
            self.cancel_pending()
            self.tab.card_metrics = metrics
            for card in self.tab.card_widgets.values():
                card.apply_metrics(metrics, refresh_preview=refresh_preview)
            self.tab._refresh_grid_layout()

        def apply_active(self, *, metrics: DanbooruCardMetrics, preview_delay_ms: int = 36):
            self.hidden_target_metrics = None
            self.hidden_dirty = False
            self.apply_immediate(metrics=metrics, refresh_preview=False)
            self.request_preview_refresh(refresh_visible_first=True, delay_ms=preview_delay_ms)

        def mark_hidden_target(self, *, metrics: DanbooruCardMetrics):
            self.cancel_pending()
            self.tab.card_metrics = metrics
            self.hidden_target_metrics = metrics
            self.hidden_dirty = True

        def suspend_hidden(self):
            self.cancel_pending()

        def sync_to(self, *, metrics: DanbooruCardMetrics):
            target_metrics = self.hidden_target_metrics if self.hidden_target_metrics is not None else metrics
            if self.tab.card_metrics != target_metrics or self.hidden_dirty:
                self.apply_immediate(metrics=target_metrics, refresh_preview=True)
                self.hidden_target_metrics = None
                self.hidden_dirty = False
                return
            self.hidden_target_metrics = None
            self.hidden_dirty = False
            self.request_preview_refresh(refresh_visible_first=True, delay_ms=0)

        def request_preview_refresh(self, *, refresh_visible_first: bool, delay_ms: int = 0):
            self.preview_refresh_ids = self._build_preview_refresh_order(refresh_visible_first=refresh_visible_first)
            self.preview_refresh_index = 0
            self.preview_refresh_batch_size = 12 if refresh_visible_first else 18
            self.preview_refresh_timer.stop()
            if not self.preview_refresh_ids:
                return
            self.preview_refresh_timer.start(max(0, int(delay_ms)))

        def cancel_pending(self):
            self.preview_refresh_timer.stop()
            self.preview_refresh_ids = []
            self.preview_refresh_index = 0

        def _build_preview_refresh_order(self, *, refresh_visible_first: bool) -> list[int]:
            ordered_ids = list(self.tab.card_widgets.keys())
            if not refresh_visible_first or not ordered_ids:
                return ordered_ids
            visible_ids = self._visible_card_post_ids()
            if not visible_ids:
                return ordered_ids
            return [post_id for post_id in ordered_ids if post_id in visible_ids] + [
                post_id for post_id in ordered_ids if post_id not in visible_ids
            ]

        def _visible_card_post_ids(self) -> set[int]:
            viewport = self.tab.scroll_area.viewport()
            viewport_rect = viewport.rect()
            visible_ids: set[int] = set()
            for post_id, card in self.tab.card_widgets.items():
                if card.isHidden():
                    continue
                card_rect = QtCore.QRect(card.mapTo(viewport, QtCore.QPoint(0, 0)), card.size())
                if viewport_rect.intersects(card_rect):
                    visible_ids.add(post_id)
            return visible_ids

        def _drain_preview_refresh_queue(self):
            if self.preview_refresh_index >= len(self.preview_refresh_ids):
                return
            end = min(len(self.preview_refresh_ids), self.preview_refresh_index + self.preview_refresh_batch_size)
            for post_id in self.preview_refresh_ids[self.preview_refresh_index:end]:
                card = self.tab.card_widgets.get(post_id)
                if card is not None:
                    card.refresh_preview_icon()
            self.preview_refresh_index = end
            if self.preview_refresh_index < len(self.preview_refresh_ids):
                self.preview_refresh_timer.start(16)

    def _create_group_frame(self, object_name: str) -> tuple[QFrame, QHBoxLayout]:
        frame = QFrame(self)
        frame.setObjectName(object_name)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        return frame, layout

    def _setup_ui(self):
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(10)

        search_row = QHBoxLayout()
        search_row.setSpacing(12)

        query_frame, query_group = self._create_group_frame("DanbooruSearchQueryGroup")
        self.query_frame = query_frame
        self.query_group = query_group
        self.extraSearchBtn = TransparentToolButton(FIF.ADD, self)
        self.extraSearchBtn.setVisible(False)
        self.extraSearchBtn.clicked.connect(self._on_extra_search_clicked)
        self.search_edit = DanbooruTagSearchLineEdit(self)
        self.search_edit.set_suggestions_provider(self._search_completer_suggestions)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText(qtTrId("danbooru.search.placeholder"))
        self.search_edit.setMinimumHeight(38)
        self.search_edit.returnPressed.connect(self._submit_search_from_keyboard)
        self.search_edit.searchSignal.connect(lambda text: self.request_search.emit(text))
        self.search_edit.searchButton.clicked.connect(self._submit_empty_search_if_needed)
        self.search_edit.textChanged.connect(self._sync_extra_search_btn_visibility)
        self.search_edit.textChanged.connect(self.sync_favorite_button_state)
        self.search_edit.textChanged.connect(self._schedule_related_tags_refresh)
        self.set_search_menu()
        self.favorite_btn = TransparentToggleToolButton(FIF.HEART, self)
        self.favorite_btn.setFixedSize(38, 38)
        self.favorite_btn.setDisabled(True)
        self.convert_btn = ToolButton(AcggrIcon.SCRIPT_TRANSLATE, self)
        self.convert_btn.setIconSize(QtCore.QSize(24,24))
        self.convert_btn.setMinimumHeight(38)
        self.convert_btn.clicked.connect(self.request_conversion.emit)
        self.sort_box = ComboBox(self)
        self.sort_box.setMinimumHeight(38)
        for label_id, _value in self.SORT_OPTIONS:
            self.sort_box.addItem(qtTrId(label_id))
        self.sort_box.currentIndexChanged.connect(self._on_sort_changed)
        query_group.addWidget(self.extraSearchBtn)
        query_group.addWidget(self.search_edit)
        query_group.addWidget(self.favorite_btn)
        query_group.addWidget(self.convert_btn)
        query_group.addWidget(self.sort_box)
        query_frame.setMinimumHeight(58)
        query_frame.setMinimumWidth(420)
        search_row.addWidget(query_frame, 1)

        self.main_layout.addLayout(search_row)

        self.related_tags_strip = DanbooruRelatedTagsStrip(self)
        self.related_tags_strip.tag_selected.connect(self._on_related_tag_clicked)
        self.main_layout.addWidget(self.related_tags_strip)

        self.scroll_area = ScrollArea(self)
        self.scroll_area.setObjectName("DanbooruGridScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setToolTip(qtTrId("common.select.box_hint"))
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("DanbooruGridContent")
        self.flow_layout = DanbooruPageFlowLayout(self.scroll_content, isTight=True)
        self.flow_layout.setContentsMargins(2, 2, 2, 2)
        self.flow_layout.setSpacing(4)
        self.scroll_area.setWidget(self.scroll_content)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        self.main_layout.addWidget(self.scroll_area, 1)
        self.refresh_from_state()

    def _sync_extra_search_btn_visibility(self):
        self.extraSearchBtn.setVisible(bool(self.search_edit.text().strip()))

    def sync_favorite_button_state(self):
        term = DanbooruSearchQuery.normalize(self.search_edit.text())
        self.favorite_btn.blockSignals(True)
        self.favorite_btn.setEnabled(bool(term))
        self.favorite_btn.setChecked(bool(term) and self._favorite_groups_state().contains(term))
        self.favorite_btn.blockSignals(False)

    def _favorite_groups_state(self):
        interface_state = getattr(self.interface, "_favorite_groups_state", None)
        if callable(interface_state):
            return interface_state()
        return build_favorite_groups_state(
            danbooru_cfg.searchFavorites.value,
            canonicalize_term=danbooru_cfg.canonicalize_term,
        )

    @property
    def favorites_dirty(self) -> bool:
        return self._favorites_dirty

    def mark_favorites_dirty(self):
        self._favorites_dirty = True

    def clear_favorites_dirty(self):
        self._favorites_dirty = False

    def mark_download_dirty(self, md5_value: str):
        value = str(md5_value or "").strip()
        if value:
            self._downloads_dirty.add(value)

    def flush_download_dirty(self):
        if not self._downloads_dirty:
            return
        pending = list(self._downloads_dirty)
        self._downloads_dirty.clear()
        for md5_value in pending:
            self.apply_downloaded_state(md5_value)

    def _set_search_edit_value(self, value: str):
        self.search_edit.setText(value)
        self.search_edit.setFocus()
        self.search_edit.setCursorPosition(len(value))
        self.sync_favorite_button_state()

    def _submit_search_from_keyboard(self):
        if self.search_edit.text().strip():
            self.search_edit.search()
            return
        self.request_search.emit("")

    def _submit_empty_search_if_needed(self):
        if not self.search_edit.text().strip():
            self.request_search.emit("")

    def set_search_menu(self):
        def _create_search_value_action(text: str, icon, values_getter) -> Action:
            def open_():
                values = [current for value in values_getter() or [] if (current := str(value).strip())]
                self.update_completer(values)
                self._show_search_edit_completer("")
            return Action(icon, text=text, triggered=open_)
        def _create_fav_sub_menu():
            def _show_group_completer(terms: list[str]):
                # Labels may be translated; selecting still inserts origin tags into the search box.
                self.update_completer(terms)
                self._show_search_edit_completer("")
            submenu = RoundMenu(qtTrId("danbooru.tab.favorite_groups"), self)
            submenu.setIcon(FIF.HEART)
            groups = self._favorite_groups_state().visible_groups()
            if not groups:
                empty_action = Action(text=qtTrId("danbooru.tab.no_favorites"))
                empty_action.setEnabled(False)
                submenu.addAction(empty_action)
                return submenu

            submenu.addActions([
                Action(
                    text=group.display,
                    triggered=lambda _=False, current=list(group.tags): _show_group_completer(current),
                )
                for group in groups
            ])
            return submenu
        FluentMonkeyPatch.rbutton_menu_lineEdit(
            self.search_edit,
            extra_actions=[_create_search_value_action(qtTrId("danbooru.tab.open_history"), FIF.HISTORY, danbooru_cfg.get_history)],
            sub_menu=[_create_fav_sub_menu()]
        )

    def show_conversion_candidates(
        self, candidates: list[DanbooruAutocompleteCandidate],
        on_selected: t.Callable[[DanbooruAutocompleteCandidate], None],
    ):
        self.tag_catalog.ingest_candidates(candidates)
        menu = RoundMenu(parent=self.search_edit)
        if not candidates:
            empty_action = Action(text=qtTrId("danbooru.tab.completion_empty"))
            empty_action.setEnabled(False)
            menu.addAction(empty_action)
        else:
            menu.view.setItemDelegate(
                DanbooruCompleterItemDelegate(menu.view, category_resolver=self.tag_catalog.category_of)
            )
            menu.setItemHeight(34)
            for candidate in candidates:
                label = candidate.antecedent or candidate.proper_name or candidate.value
                if label.casefold() != candidate.value.casefold():
                    label = f"{label} -> {candidate.value}"
                action = Action(
                    text=label,
                    triggered=lambda _=False, current=candidate: on_selected(current),
                )
                menu.addAction(action)
                list_item = menu.view.item(menu.view.count() - 1)
                if list_item is not None:
                    list_item.setData(ROLE_ORIGIN, candidate.value)
                    if candidate.category is not None:
                        list_item.setData(ROLE_CATEGORY, int(candidate.category))
                    if candidate.post_count_text:
                        list_item.setData(ROLE_COUNT_TEXT, candidate.post_count_text)
        menu.exec(self.search_edit.mapToGlobal(self.search_edit.rect().bottomLeft()))

    @property
    def page_separators(self) -> list[DanbooruPageSeparator]:
        return [chunk.separator for chunk in self._page_chunks if chunk.separator is not None]

    def apply_theme(self):
        palette = DanbooruUiPalette.current()
        self.setStyleSheet(build_tab_stylesheet(palette))
        self.selection_controller.apply_theme(
            selection_border=palette.selection_border,
            selection_background=palette.preview_hover,
        )
        self.related_tags_strip.apply_theme()
        for card in self.card_widgets.values():
            card.apply_theme()
        for separator in self.page_separators:
            separator.apply_theme()

    def refresh_from_state(self):
        self.search_edit.setText(self.state.query)
        for idx, (_, value) in enumerate(self.SORT_OPTIONS):
            if value == self.state.sort_mode:
                self.sort_box.blockSignals(True)
                self.sort_box.setCurrentIndex(idx)
                self.sort_box.blockSignals(False)
                break
        self.sync_favorite_button_state()
        self.refresh_related_tags()

    def _on_sort_changed(self):
        _, value = self.SORT_OPTIONS[self.sort_box.currentIndex()]
        self.state.sort_mode = value
        self.request_search.emit(self.search_edit.text())

    def apply_first_extra_search(self) -> bool:
        for extra_search_value in danbooru_cfg.get_search_extra():
            if self._apply_extra_search_value(extra_search_value):
                return True
        return False

    def apply_score_sort_search(self) -> bool:
        score_sort_index = next((index for index, (_, value) in enumerate(self.SORT_OPTIONS) if value == "score"), None)
        if score_sort_index is None:
            return False
        if self.sort_box.currentIndex() == score_sort_index:
            self._on_sort_changed()
            return True
        self.sort_box.setCurrentIndex(score_sort_index)
        return True

    def _apply_extra_search_value(self, value: str) -> bool:
        extra_search_value = str(value or "").strip()
        if not extra_search_value:
            return False
        danbooru_cfg.add_search_extra(extra_search_value)
        self.request_extra_search.emit(extra_search_value)
        return True

    def _on_extra_search_clicked(self):
        if self._extra_tip is not None:
            self._extra_tip.close()
        extraCombo = EditableComboBox(self)
        extraCombo.setMinimumWidth(120)
        extraCombo.setPlaceholderText(qtTrId("danbooru.search.extra_placeholder"))
        extraCombo.addItems(danbooru_cfg.get_search_extra())
        helpBtn = TransparentToolButton(FIF.HELP, self)
        helpBtn.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl("https://share.101114105.xyz/s/UdKLp3ImpP7WkHksjXh6GQ/")))
        svBtn = PrimaryToolButton(FIF.ACCEPT_MEDIUM, self)
        tip = CustomTeachingTip.create(
            [extraCombo, svBtn, helpBtn],
            target=self.extraSearchBtn, parent=self,
            tailPosition=TeachingTipTailPosition.BOTTOM_LEFT,
        )
        self._extra_tip = tip
        tip.destroyed.connect(lambda *_args: setattr(self, '_extra_tip', None))
        def _apply():
            self._apply_extra_search_value(extraCombo.currentText())
            tip.close()
        svBtn.clicked.connect(_apply)

    def _on_scroll_changed(self, value: int):
        self._trigger_visible_separator_animations()
        bar = self.scroll_area.verticalScrollBar()
        if bar.maximum() - value < 200 and not self.state.loading and self.state.has_more_results:
            self.request_next_page.emit()

    @staticmethod
    def _normalize_completer_label(text: str) -> str:
        return " ".join(str(text or "").split())

    @classmethod
    def _completer_label_for_origin(cls, origin: str) -> str:
        canonical = danbooru_cfg.canonicalize_term(origin)
        if not canonical:
            return ""
        display = danbooru_cfg.display_tag(canonical)
        if display and display != canonical:
            # Localized name first; origin kept so MatchContains still finds latin tags.
            return cls._normalize_completer_label(f"{display} · {canonical}")
        return canonical

    def resolve_completer_origin(self, label_or_origin: str) -> str:
        text = self._normalize_completer_label(label_or_origin)
        if not text:
            return ""
        mapped = self._completer_origin_by_label.get(text)
        if mapped:
            return mapped
        # CompleterMenu / whitespace variants may differ slightly; match by suffix origin.
        for label, origin in self._completer_origin_by_label.items():
            if text == label or text.endswith(f"· {origin}") or text.endswith(origin):
                if origin in text or text == label:
                    return origin
        # Bare origin typed/selected.
        canonical = danbooru_cfg.canonicalize_term(text)
        if canonical in set(self._completer_origin_by_label.values()):
            return canonical
        if " · " in text:
            tail = danbooru_cfg.canonicalize_term(text.rsplit(" · ", 1)[-1])
            if tail:
                return tail
        return canonical

    def _schedule_related_tags_refresh(self, *_args):
        self._related_tags_timer.start()

    def refresh_related_tags(self):
        query = DanbooruSearchQuery.normalize(self.search_edit.text() or self.state.query)
        if not query:
            self.related_tags_strip.set_related_tags([], anchor_key="")
            return
        related = self.tag_catalog.related_tags_for(
            query,
            posts=self.state.result_list,
            limit=10,
        )
        self.related_tags_strip.set_related_tags(related, anchor_key=query)

    def _on_related_tag_clicked(self, tag: str):
        canonical_tag = danbooru_cfg.canonicalize_term(tag)
        if not canonical_tag:
            return
        current = DanbooruSearchQuery.normalize(self.search_edit.text())
        tokens = current.split() if current else []
        if canonical_tag not in tokens:
            tokens.append(canonical_tag)
        combined = " ".join(tokens)
        self._set_search_edit_value(combined)
        self.request_search.emit(combined)

    def _search_completer_suggestions(self, raw_text: str) -> list[TagSuggestion]:
        suggestions = self.tag_catalog.search(raw_text, limit=15)
        for suggestion in suggestions:
            self._completer_origin_by_label[suggestion.display_label] = suggestion.tag
        return suggestions

    def _on_completer_origin_activated(self, origin: str):
        if not origin:
            return
        self.sync_favorite_button_state()
        self.refresh_related_tags()

    def _on_completer_label_activated(self, label: str):
        origin = self.resolve_completer_origin(label)
        if not origin:
            return
        applied = apply_completion_token(self.search_edit.text(), origin)
        if self.search_edit.text() != applied:
            self.search_edit.setText(applied)
        self.search_edit.setCursorPosition(len(applied))
        self.sync_favorite_button_state()
        self.refresh_related_tags()

    def update_completer(self, terms: list[str], *, sync_catalog: bool = True):
        """Build completer from origin tags; popup shows display names, selection writes origin.

        Reuses the same QCompleter + QStandardItemModel after first build (zoom-pattern leaf shaping).
        """
        ordered_origins: list[str] = []
        seen: set[str] = set()
        for raw in terms:
            origin = danbooru_cfg.canonicalize_term(str(raw or ""))
            if not origin or origin in seen:
                continue
            seen.add(origin)
            ordered_origins.append(origin)

        if sync_catalog:
            self.tag_catalog.sync_user_data(
                terms=ordered_origins,
                translate_map=danbooru_cfg.get_translate_map(),
            )

        label_to_origin: dict[str, str] = {}
        rows: list[QStandardItem] = []
        for origin in ordered_origins:
            label = self._completer_label_for_origin(origin)
            if not label:
                continue
            # Disambiguate rare identical display labels.
            if label in label_to_origin and label_to_origin[label] != origin:
                label = self._normalize_completer_label(f"{label} · {origin}")
            item = QStandardItem(label)
            item.setData(origin, Qt.UserRole)
            item.setData(origin, ROLE_ORIGIN)
            item.setData(self.tag_catalog.category_of(origin), ROLE_CATEGORY)
            entry = self.tag_catalog.entry_of(origin)
            if entry is not None and entry.post_count > 0:
                item.setData(TagSuggestion(origin, entry.category, entry.post_count, label).count_text, ROLE_COUNT_TEXT)
            rows.append(item)
            label_to_origin[label] = origin

        self._completer_origin_by_label = label_to_origin

        if self._completer_model is None or self._completer is None:
            model = QStandardItemModel(self.search_edit)
            for item in rows:
                model.appendRow(item)
            completer = QCompleter(model, self.search_edit)
            completer.setFilterMode(Qt.MatchContains)
            completer.setCompletionMode(QCompleter.PopupCompletion)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            completer.setCompletionRole(Qt.DisplayRole)
            completer.setCompletionColumn(0)
            # Fallback path when Qt native activated is used instead of CompleterMenu.
            completer.activated[str].connect(self._on_completer_label_activated)
            self.search_edit.setCompleter(completer)
            self._completer_model = model
            self._completer = completer
        else:
            model = self._completer_model
            model.beginResetModel()
            model.clear()
            for item in rows:
                model.appendRow(item)
            model.endResetModel()
            completer = self._completer

        menu = getattr(self.search_edit, "_completerMenu", None)
        if not isinstance(menu, DanbooruCompleterMenu):
            menu = DanbooruCompleterMenu(self.search_edit, category_resolver=self.tag_catalog.category_of)
            self.search_edit.setCompleterMenu(menu)
        self._configure_completer_menu(menu)
        return completer

    def _configure_completer_menu(self, menu: CompleterMenu):
        if not isinstance(menu, DanbooruCompleterMenu) and self._completer_return_filter is None:
            self._completer_return_filter = _DanbooruCompleterReturnFilter(menu)
            menu.installEventFilter(self._completer_return_filter)
        if getattr(menu, "_cgs_origin_activated_bound", None) is self:
            return
        if isinstance(menu, DanbooruCompleterMenu):
            menu.suggestionActivated.connect(self._on_completer_origin_activated)
        else:
            # CompleterMenu inserts labels; rewrite them to origin search keys.
            menu.activated.connect(self._on_completer_label_activated)
        menu._cgs_origin_activated_bound = self  # type: ignore[attr-defined]

    def completer_labels(self) -> list[str]:
        return list(self._completer_origin_by_label.keys())

    def completer_origin_map(self) -> dict[str, str]:
        return dict(self._completer_origin_by_label)

    def _show_search_edit_completer(self, prefix: str):
        completer = self.search_edit.completer()
        if completer is None:
            return
        menu = getattr(self.search_edit, "_completerMenu", None)
        if not isinstance(menu, DanbooruCompleterMenu):
            menu = DanbooruCompleterMenu(self.search_edit, category_resolver=self.tag_catalog.category_of)
            self.search_edit.setCompleterMenu(menu)
        self._configure_completer_menu(menu)
        if prefix:
            suggestions = self._search_completer_suggestions(prefix)
            changed = menu.set_suggestions(suggestions)
        else:
            completer.setCompletionPrefix("")
            changed = menu.setCompletion(completer.completionModel(), completer.completionColumn())
        menu.setMaxVisibleItems(max(completer.maxVisibleItems(), 10))
        if changed or (menu.items and not menu.isVisible()):
            self.search_edit.setFocus()
            menu.popup()

    def set_loading(self, loading: bool):
        self.state.loading = loading
        self.search_edit.searchButton.setDisabled(loading)
        self.convert_btn.setDisabled(loading)
        self.sort_box.setDisabled(loading)
        self.extraSearchBtn.setDisabled(loading)

    def _remove_page_separator(self, separator: t.Optional[DanbooruPageSeparator]):
        if separator is None:
            return
        separator.cleanup()
        self.flow_layout.removeWidget(separator)
        separator.hide()
        separator.deleteLater()

    def _sync_separator_visibility(self):
        last_visible_page: t.Optional[int] = None
        for chunk in self._page_chunks:
            has_visible_cards = any(not card.isHidden() for card in chunk.cards)
            separator = chunk.separator
            if separator is not None:
                if has_visible_cards and last_visible_page is not None:
                    separator.set_pages(last_visible_page, chunk.page)
                    separator.setVisible(True)
                else:
                    separator.setVisible(False)
            if has_visible_cards:
                last_visible_page = chunk.page

    def _trigger_visible_separator_animations(self):
        if not self.isVisible():
            return
        viewport = self.scroll_area.viewport()
        viewport_rect = viewport.rect()
        if viewport_rect.width() <= 0 or viewport_rect.height() <= 0:
            return
        trigger_rect = viewport_rect.adjusted(0, -16, 0, 28)
        for separator in self.page_separators:
            if separator.has_played_entrance or separator.isHidden():
                continue
            sep_rect = QtCore.QRect(separator.mapTo(viewport, QtCore.QPoint(0, 0)), separator.size())
            if sep_rect.width() > 0 and sep_rect.height() > 0 and trigger_rect.intersects(sep_rect):
                separator.play_entrance()

    def clear_images_before_current_page(self):
        if not self.state.has_pages_before_current():
            return
        current_page = self.state.page_cursor
        dropped_chunks: list[_DanbooruPageChunk] = []
        kept_chunks: list[_DanbooruPageChunk] = []
        for chunk in self._page_chunks:
            if chunk.page < current_page:
                dropped_chunks.append(chunk)
            else:
                kept_chunks.append(chunk)
        if not dropped_chunks:
            return
        removed_posts = sum(chunk.posts_count for chunk in dropped_chunks)
        if removed_posts > len(self.state.result_list):
            raise RuntimeError(
                f"Danbooru grid trim out of range: page={current_page}, start={self.state.buffer_start_page}, "
                f"trim={removed_posts}, results={len(self.state.result_list)}"
            )
        scroll_bar = self.scroll_area.verticalScrollBar()
        scroll_bar.setValue(scroll_bar.minimum())
        self.selection_controller.clear()
        del self.state.result_list[:removed_posts]
        for chunk in dropped_chunks:
            self._remove_page_separator(chunk.separator)
            for card in chunk.cards:
                self.card_widgets.pop(card.post.post_id, None)
                self.flow_layout.removeWidget(card)
                card.hide()
                card.deleteLater()
        if kept_chunks and kept_chunks[0].separator is not None:
            self._remove_page_separator(kept_chunks[0].separator)
            kept_chunks[0].separator = None
        self._page_chunks = kept_chunks
        self.state.retain_current_page_as_buffer_start()
        self._sync_separator_visibility()
        self._refresh_grid_layout()
        scroll_bar.setValue(scroll_bar.minimum())
        if self.interface is not None and hasattr(self.interface, "schedule_deferred_gc"):
            self.interface.schedule_deferred_gc()

    def show_grid_context_menu(self, global_pos: QtCore.QPoint):
        menu = RoundMenu(parent=self.scroll_area)
        clear_previous_pages_action = Action(
            FIF.BROOM,
            text=qtTrId("danbooru.tab.clear_before_page"),
            triggered=self.clear_images_before_current_page,
        )
        clear_previous_pages_action.setEnabled(self.state.has_pages_before_current())
        selection_count = self.selection_controller.selection_count()
        clear_action = Action(FIF.CANCEL,text=qtTrId("danbooru.tab.clear_selection"),triggered=self.selection_controller.clear)
        clear_action.setEnabled(selection_count > 0)
        menu.addAction(clear_previous_pages_action)
        menu.addAction(clear_action)
        menu.exec(global_pos)

    def clear_results(self, *, query: t.Optional[str] = None, keep_count: bool = False):
        self.zoom_mgr.cancel_pending()
        self.selection_controller.clear()
        self.state.reset_results(query=query, keep_count=keep_count)
        if query is not None:
            self.search_edit.setText(self.state.query)
        for separator in self.page_separators:
            separator.cleanup()
        self._page_chunks.clear()
        while self.flow_layout.count():
            _delete_flow_item(self.flow_layout.takeAt(0))
        self.card_widgets.clear()
        self._refresh_grid_layout()

    def append_results(
        self,
        posts: list[DanbooruPost],
        downloaded_md5s: set[str],
        *,
        page: t.Optional[int] = None,
    ) -> list[DanbooruCardWidget]:
        if not posts:
            return []
        resolved_page = int(page) if page is not None else int(self.state.page_cursor)
        separator: t.Optional[DanbooruPageSeparator] = None
        if self._page_chunks:
            upper_page = self._page_chunks[-1].page
            lower_page = resolved_page if resolved_page > upper_page else upper_page + 1
            separator = DanbooruPageSeparator(upper_page, lower_page, parent=self.scroll_content)
            self.selection_controller.bind_separator(separator)
            self.flow_layout.addWidget(separator)
        appended_cards: list[DanbooruCardWidget] = []
        chunk_cards: list[DanbooruCardWidget] = []
        for post in posts:
            hidden = post_hidden_from_grid(post)
            card = DanbooruCardWidget(
                post,
                already_downloaded=post.md5 in downloaded_md5s,
                parent=self.scroll_content,
                metrics=self.card_metrics,
            )
            # Hidden cards stay in the layout (chunk.cards matches result_list)
            # while FlowLayout(isTight=True) collapses them out of grid space.
            card.setVisible(not hidden)
            card.open_detail_requested.connect(self.detail_opened.emit)
            self.selection_controller.bind_card(card)
            self.flow_layout.addWidget(card)
            self.card_widgets[post.post_id] = card
            chunk_cards.append(card)
            if not hidden:
                appended_cards.append(card)
        self._page_chunks.append(
            _DanbooruPageChunk(
                page=resolved_page,
                posts_count=len(posts),
                cards=chunk_cards,
                separator=separator,
            )
        )
        self.state.result_list.extend(posts)
        self.tag_catalog.ingest_posts(posts)
        self.refresh_related_tags()
        self.selection_controller.sync_selection_count()
        self._sync_separator_visibility()
        self._refresh_grid_layout()
        return appended_cards

    def apply_unpreviewable_filter(self):
        """Re-apply the hide-unpreviewable preference to already rendered cards."""
        for card in self.card_widgets.values():
            hidden = post_hidden_from_grid(card.post)
            if hidden and card.post.post_id in self.state.selected_post_ids:
                self.selection_controller.set_card_selected(card, False)
            card.setVisible(not hidden)
        self._sync_separator_visibility()
        self.zoom_mgr.request_preview_refresh(refresh_visible_first=True, delay_ms=0)
        self._refresh_grid_layout()


    def apply_downloaded_state(self, md5_value: str):
        self.selection_controller.mark_downloaded(md5_value)

    def card_for_post(self, post_id: int) -> t.Optional[DanbooruCardWidget]:
        return self.card_widgets.get(post_id)

    def visible_card_post_ids(self) -> set[int]:
        viewport = self.scroll_area.viewport()
        viewport_rect = viewport.rect()
        visible_ids: set[int] = set()
        for post_id, card in self.card_widgets.items():
            if card.isHidden():
                continue
            card_rect = QtCore.QRect(card.mapTo(viewport, QtCore.QPoint(0, 0)), card.size())
            if viewport_rect.intersects(card_rect):
                visible_ids.add(post_id)
        return visible_ids

    def _refresh_grid_layout(self):
        viewport_size = self.scroll_area.viewport().size()
        content_width = viewport_size.width() if viewport_size.width() > 0 else max(1, self.scroll_content.width())
        target_height = max(1, self.flow_layout.heightForWidth(content_width))
        self.scroll_content.resize(content_width, max(viewport_size.height(), target_height))
        self.flow_layout.invalidate()
        self.flow_layout.setGeometry(QtCore.QRect(0, 0, content_width, target_height))
        self.scroll_content.updateGeometry()
        self.scroll_area.viewport().update()
        self._trigger_visible_separator_animations()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_grid_layout()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_grid_layout()
