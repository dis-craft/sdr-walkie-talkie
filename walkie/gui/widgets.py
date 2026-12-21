"""Custom-painted dashboard widgets (QPainter only, no extra dependencies)."""

import math

import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets

BG = QtGui.QColor("#11161c")
FG = QtGui.QColor("#d8dee9")
DIM = QtGui.QColor("#5c6773")
GRID = QtGui.QColor("#26303a")
ACCENT = QtGui.QColor("#4fc3f7")
GOOD = QtGui.QColor("#66bb6a")
WARN = QtGui.QColor("#ffca28")
BAD = QtGui.QColor("#ef5350")
TXC = QtGui.QColor("#ff7043")
RXC = QtGui.QColor("#42a5f5")


def _painter(w):
    p = QtGui.QPainter(w)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.fillRect(w.rect(), BG)
    return p


class Led(QtWidgets.QWidget):
    def __init__(self, label, color=GOOD):
        super().__init__()
        self.label, self.color, self.on = label, color, False
        self.setMinimumSize(120, 22)

    def set(self, on, color=None):
        self.on = bool(on)
        if color is not None:
            self.color = color
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        c = self.color if self.on else QtGui.QColor("#333b44")
        p.setBrush(c)
        p.setPen(QtCore.Qt.NoPen)
        p.drawEllipse(2, 4, 14, 14)
        p.setPen(FG if self.on else DIM)
        p.drawText(22, 16, self.label)


class Meter(QtWidgets.QWidget):
    """Horizontal bar meter with value text, e.g. dBFS levels."""

    def __init__(self, title, lo, hi, unit="", warn=None, bad=None):
        super().__init__()
        self.title, self.lo, self.hi, self.unit = title, lo, hi, unit
        self.warn, self.bad = warn, bad
        self.value, self.text = lo, "-"
        self.setMinimumHeight(38)

    def set(self, value, text=None):
        self.value = value if value is not None and not math.isnan(value) else self.lo
        self.text = text if text is not None else f"{self.value:.1f} {self.unit}"
        self.update()

    def paintEvent(self, _):
        p = _painter(self)
        w, h = self.width(), self.height()
        p.setPen(DIM)
        p.drawText(6, 13, self.title)
        p.setPen(FG)
        p.drawText(QtCore.QRect(0, 0, w - 6, 15), QtCore.Qt.AlignRight, self.text)
        frac = min(max((self.value - self.lo) / (self.hi - self.lo), 0), 1)
        col = GOOD
        if self.bad is not None and self.value >= self.bad:
            col = BAD
        elif self.warn is not None and self.value >= self.warn:
            col = WARN
        p.fillRect(6, 19, w - 12, h - 24, GRID)
        p.fillRect(6, 19, int((w - 12) * frac), h - 24, col)


class HistoryChart(QtWidgets.QWidget):
    """Scrolling line chart of one or more telemetry histories."""

    def __init__(self, title, unit="", ymin=None, ymax=None, colors=(ACCENT, TXC, GOOD)):
        super().__init__()
        self.title, self.unit, self.ymin, self.ymax, self.colors = title, unit, ymin, ymax, colors
        self.series = {}
        self.hline = None
        self.setMinimumSize(260, 150)

    def set_series(self, name, values):
        self.series[name] = [v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))]

    def paintEvent(self, _):
        p = _painter(self)
        w, h = self.width(), self.height()
        l, r, t, b = 46, 8, 20, 18
        p.setPen(FG)
        p.drawText(6, 14, self.title)
        allv = [v for s in self.series.values() for v in s]
        if self.hline is not None:
            allv.append(self.hline[0])
        if not allv:
            p.setPen(DIM)
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "waiting for data")
            return
        lo = self.ymin if self.ymin is not None else min(allv)
        hi = self.ymax if self.ymax is not None else max(allv)
        if hi - lo < 1e-9:
            lo, hi = lo - 1, hi + 1
        pad = 0.08 * (hi - lo)
        lo, hi = (lo - pad if self.ymin is None else lo), (hi + pad if self.ymax is None else hi)

        def y(v):
            return t + (h - t - b) * (1 - (v - lo) / (hi - lo))

        p.setPen(GRID)
        for i in range(5):
            yy = t + (h - t - b) * i / 4
            p.drawLine(l, int(yy), w - r, int(yy))
            p.setPen(DIM)
            p.drawText(2, int(yy) + 4, f"{hi - (hi - lo) * i / 4:.3g}")
            p.setPen(GRID)
        if self.hline is not None:
            p.setPen(QtGui.QPen(WARN, 1, QtCore.Qt.DashLine))
            p.drawLine(l, int(y(self.hline[0])), w - r, int(y(self.hline[0])))
            p.drawText(l + 4, int(y(self.hline[0])) - 3, self.hline[1])
        for i, (name, vals) in enumerate(self.series.items()):
            if len(vals) < 2:
                continue
            col = self.colors[i % len(self.colors)]
            p.setPen(QtGui.QPen(col, 1.6))
            n = len(vals)
            pts = [QtCore.QPointF(l + (w - l - r) * k / (n - 1), y(min(max(v, lo), hi))) for k, v in enumerate(vals)]
            p.drawPolyline(QtGui.QPolygonF(pts))
            p.drawText(w - r - 150, t + 14 * (i + 1), f"{name}: {vals[-1]:.4g} {self.unit}")


class BitGrid(QtWidgets.QWidget):
    """Draws a bit array as coloured cells; optional error mask in red."""

    def __init__(self, title, cols=64):
        super().__init__()
        self.title, self.cols = title, cols
        self.bits = None
        self.err = None
        self.sections = []          # (start, length, label, colour)
        self.setMinimumHeight(120)

    def set_bits(self, bits, err=None, sections=()):
        self.bits = None if bits is None else np.asarray(bits, dtype=np.uint8)
        self.err = None if err is None else np.asarray(err, dtype=bool)
        self.sections = list(sections)
        self.update()

    def paintEvent(self, _):
        p = _painter(self)
        p.setPen(FG)
        p.drawText(6, 14, self.title)
        if self.bits is None:
            p.setPen(DIM)
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "no frame yet: press PTT")
            return
        n = len(self.bits)
        cols = self.cols
        rows = int(math.ceil(n / cols))
        cw = max(2.0, (self.width() - 12) / cols)
        ch = max(2.0, min(cw, (self.height() - 40) / max(rows, 1)))
        sec_col = np.full(n, -1)
        for i, (s, ln, _, _) in enumerate(self.sections):
            sec_col[s:s + ln] = i
        for i in range(n):
            r_, c_ = divmod(i, cols)
            x, y = 6 + c_ * cw, 22 + r_ * ch
            base = self.sections[sec_col[i]][3] if sec_col[i] >= 0 else ACCENT
            col = base if self.bits[i] else base.darker(320)
            if self.err is not None and i < len(self.err) and self.err[i]:
                col = BAD
            p.fillRect(QtCore.QRectF(x, y, cw - 0.6, ch - 0.6), col)
        y0 = int(22 + rows * ch + 14)
        x0 = 6
        for s, ln, label, colr in self.sections:
            p.fillRect(x0, y0 - 9, 10, 10, colr)
            p.setPen(FG)
            txt = f"{label} ({ln})"
            p.drawText(x0 + 14, y0, txt)
            x0 += 24 + p.fontMetrics().width(txt)
        if self.err is not None:
            p.fillRect(x0, y0 - 9, 10, 10, BAD)
            p.drawText(x0 + 14, y0, f"bit errors corrected by FEC: {int(np.count_nonzero(self.err))}")
        self.setMinimumHeight(int(y0 + 8))


class EyeDiagram(QtWidgets.QWidget):
    """Overlays 2-symbol traces of the matched-filter I output."""

    def __init__(self, sps):
        super().__init__()
        self.sps = sps
        self.x = None
        self.setMinimumSize(260, 200)

    def set_samples(self, x):
        self.x = None if x is None else np.asarray(x)
        self.update()

    def paintEvent(self, _):
        p = _painter(self)
        p.setPen(FG)
        p.drawText(6, 14, "Eye diagram (I after matched filter)")
        if self.x is None or len(self.x) < 4 * self.sps:
            p.setPen(DIM)
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "waiting for signal")
            return
        z = self.x
        sps = self.sps
        # 1) sampling instant: the phase that carries the most energy (phase-independent)
        best = max(range(sps), key=lambda o: float(np.mean(np.abs(z[o::sps]) ** 2)))
        # 2) carrier phase from symbol-instant samples only (QPSK 4th power), so I shows a clean eye
        zs = z[best::sps]
        z = z * np.exp(-1j * (np.angle(-np.sum(zs ** 4)) / 4))
        x = z.real[best:]
        x = x / (np.percentile(np.abs(x[::sps]), 90) + 1e-9)
        w, h = self.width(), self.height()
        span = 2 * self.sps
        p.setPen(QtGui.QPen(QtGui.QColor(79, 195, 247, 60), 1))
        for k in range(0, len(x) - span, self.sps):
            seg = x[k:k + span + 1]
            pts = [QtCore.QPointF(8 + (w - 16) * i / span, h / 2 - (h / 2 - 22) * 0.6 * v) for i, v in enumerate(seg)]
            p.drawPolyline(QtGui.QPolygonF(pts))
        p.setPen(QtGui.QPen(DIM, 1, QtCore.Qt.DashLine))
        p.drawLine(int(w / 2), 20, int(w / 2), h - 4)


class ConstellationView(QtWidgets.QWidget):
    """Received data symbols of the last frame after sync-word phase correction."""

    def __init__(self, title):
        super().__init__()
        self.title = title
        self.syms = None
        self.setMinimumSize(220, 220)

    def set_syms(self, s):
        self.syms = None if s is None else np.asarray(s)
        self.update()

    def paintEvent(self, _):
        p = _painter(self)
        w, h = self.width(), self.height()
        sz = min(w, h - 20)
        cx, cy, sc = w / 2, 20 + sz / 2, sz / 2 / 1.8
        p.setPen(GRID)
        p.drawLine(int(cx - sz / 2), int(cy), int(cx + sz / 2), int(cy))
        p.drawLine(int(cx), int(cy - sz / 2), int(cx), int(cy + sz / 2))
        p.setPen(FG)
        p.drawText(6, 14, self.title)
        labels = {(1, 1): "00", (-1, 1): "10", (-1, -1): "11", (1, -1): "01"}
        for (i, q), lab in labels.items():
            px, py = cx + sc * i * 0.707, cy - sc * q * 0.707
            p.setPen(QtGui.QPen(WARN, 2))
            p.drawEllipse(QtCore.QPointF(px, py), 6, 6)
            p.drawText(int(px + 9), int(py - 7), lab)
        if self.syms is None:
            return
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(102, 187, 106, 150))
        for s in self.syms[:600]:
            p.drawEllipse(QtCore.QPointF(cx + sc * s.real, cy - sc * s.imag), 2.2, 2.2)


class ChainDiagram(QtWidgets.QWidget):
    """Clickable boxes for each processing stage, with live values."""

    clicked = QtCore.pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.rows = []      # list of (row_title, colour, [(key, title, value_text, ok)])
        self.rects = {}
        self.selected = None
        self.setMinimumHeight(330)
        self.setMouseTracking(True)

    def set_rows(self, rows):
        self.rows = rows
        self.update()

    def mousePressEvent(self, ev):
        for k, r in self.rects.items():
            if r.contains(ev.pos()):
                self.selected = k
                self.clicked.emit(k)
                self.update()
                return

    def paintEvent(self, _):
        p = _painter(self)
        self.rects = {}
        w = self.width()
        y = 10
        for title, colr, items in self.rows:
            p.setPen(colr)
            f = p.font()
            f.setBold(True)
            p.setFont(f)
            p.drawText(8, y + 12, title)
            f.setBold(False)
            p.setFont(f)
            y += 20
            n = len(items)
            gap = 10
            bw = (w - 16 - gap * (n - 1)) / max(n, 1)
            bh = 112
            for i, (key, name, val, ok) in enumerate(items):
                x = 8 + i * (bw + gap)
                rect = QtCore.QRect(int(x), int(y), int(bw), bh)
                self.rects[key] = rect
                border = ACCENT if key == self.selected else (GOOD if ok else (BAD if ok is False else GRID))
                p.setPen(QtGui.QPen(border, 2))
                p.setBrush(QtGui.QColor("#18212b"))
                p.drawRoundedRect(rect, 6, 6)
                flags = QtCore.Qt.AlignTop | QtCore.Qt.AlignHCenter | QtCore.Qt.TextWordWrap
                p.setPen(colr)
                tr = p.boundingRect(rect.adjusted(4, 4, -4, 0), flags, name)
                p.drawText(rect.adjusted(4, 4, -4, 0), flags, name)
                p.setPen(FG)
                p.drawText(rect.adjusted(4, tr.height() + 8, -4, -4), flags, val)
                if i < n - 1:
                    p.setPen(QtGui.QPen(DIM, 2))
                    ax = int(x + bw)
                    p.drawLine(ax + 1, int(y + bh / 2), ax + gap - 1, int(y + bh / 2))
            y += bh + 18
        self.setMinimumHeight(y)
