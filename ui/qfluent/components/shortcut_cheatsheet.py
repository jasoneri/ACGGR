# -*- coding: utf-8 -*-
"""Read-only Fluent keyboard shortcut cheatsheet triggered by ``?`` / ``Ctrl+/``."""
from __future__ import annotations

import typing as t
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, qtTrId
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    IconWidget,
    MessageBoxBase,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentToolButton,
    isDarkTheme,
    themeColor,
)
from shiboken6 import isValid

from ui.core.theme import theme_mgr


@dataclass(frozen=True)
class ShortcutEntry:
    """One shortcut row with keycap labels and human-readable description."""

    keys: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class ShortcutSection:
    """Grouped shortcuts for one workspace context."""

    title: str
    entries: tuple[ShortcutEntry, ...]


def is_editable_focus_widget(widget: QWidget | None) -> bool:
    """True when ``widget`` accepts text input so single-key ``?`` must not fire."""
    cur = widget
    depth = 0
    while cur is not None and depth < 6:
        cls_name = type(cur).__name__
        if "WebEngine" in cls_name or "RenderWidgetHost" in cls_name:
            return True
        if isinstance(cur, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return not cur.isReadOnly()
        if isinstance(cur, QAbstractSpinBox):
            return not cur.isReadOnly()
        if isinstance(cur, QComboBox) and cur.isEditable():
            return True
        cur = cur.parentWidget()
        depth += 1
    return False


def default_acggr_shortcut_sections() -> tuple[ShortcutSection, ...]:
    """Build the real shortcut map across Danbooru, shared Viewer, and global helpers."""
    return (
        ShortcutSection(
            title=qtTrId("shortcuts.group.danbooru_grid"),
            entries=(
                ShortcutEntry(("Num 4",), qtTrId("shortcuts.danbooru.extra_search")),
                ShortcutEntry(("Num 5",), qtTrId("shortcuts.danbooru.toggle_fav")),
                ShortcutEntry(("Num 6",), qtTrId("shortcuts.danbooru.sort_score")),
                ShortcutEntry((qtTrId("shortcuts.key.middle_click"),), qtTrId("shortcuts.danbooru.close_tab")),
            ),
        ),
        ShortcutSection(
            title=qtTrId("shortcuts.group.viewer"),
            entries=(
                ShortcutEntry(("←", "→", qtTrId("shortcuts.key.wheel")), qtTrId("shortcuts.viewer.navigate")),
                ShortcutEntry(("↓",), qtTrId("shortcuts.viewer.download")),
                ShortcutEntry(("↑", "Esc", qtTrId("shortcuts.key.middle_click")), qtTrId("shortcuts.viewer.close")),
                ShortcutEntry(("Space",), qtTrId("shortcuts.viewer.play_pause")),
                ShortcutEntry(("Num 1", "2", "3"), qtTrId("shortcuts.viewer.jump_tag")),
            ),
        ),
        ShortcutSection(
            title=qtTrId("shortcuts.group.global"),
            entries=(
                ShortcutEntry(("?", "Ctrl+/"), qtTrId("shortcuts.global.cheatsheet")),
                ShortcutEntry(("←", "→", "Enter", "Esc"), qtTrId("shortcuts.global.tour_nav")),
            ),
        ),
    )


class ShortcutCheatsheetDialog(MessageBoxBase):
    """Fluent read-only keyboard shortcut cheatsheet modal."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        sections: t.Sequence[ShortcutSection] | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("AcggrShortcutCheatsheet")
        self._sections = tuple(sections) if sections is not None else default_acggr_shortcut_sections()
        self._theme_unsubscribed = False
        self._closing = False
        self._build_content()
        self._apply_theme()
        self.setClosableOnMaskClicked(True)
        self._install_toggle_shortcuts()
        apply_cb = self._apply_theme
        theme_mgr.subscribe(apply_cb)

        def _cleanup_theme(*_args) -> None:
            theme_mgr.unsubscribe(apply_cb)
            if isValid(self):
                self._theme_unsubscribed = True
                self._cleanup_theme_cb = None

        # Standalone closure so Qt does not disconnect it as a self-receiver before destroyed.
        self._cleanup_theme_cb = _cleanup_theme
        self.finished.connect(_cleanup_theme)
        self.destroyed.connect(_cleanup_theme)

    def _build_content(self) -> None:
        self.buttonGroup.hide()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewLayout.setContentsMargins(20, 14, 20, 14)
        self.viewLayout.setSpacing(8)
        self.widget.setMinimumWidth(520)
        self.widget.setMaximumWidth(580)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 2)
        header.setSpacing(8)
        icon = IconWidget(FIF.COMMAND_PROMPT, self.widget)
        icon.setFixedSize(17, 17)
        self.title_label = SubtitleLabel(qtTrId("shortcuts.dialog.title"), self.widget)
        self.close_btn = TransparentToolButton(FIF.CLOSE, self.widget)
        self.close_btn.setObjectName("AcggrShortcutCloseBtn")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setIconSize(QSize(11, 11))
        self.close_btn.setToolTip(qtTrId("shortcuts.dialog.close"))
        self.close_btn.clicked.connect(self.accept)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.viewLayout.addLayout(header)

        for section in self._sections:
            card = QFrame(self.widget)
            card.setObjectName("AcggrShortcutSection")
            sec_layout = QVBoxLayout(card)
            sec_layout.setContentsMargins(12, 8, 12, 8)
            sec_layout.setSpacing(3)

            sec_title = StrongBodyLabel(section.title, card)
            sec_title.setObjectName("AcggrShortcutSectionTitle")
            sec_layout.addWidget(sec_title)

            for entry in section.entries:
                row = QHBoxLayout()
                row.setContentsMargins(0, 1, 0, 1)
                row.setSpacing(10)

                desc = BodyLabel(entry.description, card)
                desc.setObjectName("AcggrShortcutDesc")
                desc.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                row.addWidget(desc, 1, Qt.AlignmentFlag.AlignVCenter)

                keys_row = QHBoxLayout()
                keys_row.setContentsMargins(0, 0, 0, 0)
                keys_row.setSpacing(4)
                for idx, key_text in enumerate(entry.keys):
                    if idx > 0:
                        sep = CaptionLabel("/", card)
                        sep.setObjectName("AcggrShortcutSep")
                        keys_row.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)
                    cap = QLabel(key_text, card)
                    cap.setObjectName("AcggrShortcutKeycap")
                    cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    keys_row.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
                row.addLayout(keys_row)
                sec_layout.addLayout(row)

            self.viewLayout.addWidget(card)

        self.footer_note = CaptionLabel(qtTrId("shortcuts.dialog.footer_hint"), self.widget)
        self.footer_note.setObjectName("AcggrShortcutFooter")
        self.footer_note.setWordWrap(True)
        self.viewLayout.addWidget(self.footer_note)

    def _install_toggle_shortcuts(self) -> None:
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        self._toggle_shortcuts = []
        for seq in ("?", "Ctrl+/"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(ctx)
            sc.activated.connect(self.accept)
            self._toggle_shortcuts.append(sc)

    def showEvent(self, event) -> None:
        self.raise_()
        super().showEvent(event)
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.isClosableOnMaskClicked()
            and not self.widget.geometry().contains(event.position().toPoint())
        ):
            event.accept()
            self.reject()
            return
        super().mousePressEvent(event)

    def done(self, code: int) -> None:
        if self._closing:
            return
        self._closing = True
        self._unsubscribe_theme()
        super().done(code)

    def _unsubscribe_theme(self, *_args) -> None:
        if self._theme_unsubscribed:
            return
        self._theme_unsubscribed = True
        theme_mgr.unsubscribe(self._apply_theme)

    def _apply_theme(self, _theme=None) -> None:
        if self._theme_unsubscribed or not isValid(self) or not isValid(self.widget):
            return
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.lighter(135).name() if dark else accent.darker(115).name()
        mask_bg = "rgba(0, 0, 0, 0.56)" if dark else "rgba(15, 23, 42, 0.30)"
        sec_bg = "rgba(255, 255, 255, 0.045)" if dark else "rgba(15, 23, 42, 0.035)"
        sec_border = "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.08)"
        cap_bg = "#32353d" if dark else "#ffffff"
        cap_border = "rgba(255, 255, 255, 0.18)" if dark else "rgba(15, 23, 42, 0.18)"
        cap_bottom = "rgba(255, 255, 255, 0.28)" if dark else "rgba(15, 23, 42, 0.26)"
        cap_text = "#f3f4f6" if dark else "#1f2937"
        desc_text = "#d6d9e0" if dark else "#374151"
        muted = "rgba(255, 255, 255, 0.56)" if dark else "rgba(15, 23, 42, 0.56)"

        if isValid(self.windowMask):
            self.windowMask.setStyleSheet(f"background: {mask_bg};")

        self.widget.setStyleSheet(
            f"""
            QFrame#AcggrShortcutSection {{
                background: {sec_bg};
                border: 1px solid {sec_border};
                border-radius: 9px;
            }}
            QLabel#AcggrShortcutSectionTitle {{
                color: {accent_hex};
                font-size: 12px;
                font-weight: 600;
            }}
            QLabel#AcggrShortcutDesc {{
                color: {desc_text};
                font-size: 13px;
            }}
            QLabel#AcggrShortcutSep {{
                color: {muted};
                font-size: 11px;
            }}
            QLabel#AcggrShortcutKeycap {{
                background: {cap_bg};
                color: {cap_text};
                border: 1px solid {cap_border};
                border-bottom: 2px solid {cap_bottom};
                border-radius: 5px;
                padding: 1px 6px;
                font-size: 11px;
                font-weight: 600;
                min-height: 16px;
            }}
            QLabel#AcggrShortcutFooter {{
                color: {muted};
                font-size: 11px;
            }}
            """
        )
