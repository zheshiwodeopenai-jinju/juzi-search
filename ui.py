import os
import json
import time
import threading
import subprocess
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QSize, QUrl, QSettings, QEvent, QBuffer, QIODevice
from PySide6.QtGui import QPixmap, QShortcut, QKeySequence, QDesktopServices, QImageReader
from PySide6.QtWidgets import (
    QWidget, QFrame, QMessageBox, QApplication, QLineEdit, QCheckBox, QComboBox,
    QProgressBar, QStackedWidget, QScrollArea, QListWidget, QListWidgetItem, QAbstractItemView,
    QMenu, QFileDialog, QButtonGroup, QSizePolicy
)
import art
import library
from art import BLUE, MUTED, INK
from widgets import STYLE, label, layout, line, button, file_size, short_date, ResultPainter
from worker import Background, due
from preview_cache import file_key, prefix

PAGE = 60
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif")
PLACEHOLDER = "搜客户、正文或文件名，空格分隔关键词"
ALL = [("", "全部文件", "stack", "total"), ("PDF", "PDF 文件", "pdf", "pdf"),
       ("CDR", "CDR 文件", "cdr", "cdr"), ("AI", "AI 文件", "ai", "ai"),
       ("PSD", "PSD 文件", "psd", "psd"), ("warn", "需检查", "warn", "warn")]


class Window(QWidget):
    progress = Signal(object)
    completed = Signal(str)
    results = Signal(object)
    preview = Signal(object)

    scheduled = Signal(str)

    def __init__(self, path, manage_schedule=False, background=False):
        super().__init__()
        self.db = library.initialize(path)
        self.manage_schedule = manage_schedule
        self.background = background
        self.schedule_guard = threading.Lock()
        self.schedule_task = None
        self.schedule_version = 0
        self.scheduled.connect(self._schedule_result)
        self.suppress_auto = False
        self.editing = False
        self.waiting_roots = set()
        self.maintenance = Path(path).with_name("fullscan.active")
        self.reindexing = self._repair_active()
        self.customers = []
        self.settings = QSettings(str(Path(path).with_name("settings.ini")), QSettings.IniFormat)
        self.setObjectName("main")
        self.setWindowTitle("桔子搜索")
        self.setAcceptDrops(True)
        self.setMinimumSize(960, 610)
        available = self.screen().availableGeometry()
        self.resize(min(1230, available.width()-25), min(795, available.height()-60))
        self.kind = ""
        self.customer_id = None
        self.roots = []
        self.grouped = False
        self.image = None
        self.last_search = None
        self.offset = self.token = self.total = 0
        self.current_preview = None
        self.original_pix = None
        self.recent_images = OrderedDict()
        self.viewer_key = None
        self.viewer = None
        self.progress.connect(self._progress)
        self.completed.connect(self._done)
        self.results.connect(self._show_hits)
        self.preview.connect(self._show_image)
        self.bg = Background(path, self)
        self.debounce = QTimer(self, singleShot=True, interval=160)
        self.debounce.timeout.connect(self._search)
        self.auto_timer = QTimer(self, interval=60_000)
        self.auto_timer.timeout.connect(self._automatic)
        self.tick = QTimer(self, interval=1600)
        self.tick.timeout.connect(self._tick)
        self.repair_timer = QTimer(self, interval=5000)
        self.repair_timer.timeout.connect(self._repair_tick)
        self.dirty = False
        self._build()
        self._refresh_roots()
        self._stats()
        self.auto_timer.start()
        if not self.background:
            self._search()
            if self.roots:
                self._configure_schedule()
            if self.reindexing:
                self.repair_timer.start()
                self._repair_tick()
            QTimer.singleShot(100, self._automatic)
        for key, action in (("Ctrl+F", self._focus_search), ("Ctrl+O", self._choose),
                            ("F5", self._start), ("Escape", self._escape)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(action)
        self.query.setFocus()
        QApplication.instance().installEventFilter(self)

    def _build(self):
        shell = layout(self)
        outer = layout(horizontal=True)
        shell.addLayout(outer, 1)
        footer = QFrame(objectName="signature")
        footer.setStyleSheet("QFrame#signature {background:#FFFAF2;border-top:1px solid #F2E4D0;}")
        bar = layout(footer, (25, 5, 27, 5), 14, True)
        bar.addWidget(label("金桔图文广告", 14, "#9A5015", True))
        self.phone = button("15288208592", "copy", self._copy_phone, flat=True, size=14)
        self.phone.setFixedWidth(142)
        self.phone.setStyleSheet("QPushButton{color:#934609;font-size:13px;font-weight:600;}"
                                 "QPushButton:hover{background:#FDEBD4;}")
        self.phone.setToolTip("点击复制联系电话")
        bar.addWidget(self.phone)
        bar.addStretch()
        bar.addWidget(label("接各类批量数据，ai图转矢量，开发各类插件 + 软件 + 小程序", 13, "#825636"))
        bar.addWidget(line(True))
        connect_ai = button(" AI 接入", "link", self._connect_ai, flat=True, size=15)
        connect_ai.setToolTip("复制本机 MCP 配置，在聊天窗口中搜索和打开文件")
        connect_ai.setStyleSheet("QPushButton{font-size:13px;color:#2859DB;font-weight:600;}")
        bar.addWidget(connect_ai)
        shell.addWidget(footer)
        rail = QWidget(objectName="rail")
        rail.setFixedWidth(221)
        outer.addWidget(rail)
        self.sidebar = sidebar = layout(rail, (16, 22, 16, 16), 5)
        brand = layout(margin=(6, 0, 0, 13), gap=10, horizontal=True)
        logo = label()
        logo.setPixmap(art.svg(art.LOGO, 37))
        brand.addWidget(logo)
        brand.addWidget(label("桔子搜索", 21, INK, True))
        brand.addStretch()
        sidebar.addLayout(brand)
        self.nav = {}
        for k, title, sym, _ in ALL:
            b = button("  " + title, sym, flat=True, size=19)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setFixedHeight(39)
            row = layout(b, (0, 0, 13, 0), horizontal=True)
            row.addStretch()
            counter = label("0", 13, MUTED)
            counter.setAttribute(Qt.WA_TransparentForMouseEvents)
            row.addWidget(counter)
            self.nav[k] = b, counter
            b.clicked.connect(lambda checked=False, key=k: self._filter(key))
            sidebar.addWidget(b)
        sidebar.addSpacing(4)
        sidebar.addWidget(line())
        sidebar.addSpacing(4)
        head = layout(margin=(9,0,2,0), horizontal=True)
        self.customer_total = label("客户", 13, MUTED, True)
        head.addWidget(self.customer_total)
        head.addStretch()
        self.add_mini = button("", "add", self._choose, flat=True)
        self.add_mini.setToolTip("新建客户")
        self.add_mini.setAccessibleName("新建客户")
        head.addWidget(self.add_mini)
        sidebar.addLayout(head)
        self.client_filter = QLineEdit()
        self.client_filter.setAcceptDrops(False)
        self.client_filter.setClearButtonEnabled(True)
        self.client_filter.setPlaceholderText("查找客户")
        self.client_filter.setFixedHeight(33)
        self.client_filter.setStyleSheet("font-size:13px;padding:3px 7px;background:white;")
        self.client_filter.textChanged.connect(self._filter_list)
        sidebar.addWidget(self.client_filter)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root_list = QWidget()
        root_list.setStyleSheet("QWidget#rootList{background:transparent;}")
        root_list.setObjectName("rootList")
        self.locations = layout(root_list, gap=4)
        scroll.setWidget(root_list)
        sidebar.addWidget(scroll, 1)
        self.problem = button("有目录无法访问", "warn", self._disconnected, flat=True)
        self.problem.setStyleSheet("color:#AE640E")
        sidebar.addWidget(self.problem)
        sidebar.addWidget(line())
        info = layout(margin=(6, 8, 5, 0), gap=10)
        self.status = label("", 13, MUTED)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        info.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        self.bar.hide()
        info.addWidget(self.bar)
        self.schedule_tip = label("", 12, "#A35B08", wrap=True)
        self.schedule_tip.hide()
        info.addWidget(self.schedule_tip)
        self.auto = QCheckBox("每 12 小时自动同步")
        self.auto.setToolTip("添加客户后启用 Windows 计划任务，关闭窗口后也能同步。取消勾选会移除该任务。")
        self.auto.setCursor(Qt.PointingHandCursor)
        self.auto.setChecked(self.settings.value("automatic", True, bool))
        self.auto.toggled.connect(self._auto_changed)
        info.addWidget(self.auto)
        self.refresh = button("  立即同步", "refresh", self._toggle_scan)
        self.refresh.setToolTip("重新查找新增、修改或已删除的文件  F5")
        info.addWidget(self.refresh)
        sidebar.addLayout(info)
        main = layout(margin=(27, 24, 27, 19), gap=18)
        outer.addLayout(main, 1)
        head = layout(horizontal=True, gap=15)
        self.query = QLineEdit()
        self.query.setMaxLength(200)
        self.query.setFixedHeight(47)
        self.query.setClearButtonEnabled(True)
        self.query.setAcceptDrops(False)
        self.query.addAction(art.icon("search", MUTED, 21), QLineEdit.LeadingPosition)
        self.query.setPlaceholderText(PLACEHOLDER)
        self.query.textChanged.connect(self._changed)
        self.query.returnPressed.connect(self._search)
        head.addWidget(self.query, 1)
        self.only = QCheckBox("仅搜正文")
        self.only.setCursor(Qt.PointingHandCursor)
        self.only.toggled.connect(self._reset)
        head.addWidget(self.only)
        self.image_button = button(" 以图搜图", "image", self._image_menu, size=19)
        self.image_button.setFixedSize(117, 46)
        self.image_button.setToolTip("拖入图片，或按 Ctrl+V 粘贴截图")
        head.addWidget(self.image_button)
        self.add = button("  新建客户", "add", self._choose, primary=True, size=19)
        self.add.setFixedSize(139, 46)
        head.addWidget(self.add)
        main.addLayout(head)
        self.reference = QFrame(objectName="reference")
        ref = layout(self.reference, (11, 7, 11, 7), 12, True)
        self.thumb = label()
        self.thumb.setFixedSize(72, 52)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet("background:white; border-radius:5px;")
        ref.addWidget(self.thumb)
        desc = layout(gap=3)
        desc.addWidget(label("按图片相似度排序", 14, BLUE, True))
        hint = label("拖入新图片或按 Ctrl+V 替换参考图", 12, MUTED)
        desc.addWidget(hint)
        ref.addLayout(desc, 1)
        clear = button(" 退出图片搜索", "clear", self._clear_image, flat=True)
        ref.addWidget(clear)
        self.reference.hide()
        main.addWidget(self.reference)
        self.pages = QStackedWidget()
        main.addWidget(self.pages, 1)
        self.start = QWidget()
        self.pages.addWidget(self.start)
        welcome = layout(self.start)
        welcome.addStretch(5)
        pic = label()
        pic.setPixmap(art.svg(art.EMPTY, 241, 158))
        welcome.addWidget(pic, 0, Qt.AlignHCenter)
        welcome.addSpacing(23)
        welcome.addWidget(label("先新建一位客户", 24, INK, True), 0, Qt.AlignHCenter)
        welcome.addSpacing(13)
        welcome.addWidget(label("为客户选择文件夹，自动收录 PDF、CDR、AI 和 PSD 文件。", 15, MUTED), 0, Qt.AlignHCenter)
        welcome.addSpacing(6)
        welcome.addWidget(label("输入文字、拖入图片或按 Ctrl+V 粘贴截图，查找原稿。", 15, MUTED), 0, Qt.AlignHCenter)
        welcome.addSpacing(27)
        choose = button("  新建客户", "add", self._choose, primary=True, size=20)
        choose.setFixedSize(176, 47)
        welcome.addWidget(choose, 0, Qt.AlignHCenter)
        welcome.addStretch(6)
        trust = layout(horizontal=True, gap=7)
        shield = label()
        shield.setPixmap(art.icon("shield","#178972").pixmap(18,18))
        trust.addStretch()
        trust.addWidget(shield)
        trust.addWidget(label("本机离线识别    ·    支持图片文字和转曲字    ·    保留原文件", 13, MUTED))
        trust.addStretch()
        welcome.addLayout(trust)
        welcome.addSpacing(12)
        library_page = QWidget()
        self.pages.addWidget(library_page)
        content = layout(library_page, gap=15)
        filters = layout(horizontal=True, gap=10)
        self.heading = label("", 20, INK, True)
        self.heading.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        filters.addWidget(self.heading, 1)
        self.retry_all = button("重新识别", "refresh", self._retry_all, flat=True, size=15)
        filters.addWidget(self.retry_all)
        self.sort = QComboBox()
        self.sort.addItems(["最近修改", "最早修改", "按名称"])
        self.sort.setFixedSize(109, 33)
        self.sort.setCursor(Qt.PointingHandCursor)
        self.sort.currentIndexChanged.connect(self._reset)
        filters.addWidget(self.sort)
        pill = QFrame(objectName="pill")
        chooser = layout(pill, 3, 2, True)
        group = QButtonGroup(self)
        for checked, title in ((False,"文件"), (True,"文件夹")):
            toggle = button(title)
            toggle.setCheckable(True)
            toggle.setChecked(not checked)
            toggle.clicked.connect(lambda _, on=checked:self._group(on))
            toggle.setToolTip("每个命中目录只显示一次" if checked else "显示每份匹配的设计文件")
            group.addButton(toggle)
            chooser.addWidget(toggle)
        filters.addWidget(pill)
        content.addLayout(filters)
        center = layout(gap=17, horizontal=True)
        content.addLayout(center, 1)
        result_column = layout(gap=8)
        center.addLayout(result_column, 1)
        self.view = QListWidget()
        self.view.setMouseTracking(True)
        self.view.setUniformItemSizes(True)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.delegate = ResultPainter(self.view)
        self.view.setItemDelegate(self.delegate)
        self.view.currentItemChanged.connect(self._selected)
        self.view.itemActivated.connect(self._reveal)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._result_menu)
        result_column.addWidget(self.view, 1)
        self.empty = label("", 16, MUTED)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        result_column.addWidget(self.empty, 1)
        pager = layout(horizontal=True, gap=8)
        self.count_text = label("", 13, MUTED)
        pager.addWidget(self.count_text)
        pager.addStretch()
        self.prev = button("", "left", lambda: self._page(-1), flat=True)
        self.next = button("", "right", lambda: self._page(1), flat=True)
        self.prev.setToolTip("上一页")
        self.next.setToolTip("下一页")
        self.position = label("", 13, MUTED)
        for el in (self.prev, self.position, self.next):
            pager.addWidget(el)
        result_column.addLayout(pager)
        self.panel = QFrame(objectName="panel")
        self.panel.setFixedWidth(302)
        center.addWidget(self.panel)
        detail = layout(self.panel, 17, 10)
        top = layout(horizontal=True)
        self.page_title = label("预览", 13, MUTED, True)
        top.addWidget(self.page_title)
        top.addStretch()
        self.redo = button("重新识别", "refresh", self._retry_one, flat=True, size=14)
        self.redo.setStyleSheet("font-size:12px;")
        top.addWidget(self.redo)
        detail.addLayout(top)
        self.picture = label("", 13, MUTED)
        self.picture.setStyleSheet("background:white; border-radius:9px; color:#8090AA; font-size:13px;")
        self.picture.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.picture.setMinimumHeight(26)
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setCursor(Qt.PointingHandCursor)
        self.picture.setToolTip("点击放大，查看整幅、分稿和其他页面")
        detail.addWidget(self.picture, 1)
        self.inspect = button("查看整幅", "search", self._inspect, flat=True, size=15)
        self.inspect.setFixedHeight(28)
        self.inspect.setStyleSheet("font-size:13px; color:#2757D4; background:#EAF0FF;")
        detail.addWidget(self.inspect)
        self.filename = label("", 15, INK, True)
        self.metadata = label("", 12, MUTED)
        self.message = label("", 12, "#94530F", wrap=True)
        self.message.setMaximumHeight(44)
        for el in (self.filename, self.metadata, self.message):
            detail.addWidget(el)
        detail.addWidget(line())
        box = layout(horizontal=True)
        self.path_label = label("所在文件夹", 12, MUTED)
        box.addWidget(self.path_label)
        box.addStretch()
        copy = button("复制路径", "copy", self._copy, flat=True, size=14)
        copy.setStyleSheet("font-size:12px;color:#2958D6;")
        box.addWidget(copy)
        self.copy_button = copy
        detail.addLayout(box)
        self.location = label("", 13, INK)
        self.location.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail.addWidget(self.location)
        self.reveal = button("  打开所在文件夹", "folder", self._reveal, primary=True)
        self.open_file = button("  打开文件", "go", self._open)
        for btn in (self.reveal, self.open_file):
            btn.setFixedHeight(41)
            detail.addWidget(btn)
        self.panel.hide()

    def _copy_phone(self):
        QApplication.clipboard().setText("15288208592")
        self.phone.setText("号码已复制")
        QTimer.singleShot(1300, lambda: self.phone.setText("15288208592"))

    def _refresh_roots(self):
        self.roots = self.db.execute("SELECT * FROM roots ORDER BY id").fetchall()
        while self.locations.count():
            old = self.locations.takeAt(0).widget()
            if old:
                old.deleteLater()
        self.customers = self.db.execute("SELECT * FROM customers ORDER BY name COLLATE NOCASE").fetchall()
        self.customer_total.setText(f"客户  {len(self.customers)}")
        self.client_filter.setVisible(len(self.customers) > 5)
        if len(self.customers) <= 5:
            self.client_filter.clear()
        if not self.customers:
            self.locations.addWidget(label("  暂未添加客户", 13, "#8390A6"))
        for customer in self.customers:
            row = QWidget()
            row.setProperty("customer", customer["search_name"])
            rowbox = layout(row, gap=1, horizontal=True)
            cid, title = customer["id"], customer["name"]
            dirs = [r for r in self.roots if r["customer_id"] == cid]
            b = button("", "warn" if any(r["error"] for r in dirs) else "folder", flat=True, size=16)
            b.setObjectName("root")
            b.setText(" " + b.fontMetrics().elidedText(title, Qt.ElideRight, 101))
            b.setToolTip(title + f"  ·  {len(dirs)} 个目录\n" + "\n".join(r["path"] for r in dirs))
            b.setCheckable(True)
            b.setChecked(self.customer_id == cid)
            b.clicked.connect(lambda _, key=cid: self._root(key))
            rowbox.addWidget(b, 1)
            more = button("", "more", flat=True)
            more.setFixedSize(27,30)
            more.setToolTip("管理文件夹、同步或移除客户")
            more.clicked.connect(lambda _, ctl=more, item=customer: self._customer_menu(ctl, item))
            rowbox.addWidget(more)
            self.locations.addWidget(row)
        self.locations.addStretch()
        self._filter_list()
        self.problem.setVisible(any(r["error"] for r in self.roots))
        self.pages.setCurrentIndex(1 if self.roots else 0)
        self.add.setVisible(bool(self.roots))
        self.refresh.setEnabled(bool(self.roots))
        self.query.setEnabled(bool(self.roots))
        self.only.setEnabled(bool(self.roots))
        for btn, counter in self.nav.values():
            btn.setEnabled(bool(self.roots))
        self._idle_status()

    def _filter_list(self):
        word = library.norm(self.client_filter.text())
        for i in range(self.locations.count()):
            row = self.locations.itemAt(i).widget()
            if row and row.property("customer"):
                row.setVisible(word in row.property("customer"))

    def _customer_menu(self, button_, customer):
        menu = QMenu(self)
        cid = customer["id"]
        edit = menu.addAction("编辑客户与文件夹…")
        scan = menu.addAction("同步此客户")
        dirs = [r for r in self.roots if r["customer_id"] == cid]
        folders = menu.addMenu(f"打开文件夹 ({len(dirs)})")
        options = {folders.addAction(r["path"]):r["path"] for r in dirs}
        menu.addSeparator()
        remove = menu.addAction("移除客户")
        for entry in (edit, scan, remove):
            entry.setEnabled(not self.bg.scanning and not self.reindexing)
        action = menu.exec(button_.mapToGlobal(button_.rect().bottomLeft()))
        if action in options:
            self._show_folder(options[action])
        elif action == edit:
            self._edit_customer(customer)
        elif action == scan:
            self._start([r["id"] for r in dirs])
        elif action == remove:
            question = f"从文件库移除“{customer['name']}”及其 {len(dirs)} 个文件夹的索引？\n\n原文件和文件夹都会保留。"
            confirm = QMessageBox.question(self, "移除客户", question, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if confirm == QMessageBox.Yes and not self.bg.scanning:
                library.remove_customer(self.db, cid)
                self._forget_previews()
                if self.customer_id == cid:
                    self.customer_id = None
                self.kind = ""
                self._refresh_roots()
                self._stats()
                self._reset()
                if not self.customers:
                    self._configure_schedule()
        menu.deleteLater()

    def _disconnected(self):
        QMessageBox.information(self, "部分目录无法访问",
            "保留了上次索引，连接恢复后请点击“立即同步”。\n\n" +
            "\n\n".join(r["path"] + "\n" + r["error"] for r in self.roots if r["error"]))

    def _stats(self):
        self.stats = library.counts(self.db, customer_id=self.customer_id)
        for k, title, sym, field in ALL:
            b, n = self.nav[k]
            b.setChecked(self.kind == k)
            b.setIcon(art.icon(sym, BLUE if self.kind == k else MUTED, 19))
            n.setText(f"{self.stats[field]:,}")
        if not self.bg.scanning:
            self._idle_status()

    def _idle_status(self):
        if self.bg.scanning:
            return
        last = max((r["scanned"] or 0 for r in self.roots), default=0)
        if not self.roots:
            message = "等待新建客户"
        elif last:
            message = "上次同步  " + datetime.fromtimestamp(last).strftime("%m-%d %H:%M")
        else:
            message = "等待同步"
        self.status.setText(message)
        self.status.setToolTip("手动同步检查全部客户。客户名称右边的菜单可单独同步该客户。")

    def _focus_search(self):
        self.query.setFocus()
        self.query.selectAll()

    def _filter(self, key):
        self.kind = key
        if self.customer_id is not None and not key:
            self.customer_id = None
            self._refresh_roots()
        self._stats()
        self._reset()

    def _root(self, key):
        self.customer_id = key if self.customer_id != key else None
        self.kind = ""
        self._refresh_roots()
        self._stats()
        self._reset()

    def _group(self, on):
        self.grouped = on
        self._reset()

    def _changed(self):
        self.token += 1
        self.offset = 0
        self.debounce.start()

    def _reset(self):
        self.offset = 0
        self._search()

    def _page(self, step):
        self.offset = max(0, self.offset + step * PAGE)
        self._search()

    def _search(self):
        self.debounce.stop()
        self.token += 1
        args = dict(query=self.query.text(), kind=self.kind, customer_id=self.customer_id,
                    grouped=self.grouped, sort=self.sort.currentIndex(), offset=self.offset, limit=PAGE,
                    content_only=self.only.isChecked(), image=self.image)
        self.bg.queries.put((self.token, args))
        self.retry_all.setVisible(self.kind == "warn")

    def _show_hits(self, response):
        token, (hits, total), error = response
        if token != self.token:
            return
        if self.offset and not hits and not error:
            self._reset()
            return
        self.total = total
        current = self._hit()
        criteria = (self.query.text(), self.only.isChecked(), self.image, self.customer_id,
                    self.kind, self.sort.currentIndex(), self.grouped, self.offset)
        previous = current.data["path"] if current and self.last_search == criteria else ""
        if self.image and self.view.currentRow() == 0 and self.view.verticalScrollBar().value() == 0:
            previous = ""
        self.last_search = criteria
        selected = 0
        scroll = self.view.verticalScrollBar().value()
        self.delegate.grouped = self.grouped
        self.delegate.words = library.terms(self.query.text())
        self.view.setUpdatesEnabled(False)
        self.view.blockSignals(True)
        self.view.clear()
        for i, hit in enumerate(hits):
            item = QListWidgetItem()
            item.setData(Qt.UserRole, hit)
            item.setToolTip(hit.data["path"] + ("\n" + hit.data["note"] if hit.data["note"] else ""))
            item.setData(Qt.AccessibleTextRole, hit.data["name"] + " " + hit.snippet)
            self.view.addItem(item)
            if previous == hit.data["path"]:
                selected = i
        self.view.setVisible(bool(hits))
        self.panel.setVisible(bool(hits))
        self.empty.setVisible(not hits)
        self.view.setCurrentRow(selected)
        if hits and hits[selected].data["path"] == previous:
            self.view.verticalScrollBar().setValue(scroll)
        else:
            self.view.scrollToTop()
        self.view.blockSignals(False)
        self.view.setUpdatesEnabled(True)
        self._selected()
        if error:
            self.empty.setText("查询失败\n" + error)
        elif self.image:
            self.empty.setText("正在建立图片索引…" if self.bg.scanning else
                               "此范围内还没有可比对的页面\n\n请清除关键词、切换到全部文件，或检查识别状态。")
        elif self.query.text().strip():
            self.empty.setText("没有匹配的设计稿\n\n试试更短的关键词，或调整文件类型和搜索范围。")
        elif self.kind == "warn":
            self.empty.setText("没有需要检查的文件")
        elif self.bg.scanning:
            self.empty.setText("正在查找设计文件…")
        else:
            self.empty.setText("此范围内没有 PDF、CDR、AI 或 PSD 文件\n\n可切换到全部文件，或添加其他文件夹。")
        title = "搜索结果" if self.query.text().strip() else next(t for k,t,*_ in ALL if k==self.kind)
        if self.image:
            title = "相似文件夹" if self.grouped else "相似设计稿"
        scope = next((c["name"] for c in self.customers if c["id"]==self.customer_id), "")
        if scope:
            title += "  /  " + scope
        self.heading.setToolTip(title)
        self.heading.setText(self.heading.fontMetrics().elidedText(title, Qt.ElideRight, max(140, self.width()-740)))
        unit = "个文件夹" if self.grouped else "个文件"
        extra = f"    ·    {self.stats['pending']} 个待识别" if self.stats["pending"] else ""
        self.count_text.setText(f"共 {total:,} {unit}" + extra)
        for el in (self.prev, self.next, self.position):
            el.setVisible(total > PAGE)
        self.position.setText(f"{1+self.offset//PAGE} / {(total+PAGE-1)//PAGE}")
        self.prev.setEnabled(self.offset > 0)
        self.next.setEnabled(total > self.offset + PAGE)

    def _hit(self):
        return self.view.currentItem().data(Qt.UserRole) if self.view.currentItem() else None

    def _connect_ai(self):
        from mcp_dialog import show_mcp_dialog
        show_mcp_dialog(self)

    def _selected(self):
        hit = self._hit()
        if not hit:
            self.current_preview = None
            self.original_pix = None
            if not self.viewer:
                self.bg.request_preview(None)
            return
        d = hit.data
        page_rows = self.db.execute("SELECT page FROM visuals WHERE file_id=? ORDER BY page", (d["id"],)).fetchall()
        self.page_numbers = [r[0] for r in page_rows] or [hit.page]
        if hit.page not in self.page_numbers and hit.score is None and not hit.snippet:
            hit.page = self.page_numbers[0]
        self.parts = {}
        for page, part, bounds in self.db.execute(
            "SELECT page,part,bounds FROM artwork WHERE file_id=? ORDER BY page,part", (d["id"],)
        ):
            self.parts.setdefault(page,{})[part] = json.loads(bounds)
        count = sum(map(len,self.parts.values()))
        title = "放大查看" if d["kind"] == "PDF" else "查看整幅"
        if len(self.page_numbers)>1:
            title += f"  ·  {len(self.page_numbers)} 页"
        if count:
            title += f"  ·  {count} 个分稿"
        if d.get("render_source") == "embedded":
            title = f"查看内嵌图  ·  {len(self.page_numbers)} 张"
        self.inspect.setText("  " + title)
        identity = file_key(d)+(hit.page,)
        lead = f"{hit.score:.1f}%" if hit.score is not None else ("代表文件" if self.grouped else "预览")
        self.page_title.setText(lead + f"  ·  第 {hit.page} 页")
        if hit.part:
            self.page_title.setText(f"第 {hit.page} 页  ·  命中分稿 {hit.part}")
        if d.get("render_source") == "embedded":
            self.page_title.setText(f"缺少排版  ·  内嵌图 {hit.page}")
        self.filename.setText(self.filename.fontMetrics().elidedText(d["name"], Qt.ElideMiddle, self.panel.width()-38))
        self.filename.setToolTip(d["path"])
        self.metadata.setText("   ·   ".join((d["kind"], file_size(d["size"]), short_date(d, True))))
        self.message.setVisible(bool(d["note"]))
        self.message.setToolTip(d["note"])
        self.message.setText(d["note"][:42]+("…" if len(d["note"])>42 else ""))
        self.path_label.setText(self.path_label.fontMetrics().elidedText(d["customer_name"], Qt.ElideRight, 130))
        self.path_label.setToolTip("所属客户  ·  " + d["customer_name"])
        self.location.setText(self.location.fontMetrics().elidedText(d["folder"], Qt.ElideMiddle, self.panel.width()-38))
        self.location.setToolTip(d["folder"])
        self.copy_button.setText("复制路径")
        self.reveal.setText("  打开文件夹" if self.grouped else "  打开所在文件夹")
        self.open_file.setText("  打开预览文件" if self.grouped else "  打开文件")
        if self.current_preview != identity:
            self.current_preview = identity
            self.original_pix = None
            self.picture.setText("正在读取完整画面…")
            if not self.viewer:
                self._request_preview(identity)

    def _inspect(self):
        from viewer import Viewer
        hit = self._hit()
        if not hit or self.viewer is not None:
            return
        identity = self.current_preview
        self.viewer = Viewer(self, hit.data["name"], list(self.page_numbers), hit.page,
                             self.parts, matched=hit.part, embedded=hit.data.get("render_source")=="embedded")
        def requested(page):
            self.viewer_key = identity[:3]+(page,)
            if self.viewer_key == self.current_preview and self.original_pix:
                self.viewer.set_image(page, self.original_pix)
            else:
                self._request_preview(self.viewer_key)
        self.viewer.request.connect(requested)
        try:
            QTimer.singleShot(0, lambda: self.viewer.load(hit.page) if self.viewer else None)
            self.viewer.exec()
        finally:
            self.viewer.deleteLater()
            self.viewer = None
            self.viewer_key = None
            if self.current_preview and not self.original_pix:
                self._request_preview(self.current_preview)
            else:
                self.bg.request_preview(None)
            if self.dirty:
                self.dirty = False
                self._search()

    def _request_preview(self, key):
        pix = self.recent_images.get(key)
        if pix is not None:
            self.bg.request_preview(None)
            self._display(key, pix)
        else:
            self.bg.request_preview(key)

    def _show_image(self, result):
        key, image = result
        if key != self.bg.wanted:
            return
        self.bg.request_preview(None)
        if key != self.current_preview and key != self.viewer_key:
            return
        pix = QPixmap.fromImage(image) if not image.isNull() else QPixmap()
        self._display(key,pix)

    def _display(self, key, pix):
        if not pix.isNull():
            self.recent_images[key] = pix
            self.recent_images.move_to_end(key)
            # Bound decoded memory independently of the persistent PNGs.
            while (len(self.recent_images) > 1 and
                   sum(v.width()*v.height()*4 for v in self.recent_images.values()) > 96*1024**2):
                self.recent_images.popitem(last=False)
        if self.viewer and self.viewer_key == key:
            self.viewer.set_image(key[3], pix)
        if self.current_preview == key:
            if pix.isNull():
                self.picture.setText("暂无预览 · 点击重试")
            else:
                self.original_pix = pix
                self._scale_preview()

    def _scale_preview(self):
        if getattr(self, "original_pix", None):
            ratio = self.devicePixelRatioF()
            size = (self.picture.size() - QSize(12,12)) * ratio
            image = self.original_pix.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            image.setDevicePixelRatio(ratio)
            self.picture.setPixmap(image)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "panel"):
            compact = self.height() < 745
            self.sidebar.setSpacing(3 if compact else 5)
            self.sidebar.setContentsMargins(16, 13 if compact else 22, 16, 11 if compact else 16)
            for btn, counter in self.nav.values():
                btn.setFixedHeight(32 if compact else 39)
            self.panel.layout().setSpacing(6 if compact else 10)
            self.panel.layout().setContentsMargins(15, 9 if compact else 17, 15, 9 if compact else 17)
            width = 277 if self.width() < 1060 else 302
            if width != self.panel.width():
                self.panel.setFixedWidth(width)
                self._selected()
            QTimer.singleShot(1, self._scale_preview)

    def _result_menu(self, pos):
        item = self.view.itemAt(pos)
        if not item:
            return
        self.view.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("打开所在文件夹", self._reveal)
        menu.addAction("打开文件", self._open)
        menu.addAction("复制文件夹路径", self._copy)
        menu.addAction("重新识别", self._retry_one).setEnabled(not self.bg.scanning and not self.reindexing)
        menu.exec(self.view.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _copy(self):
        if hit := self._hit():
            QApplication.clipboard().setText(hit.data["folder"])
            self.copy_button.setText("已复制")
            QTimer.singleShot(1300, lambda: self.copy_button.setText("复制路径"))

    def _show_folder(self, path):
        if not os.path.isdir(path) or not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            QMessageBox.warning(self, "无法打开", "文件夹不可用，请检查磁盘连接。\n" + path)

    def _reveal(self):
        if hit := self._hit():
            path = hit.data["path"]
            if not self.grouped and os.name == "nt" and os.path.isfile(path):
                try:
                    explorer = Path(os.environ["SystemRoot"]) / "explorer.exe"
                    subprocess.Popen([str(explorer), "/select,", os.path.normpath(path)])
                    return
                except OSError:
                    pass
            self._show_folder(hit.data["folder"])

    def _open(self):
        if hit := self._hit():
            path = hit.data["path"]
            if not os.path.isfile(path) or not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                QMessageBox.warning(self, "无法打开文件", "文件可能已移动，或未安装对应软件。\n" + path)

    def _choose(self):
        self._edit_customer()

    def _edit_customer(self, customer=None, folders=()):
        from customer_dialog import CustomerDialog
        if self.reindexing:
            QMessageBox.information(self, "正在重建索引", "本轮完成后即可编辑客户，期间可以正常搜索和查看。")
            return
        if customer and self.bg.scanning:
            QMessageBox.information(self, "正在同步", "请先停止同步，或等本轮结束后再编辑。")
            return
        cid = customer["id"] if customer else None
        name = customer["name"] if customer else ""
        paths = [r["path"] for r in self.roots if r["customer_id"] == cid] if customer else list(folders)
        others = [r["path"] for r in self.roots if r["customer_id"] != cid]
        dialog = CustomerDialog(self, name, paths if customer else [], others)
        if not customer and paths:
            dialog.add_folders(paths)
        self.editing = True
        try:
            while dialog.exec():
                try:
                    cid = library.save_customer(self.db, dialog.name, dialog.folders, cid)
                except (ValueError, OSError) as exc:
                    QMessageBox.warning(self, "无法保存客户", str(exc))
                    continue
                self._saved_customer(cid)
                break
        finally:
            self.editing = False
            dialog.deleteLater()

    def _forget_previews(self):
        self.recent_images.clear()
        self.bg.cache.prune({prefix(file_key(r)) for r in self.db.execute(
            "SELECT path,modified,size FROM files")})

    def _saved_customer(self, cid):
        self._forget_previews()
        self.kind, self.customer_id = "", cid
        self.client_filter.clear()
        self._refresh_roots()
        self.query.clear()
        self._stats()
        self._reset()
        if self.auto.isChecked():
            self._configure_schedule()
        self._start([r["id"] for r in self.roots if r["customer_id"] == cid])
        self.query.setFocus()

    def _escape(self):
        if self.query.text():
            self.query.clear()
        elif self.image:
            self._clear_image()

    def _clear_image(self):
        self.image = None
        self.thumb.clear()
        self.reference.hide()
        self.sort.show()
        self.query.setPlaceholderText(PLACEHOLDER)
        self._reset()
        self.query.setFocus()

    def _image_menu(self):
        menu = QMenu(self)
        choose = menu.addAction("选择参考图片…")
        paste = menu.addAction("粘贴图片    Ctrl+V")
        action = menu.exec(self.image_button.mapToGlobal(self.image_button.rect().bottomLeft()))
        if action == choose:
            path, _ = QFileDialog.getOpenFileName(
                self, "选择参考图", "", "图片 (" + " ".join("*"+s for s in IMAGE_TYPES) + ")")
            if path:
                self._read_image(path)
        elif action == paste and not self._mime_image(QApplication.clipboard().mimeData()):
            QMessageBox.information(self, "粘贴图片", "剪贴板中没有可用的图片。请先复制一张图片或截图。")
        menu.deleteLater()

    def _read_image(self, path):
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if max(size.width(), size.height()) > 1800:
            reader.setScaledSize(size.scaled(1800, 1800, Qt.KeepAspectRatio))
        self._set_image(reader.read())

    def _set_image(self, image):
        if image is None or image.isNull():
            QMessageBox.warning(self, "无法识别图片", "请检查图片是否损坏或过大，也可以直接粘贴截图。")
            return
        if max(image.width(), image.height()) > 1800:
            image = image.scaled(1800, 1800, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        out = QBuffer()
        out.open(QIODevice.WriteOnly)
        if not image.save(out, "PNG"):
            QMessageBox.warning(self, "无法读取", "请改用其他图片或截图。")
            return
        self.image = bytes(out.data())
        pix = QPixmap.fromImage(image).scaled(136, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pix.setDevicePixelRatio(2)
        self.thumb.setPixmap(pix)
        self.reference.show()
        self.sort.hide()
        self.query.clear()
        self.query.setPlaceholderText("可输入关键词缩小图片搜索范围")
        self.query.setFocus()
        self._reset()

    @staticmethod
    def _image_path(mime):
        return next((u.toLocalFile() for u in mime.urls()
                     if u.isLocalFile() and u.toLocalFile().lower().endswith(IMAGE_TYPES)), "")

    def _mime_image(self, mime):
        if mime is None:
            return False
        if path := self._image_path(mime):
            self._read_image(path)
        elif mime.hasImage():
            image = mime.imageData()
            self._set_image(image.toImage() if isinstance(image, QPixmap) else image)
        else:
            return False
        return True

    def eventFilter(self, watched, event):
        if watched is self.picture and event.type() == QEvent.MouseButtonRelease and event.button()==Qt.LeftButton:
            self._inspect()
            return True
        if watched is self.picture and event.type() == QEvent.Resize:
            QTimer.singleShot(0, self._scale_preview)
        if (event.type() == QEvent.KeyPress and self.isActiveWindow()
                and event.matches(QKeySequence.Paste) and self._mime_image(QApplication.clipboard().mimeData())):
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasImage() or any(u.isLocalFile() for u in mime.urls()):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self, event):
        if not self._mime_image(event.mimeData()):
            self.add_folders([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def add_folders(self, folders):
        paths = [os.fspath(f) for f in folders]
        if paths:
            self._edit_customer(folders=paths)

    def _retry_one(self):
        if not self.bg.scanning and not self.reindexing and (hit := self._hit()):
            library.retry(self.db, hit.data["id"])
            self.current_preview = None
            self._start()

    def _retry_all(self):
        if not self.bg.scanning and not self.reindexing:
            library.retry(self.db, customer_id=self.customer_id)
            self._start()

    def _configure_schedule(self):
        if not self.manage_schedule:
            return
        from sync_schedule import ensure_schedule, remove_schedule
        self.schedule_version += 1
        version = self.schedule_version
        enable = self.auto.isChecked() and bool(self.roots)
        self.settings.sync()

        def apply_schedule():
            with self.schedule_guard:
                if version != self.schedule_version:
                    return
                message = ensure_schedule() if enable else remove_schedule()
                if version == self.schedule_version:
                    try:
                        self.scheduled.emit(message)
                    except RuntimeError:
                        pass

        self.schedule_task = threading.Thread(target=apply_schedule, daemon=False)
        self.schedule_task.start()

    def _schedule_result(self, error):
        self.schedule_tip.setText("关闭软件后同步不可用" if self.auto.isChecked() else "未能移除系统计划")
        self.schedule_tip.setToolTip(error)
        self.schedule_tip.setVisible(bool(error))
        if error:
            self.auto.setToolTip(error + "\n在软件打开时仍可按时同步。")
        else:
            self.auto.setToolTip("关闭窗口后也会在 Windows 登录期间定期检查，取消勾选将移除系统计划。")

    def _auto_changed(self, value):
        self.settings.setValue("automatic", value)
        self.settings.sync()
        if self.roots:
            self._configure_schedule()
        self.suppress_auto = False
        if value:
            self._automatic()

    def _automatic(self):
        if (not self.background and not self.reindexing and self.auto.isChecked() and not self.suppress_auto and
                not self.editing and not self.bg.scanning and self.roots and due(self.db)):
            self._start()

    def scheduled_sync(self):
        if self.reindexing or not self.auto.isChecked() or not self.roots:
            return
        if self.editing:
            QTimer.singleShot(5000, self.scheduled_sync)
            return
        if not self.bg.scanning:
            self.suppress_auto = False
            self._start()

    def bring_forward(self):
        if self.background:
            self.background = False
            self._refresh_roots()
            self._stats()
            self._search()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _toggle_scan(self):
        if self.bg.scanning:
            self.bg.cancel_scan.set()
            self.status.setText("正在停止…")
            self.refresh.setEnabled(False)
        else:
            self._start()

    def _start(self, root_ids=None):
        if not self.roots or self.reindexing:
            return
        if self.bg.scanning:
            if root_ids:
                self.waiting_roots.update(root_ids)
                self.status.setToolTip("新客户将在本轮同步结束后自动扫描。")
            return
        self.suppress_auto = False
        self.bg.begin(root_ids)
        self.status.setText("正在检查文件…")
        self.refresh.setText("  停止同步")
        self.refresh.setIcon(art.icon("stop"))
        self.bar.setRange(0, 0)
        self.bar.show()
        for b in (self.redo, self.retry_all):
            b.setEnabled(False)
        self.tick.start()

    def _repair_active(self):
        try:
            return time.time() - self.maintenance.stat().st_mtime < 120
        except OSError:
            return False

    def _repair_tick(self):
        self.reindexing = self._repair_active()
        if not self.reindexing:
            self.repair_timer.stop()
            self._refresh_roots()
        self._stats()
        if self.viewer:
            self.dirty = True
        else:
            self._search()
        for button in (self.redo, self.retry_all, self.add, self.add_mini, self.refresh):
            button.setEnabled(not self.reindexing)
        self.bar.setVisible(self.reindexing)
        if self.reindexing:
            total, done = self.db.execute("""SELECT count(*),count(*) FILTER (
                WHERE state!='pending' AND (kind='CDR' OR EXISTS (
                SELECT 1 FROM visuals WHERE file_id=files.id))) FROM files""").fetchone()
            self.bar.setRange(0, total)
            self.bar.setValue(done)
            self.status.setText(f"全幅识别  {done} / {total}")
            self.status.setToolTip("正在后台处理所有客户，浏览与检索不受影响。")

    def _tick(self):
        if not self.background and self.dirty and not self.viewer:
            self.dirty = False
            self._stats()
            self._search()

    def _progress(self, data):
        name, current, total, path = data
        self.dirty = True
        if not total:
            self.status.setText(f"{name}  {current}")
        else:
            self.status.setText(f"{name}  {min(current+1, total)} / {total}")
        self.status.setToolTip(path)
        self.bar.setRange(0,total)
        self.bar.setValue(current)

    def _done(self, err):
        self.tick.stop()
        self.bg.scanning = False
        self.auto_timer.start()
        waiting, self.waiting_roots = list(self.waiting_roots), set()
        if waiting and not self.bg.cancel_scan.is_set() and not err:
            self._start(waiting)
            return
        if self.background:
            self.settings.setValue("last_error", err)
            self.settings.sync()
            self.close()
            QApplication.instance().quit()
            return
        self.bar.hide()
        self.refresh.setText("  立即同步")
        self.refresh.setIcon(art.icon("refresh"))
        for b in (self.redo, self.retry_all, self.add, self.add_mini):
            b.setEnabled(True)
        self._refresh_roots()
        self._stats()
        self._search()
        if self.bg.cancel_scan.is_set():
            self.suppress_auto = True
            QTimer.singleShot(12*3600*1000, self._resume_auto)
            self.status.setText("本轮同步已停止")
        if err:
            self.suppress_auto = True
            QTimer.singleShot(12*3600*1000, self._resume_auto)
            self.status.setText("同步异常，点击重试")
            self.status.setToolTip(err)
            QMessageBox.warning(self, "同步未完成", "已保留上次的索引。\n" + err)

    def _resume_auto(self):
        self.suppress_auto = False
        self._automatic()

    def closeEvent(self, event):
        if (self.manage_schedule and self.bg.scanning and self.auto.isChecked()
                and not self.bg.cancel_scan.is_set()):
            self.background = True
            event.ignore()
            self.hide()
            return
        QApplication.instance().removeEventFilter(self)
        self.tick.stop()
        self.auto_timer.stop()
        self.repair_timer.stop()
        self.debounce.stop()
        self.bg.close()
        self.db.close()
        self.settings.sync()
        super().closeEvent(event)
