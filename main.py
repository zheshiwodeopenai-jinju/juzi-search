"""Windows entry point for 桔子搜索."""
import multiprocessing
import os
import sys
from pathlib import Path

APP_NAME = "桔子搜索"


def main():
    if sys.argv[1:] == ["--mcp"]:
        from mcp_server import run
        return run()

    if len(sys.argv) == 4 and sys.argv[1] == "--self-test":
        from worker import self_test
        return self_test(sys.argv[2], sys.argv[3])

    from PySide6.QtCore import QLockFile, QTimer
    background = "--sync" in sys.argv
    # Keep the catalogue, settings and process lock shared with earlier builds.
    data = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "JinjuDesignSearch"
    if background and not (data / "index.sqlite3").is_file():
        return 0
    import ctypes
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui import Window, STYLE
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Jinju.DesignSearch.1")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("app.ico"))))
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(STYLE)
    data.mkdir(parents=True, exist_ok=True)
    raise_flag, sync_flag = data / "show.request", data / "sync.request"
    lock = QLockFile(str(data / "running.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(250):
        (sync_flag if background else raise_flag).touch()
        return 0
    try:
        window = Window(data / "index.sqlite3", manage_schedule=True, background=background)

        def requests():
            if raise_flag.exists():
                raise_flag.unlink(missing_ok=True)
                window.bring_forward()
            if sync_flag.exists():
                sync_flag.unlink(missing_ok=True)
                window.scheduled_sync()

        timer = QTimer(window, interval=700)
        timer.timeout.connect(requests)
        timer.start()
        if background:
            window.scheduled_sync()
            if not window.bg.scanning:
                window.close()
                return 0
        else:
            window.show()
        return app.exec()
    except Exception as exc:
        if not background:
            QMessageBox.critical(None, APP_NAME, "无法打开本地文件库。\n" + str(exc))
        return 1
    finally:
        lock.unlock()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
