"""Read local scratch copies with a private CorelDRAW automation server."""

import atexit
import math
import os
import re
import shutil
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

# VGCore constants. Late binding avoids version-specific makepy files in the EXE.
_PNG, _SELECTION, _RGB, _ANTIALIAS, _TEXT = 802, 2, 4, 1, 6
_local = threading.local()


def _servers():
    """Find versioned installations, including ones outside Program Files."""
    if os.name != "nt":
        return []
    import winreg
    root = winreg.HKEY_CLASSES_ROOT
    base = "CorelDRAW.Application"
    requested = os.getenv("JINJU_COREL_VERSION", "").strip()
    if requested:
        names = [base + "." + requested] if requested.isdecimal() else []
    else:
        versions = []
        for index in range(winreg.QueryInfoKey(root)[0]):
            with suppress(OSError):
                name = winreg.EnumKey(root, index)
                if re.fullmatch(r"CorelDRAW\.Application\.\d+", name, re.I):
                    versions.append((int(name.rsplit(".", 1)[1]), name))
        names = [name for _, name in sorted(versions, reverse=True)] + [base]
    result = []
    for name in names:
        with suppress(OSError):
            clsid = winreg.QueryValue(root, name + r"\CLSID")
            winreg.QueryValue(root, rf"CLSID\{clsid}\LocalServer32")
            if clsid not in result:
                result.append(clsid)
    return result


def _retry(call):
    # Corel may temporarily reject automation while its plug-ins initialize.
    deadline = time.monotonic() + 8
    while True:
        try:
            return call()
        except Exception as exc:
            if (getattr(exc, "hresult", None) not in (-2147418111, -2147417846)
                    or time.monotonic() >= deadline):
                raise
            time.sleep(.2)


def _pid(app):
    import win32process
    handle = app.AppWindow.Handle
    return win32process.GetWindowThreadProcessId(handle)[1] if handle else 0


def _private(app, pid, documents):
    # A previously hidden automation server can be adopted by the desktop user.
    return bool(pid and _pid(app) == pid and not app.Visible and app.Documents.Count == documents)


def _identity(app, pid):
    import win32api
    import win32process

    handle = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        created = win32process.GetProcessTimes(handle)["CreationTime"]
    finally:
        handle.Close()
    return f"{pid} {app.AppWindow.Handle} {created.isoformat()}"


def _claim(app, pid, clsid, existing):
    """Some Corel installations retain the server even after Quit and COM release.

    A parser may reclaim *only* our own still-hidden, idle instance. Revalidate
    the process creation time and HWND, and exclude other parsers for its lifetime.
    """
    import win32event
    root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "JinjuDesignSearch"
    marker = root / f"corel-{clsid}.owner"
    if pid in existing and not marker.is_file():
        return False
    mutex = win32event.CreateMutex(None, False, rf"Local\JinjuDesignSearch-Corel-{pid}")
    result = win32event.WaitForSingleObject(mutex, 0)
    if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
        mutex.Close()
        return False
    claimed = False
    try:
        identity = _identity(app, pid)
        if pid in existing and marker.read_text(encoding="ascii") != identity:
            return False
        if not _retry(lambda: _private(app, pid, 0)):
            if pid in existing:
                marker.unlink(missing_ok=True)
            return False
        if pid not in existing:
            root.mkdir(exist_ok=True, parents=True)
            marker.write_text(identity, encoding="ascii")
        _local.lease = mutex, marker
        claimed = True
        return True
    finally:
        if not claimed:
            win32event.ReleaseMutex(mutex)
            mutex.Close()


def _start(servers):
    import pythoncom
    import pywintypes
    import win32process
    from win32com.client import dynamic

    existing = set(win32process.EnumProcesses())
    for clsid in servers:
        try:
            # Dispatch(progid) could attach to the user's interactive session.
            raw = pythoncom.CoCreateInstance(pywintypes.IID(clsid), None,
                                             pythoncom.CLSCTX_LOCAL_SERVER,
                                             pythoncom.IID_IDispatch)
            app = dynamic.Dispatch(raw)
            pid = _retry(lambda: _pid(app))
            if pid and _claim(app, pid, clsid, existing):
                return app, pid
        except Exception:
            continue
    raise RuntimeError("未能启动独立的 CorelDRAW 后台实例，请检查安装或稍后重试")


def close_corel():
    """Called in the owning parser thread, never from a timer or another process."""
    session = getattr(_local, "session", None)
    _local.session = None
    lease = getattr(_local, "lease", None)
    _local.lease = None
    idle = False
    if session is not None:
        app, pid = session
        with suppress(Exception):
            idle = _retry(lambda: _private(app, pid, 0))
            if idle:
                _retry(lambda: app.Quit())
        del session, app
    if getattr(_local, "initialized", False):
        import pythoncom
        _local.initialized = False
        pythoncom.CoUninitialize()
    if lease is not None:
        import win32event
        mutex, marker = lease
        if not idle:
            with suppress(OSError):
                marker.unlink(missing_ok=True)
        win32event.ReleaseMutex(mutex)
        mutex.Close()


atexit.register(close_corel)


def _session():
    session = getattr(_local, "session", None)
    if session is not None:
        with suppress(Exception):
            if _retry(lambda: _private(*session, 0)):
                return session
        close_corel()
    servers = _servers()
    if not servers:
        raise RuntimeError("未检测到可自动化的 CorelDRAW")
    import pythoncom
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    _local.initialized = True
    try:
        _local.session = _start(servers)
    except Exception:
        close_corel()
        raise
    return _local.session


def _artwork(app, page):
    page.Activate()
    selected = app.CreateShapeRange()
    layers = page.AllLayers
    for index in range(1, layers.Count + 1):
        layer = layers.Item(index)
        if (layer.IsSpecialLayer and not layer.IsDesktopLayer) or not layer.Visible:
            continue
        if layer.Shapes.Count:
            # Corel's desktop layer contains off-page designs and defaults to
            # non-printable. Only the unsaved scratch document is changed.
            if not layer.Editable:
                layer.Editable = True
            if not layer.Printable:
                layer.Printable = True
            selected.AddRange(layer.Shapes.All())
    with suppress(Exception):
        page.UnlockAllShapes()
    return selected


def _native_text(shapes):
    objects = shapes.Shapes.FindShapes("", _TEXT, True)
    lines = []
    for i in range(1, objects.Count + 1):
        text = objects.Item(i).Text.Story.Text
        if text:
            lines.append(text.replace("\x00", "").replace("\r", "\n").strip())
    return "\n".join(lines).strip()


def _render(doc, shapes, output):
    width, height = shapes.SizeWidth, shapes.SizeHeight
    longest = max(width, height)
    if not math.isfinite(longest) or longest <= 0:
        raise ValueError("Invalid artwork bounds")
    w, h = (max(1, round(size / longest * 3072)) for size in (width, height))
    shapes.CreateSelection()
    # Supply explicit null interface pointers. Some VGCore type libraries encode
    # their omitted optional object arguments as integers, invalid in pywin32.
    exporter = doc.ExportBitmap(str(output), _PNG, _SELECTION, _RGB, w, h, 72, 72,
                                _ANTIALIAS, False, False, False, False, 0, None, None)
    exporter.Finish()
    data = output.read_bytes()
    output.unlink()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("CorelDRAW did not export PNG")
    return data


def _open(app, source):
    # OpenDocumentAsCopy is intended for native drawings. In CorelDRAW 25 it
    # returns a zero-page document for Illustrator 8, bypassing the AI importer.
    if source.suffix == ".ai":
        return app.OpenDocument(str(source))
    try:
        open_copy = app.OpenDocumentAsCopy
    except AttributeError:  # Older CorelDRAW versions.
        return app.OpenDocument(str(source))
    return open_copy(str(source), app.CreateStructOpenOptions())


def read_corel(path, full_sink, target=0):
    """Return editable text and pass full-page PNGs to the shared OCR/visual index."""
    suffix = Path(path).suffix.lower()
    if suffix not in (".cdr", ".ai") or target < 0:
        return [], "CorelDRAW 不支持此文件或页码"
    pages, warnings = [], []
    rendered = 0
    try:
        app, pid = _session()
    except RuntimeError as exc:
        return [], str(exc)
    except Exception:
        return [], "无法启动 CorelDRAW 自动化组件"
    try:
        with tempfile.TemporaryDirectory(prefix="juzi-corel-", ignore_cleanup_errors=True) as tmp:
            source = Path(tmp) / ("source" + suffix)
            shutil.copyfile(path, source)
            if not _retry(lambda: _private(app, pid, 0)):
                return [], "CorelDRAW 后台实例正在使用中"
            doc = _retry(lambda: _open(app, source))
            try:
                count = doc.Pages.Count
                if target > count:
                    return [], f"CorelDRAW 文件没有第 {target} 页"
                for number in ([target] if target else range(1, count + 1)):
                    if not _private(app, pid, 1):
                        warnings.append("CorelDRAW 后台实例正在使用中，已停止读取")
                        break
                    try:
                        shapes = _artwork(app, doc.Pages.Item(number))
                        if not shapes.Count:
                            continue
                    except Exception:
                        warnings.append(f"第 {number} 页对象读取失败")
                        continue
                    try:
                        if text := _native_text(shapes):
                            pages.append((number, text))
                    except Exception:
                        warnings.append(f"第 {number} 页原生文字读取失败")
                    if full_sink is not None:
                        try:
                            full_sink(number, _render(doc, shapes, Path(tmp) / f"{number}.png"))
                            rendered += 1
                        except Exception:
                            warnings.append(f"第 {number} 页全幅图像读取失败")
            finally:
                if _retry(lambda: _private(app, pid, 1)):
                    doc.Dirty = False
                    doc.Close()
    except Exception:
        warnings.append(f"CorelDRAW 未能完整读取 {suffix[1:].upper()} 文件")
    if not pages and not rendered and not warnings:
        warnings.append("CorelDRAW 未找到可见的设计内容")
    note = warnings[0] if warnings else ""
    if len(warnings) > 1:
        note += f"（共 {len(warnings)} 项提示）"
    return pages, note
