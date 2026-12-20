"""Collect several design directories for one customer. No files are changed here."""

import os
import threading

from PySide6.QtCore import QDir, QRect, QSize, Qt, Signal, Slot
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileSystemModel, QHeaderView, QLineEdit,
    QListWidget, QListWidgetItem, QSizePolicy, QStackedWidget, QStyle,
    QStyledItemDelegate, QTreeView, QWidget,
)

import art
from widgets import button, label, layout, line


_STYLE = """
QDialog#customer { background:white; }
QTreeView, QStackedWidget#chosen { border:1px solid #DAE3F0; border-radius:10px;
    background:#FBFCFF; padding:5px; outline:0; }
QTreeView::item { height:30px; padding:0px 4px; border-radius:5px; }
QTreeView::item:hover { background:#F1F5FD; }
QTreeView::item:selected { color:#204DC0; background:#E1EAFF; }
QStackedWidget#chosen[drag="true"] { background:#EAF1FF; border:2px dashed #7D9FEF; }
QStackedWidget#chosen QListWidget { background:transparent; }
QLineEdit { selection-color:white; }
QLineEdit#path { font-size:13px; }
"""


def _key(path):
    return os.path.normcase(os.path.normpath(path))


def _overlap(path, other):
    # Compare complete path components. commonpath fails on some UNC roots.
    first = path.rstrip(os.sep) + os.sep
    second = other.rstrip(os.sep) + os.sep
    return first.startswith(second) or second.startswith(first)


def _resolve(paths, ticket, result):
    # A disconnected network share can take seconds. Never wait for it in Qt.
    rows = []
    for path in paths:
        try:
            resolved = os.path.realpath(path) if os.path.isabs(path) else ""
            rows.append((path, resolved if resolved and os.path.isdir(resolved) else ""))
        except (OSError, ValueError):
            rows.append((path, ""))
    try:
        result.emit(ticket, rows)
    except RuntimeError:  # Dialog already closed.
        pass


class _FolderRow(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.icon = art.icon("folder", art.BLUE, 22)

    def sizeHint(self, option, index):
        return QSize(210, 58)

    def paint(self, painter, option, index):
        r = option.rect.adjusted(0, 1, 0, -1)
        path = index.data()
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#E5EDFF" if option.state & QStyle.State_Selected else "#F1F5FD"))
            painter.drawRoundedRect(r, 7, 7)
        self.icon.paint(painter, QRect(r.left() + 10, r.top() + 16, 22, 22))
        for value, size, color, offset in ((os.path.basename(path) or path, 14, art.INK, 22),
                                           (path, 12, art.MUTED, 42)):
            font = option.font
            font.setPixelSize(size)
            font.setBold(size == 14)
            painter.setFont(font)
            painter.setPen(QColor(color))
            text = painter.fontMetrics().elidedText(value, Qt.ElideMiddle, r.width() - 50)
            painter.drawText(r.left() + 41, r.top() + offset, text)
        painter.restore()


class CustomerDialog(QDialog):
    checked = Signal(int, object)

    def __init__(self, parent, name="", folders=(), others=()):
        super().__init__(parent)
        self.name, self.folders = name, []
        self._others = {_key(p): str(p) for p in others}
        self._ticket = 0
        self._busy = False
        self.checked.connect(self._checked)
        self.setObjectName("customer")
        self.setStyleSheet(_STYLE)
        self.setWindowTitle("编辑客户" if name else "添加客户")
        self.setAcceptDrops(True)
        self.setMinimumSize(750, 490)
        self.resize(860, min(600, self.screen().availableGeometry().height() - 62))

        outer = layout(self, (25, 21, 25, 20), 12)
        head = layout(horizontal=True, gap=12)
        head.addWidget(label("客户名称", 15, art.INK, True))
        self.name_input = QLineEdit(name)
        self.name_input.setMaxLength(100)
        self.name_input.setAccessibleName("客户名称")
        self.name_input.setPlaceholderText("输入客户或公司名称")
        self.name_input.setFixedHeight(41)
        self.name_input.setAcceptDrops(False)
        head.addWidget(self.name_input, 1)
        outer.addLayout(head)
        outer.addWidget(label("可选择多个文件夹，自动收录子目录中的 PDF、CDR、AI 和 PSD 文件。", 13, art.MUTED))

        columns = layout(horizontal=True, gap=18)
        outer.addLayout(columns, 1)
        left, right = layout(gap=8), layout(gap=8)
        columns.addLayout(left, 1)
        columns.addLayout(right, 1)
        source = layout(horizontal=True)
        source.addWidget(label("选择文件夹", 15, art.INK, True))
        source.addStretch()
        self.add = button(" 添加所选", "add", self._collect, size=16)
        self.add.setFixedHeight(34)
        source.addWidget(self.add)
        left.addLayout(source)

        self.model = QFileSystemModel(self)
        self.model.setOptions(QFileSystemModel.DontResolveSymlinks |
                              QFileSystemModel.DontUseCustomDirectoryIcons |
                              QFileSystemModel.DontWatchForChanges)
        self.model.setFilter(QDir.AllDirs | QDir.NoDotAndDotDot | QDir.Drives)
        self.model.setReadOnly(True)
        self.model.setRootPath("")
        self.tree = QTreeView()
        self.tree.setAccessibleName("多选文件夹")
        self.tree.setModel(self.model)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderHidden(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.AscendingOrder)
        for col in range(1, self.model.columnCount()):
            self.tree.hideColumn(col)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tree.header().setMinimumSectionSize(310)
        self.tree.selectionModel().selectionChanged.connect(self._buttons)
        left.addWidget(self.tree, 1)
        self.path_input = QLineEdit(objectName="path")
        self.path_input.setAccessibleName("粘贴文件夹路径")
        self.path_input.setPlaceholderText("也可粘贴完整文件夹路径，按回车加入")
        self.path_input.setAcceptDrops(False)
        self.path_input.setFixedHeight(36)
        self.path_input.returnPressed.connect(self._paste)
        left.addWidget(self.path_input)

        target = layout(horizontal=True, gap=9)
        target.addWidget(label("客户文件夹", 15, art.INK, True))
        self.count = label("", 13, art.BLUE, True)
        target.addWidget(self.count)
        target.addStretch()
        self.remove = button(" 移除所选", "clear", self._remove, flat=True, size=15)
        self.remove.setFixedHeight(34)
        target.addWidget(self.remove)
        right.addLayout(target)
        self.stack = QStackedWidget(objectName="chosen")
        empty = QWidget()
        blank = layout(empty, gap=9)
        blank.addStretch()
        pic = label()
        pic.setPixmap(art.icon("folder", "#7D9DEB", 44).pixmap(44, 44))
        blank.addWidget(pic, 0, Qt.AlignHCenter)
        blank.addWidget(label("可直接拖入多个文件夹", 15, art.INK, True), 0, Qt.AlignHCenter)
        blank.addWidget(label("支持分次添加不同磁盘的文件夹", 13, art.MUTED), 0, Qt.AlignHCenter)
        blank.addStretch()
        self.stack.addWidget(empty)
        self.chosen = QListWidget()
        self.chosen.setAccessibleName("已添加的文件夹")
        self.chosen.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.chosen.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chosen.setItemDelegate(_FolderRow(self.chosen))
        self.chosen.itemSelectionChanged.connect(self._buttons)
        self.stack.addWidget(self.chosen)
        right.addWidget(self.stack, 1)
        hint = label("按住 Ctrl 可多选，按住 Shift 可连续选择。", 13, art.MUTED)
        hint.setFixedHeight(36)
        right.addWidget(hint)

        info = layout(horizontal=True, gap=8)
        self.notice = label("", 13, "#A15A0B")
        self.notice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        info.addWidget(self.notice, 1)
        self.skip = button("跳过本批", None, self._skip, flat=True)
        self.skip.setFixedHeight(25)
        info.addWidget(self.skip)
        outer.addLayout(info)
        outer.addWidget(line())
        actions = layout(horizontal=True, gap=9)
        shield = label()
        shield.setPixmap(art.icon("shield", "#158670").pixmap(18, 18))
        actions.addWidget(shield)
        actions.addWidget(label("移除文件夹仅清除本地索引，保留磁盘上的原文件。", 13, art.MUTED))
        actions.addStretch()
        self.cancel = button("取消", action=self.reject)
        self.save = button("保存修改" if name else "保存客户", action=self.accept, primary=True)
        for btn in (self.cancel, self.save):
            btn.setMinimumSize(96, 39)
            actions.addWidget(btn)
        outer.addLayout(actions)
        for btn in (self.cancel, self.save, self.add, self.remove, self.skip):
            btn.setAutoDefault(False)
        shortcut = QShortcut(QKeySequence.Delete, self.chosen)
        shortcut.setContext(Qt.WidgetShortcut)
        shortcut.activated.connect(self._remove)
        self._include([(str(p), os.path.normpath(p) if os.path.isabs(p) else "") for p in folders])
        self.name_input.setFocus()
        self.name_input.selectAll()

    def _buttons(self):
        self.add.setEnabled(not self._busy and self.tree.selectionModel().hasSelection())
        self.remove.setEnabled(not self._busy and bool(self.chosen.selectedItems()))
        self.save.setEnabled(not self._busy)
        self.skip.setVisible(self._busy)
        self.path_input.setEnabled(not self._busy)
        self.count.setText(f"{len(self.folders)} 个")
        self.stack.setCurrentIndex(int(bool(self.folders)))

    def _message(self, text):
        self.notice.setToolTip(text)
        self.notice.setText(self.notice.fontMetrics().elidedText(
            text.replace("\n", "   "), Qt.ElideRight, self.width() - 65))

    def _include(self, rows):
        warnings = []
        existing = {_key(p): p for p in self.folders}
        for raw, path in rows:
            key = _key(path)
            if not path:
                warnings.append("无法访问该文件夹，请检查路径和权限  " + raw)
            elif key in existing:
                warnings.append("已添加该文件夹  " + path)
            elif any(_overlap(key, p) for p in self._others):
                warnings.append("与其他客户的目录重叠，请选择独立的文件夹  " + path)
            elif any(_overlap(key, p) for p in existing):
                warnings.append("与已选文件夹存在包含关系，只需添加上级目录  " + path)
            else:
                existing[key] = path
                self.folders.append(path)
                item = QListWidgetItem(path, self.chosen)
                item.setToolTip(path)
        self.chosen.scrollToBottom()
        self._buttons()
        self._message((f"已跳过 {len(warnings)} 项  ·  " if warnings else "") + "\n".join(warnings))

    def add_folders(self, paths):
        if not self._busy and paths:
            self._busy = True
            self._ticket += 1
            self._buttons()
            self._message("正在检查文件夹…")
            threading.Thread(target=_resolve, args=(list(map(str, paths)), self._ticket, self.checked),
                             daemon=True).start()

    @Slot(int, object)
    def _checked(self, ticket, rows):
        if ticket == self._ticket:
            self._busy = False
            self._include(rows)

    def _skip(self):
        self._ticket += 1
        self._busy = False
        self._buttons()
        self._message("")

    def _collect(self):
        selected = self.tree.selectionModel().selectedRows()
        self.add_folders([self.model.filePath(index) for index in selected])
        self.tree.clearSelection()

    def _paste(self):
        text = self.path_input.text().strip().strip('"')
        if text:
            self.add_folders([text])
            self.path_input.clear()

    def _remove(self):
        if self._busy:
            return
        for row in sorted([i.row() for i in self.chosen.selectedIndexes()], reverse=True):
            self.chosen.takeItem(row)
            del self.folders[row]
        self._buttons()
        self._message("")

    def _highlight(self, on):
        self.stack.setProperty("drag", on)
        self.stack.style().unpolish(self.stack)
        self.stack.style().polish(self.stack)
        self.stack.update()

    def dragEnterEvent(self, event):
        if (not self._busy and event.possibleActions() & Qt.CopyAction
                and any(url.isLocalFile() for url in event.mimeData().urls())):
            self._highlight(True)
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dragLeaveEvent(self, event):
        self._highlight(False)

    def dropEvent(self, event):
        self._highlight(False)
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths and not self._busy and event.possibleActions() & Qt.CopyAction:
            self.add_folders(paths)
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def accept(self):
        if self._busy:
            return
        self.name = self.name_input.text().strip()
        if not self.name:
            self._message("请填写客户名称。")
            self.name_input.setFocus()
        elif not self.folders:
            self._message("请先选中至少一个文件夹并点击“添加所选”，或拖入文件夹。")
        else:
            super().accept()
