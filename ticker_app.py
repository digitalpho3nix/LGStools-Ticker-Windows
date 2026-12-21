#!/usr/bin/env python3
"""Scrolling event ticker for Windows, macOS and Linux."""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

if sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")  # Wayland won't let apps position windows

from PySide6.QtCore import Qt, QUrl, QLocale, QTime, QRect, QPointF
from PySide6.QtGui import QIcon, QColor, QFont, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter, QPixmap
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox, QFontComboBox, QFormLayout,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QSpinBox, QWidget)

if getattr(sys, "frozen", False):  # packaged app: the bundle itself must stay unchanged
    if sys.platform == "win32":
        HERE = Path(os.environ["APPDATA"]) / "Event Ticker"
    else:
        HERE = Path.home() / ("Library/Application Support/Event Ticker" if sys.platform == "darwin"
                              else ".config/event-ticker")
    if sys.platform.startswith("linux"):
        # Stop the bundled libraries leaking into xprop, the web browser and so on
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if original:
            os.environ["LD_LIBRARY_PATH"] = original
    HERE.mkdir(parents=True, exist_ok=True)
else:
    HERE = Path(__file__).resolve().parent
CFG, TXT = HERE / "ticker-settings.json", HERE / "ticker.txt"
ICON = Path(__file__).resolve().parent / "icon.png"

# ---- footer details: edit these ----
CREDITS = "Created by Chris, Geographe Tech Support"
WEBSITE = "https://lgstools.com"
DONATE = "https://buymeacoffee.com/chrislane"


def clock_text(seconds, mode="System"):
    locale = QLocale.system()
    fmt = {"12-hour": "h:mm AP", "24-hour": "HH:mm"}.get(mode) or locale.timeFormat(QLocale.ShortFormat)
    if seconds and "ss" not in fmt:
        fmt = fmt.replace("mm", "mm:ss")
    return locale.toString(QTime.currentTime(), fmt)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class APPBARDATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                    ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(APPBARDATA)]

    def appbar(message, data):
        shell32.SHAppBarMessage(message, ctypes.byref(data))

    def appbar_data(hwnd):
        return APPBARDATA(cbSize=ctypes.sizeof(APPBARDATA), hWnd=hwnd)

    def dock(hwnd):
        """Reserve space at the bottom of the window's screen, in physical pixels."""
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
        win = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(win))
        h = win.bottom - win.top
        d = appbar_data(hwnd)
        appbar(0, d)  # register
        d.uEdge = 3   # bottom
        m = info.rcMonitor
        d.rc = wintypes.RECT(m.left, m.bottom - h, m.right, m.bottom)
        appbar(2, d)  # query: moves up if the taskbar is there
        d.rc.top = d.rc.bottom - h
        appbar(3, d)  # reserve
        user32.SetWindowPos(hwnd, None, d.rc.left, d.rc.top, d.rc.right - d.rc.left, h, 0x14)

    def undock(hwnd):
        appbar(1, appbar_data(hwnd))


class ColourButton(QPushButton):
    def __init__(self, value):
        super().__init__()
        self.set(value)
        self.clicked.connect(self.pick)

    def set(self, value):
        self.value = value
        self.setText(value)
        light = QColor(value).lightness() > 128
        self.setStyleSheet(f"background:{value}; color:{'black' if light else 'white'}")

    def pick(self):
        c = QColorDialog.getColor(QColor(self.value), self)
        if c.isValid():
            self.set(c.name())


class Bar(QOpenGLWidget):
    def __init__(self, area, o):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_X11NetWmWindowTypeDock)
        self.o, self.start = o, time.perf_counter()
        self.frameSwapped.connect(self.update)  # redraw once per screen refresh
        h = max(10, area.height() * o["height"] // 100)
        self.setFixedSize(area.width(), h)
        self.move(area.x(), area.y() + area.height() - h)
        self.font_ = QFont(o["font"])
        self.font_.setPixelSize(max(8, h * o["size"] // 100))
        self.font_.setBold(o["bold"])
        self.font_.setLetterSpacing(QFont.AbsoluteSpacing, o["letter"])
        sample = "00:00:00 PM" if o["seconds"] else "00:00 PM"
        self.clock_w = 0 if o["clock"] == "Off" else int(QFontMetricsF(self.font_).horizontalAdvance(sample)) + 20
        self.strip, self.loop = self.make_strip(h)

    def make_strip(self, h):
        fm, gap = QFontMetricsF(self.font_), self.o["gap"]
        items, x = [], 0.0
        for line in self.o["lines"]:
            items.append((x, line))
            x += fm.horizontalAdvance(line) + gap / 2
            items.append((x, "\u2022"))
            x += fm.horizontalAdvance("\u2022") + gap / 2
        width, ratio = max(1, int(x)), self.devicePixelRatioF()
        pm = QPixmap(int(width * ratio), int(h * ratio))
        pm.setDevicePixelRatio(ratio)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(self.font_)
        p.setPen(QColor(self.o["fore"]))
        for pos, text in items:
            p.drawText(QRect(int(pos), 0, int(fm.horizontalAdvance(text)) + 10, h),
                       Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine, text)
        p.end()
        return pm, width

    def paintGL(self):
        o, p = self.o, QPainter(self)
        back = QLinearGradient(0, 0, self.width(), 0)
        back.setColorAt(0, QColor(o["colour1"]))
        back.setColorAt(1, QColor(o["colour2"] if o["grad"] else o["colour1"]))
        p.fillRect(self.rect(), back)
        p.setRenderHint(QPainter.SmoothPixmapTransform)  # allows movement by fractions of a pixel
        x = -(((time.perf_counter() - self.start) * o["speed"]) % self.loop)
        while x < self.width():
            p.drawPixmap(QPointF(x, 0), self.strip)
            x += self.loop
        if self.clock_w:
            cx = 0 if o["clock"] == "Left" else self.width() - self.clock_w
            box = QRect(cx, 0, self.clock_w, self.height())
            p.fillRect(box, back)
            p.fillRect(box, QColor(0, 0, 0, 90))
            p.setFont(self.font_)
            p.setPen(QColor(o["fore"]))
            p.drawText(box, Qt.AlignCenter, clock_text(o["seconds"], o["timefmt"]))

    def reserve_space(self):
        """Windows and X11: keep maximised windows above the bar."""
        if sys.platform == "win32":
            dock(int(self.winId()))
            return
        if QGuiApplication.platformName() != "xcb" or not shutil.which("xprop"):
            return
        r = self.devicePixelRatioF()
        screens = QGuiApplication.screens()
        root_h = max(int(s.geometry().y() + s.geometry().height() * s.devicePixelRatio()) for s in screens)
        bottom = root_h - int(self.y() * r)
        x0 = int(self.x() * r)
        x1 = x0 + int(self.width() * r) - 1
        value = f"0,0,0,{bottom},0,0,0,0,0,0,{x0},{x1}"
        subprocess.run(["xprop", "-id", str(int(self.winId())), "-f", "_NET_WM_STRUT_PARTIAL", "32c",
                        "-set", "_NET_WM_STRUT_PARTIAL", value], check=False)


class Settings(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Event Ticker")
        self.bars = []
        # Captured before any bar reserves space, so updates don't stack upwards
        self.areas = [s.availableGeometry() for s in QGuiApplication.screens()]
        form = QFormLayout(self)
        self.text = QPlainTextEdit("Welcome to tonight's event!")
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        if TXT.exists():
            self.text.setPlainText(TXT.read_text(encoding="utf-8-sig", errors="replace").rstrip())
        form.addRow("Headlines (one per line)", self.text)
        self.w = {}

        def add(key, label, widget):
            self.w[key] = widget
            form.addRow(label, widget)

        def number(lo, hi, value):
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setValue(value)
            return s

        def check(label, on):
            c = QCheckBox(label)
            c.setChecked(on)
            return c

        add("font", "Font", QFontComboBox())
        add("bold", "Style", check("Bold", True))
        add("size", "Text size (% of bar)", number(20, 90, 60))
        add("letter", "Letter spacing (px)", number(-5, 50, 0))
        add("gap", "Gap between headlines (px)", number(0, 1000, 80))
        add("speed", "Scroll speed (px/sec)", number(10, 1000, 150))
        add("height", "Bar height (% of screen)", number(2, 25, 7))
        add("colour1", "Background colour", ColourButton("#b00020"))
        add("grad", "Gradient", check("Use gradient", False))
        add("colour2", "Gradient end colour", ColourButton("#1a237e"))
        add("fore", "Text colour", ColourButton("#ffffff"))
        clock = QComboBox()
        clock.addItems(["Right", "Left", "Off"])
        add("clock", "Clock position", clock)
        timefmt = QComboBox()
        timefmt.addItems(["System", "12-hour", "24-hour"])
        add("timefmt", "Time format", timefmt)
        add("seconds", "Clock", check("Show seconds", False))

        self.screens = QListWidget()
        self.screens.setMaximumHeight(90)
        primary = QGuiApplication.primaryScreen()
        for i, s in enumerate(QGuiApplication.screens()):
            g = s.geometry()
            item = QListWidgetItem(f"{i + 1}: {s.name()} {g.width()}x{g.height()}" + ("  (main)" if s == primary else ""))
            item.setCheckState(Qt.Unchecked if s == primary and len(self.areas) > 1 else Qt.Checked)
            self.screens.addItem(item)
        form.addRow("Show on", self.screens)

        row = QHBoxLayout()
        for label, fn in (("Start / Update", self.start), ("Stop", self.stop)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        form.addRow(row)

        licence = QUrl.fromLocalFile(str(ICON.parent / "LICENSE.txt")).toString()
        links = [("Website", WEBSITE),
                 ("Buy me a coffee", DONATE),
                 ("Freeware licence", licence),
                 ("LGPL v3 licence", "https://www.gnu.org/licenses/lgpl-3.0.html"),
                 ("Qt for Python licences", "https://doc.qt.io/qtforpython-6/licenses.html")]
        link = [f'<a href="{url}">{name}</a>' for name, url in links]
        html = " | ".join(link[:3]) + "<br>" + " | ".join(link[3:])
        footer = QLabel(f"{CREDITS}<br>Built with PySide6 (Qt), used under the LGPL v3<br>{html}")
        footer.setAlignment(Qt.AlignCenter)
        footer.setOpenExternalLinks(True)
        form.addRow(footer)
        self.load()

    def values(self):
        out = {}
        for k, w in self.w.items():
            if isinstance(w, QFontComboBox): out[k] = w.currentFont().family()
            elif isinstance(w, QComboBox): out[k] = w.currentText()
            elif isinstance(w, QCheckBox): out[k] = w.isChecked()
            elif isinstance(w, QSpinBox): out[k] = w.value()
            else: out[k] = w.value
        out["screens"] = [i for i in range(self.screens.count()) if self.screens.item(i).checkState() == Qt.Checked]
        return out

    def load(self):
        try:
            c = json.loads(CFG.read_text(encoding="utf-8"))
            for k, w in self.w.items():
                if k not in c: continue
                if isinstance(w, QFontComboBox): w.setCurrentFont(QFont(c[k]))
                elif isinstance(w, QComboBox): w.setCurrentText(c[k])
                elif isinstance(w, QCheckBox): w.setChecked(c[k])
                elif isinstance(w, QSpinBox): w.setValue(c[k])
                else: w.set(c[k])
            for i in range(self.screens.count()):
                self.screens.item(i).setCheckState(Qt.Checked if i in c["screens"] else Qt.Unchecked)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def save(self):
        CFG.write_text(json.dumps(self.values(), indent=2), encoding="utf-8")
        TXT.write_text(self.text.toPlainText(), encoding="utf-8")

    def start(self):
        self.save()
        self.stop()
        o = self.values()
        o["lines"] = [l for l in self.text.toPlainText().splitlines() if l.strip()] or [" "]
        for i in o["screens"]:
            if i < len(self.areas):
                bar = Bar(self.areas[i], o)
                bar.show()
                bar.reserve_space()
                self.bars.append(bar)

    def stop(self):
        for b in self.bars:
            if sys.platform == "win32":
                undock(int(b.winId()))
            b.close()
            b.deleteLater()
        self.bars = []

    def closeEvent(self, e):
        self.save()
        self.stop()
        e.accept()
        QApplication.quit()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(ICON)))
    win = Settings()
    win.show()
    sys.exit(app.exec())
