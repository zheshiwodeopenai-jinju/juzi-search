import os
from datetime import datetime

from PySide6.QtCore import Qt, QRect, QSize
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QHBoxLayout, QVBoxLayout, QPushButton, QFrame, QWidget, QLabel,
                               QStyledItemDelegate, QStyle, QSizePolicy)

import art
import library

STYLE = """
QWidget { color:#1A2945; font-family:"Microsoft YaHei UI"; font-size:14px; }
QWidget#main, QMenu, QMessageBox { background:white; }
QWidget#rail { background:#F5F7FC; border-right:1px solid #E3E9F2; }
QLabel { background:transparent; border:0; }
QPushButton { background:white; border:1px solid #DAE1ED; border-radius:8px; padding:8px 13px; font-weight:500; }
QPushButton:hover { background:#F0F5FF; color:#2458D7; border-color:#BFCFF3; }
QPushButton:pressed { background:#E1EAFD; }
QPushButton[primary="true"] { color:white; border:0; background:#2859DB; font-weight:600; }
QPushButton[primary="true"]:hover { background:#1949C8; }
QPushButton[primary="true"]:pressed { background:#173BA8; }
QPushButton[flat="true"] { border:0; background:transparent; color:#51607B; padding:5px 7px; }
QPushButton[flat="true"]:hover { background:#E7EEFC; color:#244ECD; }
QPushButton[flat="true"]:checked { background:#DFE9FF; color:#234FCC; font-weight:600; }
QPushButton:disabled, QPushButton[flat="true"]:disabled { color:#9BAAC0; background:#F0F3F8; border:0; }
QPushButton:focus { border:1px solid #9FB9FA; }
QPushButton#nav { text-align:left; padding:8px 11px; }
QPushButton#nav:checked { background:#E4ECFF; color:#244FCB; }
QPushButton#root { text-align:left; padding:7px; font-size:13px; }
QPushButton#root:disabled { color:#9BAAC0; }
QLineEdit { color:#172B50; background:#F7F9FC; border:1px solid #DCE4EF; border-radius:10px;
            padding:6px 9px; selection-background-color:#2859DB; font-size:15px; }
QLineEdit:focus { background:white; border:1px solid #729AF9; }
QCheckBox { color:#52627D; spacing:7px; font-size:13px; }
QCheckBox::indicator { width:15px; height:15px; }
QListView { border:0; outline:0; background:white; }
QScrollArea { border:0; background:transparent; }
QScrollBar:vertical { width:8px; background:transparent; }
QScrollBar::handle:vertical { background:#D2DBEB; border-radius:4px; min-height:32px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical { background:transparent; }
QFrame#rule { background:#E4EAF3; border:0; }
QFrame#panel { background:#FAFBFE; border:1px solid #E0E7F2; border-radius:14px; }
QFrame#reference { background:#F4F7FF; border:1px solid #DDE7FF; border-radius:10px; }
QFrame#pill { background:#EFF3F9; border-radius:8px; border:0; }
QFrame#pill QPushButton { background:transparent; border:0; color:#53627B; padding:5px 12px; font-size:13px; border-radius:6px; }
QFrame#pill QPushButton:checked { background:white; color:#2457D9; font-weight:600; }
QFrame#pill QPushButton:hover { color:#2457D9; }
QMenu { border:1px solid #D9E2F1; padding:5px; }
QMenu::item { padding:7px 21px 7px 12px; border-radius:4px; }
QMenu::item:selected { background:#ECF2FE; }
QComboBox { border:0; padding:4px 8px; color:#586680; font-size:13px; }
QComboBox:hover { background:#EFF4FB; border-radius:5px; }
QComboBox::drop-down { border:0; width:20px; }
QComboBox QAbstractItemView { background:white; selection-background-color:#EAF1FF; selection-color:#2248BD; }
QProgressBar { border:none; background:#DAE4F7; border-radius:3px; }
QProgressBar::chunk { border-radius:3px; background:#3969E4; }
QToolTip { color:white; background:#223558; padding:6px; border:0; }
"""


def layout(parent=None, margin=0, gap=0, horizontal=False):
    box = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    if isinstance(margin, tuple):
        box.setContentsMargins(*margin)
    else:
        box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(gap)
    return box


def line(vertical=False):
    result = QFrame()
    result.setObjectName("rule")
    if vertical:
        result.setFixedWidth(1)
    else:
        result.setFixedHeight(1)
    return result


def label(text="", size=14, color=art.INK, bold=False, wrap=False):
    result = QLabel(text)
    result.setTextFormat(Qt.PlainText)
    result.setStyleSheet(f"color:{color};font-size:{size}px;font-weight:{600 if bold else 400};")
    if wrap:
        result.setWordWrap(True)
        result.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return result


def button(text="", symbol=None, action=None, primary=False, flat=False, size=17):
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setProperty("primary", primary)
    btn.setProperty("flat", flat)
    if symbol:
        btn.setIcon(art.icon(symbol, "white" if primary else art.MUTED, size))
        btn.setIconSize(QSize(size, size))
    if action:
        btn.clicked.connect(action)
    return btn


def short_date(data, full=False):
    try:
        d = datetime.fromtimestamp(data["modified"] / 1e9)
        return d.strftime("%Y-%m-%d %H:%M" if full else "%Y-%m-%d")
    except (OSError, ValueError, OverflowError):
        return ""


def file_size(size):
    for suffix in ("B", "KB", "MB", "GB"):
        if size < 1024 or suffix == "GB":
            return f"{size:.1f} {suffix}" if suffix != "B" else f"{size} B"
        size /= 1024


class ResultPainter(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.words = []
        self.grouped = False
        self.folder_icon = art.icon("folder", "#BE7D17", 26)

    def sizeHint(self, option, index):
        return QSize(250, 94)

    def draw_line(self, painter, value, x, y, width, size, color, weight=False, path=False):
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(size)
        if weight:
            font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        string = fm.elidedText(value, Qt.ElideMiddle if path else Qt.ElideRight, width)
        if self.words:
            compact = library.norm(string)
            for word in self.words:
                pos = compact.find(word)
                if pos < 0:
                    continue
                # Mark the first visible match, retaining original case and spacing.
                offsets = [i for i,c in enumerate(string) for _ in library.norm(c)]
                if pos + len(word) > len(offsets):
                    continue
                begin, end = offsets[pos], offsets[pos+len(word)-1]+1
                a, b = fm.horizontalAdvance(string[:begin]), fm.horizontalAdvance(string[:end])
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#FFE9A6"))
                painter.drawRoundedRect(x+a, y-fm.ascent(), b-a, fm.height(), 3, 3)
        painter.setPen(QColor(color))
        painter.drawText(x, y, string)

    def paint(self, painter, option, index):
        hit = index.data(Qt.UserRole)
        if not hit:
            return
        p, rect = painter, option.rect.adjusted(0, 2, -5, -3)
        p.save()
        p.setRenderHint(p.RenderHint.Antialiasing)
        p.setClipRect(rect)
        active = option.state & QStyle.State_Selected
        hover = option.state & QStyle.State_MouseOver
        p.setPen(QColor("#C7D9FF" if active else "#EBEFF6"))
        p.setBrush(QColor("#EFF5FF" if active else "#F9FBFE" if hover else "#FFFFFF"))
        p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 10, 10)
        x, y = rect.x(), rect.y()
        d = hit.data
        fg, bg = art.FORMAT_COLORS[d["kind"]]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFF1D4" if self.grouped else bg))
        p.drawRoundedRect(x+14, y+22, 43, 45, 9, 9)
        if self.grouped:
            self.folder_icon.paint(p, QRect(x+22, y+31, 27, 27))
        else:
            self.draw_line(p, d["kind"], x+(28 if d["kind"]=="AI" else 21), y+50, 39, 13, fg, True)
        x += 71
        width = rect.width()-88
        name = (os.path.basename(d["folder"]) or d["folder"]) if self.grouped else d["name"]
        meta = f"{hit.matches} 个文件" if self.grouped else short_date(d)
        if width > 255:
            self.draw_line(p, meta, x+width-77, y+27, 83, 12, "#78869B")
        self.draw_line(p, name, x, y+28, width-(83 if width > 255 else 0), 15, art.INK, True)
        if hit.score is not None:
            detail = d["name"] if self.grouped else file_size(d["size"])
            if hit.part:
                detail = f"分稿 {hit.part}  ·  {detail}"
            location = f"内嵌图 {hit.page}" if d.get("render_source")=="embedded" else f"第 {hit.page} 页"
            body = f"相似度 {hit.score:.1f}%  ·  {location}  ·  {detail}"
            color = art.BLUE
        elif hit.snippet:
            body = f"{hit.source}  ·  {hit.snippet}"
            color = "#3A4C67"
        elif d["state"] == "pending":
            body, color = "等待识别图文", "#697993"
        elif d["note"]:
            body, color = d["note"], "#A5650F"
        elif self.grouped:
            body, color = d["name"], art.MUTED
        else:
            body = "  ·  ".join(filter(None, [hit.source+"匹配" if hit.source else "", file_size(d["size"]),
                                              "正文已收录"]))
            color = "#526580"
        self.draw_line(p, body, x, y+50, width, 13, color)
        self.draw_line(p, d["customer_name"]+"  ·  "+d["folder"], x, y+72, width, 12, "#74839C", path=True)
        p.restore()
