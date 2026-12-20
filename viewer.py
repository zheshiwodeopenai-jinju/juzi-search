"""Asynchronous full-canvas preview. All rendered images are supplied by the caller."""

from collections import OrderedDict
import os

from PySide6.QtCore import Qt, QPointF, QRectF, QSize, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QDialog, QFrame, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QListWidget,
    QListWidgetItem, QSizePolicy, QStackedWidget, QStyle, QStyledItemDelegate, QWidget, QInputDialog,
)

import art
from widgets import button, label, layout, line


class _Canvas(QGraphicsView):
    zoomed = Signal(float)
    choose = Signal(int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.image = self.scene().addPixmap(QPixmap())
        self.image.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)
        self.image.setTransformationMode(Qt.SmoothTransformation)
        self.image.setAcceptedMouseButtons(Qt.NoButton)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setFocusPolicy(Qt.NoFocus)
        self.rects = {}
        self.part = 0
        self.fitting = True

    def show_part(self, number):
        self.part = number
        self.fit()
        self.viewport().update()

    def _transform(self, scale, center):
        self.setTransform(QTransform.fromScale(scale, scale))
        # A design can touch the edge of the page. Leave space to center it.
        dx = self.viewport().width() / scale * .5
        dy = self.viewport().height() / scale * .5
        self.setSceneRect(self.rects[0].adjusted(-dx, -dy, dx, dy))
        self.centerOn(center)
        self.zoomed.emit(scale * self.devicePixelRatioF())

    def fit(self):
        if self.part not in self.rects:
            return
        self.fitting = True
        target = self.rects[self.part]
        scale = min(max(1, self.viewport().width() - 48) / target.width(),
                    max(1, self.viewport().height() - 48) / target.height())
        self._transform(scale, target.center())

    def zoom(self, factor=None, cursor=None):
        if not self.rects:
            return
        self.fitting = False
        center = self.viewport().rect().center()
        position = center if cursor is None else cursor
        old = self.transform().m11()
        scale = 1 / self.devicePixelRatioF() if factor is None else old * factor
        scale = max(.005, min(32., scale))
        anchor = self.mapToScene(position)
        self._transform(scale, anchor + QPointF(center - position) / scale)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self.zoom(1.2 ** max(-6, min(6, delta / 120)), event.position().toPoint())
        event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.fitting = False
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mouseDoubleClickEvent(event)
        point = self.mapToScene(event.position().toPoint())
        number = 0 if self.part else next(
            (n for n, rect in self.rects.items() if n and rect.contains(point)), 0)
        self.choose.emit(number)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.rects:
            return
        if self.fitting:
            self.fit()
        else:
            self._transform(self.transform().m11(), self.mapToScene(self.viewport().rect().center()))

    def drawBackground(self, painter, rect):
        painter.fillRect(rect, QColor("#EDF1F7"))
        if self.rects:
            px = 1 / self.transform().m11()
            page = self.rects[0]
            painter.fillRect(page.adjusted(-px, -px, px, 2 * px), QColor("#D3DCE9"))
            painter.fillRect(page, Qt.white)

    def drawForeground(self, painter, rect):
        if self.part and self.part in self.rects:
            target = self.rects[self.part]
            shade = QPainterPath()
            shade.addRect(self.rects[0])
            shade.addRect(target)
            painter.fillPath(shade, QColor(238, 242, 249, 195))
            painter.setPen(QPen(QColor("#4E7EED"), 0))
            painter.drawRect(target)


class _Miniature(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(136, 120)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        r = option.rect.adjusted(2, 3, -2, -3)
        active = option.state & QStyle.State_Selected
        bg = "#EDF3FF" if active else "#F6F8FD" if option.state & QStyle.State_MouseOver else "white"
        painter.setBrush(QColor(bg))
        painter.setPen(QColor("#739AFA" if active else "#E4EAF3"))
        painter.drawRoundedRect(r, 8, 8)
        pix = index.data(Qt.DecorationRole)
        box = r.adjusted(9, 8, -9, -31)
        size = pix.size().scaled(box.size(), Qt.KeepAspectRatio)
        box.setSize(size)
        box.moveCenter(r.adjusted(0, 8, 0, -31).center())
        painter.fillRect(box, Qt.white)
        painter.drawPixmap(box, pix)
        font = option.font
        font.setPixelSize(13)
        font.setBold(bool(active))
        painter.setFont(font)
        painter.setPen(QColor(art.BLUE if active else art.MUTED))
        painter.drawText(r.adjusted(1, 84, -1, 0), Qt.AlignCenter, index.data())
        painter.restore()


class Viewer(QDialog):
    request = Signal(int)

    def __init__(self, parent, filename: str, pages: list[int], selected: int,
                 parts: dict[int, dict[int, list[float]]], matched: int = 0, embedded: bool = False):
        super().__init__(parent)
        # A text hit can be on a page whose earlier preview failed to render.
        # Keep that page selectable so its first load and retry both work.
        self.pages = list(dict.fromkeys(pages)) or [selected or 1]
        if selected > 0 and selected not in self.pages:
            self.pages = sorted([*self.pages, selected])
        self.page = self.initial = selected if selected in self.pages else self.pages[0]
        self.parts = parts
        self.embedded = embedded
        self.matched = matched
        self._positions = {self.initial: matched}
        self._cache = OrderedDict()
        self._name = os.path.basename(filename)
        self.setWindowTitle(self._name + " · 大图预览")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.setObjectName("main")
        self.setMinimumSize(740, 460)
        bounds = self.screen().availableGeometry()
        self.resize(min(1220, bounds.width() - 64), min(840, bounds.height() - 70))

        outer = layout(self)
        top = layout(margin=(19, 12, 19, 12), gap=8, horizontal=True)
        badge = label()
        kind = os.path.splitext(filename)[1][1:].upper()
        if kind not in art.FORMAT_COLORS:
            kind = "PDF"
        badge.setPixmap(art.icon(kind.lower(), art.FORMAT_COLORS[kind][0], 23).pixmap(23, 23))
        top.addWidget(badge)
        self.title = label("", 15, art.INK, True)
        self.title.setToolTip(filename)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.title, 1)
        self.prev = button("", "left", lambda: self.turn(-1), flat=True)
        self.next = button("", "right", lambda: self.turn(1), flat=True)
        self.prev.setToolTip("上一页  ←")
        self.next.setToolTip("下一页  →")
        self.counter = button("", action=self.jump, flat=True)
        self.counter.setAutoDefault(False)
        self.counter.setFocusPolicy(Qt.NoFocus)
        self.counter.setToolTip("点击选择内嵌图" if embedded else "点击跳转到指定页")
        self.counter.setMinimumWidth(86)
        for control in (self.prev, self.counter, self.next):
            top.addWidget(control)
        top.addSpacing(7)
        top.addWidget(line(True))
        top.addSpacing(7)
        self.minus = button("−", action=lambda: self.canvas.zoom(1 / 1.2), flat=True)
        self.minus.setStyleSheet("font-size:21px;padding:0px;")
        self.plus = button("", "add", lambda: self.canvas.zoom(1.2), flat=True)
        self.percent = button("—", action=lambda: self.canvas.zoom(), flat=True)
        self.percent.setFixedWidth(70)
        self.percent.setToolTip("原始像素大小  1")
        self.minus.setToolTip("缩小  −")
        self.plus.setToolTip("放大  +")
        self.fit = button("适合窗口", action=lambda: self.canvas.fit())
        self.fit.setToolTip("适合窗口  0")
        self.tools = (self.minus, self.percent, self.plus, self.fit)
        for control in self.tools:
            top.addWidget(control)
        for control in (self.minus, self.plus, self.prev, self.next):
            control.setFixedSize(34, 34)
            control.setAccessibleName(control.toolTip())
        outer.addLayout(top)
        outer.addWidget(line())

        body = layout(horizontal=True)
        outer.addLayout(body, 1)
        self.deck = QStackedWidget()
        self.canvas = _Canvas()
        self.canvas.zoomed.connect(lambda factor: self.percent.setText(f"{100 * factor:.0f}%"))
        self.canvas.choose.connect(self.select_part)
        self.deck.addWidget(self.canvas)
        self.empty = QWidget()
        self.empty.setStyleSheet("background:#F5F7FC;")
        message = layout(self.empty, gap=13)
        message.addStretch()
        icon = label()
        icon.setPixmap(art.icon("image", "#829CCA", 42).pixmap(42, 42))
        message.addWidget(icon, 0, Qt.AlignHCenter)
        self.status = label("", 15, art.MUTED)
        message.addWidget(self.status, 0, Qt.AlignHCenter)
        self.retry = button(" 重新加载", "refresh", lambda: self.load(self.page))
        message.addWidget(self.retry, 0, Qt.AlignHCenter)
        message.addStretch()
        self.deck.addWidget(self.empty)
        body.addWidget(self.deck, 1)

        self.rail = QWidget()
        self.rail.setFixedWidth(174)
        side = layout(self.rail, (11, 15, 8, 9), 8)
        self.heading = label("", 14, art.INK, True)
        self.heading.setMargin(5)
        side.addWidget(self.heading)
        self.strip = QListWidget()
        self.strip.setAccessibleName("整幅和分稿缩略图")
        self.strip.setItemDelegate(_Miniature(self.strip))
        self.strip.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.strip.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.strip.setFocusPolicy(Qt.NoFocus)
        self.strip.currentRowChanged.connect(self._pick)
        self.strip.itemClicked.connect(lambda _: self.canvas.fit())
        side.addWidget(self.strip, 1)
        body.addWidget(self.rail)
        outer.addWidget(line())
        footer = layout(margin=(18, 10, 18, 11), gap=12, horizontal=True)
        self.caption = label("", 13, art.MUTED)
        self.caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        footer.addWidget(self.caption, 1)
        self.hint = label("", 12, art.MUTED)
        footer.addWidget(self.hint)
        outer.addLayout(footer)
        for control in (self.prev, self.next, *self.tools, self.retry):
            control.setAutoDefault(False)
            control.setFocusPolicy(Qt.NoFocus)
        self._waiting()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.title.setText(self.title.fontMetrics().elidedText(self._name, Qt.ElideMiddle, self.title.width()))

    def _waiting(self, failed=False):
        self.canvas.rects.clear()
        self.canvas.image.setPixmap(QPixmap())
        self.strip.clear()
        self.rail.hide()
        self.deck.setCurrentWidget(self.empty)
        self.retry.setVisible(failed)
        location = f"内嵌图 {self.page}" if self.embedded else f"第 {self.page} 页"
        self.status.setText("暂时无法预览" if failed else f"正在加载{location}…")
        self.percent.setText("—")
        self.caption.clear()
        self.hint.clear()
        for control in self.tools:
            control.setEnabled(False)
        pos = self.pages.index(self.page)
        self.prev.setEnabled(pos > 0)
        self.next.setEnabled(pos + 1 < len(self.pages))
        if self.embedded:
            self.counter.setText(f"内嵌图 {self.page}  ·  {pos+1}/{len(self.pages)}")
        elif self.pages == list(range(1, len(self.pages) + 1)):
            self.counter.setText(f"第 {self.page} 页  /  共 {len(self.pages)} 页")
        else:
            self.counter.setText(f"第 {self.page} 页   ·   {pos + 1} / {len(self.pages)}")

    def load(self, page: int):
        if page not in self.pages:
            return
        self.page = page
        self._waiting()
        if page in self._cache:
            self.set_image(page, self._cache[page])
        else:
            self.request.emit(page)

    @Slot(int, QPixmap)
    def set_image(self, page: int, pixmap: QPixmap):
        if page != self.page:
            return
        if pixmap is None or pixmap.isNull():
            self._cache.pop(page, None)
            self._waiting(failed=True)
            return
        pix = QPixmap(pixmap)
        pix.setDevicePixelRatio(1.)
        self._cache[page] = pix
        self._cache.move_to_end(page)
        if len(self._cache) > 2:
            self._cache.popitem(last=False)
        w, h = pix.width(), pix.height()
        rects = {0: QRectF(0, 0, w, h)}
        for number, (x, y, r, b) in sorted(self.parts.get(page, {}).items()):
            target = QRectF(x*w, y*h, (r-x)*w, (b-y)*h).intersected(rects[0])
            if number > 0 and target.width() >= 1 and target.height() >= 1:
                rects[number] = target
        self.canvas.image.setPixmap(pix)
        self.canvas.rects = rects
        self.strip.clear()
        if len(rects) > 1:
            for number, region in rects.items():
                text = f"分稿 {number}" if number else "整幅"
                if number and self.initial == page and number == self.matched:
                    text += "  ·  命中"
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, number)
                source = pix.copy(region.toAlignedRect()) if number else pix
                item.setData(Qt.DecorationRole, source.scaled(284, 152, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.strip.addItem(item)
        self.heading.setText(f"本页分稿  ·  {len(rects)-1} 份")
        self.rail.setVisible(len(rects) > 1)
        self.deck.setCurrentWidget(self.canvas)
        for control in self.tools:
            control.setEnabled(True)
        hints = ["滚轮缩放", "拖动平移"]
        if len(self.pages) > 1:
            hints.append("← → 翻页")
        if len(rects) > 1:
            hints.append("↑ ↓ 切换分稿")
        self.hint.setText("     ".join(hints))
        self.select_part(self._positions.get(page, 0))

    def _pick(self, row):
        if row >= 0:
            self.select_part(self.strip.item(row).data(Qt.UserRole))

    def select_part(self, number):
        if not self.canvas.rects:
            return
        if number not in self.canvas.rects:
            number = 0
        self._positions[self.page] = number
        if self.strip.count():
            self.strip.blockSignals(True)
            self.strip.setCurrentRow(list(self.canvas.rects).index(number))
            self.strip.scrollToItem(self.strip.currentItem())
            self.strip.blockSignals(False)
        self.canvas.show_part(number)
        rect = self.canvas.rects[number]
        title = f"分稿 {number}" if number else "整幅"
        if self.embedded:
            title = "内嵌图 · 原稿缺损，无法还原排版"
        self.caption.setText(f"{title}   ·   {rect.width():.0f} × {rect.height():.0f} px")

    def jump(self):
        if len(self.pages) < 2:
            return
        title = "选择内嵌图" if self.embedded else "跳转到指定页"
        item, confirmed = QInputDialog.getItem(self, title, "内嵌图编号" if self.embedded else "页码",
                                               [str(n) for n in self.pages], self.pages.index(self.page), False)
        if confirmed and int(item) != self.page:
            self.load(int(item))

    def turn(self, step):
        pos = self.pages.index(self.page) + step
        if 0 <= pos < len(self.pages):
            self.load(self.pages[pos])

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_PageUp, Qt.Key_PageDown):
            self.turn(-1 if key in (Qt.Key_Left, Qt.Key_PageUp) else 1)
        elif key in (Qt.Key_Up, Qt.Key_Down):
            step = -1 if key == Qt.Key_Up else 1
            if self.strip.count():
                row = self.strip.currentRow() + step
                if 0 <= row < self.strip.count():
                    self.strip.setCurrentRow(row)
            else:
                self.turn(step)
        elif key in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus):
            self.canvas.zoom(1 / 1.2 if key == Qt.Key_Minus else 1.2)
        elif key == Qt.Key_0:
            self.canvas.fit()
        elif key == Qt.Key_1:
            self.canvas.zoom()
        else:
            super().keyPressEvent(event)
