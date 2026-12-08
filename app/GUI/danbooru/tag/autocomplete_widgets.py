from __future__ import annotations

import typing as t

from PySide6 import QtCore, QtGui
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, qtTrId, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QCompleter,
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon as FIF,
    RoundMenu,
    SearchLineEdit,
    SingleDirectionScrollArea,
    TransparentToolButton,
    setFont,
)
from qfluentwidgets.components.widgets.line_edit import CompleterMenu
from qfluentwidgets.components.widgets.menu import MenuAnimationType, MenuItemDelegate

from ..style import DanbooruUiPalette, build_related_tags_strip_stylesheet, is_danbooru_dark_theme
from .autocomplete import (
    CATEGORY_GENERAL,
    RelatedTagItem,
    TagSuggestion,
    apply_completion_token,
    category_bar_color,
)

ROLE_ORIGIN = int(Qt.ItemDataRole.UserRole) + 10
ROLE_CATEGORY = int(Qt.ItemDataRole.UserRole) + 11
ROLE_COUNT_TEXT = int(Qt.ItemDataRole.UserRole) + 12

CATEGORY_BAR_WIDTH_PX = 4
COMPLETER_PAGE_JUMP_STEP = 5


class DanbooruCompleterItemDelegate(MenuItemDelegate):
    """Menu item delegate painting a 4px left Danbooru category color bar + count."""

    def __init__(self, parent=None, *, category_resolver: t.Callable[[str], int] | None = None):
        super().__init__(parent)
        self._category_resolver = category_resolver

    def _resolve_category(self, index) -> int | None:
        raw = index.data(ROLE_CATEGORY)
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                return CATEGORY_GENERAL
        if self._category_resolver is not None:
            origin = index.data(ROLE_ORIGIN) or index.data(Qt.ItemDataRole.DisplayRole) or ""
            return self._category_resolver(str(origin))
        return None

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        if self._isSeparator(index):
            return super().paint(painter, option, index)

        label_text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        dark = is_danbooru_dark_theme()
        rect = option.rect
        category = self._resolve_category(index)
        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_enabled = bool(option.state & QStyle.StateFlag.State_Enabled)

        painter.save()
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        # Native Fluent rounded item background for hover / selected states
        if is_enabled and (is_selected or is_hovered):
            if dark:
                bg = QColor(255, 255, 255, 22 if is_selected else 14)
            else:
                bg = QColor(0, 0, 0, 15 if is_selected else 9)
            bg_rect = QRectF(rect.adjusted(6, 2, -6, -2))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(bg_rect, 5.0, 5.0)

        # 4px left Danbooru category color bar (5px inset inside the hover/selected pill)
        bar_x = rect.left() + 11
        bar_h = max(14, rect.height() - 10)
        bar_y = rect.top() + (rect.height() - bar_h) / 2.0
        if category is not None:
            bar_color = QColor(category_bar_color(category, is_dark=dark))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bar_color)
            painter.drawRoundedRect(
                QRectF(bar_x, bar_y, float(CATEGORY_BAR_WIDTH_PX), float(bar_h)),
                2.0,
                2.0,
            )

        # Optional right-aligned post count badge
        count_text = str(index.data(ROLE_COUNT_TEXT) or "").strip()
        right_edge = rect.right() - 14
        right_reserve = 14
        if count_text:
            count_font = QFont(option.font)
            count_font.setPointSize(max(8, count_font.pointSize() - 1) if count_font.pointSize() > 0 else 9)
            painter.setFont(count_font)
            count_fm = QFontMetrics(count_font)
            count_w = count_fm.horizontalAdvance(count_text)
            count_rect = QRect(right_edge - count_w, rect.top(), count_w, rect.height())
            count_color = QColor(255, 255, 255, 145) if dark else QColor(24, 24, 27, 130)
            painter.setPen(count_color)
            painter.drawText(count_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, count_text)
            right_reserve = count_w + 24

        # Primary label text (elided cleanly so it never overlaps the count)
        text_left = bar_x + (CATEGORY_BAR_WIDTH_PX + 8 if category is not None else 2)
        text_width = max(24, rect.right() - right_reserve - text_left)
        text_rect = QRect(text_left, rect.top(), text_width, rect.height())
        painter.setFont(option.font)
        if not is_enabled:
            text_color = QColor(255, 255, 255, 112) if dark else QColor(0, 0, 0, 112)
        else:
            text_color = QColor(250, 250, 250, 240) if dark else QColor(24, 24, 27, 240)
        painter.setPen(text_color)
        elided = QFontMetrics(option.font).elidedText(label_text, Qt.TextElideMode.ElideRight, text_width)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)

        painter.restore()


class DanbooruCompleterMenu(CompleterMenu):
    """Danbooru-aware CompleterMenu with 4px category bars, PageUp/Down ±5, Esc preserve text."""

    suggestionActivated = Signal(str)

    def __init__(
        self,
        lineEdit: SearchLineEdit,
        *,
        category_resolver: t.Callable[[str], int] | None = None,
    ):
        super().__init__(lineEdit)
        self._category_resolver = category_resolver
        self._suggestions: list[TagSuggestion] = []
        self._delegate = DanbooruCompleterItemDelegate(self.view, category_resolver=category_resolver)
        self.view.setItemDelegate(self._delegate)
        self.setItemHeight(34)

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        # Required on PySide6 QMenu subclasses: without an explicit Python `exec`
        # on the subclass, Shiboken binds the C++ QMenu.exec built-in instead of
        # RoundMenu.exec (same workaround used by upstream CompleterMenu/CheckableMenu).
        return RoundMenu.exec(self, pos, ani, aniType)

    @property
    def suggestions(self) -> list[TagSuggestion]:
        return list(self._suggestions)

    def set_suggestions(self, suggestions: t.Sequence[TagSuggestion]) -> bool:
        next_suggestions = list(suggestions or ())
        next_labels = [item.display_label for item in next_suggestions]
        if (
            self.items == next_labels
            and len(self._suggestions) == len(next_suggestions)
            and all(
                a.tag == b.tag and a.category == b.category and a.post_count == b.post_count
                for a, b in zip(self._suggestions, next_suggestions)
            )
            and self.isVisible()
        ):
            return False

        self.view.clear()
        self._suggestions = next_suggestions
        self.items = next_labels
        self.indexes.clear()
        for suggestion in next_suggestions:
            list_item = QListWidgetItem(suggestion.display_label)
            list_item.setData(ROLE_ORIGIN, suggestion.tag)
            list_item.setData(ROLE_CATEGORY, int(suggestion.category))
            list_item.setData(ROLE_COUNT_TEXT, suggestion.count_text)
            list_item.setSizeHint(QSize(1, self.itemHeight))
            self.view.addItem(list_item)
        return True

    def setCompletion(self, model, column=0):
        items: list[str] = []
        suggestions: list[TagSuggestion] = []
        self.indexes.clear()
        for row in range(model.rowCount()):
            idx = model.index(row, column)
            label = str(model.data(idx, Qt.ItemDataRole.DisplayRole) or "")
            origin = str(model.data(idx, ROLE_ORIGIN) or model.data(idx, Qt.ItemDataRole.UserRole) or label)
            raw_cat = model.data(idx, ROLE_CATEGORY)
            if raw_cat is None and self._category_resolver is not None:
                raw_cat = self._category_resolver(origin)
            category = int(raw_cat) if raw_cat is not None else CATEGORY_GENERAL
            raw_count = model.data(idx, ROLE_COUNT_TEXT)
            items.append(label)
            self.indexes.append(idx)
            suggestions.append(
                TagSuggestion(
                    tag=origin,
                    category=category,
                    post_count=0,
                    display_label=label,
                )
            )
            if raw_count:
                # Preserve pre-formatted count text after adding below.
                pass

        changed = self.set_suggestions(suggestions)
        # Restore any explicit pre-formatted count texts from the model.
        for row in range(min(self.view.count(), model.rowCount())):
            idx = model.index(row, column)
            count_text = model.data(idx, ROLE_COUNT_TEXT)
            if count_text:
                self.view.item(row).setData(ROLE_COUNT_TEXT, str(count_text))
        return changed

    def jump_rows(self, delta: int) -> int:
        """Move highlighted row by ``delta`` (e.g. +5 for PageDown, -5 for PageUp)."""
        count = self.view.count()
        if count <= 0:
            return -1
        current = self.view.currentRow()
        if current < 0:
            target = min(count - 1, max(0, delta - 1)) if delta > 0 else 0
        else:
            target = max(0, min(count - 1, current + delta))
        self.view.setCurrentRow(target)
        item = self.view.item(target)
        if item is not None:
            self.view.scrollToItem(item)
        return target

    def _onCompletionItemSelected(self, text: str, row: int) -> None:
        origin = ""
        if 0 <= row < self.view.count():
            item = self.view.item(row)
            if item is not None:
                origin = str(item.data(ROLE_ORIGIN) or "").strip()
        if origin:
            applied = apply_completion_token(self.lineEdit.text(), origin)
            self.lineEdit.setText(applied)
            self.lineEdit.setCursorPosition(len(applied))
            self.suggestionActivated.emit(origin)
            self.activated.emit(text)
        else:
            super()._onCompletionItemSelected(text, row)
            return
        if 0 <= row < len(self.indexes):
            self.indexActivated.emit(self.indexes[row])

    def eventFilter(self, obj, e: QEvent):
        if e.type() != QEvent.Type.KeyPress:
            return RoundMenu.eventFilter(self, obj, e)

        key = e.key()
        if key == Qt.Key.Key_Escape:
            # Close popup while preserving the user's typed text intact.
            preserved_text = self.lineEdit.text()
            cursor_pos = self.lineEdit.cursorPosition()
            self.close()
            if self.lineEdit.text() != preserved_text:
                self.lineEdit.setText(preserved_text)
            self.lineEdit.setCursorPosition(min(cursor_pos, len(self.lineEdit.text())))
            self.lineEdit.setFocus()
            return True

        if key == Qt.Key.Key_PageDown:
            self.jump_rows(COMPLETER_PAGE_JUMP_STEP)
            return True

        if key == Qt.Key.Key_PageUp:
            self.jump_rows(-COMPLETER_PAGE_JUMP_STEP)
            return True

        if key == Qt.Key.Key_Down:
            self.jump_rows(1)
            return True

        if key == Qt.Key.Key_Up:
            count = self.view.count()
            if count > 0:
                current = self.view.currentRow()
                target = count - 1 if current <= 0 else current - 1
                self.view.setCurrentRow(target)
                self.view.scrollToItem(self.view.item(target))
            return True

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            current_row = self.view.currentRow()
            current_item = self.view.currentItem()
            if current_row >= 0 and current_item is not None:
                self._onCompletionItemSelected(current_item.text(), current_row)
                self.close()
                self.lineEdit.search()
                return True
            self.close()
            self.lineEdit.event(e)
            return True

        # Forward regular typing / backspace / cursor keys to the search input only.
        self.lineEdit.event(e)
        return True


class DanbooruTagSearchLineEdit(SearchLineEdit):
    """SearchLineEdit wired to DanbooruTagCatalog ranked fuzzy suggestions."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._suggestions_provider: t.Callable[[str], list[TagSuggestion]] | None = None

    def set_suggestions_provider(self, provider: t.Callable[[str], list[TagSuggestion]] | None) -> None:
        self._suggestions_provider = provider

    def setCompleterMenu(self, menu):
        if self.completer() is None:
            self.setCompleter(QCompleter([], self))
        return super().setCompleterMenu(menu)

    def _showCompleterMenu(self):
        if self._suggestions_provider is None:
            return super()._showCompleterMenu()
        text = self.text()
        if not text.strip():
            menu = getattr(self, "_completerMenu", None)
            if menu is not None:
                menu.close()
            return
        menu = getattr(self, "_completerMenu", None)
        if not isinstance(menu, DanbooruCompleterMenu):
            menu = DanbooruCompleterMenu(self)
            self.setCompleterMenu(menu)
        suggestions = self._suggestions_provider(text)
        if not suggestions:
            menu.close()
            return
        changed = menu.set_suggestions(suggestions)
        completer = self.completer()
        max_visible = max(completer.maxVisibleItems(), 10) if completer is not None else 10
        menu.setMaxVisibleItems(max_visible)
        if changed or not menu.isVisible():
            menu.popup()


class DanbooruRelatedTagsStrip(QFrame):
    """Compact single-row 'Related Tags' quick-click chip strip below the search bar."""

    tag_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DanbooruRelatedTagsStrip")
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._items: list[RelatedTagItem] = []
        self._chip_buttons: list[tuple[QPushButton, RelatedTagItem]] = []
        self._anchor_key = ""
        self._dismissed_for_anchor = False
        self._enabled = True

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 2, 6, 2)
        layout.setSpacing(6)

        self.caption_label = CaptionLabel(qtTrId("danbooru_ux.tag.related_tags"), self)
        self.caption_label.setObjectName("DanbooruRelatedTagsCaption")
        self.caption_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.caption_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.scroll_area = SingleDirectionScrollArea(self, orient=Qt.Orientation.Horizontal)
        self.scroll_area.setObjectName("DanbooruRelatedTagsScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setFixedHeight(28)
        self.scroll_area.enableTransparentBackground()

        self.chips_host = QWidget(self.scroll_area)
        self.chips_host.setObjectName("DanbooruRelatedTagsHost")
        self.chips_layout = QHBoxLayout(self.chips_host)
        self.chips_layout.setContentsMargins(0, 1, 0, 1)
        self.chips_layout.setSpacing(6)
        self.chips_layout.addStretch(1)
        self.scroll_area.setWidget(self.chips_host)
        layout.addWidget(self.scroll_area, 1, Qt.AlignmentFlag.AlignVCenter)

        self.dismiss_btn = TransparentToolButton(FIF.CLOSE, self)
        self.dismiss_btn.setObjectName("DanbooruRelatedTagsDismiss")
        self.dismiss_btn.setFixedSize(22, 22)
        self.dismiss_btn.setIconSize(QSize(10, 10))
        self.dismiss_btn.setToolTip(qtTrId("danbooru_ux.tag.hide_related_tags"))
        self.dismiss_btn.clicked.connect(self._on_dismiss_clicked)
        layout.addWidget(self.dismiss_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.hide()

    def _on_dismiss_clicked(self) -> None:
        self._dismissed_for_anchor = True
        self.hide()

    def set_strip_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if self._enabled:
            self._dismissed_for_anchor = False
        self._sync_visibility()

    def is_strip_enabled(self) -> bool:
        return self._enabled

    def chip_tags(self) -> list[str]:
        return [item.tag for _btn, item in self._chip_buttons]

    def set_related_tags(self, items: t.Sequence[RelatedTagItem], *, anchor_key: str = "") -> None:
        normalized_anchor = " ".join(str(anchor_key or "").split()).casefold()
        if normalized_anchor != self._anchor_key:
            self._anchor_key = normalized_anchor
            self._dismissed_for_anchor = False

        next_items = list(items or ())
        if next_items == self._items:
            self._sync_visibility()
            return

        self._items = next_items
        for btn, _item in self._chip_buttons:
            self.chips_layout.removeWidget(btn)
            btn.deleteLater()
        self._chip_buttons.clear()

        for item in self._items:
            chip = QPushButton(self.chips_host)
            chip.setObjectName("DanbooruRelatedTagChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFixedHeight(24)
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            setFont(chip, 12)
            display = item.chip_text
            elided = chip.fontMetrics().elidedText(display, Qt.TextElideMode.ElideRight, 180)
            chip.setText(f"+ {elided}")
            chip.setToolTip(display)
            chip.clicked.connect(lambda _checked=False, tag=item.tag: self.tag_selected.emit(tag))
            self.chips_layout.insertWidget(self.chips_layout.count() - 1, chip)
            self._chip_buttons.append((chip, item))

        self.apply_theme()
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        should_show = bool(self._enabled and not self._dismissed_for_anchor and self._items)
        self.setVisible(should_show)

    def apply_theme(self) -> None:
        dark = is_danbooru_dark_theme()
        palette = DanbooruUiPalette.current()
        self.setStyleSheet(build_related_tags_strip_stylesheet(palette, is_dark=dark))
        for btn, item in self._chip_buttons:
            accent = category_bar_color(item.category, is_dark=dark)
            if dark:
                bg = "rgba(255, 255, 255, 0.05)"
                bg_hover = "rgba(255, 255, 255, 0.11)"
                border = "rgba(244, 244, 245, 0.12)"
                fg = "rgba(244, 244, 245, 0.92)"
            else:
                bg = "rgba(255, 255, 255, 0.92)"
                bg_hover = "rgba(244, 244, 245, 1.0)"
                border = "rgba(39, 39, 42, 0.14)"
                fg = "rgba(24, 24, 27, 0.92)"
            btn.setStyleSheet(
                f"QPushButton#DanbooruRelatedTagChip {{"
                f"  background: {bg};"
                f"  color: {fg};"
                f"  border: 1px solid {border};"
                f"  border-left: 3px solid {accent};"
                f"  border-radius: 6px;"
                f"  padding: 0 8px 0 7px;"
                f"}}"
                f"QPushButton#DanbooruRelatedTagChip:hover {{"
                f"  background: {bg_hover};"
                f"  border-color: {accent};"
                f"}}"
            )


__all__ = [
    "CATEGORY_BAR_WIDTH_PX",
    "COMPLETER_PAGE_JUMP_STEP",
    "DanbooruCompleterItemDelegate",
    "DanbooruCompleterMenu",
    "DanbooruRelatedTagsStrip",
    "DanbooruTagSearchLineEdit",
    "ROLE_CATEGORY",
    "ROLE_COUNT_TEXT",
    "ROLE_ORIGIN",
]
