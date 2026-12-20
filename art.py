from PySide6.QtCore import Qt, QByteArray, QSize
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

BLUE = "#2859DB"
INK = "#1A2945"
MUTED = "#61718B"

ICONS = {
    "link": '<path d="M10 13a5 5 0 0 0 7.5.6l3-3a5 5 0 0 0-7.1-7.1l-1.7 1.7M14 11a5 5 0 0 0-7.5-.6l-3 3a5 5 0 0 0 7.1 7.1l1.7-1.7"/>',
    "ai": '<path d="M4 20l7-16h2l7 16M7 14h10"/><circle cx="4" cy="20" r="1.4"/><circle cx="20" cy="20" r="1.4"/>',
    "psd": '<rect x="3" y="4" width="15" height="13" rx="2"/><path d="M4 15l5-5 3 3 3-3 3 3M7 20h12a2 2 0 0 0 2-2V8"/><circle cx="13" cy="8" r=".8"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.6"/><path d="m4 18 5-5 3 3 5-6 4 5"/>',
    "stack": '<path d="M2 7l10-5 10 5-10 5z M2 12l10 5 10-5M2 17l10 5 10-5"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.7"/><path d="m16 16 5 5"/>',
    "add": '<path d="M12 4v16M4 12h16"/>',
    "folder": '<path d="M2.5 7V5a1.5 1.5 0 011.5-1.5h5l2.6 3H20A1.5 1.5 0 0121.5 8v10a1.5 1.5 0 01-1.5 1.5H4A1.5 1.5 0 012.5 18z M3 9.5h18"/>',
    "pdf": '<path d="M13 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V9zM13 2v7h7M8 13h8m-8 4h5"/>',
    "cdr": '<path d="M3 3l16 4-1 7-5 5-6 1z M3 3l8 8M12 21l9-9"/><circle cx="12" cy="12" r="2"/>',
    "warn": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 4v.1"/>',
    "refresh": '<path d="M21 4v6h-6M3 20v-6h6M4 9a8.4 8.4 0 0114.2-3L21 10M3 14l3 4a8.5 8.5 0 0014-3"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "copy": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>',
    "go": '<path d="M14 4h6v6M20 4L10 14M9 4H5a1 1 0 00-1 1v14a1 1 0 001 1h14a1 1 0 001-1v-4"/>',
    "right": '<path d="M9 5l7 7-7 7"/>',
    "left": '<path d="M15 5l-7 7 7 7"/>',
    "shield": '<path d="M12 2L4 5v6q0 7 8 11 8-4 8-11V5z M8 11l3 3 5-5"/>',
    "clear": '<path d="M6 6l12 12M18 6L6 18"/>',
    "more": '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
}
FORMAT_COLORS = {"CDR": ("#138264", "#DCF6EC"), "PDF": ("#CB4549", "#FFE8E6"),
                 "AI": ("#A85608", "#FFF0D6"), "PSD": ("#1165AA", "#DEF0FF")}
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<defs><linearGradient id="b" x2=".75" y2="1"><stop stop-color="#FFB630"/><stop offset="1" stop-color="#F16B13"/></linearGradient></defs>
<rect width="64" height="64" rx="17" fill="url(#b)"/>
<path d="M28 15C26 9 22 8 17 8C18 13 22 16 28 15Z" fill="#FFF1AD"/>
<path d="M31 15C33 8 39 6 47 7C44 14 40 17 31 15Z" fill="white"/>
<circle cx="28" cy="34" r="15" stroke="white" stroke-width="5" fill="none"/>
<path d="M39 45L50 55" stroke="white" stroke-width="6" stroke-linecap="round"/>
<path d="M20 34Q20 28 26 26" fill="none" stroke="#FFF0BF" stroke-width="3.5" stroke-linecap="round"/></svg>"""
EMPTY = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 248 162">
<defs><linearGradient id="f" x2=".35" y2="1"><stop stop-color="#719dff"/><stop offset="1" stop-color="#3d6aee"/></linearGradient>
<linearGradient id="p" x2=".4" y2="1"><stop stop-color="#fff"/><stop offset="1" stop-color="#eef4ff"/></linearGradient></defs>
<ellipse cx="125" cy="146" rx="86" ry="6" fill="#eff4fd"/>
<circle cx="123" cy="79" r="74" fill="#f4f7ff"/>
<path d="M38 56Q37 47 46 47H91L106 60H190Q201 60 199 70L193 135H44Z" fill="#3152bf"/>
<g transform="rotate(-12 99 77)"><rect x="68" y="23" width="72" height="99" rx="6" fill="url(#p)" stroke="#d4e0fb" stroke-width="2"/>
<rect x="77" y="35" width="32" height="16" rx="4" fill="#f76662"/>
<path d="M83 47V39h3a2 2 0 010 4h-3m8 4v-8q6 0 6 4t-6 4m9 0v-8h5m-5 4h4" stroke="white" stroke-width="1.5" fill="none"/>
<path d="M79 61h48m-48 8h30" stroke="#c0d0ee" stroke-width="3" stroke-linecap="round"/></g>
<g transform="rotate(11 156 79)"><rect x="115" y="17" width="72" height="94" rx="6" fill="url(#p)" stroke="#d4e0fb" stroke-width="2"/>
<path d="M126 31h50v31h-50z" fill="#cef4eb"/><path d="M126 62l16-17 8 8 10-12 16 21z" fill="#35b897"/><circle cx="138" cy="39" r="4" fill="#65cbad"/></g>
<path d="M45 66h57q6 0 11 6l5 6h74q9 0 7 9l-7 48q-1 8-10 8H55q-8 0-9-8l-9-61q-1-8 8-8" fill="url(#f)"/>
<path d="M63 92h31M63 101h17" stroke="#dce8ff" stroke-width="4" stroke-linecap="round"/>
<g stroke-linecap="round"><path d="M182 121l23 23" stroke="#193885" stroke-width="13"/><circle cx="163" cy="101" r="29" fill="#d8efff" fill-opacity=".93" stroke="#2144a9" stroke-width="8"/>
<path d="M148 98q1-10 12-12" stroke="#fff" stroke-width="5" fill="none"/>
<path d="M30 23v12m-6-6h12m171 9v10m-5-5h10" stroke="#a1b9f9" stroke-width="3"/></g>
<circle cx="218" cy="76" r="4" fill="#75d4ba"/><circle cx="25" cy="108" r="3" fill="#98b4fd"/></svg>"""


def svg(source, width, height=None):
    pix = QPixmap(width * 2, (height or width) * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(QByteArray(source.encode())).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


def icon(name, color=MUTED, size=18):
    return QIcon(svg(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
                     f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" '
                     f'stroke-linejoin="round">{ICONS[name]}</svg>', size))


if __name__ == "__main__":
    from PySide6.QtWidgets import QApplication
    from PIL import Image
    from io import BytesIO
    from PySide6.QtCore import QBuffer, QIODevice
    app = QApplication([])
    out = QBuffer()
    out.open(QIODevice.WriteOnly)
    svg(LOGO, 128).save(out, "PNG")
    Image.open(BytesIO(out.data().data())).save("app.ico", sizes=[(n,n) for n in (16,24,32,48,64,128,256)])
