"""Copy local MCP connection details without touching any client configuration."""

import json
from pathlib import Path
import re
import subprocess
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QScrollArea, QWidget

import art
from widgets import button, label, layout, line


SERVER = "juzi_search"
EXAMPLES = (
    ("search", "查找正文含“安全生产”的设计稿，列出文件名和页码。"),
    ("image", "找出和这张图最像的 5 份设计稿，按相似度排序。"),
    ("go", "打开第一个搜索结果的原文件。"),
)


def mcp_command() -> tuple[str, list[str]]:
    """Return the executable and individual arguments, never a shell command."""
    if getattr(sys, "frozen", False):
        return sys.executable, ["--mcp"]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return str(python), [str(Path(__file__).resolve().with_name("main.py")), "--mcp"]


def mcp_json() -> str:
    command, args = mcp_command()
    return json.dumps({"mcpServers": {SERVER: {"command": command, "args": args}}},
                      ensure_ascii=False, indent=2)


def codex_toml() -> str:
    command, args = mcp_command()
    # JSON double-quoted strings also escape Windows backslashes in TOML.
    return (f"[mcp_servers.{SERVER}]\n"
            f"command = {json.dumps(command, ensure_ascii=False)}\n"
            f"args = {json.dumps(args, ensure_ascii=False)}\n")


class McpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 接入 · 桔子搜索")
        self.setObjectName("mcp")
        self.setStyleSheet("""
            QDialog#mcp, QWidget#instructions { background:white; }
            QPushButton[flat="true"] { font-size:13px; color:#2457C8; }
        """)
        outer = layout(self)
        header = layout(margin=(24, 20, 24, 16), gap=13, horizontal=True)
        logo = label()
        logo.setPixmap(art.svg(art.LOGO, 40))
        header.addWidget(logo)
        heading = layout(gap=4)
        heading.addWidget(label("AI 接入", 20, art.INK, True))
        heading.addWidget(label("仅支持本机通过 stdio 连接 MCP 的聊天客户端。",
                                13, art.MUTED, wrap=True))
        header.addLayout(heading, 1)
        outer.addLayout(header)
        outer.addWidget(line())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget(objectName="instructions")
        content = layout(body, (24, 17, 24, 15), 11)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        content.addWidget(label("客户端配置", 15, art.INK, True))
        content.addWidget(label("复制对应配置，合并到客户端已有的 MCP 设置中。",
                                13, art.MUTED, wrap=True))
        configs = layout(horizontal=True, gap=10)
        configs.addWidget(self._copy_button("通用 JSON", mcp_json(), primary=True), 1)
        configs.addWidget(self._copy_button("Codex TOML", codex_toml()), 1)
        content.addLayout(configs)

        command, args = mcp_command()
        panel = QFrame(objectName="panel")
        details = layout(panel, (14, 8, 9, 10), 5)
        for title, value in (("程序", command), ("参数", subprocess.list2cmdline(args))):
            row = layout(horizontal=True, gap=12)
            row.addWidget(label(title, 13, art.MUTED))
            # Soft breaks only affect this non-selectable label. The copy actions
            # always use the original, unmodified executable path and arguments.
            display = re.sub(r"\\|[^\\\s]{12}", lambda m: m[0] + "\u200b", value)
            field = label(display, 13, "#243D66", wrap=True)
            field.setAccessibleName(value)
            field.setToolTip(value)
            row.addWidget(field, 1)
            row.addWidget(self._copy_button("路径" if title == "程序" else title, value, flat=True))
            details.addLayout(row)
        content.addWidget(panel)

        content.addSpacing(4)
        content.addWidget(label("接入后可以这样问", 15, art.INK, True))
        for symbol, question in EXAMPLES:
            row = layout(horizontal=True, gap=9)
            icon = label()
            icon.setPixmap(art.icon(symbol, art.BLUE, 18).pixmap(18, 18))
            row.addWidget(icon)
            row.addWidget(label(question, 14, wrap=True), 1)
            row.addWidget(self._copy_button("示例提问", question, flat=True))
            content.addLayout(row)
        content.addWidget(label("以图搜图需要客户端能传入本机图片路径或图片数据。", 13, art.MUTED, wrap=True))
        content.addStretch()

        privacy = QFrame(objectName="reference")
        notice = layout(privacy, (11, 10, 11, 10), 8, True)
        shield = label()
        shield.setPixmap(art.icon("shield", art.BLUE, 18).pixmap(18, 18))
        notice.addWidget(shield)
        notice.addWidget(label("只接入你信任的 AI。它能看到搜索结果的文件名、路径和正文摘要。",
                               13, "#345586", wrap=True), 1)
        content.addWidget(privacy)
        outer.addWidget(line())
        footer = layout(margin=(24, 11, 24, 13), gap=12, horizontal=True)
        self.status = label("", 13, art.MUTED, wrap=True)
        self.reset = QTimer(self, singleShot=True, interval=2600)
        self.reset.timeout.connect(self._reset_status)
        self._reset_status()
        footer.addWidget(self.status, 1)
        close = button("关闭", action=self.accept)
        close.setMinimumWidth(82)
        close.setAutoDefault(False)
        footer.addWidget(close)
        outer.addLayout(footer)

        screen = parent.screen() if parent else self.screen()
        area = screen.availableGeometry().adjusted(12, 38, -12, -14)
        center = parent.window().frameGeometry().center() if parent else area.center()
        self.setMinimumSize(min(390, area.width()), min(320, area.height()))
        self.resize(min(625, area.width()), min(600, area.height()))
        self.move(max(area.left(), min(center.x() - self.width() // 2, area.right() - self.width() + 1)),
                  max(area.top(), min(center.y() - self.height() // 2, area.bottom() - self.height() + 1)))

    def _copy_button(self, name, text, primary=False, flat=False):
        caption = "复制" if name == "示例提问" else "复制" + (" " if not flat else "") + name
        btn = button(" " + caption, "copy", primary=primary, flat=flat, size=15)
        btn.setAccessibleName("复制" + (text if name == "示例提问" else name))
        btn.setAutoDefault(False)
        btn.clicked.connect(lambda: self._copy(name, text))
        return btn

    def _copy(self, name, text):
        QApplication.clipboard().setText(text)
        self.status.setText("已复制" + (" " if name in ("通用 JSON", "Codex TOML") else "") + name)
        self.status.setStyleSheet(f"font-size:13px;color:{art.BLUE};font-weight:600;")
        self.reset.start()

    def _reset_status(self):
        self.status.setText("复制不会更改客户端设置。")
        self.status.setStyleSheet(f"font-size:13px;color:{art.MUTED};")


def show_mcp_dialog(parent):
    dialog = McpDialog(parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
