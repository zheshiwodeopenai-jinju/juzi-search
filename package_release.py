"""Build a portable archive from the frozen app manifest, never from the workspace."""
import argparse
import ast
from importlib import metadata
import os
from pathlib import Path
import re
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
NAME = "桔子搜索"
DIST = ROOT / "发行版"
APP = DIST / NAME
TARGET = DIST / (NAME + "便携版.zip")


def dependencies():
    """Use the pinned runtime wheels, never unrelated packages on the build machine."""
    yield f"Python {sys.version.split()[0]}", [Path(sys.base_prefix) / "LICENSE.txt"]
    lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    for line in [*lines, "PyInstaller"]:  # The bootloader ships with the executable.
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, _, version = line.strip().partition("==")
        pkg = metadata.distribution(name)
        if version and version != pkg.version:
            raise ValueError(f"Expected {name} {version}, found {pkg.version}")
        paths = [Path(pkg.locate_file(f)) for f in (pkg.files or [])
                 if re.search("license|notice|copying|copyright|[al]gpl-", f.name, re.I)
                 and (".dist-info" in str(f) or name == "onnxruntime")]
        license_name = pkg.metadata.get("License-Expression") or pkg.metadata.get("License") or ""
        title = f"{name} {pkg.version}\n{license_name}".strip()
        if name in {"PySide6-Essentials", "shiboken6"}:
            title += "\nhttps://doc.qt.io/qtforpython-6/licenses.html"
        elif name == "rapidocr-onnxruntime":
            title += "\nhttps://github.com/RapidAI/RapidOCR\nhttps://www.apache.org/licenses/LICENSE-2.0"
        yield title, paths


def notices():
    output = []
    for title, paths in dependencies():
        output.append(title)
        for file in paths:
            if file.is_file():
                output.extend([file.name, file.read_text(encoding="utf-8", errors="replace")])
    return "\n\n".join(output)


def prepare():
    toc = ROOT / "build" / NAME / "COLLECT-00.toc"
    manifest = ast.literal_eval(toc.read_text(encoding="utf-8"))[0]
    paths = []
    for dest, _, kind in manifest:
        rel = Path(dest)
        if kind != "EXECUTABLE":
            rel = "_internal" / rel
        elif dest != NAME + ".exe":
            raise ValueError(dest)
        path = APP / rel
        if (rel.is_absolute() or ".." in rel.parts or path.is_symlink() or not path.is_file()
                or not path.resolve().is_relative_to(APP.resolve()) or path.suffix.lower() in
                {".cdr", ".pdf", ".ai", ".psd", ".sqlite", ".sqlite3", ".db", ".csv", ".png",
                 ".jpeg", ".jpg", ".log", ".part", ".lnk"}):
            raise ValueError(f"Unexpected file: {rel}")
        paths.append(path)
    manual = (ROOT / "使用说明.md").read_text(encoding="utf-8").split("## 源码运行")[0]
    manual = re.sub(r"^#+ ", "", manual, flags=re.MULTILINE).replace("**", "").replace(chr(96), "")
    connection = (ROOT / "MCP使用说明.txt").read_text(encoding="utf-8")
    license_path = APP / "LICENSE.txt"
    license_path.write_bytes((ROOT / "LICENSE").read_bytes())
    paths.append(license_path)
    for title, body in [("使用说明", manual), ("MCP使用说明", connection), ("第三方组件", notices())]:
        path = APP / (title + ".txt")
        path.write_text(body, encoding="utf-8-sig")
        paths.append(path)
    return paths


def build():
    paths = prepare()
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        archive = Path(tmp) / TARGET.name
        with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=6) as z:
            for path in sorted(paths):
                z.write(path, path.relative_to(DIST).as_posix())
        with ZipFile(archive) as z:
            names = z.namelist()
            if len(names) != len(set(n.casefold() for n in names)) or z.testzip():
                raise ValueError("Archive failed verification")
            print(f"{len(names)} entries, {archive.stat().st_size / (1024**2):.1f} MiB")
        os.replace(archive, TARGET)
    print(TARGET)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Add notices and manuals without creating a ZIP")
    if parser.parse_args().prepare:
        prepare()
    else:
        build()
