import html as _html
import pathlib as p
import typing as t
from datetime import datetime

from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QGraphicsBlurEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import (
    Qt, QEvent, QSize, QUrl, Signal, QObject, QRect, QRectF, QAbstractTableModel, QModelIndex, QRunnable,
    QPropertyAnimation, QEasingCurve, QSignalBlocker, QThreadPool, QTimer, qtTrId,
)
from ui.core.timer import safe_single_shot
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QIcon, QPainter, QPainterPath, QPixmap
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    HyperlinkButton,
    IndeterminateProgressBar,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    PillPushButton,
    PrimaryPushButton,
    PrimaryToolButton,
    RoundMenu,
    SearchLineEdit,
    SingleDirectionScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TabCloseButtonDisplayMode,
    TableItemDelegate,
    TableView,
    TextEdit,
    ToggleToolButton,
    ToolButton,
    TransparentPushButton,
    TransparentToggleToolButton,
    TransparentToolButton,
    getFont,
    isDarkTheme,
    themeColor,
)

from deploy import curr_os
from core import temp_p
from core.config.qc import pawchive_cfg
from core.website.pawchive.db import AuthorQuery, PawchiveAuthor, PawchiveAuthorsDb
from core.website.pawchive import *
from ui.core.theme import theme_mgr
from ui.qfluent import MonkeyPatch as FluentMonkeyPatch
from core.core import sanitize_for_path
from ui.qfluent.components import BusyRingHost, CountBadge, CustomInfoBar
from ui.qfluent.components.in_window_dialog import InWindowModalLayer
from ui.qfluent.components.accent_tabs import AccentTabBar, TAB_STRIP_QSS_PATH, current_tab_theme_name
from ui.core.theme.qss_template import read_templated_qss_tokens
from ui.async_task import AsyncTaskManager, TaskConfig
from app.GUI.pawchive.avatar import AvatarCache, close_client, fetch_avatar_bytes, is_jpeg, to_avatar_jpeg
from app.GUI.pawchive.creator_updates import CreatorUpdateStore, extract_latest_post_info
from app.GUI.pawchive.env_probe import (
    ENV_STATE_BUSY,
    ENV_STATE_DOWN,
    ENV_STATE_READY,
    ENV_STATE_STANDBY,
    ENV_STATE_UNKNOWN,
    EnvProber,
    KIND_ARIA2,
    KIND_REDIS,
    PROBE_TIMEOUT_MS,
    aria2_last_error,
    probe_aria2,
    probe_redis,
    resolve_aria2_state,
    resolve_timeout_state,
)
from app.GUI.pawchive.tabs import PawchivePageNav, PawchiveTabsBar, _tr_or
from app.GUI.pawchive.filter_help import FilterHelpBrowser
from app.GUI.pawchive import style as pawchive_style
from core.website.pawchive import DEFAULT_PAWCHIVE_SAVE_PATH, authors_db_path
from core.website.pawchive.db import (
    DB_REASON_EMPTY,
    DB_REASON_MISSING,
    DB_REASON_NO_ROWS,
    pawchive_db_valid,
)

#: 环境提示/遮罩用到的 i18n 键字面量清单。
_PAWCHIVE_SORT_COLUMNS = ("name", "service", "updated", "favorited")
_PAWCHIVE_SERVICES = (
    ("All", ""),
    ("Fanbox", "fanbox"),
    ("Patreon", "patreon"),
    ("Fantia", "fantia"),
    ("Gumroad", "gumroad"),
    ("SubscribeStar", "subscribestar"),
    ("DLsite", "dlsite"),
    ("Boosty", "boosty"),
    ("Afdian", "afdian"),
)
_ENV_NOTICE_MARGIN = 16
_ENV_NOTICE_SPACING = 12
_PAWCHIVE_PAGE_RETRY_LIMIT = 5
_PAWCHIVE_PAGE_RETRY_BASE_MS = 700
#: 环境提示/遮罩用到的 i18n 键字面量清单（见上）。
_PAWCHIVE_ENV_I18N_KEYS = (
    "pawchive.env.aria2_down",
    "pawchive.env.redis_down",
    "pawchive.env.go_settings",
    "pawchive.env.go_settings_hint",
    "pawchive.author_db.gate_hint",
    # 列表请求超时（`_explain_list_error`）
    "pawchive.error.timeout",
    # 列表请求失败自动重试的进度提示（`_on_failed`）
    "pawchive.error.retrying",
    # 下载失败的四类人话（`_explain_download_error` 按异常分派）
    "pawchive.error.proxy_missing",
    "pawchive.error.network",
    "pawchive.error.generic",
    "pawchive.error.blocked",
)
_PAWCHIVE_WINDOW_SIZE = 384
_PAWCHIVE_FTS_TASK_ID = "pawchive_authors_fts_ensure"
_PAWCHIVE_DB_BG_REFRESH_TASK_ID = "pawchive_db_bg_refresh"
_PAWCHIVE_ARIA2_RETRY_TASK_ID = "pawchive_aria2_engine_retry"
# 作者库静默刷新阈值：本地 pawchive.db mtime 超过 7 天才在后台拉一次新库。
_PAWCHIVE_DB_REFRESH_HOURS = 168
# 遮罩消散：与 jsoneri 检查层同一套扫描算法（宽 0 → 满宽，OutCubic）。
GATE_REVEAL_MS = 500


def _download_authors_db_task(force_refresh: bool = False):
    """AsyncTask 线程体：拉取预构建作者库并落盘（返回 ReleaseAssetResult）。

    ``force_refresh=True`` 跳过缓存 TTL 直接重下（7 天静默刷新用）；下载件通过
    ``pawchive_db_valid`` 才会替换本地库，坏响应绝不覆盖可用库。
    """
    import asyncio

    from core.website.preprocess_script import ScriptEntryReleaseAsset, _ensure_data_client

    async def _run():
        client = _ensure_data_client()
        try:
            return await ScriptEntryReleaseAsset(client).ensure(force_refresh=force_refresh)
        finally:
            await client.aclose()

    return asyncio.run(_run())


class PawchiveGateLayer(QFrame):
    """pawchive 不可用时的遮罩层：模糊底 + 垂直居中 DlBtn / progressBar / infobar。

    只在 interface 内容区内覆盖（侧边栏不受影响，可自由切走）。三种态由
    :meth:`apply_state` 驱动；可用时走 ``dismiss`` 的消散动画（宽→0）。
    """

    download_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PawchiveGateLayer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        # 底：模糊当前页面快照（快照而非实时模糊——遮罩自身不能参与抓图）
        self._blur_source = QLabel(self)
        self._blur_source.setScaledContents(True)
        self._blur_source.lower()
        blur = QGraphicsBlurEffect(self._blur_source)
        blur.setBlurRadius(14)
        self._blur_source.setGraphicsEffect(blur)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 28, 30, 28)
        layout.setSpacing(12)
        layout.addStretch(1)

        self.card = QFrame(self)
        self.card.setObjectName("PawchiveGateCard")
        self.card.setMinimumWidth(340)
        self.card.setMaximumWidth(500)
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(24, 20, 24, 20)
        card_layout.setSpacing(12)

        self.dlBtn = PrimaryPushButton(FIF.DOWNLOAD, qtTrId("pawchive.author_db.download"), self.card)
        self.dlBtn.setFixedHeight(36)
        self.dlBtn.clicked.connect(self.download_requested)
        self.dlBtn.hide()
        card_layout.addWidget(self.dlBtn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.progressBar = IndeterminateProgressBar(self.card, start=False)
        self.progressBar.setFixedHeight(6)
        self.progressBar.hide()
        card_layout.addWidget(self.progressBar)

        self.infoBar = BodyLabel("", self.card)
        self.infoBar.setObjectName("PawchiveGateInfo")
        self.infoBar.setWordWrap(True)
        self.infoBar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.infoBar.hide()
        card_layout.addWidget(self.infoBar)

        layout.addWidget(self.card, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)

        self._reveal = QPropertyAnimation(self, b"geometry", self)
        self._reveal.setDuration(GATE_REVEAL_MS)
        self._reveal.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._dismiss = QPropertyAnimation(self, b"geometry", self)
        self._dismiss.setDuration(GATE_REVEAL_MS)
        self._dismiss.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._dismiss.finished.connect(self._on_dismissed)
        self.hide()

    def apply_state(self, *, message: str, show_download: bool, busy: bool):
        """``message`` 常驻提示文案；``show_download`` 决定 DlBtn；``busy`` 跑进度条。"""
        self.infoBar.setText(message)
        self.infoBar.show()
        self.dlBtn.setVisible(show_download)
        self.dlBtn.setEnabled(show_download and not busy)
        if busy:
            self.progressBar.show()
            if not self.progressBar.isStarted():
                self.progressBar.start()
        else:
            self.progressBar.stop()
            self.progressBar.hide()

    def reveal(self, rect):
        """扫入：抓页面快照做模糊底，再宽 0 → 满宽（与 jsoneri 检查层同算法）。

        快照抓取内聚在此：先确保自身不可见（否则会抓到上一帧的遮罩），
        抓完再进入扫入动画，调用方无需关心顺序。
        """
        self.hide()
        self._blur_source.setPixmap(self.parent().grab())
        self._reveal.stop()
        self._dismiss.stop()
        self.raise_()
        self.show()
        start = QRect(rect.x(), rect.y(), 0, rect.height())
        self.setGeometry(start)
        self._reveal.setStartValue(start)
        self._reveal.setEndValue(rect)
        self._reveal.start()

    def dismiss(self, rect):
        """消散：满宽 → 宽 0，结束后隐藏（用独立动画对象，不与 reveal 抢 finished）。"""
        self._reveal.stop()
        self._dismiss.stop()
        self._dismiss.setStartValue(QRect(rect.x(), rect.y(), rect.width(), rect.height()))
        self._dismiss.setEndValue(QRect(rect.x(), rect.y(), 0, rect.height()))
        self._dismiss.start()

    def _on_dismissed(self):
        # 动画结束后归位，避免下次 reveal 从 0 宽开始错位。
        self.hide()
        self.setGeometry(0, 0, self.parent().width(), self.parent().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._blur_source.setGeometry(0, 0, self.width(), self.height())


def _parse_pawchive_filter_rules(raw_text: str):
    """Parse YAML filter rules via core parser, returning ``(rules, error)``."""
    try:
        from core.website.pawchive.filter_rules import parse_filter_rules
    except ImportError:
        return None, None
    result = parse_filter_rules(raw_text)
    return getattr(result, "rules", None), getattr(result, "error", None)


class FilterRulesDialog(InWindowModalLayer):
    """In-window Fluent filter-rule editor with an embedded Markdown rules guide.

    Uses ``InWindowModalLayer`` (pure ``QWidget`` scrim, no ``QDialog.exec()``
    or ``Qt.Popup``) so switching apps, opening Ditto/clipboard managers, or
    using right-click copy/paste menus never auto-dismisses unsaved YAML rules
    and native sibling HWNDs can never deadlock input.
    """

    def __init__(self, parent, *, on_saved: t.Callable[[], None] | None = None):
        super().__init__(parent)
        self._on_saved = on_saved
        self.setClosableOnMaskClicked(False)

        width = max(520, min(680, int(parent.width() * 0.62)))
        self.widget.setFixedWidth(width)

        self.viewLayout.setContentsMargins(20, 16, 20, 12)
        self.viewLayout.setSpacing(8)
        self.buttonGroup.setFixedHeight(58)
        self.buttonLayout.setContentsMargins(20, 12, 20, 12)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)
        self.titleLabel = SubtitleLabel(qtTrId("pawchive.filter.title"), self)
        self.closeBtn = TransparentToolButton(FIF.CLOSE, self)
        self.closeBtn.clicked.connect(self.reject)
        header_row.addWidget(self.titleLabel, 1)
        header_row.addWidget(self.closeBtn, 0, Qt.AlignTop)

        self.textEdit = TextEdit(self)
        self.textEdit.setMinimumHeight(108)
        self.textEdit.setMaximumHeight(136)
        self.textEdit.setPlaceholderText(qtTrId("pawchive.filter.rules_hint"))
        self.textEdit.setPlainText(pawchive_cfg.filterText.value)

        self.errorLabel = CaptionLabel("", self)
        self.errorLabel.setWordWrap(True)
        self.errorLabel.setTextColor("#C42B1C", "#FF6B6B")
        self.errorLabel.hide()

        self.helpBrowser = FilterHelpBrowser(self)
        self.helpBrowser.set_markdown_content(qtTrId("pawchive.filter.help_markdown"))
        max_help_h = min(400, max(220, parent.height() - 280))
        self.helpBrowser.fit_height(width - 40, max_height=max_help_h)
        self.helpBrowser.hide()

        self.viewLayout.addLayout(header_row)
        self.viewLayout.addWidget(self.textEdit)
        self.viewLayout.addWidget(self.errorLabel)
        self.viewLayout.addWidget(self.helpBrowser)

        self.yesButton.setIcon(FIF.SAVE)
        self.yesButton.setText(qtTrId("common.action.ok"))
        self.yesButton.setAutoDefault(False)
        self.yesButton.setDefault(False)
        self.cancelButton.setAutoDefault(False)
        self.cancelButton.setDefault(False)
        self.cancelButton.hide()

        self.helpBtn = TransparentPushButton(
            FIF.HELP,
            qtTrId("pawchive.filter.view_example"),
            self.buttonGroup,
        )
        self.helpBtn.setAutoDefault(False)
        self.helpBtn.setDefault(False)
        self.helpBtn.clicked.connect(self.toggle_help)
        self.buttonLayout.insertWidget(0, self.helpBtn, 0, Qt.AlignVCenter)
        primary_index = self.buttonLayout.indexOf(self.yesButton)
        self.buttonLayout.setStretch(primary_index, 0)
        self.buttonLayout.insertStretch(primary_index, 1)

        self.set_initial_focus_target(self.textEdit)
        self.textEdit.setFocus()

    def toggle_help(self):
        """Toggle the embedded Markdown filter-rule guide panel."""
        expanded = self.helpBrowser.isHidden()
        self.helpBrowser.setVisible(expanded)
        self.helpBtn.setText(
            qtTrId("pawchive.filter.hide_example")
            if expanded
            else qtTrId("pawchive.filter.view_example")
        )
        self.widget.adjustSize()

    def validate(self) -> bool:
        """Validate and persist edited filter rules before closing the dialog."""
        raw_text = self.textEdit.toPlainText()
        _, error = _parse_pawchive_filter_rules(raw_text)
        if error:
            template = qtTrId("pawchive.filter.invalid_rule")
            if template == "pawchive.filter.invalid_rule":
                template = "Invalid filter rule: {error}"
            self.errorLabel.setText(template.format(error=error))
            self.errorLabel.show()
            self.widget.adjustSize()
            return False
        self.errorLabel.clear()
        self.errorLabel.hide()
        self.widget.adjustSize()
        pawchive_cfg.filterText.value = raw_text
        pawchive_cfg.save()
        if self._on_saved is not None:
            self._on_saved()
        return True


class _TableQueryTask(QRunnable):
    """一次表模型 SQL（count / 一窗 fetch）。**只读 DB，不碰模型成员**。

    必须异步：这些查询在 sort()/apply_filter()/滚动取窗时被主线程直接调用，
    大库上耗时数百毫秒，就是"打开作者表卡一下、搜索框每敲一个字卡两秒"的来源。
    PawchiveAuthorsDb 每次查询自建连接（closing(self._connect())），工作线程并发读安全。
    """

    def __init__(self, owner: "VirtualPawchiveTableModel", generation: int, kind: str, func):
        super().__init__()
        self._owner = owner
        self._generation = generation
        self._kind = kind
        self._func = func
        self.setAutoDelete(True)

    def run(self):
        try:
            result = self._func()
        except Exception:  # noqa: BLE001 - 查库失败按空结果处理，不炸表
            result = None
        try:
            self._owner._query_done.emit(self._generation, self._kind, result)
        except RuntimeError:
            # 模型/窗已销毁（关作者表）：结果无意义，丢弃。
            pass


class VirtualPawchiveTableModel(QAbstractTableModel):
    """SQL-backed Pawchive table model: count + window cache, no full load_all.

    **所有 SQL 都在工作线程**（见 ``_TableQueryTask``），``data()`` / ``rowCount()``
    只读内存里的 count 与窗口缓存，永不阻塞界面线程。
    """

    #: 内部：worker → 主线程（跨线程自动排队）。
    _query_done = Signal(int, str, object)
    row_count_changed = Signal(int)
    unread_favorites_count_changed = Signal(int)
    sort_changed = Signal(str, bool)

    def __init__(
        self,
        authors_db: PawchiveAuthorsDb,
        *,
        unread_checker: t.Callable[[PawchiveAuthor], bool] | None = None,
    ):
        super().__init__()
        self.authors_db = authors_db
        self._unread_checker = unread_checker
        self.headers = [qtTrId("pawchive.table.column.author"), qtTrId("pawchive.table.column.platform"), qtTrId("pawchive.table.column.updated"), qtTrId("pawchive.table.column.favorites")]
        self.favorite_headers = [qtTrId("pawchive.table.column.avatar"), qtTrId("pawchive.table.column.author"), qtTrId("pawchive.table.column.platform"), qtTrId("pawchive.table.column.updated"), qtTrId("pawchive.table.column.favorites")]
        self.current_row_author = None
        self.favorites_only_mode = False
        self._unread_only = False
        self._all_favorite_ids: tuple[str, ...] | None = None
        self._unread_favorites_count = 0
        self._query = AuthorQuery()
        self._row_count = 0
        self._window_offset = 0
        self._window_authors: list[PawchiveAuthor] = []
        #: 在飞的窗口请求 ``(offset, limit)``；同窗重复请求靠它去重（滚动会连发 data()）。
        self._window_pending: t.Optional[t.Tuple[int, int]] = None
        #: 查询代次：每次换 query 自增，旧代结果回来直接丢（否则快速改过滤会错位）。
        self._generation = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)  # 单连接串行：SQLite 并发读无收益，只增抖动
        self._query_done.connect(self._on_query_done, Qt.ConnectionType.QueuedConnection)
        self._reload_count()

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return self._row_count

    def columnCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return 5 if self.favorites_only_mode else 4

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() < 0 or index.row() >= self._row_count:
            return None

        author = self._author_at_row(index.row())
        if author is None:
            # 窗口还没回来：只登记取窗，**不阻塞**；到货后发 dataChanged 重绘。
            self._schedule_window(index.row())
            return None
        col = index.column()

        if self.favorites_only_mode:
            if col == 0:
                return None
            col -= 1

        if role == Qt.DisplayRole:
            if col == 0:
                return author.name
            if col == 1:
                return author.service
            if col == 2:
                return datetime.fromtimestamp(author.updated).strftime(r'%Y-%m-%d')
            if col == 3:
                return str(author.favorited)
        elif role == Qt.UserRole:
            if col == 2:
                return author.updated
            if col == 3:
                return author.favorited
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            headers = self.favorite_headers if self.favorites_only_mode else self.headers
            if 0 <= section < len(headers):
                return headers[section]
        return None

    def sort(self, column, order):
        logical_column = column
        if self.favorites_only_mode:
            if column == 0:
                return
            logical_column = column - 1
        if logical_column < 0 or logical_column >= len(_PAWCHIVE_SORT_COLUMNS):
            return
        sort_column = _PAWCHIVE_SORT_COLUMNS[logical_column]
        sort_desc = order == Qt.DescendingOrder
        self.set_sort_order(sort_column, sort_desc)

    def set_sort_order(self, sort_column: str, sort_desc: bool) -> None:
        if sort_column not in _PAWCHIVE_SORT_COLUMNS:
            return
        sort_desc = bool(sort_desc)
        if self._query.sort_column == sort_column and self._query.sort_desc == sort_desc:
            return
        self._query = AuthorQuery(
            text=self._query.text,
            service=self._query.service,
            favorite_ids=self._query.favorite_ids,
            sort_column=sort_column,
            sort_desc=sort_desc,
        )
        self.sort_changed.emit(sort_column, sort_desc)
        self._reload_count(reset_window=True)

    @property
    def unread_only(self) -> bool:
        return self._unread_only

    @property
    def unread_favorites_count(self) -> int:
        return self._unread_favorites_count

    def set_unread_only(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._unread_only:
            return
        self._unread_only = enabled
        if self.favorites_only_mode:
            self._reload_count(reset_window=True)

    def apply_filter(self, filter_text: str):
        text = (filter_text or "").strip()
        if text == self._query.text:
            return
        self._query = AuthorQuery(
            text=text,
            service=self._query.service,
            favorite_ids=self._query.favorite_ids,
            sort_column=self._query.sort_column,
            sort_desc=self._query.sort_desc,
        )
        self._reload_count(reset_window=True)

    def apply_service(self, service: str):
        cleaned = (service or "").strip().lower()
        if cleaned == self._query.service:
            return
        self._query = AuthorQuery(
            text=self._query.text,
            service=cleaned,
            favorite_ids=self._query.favorite_ids,
            sort_column=self._query.sort_column,
            sort_desc=self._query.sort_desc,
        )
        self._reload_count(reset_window=True)

    def current_query(self) -> AuthorQuery:
        return self._query

    def get_author_at_row(self, row: int) -> PawchiveAuthor | None:
        """同步取作者（右键/双击/头像同步用）。

        窗口没就绪时返回 ``None`` 并登记取窗 —— 调用方本来就按"取不到"处理，
        这里不为了拿一行去查库。
        """
        author = self._author_at_row(row)
        if author is None:
            self._schedule_window(row)
        return author

    def _author_at_row(self, row: int) -> PawchiveAuthor | None:
        """纯内存查：命中窗口返回作者，否则 ``None``（绝不触发 SQL）。"""
        if row < 0 or row >= self._row_count:
            return None
        window_index = row - self._window_offset
        if window_index < 0 or window_index >= len(self._window_authors):
            return None
        return self._window_authors[window_index]

    def show_favorites_only(self, favorite_ids, *, unread_only: bool | None = None):
        favorite_tuple = tuple(str(item) for item in favorite_ids)
        self.favorites_only_mode = True
        self._all_favorite_ids = favorite_tuple
        if unread_only is not None:
            self._unread_only = bool(unread_only)
        self._query = AuthorQuery(
            text=self._query.text,
            service=self._query.service,
            favorite_ids=favorite_tuple,
            sort_column=self._query.sort_column,
            sort_desc=self._query.sort_desc,
        )
        self._reload_count(reset_window=True)

    def show_all_authors(self):
        self.favorites_only_mode = False
        self._all_favorite_ids = None
        self._unread_favorites_count = 0
        self._query = AuthorQuery(
            text=self._query.text,
            service=self._query.service,
            favorite_ids=None,
            sort_column=self._query.sort_column,
            sort_desc=self._query.sort_desc,
        )
        self._reload_count(reset_window=True)

    def refresh_unread_summary(self) -> None:
        """Recompute unread favorites count in worker thread without resetting the view."""
        if not self.favorites_only_mode or self._all_favorite_ids is None or self._unread_checker is None:
            return
        generation = self._generation
        all_fav_ids = self._all_favorite_ids
        checker = self._unread_checker

        def _count_unread():
            fav_authors = self.authors_db.fetch_by_ids(all_fav_ids)
            return sum(1 for a in fav_authors if checker(a))

        self._pool.start(_TableQueryTask(self, generation, "unread_count", _count_unread))

    def _reload_count(self, *, reset_window: bool = False):
        """换查询：先清空（立刻可见的"重算中"），count 在 worker 里跑。

        清空会让表短暂空白 —— 这是有意的：另一条路是主线程等 514ms~1.9s 的
        ``COUNT(*)``，那才是用户抱怨的卡顿。
        """
        self._generation += 1
        generation = self._generation
        if reset_window:
            self._window_offset = 0
            self._window_authors = []
            self._window_pending = None
        self.beginResetModel()
        self._row_count = 0
        self.endResetModel()
        query = self._query
        favorites_mode = self.favorites_only_mode
        all_fav_ids = self._all_favorite_ids
        unread_only = self._unread_only
        checker = self._unread_checker

        def _run_count():
            if favorites_mode and all_fav_ids is not None and checker is not None:
                fav_authors = self.authors_db.fetch_by_ids(all_fav_ids)
                unread_ids = tuple(a.id for a in fav_authors if checker(a))
                effective_ids = unread_ids if unread_only else all_fav_ids
                effective_query = AuthorQuery(
                    text=query.text,
                    service=query.service,
                    favorite_ids=effective_ids,
                    sort_column=query.sort_column,
                    sort_desc=query.sort_desc,
                )
                return (self.authors_db.count(effective_query), effective_ids, len(unread_ids))
            return (self.authors_db.count(query), None, 0)

        self._pool.start(_TableQueryTask(self, generation, "count", _run_count))

    def _schedule_window(self, focus_row: int):
        """登记取窗（幂等）：同一窗在飞时不重复排队。"""
        if focus_row < 0 or focus_row >= self._row_count:
            return
        if self._author_at_row(focus_row) is not None:
            return
        if self._window_pending is not None:
            # 已有窗口在飞就不再排队：``data()`` 在滚动时会对每个可见格调一次，
            # 逐行发起会把线程池灌满旧窗口。在飞窗口回来会发 dataChanged，
            # 视图重绘时会带着最新行号再请求一次，缺口自己补上。
            return
        half_window = _PAWCHIVE_WINDOW_SIZE // 2
        offset = max(0, focus_row - half_window)
        self._window_pending = (offset, _PAWCHIVE_WINDOW_SIZE)
        query = self._query
        generation = self._generation
        limit = _PAWCHIVE_WINDOW_SIZE
        # 带回 offset：worker 回来时主线程的 ``_window_offset`` 可能已被别的请求改过，
        # 用发送时的 offset 定位才不会把 A 窗的数据贴到 B 窗位置上。
        self._pool.start(
            _TableQueryTask(
                self,
                generation,
                "window",
                lambda q=query, o=offset, n=limit: (
                    o,
                    self.authors_db.fetch(q, offset=o, limit=n),
                ),
            )
        )

    def _on_query_done(self, generation: int, kind: str, result):
        if generation != self._generation:
            return  # 过期代次：用户已经改了过滤/排序，旧结果不许覆盖
        if kind == "unread_count":
            unread_total = int(result or 0)
            self._unread_favorites_count = unread_total
            self.unread_favorites_count_changed.emit(unread_total)
            return
        if kind == "count":
            if isinstance(result, tuple) and len(result) == 3:
                count, effective_fav_ids, unread_total = int(result[0] or 0), result[1], int(result[2] or 0)
            else:
                count, effective_fav_ids, unread_total = int(result or 0), None, 0
            if self.favorites_only_mode and effective_fav_ids is not None:
                self._query = AuthorQuery(
                    text=self._query.text,
                    service=self._query.service,
                    favorite_ids=tuple(effective_fav_ids),
                    sort_column=self._query.sort_column,
                    sort_desc=self._query.sort_desc,
                )
            self._unread_favorites_count = unread_total if self.favorites_only_mode else 0
            self.beginResetModel()
            self._row_count = count
            self._window_offset = 0
            self._window_authors = []
            self._window_pending = None
            self.endResetModel()
            self.row_count_changed.emit(count)
            if self.favorites_only_mode:
                self.unread_favorites_count_changed.emit(self._unread_favorites_count)
            return
        self._window_pending = None
        payload = result or ()
        if len(payload) != 2:
            return
        offset, authors = int(payload[0]), list(payload[1] or ())
        if not authors:
            return
        self._window_offset = offset
        self._window_authors = authors
        last_col = self.columnCount() - 1
        top = self.index(offset, 0)
        bottom = self.index(min(self._row_count - 1, offset + len(authors) - 1), last_col)
        if top.isValid() and bottom.isValid():
            self.dataChanged.emit(top, bottom)


class _ServiceChipGroup(QWidget):
    """Horizontal exclusive platform filter pill bar."""

    service_changed = Signal(str)

    def __init__(self, services: tuple[tuple[str, str], ...], parent=None):
        super().__init__(parent)
        self._buttons: dict[str, PillPushButton] = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(6)
        for label, service_value in services:
            btn = PillPushButton(label, self)
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.clicked.connect(lambda _c=False, svc=service_value: self.service_changed.emit(svc))
            self.group.addButton(btn)
            lay.addWidget(btn)
            self._buttons[service_value] = btn
        if "" in self._buttons:
            self._buttons[""].setChecked(True)
        self.adjustSize()

    @property
    def current(self) -> str:
        for svc, btn in self._buttons.items():
            if btn.isChecked():
                return svc
        return ""

    def current_label(self) -> str:
        for btn in self._buttons.values():
            if btn.isChecked():
                return btn.text()
        return "All"


class _PawchiveAvatarDelegate(TableItemDelegate):
    """Paint circular creator avatars and subtle unread indicators inside favorites table cells."""

    def __init__(self, table: TableView, owner: "PawchiveTableView"):
        super().__init__(table)
        self._owner = owner

    @staticmethod
    def _new_badge_text() -> str:
        text = qtTrId("pawchive_ux.favorites.new_badge")
        return "NEW" if text == "pawchive_ux.favorites.new_badge" else text

    def _new_badge_width(self) -> int:
        font = getFont(10)
        font.setBold(True)
        fm = QFontMetrics(font)
        return max(26, fm.horizontalAdvance(self._new_badge_text()) + 12)

    def initStyleOption(self, option, index: QModelIndex):
        super().initStyleOption(option, index)
        if not self._owner.virtual_model.favorites_only_mode or index.column() != 1:
            return
        author = self._owner.virtual_model.get_author_at_row(index.row())
        if author is None or not self._owner.is_author_unread(author):
            return
        reserve = self._new_badge_width() + 24
        avail = option.rect.width() - reserve
        if avail > 20 and option.text:
            fm = QFontMetrics(option.font)
            option.text = fm.elidedText(option.text, Qt.TextElideMode.ElideRight, avail)

    def paint(self, painter: QPainter, option, index: QModelIndex):
        super().paint(painter, option, index)
        if not self._owner.virtual_model.favorites_only_mode:
            return
        col = index.column()
        if col not in (0, 1):
            return
        author = self._owner.virtual_model.get_author_at_row(index.row())
        if author is None:
            return
        unread = self._owner.is_author_unread(author)
        if col == 0:
            self._paint_avatar(painter, option, author, unread=unread)
        elif col == 1 and unread:
            self._paint_new_badge(painter, option)

    def _paint_avatar(self, painter: QPainter, option, author: PawchiveAuthor, *, unread: bool):
        size = self._owner._avatar_size
        cell = option.rect.adjusted(6, 0, 0, 0)
        x = cell.x() + (cell.width() - size) / 2.0
        y = cell.y() + (cell.height() - size) / 2.0
        circle = QRectF(x, y, float(size), float(size))
        pixmap = self._owner.resolve_avatar_pixmap(author)

        painter.save()
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        if pixmap is not None and not pixmap.isNull():
            path = QPainterPath()
            path.addEllipse(circle)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setClipPath(path)
            painter.drawPixmap(circle.toRect(), pixmap)
            painter.setClipping(False)
        else:
            dark = isDarkTheme()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 50) if dark else QColor(0, 0, 0, 50))
            painter.drawEllipse(circle)
            initial = (author.name[:1] if author.name else "?").upper()
            painter.setFont(getFont(max(12, size // 2)))
            painter.setPen(Qt.GlobalColor.white if dark else Qt.GlobalColor.black)
            painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, initial)

        if unread:
            dark = isDarkTheme()
            halo = QColor("#18181b") if dark else QColor("#fafaf9")
            dot_color = themeColor()
            dot_r = 4.0
            dot_cx = circle.right() - 2.0
            dot_cy = circle.top() + 3.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(dot_cx - dot_r - 1.5, dot_cy - dot_r - 1.5, (dot_r + 1.5) * 2, (dot_r + 1.5) * 2))
            painter.setBrush(dot_color)
            painter.drawEllipse(QRectF(dot_cx - dot_r, dot_cy - dot_r, dot_r * 2, dot_r * 2))
        painter.restore()

    def _paint_new_badge(self, painter: QPainter, option):
        text = self._new_badge_text()
        badge_w = self._new_badge_width()
        badge_h = 18
        if option.rect.width() < badge_w + 28:
            return
        bx = option.rect.right() - badge_w - 10
        by = option.rect.y() + (option.rect.height() - badge_h) / 2.0
        rect = QRectF(bx, by, float(badge_w), float(badge_h))

        dark = isDarkTheme()
        accent = themeColor()
        fill = QColor(accent)
        fill.setAlpha(58 if dark else 34)
        border = QColor(accent)
        border.setAlpha(150 if dark else 115)
        fg = QColor("#f4f4f5") if dark else accent.darker(125)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(fill)
        painter.setPen(border)
        painter.drawRoundedRect(rect, badge_h / 2.0, badge_h / 2.0)
        font = getFont(10)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class _Aria2StatusPill(QFrame):
    """Subtle compact Aria2 environment status capsule inside ``title_block``.

    Separates normal lazy standby (``ENV_STATE_STANDBY``, calm neutral slate),
    active lock-held/starting (``ENV_STATE_BUSY``, animated micro progress ring),
    ready (``ENV_STATE_READY``, ``#22C55E`` green dot), and genuine engine error
    (``ENV_STATE_DOWN``, red error dot). Clickable in all visible states to jump
    to AriaNg download queue (or retry starting Aria2 when ``ENV_STATE_DOWN``).
    Hidden in ``ENV_STATE_UNKNOWN`` so initial load never flashes noise.
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PawchiveAria2StatusPill")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(26)
        self._state = ENV_STATE_UNKNOWN

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 10, 3)
        lay.setSpacing(6)

        self._spinner = IndeterminateProgressRing(self, start=False)
        self._spinner.setObjectName("PawchiveAria2Spinner")
        self._spinner.setFixedSize(14, 14)
        self._spinner.setStrokeWidth(2)
        self._spinner.hide()

        self._dot = QLabel(self)
        self._dot.setObjectName("PawchiveAria2Dot")
        self._dot.setFixedSize(8, 8)
        self._dot.hide()

        self._label = CaptionLabel("", self)
        self._label.setObjectName("PawchiveAria2Label")

        lay.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.hide()

    @property
    def state(self) -> str:
        return self._state

    @property
    def text(self) -> str:
        return self._label.text()

    def is_animating(self) -> bool:
        return (
            self._state == ENV_STATE_BUSY
            and self._spinner.isVisibleTo(self)
            and self._spinner.aniGroup.state() == self._spinner.aniGroup.State.Running
        )

    def stop(self) -> None:
        self._spinner.stop()

    def set_state(self, state: str) -> None:
        self._state = state
        if state == ENV_STATE_UNKNOWN:
            self._spinner.stop()
            self._spinner.hide()
            self._dot.hide()
            self._label.setText("")
            self.setToolTip("")
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.hide()
            return
        if state == ENV_STATE_BUSY:
            self._dot.hide()
            self._spinner.show()
            self._spinner.start()
            self._label.setText(qtTrId("pawchive_ux.env.aria2_busy"))
            self.setToolTip(qtTrId("pawchive_ux.env.aria2_busy_hint"))
        elif state == ENV_STATE_STANDBY:
            self._spinner.stop()
            self._spinner.hide()
            self._dot.show()
            self._label.setText(qtTrId("pawchive_ux.env.aria2_standby"))
            self.setToolTip(qtTrId("pawchive_ux.env.aria2_standby_hint"))
        elif state == ENV_STATE_READY:
            self._spinner.stop()
            self._spinner.hide()
            self._dot.show()
            self._label.setText(qtTrId("pawchive_ux.env.aria2_ready"))
            self.setToolTip(qtTrId("pawchive_ux.env.aria2_ready_hint"))
        else:
            self._spinner.stop()
            self._spinner.hide()
            self._dot.show()
            self._label.setText(qtTrId("pawchive_ux.env.aria2_not_ready"))
            self.setToolTip(qtTrId("pawchive_ux.env.aria2_down_hint"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_theme()
        self.show()
        self.adjustSize()

    def apply_theme(self) -> None:
        dark = isDarkTheme()
        if self._state == ENV_STATE_BUSY:
            bg = "rgba(56, 189, 248, 0.14)" if dark else "rgba(14, 116, 144, 0.10)"
            hover_bg = "rgba(56, 189, 248, 0.22)" if dark else "rgba(14, 116, 144, 0.17)"
            border = "rgba(56, 189, 248, 0.34)" if dark else "rgba(14, 116, 144, 0.28)"
            fg = "#7dd3fc" if dark else "#0e7490"
            ring_light, ring_dark = "#0284c7", "#38bdf8"
            dot_color = ring_dark if dark else ring_light
            self._spinner.setCustomBarColor(ring_light, ring_dark)
        elif self._state == ENV_STATE_STANDBY:
            bg = "rgba(148, 163, 184, 0.14)" if dark else "rgba(100, 116, 139, 0.10)"
            hover_bg = "rgba(148, 163, 184, 0.22)" if dark else "rgba(100, 116, 139, 0.17)"
            border = "rgba(148, 163, 184, 0.34)" if dark else "rgba(100, 116, 139, 0.28)"
            fg = "#cbd5e1" if dark else "#475569"
            dot_color = "#94a3b8" if dark else "#64748b"
        elif self._state == ENV_STATE_READY:
            bg = "rgba(34, 197, 94, 0.14)" if dark else "rgba(22, 163, 74, 0.10)"
            hover_bg = "rgba(34, 197, 94, 0.22)" if dark else "rgba(22, 163, 74, 0.17)"
            border = "rgba(34, 197, 94, 0.34)" if dark else "rgba(22, 163, 74, 0.28)"
            fg = "#86efac" if dark else "#15803d"
            dot_color = "#22C55E"
        else:
            bg = "rgba(239, 68, 68, 0.16)" if dark else "rgba(220, 38, 38, 0.10)"
            hover_bg = "rgba(239, 68, 68, 0.24)" if dark else "rgba(220, 38, 38, 0.16)"
            border = "rgba(248, 113, 113, 0.42)" if dark else "rgba(220, 38, 38, 0.32)"
            fg = "#fca5a5" if dark else "#b91c1c"
            dot_color = "#ef4444" if dark else "#dc2626"

        self.setStyleSheet(
            f"QFrame#PawchiveAria2StatusPill {{"
            f" background: {bg};"
            f" border: 1px solid {border};"
            f" border-radius: 13px;"
            f"}}"
            f" QFrame#PawchiveAria2StatusPill:hover {{"
            f" background: {hover_bg};"
            f"}}"
            f" QLabel#PawchiveAria2Label {{"
            f" color: {fg};"
            f" background: transparent;"
            f" font-weight: 600;"
            f"}}"
        )
        self._dot.setStyleSheet(
            f"QLabel#PawchiveAria2Dot {{ background: {dot_color}; border-radius: 4px; }}"
        )

    def mouseReleaseEvent(self, event) -> None:
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        if (
            self._state != ENV_STATE_UNKNOWN
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(pos)
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PawchiveTableView(QFrame):
    """Inline L1 Pawchive author browser with search card, platform pills and virtual table."""

    closed = Signal()

    def __init__(
        self,
        authors_db: PawchiveAuthorsDb,
        parent,
        *,
        update_store: CreatorUpdateStore | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("PawchiveAuthorsBrowser")
        self.interface = parent
        self.authors_db = authors_db
        self._update_store = update_store if update_store is not None else CreatorUpdateStore()
        self._pre_recent_sort: tuple[str, bool] = ("favorited", True)
        self._table_initialized = False

        self._avatar_size = 32
        self._avatar_col_width = 52
        self._avatar_row_height = 42
        self._avatar_task_mgr = AsyncTaskManager(self)
        self._avatar_cache = AvatarCache(temp_p.joinpath("pawchive_avatars.pkl"), accept=is_jpeg)
        self._avatar_cache.load()
        self._avatar_pixmaps: t.Dict[str, QPixmap] = {}
        self._avatar_pending: t.List[PawchiveAuthor] = []
        self._avatar_pending_keys: set[str] = set()
        self._avatar_failed: set[str] = set()
        self._avatar_max_concurrent = 12
        self._avatar_max_attempts = 2
        self._avatar_attempts: t.Dict[str, int] = {}
        self._avatar_save_timer = QTimer(self)
        self._avatar_save_timer.setSingleShot(True)
        self._avatar_save_timer.timeout.connect(self._avatar_cache.save)
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(250)
        self._search_debounce.timeout.connect(self._apply_pending_search)
        self._pending_search_text = ""

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(8)

        self.virtual_model = VirtualPawchiveTableModel(
            authors_db,
            unread_checker=self.is_author_unread,
        )
        self.virtual_model.row_count_changed.connect(self._on_row_count_changed)
        self.virtual_model.unread_favorites_count_changed.connect(self._on_unread_count_changed)

        self.set_table()
        self.setupUi()
        self.virtual_model.sort_changed.connect(self._on_model_sort_changed)

    def setupUi(self):
        self.query_frame = QFrame(self)
        self.query_frame.setObjectName("PawchiveSearchQueryGroup")
        query_row = QHBoxLayout(self.query_frame)
        query_row.setContentsMargins(12, 10, 12, 10)
        query_row.setSpacing(8)

        self.searchEdit = SearchLineEdit(self.query_frame)
        self.searchEdit.setMinimumHeight(38)
        self.searchEdit.setPlaceholderText(qtTrId("pawchive.table.search_placeholder"))
        self.searchEdit.setClearButtonEnabled(True)
        self.searchEdit.textChanged.connect(self._on_search_text_changed)
        self.searchEdit.searchSignal.connect(self._apply_search_immediate)
        self.searchEdit.clearSignal.connect(lambda: self._apply_search_immediate(""))
        self.searchEdit.returnPressed.connect(lambda: self._apply_search_immediate(self.searchEdit.text()))
        FluentMonkeyPatch.rbutton_menu_lineEdit(self.searchEdit)

        self.favBtn = TransparentToggleToolButton(FIF.HEART, self.query_frame)
        self.favBtn.setFixedSize(38, 38)
        self.favBtn.setToolTip(qtTrId("pawchive.table.view_favorites"))
        self.favBtn.clicked.connect(self.toggle_favorites_view)

        self.count_label = CaptionLabel("0", self.query_frame)
        self.count_label.setObjectName("PawchiveAuthorCountLabel")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        query_row.addWidget(self.searchEdit, 1)
        query_row.addWidget(self.favBtn)
        query_row.addWidget(self.count_label)

        self.service_scroll = SingleDirectionScrollArea(self, orient=Qt.Orientation.Horizontal)
        self.service_scroll.setObjectName("PawchiveServiceScroll")
        self.service_scroll.setWidgetResizable(False)
        self.service_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.service_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.service_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.service_scroll.enableTransparentBackground()
        self.service_scroll.setFixedHeight(36)
        self.service_chips = _ServiceChipGroup(_PAWCHIVE_SERVICES, self.service_scroll)
        self.service_chips.setObjectName("PawchiveServiceChips")
        self.service_chips.service_changed.connect(self._on_service_changed)
        self.service_scroll.setWidget(self.service_chips)
        self.service_chips.setAutoFillBackground(False)

        self.favorites_bar = QFrame(self)
        self.favorites_bar.setObjectName("PawchiveFavoritesBar")
        self.favorites_bar.setFixedHeight(34)
        fav_bar_layout = QHBoxLayout(self.favorites_bar)
        fav_bar_layout.setContentsMargins(4, 2, 4, 2)
        fav_bar_layout.setSpacing(8)

        self.sort_recent_btn = PillPushButton(
            FIF.HISTORY,
            qtTrId("pawchive_ux.favorites.sort_updated"),
            self.favorites_bar,
        )
        self.sort_recent_btn.setObjectName("PawchiveFavSortRecentBtn")
        self.sort_recent_btn.setCheckable(True)
        self.sort_recent_btn.setFixedHeight(28)
        self.sort_recent_btn.toggled.connect(self._on_sort_recent_toggled)

        self.unread_only_btn = PillPushButton(
            FIF.UPDATE,
            qtTrId("pawchive_ux.favorites.new_posts_only"),
            self.favorites_bar,
        )
        self.unread_only_btn.setObjectName("PawchiveFavUnreadOnlyBtn")
        self.unread_only_btn.setCheckable(True)
        self.unread_only_btn.setFixedHeight(28)
        self.unread_only_btn.toggled.connect(self._on_unread_only_toggled)

        self.unread_summary_label = CaptionLabel("", self.favorites_bar)
        self.unread_summary_label.setObjectName("PawchiveUnreadSummaryLabel")
        self.unread_summary_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.unread_summary_label.hide()

        fav_bar_layout.addWidget(self.sort_recent_btn)
        fav_bar_layout.addWidget(self.unread_only_btn)
        fav_bar_layout.addStretch(1)
        fav_bar_layout.addWidget(self.unread_summary_label)
        self.favorites_bar.hide()

        self.layout.addWidget(self.query_frame)
        self.layout.addWidget(self.service_scroll)
        self.layout.addWidget(self.favorites_bar)
        self.layout.addWidget(self.tableView, 1)
        self.apply_theme()

    def set_table(self):
        self.tableView = TableView(self)
        self._avatar_delegate = _PawchiveAvatarDelegate(self.tableView, self)
        self.tableView.delegate = self._avatar_delegate
        self.tableView.setItemDelegate(self._avatar_delegate)
        self.tableView.setBorderRadius(12)
        self.tableView.setWordWrap(False)
        self.tableView.verticalHeader().hide()
        self.tableView.setSelectRightClickedRow(True)

        self.tableView.setModel(self.virtual_model)
        self.tableView.setSortingEnabled(True)
        self.tableView.horizontalHeader().setSortIndicatorShown(True)
        self.tableView.horizontalHeader().setSortIndicator(3, Qt.DescendingOrder)
        self.tableView.viewport().installEventFilter(self)

        self._apply_column_layout()

        self.tableView.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tableView.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

        self.tableView.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tableView.customContextMenuRequested.connect(self.on_right_click)
        self.tableView.doubleClicked.connect(self._on_row_double_clicked)

    def eventFilter(self, watched, event):
        table = getattr(self, "tableView", None)
        viewport = table.viewport() if table is not None else None
        if viewport is not None and watched is viewport and event.type() == QEvent.Type.Resize:
            self._apply_column_layout()
        return super().eventFilter(watched, event)

    def _on_row_count_changed(self, count: int):
        if hasattr(self, "count_label"):
            self.count_label.setText(f"{int(count):,}")
        if hasattr(self.interface, "_sync_tip_line"):
            self.interface._sync_tip_line()

    def _on_service_changed(self, service: str):
        self._clear_avatar_widgets()
        self.virtual_model.apply_service(service)
        if hasattr(self.interface, "_sync_tip_line"):
            self.interface._sync_tip_line()

    def reload(self):
        """Refresh author table counts after database download or FTS build."""
        self.authors_db._fts_ready_cached = None
        self.virtual_model._reload_count(reset_window=True)

    def present(self):
        """Focus search input when switching back to the inline author browser."""
        self.searchEdit.setFocus()

    def _on_row_double_clicked(self, index):
        if not index.isValid():
            return
        author = self.virtual_model.get_author_at_row(index.row())
        if author is None:
            return
        self.open_author_works(author)

    def _on_search_text_changed(self, text: str):
        self._pending_search_text = text
        self._search_debounce.start()

    def _apply_pending_search(self):
        self._clear_avatar_widgets()
        self.virtual_model.apply_filter(self._pending_search_text)

    def _apply_search_immediate(self, text: str):
        self._search_debounce.stop()
        self._pending_search_text = text
        self._clear_avatar_widgets()
        self.virtual_model.apply_filter(text)

    def filter_table(self, text):
        self._apply_search_immediate(text)

    def toggle_favorites_view(self):
        if self.favBtn.isChecked():
            self.show_favorites_only()
        else:
            self.show_all_authors()

    def show_favorites_only(self):
        favorite_ids = pawchive_cfg.fav.get_favorites()
        self._clear_avatar_widgets()
        self.favorites_bar.show()
        self._sync_sort_recent_button()
        self.virtual_model.show_favorites_only(
            favorite_ids,
            unread_only=self.unread_only_btn.isChecked(),
        )
        self._apply_column_layout()
        self.tableView.viewport().update()

    def show_all_authors(self):
        self._clear_avatar_widgets()
        self.favorites_bar.hide()
        self.unread_summary_label.hide()
        self.virtual_model.show_all_authors()
        self._apply_column_layout()

    def is_author_unread(self, author: PawchiveAuthor) -> bool:
        return self._update_store.has_unread(author)

    def _sync_sort_recent_button(self) -> None:
        query = self.virtual_model.current_query()
        is_recent = query.sort_column == "updated" and bool(query.sort_desc)
        with QSignalBlocker(self.sort_recent_btn):
            self.sort_recent_btn.setChecked(is_recent)

    def _on_sort_recent_toggled(self, checked: bool) -> None:
        query = self.virtual_model.current_query()
        if checked:
            if not (query.sort_column == "updated" and query.sort_desc):
                self._pre_recent_sort = (query.sort_column, bool(query.sort_desc))
            self._clear_avatar_widgets()
            self.virtual_model.set_sort_order("updated", True)
        else:
            prev_col, prev_desc = self._pre_recent_sort
            if prev_col == "updated" and prev_desc:
                prev_col, prev_desc = "favorited", True
            self._clear_avatar_widgets()
            self.virtual_model.set_sort_order(prev_col, prev_desc)
        self._apply_column_layout()

    def _on_unread_only_toggled(self, checked: bool) -> None:
        self._clear_avatar_widgets()
        self.virtual_model.set_unread_only(checked)

    def _on_model_sort_changed(self, sort_column: str, sort_desc: bool) -> None:
        if hasattr(self, "sort_recent_btn"):
            is_recent = sort_column == "updated" and bool(sort_desc)
            with QSignalBlocker(self.sort_recent_btn):
                self.sort_recent_btn.setChecked(is_recent)
        self._apply_column_layout()

    def _on_unread_count_changed(self, count: int) -> None:
        if not hasattr(self, "unread_summary_label"):
            return
        if count > 0 and self.virtual_model.favorites_only_mode:
            self.unread_summary_label.setText(
                qtTrId("pawchive_ux.favorites.unread_summary").format(count=int(count))
            )
            self.unread_summary_label.show()
        else:
            self.unread_summary_label.hide()

    def on_creator_viewed(self) -> None:
        """Refresh unread indicators/filtering after a creator is opened or loaded."""
        if not self.virtual_model.favorites_only_mode:
            return
        if self.unread_only_btn.isChecked():
            self._clear_avatar_widgets()
            self.virtual_model._reload_count(reset_window=True)
        else:
            self.virtual_model.refresh_unread_summary()
            self.tableView.viewport().update()

    def apply_theme(self) -> None:
        palette = pawchive_style.PawchiveUiPalette.current()
        self.unread_summary_label.setStyleSheet(
            f"QLabel#PawchiveUnreadSummaryLabel {{ color: {palette.muted_text}; background: transparent; }}"
        )
        self.tableView.viewport().update()

    def _apply_column_layout(self):
        tb_width = self.tableView.viewport().width()
        if tb_width <= 0:
            tb_width = self.tableView.width()
        vh = self.tableView.verticalHeader()
        vh.setDefaultSectionSize(self._avatar_row_height)
        header = self.tableView.horizontalHeader()
        header.setStretchLastSection(False)
        query = self.virtual_model.current_query()
        order = Qt.SortOrder.DescendingOrder if query.sort_desc else Qt.SortOrder.AscendingOrder
        sort_idx = _PAWCHIVE_SORT_COLUMNS.index(query.sort_column) if query.sort_column in _PAWCHIVE_SORT_COLUMNS else 3
        if self.virtual_model.favorites_only_mode:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
            self.tableView.setColumnWidth(0, self._avatar_col_width)
            avail = max(320, tb_width - self._avatar_col_width)
            self.tableView.setColumnWidth(2, max(92, int(avail * 0.16)))
            self.tableView.setColumnWidth(3, max(108, int(avail * 0.18)))
            self.tableView.setColumnWidth(4, max(84, int(avail * 0.14)))
            header.setSortIndicator(sort_idx + 1, order)
        else:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
            avail = max(320, tb_width)
            self.tableView.setColumnWidth(1, max(104, int(avail * 0.18)))
            self.tableView.setColumnWidth(2, max(116, int(avail * 0.20)))
            self.tableView.setColumnWidth(3, max(88, int(avail * 0.16)))
            header.setSortIndicator(sort_idx, order)

    def resolve_avatar_pixmap(self, author: PawchiveAuthor) -> QPixmap | None:
        """Return cached avatar pixmap or queue a background fetch for the creator."""
        key = self._avatar_key(author)
        pixmap = self._avatar_pixmaps.get(key)
        if pixmap is not None:
            return pixmap
        cached = self._avatar_cache.get(key)
        if cached:
            pm = QPixmap()
            if pm.loadFromData(cached):
                self._avatar_pixmaps[key] = pm
                return pm
        if key not in self._avatar_failed:
            self._start_download(author)
        return None

    def _clear_avatar_widgets(self):
        self._avatar_pending.clear()
        self._avatar_pending_keys.clear()
        self._avatar_attempts.clear()

    def _start_download(self, author: PawchiveAuthor):
        key = self._avatar_key(author)
        if key in self._avatar_failed or key in self._avatar_pixmaps:
            return
        task_id = f"av_{key}"
        if self._avatar_task_mgr.is_task_running(task_id):
            return
        if len(self._avatar_task_mgr.get_running_tasks()) >= self._avatar_max_concurrent:
            if key not in self._avatar_pending_keys:
                self._avatar_pending_keys.add(key)
                self._avatar_pending.append(author)
            return

        config = TaskConfig(
            task_func=lambda _url=author.avatar: fetch_avatar_bytes(_url),
            success_callback=lambda data, _k=key: self._on_download_ok(_k, data),
            error_callback=lambda err, _k=key, _a=author: self._on_download_error(_k, _a, err),
            tooltip_title="",
            show_tooltip=False,
            show_success_info=False,
            show_error_info=False,
            tooltip_parent=None,
        )
        self._avatar_task_mgr.execute_task(task_id, config)

    def _on_download_ok(self, key: str, data: bytes):
        self._avatar_attempts.pop(key, None)
        self._avatar_failed.discard(key)
        scaled = to_avatar_jpeg(data, self._avatar_size)
        if not scaled:
            self._avatar_failed.add(key)
            self._drain_pending()
            return
        self._avatar_cache.set(key, scaled)
        self._avatar_save_timer.start(800)
        pm = QPixmap()
        if pm.loadFromData(scaled):
            self._avatar_pixmaps[key] = pm
            self.tableView.viewport().update()
        self._drain_pending()

    def _on_download_error(self, key: str, author: PawchiveAuthor, err: object = None):
        err_text = str(err or "")
        non_transient = "invalid_avatar_response" in err_text or " 404 " in err_text or " 403 " in err_text
        attempts = self._avatar_attempts.get(key, 0) + 1
        self._avatar_attempts[key] = attempts
        if non_transient or attempts >= self._avatar_max_attempts:
            self._avatar_failed.add(key)
        elif key not in self._avatar_pending_keys:
            self._avatar_pending_keys.add(key)
            self._avatar_pending.append(author)
        self._drain_pending()

    @staticmethod
    def _avatar_key(author: PawchiveAuthor) -> str:
        return f"{author.service}:{author.id}"

    def _drain_pending(self):
        if not self.virtual_model.favorites_only_mode:
            self._avatar_pending.clear()
            self._avatar_pending_keys.clear()
            return
        while self._avatar_pending and len(self._avatar_task_mgr.get_running_tasks()) < self._avatar_max_concurrent:
            author = self._avatar_pending.pop(0)
            key = self._avatar_key(author)
            self._avatar_pending_keys.discard(key)
            if key in self._avatar_failed or key in self._avatar_pixmaps:
                continue
            self._start_download(author)
            break

    def closeEvent(self, event):
        self._avatar_task_mgr.cancel_all_tasks()
        close_client()
        if self._avatar_save_timer.isActive():
            self._avatar_save_timer.stop()
        self._avatar_cache.save()
        super().closeEvent(event)

    def on_right_click(self, position):
        index = self.tableView.indexAt(position)
        if not index.isValid():
            return

        model_row = index.row()
        selected_author = self.virtual_model.get_author_at_row(model_row)
        if not selected_author:
            return

        self.virtual_model.current_row_author = selected_author

        menu = RoundMenu(parent=self.tableView)
        works_action = Action(FIF.PHOTO, qtTrId("pawchive.table.browse_works"))
        works_action.triggered.connect(lambda: self.open_author_works(selected_author))
        link_action = Action(FIF.LINK, qtTrId("pawchive.table.open_in_browser"))
        link_action.triggered.connect(lambda: self.open_author_link(selected_author))
        fav_action = Action(FIF.HEART, qtTrId("pawchive.table.favorite_locally"))
        fav_action.triggered.connect(lambda: self.fav_author(selected_author))
        menu.addAction(works_action)
        menu.addAction(link_action)
        menu.addAction(fav_action)
        menu.exec(self.tableView.viewport().mapToGlobal(position))

    def open_author_works(self, author):
        """Open selected author works in L2 tab view."""
        self.interface.open_author_works(author)

    def open_author_link(self, author):
        """Open author page in system browser."""
        author_url = f"https://{domain}/{author.service}/user/{author.id}"
        QDesktopServices.openUrl(QUrl(author_url))

    def fav_author(self, author):
        is_favorited = pawchive_cfg.fav.toggle_favorite(author.id)
        action_text = qtTrId("pawchive.favorite.added") if is_favorited else qtTrId("pawchive.favorite.removed")
        at = InfoBar.success if is_favorited else InfoBar.warning
        at(
            title="",
            content=qtTrId("pawchive.table.action_label").format(action_text=action_text, author_name=author.name),
            orient=Qt.Horizontal,
            position=InfoBarPosition.TOP,
            duration=2000,
            parent=self.interface,
        )
        if self.favBtn.isChecked():
            self.show_favorites_only()


class _GridDownloadBridge(QObject):
    """把 worker 线程的 ``on_progress``/``on_complete`` 搬回 GUI 线程。

    ``PawchiveService.submit`` 的回调在 ``asyncio.run`` 所在的工作线程里被调用，
    而 ``PawchiveCardWidget.set_progress`` 会 ``update()`` 并改 Qt 属性 —— 跨线程直接
    碰控件是未定义行为（崩溃或静默不刷新）。这里只做一件事：把参数塞进 Signal，
    由 Qt 的排队连接送回主线程，槽再去动控件。

    ``key_for`` 的映射表在 ``_task`` 里由 ``plan_items`` 的结果填充（identity →
    CardKey），因为只有服务层知道 identity 怎么算（UI 不重算 sha1）。
    """

    progress = Signal(object)  # PawchiveProgress
    completed = Signal(str, bool)

    def __init__(self, owner, tab):
        super().__init__(owner)
        self._owner = owner
        self._tab = tab
        self._idents: t.Dict[str, t.Any] = {}
        self.progress.connect(
            lambda p, _t=tab: owner._on_grid_download_progress(_t, p),
            Qt.QueuedConnection,
        )
        self.completed.connect(
            lambda _ident, ok, _t=tab: self._on_complete(_t, ok),
            Qt.QueuedConnection,
        )

    def set_idents(self, idents):
        self._idents = dict(idents or {})

    def key_for(self, identity_key):
        return self._idents.get(identity_key)

    # ---- worker 线程调用（只 emit，不碰控件） ----
    def emit_progress(self, progress):
        if progress.identity_key not in self._idents:
            return
        self.progress.emit(progress)

    def emit_complete(self, identity_key, ok):
        self.completed.emit(identity_key, bool(ok))

    # ---- 主线程槽 ----
    def _on_complete(self, tab, ok: bool):
        _ = tab, ok
        # 徽标口径由批量完成回调统一收口（``_on_grid_download_done``）；单文件完成
        # 不逐次改徽标，避免 N 次 set_count + move（06 §5-5）。


class PawchiveInterface(QFrame):
    """Pawchive界面Widget类"""

    def __init__(
        self,
        parent=None,
        *,
        creator_update_store: CreatorUpdateStore | None = None,
        folder_opener: t.Callable[[p.Path], None] | None = None,
    ):
        super().__init__(parent=parent)
        self.parent_window = parent
        self._folder_opener: t.Callable[[p.Path], None] | None = folder_opener
        self._open_dir_task_seq = 0
        self.table_inited = False
        self.table_window: PawchiveTableView | None = None
        self.works_bar: PawchiveTabsBar | None = None
        self._creator_updates = (
            creator_update_store if creator_update_store is not None else CreatorUpdateStore()
        )
        self._table_task_mgr = AsyncTaskManager(self) if parent is not None else None
        self._download_ring_busy = False
        self._download_total = 0
        self._download_completed: set[str] = set()
        self.setObjectName("PawchiveInterface")
        self.setupUi()
        self._gate = PawchiveGateLayer(self)
        self._gate.download_requested.connect(self._download_authors_db)
        self._gate_ready = False
        self._db_check_in_flight = False
        self._tour_overlay = None
        self._auto_tour_scheduled = False
        self._tour_restore_l2 = False
        self._fts_ensure_started = False
        self._db_bg_refresh_started = False
        self._download_busy = False
        self._env_prober = EnvProber(self)
        self._env_prober.aria2_ready.connect(
            self._on_env_aria2, Qt.ConnectionType.QueuedConnection
        )
        self._env_prober.redis_ready.connect(
            self._on_env_redis, Qt.ConnectionType.QueuedConnection
        )
        self._env_probe_funcs = (probe_aria2, probe_redis)
        self._env_probe_at = 0.0
        self._env_pending: set[str] = set()
        self._env_values: dict[str, bool] = {}
        self._env_states: dict[str, str] = {}
        self._env_notice_bars: dict[str, InfoBar] = {}
        self._env_notice_muted: set[str] = set()
        self._aria2_failure_recorded: bool = False
        self._aria2_retry_task_mgr: AsyncTaskManager | None = None
        self._env_probe_timeout = QTimer(self)
        self._env_probe_timeout.setSingleShot(True)
        self._env_probe_timeout.setInterval(PROBE_TIMEOUT_MS)
        self._env_probe_timeout.timeout.connect(self._on_env_probe_timeout)
        import weakref

        weak_self = weakref.ref(self)

        def _on_theme(*args) -> None:
            owner = weak_self()
            if owner is not None:
                owner._apply_shell_theme(*args)

        def _cleanup_theme(_obj=None) -> None:
            theme_mgr.unsubscribe(_on_theme)

        self._theme_listener = _on_theme
        theme_mgr.subscribe(_on_theme)
        self.destroyed.connect(_cleanup_theme)
        QTimer.singleShot(0, self._kickoff_viewer_speed_probe)

    def _kickoff_viewer_speed_probe(self) -> None:
        """后台线程测一次 pawchive 下载速率（每进程一次，由引擎去重）。

        probe 用已导出的最小稳定资源 ``creators_txt``（纯文本端点，远小于任何图片），
        fetcher 走 service 层同步 client（``fetch_bytes``，自带按域 UA/代理）。
        ``ensure_speed`` 同步阻塞，必须在守护线程里跑，绝不占 GUI 线程。任何环节失败
        都静默——测速不可用 ⇒ 引擎保守出缩略图，不影响界面与预览。
        """
        try:
            from app.GUI.viewer.source_engine import ensure_speed
            from core.website.pawchive.api import fetch_bytes
            from core.website.pawchive import creators_txt as probe_url
        except Exception:  # noqa: BLE001 - 依赖尚未就绪/导入失败：跳过测速
            return
        if not probe_url:
            return

        def _run() -> None:
            try:
                ensure_speed("pawchive", probe_url, fetch_bytes)
            except Exception:  # noqa: BLE001 - 测速失败落负缓存/静默，绝不拖慢界面
                pass

        try:
            import threading

            threading.Thread(
                target=_run, name="pawchive-viewer-speed-probe", daemon=True
            ).start()
        except Exception:  # noqa: BLE001 - 线程起不来就跳过，绝不影响界面
            pass

    def _on_interface_destroyed(self, _obj=None) -> None:
        if getattr(self, "_env_probe_timeout", None) is not None:
            self._env_probe_timeout.stop()
        if getattr(self, "_env_prober", None) is not None:
            self._env_prober.invalidate()
        if getattr(self, "aria2_status_pill", None) is not None:
            self.aria2_status_pill.stop()
        if self._tour_overlay is not None:
            self._tour_overlay.dismiss()
        listener = getattr(self, "_theme_listener", None)
        if listener is not None:
            theme_mgr.unsubscribe(listener)
        theme_mgr.unsubscribe(self._apply_shell_theme)

    def closeEvent(self, event) -> None:
        self._on_interface_destroyed()
        super().closeEvent(event)

    def start_tour(self, *, replay: bool = False) -> bool:
        """Launch the Pawchive 7-step spotlight tour (waits until author DB gate clears)."""
        from .tour import (
            build_pawchive_tour_steps,
            mark_pawchive_tour_seen,
            should_auto_start_pawchive_tour,
        )
        from ui.qfluent.components.tour import CoachmarkTourOverlay

        if self._gate.isVisible() or not self._gate_ready or getattr(self, "_filter_dialog", None) is not None:
            if replay:
                InfoBar.warning(
                    title="",
                    content=qtTrId("tour.pawchive.gate_blocked"),
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=3500,
                    parent=self,
                )
            return False
        if not replay and not should_auto_start_pawchive_tour():
            return False
        if self._tour_overlay is None:
            self._tour_overlay = CoachmarkTourOverlay(self)
        self._tour_restore_l2 = self.is_l2_active()
        steps = build_pawchive_tour_steps(self)

        def _on_done(_reason: str) -> None:
            mark_pawchive_tour_seen()
            if self._tour_restore_l2 and self.works_bar is not None and self.works_bar.active_tab() is not None:
                self._switch_to_l2()
            self._tour_restore_l2 = False

        return self._tour_overlay.start(steps, on_complete=_on_done)

    def _maybe_schedule_first_run_tour(self) -> None:
        if self._auto_tour_scheduled or not self._gate_ready or self._gate.isVisible():
            return
        from .tour import should_auto_start_pawchive_tour

        if not should_auto_start_pawchive_tour():
            return
        self._auto_tour_scheduled = True
        QTimer.singleShot(300, self, self._run_first_run_tour)

    def _run_first_run_tour(self) -> None:
        if not self.isVisible() or not self._gate_ready or self._gate.isVisible():
            self._auto_tour_scheduled = False
            return
        self.start_tour(replay=False)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_open_btn_hint()
        self._update_filter_badge()
        self._ensure_ready()
        self._sync_tab_scroll_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._gate.isVisible():
            self._gate.setGeometry(self.rect())
            self._gate.raise_()
        self._sync_tab_scroll_controls()
        self._place_page_nav()
        if self._env_notice_bars:
            self._place_env_notices()
        if self._tour_overlay is not None and self._tour_overlay.isVisible():
            self._tour_overlay.sync_geometry()

    def eventFilter(self, watched, event):
        if watched is getattr(self, "content_shell", None) and event.type() == QEvent.Type.Resize:
            self._place_page_nav()
        return super().eventFilter(watched, event)

    # ---- L1 ↔ L2 state & pagination ----
    def is_l2_active(self) -> bool:
        return (
            self.works_bar is not None
            and self.content_stack.currentWidget() is self.works_bar
            and self.works_bar.active_tab() is not None
        )

    def _switch_to_l1(self) -> None:
        if self.table_window is not None:
            self.content_stack.setCurrentWidget(self.table_window)
        self.showTbBtn.setChecked(True)
        if self.works_bar is not None:
            self.works_bar._sync_shared_toolbar()
        self._sync_page_nav()
        self._sync_tip_line()
        self._refresh_open_btn_hint()
        self._enforce_ring_badge_hidden()

    def _switch_to_l2(self) -> None:
        if self.works_bar is None or self.works_bar.active_tab() is None:
            self._switch_to_l1()
            return
        self.content_stack.setCurrentWidget(self.works_bar)
        self.showTbBtn.setChecked(False)
        self.works_bar._sync_shared_toolbar()
        self._sync_page_nav()
        self._sync_tip_line()
        self._refresh_open_btn_hint()
        self._enforce_ring_badge_hidden()

    def _on_toggle_authors_view(self) -> None:
        if self.works_bar is None or self.works_bar.active_tab() is None:
            self._switch_to_l1()
            return
        if self.is_l2_active():
            self._switch_to_l1()
        else:
            self._switch_to_l2()

    def _on_works_active_tab_changed(self, tab) -> None:
        has_tabs = tab is not None and self.works_bar is not None and self.works_bar.stack.count() > 0
        self.pivot_shell.setVisible(has_tabs)
        if not has_tabs:
            self._switch_to_l1()
        else:
            self._sync_page_nav(tab)
            self._sync_tip_line()
        self._sync_tab_scroll_controls()
        self._refresh_open_btn_hint()
        self._enforce_ring_badge_hidden()

    def _on_tab_bar_clicked(self, _index: int) -> None:
        if self.works_bar is not None and self.works_bar.active_tab() is not None:
            self._switch_to_l2()

    def _sync_tip_line(self) -> None:
        if not hasattr(self, "tip_line"):
            return
        palette = pawchive_style.PawchiveUiPalette.current()
        if self.is_l2_active():
            tab = self.works_bar.active_tab()
            if tab is not None:
                header = _html.escape(f"{tab.author_name} ({tab.service})" if tab.service else tab.author_name)
                detail = _html.escape(tab.count_text())
                self.tip_line.setText(
                    f"<span style='color:{palette.text};'>{header}</span>"
                    f" <span style='color:{palette.muted_text};'>· {detail}</span>"
                )
                return
        if self.table_window is not None:
            count = self.table_window.virtual_model.rowCount()
            svc_label = self.table_window.service_chips.current_label()
            fav_suffix = f" · {qtTrId('pawchive.table.view_favorites')}" if self.table_window.favBtn.isChecked() else ""
            summary = _html.escape(f"{svc_label} · {count:,}{fav_suffix}")
            self.tip_line.setText(f"<span style='color:{palette.muted_text};'>{summary}</span>")
            return
        self.tip_line.setText("")

    def _sync_page_nav(self, tab=None):
        """Sync the single ``PawchivePageNav`` instance with the active L2 tab."""
        del tab
        nav = getattr(self, "page_nav", None)
        if nav is None:
            return
        if not self.is_l2_active():
            nav.hide()
            return
        active = self.works_bar.active_tab()
        if active is None:
            nav.hide()
            return
        state = active.grid.state
        page = state.offset // max(1, state.page_size) + 1
        nav.set_state(
            page=page,
            has_more=state.has_more_results,
            loading=state.loading,
        )
        self._place_page_nav()

    def _place_page_nav(self) -> None:
        nav = getattr(self, "page_nav", None)
        shell = getattr(self, "content_shell", None)
        if nav is None or shell is None:
            return
        nav.adjustSize()
        width = max(nav.width(), nav.sizeHint().width())
        height = max(nav.height(), nav.sizeHint().height())
        nav.resize(width, height)
        x = max(12, shell.width() - width - 18)
        y = max(12, shell.height() - height - 14)
        nav.move(x, y)
        if nav.isVisible():
            nav.raise_()

    def _on_page_nav_requested(self, page: int):
        """Handle pagination requests for the active L2 tab."""
        bar = getattr(self, "works_bar", None)
        active = bar.active_tab() if bar is not None else None
        if active is None:
            return
        self._load_author_page(active, page=int(page), replace=True)

    def open_author_works(self, author):
        """Open author works in an L2 tab and switch content stack to L2."""
        bar = self.works_bar
        if bar is None:
            return None
        author_name = str(getattr(author, "name", "") or "")
        service = str(getattr(author, "service", "") or "")
        creator_id = str(getattr(author, "id", "") or "")
        author_updated = max(0, int(getattr(author, "updated", 0) or 0))
        tab = bar.open_author(
            author_name=author_name,
            service=service,
            creator_id=creator_id,
        )
        tab._author_updated = max(int(getattr(tab, "_author_updated", 0) or 0), author_updated)
        store = getattr(self, "_creator_updates", None)
        if creator_id and store is not None:
            store.mark_viewed(
                service,
                creator_id,
                updated=author_updated,
            )
            table_win = getattr(self, "table_window", None)
            if table_win is not None:
                table_win.on_creator_viewed()
        if not getattr(tab, "_host_hooked", False):
            tab._host_hooked = True
            rules, error = _parse_pawchive_filter_rules(
                str(pawchive_cfg.filterText.value or "")
            )
            tab.set_filter_rules(None if error else rules)
            tab.request_next_page.connect(lambda t=tab: self._load_author_page(t, next_page=True))
            tab.request_page.connect(lambda page, t=tab: self._load_author_page(t, page=page))
            tab.retry_requested.connect(lambda t=tab: self._load_author_page(t))
            tab.nav_state_changed.connect(self._sync_page_nav)
            tab.toolbar_state_changed.connect(self._sync_tip_line)
            tab.download_requested.connect(lambda keys, t=tab: self._submit_grid_download(t, keys))
            tab.date_range_requested.connect(
                lambda s, e, t=tab: self._on_date_range_requested(t, s, e)
            )
        self.pivot_shell.show()
        self._switch_to_l2()
        self._sync_tab_scroll_controls()
        if not tab.grid.state.has_loaded_once or tab.grid.state.error:
            self._load_author_page(tab)
        return tab

    def close_author_works(self):
        self._switch_to_l1()

    def _load_author_page(
        self,
        tab,
        *,
        page=None,
        next_page: bool = False,
        offset_override: t.Optional[int] = None,
        attempt: int = 1,
        reuse_seq: t.Optional[int] = None,
        replace: bool = False,
    ):
        """拉一页作品（P0/P2 服务层未落地时给出可读提示，不静默空屏）。

        取数走 ``PawchiveService.list_posts``（keyword-only，无 sort，契约 §三.12），
        排序由 tab 本地做。此处只做"取一页 → 转组 → append"的薄桥。

        失败自动重试 5 次（``_retry_author_page``）；``reuse_seq`` 让重试沿用同一
        代次，不会把"重试"误判成一次新请求。
        """
        offset = tab.grid.state.offset
        if offset_override is not None:
            offset = int(offset_override)
        elif page is not None:
            offset = (max(1, int(page)) - 1) * tab.grid.state.page_size
        elif next_page:
            offset = tab.grid.state.offset + tab.grid.state.page_size
        try:
            from core.website.pawchive.service import PawchiveService
        except ImportError:
            tab.grid.show_empty(qtTrId("pawchive.grid.loading_more"))
            return
        # 替换式翻页：先清空旧页，目标页由回包 append_page 重新填充。
        # offset 已在上方基于 page 算好，grid.reset() 清 state 不影响本次请求。
        if replace:
            tab.reset()
        # 进入加载态：必须先清空错误/空态并亮出"加载中"。
        # 现场事故：请求还在飞时页面什么都不显示，顶栏只写「共 0 帖」，用户读成
        # "这个作者没有作品"（截图里就是「该作者没有可浏览的作品」），而实际上
        # 只是还没回来 / 失败了几十秒。加载中与空结果是两种状态，必须分开。
        tab.grid.hide_error()
        tab.grid.hide_empty()
        tab.grid.set_loading(True)
        # 顶栏计数/翻页跟着进"加载中"：否则首屏在飞时它一直写「0 / 0」。
        tab.sync_counts()
        tab.sync_page_nav()

        # 每次"新的"列表请求（翻页/重试入口）自增代次：同一 tab 上后发起的请求
        # 会作废旧回包。没有它，切 tab / 连点重试 / 自动翻页重叠时，旧结果会写进
        # 已经换过内容的网格（用户现场："内容残留在第一个 tab 上"）。
        seq = int(getattr(tab, "_load_seq", 0)) + 1
        tab._load_seq = seq
        attempt = max(1, int(attempt or 1))

        loader = getattr(self, "_works_page_task_mgr", None)
        if loader is None:
            loader = self._works_page_task_mgr = AsyncTaskManager(self)

        def _fetch(_service_cls=PawchiveService, _tab=tab, _offset=offset):
            import asyncio

            async def _run():
                service = _service_cls()
                try:
                    return await service.list_posts(
                        creator_id=_tab.creator_id,
                        service=_tab.service,
                        creator_name=_tab.author_name,
                        offset=_offset,
                    )
                finally:
                    await service.aclose()

            return asyncio.run(_run())

        def _is_current() -> bool:
            """tab 还活着、且这次请求仍是最新的一次（旧回包必须丢弃）。"""
            try:
                import shiboken6

                if not shiboken6.isValid(tab):
                    return False
            except Exception:  # noqa: BLE001 - 探测不到就当有效
                pass
            return int(getattr(tab, "_load_seq", 0)) == seq

        def _on_ok(page_obj, _tab=tab):
            if not _is_current():
                return
            _tab._page_retry_attempt = 0
            self._on_author_page_loaded(_tab, page_obj)

        def _on_failed(error, _tab=tab, _attempt=attempt, _offset=offset):
            if not _is_current():
                return
            # 网络抖动是常态：先自动重试，别让人手点。
            # 用 TOP 而非 BOTTOM_LEFT：BOTTOM_LEFT manager 的 slide 动画与 resize
            # eventFilter 会把条拉到父窗口底边、压住底栏按钮组。TOP 顶部居中，与下载失败条同一落位。
            if _attempt < _PAWCHIVE_PAGE_RETRY_LIMIT:
                InfoBar.info(
                    title="",
                    content=qtTrId("pawchive.error.retrying").format(
                        attempt=_attempt, total=_PAWCHIVE_PAGE_RETRY_LIMIT
                    ),
                    orient=Qt.Horizontal,
                    isClosable=False,
                    position=InfoBarPosition.TOP,
                    duration=1600,
                    parent=self,
                )
                delay = _PAWCHIVE_PAGE_RETRY_BASE_MS * _attempt
                QTimer.singleShot(
                    delay,
                    lambda: self._retry_author_page(
                        _tab, offset=_offset, attempt=_attempt + 1, seq=seq
                    ),
                )
                return
            # 5 次都失败：先收加载态再报错（两条同时亮会被读成"还在加载"）。
            _tab._range_paging = False
            _tab.grid.set_loading(False)
            _tab.sync_counts()
            _tab.sync_page_nav()
            _tab.grid.show_error(self._explain_list_error(error))

        loader.execute_task(
            # task_id 必须带 service + seq + attempt：同 creator_id 在两个平台的
            # 两个 tab 会撞 id，第二次请求被 `is_task_running` 静默拒绝。
            f"pawchive_posts_{tab.service}_{tab.creator_id}_{offset}_{seq}_{attempt}",
            TaskConfig(
                task_func=_fetch,
                success_callback=_on_ok,
                error_callback=_on_failed,
                show_success_info=False,
                show_error_info=False,
            ),
        )

    def _retry_author_page(self, tab, *, offset: int, attempt: int, seq: int) -> None:
        """自动重试入口：沿用同一页 offset，带代次检查，tab 已关就静默放弃。"""
        try:
            import shiboken6

            if not shiboken6.isValid(tab) or int(getattr(tab, "_load_seq", 0)) != seq:
                return
        except Exception:  # noqa: BLE001
            pass
        if not tab.grid.state.loading:
            return
        tab._page_retry_attempt = attempt
        self._load_author_page(tab, offset_override=offset, attempt=attempt, reuse_seq=seq)

    def _explain_list_error(self, error) -> str:
        """列表请求失败 → 用户看得懂的一句话（技术细节留给日志）。

        「卡几十秒然后弹一串异常类名」没有可操作性；这里只说"哪类问题 + 怎么办"，
        错误行右侧本身带「重试」按钮（grid.error_retry_btn）。
        """
        text = str(error or "")
        low = text.lower()
        if "requires proxies" in text or "pawchiveconfigerror" in low:
            return qtTrId("pawchive.error.proxy_missing")
        if any(k in text for k in ("Timeout", "timed out", "ReadTimeout", "ConnectTimeout")):
            return qtTrId("pawchive.error.timeout")
        if any(k in text for k in ("ConnectError", "网络", "Connection")):
            return qtTrId("pawchive.error.network")
        if "403" in text or "blocked" in low:
            return qtTrId("pawchive.error.blocked")
        return qtTrId("pawchive.error.generic")

    def _on_date_range_requested(self, tab, start, end):
        """用户选了时间范围：选中已加载的，必要时自动翻页补齐范围内帖子。

        为什么可以"自动翻页"：列表 API 一页 50 帖，缩略图是懒加载（只请求视口内的），
        所以翻页只增加**列表**请求，不会因此多下载一堆缩略图。翻到"已加载里最早的
        帖子早于范围起点"就停，不会无脑翻到底。
        """
        tab._date_range = (start, end)
        self._select_loaded_range(tab)
        self._page_for_range(tab)

    def _select_loaded_range(self, tab) -> int:
        rng = getattr(tab, "_date_range", None)
        if not rng:
            return 0
        return tab.grid.select_date_range(rng[0], rng[1])

    def _page_for_range(self, tab, *, continue_only: bool = False) -> None:
        """按范围继续翻页；已覆盖到起点或没有更多就停。"""
        rng = getattr(tab, "_date_range", None)
        if not rng:
            return
        if getattr(tab, "_range_paging", False) and not continue_only:
            return
        if not tab.grid.state.has_more_results:
            tab._range_paging = False
            return
        start_s = tab.grid._as_date_text(rng[0])
        oldest = tab.grid.oldest_loaded_date()
        if oldest and oldest <= start_s:
            tab._range_paging = False
            return
        tab._range_paging = True
        self._load_author_page(tab, next_page=True)

    def _submit_grid_download(self, tab, card_keys):
        """网格勾选集 → ``plan_items`` → ``submit``（进程内 aria2）。

        为什么必须走这条链，而不是 UI 自己拼 URL：

        - ``plan_items`` 每帖**现取一次 detail**：``temp_url`` 是 <1 天短签名
          （契约 §三.2），缓存或复用旧 URL 必然 403。
        - ``submit`` 自己负责已下去重、``NO_URL`` 分类、并发信号量、限速、记账；
          UI 只消费 ``PawchiveDownloadPlan``，不重算 identity、不直接连 aria2。

        完成数口径（06 §2.4.1 / D-5）：``submit`` 返回时 ``len(plan.to_submit)``
        已经是**真正落盘完成**的文件数（``_download_one`` 轮询到 complete 才记），
        所以提示必须说「已完成 N 张」，不能说「已提交 N 张」。
        """
        keys = list(dict.fromkeys(tuple(k) for k in (card_keys or ())))
        if not keys:
            return
        try:
            from core.website.pawchive.service import PawchiveService
        except ImportError:
            return
        # 分组：``plan_items`` 是帖级入口（一次 detail 换整帖的项）。
        import dataclasses as _dc

        tab_author = str(getattr(tab, "author_name", "") or "").strip()
        by_post: t.Dict[str, t.List[str]] = {}
        posts: t.Dict[str, t.Any] = {}
        for key in keys:
            card = tab.grid.card_for_key(key)
            item = getattr(card, "post", None)
            post = getattr(item, "post", None)
            if post is None:
                continue
            if (
                tab_author
                and _dc.is_dataclass(post)
                and hasattr(post, "creator_name")
                and not str(getattr(post, "creator_name", "") or "").strip()
            ):
                post = _dc.replace(post, creator_name=tab_author)
            post_id = str(key[0])
            posts.setdefault(post_id, post)
            by_post.setdefault(post_id, []).append(str(key[1]))
        if not by_post:
            return

        tab.set_download_activity(active=len(keys), failed=0)
        self._download_busy = True
        self._download_total = len(keys)
        self._download_completed = set()
        self._set_download_ring(True, done=0, total=self._download_total)
        bridge = _GridDownloadBridge(self, tab)
        self._works_download_bridge = bridge  # 保命：任务跑完前不能被回收
        mgr = getattr(self, "_works_download_task_mgr", None)
        if mgr is None:
            mgr = self._works_download_task_mgr = AsyncTaskManager(self)

        def _task(_by_post=dict(by_post), _posts=dict(posts)):
            import asyncio

            async def _run():
                service = PawchiveService()
                try:
                    items = []
                    for post_id, paths in _by_post.items():
                        items.extend(await service.plan_items(_posts[post_id], paths))
                    if not items:
                        return None
                    # identity → CardKey：直接由 plan 里的 post/attachment 反推，
                    # UI 不自己算 sha1（契约 §三.10）。
                    idents = {
                        item.identity_key: (
                            str(item.post.post_id),
                            str(item.attachment.path),
                        )
                        for item in items
                    }
                    # 进度回调在 submit 期间就会发出：映射表必须先于 submit 就位，
                    # 否则 emit_progress 会把所有单文件进度当未知 identity 丢掉。
                    bridge.set_idents(idents)
                    plan = await service.submit(
                        items,
                        on_progress=bridge.emit_progress,
                        on_complete=bridge.emit_complete,
                    )
                    return plan, idents
                finally:
                    await service.aclose()

            return asyncio.run(_run())

        mgr.execute_task(
            f"pawchive_submit_{tab.creator_id}_{len(keys)}",
            TaskConfig(
                task_func=_task,
                success_callback=lambda result, _tab=tab, _keys=keys: self._on_grid_download_done(
                    _tab, result, _keys
                ),
                error_callback=lambda error, _tab=tab: self._on_grid_download_failed(
                    _tab, error
                ),
                show_success_info=False,
                show_error_info=False,
                # 批量下载进度由工具栏 DualBusyRingHost 承载；青色 StateToolTip 会盖住右上角按钮。
                show_tooltip=False,
            ),
        )

    def _on_grid_download_progress(self, tab, progress):
        """单文件进度 → 卡角环。``total_bytes is None`` 走不定式（禁 0 兜底）。"""
        state = str(getattr(progress, "state", "") or "")
        if state in ("complete", "removed", "error"):
            self._download_completed.add(progress.identity_key)
            self._set_download_ring(
                True, done=len(self._download_completed), total=self._download_total
            )
        key = self._works_download_bridge.key_for(progress.identity_key)
        if key is None:
            return
        if state in ("complete", "removed"):
            tab.set_card_download_state(key, "complete")
            return
        if state == "error":
            tab.set_card_failed(key)
            return
        total = getattr(progress, "total_bytes", None)
        if not total:
            tab.set_card_progress(key, None)  # 不定式
            return
        done = int(getattr(progress, "completed_bytes", 0) or 0)
        tab.set_card_progress(key, min(1.0, done / float(total)))

    def _on_grid_download_done(self, tab, result, requested_keys):
        """完成回调：``to_submit`` 是完成数；失败数 = 提交前失败 + 提交报错。"""
        self._download_busy = False
        self._set_download_ring(False)
        if result is None:
            tab.set_download_activity(active=0, failed=0)
            return
        plan, idents = result
        self._works_download_bridge.set_idents(idents)
        submitted = list(getattr(plan, "to_submit", ()) or ())
        pre_failed = list(getattr(plan, "failed_pre_submit", ()) or ())
        errors = list(getattr(plan, "submission_errors", ()) or ())
        failed_count = len(pre_failed) + len(errors)
        tab.set_download_activity(active=0, failed=failed_count)
        if submitted:
            self._aria2_failure_recorded = False
            first_disk = str(getattr(submitted[0], "disk_path", "") or "").strip()
            if first_disk:
                author_dir_name = p.Path(first_disk).parent.parent.name
                if author_dir_name:
                    tab._last_download_dir_name = author_dir_name
            done_keys = [idents[s.identity_key] for s in submitted if s.identity_key in idents]
            if done_keys:
                # 单个入口回灌：``apply_downloaded`` 内部按新增键计数并刷组头。
                tab.apply_downloaded(done_keys)
            self._refresh_open_btn_hint()
            InfoBar.success(
                title="",
                content=qtTrId("pawchive.grid.downloaded_progress").format(
                    done=len(submitted), total=len(requested_keys)
                ),
                orient=Qt.Horizontal,
                position=InfoBarPosition.TOP,
                duration=4000,
                parent=self,
            )
            self._refresh_env_notice(force=True)
            return
        if failed_count:
            if errors:
                self._aria2_failure_recorded = True
            self._on_grid_download_failed(
                tab, errors[0] if errors else qtTrId("pawchive.error.unknown_reason")
            )
            return
        self._refresh_env_notice(force=True)

    def _on_grid_download_failed(self, tab, error):
        """把技术错误翻译成**用户能照做的一句话**，堆栈只进日志。

        现场事故：代理没配时抛 ``PawchiveConfigError``，整段 traceback 被
        ``InfoBar`` 原样糊在页面上（用户截图，60+ 行），既看不懂也不知道去哪改。

        这里按异常类型分派：每类给"是什么 + 怎么做"，能跳设置的就带可点动作。
        失败后同时重探环境（``force=True``）：引擎没起来时用户当场就能看到提示。
        """
        self._download_busy = False
        self._set_download_ring(False)
        tab.set_download_activity(active=0, failed=1)

        message, action_text, action = self._explain_download_error(error)
        infobar = InfoBar.error(
            title="",
            content=message,
            orient=Qt.Horizontal,
            position=InfoBarPosition.TOP,
            duration=8000 if action is None else -1,  # 带动作的常驻，别让用户没点就消失
            parent=self,
        )
        if action is not None and action_text:
            from qfluentwidgets import HyperlinkButton

            link = HyperlinkButton(FIF.SETTING, "", action_text, infobar)
            link.clicked.connect(action)
            # InfoBar 的容器是 hBoxLayout（qfluentwidgets 实现细节，vBoxLayout 不存在）。
            infobar.hBoxLayout.addWidget(link)

        # 堆栈只进日志（用户看不到，开发者查得到）。
        detail = getattr(error, "debug_text", None)
        if detail:
            try:
                from loguru import logger

                logger.error(f"[pawchive] 下载失败: {detail}")
            except Exception:  # noqa: BLE001 - 日志失败不该影响提示
                pass
        bridge = getattr(self, "_works_download_bridge", None)
        submit_phase_entered = bool(getattr(bridge, "_idents", None))
        error_lower = str(error or "").lower()
        if submit_phase_entered or "aria2" in error_lower or "jsonrpc" in error_lower:
            self._aria2_failure_recorded = True
        self._refresh_env_notice(force=True)

    def _explain_download_error(self, error) -> tuple[str, str, t.Callable[[], None] | None]:
        """异常 → (用户文案, 动作按钮文字, 动作)。空动作表示只提示、无法一键修复。"""
        text = str(error or "")

        # 代理未配置：最容易踩、也最容易修——必须直接给跳到设置的动作。
        if "requires proxies" in text or "PawchiveConfigError" in text:
            return (
                qtTrId("pawchive.error.proxy_missing"),
                qtTrId("pawchive.env.go_settings"),
                lambda: self._goto_settings_page("network"),
            )
        if "403" in text or "blocked" in text.lower():
            return qtTrId("pawchive.error.blocked"), qtTrId("pawchive.env.go_settings"), (
                lambda: self._goto_settings_page("network")
            )
        # 连接类：断网 / 代理没开 / DoH 不通，都可重试，指路到设置查代理。
        if any(k in text for k in ("ConnectError", "Timeout", "网络", "timed out")):
            return qtTrId("pawchive.error.network"), qtTrId("pawchive.env.go_settings"), (
                lambda: self._goto_settings_page("network")
            )
        # 其它：不再把异常类名糊给用户，只说失败了、可重试。
        return qtTrId("pawchive.error.generic"), "", None

    def _on_author_page_loaded(self, tab, page_obj):
        posts = list(getattr(page_obj, "posts", ()) or ())
        tab._page_retry_attempt = 0
        if not posts:
            # S2 空作者（整页 0 帖）≠ S7 帖级零附件（组头副行）。`empty_post` 只服务
            # S7（08 §2.3.2 / 差 3：整页空态借它会与"还没加载"抢语义），
            # 整页空走 `show_empty_author()`（内部 `pawchive.grid.empty_author`）。
            tab.grid.show_empty_author()
            tab.grid.set_loading(False)
            tab.sync_counts()
            tab.sync_page_nav()
            return
        groups = self._build_post_groups(posts)
        rules, error = _parse_pawchive_filter_rules(
            str(pawchive_cfg.filterText.value or "")
        )
        tab.set_filter_rules(None if error else rules)
        offset_loaded = int(getattr(page_obj, "offset", tab.grid.state.offset) or 0)
        tab.append_page(
            groups,
            has_more=bool(getattr(page_obj, "has_more", False)),
            offset=offset_loaded,
        )
        if offset_loaded == 0:
            store = getattr(self, "_creator_updates", None)
            if store is not None:
                latest_pid, latest_ts = extract_latest_post_info(posts)
                effective_updated = max(int(getattr(tab, "_author_updated", 0) or 0), latest_ts)
                if latest_pid or effective_updated > 0:
                    store.mark_viewed(
                        tab.service,
                        tab.creator_id,
                        post_id=latest_pid,
                        updated=effective_updated,
                    )
                    table_win = getattr(self, "table_window", None)
                    if table_win is not None:
                        table_win.on_creator_viewed()
        tab.grid.set_loading(False)
        # 顶栏计数/页码在 append_page 里已同步；这里再收一次错误态，避免旧错误压在
        # 新内容上（用户现场："切回 tab 还显示连不上站点"）。
        tab.grid.hide_error()
        tab.clear_error()
        # 刷新时机 1（06 §2.4.1）：每页一次批量查已下载，喂 grid.apply_downloaded。
        self._backfill_downloaded(tab, groups)
        refresh_hint = getattr(self, "_refresh_open_btn_hint", None)
        if callable(refresh_hint):
            refresh_hint()
        # 时间范围选择还在补页：新到的帖子先选中，再判断要不要继续翻。
        if getattr(tab, "_date_range", None):
            self._select_loaded_range(tab)
            self._page_for_range(tab, continue_only=True)

    def _backfill_downloaded(self, tab, groups):
        """页级已下载回填：identity_key 补 identity → is_downloaded_many 批量取。

        UI 不读库、不算 sha1（06 §2.4 / 契约 §三.10）：换算全走 04 的服务层函数。
        查询与换算搬进工作线程，只有 apply_downloaded（改控件）回主线程。
        service.py 未落地（ImportError）或查询异常时静默跳过——灰化是增强，不该挡住网格。
        """
        try:
            from core.website.pawchive.service import PawchiveService
        except ImportError:
            return
        keyed = [(item.key, item.post, item.attachment) for g in groups for item in g.items]
        if not keyed:
            return

        def _task(_keyed=keyed):
            service = PawchiveService()
            try:
                idents = {
                    key: service.identity_key(post, attachment)
                    for key, post, attachment in _keyed
                }
                hits = set(service.is_downloaded_many(idents.values()))
                return [key for key, ident in idents.items() if ident in hits]
            finally:
                import asyncio

                close = getattr(service, "aclose", None)
                if callable(close):
                    try:
                        asyncio.run(close())
                    except Exception:  # noqa: BLE001
                        pass

        mgr = getattr(self, "_works_backfill_task_mgr", None)
        if mgr is None:
            mgr = self._works_backfill_task_mgr = AsyncTaskManager(self)

        def _on_ok(downloaded, _tab=tab):
            if downloaded:
                _tab.apply_downloaded(downloaded)

        # 每次回填一个独立 id：同一作者连续翻页时键长度可能相同，复用 id 会命中
        # ``AsyncTaskManager`` 的"正在运行中"警告并吞掉这一页的回填。
        self._backfill_seq = getattr(self, "_backfill_seq", 0) + 1
        mgr.execute_task(
            f"pawchive_backfill_{tab.creator_id}_{self._backfill_seq}",
            TaskConfig(
                task_func=_task,
                success_callback=_on_ok,
                error_callback=None,  # 回填失败静默：灰化是增强
                show_success_info=False,
                show_error_info=False,
                show_tooltip=False,
            ),
        )

    @staticmethod
    def _build_post_groups(posts):
        """``(post, attachment)`` → ``PawchivePostGroup``。URL/可下载判定全由服务层注入。"""
        from core.website.pawchive.service import PawchiveService

        from app.GUI.pawchive.post_adapter import build_post_group

        try:
            service = PawchiveService()
        except Exception:  # noqa: BLE001 - 构造失败（缺配置）时退化为"不可下载"占位
            service = None

        def _thumbnail(attachment):
            return service.thumbnail_url(attachment) if service is not None else None

        def _downloadable(attachment):
            return (
                service.resolve_download_url(attachment) is not None
                if service is not None
                else False
            )

        return [
            build_post_group(
                post,
                thumbnail_url=_thumbnail,
                resolve_downloadable=_downloadable,
                collapsed_limit=12,
            )
            for post in posts
        ]

    def _ensure_ready(self):
        """进入页面即检测作者库：合格消散遮罩，不合格在遮罩内给下载出口。

        新页不依赖 redis（09 §2.3-C）：遮罩语义收窄为"作者库不合格即挡"，且只覆盖内容区
        （PawchiveGateLayer 不隐藏侧边栏，用户可自由切走）。

        作者库判据只能用 pawchive_db_valid（六步：文件在 / 非 0 字节 / 只读可开 /
        有 authors 表 / 行数 > 0 / FTS 行数一致），不许裸调 fts_ready()：坏库会让
        sqlite3.connect 抛 DatabaseError，0 行库会被误判为就绪。

        遮罩只管作者库；引擎/外部服务缺失不挡内容，一律交给左下角 CustomInfoBar
        解释（见 _refresh_env_notice）——用户即使没有 aria2 也能先浏览、勾选。
        """
        if self._gate_ready:
            self._maybe_schedule_db_bg_refresh()
            self._refresh_env_notice()
            self._maybe_schedule_first_run_tour()
            return
        if self._table_task_mgr is None:
            ok, db_reason = pawchive_db_valid(authors_db_path())
            self._apply_db_ready_result(ok, db_reason)
            self._refresh_env_notice()
            return
        self._refresh_env_notice()
        if self._db_check_in_flight:
            return
        self._db_check_in_flight = True
        db_path = authors_db_path()
        checker = pawchive_db_valid

        def _on_checked(result) -> None:
            try:
                import shiboken6

                if not shiboken6.isValid(self):
                    return
            except ImportError:
                pass
            self._db_check_in_flight = False
            ok, db_reason = result
            self._apply_db_ready_result(bool(ok), str(db_reason or ""))

        def _on_check_failed(_error) -> None:
            try:
                import shiboken6

                if not shiboken6.isValid(self):
                    return
            except ImportError:
                pass
            self._db_check_in_flight = False
            self._apply_db_ready_result(False, "not_sqlite")

        self._table_task_mgr.execute_task(
            "pawchive_db_valid_check",
            TaskConfig(
                task_func=lambda p=db_path, fn=checker: fn(p),
                success_callback=_on_checked,
                error_callback=_on_check_failed,
                show_tooltip=False,
                show_success_info=False,
                show_error_info=False,
            ),
        )

    def _apply_db_ready_result(self, ok: bool, db_reason: str) -> None:
        if not ok:
            self._gate.reveal(self.rect())
            self._gate.apply_state(
                message=self._author_db_message(db_reason), show_download=True, busy=False
            )
            return
        self._gate_ready = True
        self._gate.dismiss(self.rect())
        self._ensure_fts_background()
        self._maybe_schedule_db_bg_refresh()
        self._maybe_schedule_first_run_tour()

    def _maybe_schedule_db_bg_refresh(self) -> None:
        """本地库合格但超过 7 天：本会话内一次性静默后台刷新（SWR）。

        全程不弹遮罩/提示/错误条：失败或离线只记 debug，继续用现有可用库。
        """
        if self._db_bg_refresh_started or self._table_task_mgr is None:
            return
        import time

        try:
            age_s = time.time() - authors_db_path().stat().st_mtime
        except OSError:
            return
        if age_s <= _PAWCHIVE_DB_REFRESH_HOURS * 3600:
            return
        self._db_bg_refresh_started = True
        self._table_task_mgr.execute_task(
            _PAWCHIVE_DB_BG_REFRESH_TASK_ID,
            TaskConfig(
                task_func=lambda: _download_authors_db_task(force_refresh=True),
                success_callback=self._on_db_bg_refreshed,
                error_callback=self._on_db_bg_refresh_failed,
                show_tooltip=False,
                show_success_info=False,
                show_error_info=False,
            ),
        )

    def _on_db_bg_refreshed(self, result) -> None:
        from loguru import logger

        if getattr(result, "ready", False) and getattr(result, "downloaded", False):
            logger.debug("[pawchive] author db silently refreshed")
            if self.table_window is not None:
                self.table_window.reload()
            return
        logger.debug("[pawchive] author db bg refresh kept existing db: {}", getattr(result, "errors", ()))

    @staticmethod
    def _on_db_bg_refresh_failed(error) -> None:
        from loguru import logger

        logger.debug("[pawchive] author db bg refresh failed, keeping existing db: {}", error)

    def _ensure_fts_background(self):
        if self._fts_ensure_started or self.table_window is None:
            return
        authors_db = self.table_window.authors_db
        if authors_db.fts_ready():
            return
        self._fts_ensure_started = True
        if self._table_task_mgr is None:
            authors_db.ensure_fts(force=True)
            self.table_window.reload()
            return
        if self._table_task_mgr.is_task_running(_PAWCHIVE_FTS_TASK_ID):
            return

        def _build_fts(_db: PawchiveAuthorsDb = authors_db):
            if not _db.fts_ready():
                _db.ensure_fts(force=True)
            return _db

        self._table_task_mgr.execute_task(
            _PAWCHIVE_FTS_TASK_ID,
            TaskConfig(
                task_func=_build_fts,
                success_callback=lambda _db: self.table_window.reload() if self.table_window else None,
                error_callback=self._on_fts_failed,
                tooltip_title=qtTrId("pawchive.author_db.preparing"),
                tooltip_content=qtTrId("pawchive.author_db.building_index"),
                show_success_info=False,
                show_error_info=True,
                tooltip_parent=self,
            ),
        )

    # ---- 环境提示：仅在真实故障时提示修复，惰性待命零打扰 ----
    #: 真实故障提示条自动消失时间（5s，简洁不挡操作）。
    ENV_NOTICE_DURATION_MS = 5000
    #: 两次探测的最小间隔：`showEvent` 每次切回页面都会触发，不节流会反复探端口。
    #: 语义是"上次**发起**探测的时间"（不是上次拿到结果的时间）：探测可能卡在引擎锁上
    #: 好几秒，按结果计时会让节流失效，切页时反复压线程池。
    ENV_PROBE_INTERVAL_MS = 5000

    def _refresh_env_notice(self, *, force: bool = False):
        """发起一轮环境探测；**本函数不做任何 IO，立即返回**。

        必须异步：AcggrAria2Engine.is_ready() 先拿引擎 RLock、再在锁内 RPC ping，
        后台下载线程持锁时主线程调它就是等锁。这里只把两个探测函数交给 EnvProber
        的线程池，结果经排队信号回来。

        渲染时机（避免"先弹后消失"）：只有拿到结果或 3s 超时才动提示条；
        探测期间不动 UI，首次进入则什么都不弹。
        """
        prober = getattr(self, "_env_prober", None)
        if prober is None:
            return

        import time as _time

        now = _time.monotonic()
        if not force and (now - self._env_probe_at) * 1000 < self.ENV_PROBE_INTERVAL_MS:
            return
        self._env_probe_at = now
        if force:
            # 强制重探仅用于下载后同步 Aria2 状态；保留用户已静音的 Redis 提示，
            # 避免每下一张图都把无关的「外部未启用 redis」再弹一遍。
            self._env_notice_muted.discard(KIND_ARIA2)

        self._env_pending = {KIND_ARIA2, KIND_REDIS}
        aria2_probe, redis_probe = self._env_probe_funcs
        generation = prober.start(aria2_probe=aria2_probe, redis_probe=redis_probe)
        # 定时器必须绑定轮次：否则上一轮的超时会在新一轮结果已到之后再触发，
        # 把刚渲染好的"正常"状态又按"不可用"画回去。过期的超时一律忽略。
        self._env_timeout_generation = generation
        self._env_probe_timeout.start()

    def _on_env_aria2(self, ok: bool):
        self._on_env_result(KIND_ARIA2, ok)

    def _on_env_redis(self, ok: bool):
        self._on_env_result(KIND_REDIS, ok)

    def _on_env_result(self, kind: str, ok: bool):
        """工作线程结果回主线程（Signal 排队连接）：区分惰性待命与真实故障。"""
        self._env_pending.discard(kind)
        ready = bool(ok)
        self._env_values[kind] = ready
        if kind == KIND_ARIA2:
            if ready:
                self._aria2_failure_recorded = False
            state = resolve_aria2_state(
                ready,
                last_error=None if ready else aria2_last_error(),
                local_failed=self._aria2_failure_recorded,
            )
            self._env_states[kind] = state
            if hasattr(self, "aria2_status_pill"):
                self.aria2_status_pill.set_state(state)
            if state == ENV_STATE_READY:
                self._render_env_notice(kind, True)
            elif state == ENV_STATE_STANDBY:
                # 正常按需待命：绝不弹出任何错误/警告 InfoBar 打扰浏览。
                self._close_env_notice(kind)
            else:
                self._render_env_notice(kind, False)
        else:
            state = ENV_STATE_READY if ready else ENV_STATE_DOWN
            self._env_states[kind] = state
            self._render_env_notice(kind, ready)
        if not self._env_pending:
            self._env_probe_timeout.stop()

    def _on_env_probe_timeout(self):
        """3s 未回：结合 ``EnvProber.busy()`` 区分「Aria2 持锁忙碌」与「未就绪」。

        后台下载持有引擎 RLock 时，``prober.busy()`` 仍为 True：此时展示微动效
        「Aria2 忙碌中（下载持锁）」而不弹出错误告警；待晚到结果通过
        ``_on_finished`` 返回后，再静默转为就绪绿态或真实未就绪态。

        **必须校验轮次**：``QTimer`` 是复用同一个的，若不比对 generation，上一轮
        的超时会在新一轮出结果之后才到，把刚画好的"正常"按"不可用"覆盖回去。
        """
        prober = getattr(self, "_env_prober", None)
        expected = getattr(self, "_env_timeout_generation", -1)
        if prober is not None and expected != prober.generation:
            return
        prober_busy = bool(prober is not None and prober.busy())
        for kind in sorted(self._env_pending):
            state = resolve_timeout_state(kind, prober_busy=prober_busy)
            self._env_states[kind] = state
            if kind == KIND_ARIA2 and hasattr(self, "aria2_status_pill"):
                self.aria2_status_pill.set_state(state)
            if state == ENV_STATE_BUSY:
                self._close_env_notice(kind)
            else:
                self._render_env_notice(kind, False)
        self._env_pending.clear()

    def _render_env_notice(self, kind: str, ok: bool):
        """按探测结果弹/收左下角 ``CustomInfoBar``（**不进布局，不挡顶栏**）。

        - 缺失：左下角一条，带「去设置」，``ENV_NOTICE_DURATION_MS`` 后自动消失；
          同一 kind 只保留一条，用户关掉后本轮不再弹（否则每 5s 探一次就等于常驻）。
        - 恢复：收起该 kind 的条并解除静音——下次真的坏了还能再提示。
        """
        if ok:
            self._close_env_notice(kind)
            self._env_notice_muted.discard(kind)
            return
        if kind in self._env_notice_muted or kind in self._env_notice_bars:
            return
        if kind == KIND_ARIA2:
            content = qtTrId("pawchive.env.aria2_down")
            level = "WARNING"
            action_text = qtTrId("pawchive_ux.env.download_settings")
            on_action = self._goto_aria2_settings
        else:
            content = qtTrId("pawchive.env.redis_down")
            level = "INFORMATION"
            action_text = qtTrId("pawchive.env.go_settings")
            on_action = self._goto_redis_settings
        self._env_notice_bars[kind] = self._show_env_notice(
            kind, content, level=level, action_text=action_text, on_action=on_action
        )
        self._place_env_notices()

    def _show_env_notice(
        self,
        kind: str,
        content: str,
        *,
        level: str,
        on_action,
        action_text: str | None = None,
    ):
        link = HyperlinkButton(
            FIF.SETTING,
            "",
            action_text or qtTrId("pawchive.env.go_settings"),
            parent=None,
        )
        link.clicked.connect(on_action)
        # 关键：用 NONE 而非 BOTTOM_LEFT。BOTTOM_LEFT manager 的 slide 动画与
        # resize eventFilter 会把 bar 拉回父窗口底边，正好压住底栏按钮组
        # （作者表格 / 过滤规则 / 打开目录 / 页码，截图现场事故）。NONE 不注册
        # 进任何 manager，位置完全由本类 _place_env_notices 按底栏上沿计算，
        # 且不影响其它页面的 BOTTOM_LEFT toast。
        bar = CustomInfoBar.show_custom(
            title="",
            content=content,
            parent=self,
            _type=level,
            ib_pos=InfoBarPosition.NONE,
            duration=self.ENV_NOTICE_DURATION_MS,
            widgets=[link],
        )
        if bar is not None:
            bar.closedSignal.connect(
                lambda _bar=bar, _kind=kind: self._on_env_notice_closed(_kind, _bar)
            )
        return bar

    def _place_env_notices(self):
        """Place env notice bars at the bottom-left inside ``content_shell``."""
        shell_rect = self.content_shell.geometry() if hasattr(self, "content_shell") else self.rect()
        x = max(_ENV_NOTICE_MARGIN, shell_rect.left() + _ENV_NOTICE_MARGIN)
        y = max(0, (shell_rect.bottom() if shell_rect.height() > 0 else self.height()) - _ENV_NOTICE_MARGIN)
        for bar in reversed(list(self._env_notice_bars.values())):
            if bar is None:
                continue
            try:
                bar.adjustSize()
                bar.move(x, max(0, y - bar.height()))
            except RuntimeError:
                continue
            y -= bar.height() + _ENV_NOTICE_SPACING
        if self._tour_overlay is not None and self._tour_overlay.isVisible():
            self._tour_overlay.raise_()

    def _on_env_notice_closed(self, kind: str, bar):
        """提示条关闭（用户叉掉或到时淡出）：从账本移除并静音该 kind。"""
        if self._env_notice_bars.get(kind) is bar:
            self._env_notice_bars.pop(kind, None)
            self._env_notice_muted.add(kind)
        self._place_env_notices()

    def _close_env_notice(self, kind: str):
        """依赖恢复：主动收起提示条；先移出账本，避免被记成"用户关闭"。"""
        bar = self._env_notice_bars.pop(kind, None)
        if bar is not None:
            bar.close()
        self._place_env_notices()

    def _on_aria2_pill_clicked(self) -> None:
        """徽章点击直达动作：正常/待命/忙碌直跳 AriaNg 下载队列，异常态原地异步重试拉起。"""
        state = self._env_states.get(KIND_ARIA2, self.aria2_status_pill.state)
        if state == ENV_STATE_DOWN:
            self._retry_aria2_engine()
            return
        self._open_aria2_panel()

    def _open_aria2_panel(self) -> bool:
        """直达 WebInterface -> AriaNg 下载队列页（并触发引擎异步拉起），绝不误导到静态设置页。"""
        for candidate in (self.parent_window, self.window()):
            if candidate is None or candidate is self:
                continue
            materialize = getattr(candidate, "_materialize_interface", None)
            if not callable(materialize):
                continue
            web_iface = materialize("web")
            if web_iface is None:
                continue
            open_ariang = getattr(web_iface, "open_ariang_tab", None)
            if callable(open_ariang):
                open_ariang()
                return True
            switch_parent = getattr(web_iface, "_switch_parent_here", None)
            if callable(switch_parent):
                switch_parent()
            else:
                switch_to = getattr(candidate, "switchTo", None)
                if callable(switch_to):
                    switch_to(web_iface)
            nav = getattr(candidate, "navigationInterface", None)
            route_key_for = getattr(candidate, "_route_key_for", None)
            set_current = getattr(nav, "setCurrentItem", None) if nav is not None else None
            if callable(set_current) and callable(route_key_for):
                set_current(route_key_for("web"))
            show_ariang = getattr(web_iface, "_show_ariang_tab", None)
            if callable(show_ariang):
                show_ariang()
            ensure_async = getattr(web_iface, "_ensure_engine_async", None)
            if callable(ensure_async):
                ensure_async()
            return True
        return False

    def _retry_aria2_engine(self) -> None:
        """真实故障态点击徽章：主线程非阻塞异步重试 ``ensure_engine(proxy=get_proxy())``。"""
        mgr = self._aria2_retry_task_mgr
        if mgr is None:
            mgr = self._aria2_retry_task_mgr = AsyncTaskManager(self)
        if mgr.is_task_running(_PAWCHIVE_ARIA2_RETRY_TASK_ID):
            return
        from core.script.aria2.engine import ensure_engine
        from core.script.aria2.settings import get_proxy

        proxy = get_proxy()
        if getattr(self, "_env_prober", None) is not None:
            self._env_prober.invalidate()
        self._env_probe_timeout.stop()
        self._env_pending.discard(KIND_ARIA2)
        self._env_states[KIND_ARIA2] = ENV_STATE_BUSY
        if hasattr(self, "aria2_status_pill"):
            self.aria2_status_pill.set_state(ENV_STATE_BUSY)
        self._close_env_notice(KIND_ARIA2)

        mgr.execute_task(
            _PAWCHIVE_ARIA2_RETRY_TASK_ID,
            TaskConfig(
                task_func=ensure_engine,
                kwargs={"proxy": proxy},
                success_callback=self._on_aria2_retry_ok,
                error_callback=self._on_aria2_retry_failed,
                tooltip_title="",
                show_success_info=False,
                show_error_info=False,
                show_tooltip=False,
                tooltip_parent=None,
            ),
        )

    def _on_aria2_retry_ok(self, _endpoint=None) -> None:
        from core.script.aria2.engine import get_engine

        self._aria2_failure_recorded = False
        clear_fn = getattr(get_engine(), "clear_error", None)
        if callable(clear_fn):
            clear_fn()
        self._env_values[KIND_ARIA2] = True
        self._env_states[KIND_ARIA2] = ENV_STATE_READY
        if hasattr(self, "aria2_status_pill"):
            self.aria2_status_pill.set_state(ENV_STATE_READY)
        self._render_env_notice(KIND_ARIA2, True)

    def _on_aria2_retry_failed(self, _error=None) -> None:
        self._aria2_failure_recorded = True
        self._env_values[KIND_ARIA2] = False
        self._env_states[KIND_ARIA2] = ENV_STATE_DOWN
        if hasattr(self, "aria2_status_pill"):
            self.aria2_status_pill.set_state(ENV_STATE_DOWN)
        self._env_notice_muted.discard(KIND_ARIA2)
        self._render_env_notice(KIND_ARIA2, False)

    def _goto_aria2_settings(self):
        self._goto_settings_page("aria2")

    def _goto_redis_settings(self):
        self._goto_settings_page("redis")

    def _goto_settings_page(self, which: str):
        """跳到「设置」页对应子标签（redis -> pawchive，aria2 / network -> general）。"""
        target_tab = "pawchive" if which == "redis" else "general"
        for candidate in (self.parent_window, self.window()):
            if candidate is None or candidate is self:
                continue
            switched = False
            setting_iface = None
            for attr in ("_ensure_and_switch", "_nav_click_handler"):
                fn = getattr(candidate, attr, None)
                if not callable(fn):
                    continue
                try:
                    setting_iface = (
                        fn("settings")() if attr == "_nav_click_handler" else fn("settings")
                    )
                    switched = True
                    break
                except Exception:  # noqa: BLE001 - 宿主实现可能不同
                    continue
            if not switched:
                continue
            if setting_iface is None:
                setting_iface = getattr(candidate, "settingInterface", None)
            nav = getattr(candidate, "navigationInterface", None)
            route_key_for = getattr(candidate, "_route_key_for", None)
            set_current = getattr(nav, "setCurrentItem", None) if nav is not None else None
            if callable(set_current) and callable(route_key_for):
                set_current(route_key_for("settings"))
            switch_subtab = getattr(setting_iface, "_switch_setting_page", None)
            if callable(switch_subtab):
                switch_subtab(target_tab)
            return
        InfoBar.info(
            title="",
            content=qtTrId("pawchive.env.go_settings_hint"),
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=4000,
            parent=self,
        )

    @staticmethod
    def _author_db_message(reason: str) -> str:
        """``pawchive_db_valid`` 的 reason → 页面文案。

        三条文案一一对应六个 reason：``missing`` 单独一条（要点"去下载"）；
        ``empty`` / ``no_rows`` 都是"库是空的、要重建"；其余（``not_sqlite`` /
        ``no_authors_table`` / ``fts_mismatch``）都是"库坏了、要重下"。
        """
        if reason == DB_REASON_MISSING:
            msg = qtTrId("pawchive.author_db.missing")
        elif reason in (DB_REASON_EMPTY, DB_REASON_NO_ROWS):
            msg = qtTrId("pawchive.author_db.empty")
        else:
            msg = qtTrId("pawchive.author_db.invalid")
        # 补一句"这跟下载引擎无关"，避免用户误以为要先去修 aria2/redis。
        return msg + "\n" + qtTrId("pawchive.author_db.gate_hint")

    def _download_authors_db(self):
        """下载预构建 pawchive.db 到 conf_dir，成功后消散遮罩。"""
        self._gate.apply_state(message=qtTrId("pawchive.author_db.downloading"), show_download=False, busy=True)
        self._table_task_mgr.execute_task(
            "pawchive_db_download",
            TaskConfig(
                task_func=_download_authors_db_task,
                success_callback=self._on_db_downloaded,
                error_callback=lambda error: self._gate.apply_state(
                    message=qtTrId("pawchive.download.failed").format(error=error), show_download=True, busy=False),
                show_success_info=False, show_error_info=False,
            ),
        )

    def _on_db_downloaded(self, result):
        if result.ready:
            self._gate_ready = True
            self._gate.dismiss(self.rect())
            if self.table_window is not None:
                self.table_window.reload()
            self._maybe_schedule_first_run_tour()
            return
        errors = "；".join(result.errors) or qtTrId("pawchive.error.unknown_reason")
        self._gate.apply_state(message=qtTrId("pawchive.download.failed_multi").format(errors=errors), show_download=True, busy=False)

    def server_mode_switch_blockers(self) -> list[str]:
        if self._download_busy:
            return ["pawchive script"]
        return []

    def _install_tab_context_menu(self) -> None:
        def build_menu(route_key: str) -> RoundMenu | None:
            if self.works_bar is None:
                return None
            tab = self.works_bar.tab_for(route_key)
            if tab is None:
                return None
            menu = RoundMenu(parent=self.tab_bar)
            if tab.service and tab.creator_id:
                open_action = Action(FIF.LINK, qtTrId("pawchive.table.open_in_browser"))
                open_action.triggered.connect(
                    lambda *_: QDesktopServices.openUrl(
                        QUrl(f"https://{domain}/{tab.service}/user/{tab.creator_id}")
                    )
                )
                menu.addAction(open_action)
            close_action = Action(FIF.CLOSE, qtTrId("danbooru.tab.close"))
            close_action.triggered.connect(lambda *_, k=route_key: self.works_bar.close_by_key(k))
            menu.addAction(close_action)
            return menu

        FluentMonkeyPatch.rbutton_menu_tabBar(self.tab_bar, build_menu)

    def _scroll_tabs(self, direction: int) -> None:
        bar = self.tab_bar.horizontalScrollBar()
        if bar.maximum() <= bar.minimum():
            return
        step = max(72, int(self.tab_bar.viewport().width() * 0.72))
        bar.setValue(bar.value() + direction * step)

    def _sync_tab_scroll_controls(self) -> None:
        if not hasattr(self, "tab_bar"):
            return
        bar = self.tab_bar.horizontalScrollBar()
        has_overflow = bar.maximum() > bar.minimum()
        self.pivot_back_btn.setEnabled(has_overflow and bar.value() > bar.minimum())
        self.pivot_forward_btn.setEnabled(has_overflow and bar.value() < bar.maximum())

    def _update_filter_badge(self) -> None:
        if not hasattr(self, "filter_badge"):
            return
        raw = str(pawchive_cfg.filterText.value or "").strip()
        rules, error = _parse_pawchive_filter_rules(raw)
        if rules is not None and error is None:
            count = int(getattr(rules, "active_rule_count", 0) or 0)
        elif error:
            count = 0
        else:
            count = len(
                [ln for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            )
        if count > 0:
            self.filter_badge.set_count(count)
            self.filter_badge.show()
            self.filter_badge.badge.raise_()
        else:
            self.filter_badge.hide()

    def _on_filter_rules_saved(self) -> None:
        """Refresh filter badge and live-re-filter every open works tab."""
        self._update_filter_badge()
        rules, error = _parse_pawchive_filter_rules(
            str(pawchive_cfg.filterText.value or "")
        )
        active_rules = None if error else rules
        bar = getattr(self, "works_bar", None)
        if bar is None:
            return
        tabs = bar.iter_tabs() if hasattr(bar, "iter_tabs") else bar._tabs.values()
        for tab in list(tabs):
            tab.apply_filter_rules(active_rules)

    def setupUi(self):
        """Build the 3-tier Fluent shell (top bar, tab strip shell, L1/L2 content shell)."""
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(14, 12, 14, 14)
        self.main_layout.setSpacing(12)

        # ---- Row 1: TitleBlock + Fluent action cluster ----
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 12, 0)
        title_row.setSpacing(6)

        self.title_block = QWidget(self)
        self.title_block.setObjectName("PawchiveTitleBlock")
        title_block_layout = QHBoxLayout(self.title_block)
        title_block_layout.setContentsMargins(16, 12, 16, 12)
        title_block_layout.setSpacing(16)
        self.title_label = SubtitleLabel("Pawchive", self.title_block)
        self.tip_line = StrongBodyLabel("", self.title_block)
        self.tip_line.setTextFormat(Qt.TextFormat.RichText)
        self.tip_line.setObjectName("PawchiveTipLine")
        self.aria2_status_pill = _Aria2StatusPill(self.title_block)
        self.aria2_status_pill.clicked.connect(self._on_aria2_pill_clicked)
        title_block_layout.addWidget(self.title_label)
        title_block_layout.addWidget(self.tip_line, 1)
        title_block_layout.addWidget(self.aria2_status_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.showTbBtn = ToggleToolButton(FIF.PEOPLE, self)
        self.showTbBtn.setMinimumHeight(50)
        self.showTbBtn.setMinimumWidth(50)
        self.showTbBtn.setIconSize(QSize(20, 20))
        self.showTbBtn.setToolTip(qtTrId("pawchive.author_db.table_title"))
        self.showTbBtn.setChecked(True)
        self.showTbBtn.clicked.connect(self._on_toggle_authors_view)

        self.extraFilterBtn = ToolButton(FIF.FILTER, self)
        self.extraFilterBtn.setMinimumHeight(50)
        self.extraFilterBtn.setMinimumWidth(46)
        self.extraFilterBtn.setIconSize(QSize(18, 18))
        self.extraFilterBtn.setToolTip(qtTrId("pawchive.filter.title"))
        self.extraFilterBtn.clicked.connect(self.show_extra_filter)
        self.filter_badge = CountBadge(parent=self, target=self.extraFilterBtn, division=2)
        self.filter_badge.hide()

        self.sort_box = ComboBox(self)
        self.sort_box.setObjectName("PawchiveGridSort")
        self.sort_box.setFixedHeight(50)
        self.sort_box.setMinimumWidth(104)
        self.sort_box.addItems([
            _tr_or("pawchive.grid.sort_newest", "Newest"),
            _tr_or("pawchive.grid.sort_oldest", "Oldest"),
        ])

        zoom_group = QVBoxLayout()
        zoom_group.setContentsMargins(2, 0, 2, 0)
        zoom_group.setSpacing(0)
        self.zoom_in_btn = ToolButton(QIcon(":/zoomin.svg"), self)
        self.zoom_in_btn.setMaximumHeight(22)
        self.zoom_out_btn = ToolButton(QIcon(":/zoomout.svg"), self)
        self.zoom_out_btn.setMaximumHeight(22)
        zoom_group.addWidget(self.zoom_in_btn)
        zoom_group.addWidget(self.zoom_out_btn)

        self.select_visible_btn = ToolButton(FIF.CHECKBOX, self)
        self.select_visible_btn.setFixedSize(44, 50)
        self.select_visible_btn.setIconSize(QSize(18, 18))
        self.select_visible_btn.setToolTip(_tr_or("pawchive.grid.select_visible", "Select visible"))

        self.openBtn = ToolButton(FIF.FOLDER, self)
        self.openBtn.setMinimumHeight(50)
        self.openBtn.setMinimumWidth(46)
        self.openBtn.setIconSize(QSize(20, 20))
        self.openBtn.setToolTip(qtTrId("pawchive.open_dir.button"))
        self.openBtn.clicked.connect(self._open_save_dir)
        self._refresh_open_btn_hint()

        self.download_btn = PrimaryToolButton(FIF.DOWNLOAD, self)
        self.download_btn.setObjectName("PawchiveGridDownload")
        self.download_btn.setMinimumHeight(50)
        self.download_btn.setMinimumWidth(80)
        self.download_btn.setIconSize(QSize(20, 20))
        self.download_btn.setToolTip(_tr_or("pawchive.grid.download_selected", "Download selected"))
        self.download_btn.setDisabled(True)
        self.batch_download_btn = self.download_btn
        self.download_badge = CountBadge(parent=self, target=self.download_btn, division=2)
        self.download_badge.hide()
        # 批量下载有确定进度（完成数/总数）：双环变种，busy 时取代 download_btn 槽位。
        self.download_ring_host = BusyRingHost.make(
            self, self.download_btn, determinate=True, object_name="PawchiveDownloadRingHost"
        )

        title_row.addWidget(self.title_block, 1)
        title_row.addWidget(self.showTbBtn)
        title_row.addWidget(self.extraFilterBtn)
        title_row.addWidget(self.sort_box)
        title_row.addLayout(zoom_group)
        title_row.addWidget(self.select_visible_btn)
        title_row.addWidget(self.openBtn)
        title_row.addWidget(self.download_btn)
        title_row.addWidget(self.download_ring_host, 0, Qt.AlignVCenter)
        self.main_layout.addLayout(title_row)

        # ---- Row 2: Independent tab shell ----
        self.pivot_shell = QFrame(self)
        self.pivot_shell.setObjectName("PawchivePivotShell")
        self.pivot_shell.setMinimumHeight(34)
        pivot_shell_layout = QHBoxLayout(self.pivot_shell)
        pivot_shell_layout.setContentsMargins(0, 0, 0, 0)
        pivot_shell_layout.setSpacing(10)

        self.normal_tabs_group = QFrame(self.pivot_shell)
        self.normal_tabs_group.setObjectName("PawchiveNormalTabsGroup")
        normal_group_layout = QHBoxLayout(self.normal_tabs_group)
        normal_group_layout.setContentsMargins(8, 2, 8, 2)
        normal_group_layout.setSpacing(6)

        self.pivot_back_btn = TransparentToolButton(FIF.LEFT_ARROW, self.normal_tabs_group)
        self.pivot_back_btn.setObjectName("PawchivePivotScrollButton")
        self.pivot_back_btn.setFixedSize(18, 18)
        self.pivot_back_btn.setIconSize(QSize(14, 14))
        self.pivot_back_btn.clicked.connect(lambda: self._scroll_tabs(-1))

        self.tab_strip = QFrame(self.normal_tabs_group)
        self.tab_strip.setObjectName("PawchiveTabStrip")
        strip_layout = QHBoxLayout(self.tab_strip)
        strip_layout.setContentsMargins(0, 0, 0, 0)
        strip_layout.setSpacing(0)

        self.tab_bar = AccentTabBar(self.tab_strip)
        self.tab_bar.setObjectName("PawchivePivotScrollArea")
        self.tab_bar.view.setObjectName("PawchivePivotTabBarView")
        self.tab_bar.setScrollable(True)
        self.tab_bar.setTabMaximumWidth(200)
        self.tab_bar.setTabMinimumWidth(96)
        self.tab_bar.setTabShadowEnabled(False)
        self.tab_bar.setAddButtonVisible(False)
        self.tab_bar.setCloseButtonDisplayMode(TabCloseButtonDisplayMode.ON_HOVER)
        self.tab_bar.enableTransparentBackground()
        self.tab_bar.itemLayout.setContentsMargins(0, 5, 0, 5)
        self.tab_bar.itemLayout.setSpacing(6)
        self.tab_bar.setFixedHeight(40)
        self.tab_strip.tab_bar = self.tab_bar
        strip_layout.addWidget(self.tab_bar, 1)

        self.pivot_forward_btn = TransparentToolButton(FIF.RIGHT_ARROW, self.normal_tabs_group)
        self.pivot_forward_btn.setObjectName("PawchivePivotScrollButton")
        self.pivot_forward_btn.setFixedSize(18, 18)
        self.pivot_forward_btn.setIconSize(QSize(14, 14))
        self.pivot_forward_btn.clicked.connect(lambda: self._scroll_tabs(1))

        self.count_label = QLabel("0 / 0", self.normal_tabs_group)
        self.count_label.setObjectName("PawchiveGridCount")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_label.hide()

        normal_group_layout.addWidget(self.pivot_back_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        normal_group_layout.addWidget(self.tab_strip, 1)
        normal_group_layout.addWidget(self.pivot_forward_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        pivot_shell_layout.addWidget(self.normal_tabs_group, 1)
        self.pivot_shell.hide()
        self.main_layout.addWidget(self.pivot_shell)

        tab_scroll_bar = self.tab_bar.horizontalScrollBar()
        tab_scroll_bar.rangeChanged.connect(lambda *_args: self._sync_tab_scroll_controls())
        tab_scroll_bar.valueChanged.connect(lambda *_args: self._sync_tab_scroll_controls())

        # ---- Row 3: Content shell (Page 0 = L1 authors, Page 1 = L2 works) ----
        self.content_shell = QFrame(self)
        self.content_shell.setObjectName("PawchiveContentShell")
        content_layout = QVBoxLayout(self.content_shell)
        content_layout.setContentsMargins(12, 12, 12, 12)
        content_layout.setSpacing(6)

        self.content_stack = QStackedWidget(self.content_shell)
        self.table_window = PawchiveTableView(
            PawchiveAuthorsDb(authors_db_path()),
            self,
            update_store=self._creator_updates,
        )
        self.table_inited = True
        self.works_bar = PawchiveTabsBar(
            self,
            tab_bar=self.tab_bar,
            toolbar_widgets={
                "count_label": self.count_label,
                "sort_box": self.sort_box,
                "zoom_in_btn": self.zoom_in_btn,
                "zoom_out_btn": self.zoom_out_btn,
                "select_visible_btn": self.select_visible_btn,
                "download_btn": self.download_btn,
                "download_badge": self.download_badge,
            },
        )
        self.works_bar.request_close.connect(self.works_bar.close_current)
        self.works_bar.active_tab_changed.connect(self._on_works_active_tab_changed)
        self.works_bar.tab_activated.connect(self._on_tab_bar_clicked)
        self.works_bar.open_post_dir_requested.connect(self._on_open_post_dir_requested)
        self._install_tab_context_menu()

        self.content_stack.addWidget(self.table_window)
        self.content_stack.addWidget(self.works_bar)
        self.content_stack.setCurrentWidget(self.table_window)
        content_layout.addWidget(self.content_stack, 1)

        self.page_nav = PawchivePageNav(self.content_shell)
        self.page_nav.page_requested.connect(self._on_page_nav_requested)
        self.page_nav.hide()
        self.content_shell.installEventFilter(self)

        self.main_layout.addWidget(self.content_shell, 1)
        self._apply_shell_theme()
        self._update_filter_badge()
        self._sync_tip_line()
        self._place_page_nav()

    def _apply_shell_theme(self, *_args) -> None:
        """Apply theme QSS to the Pawchive shell, tab strip and pagination control."""
        try:
            from shiboken6 import isValid as _qt_is_valid
        except ImportError:
            def _qt_is_valid(obj) -> bool:
                return obj is not None
        if not _qt_is_valid(self):
            return
        builder = getattr(
            pawchive_style,
            "build_pawchive_shell_stylesheet",
            pawchive_style.build_bottom_bar_stylesheet,
        )
        try:
            self.setStyleSheet(builder())
        except Exception:  # noqa: BLE001 - missing theme section must not break page
            pass
        if hasattr(self, "tab_bar") and _qt_is_valid(self.tab_bar):
            tokens = read_templated_qss_tokens(TAB_STRIP_QSS_PATH, current_tab_theme_name())
            palette = pawchive_style.PawchiveUiPalette.current()
            self.tab_bar.apply_palette(
                text=pawchive_style.qcolor_from_css(palette.text),
                accent=QColor(tokens["TAB_ACCENT"]),
            )
        nav = getattr(self, "page_nav", None)
        if nav is not None and _qt_is_valid(nav):
            nav.apply_theme()
            self._place_page_nav()
        pill = getattr(self, "aria2_status_pill", None)
        if pill is not None and _qt_is_valid(pill) and pill.state != ENV_STATE_UNKNOWN:
            pill.apply_theme()
        table_win = getattr(self, "table_window", None)
        if table_win is not None and _qt_is_valid(table_win):
            table_win.apply_theme()
        self._update_filter_badge()
        self._sync_tip_line()

    def _pawchive_save_path(self) -> p.Path:
        from core.script import conf as script_conf

        section = getattr(script_conf, "pawchive", None) or {}
        raw = str(section.get("sv_path") or "").strip()
        return p.Path(raw) if raw else p.Path(DEFAULT_PAWCHIVE_SAVE_PATH)

    @staticmethod
    def _tab_author_context(tab) -> tuple[str, str, str, tuple[str, ...]]:
        """Extract ``(service, author_name, creator_id, extra_names)`` from an L2 works tab."""
        if tab is None:
            return ("", "", "", ())
        raw_author = str(getattr(tab, "author_name", "") or "")
        author_name = raw_author.strip()
        creator_id = str(
            getattr(tab, "creator_id", "") or getattr(tab, "author_id", "") or ""
        ).strip()
        service = str(getattr(tab, "service", "") or "").strip()
        extra: list[str] = []
        if raw_author and raw_author != author_name:
            extra.append(raw_author)

        groups = (
            getattr(tab, "_raw_groups", None)
            or getattr(tab, "_loaded_groups", None)
            or getattr(getattr(tab, "grid", None), "_post_groups", None)
            or ()
        )
        for grp in groups:
            grp_creator = str(getattr(grp, "creator_name", "") or "")
            if grp_creator.strip():
                extra.append(grp_creator)
            items = getattr(grp, "items", None) or ()
            if not items:
                continue
            post = getattr(items[0], "post", None)
            if post is None:
                continue
            p_name = str(getattr(post, "creator_name", "") or "")
            if p_name.strip():
                extra.append(p_name)
            p_cid = str(
                getattr(post, "creator_id", "") or getattr(post, "user", "") or ""
            ).strip()
            if p_cid:
                if not creator_id:
                    creator_id = p_cid
                elif p_cid != creator_id:
                    extra.append(p_cid)
            p_svc = str(getattr(post, "service", "") or "").strip()
            if p_svc and not service:
                service = p_svc

        dedup_extra = tuple(
            dict.fromkeys(
                name
                for name in extra
                if name and name.strip() not in ("", author_name, creator_id)
                or (name != name.strip() and name.strip())
            )
        )
        return (service, author_name, creator_id, dedup_extra)

    def _active_tab_save_dir(self) -> p.Path | None:
        """L2 下当前作者 tab 的落盘目录 ``<save>/<作者名或id>_<service>``；不在 L2/目录不存在返回 None。"""
        from core.website.pawchive.service import (
            _is_existing_dir,
            _safe_relative_subpath,
            resolve_existing_author_dir,
        )

        stack = getattr(self, "content_stack", None)
        works_bar = self.works_bar
        if stack is None or works_bar is None or stack.currentWidget() is not works_bar:
            return None
        tab = works_bar.active_tab()
        if tab is None:
            return None
        base_path = self._pawchive_save_path()
        service, author_name, creator_id, extra_names = self._tab_author_context(tab)
        resolved = resolve_existing_author_dir(
            base_path,
            service=service,
            author_name=author_name,
            creator_id=creator_id,
            extra_names=extra_names,
        )
        if resolved is not None:
            return resolved
        last_dir_name = str(getattr(tab, "_last_download_dir_name", "") or "").strip()
        if last_dir_name and _is_existing_dir(base_path):
            last_candidate = _safe_relative_subpath(base_path, last_dir_name)
            if _is_existing_dir(last_candidate):
                return last_candidate
        return None

    def _resolved_open_save_dir(self) -> p.Path:
        """openBtn 目标：当前作者目录优先，缺省回落到默认保存目录。"""
        return self._active_tab_save_dir() or self._pawchive_save_path()

    def _resolve_post_open_dir(self, group, *, tab=None) -> tuple[p.Path | None, p.Path]:
        """Pure path-resolution seam for clicking a post's ``已下载 N/M`` badge.

        Returns ``(existing_dir_or_none, expected_post_dir)`` without touching the filesystem
        write path or spawning any folder opener.
        """
        from core.website.pawchive.service import (
            build_post_target_dir,
            resolve_existing_post_dir,
        )

        if tab is None and self.works_bar is not None:
            tab = self.works_bar.active_tab()
        base_path = self._pawchive_save_path()
        tab_service, tab_author, tab_cid, tab_extra = self._tab_author_context(tab)

        post_id = str(getattr(group, "post_id", "") or "")
        title = str(getattr(group, "title", "") or "")
        published = str(getattr(group, "published", "") or "")
        items = list(getattr(group, "items", None) or ())
        first_post = getattr(items[0], "post", None) if items else None
        post_author = ""
        post_cid = ""
        post_service = ""
        if first_post is not None:
            if not post_id:
                post_id = str(getattr(first_post, "post_id", "") or "")
            if not title:
                title = str(getattr(first_post, "title", "") or "")
            if not published:
                published = str(getattr(first_post, "published", "") or "")
            post_author = str(getattr(first_post, "creator_name", "") or "")
            post_cid = str(
                getattr(first_post, "creator_id", "")
                or getattr(first_post, "user", "")
                or ""
            ).strip()
            post_service = str(getattr(first_post, "service", "") or "").strip()

        service = tab_service or post_service
        author_name = tab_author or post_author.strip()
        creator_id = tab_cid or post_cid
        extra_list = [name for name in (post_author, *tab_extra) if str(name or "").strip()]
        if post_cid and post_cid != creator_id:
            extra_list.append(post_cid)
        extra_names = tuple(dict.fromkeys(extra_list))

        resolved = resolve_existing_post_dir(
            base_path,
            service=service,
            post_id=post_id,
            title=title,
            published=published,
            author_name=author_name,
            creator_id=creator_id,
            extra_names=extra_names,
        )
        if (author_name or creator_id) and service:
            expected = build_post_target_dir(
                base_path,
                service=service,
                title=title,
                published=published,
                author_name=author_name,
                creator_id=creator_id,
            )
        else:
            expected = base_path
        return (resolved, expected)

    def _set_download_ring(self, busy: bool, *, done: int = 0, total: int = 0) -> None:
        """批量下载环：busy 时 download_btn → 双环（底环=完成比例），徽标让位不盖在环上。"""
        host = self.download_ring_host
        self._download_ring_busy = bool(busy)
        if busy:
            self.download_badge.hide()
            host.set_value(int(done * 100 / total) if total > 0 else 0)
            host.set_busy(True)
            return
        host.set_busy(False)
        host.set_value(0)
        if self.works_bar is not None:
            self.works_bar._sync_shared_toolbar()

    def _enforce_ring_badge_hidden(self) -> None:
        """环忙碌期间 L1/L2/tab 切换触发的工具栏同步会重新显示徽标，这里压回去。"""
        if getattr(self, "_download_ring_busy", False):
            self.download_badge.hide()

    def _refresh_open_btn_hint(self) -> None:
        label = qtTrId("pawchive.open_dir.button")
        try:
            self.openBtn.setToolTip(f"{label}\n{self._resolved_open_save_dir()}")
        except Exception:  # noqa: BLE001
            self.openBtn.setToolTip(label)

    def _invoke_folder_opener(self, path: p.Path) -> None:
        """Thin execution shell for opening a local directory (injectable for zero-side-effect tests)."""
        opener = getattr(self, "_folder_opener", None)
        target = p.Path(path)
        if callable(opener):
            opener(target)
            return
        curr_os.open_folder(target)

    def _open_existing_dir(
        self,
        path: p.Path | None,
        *,
        missing_hint_path: p.Path | None = None,
    ) -> bool:
        if path is None or not path.is_dir():
            shown = missing_hint_path if missing_hint_path is not None else (
                path if path is not None else self._pawchive_save_path()
            )
            InfoBar.warning(
                title="",
                content=qtTrId("pawchive.open_save_dir.missing").format(path=str(shown)),
                orient=Qt.Horizontal,
                position=InfoBarPosition.TOP,
                duration=6000,
                parent=self,
            )
            return False
        custom_opener = getattr(self, "_folder_opener", None)
        task_mgr = getattr(self, "_table_task_mgr", None)
        if task_mgr is None or callable(custom_opener):
            self._open_folder_sync(path)
            return True
        self._open_dir_task_seq = int(getattr(self, "_open_dir_task_seq", 0)) + 1
        task_mgr.execute_task(
            f"pawchive_open_save_dir_{self._open_dir_task_seq}",
            TaskConfig(
                task_func=lambda _p=path: self._invoke_folder_opener(_p),
                success_callback=None,
                error_callback=self._on_open_dir_failed,
                show_success_info=False,
                show_error_info=False,
                show_tooltip=False,
            ),
        )
        return True

    def _open_save_dir(self) -> None:
        path = self._resolved_open_save_dir()
        self._open_existing_dir(path if path.is_dir() else None, missing_hint_path=path)

    def _on_open_post_dir_requested(self, tab_or_group, group=None) -> bool:
        if group is None:
            tab = self.works_bar.active_tab() if self.works_bar is not None else None
            target_group = tab_or_group
        else:
            tab = tab_or_group
            target_group = group
        resolved, expected = self._resolve_post_open_dir(target_group, tab=tab)
        return self._open_existing_dir(resolved, missing_hint_path=expected)

    def _open_folder_sync(self, path) -> None:
        try:
            self._invoke_folder_opener(path)
        except OSError as exc:
            self._on_open_dir_failed(str(exc))

    def _on_open_dir_failed(self, error) -> None:
        InfoBar.error(
            title="",
            content=qtTrId("pawchive.open_save_dir.failed").format(error=error),
            orient=Qt.Horizontal,
            position=InfoBarPosition.TOP,
            duration=5000,
            parent=self,
        )

    def show_extra_filter(self):
        if getattr(self, "_filter_dialog", None) is not None:
            return
        self.extraFilterBtn.setEnabled(False)
        dialog = FilterRulesDialog(
            self.window() or self,
            on_saved=self._on_filter_rules_saved,
        )
        self._filter_dialog = dialog

        def _on_closed(_code: int = 0, dlg=dialog) -> None:
            if getattr(self, "_filter_dialog", None) is dlg:
                self._filter_dialog = None
            self.extraFilterBtn.setEnabled(True)
            dlg.deleteLater()

        dialog.finished.connect(_on_closed)
        dialog.open()

    def show_pawchive_table(self):
        self._switch_to_l1()
        if self.table_window is not None:
            self.table_window.present()
        self._ensure_fts_background()

    def _on_fts_failed(self, error_message: str):
        InfoBar.error(
            title="",
            content=qtTrId("pawchive.author_db.index_failed").format(error_message=error_message),
            orient=Qt.Horizontal,
            position=InfoBarPosition.TOP,
            duration=6000,
            parent=self,
        )
