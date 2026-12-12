"""pawchive 作品网格视图（P1）。

结构（05 §2.1 / M4）：QScrollArea.viewport → scroll_content → 外层 QVBoxLayout，每个帖一个
PawchivePostGroupBox（header 横跨整行 + flow_host 内层 FlowLayout 流动卡片）。
重排（05 §2.7，瀑布流）：卡宽只由 metrics.preview_edge 决定，高 = 宽 × 缩略图 (h/w)（夹
0.55~1.85）；缩略图到达改卡高，重排由 _schedule_reflow() 60ms 单次触发合并；内层 FlowLayout
宽度按 viewport().width() 下发，flow_host 用 setFixedHeight(heightForWidth(width)) 钉死。
复合键 CardKey = (post_id: str, attachment_path: str)；card_widgets / group_boxes /
_selectable_keys / _downloaded_keys / state.selected_card_keys 各司其职，只经公开方法暴露。
依赖：PySide6 + qfluentwidgets + 本包模块，卡片/度量/取字节/loader 注入。
"""

import typing as t
from dataclasses import dataclass, field

from PySide6 import QtCore
from PySide6.QtCore import QRectF, Qt, Signal, qtTrId
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    IndeterminateProgressBar,
    IndeterminateProgressRing,
    InfoBadge,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    ListWidget,
    PillPushButton,
    RoundMenu,
    ScrollArea,
    TransparentPushButton,
    TransparentToolButton,
    getFont,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)

from ui.qfluent import MonkeyPatch as FluentMonkeyPatch
from ui.qfluent.components.elided_card import ElidedBodyLabel

from .post_adapter import CardKey, PawchiveCardItem, PawchivePostGroup
from .preview_loader import PawchivePreviewLoader
from .selection import PawchiveSelectionController

COLLAPSED_LIMIT = 12
PREVIEW_SCROLL_DEBOUNCE_MS = 120
NEXT_PAGE_THRESHOLD_PX = 200


#: 本模块经 _tr_or 使用的全部 i18n 键。_tr_or 用变量调 qtTrId，而 res/i18n/build.py 的
#: AST 扫描只认字面量实参或"赋值右侧 tuple/list/dict 里的 id 形字符串"这条间接通道；
#: 没有它，这些键在 --check 里会被判 stale、--sync 时从两张表里删掉。新增/改名键时同步这里。
_GRID_I18N_KEYS = (
    "pawchive.card.retry",
    "pawchive.card.reload_preview",
    "pawchive.download.selected_count",
    "pawchive.grid.clear_selection",
    "pawchive.grid.collapse_post",
    "pawchive.grid.downloaded_progress",
    "pawchive.grid.empty_author",
    "pawchive.grid.empty_filter",
    "pawchive.grid.empty_post",
    "pawchive.grid.expand_post",
    "pawchive.grid.loading_more",
    "pawchive.grid.open_post_dir",
    "pawchive.grid.post_meta",
    "pawchive.post.detail",
    "pawchive.post.non_previewable",
)


def _tr_or(key: str, fallback: str) -> str:
    """``qtTrId`` 缺键时回退成 id 本身；此时用更短的兜底串。

    id 串（``pawchive.grid.select_visible``）比兜底文案长得多，直接显示会把工具栏
    挤变形，所以缺键期用可读兜底（06 §T3 允许缺键，但要求"难看但可用"）。
    """
    text = qtTrId(key)
    return fallback if text == key else text


def _masonry_layout_factory(parent=None):
    """默认内层布局：瀑布流（卡片高度随真实宽高比）。延迟导入避免循环依赖。"""
    from .masonry import PawchiveMasonryLayout

    return PawchiveMasonryLayout(parent, spacing=4)


def default_card_factory(
    item: PawchiveCardItem, *, parent=None, metrics=None, already_downloaded: bool = False
):
    """默认工厂：**全关键字传参**（禁位置，01 A-3）。"""
    from .card import PawchiveCardWidget
    from .style import DEFAULT_PAWCHIVE_CARD_METRICS

    return PawchiveCardWidget(
        item,
        metrics=metrics or DEFAULT_PAWCHIVE_CARD_METRICS,
        already_downloaded=already_downloaded,
        parent=parent,
    )


@dataclass
class PawchiveGridState:
    """网格游标状态。照 ``DanbooruTabState`` 的形状，去掉搜索/计数等 danbooru 语义。"""

    offset: int = 0
    has_more_results: bool = False
    loading: bool = False
    has_loaded_once: bool = False
    #: 上次列表请求是否失败（宿主重进作者页时据此自动重试）。
    error: bool = False
    selected_card_keys: set = field(default_factory=set)
    post_count: int = 0
    image_count: int = 0
    page_size: int = 50

    def reset(self):
        self.offset = 0
        self.has_more_results = False
        self.loading = False
        self.has_loaded_once = False
        self.error = False
        self.selected_card_keys.clear()
        self.post_count = 0
        self.image_count = 0

    def advance_offset(self, page_size: t.Optional[int] = None):
        """``list_posts`` 的 offset 必须是 50 的倍数（IA v4 §9 / api_facts §3）。

        现盘 ``next_offset()`` 是 ``return self.offset``（无推进语义），已删。
        """
        step = max(1, int(page_size or self.page_size))
        self.offset += step
        return self.offset


class PawchiveGroupCheck(CheckBox):
    """帖头三态勾。``sync`` 期间 ``blockSignals``，只有用户点击会发出信号。"""

    select_requested = Signal(object, bool)  # (set[CardKey], checked)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PawchiveGroupCheck")
        self.setText("")
        self.setTristate(True)
        self.setCheckState(Qt.Unchecked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(22, 22)
        self.stateChanged.connect(self._on_state_changed)
        self._selectable: set = set()

    @staticmethod
    def _next_state_from_current(current: Qt.CheckState) -> Qt.CheckState:
        """未选或半选点一下变全选；全选点一下变未选。"""
        if current == Qt.CheckState.Checked:
            return Qt.CheckState.Unchecked
        return Qt.CheckState.Checked

    def nextCheckState(self):
        self.setCheckState(self._next_state_from_current(self.checkState()))

    def sync(self, *, selectable: set, selected: set, downloaded: set, total: int):
        _ = downloaded, total
        self._selectable = set(selectable)
        self.blockSignals(True)
        self.setEnabled(bool(selectable))
        if selectable and selected >= selectable:
            state = Qt.Checked
        elif selected:
            state = Qt.PartiallyChecked
        else:
            state = Qt.Unchecked
        self.setCheckState(state)
        self.blockSignals(False)

    def _on_state_changed(self, state: int):
        checked = Qt.CheckState(state) == Qt.CheckState.Checked
        self.select_requested.emit(set(self._selectable), checked)


class PawchiveClickableCountBadge(InfoBadge):
    """Clickable ``已下载 N/M`` pill badge in a post header that opens its download folder."""

    clicked = Signal()

    _LIGHT_BG = QColor("#52525b")
    _LIGHT_HOVER_BG = QColor("#3f3f46")
    _LIGHT_PRESSED_BG = QColor("#27272a")
    _DARK_BG = QColor("#3f3f46")
    _DARK_HOVER_BG = QColor("#52525b")
    _DARK_PRESSED_BG = QColor("#63636e")

    def __init__(
        self,
        text: str = "",
        *,
        light_bg: t.Optional[QColor] = None,
        dark_bg: t.Optional[QColor] = None,
        parent: t.Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._hovered = False
        self._pressed = False
        self.setCustomBackgroundColor(
            QColor(light_bg) if light_bg is not None else QColor(self._LIGHT_BG),
            QColor(dark_bg) if dark_bg is not None else QColor(self._DARK_BG),
        )
        # Upstream InfoBadge enables WA_TransparentForMouseEvents by default; clear it so
        # clicks, hand cursor, hover feedback, and tooltips work natively.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if text:
            self.setText(text)

    @property
    def is_hovered(self) -> bool:
        return self._hovered

    def set_hovered(self, hovered: bool) -> None:
        """Toggle hover visual state without changing widget geometry."""
        hovered = bool(hovered)
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def _backgroundColor(self) -> QColor:
        dark = isDarkTheme()
        if self._pressed:
            return QColor(self._DARK_PRESSED_BG if dark else self._LIGHT_PRESSED_BG)
        if self._hovered:
            return QColor(self._DARK_HOVER_BG if dark else self._LIGHT_HOVER_BG)
        return super()._backgroundColor()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not (self._hovered or self._pressed):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        dark = isDarkTheme()
        border_color = QColor(themeColor())
        if not border_color.isValid():
            border_color = QColor("#a1a1aa" if dark else "#71717a")
        border_color.setAlpha(210 if dark else 190)
        painter.setPen(QPen(border_color, 1.25))
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        radius = rect.height() / 2.0
        painter.drawRoundedRect(rect, radius, radius)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        self._pressed = False
        self.update()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.isEnabled()
            and self.rect().contains(pos)
        ):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PawchivePostGroupBox(QFrame):
    """一个帖分组：帖头横跨整行 + 内层瀑布流布局。"""

    expand_toggled = Signal(str, bool)  # (post_id, expanded)
    select_requested = Signal(object, bool)  # (set[CardKey], checked)
    download_requested = Signal(object)  # (set[CardKey])
    #: 帖内容浮窗：携带本组与锚点按钮，由 tab 复用同一个 textBrowser 展示。
    detail_requested = Signal(object, object)  # (PawchivePostGroup, QWidget)
    #: 点击组头「已下载 N/M」徽标 → 打开本帖对应落盘目录。
    open_post_dir_requested = Signal(object)  # (PawchivePostGroup)
    #: 组右列不可预览资产的勾选变化 → (CardKey, checked)。
    asset_toggled = Signal(object, bool)
    #: 双击组右列不可预览资产 → (CardKey)，打开附件信息卡浮窗。
    asset_open_requested = Signal(object)
    #: 组内有卡因缩略图宽高比改变而换了高度：整页需要重排瀑布流。
    layout_dirty = Signal()

    def __init__(
        self,
        group: PawchivePostGroup,
        *,
        card_factory,
        card_metrics,
        downloaded_keys: t.Optional[set] = None,
        flow_layout_factory=None,
        parent=None,
    ):
        super().__init__(parent)
        self.group = group
        self._card_factory = card_factory
        self._card_metrics = card_metrics
        # 默认用瀑布流（卡片高度随真实宽高比）。FlowLayout 仍可注入，供旧判据与
        # 需要"等高行"的场景使用。
        self._flow_layout_factory = flow_layout_factory or _masonry_layout_factory
        self._downloaded_keys = downloaded_keys if downloaded_keys is not None else set()
        self._expanded = False
        self.cards: dict = {}
        # 能进瀑布流/进 viewer 的只有可渲染预览的附件；其余（压缩包/无缩略图）
        # 收进右侧勾选列表，永不建卡、不进 viewer 序列。
        self._preview_items = [
            item for item in group.items if item.has_renderable_preview_asset
        ]
        self._asset_items = [
            item for item in group.items if not item.has_renderable_preview_asset
        ]
        self.asset_item_map: dict = {}
        self.setObjectName("PawchivePostGroupBox")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 帖头文字可能很长：不让它把组框顶宽（顶宽会把卡片挤出右边缘）。
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 10)
        outer.setSpacing(6)

        self.header = self._build_header()
        outer.addWidget(self.header)

        body = QWidget(self)
        body.setObjectName("PawchivePostGroupBody")
        body_row = QHBoxLayout(body)
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(6)

        self.flow_host = QWidget(body)
        self.flow_host.setObjectName("PawchiveFlowHost")
        # 宽度让外层决定、高度由本组自己钉死：`FlowLayout.sizeHint()` 给的是
        # 「不换行」的高度（12 张卡时上千像素，真实只占几百），不钉死会让
        # scroll_content 抬高上万像素、底部留一大片空白。
        self.flow_host.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.flow_layout = self._flow_layout_factory(self.flow_host)
        self.flow_layout.setContentsMargins(2, 2, 2, 2)
        self.flow_layout.setSpacing(4)
        body_row.addWidget(self.flow_host, 1)

        self.asset_list = self._build_asset_list(body) if self._asset_items else None
        if self.asset_list is not None:
            body_row.addWidget(self.asset_list, 0, Qt.AlignTop)
        outer.addWidget(body)

        self._body = body
        self._body_layout = body_row
        self._outer_layout = outer
        self._inner_layout_dirty: bool = True
        self._last_inner_width: int | None = None
        self._awaiting_outer_layout: bool = True

        self._populate()

    # ---- 帖头 ----
    def _build_header(self) -> QWidget:
        header = QWidget(self)
        header.setObjectName("PawchivePostGroupHeader")
        header.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        header.setAttribute(Qt.WA_StyledBackground, True)
        row = QHBoxLayout(header)
        row.setContentsMargins(6, 3, 6, 3)
        row.setSpacing(8)

        self.group_check = PawchiveGroupCheck(header)
        self.group_check.select_requested.connect(self._on_group_check)
        row.addWidget(self.group_check)

        self.title_label = ElidedBodyLabel(header)
        self.title_label.setObjectName("PawchiveGroupTitle")
        title_font = self.title_label.font()
        title_font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(title_font)
        full_title = self.group.title or self.group.post_id
        self.title_label.setText(full_title)
        self.title_label.setToolTip(full_title)
        # 标题不得 setFixedWidth / Preferred 顶宽：顶宽会成为 scroll_content 的
        # minimumSizeHint，把内容撑到视口之外。
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.title_label.setMinimumWidth(0)
        row.addWidget(self.title_label, 1)

        if self.group.is_empty:
            meta_text = _tr_or("pawchive.grid.empty_post", "0")
        else:
            meta_text = _tr_or("pawchive.grid.post_meta", "{published} · {count}").format(
                published=self.group.published or "-", count=self.group.count
            )
        self.meta_label = CaptionLabel(meta_text, header)
        self.meta_label.setObjectName("PawchiveGroupMeta")
        row.addWidget(self.meta_label)

        self.detail_btn = TransparentToolButton(FIF.DOCUMENT, header)
        self.detail_btn.setToolTip(_tr_or("pawchive.post.detail", "Post details"))
        self.detail_btn.clicked.connect(
            lambda: self.detail_requested.emit(self.group, self.detail_btn)
        )
        row.addWidget(self.detail_btn)

        self.download_btn = TransparentToolButton(FIF.DOWNLOAD, header)
        self.download_btn.setObjectName("PawchiveGroupDownload")
        self.download_btn.clicked.connect(self._on_download_clicked)
        row.addWidget(self.download_btn)

        self.expand_btn = PillPushButton(header)
        self.expand_btn.setObjectName("PawchiveGroupExpand")
        self.expand_btn.setCheckable(False)
        self.expand_btn.setFixedHeight(26)
        hidden_preview = self._hidden_preview_count()
        self.expand_btn.setVisible(hidden_preview > 0)
        if hidden_preview > 0:
            self.expand_btn.setText(
                _tr_or("pawchive.grid.expand_post", "+{count}").format(
                    count=hidden_preview
                )
            )
        self.expand_btn.clicked.connect(self._on_expand_clicked)
        row.addWidget(self.expand_btn)

        # 「已下 N/M」只归已下载计数，不喂选中数；点击打开该帖保存目录。
        self.count_label = PawchiveClickableCountBadge(parent=header)
        self.count_label.setObjectName("PawchiveGroupCount")
        setCustomStyleSheet(
            self.count_label,
            "InfoBadge#PawchiveGroupCount { color: #ffffff; font-weight: 600; }",
            "InfoBadge#PawchiveGroupCount { color: #fafafa; font-weight: 600; }",
        )
        self.count_label.setToolTip(
            _tr_or("pawchive.grid.open_post_dir", "Click to open this post's download folder")
        )
        self.count_label.clicked.connect(
            lambda: self.open_post_dir_requested.emit(self.group)
        )
        self.count_label.setVisible(False)
        row.addWidget(self.count_label)
        return header

    # ---- 不可预览资产列表 ----
    def _build_asset_list(self, parent) -> ListWidget:
        """右侧多选列表：压缩包/无可渲染预览的下载资产，不进瀑布流、不进 viewer。"""
        widget = ListWidget(parent)
        widget.setObjectName("PawchiveAssetList")
        widget.setFrameShape(QFrame.Shape.NoFrame)
        widget.setFixedWidth(196)
        widget.setMinimumHeight(0)
        row_height = 38
        widget.setFixedHeight(min(260, 8 + row_height * max(1, len(self._asset_items))))
        widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        widget.setSelectionMode(ListWidget.SelectionMode.NoSelection)
        widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        widget.setVerticalScrollMode(ListWidget.ScrollMode.ScrollPerPixel)
        widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        widget.setToolTip(
            _tr_or("pawchive.post.non_previewable", "Non-previewable assets")
        )
        metrics = QFontMetrics(getFont(13))
        text_width = 122
        for item in self._asset_items:
            full_label = self._asset_label(item)
            shown = metrics.elidedText(full_label, Qt.TextElideMode.ElideMiddle, text_width)
            row = QListWidgetItem(shown)
            row.setData(Qt.ItemDataRole.UserRole, item.key)
            row.setData(Qt.ItemDataRole.UserRole + 1, full_label)
            row.setToolTip(item.name or item.attachment_path)
            flags = Qt.ItemFlag.ItemIsEnabled
            if item.is_downloadable and item.key not in self._downloaded_keys:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            row.setFlags(flags)
            row.setCheckState(Qt.CheckState.Unchecked)
            widget.addItem(row)
            self.asset_item_map[item.key] = row
        widget.itemChanged.connect(self._on_asset_item_changed)
        widget.itemDoubleClicked.connect(self._on_asset_item_double_clicked)
        return widget

    def _on_asset_item_double_clicked(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if key is not None:
            self.asset_open_requested.emit(key)

    @staticmethod
    def _asset_label(item: PawchiveCardItem) -> str:
        name = item.name or item.attachment_path.rsplit("/", 1)[-1]
        ext = (item.file_ext or "").upper()
        if ext and not name.upper().endswith(f".{ext}"):
            return f"{name}  [{ext}]"
        return name

    def _on_asset_item_changed(self, item: QListWidgetItem):
        key = item.data(Qt.ItemDataRole.UserRole)
        if key is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        self.asset_toggled.emit(key, item.checkState() == Qt.CheckState.Checked)

    def asset_keys(self) -> list:
        return [item.key for item in self._asset_items]

    def _hidden_preview_count(self) -> int:
        return max(0, len(self._preview_items) - self.group.collapsed_limit)

    # ---- 卡片 ----
    def _visible_items(self) -> list:
        if self._expanded:
            return list(self._preview_items)
        return list(self._preview_items[: self.group.collapsed_limit])

    def _populate(self):
        for item in self._visible_items():
            self._add_card(item)
        self._refresh_inner_layout()

    def _add_card(self, item: PawchiveCardItem):
        key = item.key
        if key in self.cards:
            return
        # 全关键字传参：位置传参会把 parent 绑成 already_downloaded（01 A-3）。
        card = self._card_factory(
            item,
            parent=self.flow_host,
            metrics=self._card_metrics,
            already_downloaded=key in self._downloaded_keys,
        )
        self.cards[key] = card
        self.flow_layout.addWidget(card)
        # 卡高随缩略图真实宽高比变化 → 组要重排，且整页高度跟着变。
        notify = getattr(card, "layout_changed", None)
        if notify is not None:
            notify.connect(self._on_card_layout_changed)
        card._grid_layout_placed = False
        return card

    def _on_card_layout_changed(self) -> None:
        self._inner_layout_dirty = True
        self.layout_dirty.emit()

    def mark_inner_layout_dirty(self) -> None:
        self._inner_layout_dirty = True

    def add_hidden_cards(self) -> list:
        """展开剩余：逐张建卡并返回新增的 (key, card) 列表。"""
        added = []
        for item in self._preview_items[self.group.collapsed_limit:]:
            if item.key in self.cards:
                continue
            card = self._add_card(item)
            if card is not None:
                added.append((item.key, card))
        if added:
            self._inner_layout_dirty = True
        return added

    def remove_card(self, key: CardKey):
        card = self.cards.pop(key, None)
        if card is None:
            return
        self.flow_layout.removeWidget(card)
        card.hide()
        card.setParent(None)
        card.deleteLater()
        self._inner_layout_dirty = True

    def collapse(self):
        keep = {item.key for item in self._preview_items[: self.group.collapsed_limit]}
        for key in [k for k in self.cards if k not in keep]:
            self.remove_card(key)
        self._expanded = False
        self.expand_btn.setText(
            _tr_or("pawchive.grid.expand_post", "+{count}").format(
                count=self._hidden_preview_count()
            )
        )

    def _on_expand_clicked(self):
        self._expanded = not self._expanded
        if self._expanded:
            self.add_hidden_cards()
            self.expand_btn.setText(_tr_or("pawchive.grid.collapse_post", "−"))
        else:
            self.collapse()
        self.expand_toggled.emit(self.group.post_id, self._expanded)

    def set_expanded(self, expanded: bool) -> list:
        """程序化展开（06 徽标定位用）。返回新增的 (key, card) 列表。"""
        if expanded == self._expanded:
            return []
        self._expanded = bool(expanded)
        if self._expanded:
            added = self.add_hidden_cards()
            self.expand_btn.setText(_tr_or("pawchive.grid.collapse_post", "−"))
        else:
            self.collapse()
            added = []
        self.expand_toggled.emit(self.group.post_id, self._expanded)
        return added

    def is_expanded(self) -> bool:
        return self._expanded

    # ---- 键集合 ----
    def all_keys(self) -> list:
        return [item.key for item in self.group.items]

    def selectable_keys(self) -> set:
        """该帖可选键：可下载 **且未下载**（06 §1.5 的 D-7 漏洞修法）。"""
        return {
            item.key
            for item in self.group.items
            if item.is_downloadable and item.key not in self._downloaded_keys
        }

    def downloaded_count(self) -> int:
        return sum(1 for item in self.group.items if item.key in self._downloaded_keys)

    # ---- 组头同步 ----
    def sync_group_check(self, selected_keys: set):
        """三态勾 + 右列资产勾：两处都从同一个选中集回放。"""
        post_keys = set(self.all_keys())
        downloaded = post_keys & set(self._downloaded_keys)
        selectable = (post_keys - downloaded) & {
            item.key for item in self.group.items if item.is_downloadable
        }
        selected = set(selected_keys) & selectable
        self.group_check.sync(
            selectable=selectable,
            selected=selected,
            downloaded=downloaded,
            total=self.group.count,
        )
        self._sync_asset_checks(selected)

    def _sync_asset_checks(self, selected: set):
        widget = self.asset_list
        if widget is None:
            return
        downloaded = set(self._downloaded_keys)
        checkable = {
            item.key
            for item in self._asset_items
            if item.is_downloadable and item.key not in downloaded
        }
        widget.blockSignals(True)
        try:
            for index in range(widget.count()):
                row = widget.item(index)
                key = row.data(Qt.ItemDataRole.UserRole)
                flags = Qt.ItemFlag.ItemIsEnabled
                if key in checkable:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                row.setFlags(flags)
                checked = key in selected and key in checkable
                row.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
        finally:
            widget.blockSignals(False)

    def set_downloaded_count(self, hits: int, total: int):
        """组头「已下 N/M」：数据来自 `_downloaded_keys ∩ 帖全量 items`，与选中数解耦。"""
        if hits <= 0:
            self.count_label.setVisible(False)
            return
        self.count_label.setText(
            _tr_or("pawchive.grid.downloaded_progress", "{done}/{total}").format(
                done=hits, total=total
            )
        )
        self.count_label.setToolTip(
            _tr_or("pawchive.grid.open_post_dir", "Click to open this post's download folder")
        )
        self.count_label.adjustSize()
        self.count_label.setVisible(True)

    def set_highlight(self, highlighted: bool):
        self.header.setProperty("highlight", bool(highlighted))
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)

    def _on_group_check(self, keys: set, checked: bool):
        self.select_requested.emit(set(keys), bool(checked))

    def _on_download_clicked(self):
        keys = self.selectable_keys()
        if keys:
            self.download_requested.emit(keys)

    # ---- 布局 ----
    def _refresh_inner_layout(self, width: int | None = None) -> bool:
        """只对内层流式布局调 setGeometry —— 宽度按组框内边距扣除。"""
        if width is None:
            width = self._content_width()
        margins = self.layout().contentsMargins() if self.layout() is not None else QtCore.QMargins()
        inner_width = int(width) - margins.left() - margins.right()
        target_width = max(1, inner_width - self._asset_list_width())
        if not self._inner_layout_dirty and self._last_inner_width == target_width:
            return False
        self._last_inner_width = target_width
        self._inner_layout_dirty = False
        height = max(1, self.flow_layout.heightForWidth(target_width))
        self.flow_host.setMinimumWidth(0)
        self.flow_host.setFixedHeight(height)
        self.flow_host.resize(target_width, height)
        self.flow_layout.invalidate()
        self.flow_layout.setGeometry(QtCore.QRect(0, 0, target_width, height))
        for card in self.cards.values():
            card._grid_layout_placed = True
        self.flow_host.updateGeometry()
        self._body_layout.invalidate()
        self._body_layout.activate()
        self._outer_layout.invalidate()
        self._outer_layout.activate()
        return True

    def _asset_list_width(self) -> int:
        if self.asset_list is None:
            return 0
        fixed_width = self.asset_list.minimumWidth()
        width = fixed_width if fixed_width > 0 else self.asset_list.width()
        return int(width) + 6

    def _content_width(self) -> int:
        host = self.parentWidget()
        while host is not None and not isinstance(host, QScrollArea):
            host = host.parentWidget()
        if isinstance(host, QScrollArea):
            return max(1, host.viewport().width() - 4)
        return max(1, self.width())


class PawchiveGridWidget(QFrame):
    """L2 作品网格。选择模型接 ``PawchiveSelectionController``。"""

    selection_count_changed = Signal(int)
    request_next_page = Signal()
    request_open_detail = Signal(object)  # (CardKey)，差异 D-d
    request_close = Signal()
    retry_requested = Signal()
    download_requested = Signal(object)  # (set[CardKey])，06 消费
    retry_card_requested = Signal(object)  # (CardKey)，06 消费
    #: 帖头「详情」→ (PawchivePostGroup, anchor QWidget)；tab 复用同一个 textBrowser。
    group_detail_requested = Signal(object, object)
    #: 帖头「已下载 N/M」徽标点击 → (PawchivePostGroup)。
    open_post_dir_requested = Signal(object)

    def __init__(
        self,
        *,
        card_factory: t.Optional[t.Callable[..., t.Any]] = None,
        card_metrics=None,
        preview_fetcher: t.Optional[t.Callable[..., bytes]] = None,
        preview_loader: t.Optional[PawchivePreviewLoader] = None,
        flow_layout_factory: t.Optional[t.Callable[[QWidget], t.Any]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._card_factory = card_factory or default_card_factory
        self._flow_layout_factory = flow_layout_factory
        if card_metrics is None:
            from .style import DEFAULT_PAWCHIVE_CARD_METRICS

            card_metrics = DEFAULT_PAWCHIVE_CARD_METRICS
        self.card_metrics = card_metrics
        self.state = PawchiveGridState()
        self.card_widgets: dict = {}
        self.group_boxes: dict = {}
        self._post_groups: list = []
        # 三个键集合分开（05 §2.6）：全量可选 / 全量已下载 / 选中（在 state 里）。
        self._selectable_keys: set = set()
        #: ``CardKey → published``（"YYYY-MM-DD…"）。时间范围选择用，含折叠未渲染的卡。
        self._key_published: dict = {}
        self._downloaded_keys: set = set()
        #: zoom-pattern 脏集（06 §2.4）：后台 tab 下载完成只记账，激活时 flush。
        self._downloads_dirty: set = set()
        self._urls: dict = {}
        self._layout_pending_sync: bool = False
        self._anchoring_scroll: bool = False
        self._build_ui()
        self.selection_controller = PawchiveSelectionController(self)
        self.selection_controller.selection_count_changed.connect(
            self.selection_count_changed.emit
        )
        self.selection_controller.selection_count_changed.connect(
            lambda _n: self._sync_group_checks()
        )
        if preview_loader is not None:
            self.preview_loader = preview_loader
        else:
            fetcher = preview_fetcher or _missing_fetcher
            self.preview_loader = PawchivePreviewLoader(fetcher, parent=self)
        self.preview_loader.ready.connect(self._on_preview_ready)
        self.preview_loader.failed.connect(self._on_preview_failed)
        self.preview_loader.blocked.connect(self._on_preview_blocked)
        animated = getattr(self.preview_loader, "animated", None)
        if animated is not None:
            animated.connect(self._on_preview_animated)
        self._scroll_debounce = QtCore.QTimer(self)
        self._scroll_debounce.setSingleShot(True)
        self._scroll_debounce.setInterval(PREVIEW_SCROLL_DEBOUNCE_MS)
        self._scroll_debounce.timeout.connect(self._request_visible_previews)
        # 空白区右键：与卡片同一套 FluentMonkeyPatch（qfluentwidgets RoundMenu）。
        # 不再在实例里覆写 contextMenuEvent 手取坐标 —— PySide6 的
        # QContextMenuEvent 没有 globalPosition()（2026-11-19 现场 AttributeError），
        # 统一由 _exec_menu 走 globalPos()。
        FluentMonkeyPatch.rbutton_menu_widget(
            self, lambda _event: self._build_grid_context_menu()
        )

    # ---- UI ----
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # 加载态 = 顶部悬浮进度条，不占流式布局高度（避免触底自动加载推下已加载视口）。
        self.loading_bar = IndeterminateProgressBar(self, start=False)
        self.loading_bar.setObjectName("PawchiveGridLoadingBar")
        self.loading_bar.setFixedHeight(3)
        self.loading_bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.loading_bar.setVisible(False)

        # 空 / 错态 = Fluent InfoBar（可带重试按钮），不再是一行灰字。
        self.info_host = QWidget(self)
        self.info_host.setObjectName("PawchiveGridInfoHost")
        self.info_layout = QVBoxLayout(self.info_host)
        self.info_layout.setContentsMargins(8, 0, 8, 0)
        self.info_layout.setSpacing(6)
        self.info_host.setVisible(False)
        layout.addWidget(self.info_host)
        self._info_bar = None
        #: 最近一次创建的重试按钮（探针/兼容旧引用；InfoBar 关闭后失效）。
        self.empty_retry_btn = None
        self.error_retry_btn = None

        self.scroll_area = ScrollArea(self)
        self.scroll_area.setObjectName("PawchiveGridScrollArea")
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.enableTransparentBackground()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("PawchiveGridContent")
        self.outer_layout = QVBoxLayout(self.scroll_content)
        self.outer_layout.setContentsMargins(2, 2, 2, 2)
        self.outer_layout.setSpacing(10)
        self.outer_layout.addStretch(1)
        self.scroll_area.setWidget(self.scroll_content)
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        layout.addWidget(self.scroll_area, 1)

        self.loading_overlay = QWidget(self.scroll_area.viewport())
        self.loading_overlay.setObjectName("PawchiveGridLoadingOverlay")
        self.loading_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay_layout = QVBoxLayout(self.loading_overlay)
        overlay_layout.setContentsMargins(0, 0, 0, 0)
        overlay_layout.setSpacing(10)
        overlay_layout.addStretch(1)
        self.loading_ring = IndeterminateProgressRing(self.loading_overlay, start=False)
        self.loading_ring.setFixedSize(40, 40)
        self.loading_ring.setStrokeWidth(4)
        self.loading_label = CaptionLabel(
            qtTrId("pawchive.grid.count_loading"), self.loading_overlay
        )
        overlay_layout.addWidget(self.loading_ring, 0, Qt.AlignmentFlag.AlignHCenter)
        overlay_layout.addWidget(self.loading_label, 0, Qt.AlignmentFlag.AlignHCenter)
        overlay_layout.addStretch(1)
        self.loading_overlay.hide()

    # ---- 空 / 错误态（InfoBar，不用 label） ----
    def _clear_info(self) -> None:
        bar = self._info_bar
        self._info_bar = None
        if bar is None:
            return
        try:
            self.info_layout.removeWidget(bar)
            bar.close()
        except RuntimeError:  # 已随父级销毁
            pass

    def _show_info(self, icon, text: str, *, retryable: bool = False, error: bool = False):
        self._clear_info()
        # 关键：必须用 NONE。InfoBar 是浮层控件，非 NONE 的 position 会注册进
        # InfoBarManager：manager 在 showEvent 里 installEventFilter 并强制
        # ``bar.move()``（TOP = 父控件顶部居中、y=24），与下面的 info_layout
        # 布局互相抢几何——布局把 info_host 撑到条的 sizeHint 高度，manager 又把
        # 条往下挪 24px，超出 info_host 底边的下半截被父子裁剪切掉（现场症状：
        # 「连不上站点」错误条只见半截）。NONE 不注册 manager，几何完全归布局。
        # 与宿主 _place_env_notices（env 提示条）同一类坑的同一解法。
        bar = InfoBar(
            icon,
            "",
            str(text or ""),
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.NONE,
            duration=-1,
            parent=self.info_host,
        )
        if retryable:
            retry_btn = TransparentPushButton(
                FIF.SYNC, _tr_or("pawchive.card.retry", "Retry"), bar
            )
            retry_btn.setFixedHeight(28)
            retry_btn.clicked.connect(self.retry_requested.emit)
            bar.addWidget(retry_btn)
            if error:
                self.error_retry_btn = retry_btn
            else:
                self.empty_retry_btn = retry_btn
        bar.closedSignal.connect(lambda: self.info_host.setVisible(False))
        self.info_layout.addWidget(bar)
        bar.show()
        self.info_host.setVisible(True)
        self._info_bar = bar

    def show_empty(self, text: str, *, retryable: bool = False):
        self.set_loading(False)
        self.state.error = False
        self._show_info(InfoBarIcon.INFORMATION, text, retryable=retryable)

    def show_empty_author(self):
        """S2 空作者：该作者 0 帖（``offset == 0`` 且无过滤词）。可重试 = 重发首屏。"""
        self.show_empty(
            _tr_or("pawchive.grid.empty_author", "No works for this author"),
            retryable=True,
        )

    def show_empty_filter(self):
        """S3 空过滤：过滤词非空但本地过滤后 0 条。不可重试（改过滤词即可）。"""
        self.show_empty(_tr_or("pawchive.grid.empty_filter", "No matching images"))

    def hide_empty(self):
        self.info_host.setVisible(False)

    def show_error(self, message: str):
        self.set_loading(False)
        self.state.error = True
        self._show_info(InfoBarIcon.ERROR, message, retryable=True, error=True)

    def hide_error(self):
        self.state.error = False
        self.info_host.setVisible(False)

    def _sync_loading_overlay(self) -> None:
        show_center = bool(self.state.loading) and len(self.group_boxes) == 0
        if show_center:
            self.loading_overlay.setGeometry(self.scroll_area.viewport().rect())
            self.loading_overlay.show()
            self.loading_overlay.raise_()
            if self.loading_ring.aniGroup.state() != QtCore.QAbstractAnimation.State.Running:
                self.loading_ring.start()
        else:
            self.loading_ring.stop()
            self.loading_overlay.hide()

    def _sync_loading_bar_geometry(self) -> None:
        width = max(1, self.width())
        height = self.loading_bar.height() or 3
        self.loading_bar.setGeometry(0, 0, width, height)
        if self.loading_bar.isVisible():
            self.loading_bar.raise_()

    def set_loading(self, loading: bool):
        self.state.loading = bool(loading)
        self.loading_bar.setVisible(bool(loading))
        if loading:
            self._clear_info()
            self.info_host.setVisible(False)
            self.state.error = False
            if not self.loading_bar.isStarted():
                self.loading_bar.start()
        else:
            self.loading_bar.stop()
            self.loading_bar.hide()
        self._sync_loading_bar_geometry()
        self._sync_loading_overlay()

    def set_preview_active(self, active: bool) -> None:
        """只让当前可见 tab 拉缩略图；挂起时停止派发但保留队列。"""
        self.preview_loader.set_active(bool(active))
        if active:
            self._request_visible_previews()

    # ---- 分页 ----
    def append_page(
        self,
        groups: t.Sequence[PawchivePostGroup],
        *,
        has_more: bool,
        offset: int,
    ) -> int:
        """追加一页（50 的倍数 offset）。零附件的帖不建组框（IA §5.1 / D-15）。"""
        self.hide_empty()
        self.hide_error()
        self.state.has_loaded_once = True
        self.state.has_more_results = bool(has_more)
        self.state.offset = int(offset)
        inserted = 0
        new_keys: list = []
        anchor = self._capture_scroll_anchor()
        self.scroll_content.setUpdatesEnabled(False)
        try:
            for group in groups:
                if group.is_empty:
                    continue
                if group.post_id in self.group_boxes:
                    # 重放页幂等：同帖不重建组框（防覆盖闸 ①）。
                    continue
                box = self._build_group_box(group)
                self.outer_layout.insertWidget(self.outer_layout.count() - 1, box)
                if self.scroll_content.isVisible() and box.isHidden():
                    box.show()
                self.group_boxes[group.post_id] = box
                self._post_groups.append(group)
                self._selectable_keys.update(
                    item.key for item in group.items if item.is_downloadable
                )
                # 时间范围选择需要"键 → 发布日期"；折叠未渲染的卡也要能命中，
                # 所以映射建在分页入口（全量 items），而不是渲染出来的卡上。
                for item in group.items:
                    self._key_published[item.key] = str(getattr(item, "published", "") or "")
                self.state.image_count += group.count
                inserted += 1
                new_keys.extend(
                    key
                    for key, card in box.cards.items()
                    if not getattr(card, "has_preview_pixmap", lambda: False)()
                )
        finally:
            self.scroll_content.setUpdatesEnabled(True)
        # 现盘 `post_count += len(groups)` 把零附件帖也算进去 → 改 `+= inserted`。
        self.state.post_count += inserted
        if inserted > 0:
            self._layout_pending_sync = True
        self._sync_group_checks()
        self._sync_loading_overlay()
        self._refresh_grid_layout(anchor=anchor if inserted > 0 else None)
        if new_keys:
            # 触发点 ①：首屏可见（构造期视口高度未定，showEvent 会再补一次）。
            self.preview_loader.request(new_keys, visible=self.visible_card_keys())
        return inserted

    @staticmethod
    def _group_signature(group: PawchivePostGroup) -> tuple:
        """Structural identity of a group box for in-place reuse checks."""
        return (
            str(group.post_id),
            str(group.title or ""),
            str(group.published or ""),
            int(group.collapsed_limit),
            tuple(item.key for item in group.items),
        )

    def sync_groups(
        self,
        groups: t.Sequence[PawchivePostGroup],
        *,
        has_more: bool,
        offset: int,
    ) -> int:
        """Reconcile rendered groups in place while preserving previews and caches."""
        target_groups: list[PawchivePostGroup] = []
        seen_ids: set[str] = set()
        for group in groups:
            if group.is_empty or group.post_id in seen_ids:
                continue
            seen_ids.add(group.post_id)
            target_groups.append(group)

        if [self._group_signature(g) for g in target_groups] == [
            self._group_signature(g) for g in self._post_groups
        ]:
            self.hide_error()
            if target_groups:
                self.hide_empty()
            self.state.has_loaded_once = True
            self.state.has_more_results = bool(has_more)
            self.state.offset = int(offset)
            return len(target_groups)

        target_by_id = {g.post_id: g for g in target_groups}
        reusable_pixmaps: dict[CardKey, QPixmap] = {}
        was_expanded: dict[str, bool] = {}

        for post_id, box in list(self.group_boxes.items()):
            target = target_by_id.get(post_id)
            if target is not None and self._group_signature(box.group) == self._group_signature(
                target
            ):
                continue
            if target is not None:
                was_expanded[post_id] = box.is_expanded()
                for key, card in box.cards.items():
                    if getattr(card, "has_preview_pixmap", lambda: False)():
                        reusable_pixmaps[key] = card.raw_preview_pixmap()
            self.group_boxes.pop(post_id, None)
            self.outer_layout.removeWidget(box)
            for key in list(box.cards):
                self.card_widgets.pop(key, None)
                self._urls.pop(key, None)
                self.preview_loader.forget(key)
            box.hide()
            box.setParent(None)
            box.deleteLater()

        ordered_boxes: list[PawchivePostGroupBox] = []
        for group in target_groups:
            box = self.group_boxes.get(group.post_id)
            if box is None:
                box = self._build_group_box(
                    group,
                    fallback_pixmaps=reusable_pixmaps,
                    expanded=was_expanded.get(group.post_id, False),
                )
                self.group_boxes[group.post_id] = box
            ordered_boxes.append(box)

        show_children = self.scroll_content.isVisible()
        for idx, box in enumerate(ordered_boxes):
            current_idx = self.outer_layout.indexOf(box)
            if current_idx != idx:
                if current_idx >= 0:
                    self.outer_layout.removeWidget(box)
                self.outer_layout.insertWidget(idx, box)
            if show_children and box.isHidden():
                box.show()

        self._post_groups = list(target_groups)
        self._selectable_keys = {
            item.key
            for group in target_groups
            for item in group.items
            if item.is_downloadable
        }
        self._key_published = {
            item.key: str(getattr(item, "published", "") or "")
            for group in target_groups
            for item in group.items
        }
        self.hide_error()
        if target_groups:
            self.hide_empty()
        self.state.has_loaded_once = True
        self.state.has_more_results = bool(has_more)
        self.state.offset = int(offset)
        self.state.post_count = len(target_groups)
        self.state.image_count = sum(group.count for group in target_groups)

        surviving_selected = set(self.state.selected_card_keys) & (
            self._selectable_keys - self._downloaded_keys
        )
        self.selection_controller.set_selected_keys(surviving_selected)
        self._layout_pending_sync = True
        self._sync_group_checks()
        self._sync_loading_overlay()
        self._refresh_grid_layout()

        prune = getattr(self.preview_loader, "prune_queue", None)
        if callable(prune):
            prune(self.card_widgets.keys())
        missing_keys = [
            key
            for key, card in self.card_widgets.items()
            if not getattr(card, "has_preview_pixmap", lambda: False)()
        ]
        if missing_keys:
            self.preview_loader.request(missing_keys, visible=self.visible_card_keys())
        return len(target_groups)

    def reset(self):
        for card in self.card_widgets.values():
            card.hide()
            card.setParent(None)
            card.deleteLater()
        self.card_widgets.clear()
        for box in self.group_boxes.values():
            box.hide()
            box.setParent(None)
            box.deleteLater()
        self.group_boxes.clear()
        self._layout_pending_sync = True
        self._post_groups.clear()
        self._selectable_keys.clear()
        self._key_published.clear()
        self._downloaded_keys.clear()
        self._urls.clear()
        self.state.reset()
        self.preview_loader.reset()
        if hasattr(self, "selection_controller"):
            self.selection_controller.clear()
        self._sync_loading_overlay()
        self._refresh_grid_layout()

    def clear_groups(self):
        """兼容入口：清空已加载分组并重置网格状态。"""
        self.reset()

    def _build_group_box(
        self,
        group: PawchivePostGroup,
        *,
        fallback_pixmaps: t.Optional[dict[CardKey, QPixmap]] = None,
        expanded: bool = False,
    ) -> PawchivePostGroupBox:
        box = PawchivePostGroupBox(
            group,
            card_factory=self._make_card,
            card_metrics=self.card_metrics,
            downloaded_keys=self._downloaded_keys,
            flow_layout_factory=self._flow_layout_factory,
            parent=self.scroll_content,
        )
        if expanded and box._hidden_preview_count() > 0:
            box.set_expanded(True)
        for key, card in box.cards.items():
            self._register_card(key, card, fallback_pixmaps=fallback_pixmaps)
        box.expand_toggled.connect(self._on_group_expanded)
        box.select_requested.connect(self._on_group_select_requested)
        box.download_requested.connect(self.download_requested.emit)
        box.layout_dirty.connect(self._schedule_reflow)
        box.asset_toggled.connect(self._on_asset_toggled)
        box.asset_open_requested.connect(self.request_open_detail.emit)
        box.detail_requested.connect(self.group_detail_requested.emit)
        box.open_post_dir_requested.connect(self.open_post_dir_requested.emit)
        return box

    def _schedule_reflow(self) -> None:
        """缩略图陆续到达会连续触发：合并成一次重排，避免每张图都全页抖动。

        60ms 足够把同一批解码回包并起来；用户空闲时几乎察觉不到。
        """
        timer = getattr(self, "_reflow_timer", None)
        if timer is None:
            timer = self._reflow_timer = QtCore.QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(60)
            timer.timeout.connect(self._refresh_grid_layout)
        timer.start()

    def _make_card(self, item: PawchiveCardItem, *, parent, metrics, already_downloaded=False):
        """卡片工厂调用口。**全关键字传参**（01 A-3：位置传参把 parent 绑成
        ``already_downloaded``）。

        兼容降级：06 §2.4 把工厂签名从 ``(item, parent, metrics)`` 扩成
        ``(..., *, already_downloaded=False)``；只接受旧签名的注入者（既有探针的
        stub lambda 就是这种）会 ``TypeError``。这里退回旧签名并把已下载态留给
        调用方后续 ``set_already_downloaded`` 补，而不是让整页建不出来。
        """
        try:
            return self._card_factory(
                item,
                parent=parent,
                metrics=metrics,
                already_downloaded=already_downloaded,
            )
        except TypeError:
            card = self._card_factory(item, parent=parent, metrics=metrics)
            if already_downloaded and hasattr(card, "set_already_downloaded"):
                card.set_already_downloaded(True)
            return card

    def _hydrate_card_preview(
        self,
        key: CardKey,
        card,
        *,
        fallback_pixmaps: t.Optional[dict[CardKey, QPixmap]] = None,
    ) -> bool:
        """Apply an already-cached preview pixmap synchronously if available."""
        if getattr(card, "has_preview_pixmap", lambda: False)():
            return True
        pixmap = fallback_pixmaps.get(key) if fallback_pixmaps else None
        if pixmap is None or pixmap.isNull():
            resolver = getattr(self.preview_loader, "cached_or_decoded_pixmap", None)
            if callable(resolver):
                pixmap = resolver(key)
            else:
                cached_fn = getattr(self.preview_loader, "cached_pixmap", None)
                pixmap = cached_fn(key) if callable(cached_fn) else None
        if pixmap is not None and not pixmap.isNull():
            card.set_preview_pixmap(pixmap)
            return True
        return False

    def _register_card(
        self,
        key: CardKey,
        card,
        *,
        fallback_pixmaps: t.Optional[dict[CardKey, QPixmap]] = None,
    ):
        # 防覆盖闸 ②：同帖同 path 重复的脏数据也兜住。
        if key in self.card_widgets:
            return
        self.card_widgets[key] = card
        self._urls[key] = getattr(card.post, "preview_file_url", None)
        self.preview_loader.set_url(key, self._urls[key])
        self.selection_controller.bind_card(card)
        card.open_detail_requested.connect(self.request_open_detail.emit)
        reload_signal = getattr(card, "reload_requested", None)
        if reload_signal is not None:
            reload_signal.connect(self._on_card_reload_requested)
        # 右键菜单统一由网格构造唯一的 RoundMenu（刷新 + 清空选择 + 下载）。
        # 卡片不覆写 contextMenuEvent 取坐标（QContextMenuEvent 没有
        # globalPosition()），菜单与坐标统一走 FluentMonkeyPatch。
        FluentMonkeyPatch.rbutton_menu_widget(
            card, lambda _event, _c=card: self._build_grid_context_menu(card=_c)
        )
        completed = getattr(card, "download_completed", None)
        if completed is not None:
            # 卡报"完成" → 写账本（幂等：apply_downloaded 只记新键）。
            completed.connect(lambda key, _k=key: self.apply_downloaded([_k]))
        self._hydrate_card_preview(key, card, fallback_pixmaps=fallback_pixmaps)

    def _on_group_expanded(self, post_id: str, expanded: bool):
        box = self.group_boxes.get(post_id)
        if box is None:
            return
        if expanded:
            new_keys: list = []
            for key, card in box.cards.items():
                if key not in self.card_widgets:
                    self._register_card(key, card)
                    if not getattr(card, "has_preview_pixmap", lambda: False)():
                        new_keys.append(key)
        else:
            # 收起：已渲染键退出 card_widgets（D-11 折叠态 = 12），但**键仍留在
            # 选中集与 `_selectable_keys`**（否则勾 201 张一收就只剩 12）。
            keep = set(box.cards)
            new_keys = []
            for key in [k for k in self.card_widgets if k[0] == post_id and k not in keep]:
                self.card_widgets.pop(key, None)
                self.preview_loader.forget(key)
        self._sync_group_checks()
        self._layout_pending_sync = True
        self._refresh_grid_layout()
        if expanded and new_keys:
            # 触发点 ②：展开剩余（收起不回收已加载 pixmap，缓存留给再次展开）。
            self.preview_loader.request(new_keys, visible=self.visible_card_keys())

    def _on_group_select_requested(self, keys: set, checked: bool):
        current = set(self.state.selected_card_keys)
        target = (current | keys) if checked else (current - keys)
        self.selection_controller.set_selected_keys(target)
        self._sync_group_checks()

    def _on_asset_toggled(self, key: CardKey, checked: bool):
        """右列不可预览资产：多选勾直接并进同一个选中集（下载链零改动）。"""
        current = set(self.state.selected_card_keys)
        if checked:
            current.add(key)
        else:
            current.discard(key)
        self.selection_controller.set_selected_keys(current)
        self._sync_group_checks()

    def _on_scroll_changed(self, value: int):
        if self._anchoring_scroll:
            return
        bar = self.scroll_area.verticalScrollBar()
        if (
            bar.maximum() - value < NEXT_PAGE_THRESHOLD_PX
            and not self.state.loading
            and self.state.has_more_results
        ):
            self.request_next_page.emit()
        # 触发点 ③：滚动进入视口（120ms 去抖；与触底加载共用槽但互不阻塞）。
        self._scroll_debounce.start()

    def _request_visible_previews(self):
        visible = self.visible_card_keys()
        if visible:
            self.preview_loader.request(visible, visible=visible)

    # ---- 缩略图回调 ----
    def _on_preview_ready(self, key: CardKey, pixmap: QPixmap):
        card = self.card_widgets.get(key)
        if card is None:
            return
        # 只换像素，不改几何 → 内层 FlowLayout 不重排（D-3）。
        card.set_preview_pixmap(pixmap)

    def _on_preview_animated(self, _key: CardKey, _raw: bytes):
        """动图回包：**故意不播**（瀑布流缩略图保持静态首帧，减负）。

        用户明确要求列表里的 GIF 不要动（几十张卡同时 QMovie 逐帧解码会吃满主线程）。
        首帧已由 ``_on_preview_ready`` 的 ``set_preview_pixmap`` 落位，这里保持 no-op。
        信号连接保留（``preview_loader.animated.connect``），将来要做"仅可见卡播放"
        只需在此按可见性恢复 ``card.set_preview_animation(raw)``，不用改 loader/viewer。
        大图 viewer 的 GIF 播放是独立链路，不受此处影响。
        """
        return

    def _on_preview_failed(self, key: CardKey, kind: str):
        card = self.card_widgets.get(key)
        if card is None:
            return
        if hasattr(card, "set_failed"):
            card.set_failed(True)

    def _on_card_reload_requested(self, key: CardKey):
        """右键「重新加载缩略图」：把键送回 loader 重取（含永久失败键）。"""
        reload = getattr(self.preview_loader, "reload", None)
        if callable(reload):
            reload(key)

    def _on_preview_blocked(self):
        """缩略图域 403/429：**只暂停派发，不弹任何 UI、不改卡态**。

        契约 §三.6 / 06 §2.5：403 只挂在下载提交上。缩略图域（``img.``）对 UA 不敏感，
        这里出现 403 说明是限速/风控而非链路失败；弹 infobar 会让用户以为"下载也挂了"
        （D-9b 正是要证明"缩略图正常 ≠ 链路正常"，反向同理）。暂停窗口由 loader 的
        ``_blocked_until`` 自己管，网格侧无事可做。
        """
        return

    # ---- 选择 ----
    def select_visible(self):
        """「全选本页可见」：视口内已渲染可选卡 + 可见的资产列表条目。"""
        visible = self.selection_controller.visible_selectable_keys() | self.visible_asset_keys()
        self.selection_controller.set_selected_keys(
            set(self.state.selected_card_keys) | visible
        )
        self._sync_group_checks()

    def visible_asset_keys(self) -> set:
        """视口内可见的「不可预览资产」列表条目（列表与组框相交即算可见）。"""
        viewport = self.scroll_area.viewport()
        viewport_rect = viewport.rect()
        keys: set = set()
        for box in self.group_boxes.values():
            widget = getattr(box, "asset_list", None)
            if widget is None or not widget.isVisible():
                continue
            rect = QtCore.QRect(
                widget.mapTo(viewport, QtCore.QPoint(0, 0)), widget.size()
            )
            if viewport_rect.intersects(rect):
                keys.update(box.asset_keys())
        return keys

    def select_date_range(self, start, end) -> int:
        """选中**已加载**帖子中发布日期落在 ``[start, end]`` 的图；返回新增选中数。

        没加载到范围内的帖子由宿主继续翻页后再调用一次（本方法幂等：重复调用只会
        把新来的帖子补进选择集，不会清掉用户已勾的其它卡）。

        ``start`` / ``end`` 接受 ``QDate`` 或 ``"YYYY-MM-DD"``；只比较日期前缀，
        时区与时分秒都不参与——用户选的是"哪一天"。
        """
        start_s = self._as_date_text(start)
        end_s = self._as_date_text(end)
        if not start_s or not end_s:
            return 0
        if start_s > end_s:
            start_s, end_s = end_s, start_s

        hits = {
            key
            for key in self._selectable_keys
            if start_s <= (self._key_published.get(key) or "")[:10] <= end_s
        }
        hits -= set(self._downloaded_keys)
        if not hits:
            return 0
        merged = set(self.selection_controller.selected_keys()) | hits
        self.selection_controller.set_selected_keys(merged)
        self._sync_group_checks()
        return len(hits)

    @staticmethod
    def _as_date_text(value) -> str:
        text = getattr(value, "toString", None)
        if callable(text):
            return value.toString("yyyy-MM-dd")
        return str(value or "")[:10]

    def oldest_loaded_date(self) -> str:
        """已加载帖子里最早的发布日期（"YYYY-MM-DD"）；用于判断还要不要继续翻页。"""
        dates = [text[:10] for text in self._key_published.values() if text]
        return min(dates) if dates else ""

    def select_post(self, post_id: str):
        """「全选本组」：全组可选键，**含折叠未渲染**（展开时 bind_card 回放）。"""
        box = self.group_boxes.get(post_id)
        if box is None:
            return
        self.selection_controller.set_selected_keys(box.selectable_keys())
        self._sync_group_checks()

    def clear_selection(self):
        self.selection_controller.clear()
        self._sync_group_checks()

    def selected_keys(self) -> set:
        return self.selection_controller.selected_keys()

    def selected_card_keys(self) -> set:
        """返回当前选中的全部 ``CardKey`` 集合。"""
        return self.selected_keys()

    @property
    def card_map(self) -> dict:
        """已渲染卡片映射 ``CardKey -> PawchiveCardWidget``。"""
        return self.card_widgets

    @property
    def asset_item_map(self) -> dict:
        """不可预览附件条目映射 ``CardKey -> QListWidgetItem``。"""
        items: dict = {}
        for box in self.group_boxes.values():
            items.update(box.asset_item_map)
        return items

    def apply_zoom(self, zoom_index: int):
        """按缩放档位更新网格内全部卡片与分组度量并触发可见区刷新。"""
        from .style import PAWCHIVE_CARD_METRICS, clamp_pawchive_zoom_index

        index = clamp_pawchive_zoom_index(zoom_index)
        metrics = PAWCHIVE_CARD_METRICS[index]
        self.card_metrics = metrics
        for box in self.group_boxes.values():
            box._card_metrics = metrics
            box.mark_inner_layout_dirty()
        for card in self.card_widgets.values():
            card.apply_metrics(metrics, refresh_preview=False)
        self._layout_pending_sync = True
        self._refresh_grid_layout()
        self.preview_loader.set_edge(metrics.preview_edge)
        self._request_visible_previews()

    def all_selectable_keys(self) -> set:
        """全量可选键（含折叠未渲染）。公开名，selection 不得读 `_selectable_keys`。"""
        return set(self._selectable_keys)

    def selectable_keys(self) -> set:
        """可勾的键 = 全量可选 − 已下载（06 §2.4 的 D-7 修法）。"""
        return set(self._selectable_keys) - set(self._downloaded_keys)

    def visible_card_keys(self) -> set:
        """视口内**已渲染**的卡键（缩略图可见优先 / 全选可见共用口径）。"""
        viewport = self.scroll_area.viewport()
        viewport_rect = viewport.rect()
        visible: set = set()
        for key, card in self.card_widgets.items():
            rect = QtCore.QRect(card.mapTo(viewport, QtCore.QPoint(0, 0)), card.size())
            if viewport_rect.intersects(rect):
                visible.add(key)
        return visible

    def keys_of_post(self, post_id: str) -> list:
        box = self.group_boxes.get(post_id)
        return box.all_keys() if box is not None else []

    def group_of(self, key: CardKey) -> t.Optional[PawchivePostGroup]:
        for group in self._post_groups:
            if group.post_id == key[0]:
                return group
        return None

    def card_for_key(self, key: CardKey):
        return self.card_widgets.get(key)

    @property
    def downloaded_keys(self) -> frozenset:
        """已下载键（含折叠未渲染）—— 06 的唯一真源。"""
        return frozenset(self._downloaded_keys)

    def is_downloaded(self, key: CardKey) -> bool:
        return key in self._downloaded_keys

    def downloaded_counts(self, post_id: str) -> tuple:
        """``(已下, 该帖可下载总数)`` —— 06 §2.4.1 分子/分母口径。

        分子 = ``_downloaded_keys ∩ 帖全量 items``（含折叠未渲染）；
        分母 = 可下载附件数（**不是** ``group.count``：无 URL 的附件不进分母）。
        """
        box = self.group_boxes.get(post_id)
        if box is None:
            return (0, 0)
        downloadable_total = sum(
            1 for item in box.group.items if item.is_downloadable
        )
        return (box.downloaded_count(), downloadable_total)

    def note_downloaded(self, keys: t.Iterable[CardKey]):
        """grid 侧集合写入（selection 调用）。已渲染卡置灰，未渲染键只进集合。"""
        fresh = {k for k in keys if k not in self._downloaded_keys}
        self._downloaded_keys |= fresh
        for key in fresh:
            card = self.card_widgets.get(key)
            if card is not None and hasattr(card, "set_already_downloaded"):
                card.set_already_downloaded(True)

    def apply_downloaded(self, keys: t.Iterable[CardKey]) -> int:
        """已下载回填（06 §2.4 契约名）：并入集合、灰化**已渲染**卡、剔出选中集。

        返回新命中数。折叠未渲染的键只进集合，展开时由 `_add_card` 注入
        ``already_downloaded=True`` 补灰（D-7b）。
        """
        fresh = {k for k in keys if k not in self._downloaded_keys}
        if not fresh:
            return 0
        self._downloaded_keys |= fresh
        for key in fresh:
            card = self.card_widgets.get(key)
            if card is not None:
                if hasattr(card, "set_already_downloaded"):
                    card.set_already_downloaded(True)
                self.state.selected_card_keys.discard(key)
        self._sync_group_checks()
        self.selection_controller.sync_selection_count()
        return len(fresh)

    def mark_download_dirty(self, key: CardKey):
        """zoom-pattern：后台 tab 只记账，激活时 flush（与 danbooru tab 同形）。"""
        self._downloads_dirty.add(key)

    def flush_download_dirty(self) -> int:
        dirty = set(self._downloads_dirty)
        self._downloads_dirty.clear()
        return self.apply_downloaded(dirty) if dirty else 0

    def mark_downloaded(self, keys: t.Iterable[CardKey]):
        """已下载回灌入口（06 消费）：集合 + 已渲染卡 + 选中集全集剔除。"""
        keys = list(keys)
        if not keys:
            return
        self.apply_downloaded(keys)
        self.selection_controller.mark_downloaded(keys)
        self._sync_group_checks()

    def set_card_progress(self, key: CardKey, ratio: t.Optional[float]):
        """卡级进度（06 §2.2 的 L3 绘）：ratio=None → 不定式。"""
        card = self.card_widgets.get(key)
        if card is not None and hasattr(card, "show_progress"):
            card.show_progress(ratio)
        elif card is not None and hasattr(card, "set_progress"):
            card.set_progress(ratio)

    def set_card_download_state(self, key: CardKey, state: t.Any):
        card = self.card_widgets.get(key)
        if card is not None and hasattr(card, "set_download_state"):
            card.set_download_state(state)

    def set_card_failed(self, key: CardKey, error_message: str = ""):
        card = self.card_widgets.get(key)
        if card is not None and hasattr(card, "set_failed_download"):
            card.set_failed_download(True, error_message)

    def set_active_downloads(self, keys: t.Iterable[CardKey]):
        """批量标记在途下载卡片的不定式进度环。"""
        for key in keys or ():
            self.set_card_progress(key, None)

    def set_failed_downloads(self, keys: t.Iterable[CardKey]):
        """批量标记下载失败卡片状态。"""
        for key in keys or ():
            self.set_card_failed(key)

    def active_ring_keys(self) -> list:
        """自查用：当前常驻进度环的键（06 附清单第 1 项：活动环 ≤ 在途数）。"""
        return [
            key
            for key, card in self.card_widgets.items()
            if getattr(card, "has_ring", lambda: False)()
        ]

    def _sync_group_checks(self):
        """组头两个来源分开刷（06 §2.4 / G3）：三态勾归 05，已下计数归 06。"""
        selected = set(self.state.selected_card_keys)
        for post_id, box in self.group_boxes.items():
            box.sync_group_check(selected)
            box.set_downloaded_count(*self.downloaded_counts(post_id))

    def show_grid_context_menu(self, global_pos: QtCore.QPoint, *, card=None):
        """全项目**唯一**的右键菜单工厂（qfluentwidgets RoundMenu）。

        ``card`` 非空时顶部多一项「重新加载缩略图」（仅可预览卡才有）。
        「清空选择」始终可见、无选中时 disabled —— 用户要的是"能点到它、只是
        灰着"，而不是过去那样把取消选择整个删掉。空白区右键 ``card=None``，
        仍是"清空选择 + 下载选中"。
        """
        menu = self._build_grid_context_menu(card=card)
        menu.exec(global_pos)

    def _build_grid_context_menu(self, *, card=None) -> RoundMenu:
        """构造菜单本体（不 exec）；执行入口见 :meth:`show_grid_context_menu`。

        拆出来是给 ``FluentMonkeyPatch.rbutton_menu_widget`` 用的：那边由
        ``_exec_menu`` 统一从**事件**取 ``globalPos()`` 并 exec，菜单工厂只负责
        内容。刻意不走 ``QContextMenuEvent`` 的原生坐标 API —— PySide6 的
        ``QContextMenuEvent`` 没有 ``globalPosition()``，实例里覆写
        ``contextMenuEvent`` 手写坐标的写法 2026-11-19 现场炸过一次
        （AttributeError），右键菜单一律走 monkeypatch。
        """
        menu = RoundMenu(parent=self.scroll_area)
        # 1) 刷新缩略图：仅卡片右键、且该卡确有可渲染预览时给出。
        if card is not None and getattr(card.post, "has_renderable_preview_asset", False):
            reload_action = Action(
                FIF.SYNC,
                text=_tr_or("pawchive.card.reload_preview", "Reload thumbnail"),
                triggered=lambda _c=card: _c.reload_requested.emit(_c.key()),
            )
            menu.addAction(reload_action)
        # 2) 清空选择：始终在，未选中时 disabled（不是移除）。
        clear_action = Action(
            FIF.CANCEL,
            text=_tr_or("pawchive.grid.clear_selection", "Clear"),
            triggered=self.clear_selection,
        )
        clear_action.setEnabled(self.selection_controller.selection_count() > 0)
        menu.addAction(clear_action)
        # 3) 下载选中（排除已下载）。
        selected = set(self.state.selected_card_keys) - set(self._downloaded_keys)
        if selected:
            download_action = Action(
                FIF.DOWNLOAD,
                text=_tr_or("pawchive.download.selected_count", "{count}").format(
                    count=len(selected)
                ),
                triggered=lambda keys=frozenset(selected): self.download_requested.emit(keys),
            )
            menu.addAction(download_action)
        return menu

    # ---- 布局 ----
    def _ordered_group_boxes(self) -> list[PawchivePostGroupBox]:
        ordered: list[PawchivePostGroupBox] = []
        seen: set[int] = set()
        for idx in range(self.outer_layout.count()):
            item = self.outer_layout.itemAt(idx)
            widget = item.widget() if item is not None else None
            if isinstance(widget, PawchivePostGroupBox):
                seen.add(id(widget))
                ordered.append(widget)
        for box in self.group_boxes.values():
            if id(box) not in seen:
                ordered.append(box)
        return ordered

    def _capture_scroll_anchor(self) -> tuple[t.Any, int, t.Any, int]:
        bar = self.scroll_area.verticalScrollBar()
        scroll_top = bar.value()
        if scroll_top <= bar.minimum() or not self.group_boxes:
            return (None, 0, None, 0)
        for box in self._ordered_group_boxes():
            if box.isHidden() or getattr(box, "_awaiting_outer_layout", False):
                continue
            box_top = box.y()
            box_bottom = box_top + box.height()
            if box_bottom <= scroll_top:
                continue
            box_offset = int(box_top - scroll_top)
            best_visible_card = None
            best_visible_y = None
            best_partial_card = None
            best_partial_y = None
            for card in box.cards.values():
                if card.isHidden() or not getattr(card, "_grid_layout_placed", True):
                    continue
                cy = card.mapTo(self.scroll_content, QtCore.QPoint(0, 0)).y()
                if cy >= scroll_top and (best_visible_y is None or cy < best_visible_y):
                    best_visible_y = cy
                    best_visible_card = card
                elif (
                    cy < scroll_top
                    and cy + card.height() > scroll_top
                    and (best_partial_y is None or cy < best_partial_y)
                ):
                    best_partial_y = cy
                    best_partial_card = card
            if best_visible_card is not None and best_visible_y is not None:
                return (
                    best_visible_card,
                    int(best_visible_y - scroll_top),
                    box,
                    box_offset,
                )
            if best_partial_card is not None and best_partial_y is not None:
                return (
                    best_partial_card,
                    int(best_partial_y - scroll_top),
                    box,
                    box_offset,
                )
            return (None, 0, box, box_offset)
        return (None, 0, None, 0)

    def _restore_scroll_anchor(
        self, anchor_card, card_offset: int, anchor_box, box_offset: int
    ) -> None:
        try:
            from shiboken6 import isValid as _is_valid
        except ImportError:
            def _is_valid(obj) -> bool:
                return obj is not None
        target_y = None
        if (
            anchor_card is not None
            and _is_valid(anchor_card)
            and not anchor_card.isHidden()
            and anchor_card.parentWidget() is not None
        ):
            target_y = (
                anchor_card.mapTo(self.scroll_content, QtCore.QPoint(0, 0)).y()
                - card_offset
            )
        elif (
            anchor_box is not None
            and _is_valid(anchor_box)
            and not anchor_box.isHidden()
            and anchor_box.parentWidget() is self.scroll_content
        ):
            target_y = anchor_box.y() - box_offset
        if target_y is None:
            return
        bar = self.scroll_area.verticalScrollBar()
        clamped = max(bar.minimum(), min(bar.maximum(), int(target_y)))
        if clamped == bar.value():
            return
        prev_anchoring = self._anchoring_scroll
        self._anchoring_scroll = True
        try:
            bar.setValue(clamped)
            delegate = getattr(self.scroll_area, "scrollDelagate", None)
            vbar = getattr(delegate, "vScrollBar", None)
            if vbar is not None:
                ani = getattr(vbar, "ani", None)
                if ani is not None and hasattr(ani, "stop"):
                    ani.stop()
                if hasattr(vbar, "resetValue"):
                    vbar.resetValue(clamped)
        finally:
            self._anchoring_scroll = prev_anchoring

    def _refresh_grid_layout(
        self, *, anchor: tuple[t.Any, int, t.Any, int] | None = None
    ):
        """只刷新变动的内层流式布局；重排后锚定视口可见元素，防止上下跳动。"""
        viewport = self.scroll_area.viewport()
        content_width = max(1, viewport.width() - 4)
        anchor_card, card_offset, anchor_box, box_offset = (
            anchor if anchor is not None else self._capture_scroll_anchor()
        )
        viewport.setUpdatesEnabled(False)
        self.scroll_content.setUpdatesEnabled(False)
        prev_anchoring = self._anchoring_scroll
        self._anchoring_scroll = True
        try:
            changed = False
            ordered_boxes = self._ordered_group_boxes()
            for box in ordered_boxes:
                if box._refresh_inner_layout(content_width):
                    changed = True
            if changed or self._layout_pending_sync:
                self._layout_pending_sync = False
                self.outer_layout.invalidate()
                vw = viewport.width()
                vh = viewport.height()
                if vw > 0:
                    th = max(vh, self.outer_layout.sizeHint().height())
                    self.scroll_content.resize(vw, th)
                    self.outer_layout.setGeometry(QtCore.QRect(0, 0, vw, th))
                self.outer_layout.activate()
                for box in ordered_boxes:
                    box._awaiting_outer_layout = False
                self.scroll_content.updateGeometry()
                self._restore_scroll_anchor(
                    anchor_card, card_offset, anchor_box, box_offset
                )
        finally:
            self._anchoring_scroll = prev_anchoring
            self.scroll_content.setUpdatesEnabled(True)
            viewport.setUpdatesEnabled(True)
        if self.loading_overlay.isVisible():
            self.loading_overlay.setGeometry(viewport.rect())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_loading_bar_geometry()
        self._refresh_grid_layout()
        if self.loading_overlay.isVisible():
            self.loading_overlay.setGeometry(self.scroll_area.viewport().rect())

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_loading_bar_geometry()
        self._refresh_grid_layout()
        if self.loading_overlay.isVisible():
            self.loading_overlay.setGeometry(self.scroll_area.viewport().rect())
        # 触发点 ①（补）：构造期视口高度尚未确定，append 时可见集可能为空。
        visible = self.visible_card_keys()
        if visible:
            self.preview_loader.request(visible, visible=visible)

    def apply_theme(self):
        """组头 + 三态条。卡片与拖选框由 `PawchiveGridTab.apply_theme` 一并刷。"""
        from .style import build_grid_stylesheet

        palette = self._palette()
        self.setStyleSheet(build_grid_stylesheet(palette))
        for box in self.group_boxes.values():
            box.group_check.update()
            box.expand_btn.update()
            box.count_label.update()
            if box.asset_list is not None:
                box.asset_list.viewport().update()
        self.update()

    @staticmethod
    def _palette():
        from .style import PawchiveUiPalette

        return PawchiveUiPalette.current()

    def shutdown(self):
        self._scroll_debounce.stop()
        timer = getattr(self, "_reflow_timer", None)
        if timer is not None:
            timer.stop()
        self.loading_bar.stop()
        self.loading_ring.stop()
        self.preview_loader.shutdown()


def _missing_fetcher(url: str) -> bytes:
    raise RuntimeError(f"pawchive preview fetcher is not injected: {url}")


__all__ = [
    "COLLAPSED_LIMIT",
    "PawchiveClickableCountBadge",
    "PawchiveGridState",
    "PawchiveGridWidget",
    "PawchiveGroupCheck",
    "PawchivePostGroupBox",
    "default_card_factory",
]
