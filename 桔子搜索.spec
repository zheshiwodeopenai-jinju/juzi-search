# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_delvewheel_libs_directory, get_package_paths

root = Path(SPECPATH)
name = "桔子搜索"
icon = str(root / "app.ico")
# RapidOCR 1.2.3 reads config.yaml and imports these as top-level packages.
_, ocr_dir = get_package_paths("rapidocr_onnxruntime")
ocr_modules = [p.name for p in Path(ocr_dir).glob("ch_ppocr_*") if p.is_dir()]
# The Windows wheel keeps the RLE extension's companion DLL outside psd_tools.
psd_data, psd_binaries = collect_delvewheel_libs_directory("psd_tools")
analysis = Analysis(
    [str(root / "main.py")],
    pathex=[str(root), ocr_dir],
    binaries=psd_binaries,
    datas=[(icon, ".")] + psd_data + collect_data_files("rapidocr_onnxruntime"),
    hiddenimports=["cdr_reader", "pdf_reader", "rapidocr_onnxruntime", "corel_reader",
                   "psd_tools", "psd_tools.compression._rle", "PIL.ImageCms",
                   "pythoncom", "pywintypes", "win32com.client.dynamic", "win32process", "win32timezone",
                   "win32event", "win32api",
                   "onnxruntime", "pymupdf", *ocr_modules],
    excludes=["tkinter", "matplotlib", "pandas", "torch", "torchvision",
              "tensorflow", "IPython", "pytest", "scipy", "sklearn",
              "PyQt5", "PyQt6", "PySide2", "pymupdf4llm", "pymupdf_layout",
              "pymupdf.layout", "__main__"],
)
# This QWidget app uses PyMuPDF for rasterisation and OpenCV only for stills.
# Omit the C++ SDK, optional layout models, video codecs and Qt Quick plugins.
analysis.datas = [item for item in analysis.datas
                  if not Path(item[0]).as_posix().startswith(
                      ("pymupdf/layout/", "pymupdf/mupdf-devel/"))]
unused = ("opencv_videoio_ffmpeg", "qt6qml", "qt6quick", "qt6virtualkeyboard",
          "qtvirtualkeyboardplugin", "qt6opengl", "opengl32sw", "qt6pdf", "qpdf.")
analysis.binaries = [item for item in analysis.binaries
                     if not Path(item[0]).name.lower().startswith(unused)]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name=name, icon=icon,
    console=False, upx=False,
)
dist = COLLECT(exe, analysis.binaries, analysis.datas, name=name, upx=False)
