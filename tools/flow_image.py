#!/usr/bin/env python3
"""Draws docs/img/flow.png, the picture of the whole signal path in the README.

    python3 tools/flow_image.py [output.png]

The small plots are real signals: a spoken test file goes through the codec, the modem, noise and
the GNU Radio receiver of this project (std profile). Only the trellis (16), the timelines (8, 18)
and the four pictures of the air (10) are sketches. Run it again after changing the waveform.
"""

import os
import sys
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402
from gnuradio import blocks, gr  # noqa: E402
from PyQt5.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PyQt5.QtGui import (QColor, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QPen,  # noqa: E402
                         QPolygonF, QTextDocument)

from walkie import fec, modem  # noqa: E402
from walkie.codecs import make_codec  # noqa: E402
from walkie.profiles import PROFILES, RF_RATE, SYNC_SYMS  # noqa: E402
from walkie.receiver import CarrierFinder, RxChain  # noqa: E402

VOICE = "/usr/share/sounds/alsa/Front_Center.wav"      # part of alsa-utils
P = PROFILES["std"]
OFFSET_HZ, ESN0_DB = 600.0, 9.0

INK, MUTED, FAINT, LINE = "#1b2430", "#5a6675", "#c3cbd6", "#d8dee6"
PAGE, CARD, WELL = "#eef1f5", "#ffffff", "#f6f8fa"
TX, RX, AIR, BAD = "#2359c4", "#0d7a58", "#a8500a", "#c62828"


# ------------------------------------------------------------------ the signals
def speech():
    w = wave.open(VOICE)
    x = np.frombuffer(w.readframes(w.getnframes()), np.int16) / 32768
    h = np.sinc(np.arange(-60, 61) / 3) * np.hamming(121) / 3
    x = np.convolve(x, h, "same")[::3]                  # 48 kHz -> 16 kHz
    return (0.7 * x / np.max(np.abs(x))).astype(np.float32)


class Signals:
    def __init__(self):
        rng = np.random.default_rng(5)
        self.voice = speech()
        F, codec, fc, shape = P.audio_frame, make_codec(P), modem.FrameCodec(P), modem.PulseShaper(P.tx_sps)
        frames = [self.voice[i:i + F] for i in range(0, len(self.voice) - F, F)]
        self.payloads = [codec.encode(f) for f in frames]
        pre = np.tile(np.array([1 + 1j, -1 - 1j], np.complex64) * np.float32(np.sqrt(0.5)), P.symbol_rate * 80 // 2000)
        self.layers, parts = [], [shape(pre)]
        for n, pl in enumerate(self.payloads):
            syms, lay = fc.encode(n, pl)
            self.layers.append(lay)
            parts.append(shape(syms))
        parts.append(shape(np.zeros(3 * P.frame_syms, np.complex64)))
        self.preamble = parts[0]
        self.tx = np.concatenate(parts)
        t = np.arange(len(self.tx))
        sigma = np.sqrt(RF_RATE / (P.symbol_rate * 10 ** (ESN0_DB / 10)) / 2)
        noise = sigma * (rng.normal(size=len(t)) + 1j * rng.normal(size=len(t)))
        self.rx = (self.tx * np.exp(2j * np.pi * OFFSET_HZ / RF_RATE * t + 0.6j) + noise).astype(np.complex64)
        self.clean_noisy = self.tx + noise * 0.55

        tb, chain, snk = gr.top_block(), RxChain(P), blocks.vector_sink_c()
        src = blocks.vector_source_c(self.rx.tolist())
        chain.fll.set_loop_bandwidth(0.005)
        chain.connect(tb, src, snk)
        tb.run()
        self.syms = np.array(snk.data(), np.complex64)
        self.good = [r for r in modem.Deframer(P).push(self.syms) if r["ok"]]
        assert len(self.good) > 0.9 * len(frames), "the receiver lost too many frames"
        dec, by_seq, out = make_codec(P), {r["seq"]: r["payload"] for r in self.good}, []
        for n in range(len(frames)):
            out.append(dec.decode(by_seq[n]) if n in by_seq else dec.conceal())
        self.heard = np.concatenate(out)
        # a frame that arrived clearly rotated, for the before / after picture
        self.shown = min(self.good, key=lambda r: abs((r["phase_deg"] % 90) - 45))
        self.finder = CarrierFinder(P, 5000, None)
        self.pre_rx = self.rx[4000:4000 + CarrierFinder.BLOCK]
        self.measured = self.finder.measure(self.pre_rx)

    def raw_frame(self, r):
        """The symbols of frame r as they left the timing loop."""
        c = np.abs(np.correlate(self.syms, modem.SYNC, "valid"))
        order = np.argsort(c)[::-1]
        starts = []
        for k in order:
            if all(abs(k - s) > P.frame_syms // 2 for s in starts):
                starts.append(int(k))
            if len(starts) == len(self.payloads):
                break
        want = np.exp(1j * np.radians(r["phase_deg"]))
        k = min(starts, key=lambda s: abs(np.vdot(modem.SYNC, self.syms[s:s + SYNC_SYMS]) /
                                          abs(np.vdot(modem.SYNC, self.syms[s:s + SYNC_SYMS])) - want))
        return self.syms[k + SYNC_SYMS:k + SYNC_SYMS + P.data_syms]


def spectrum(x, n=1024):
    seg = x[: len(x) // n * n].reshape(-1, n) * np.hanning(n)
    s = np.mean(np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2, axis=0)
    return np.linspace(-RF_RATE / 2, RF_RATE / 2, n, endpoint=False) / 1e3, 10 * np.log10(s / s.max() + 1e-9)


# ------------------------------------------------------------------ drawing helpers
class Pen:
    """A QPainter with the few shapes the plots need."""

    def __init__(self, qp):
        self.q = qp

    def font(self, px, bold=False, mono=False):
        f = QFont("DejaVu Sans Mono" if mono else "Lato")
        f.setPixelSize(int(px))
        f.setBold(bold)
        self.q.setFont(f)

    def text(self, rect, s, px=19, color=MUTED, bold=False, align=Qt.AlignCenter, mono=False):
        self.font(px, bold, mono)
        self.q.setPen(QColor(color))
        self.q.drawText(QRectF(*rect), int(align) | Qt.TextDontClip, s)

    def line(self, x0, y0, x1, y1, color=FAINT, w=2.0, dash=False):
        pen = QPen(QColor(color), w)
        pen.setCapStyle(Qt.RoundCap)
        if dash:
            pen.setDashPattern([3, 4])
        self.q.setPen(pen)
        self.q.drawLine(QPointF(x0, y0), QPointF(x1, y1))

    def curve(self, xs, ys, color, w=2.0):
        path = QPainterPath(QPointF(xs[0], ys[0]))
        for x, y in zip(xs[1:], ys[1:]):
            path.lineTo(x, y)
        pen = QPen(QColor(color), w)
        pen.setJoinStyle(Qt.RoundJoin)
        self.q.setPen(pen)
        self.q.setBrush(Qt.NoBrush)
        self.q.drawPath(path)

    def dot(self, x, y, r, color, alpha=255):
        c = QColor(color)
        c.setAlpha(alpha)
        self.q.setPen(Qt.NoPen)
        self.q.setBrush(c)
        self.q.drawEllipse(QPointF(x, y), r, r)

    def box(self, x, y, w, h, fill, r=4, border=None):
        self.q.setPen(QPen(QColor(border), 1.6) if border else Qt.NoPen)
        self.q.setBrush(QColor(fill))
        self.q.drawRoundedRect(QRectF(x, y, w, h), r, r)

    def arrow(self, x0, y0, x1, y1, color, w=4.0, head=11):
        d = np.array([x1 - x0, y1 - y0], float)
        d /= np.hypot(*d)
        n = np.array([-d[1], d[0]])
        tip, base = np.array([x1, y1]), np.array([x1, y1]) - d * head * 1.3
        self.line(x0, y0, *base, color=color, w=w)
        self.q.setPen(Qt.NoPen)
        self.q.setBrush(QColor(color))
        self.q.drawPolygon(QPolygonF([QPointF(*tip), QPointF(*(base + n * head)), QPointF(*(base - n * head))]))


def tint(color, share):
    """color mixed with white."""
    c = QColor(color)
    return QColor(*(int(255 - share * (255 - v)) for v in (c.red(), c.green(), c.blue()))).name()


# ------------------------------------------------------------------ the small plots: f(pen, signals, x, y, w, h)
def p_wave(sig, color):
    def draw(g, s, x, y, w, h):
        v = getattr(s, sig)[1000:22000]
        n = int(w)
        c = v[: len(v) // n * n].reshape(n, -1)
        for i in range(n):
            g.line(x + i, y + h / 2 - c[i].max() * h * 0.62, x + i, y + h / 2 - c[i].min() * h * 0.62, color, 1.2)
    return draw


def p_codec(g, s, x, y, w, h):
    g.text((x, y + 4, w, 24), "1,280 bytes of samples", align=Qt.AlignLeft)
    g.box(x, y + 32, w, 26, FAINT)
    g.text((x, y + 78, w, 24), "50 bytes of Opus", align=Qt.AlignLeft, color=TX, bold=True)
    g.box(x, y + 106, w * 50 / 1280, 26, TX, 3)


def p_packet(g, s, x, y, w, h):
    top, ht = y + h / 2 - 42, 50
    for x0, x1, c, a, b in ((0, .24, tint(TX, .45), "No.", "2 bytes"), (.25, .75, TX, "voice", "50 bytes"), (.76, 1, tint(TX, .45), "CRC", "2 bytes")):
        g.box(x + x0 * w, top, (x1 - x0) * w, ht, c)
        g.text((x + x0 * w, top, (x1 - x0) * w, ht), a, 20, "#ffffff" if c == TX else INK, True)
        g.text((x + x0 * w, top + ht + 6, (x1 - x0) * w, 24), b, 18)


def p_code(g, s, x, y, w, h):
    n = 6
    lay = s.layers[12]
    k0 = max(range(16, 400), key=lambda k: (len({tuple(lay["coded_bits"][2 * i:2 * i + 2]) for i in range(k, k + n)}),
                                            -abs(int(lay["info_bits"][k:k + n].sum()) - n // 2)))      # a varied stretch
    cell = w / n
    for i in range(n):
        g.box(x + i * cell + 3, y + 10, cell - 6, 36, tint(TX, .3))
        g.text((x + i * cell, y + 10, cell, 36), str(lay["info_bits"][k0 + i]), 22, INK, True, mono=True)
        g.arrow(x + (i + .5) * cell, y + 52, x + (i + .5) * cell, y + 84, TX, 2, 5)
        g.box(x + i * cell + 1, y + 92, cell - 2, 36, TX)
        a, b = lay["coded_bits"][2 * (k0 + i):2 * (k0 + i) + 2]
        g.text((x + i * cell, y + 92, cell, 36), f"{a}{b}", 21, "#ffffff", True, mono=True)


def p_shuffle(g, s, x, y, w, h):
    n = P.coded_bits
    perm = fec.interleaver_perm(n)
    m = int(w)
    for row, order in ((0, np.arange(n)), (1, perm)):
        top = y + 28 + row * 72
        g.text((x, top - 27, w, 24), ("coded order", "order on air")[row], 18, align=Qt.AlignLeft)
        for i in range(m):
            g.line(x + i, top + 2, x + i, top + 32, tint(TX, .12 + .88 * order[i * n // m] / n), 1.4)


def p_qpsk(g, s, x, y, w, h):
    cx, cy, r = x + w / 2, y + h / 2, h * 0.36
    g.line(cx - r * 1.7, cy, cx + r * 1.7, cy)
    g.line(cx, y + 2, cx, y + h - 2)
    for bits in ((0, 0), (0, 1), (1, 0), (1, 1)):
        z = complex(modem.bits_to_qpsk(np.array(bits))[0])
        px, py = cx + z.real * r * 1.15, cy - z.imag * r * 1.15
        g.dot(px, py, 9, TX)
        g.text((px + (14 if z.real > 0 else -54), py - 14, 40, 28), f"{bits[0]}{bits[1]}", 22, INK, True, mono=True)


def p_pulse(g, s, x, y, w, h):
    n, k0 = 11, 60
    start = len(s.preamble) + (k0 + 5) * P.tx_sps                      # 5 symbols of filter delay
    v = s.tx[start:start + (n - 1) * P.tx_sps + 1].real
    sy = s.layers[0]["symbols"][k0:k0 + n].real
    xs, mid = x + np.linspace(0, w, len(v)), y + h / 2
    ideal = np.repeat(sy, 2)
    ex = np.clip(np.repeat(np.arange(n + 1) - .5, 2)[1:-1], 0, n - 1) / (n - 1)
    g.curve(x + ex * w, mid - ideal * h * .36, FAINT, 2)
    g.curve(xs, mid - v * h * .36, TX, 3)


def p_burst(g, s, x, y, w, h):
    top, ht = y + h / 2 - 30, 44
    g.line(x, top + ht, x + w, top + ht, FAINT)
    g.box(x + w * .06, top, w * .30, ht, tint(TX, .4))
    g.text((x + w * .06, top, w * .30, ht), "tones", 18, INK, True)
    for i in range(3):
        g.box(x + w * (.37 + i * .155), top, w * .147, ht, TX)
        g.text((x + w * (.37 + i * .155), top, w * .147, ht), str(i + 1), 19, "#ffffff", True)
    g.text((x + w * .06, top + ht + 6, w * .3, 24), "80 ms", 18)
    g.text((x + w * .37, top + ht + 6, w * .46, 24), "40 ms each", 18)
    g.text((x + w * .80, top - 2, w * .25, ht), "off", 18)


def _axes(g, x, y, w, h):
    g.line(x, y + h - 26, x + w, y + h - 26)


def p_txspec(g, s, x, y, w, h):
    f, db = spectrum(s.tx[len(s.preamble):-3 * P.frame_syms * P.tx_sps])
    use = np.abs(f) < 25
    _axes(g, x, y, w, h)
    yy = lambda v: y + 22 + np.clip(-v, 0, 50) / 50 * (h - 50)  # noqa: E731
    g.curve(x + (f[use] + 25) / 50 * w, yy(db[use]), TX, 2.6)
    b = P.occupied_bw / 2e3
    for sgn in (-1, 1):
        g.line(x + (sgn * b + 25) / 50 * w, y + 12, x + (sgn * b + 25) / 50 * w, y + h - 26, MUTED, 1.6, True)
    g.text((x, y + h - 24, w, 24), "15.6 kHz wide", 18)


def p_rxspec(g, s, x, y, w, h):
    f, db = spectrum(s.rx[len(s.preamble):-3 * P.frame_syms * P.tx_sps][:6 * 1024])
    use = np.abs(f) < 60
    _axes(g, x, y, w, h)
    g.curve(x + (f[use] + 60) / 120 * w, y + 8 + np.clip(-db[use], 0, 32) / 32 * (h - 36), RX, 2)
    g.text((x, y + h - 24, w, 24), "signal in the noise", 18)


def p_finder(g, s, x, y, w, h):
    n = CarrierFinder.BLOCK
    spec = np.abs(np.fft.fftshift(np.fft.fft(s.pre_rx * np.hanning(n)))) ** 2
    f = (np.arange(n) - n // 2) * RF_RATE / n / 1e3
    use = np.abs(f) < 11
    a = np.sqrt(spec[use] / spec[use].max())
    px = lambda k: x + (k + 11) / 22 * w  # noqa: E731
    _axes(g, x, y, w, h)
    g.line(px(0), y + 6, px(0), y + h - 26, MUTED, 1.6, True)
    m = s.measured / 1e3
    g.line(px(m), y + 6, px(m), y + h - 26, BAD, 3)
    g.curve(px(f[use]), y + h - 28 - a * (h - 48), RX, 2.4)
    g.text((x, y + h - 24, w, 24), f"middle is {s.measured:+.0f} Hz off", 18, BAD)


def p_eye(g, s, x, y, w, h):
    sps, taps = P.tx_sps, modem.rrc_taps(P.tx_sps)
    a = len(s.preamble)
    v = np.convolve(s.clean_noisy[a:a + 90 * sps].real, taps / np.sum(taps ** 2), "same")
    first = 20 * sps                                                   # symbol centres are multiples of sps here
    mid = y + (h - 24) / 2
    for k in range(48):
        seg = v[first + k * sps:first + (k + 2) * sps + 1]
        c = QColor(RX)
        c.setAlpha(90)
        g.curve(x + np.linspace(0, w, len(seg)), mid - np.clip(seg, -1.25, 1.25) * h * .33, c, 1.6)
    g.line(x + w / 2, y, x + w / 2, y + h - 26, BAD, 2.4, True)
    g.text((x, y + h - 24, w, 24), "sample here", 18, BAD)


def p_sync(g, s, x, y, w, h):
    before = s.raw_frame(s.shown)
    before = before / np.sqrt(np.mean(np.abs(before) ** 2))
    half = w / 2 - 14
    r = min(half, h - 26) / 2
    for i, (z, name) in enumerate(((before, "arrives"), (s.shown["data_syms"], "after"))):
        cx, cy = x + half / 2 + i * (half + 28), y + r
        g.line(cx - r, cy, cx + r, cy)
        g.line(cx, cy - r, cx, cy + r)
        for v in z[:230]:
            g.dot(cx + np.clip(v.real, -1.7, 1.7) * r * .58, cy - np.clip(v.imag, -1.7, 1.7) * r * .58, 2.6, (MUTED, RX)[i], 150)
        g.text((cx - half / 2, y + h - 24, half, 24), name, 18)
    g.arrow(x + half + 2, y + r, x + half + 28, y + r, RX, 3, 7)


def p_unshuffle(g, s, x, y, w, h):
    n = P.coded_bits
    perm = fec.interleaver_perm(n)
    burst = np.arange(400, 430)
    for row, pos in ((0, burst), (1, perm[burst])):
        top = y + 28 + row * 72
        g.text((x, top - 27, w, 24), ("30 errors in a row", "the same 30 errors")[row], 18, align=Qt.AlignLeft)
        g.box(x, top + 2, w, 30, tint(RX, .22), 3)
        for q in pos:
            g.line(x + q / n * w, top + 3, x + q / n * w, top + 31, BAD, 1.8)


def p_trellis(g, s, x, y, w, h):
    steps, bits = 7, [1, 0, 1, 1, 0, 1, 0]
    px = lambda t: x + 8 + t * (w - 16) / steps  # noqa: E731
    py = lambda st: y + 14 + st * (h - 28) / 3  # noqa: E731
    for t in range(steps):
        for st in range(4):
            for b in (0, 1):
                g.line(px(t), py(st), px(t + 1), py(((st << 1) | b) & 3), FAINT, 1.4)
    st = 0
    for t, b in enumerate(bits):
        nx = ((st << 1) | b) & 3
        g.line(px(t), py(st), px(t + 1), py(nx), RX, 5)
        st = nx
    for t in range(steps + 1):
        for q in range(4):
            g.dot(px(t), py(q), 4.5, MUTED)


def p_crc(g, s, x, y, w, h):
    body = s.layers[12]["packet"]
    got, calc = body[-2:].hex().upper(), f"{fec.crc16(body[:-2]):04X}"
    assert got == calc
    for i, (a, b) in enumerate((("received", got), ("computed", calc))):
        top = y + 12 + i * 46
        g.text((x, top, w * .5, 36), a, 19, align=Qt.AlignLeft | Qt.AlignVCenter)
        g.box(x + w * .5, top, w * .5, 36, tint(RX, .2))
        g.text((x + w * .5, top, w * .5, 36), got if i == 0 else calc, 22, INK, True, mono=True)
    g.text((x, y + 108, w, 28), "equal: keep the frame", 20, RX, True)


def p_jitter(g, s, x, y, w, h):
    cell, top, ht = w / 4, y + 14, 50
    for i, name in enumerate(("41", "42", "43", "44")):
        lost = name == "43"
        g.box(x + i * cell + 3, top, cell - 6, ht, CARD if lost else RX, border=BAD if lost else None)
        g.text((x + i * cell, top, cell, ht), "lost" if lost else name, 18 if lost else 20, BAD if lost else "#ffffff", True)
        g.arrow(x + (i + .5) * cell, top + ht + 6, x + (i + .5) * cell, top + ht + 32, BAD if lost else RX, 2, 5)
        g.text((x + i * cell, top + ht + 36, cell, 26), "guess" if lost else "play", 18, BAD if lost else MUTED, lost)


def a_noise(g, s, x, y, w, h):
    start = len(s.preamble) + 65 * P.tx_sps
    a, b = s.tx[start:start + 160].real, s.rx[start:start + 160] * np.exp(-2j * np.pi * OFFSET_HZ / RF_RATE * np.arange(start, start + 160) - .6j)
    xs = x + np.linspace(0, w, 160)
    g.curve(xs, y + h / 2 - np.clip(b.real, -2.2, 2.2) * h * .22, tint(AIR, .5), 1.6)
    g.curve(xs, y + h / 2 - a * h * .22, AIR, 3)


def a_freq(g, s, x, y, w, h):
    cx, cy, r = x + w / 2, y + h / 2, h * .42
    g.line(cx - r * 1.4, cy, cx + r * 1.4, cy)
    g.line(cx, cy - r, cx, cy + r)
    for k in range(4):
        a0 = np.pi / 4 + k * np.pi / 2
        t = np.linspace(a0, a0 + .85, 24)
        g.curve(cx + r * .9 * np.cos(t), cy - r * .9 * np.sin(t), tint(AIR, .6), 3)
        g.arrow(*(cx + r * .9 * np.cos(t[-6]), cy - r * .9 * np.sin(t[-6])), *(cx + r * .9 * np.cos(t[-1]), cy - r * .9 * np.sin(t[-1])), tint(AIR, .75), 3, 6)
        g.dot(cx + r * .9 * np.cos(a0), cy - r * .9 * np.sin(a0), 7, AIR)


def a_clock(g, s, x, y, w, h):
    t = np.linspace(0, 6, 300)
    f = lambda v: np.sin(np.pi * (v + .5))  # noqa: E731
    g.curve(x + t / 6.2 * w, y + h / 2 - f(t) * h * .36, tint(AIR, .55), 3)
    for k in range(7):
        v = k * .93
        g.line(x + v / 6.2 * w, y + 2, x + v / 6.2 * w, y + h - 2, FAINT, 1.4)
        g.dot(x + v / 6.2 * w, y + h / 2 - f(v) * h * .36, 6.5, AIR)


def a_fade(g, s, x, y, w, h):
    t = np.linspace(0, 1, 420)
    env = 1 - .93 * np.exp(-((t - .56) / .085) ** 2)
    v = env * np.sin(2 * np.pi * 27 * t)
    g.curve(x + t * w, y + h / 2 - v * h * .42, AIR, 1.8)


# ------------------------------------------------------------------ the words
# row: (number, title, what, why, plot), then what flows on to the next step
SEND = [
    (1, "Microphone", "16,000 samples a second. Filters cut rumble and hiss, and a soft limiter rounds off loud peaks.",
     "the codec should spend its bits on speech.", p_wave("voice", TX), "640 samples"),
    (2, "Voice codec (Opus)", "Describes how the voice sounds instead of sending every sample.",
     "25 times fewer bytes, so a narrower signal that reaches further.", p_codec, "50 bytes"),
    (3, "Packet", "Puts a running number in front and a checksum (CRC-16) behind.",
     "the receiver can tell which frames are missing or damaged.", p_packet, "54 bytes = 432 bits"),
    (4, "Error-correcting code", "Sends 2 bits for every bit. Each is a mix of the last 7 bits (convolutional code).",
     "neighbours vouch for each other, so wrong bits can be repaired.", p_code, "876 bits"),
    (5, "Shuffle and scramble", "Moves neighbouring bits far apart, then flips bits in a fixed, noise-like pattern.",
     "a burst of noise must not hit neighbours.", p_shuffle, "876 bits, new order"),
    (6, "QPSK and sync word", "Every 2 bits pick one of 4 carrier angles. A known 32-symbol pattern goes in front.",
     "4 angles stay readable in noise, and the pattern marks the start.", p_qpsk, "500 symbols"),
    (7, "Pulse shaping", "Turns each hard step into a smooth pulse (root raised cosine).",
     "hard steps would splatter into the neighbouring channels.", p_pulse, "200,000 I/Q samples a second"),
    (8, "Push-to-talk burst", "Each over opens with two steady tones, then the frames. Then the transmitter switches off.",
     "the tones give the receiver time to tune in.", p_burst, "one over"),
    (9, "Radio transmitter", "Shifts the signal up to the chosen frequency and amplifies it.",
     "a narrow signal lets in less noise, which means more range.", p_txspec, None),
]
RECEIVE = [
    (19, "Speaker", "The voice comes out about a quarter of a second later. On a real radio it is muted while you talk.",
     "one channel is shared, so only one side talks.", p_wave("heard", RX), "640 samples"),
    (18, "Jitter buffer and decoder", "Keeps 2 frames in hand, then Opus turns bytes back into sound. A lost frame gets a best guess.",
     "a speaker needs sound at a steady pace.", p_jitter, "50 bytes and their number"),
    (17, "Checksum test", "Computes the CRC again and compares. Damaged frames are dropped.",
     "a wrong frame sounds worse than a hidden gap.", p_crc, "54 bytes"),
    (16, "Viterbi decoder", "Finds the one path of bits that best fits all that was received. Unsure bits count less.",
     "repairs a frame with about 4 % of its bits wrong.", p_trellis, "876 soft bits, old order"),
    (15, "Unscramble, unshuffle", "Runs step 5 backwards.",
     "errors that arrived side by side are now far apart, and the decoder can fix them one by one.", p_unshuffle, "876 soft bits: value and confidence"),
    (14, "Frame sync and phase", "Finds the 32-symbol pattern, sees how far it is turned, and turns every symbol back.",
     "a turned signal looks fine but gives wrong bits.", p_sync, "500 symbols"),
    (13, "Matched filter and timing", "Applies the pulse filter again. A Gardner loop then finds the best instant in every symbol.",
     "there the signal stands out most from the noise.", p_eye, "8 samples per symbol"),
    (12, "Find the carrier", "The two tones show the tuning error. A filter cuts out the channel, a level control evens it, an FLL follows drift.",
     "crystals differ, by 1 to 20 kHz at 433 MHz.", p_finder, "200,000 I/Q samples a second"),
    (11, "Radio receiver", "Shifts the signal back down to samples. It tunes a little beside the channel.",
     "a receiver hears a false tone exactly where it is tuned.", p_rxspec, None),
]
IMPAIR = [
    ("Noise", "hides a weak signal", "Handled in 13 and 16", a_noise),
    ("Frequency error", "no two crystals agree", "Handled in 12 and 14", a_freq),
    ("Clock error", "sampling drifts off the peak", "Handled in 13", a_clock),
    ("Fading", "the signal drops out briefly", "Handled in 15, 16 and 18", a_fade),
]


# ------------------------------------------------------------------ the page
W, MARGIN, GUTTER, PLOT, PAD, GAP = 1640, 34, 76, 232, 22, 58
WELL_PAD = 12
COL = (W - 2 * MARGIN - GUTTER) // 2


def body(what, why, width):
    d = QTextDocument()
    f = QFont("Lato")
    f.setPixelSize(24)
    d.setDefaultFont(f)
    d.setDocumentMargin(0)
    d.setHtml(f'<div style="color:{INK}; line-height:112%">{what}</div>'
              f'<div style="color:{MUTED}; line-height:112%; margin-top:7px"><b>Why:</b> {why}</div>')
    d.setTextWidth(width)
    return d


def card(g, s, x, y, h, item, color):
    num, title, what, why, plot, _ = item
    g.box(x, y, COL, h, CARD, 12, LINE)
    g.dot(x + PAD + 19, y + PAD + 17, 20, color)
    g.text((x + PAD - 1, y + PAD - 3, 40, 40), str(num), 22, "#ffffff", True)
    g.text((x + PAD + 52, y + PAD - 3, 400, 40), title, 29, INK, True, Qt.AlignLeft | Qt.AlignVCenter)
    d = body(what, why, COL - PLOT - 3 * PAD - 2 * WELL_PAD)
    g.q.save()
    g.q.translate(x + PAD, y + PAD + 50)
    d.drawContents(g.q)
    g.q.restore()
    ph = 142
    px, py = x + COL - PAD - WELL_PAD - PLOT, y + (h - ph) / 2
    g.box(px - WELL_PAD, py - WELL_PAD, PLOT + 2 * WELL_PAD, ph + 2 * WELL_PAD, WELL, 8)
    g.q.save()
    plot(g, s, px, py, PLOT, ph)
    g.q.restore()


def main():
    app = QGuiApplication(sys.argv[:1])  # noqa: F841  (fonts need it)
    s = Signals()
    print(f"{len(s.good)} of {len(s.payloads)} frames decoded, carrier measured at {s.measured:+.0f} Hz (true {OFFSET_HZ:+.0f} Hz)")
    width = COL - PLOT - 3 * PAD - 2 * WELL_PAD
    heights = [int(max(196, *(body(i[2], i[3], width).size().height() + 2 * PAD + 52 for i in pair))) for pair in zip(SEND, RECEIVE)]
    head, air = 190, 330
    H = head + sum(heights) + GAP * len(heights) + air + MARGIN
    img = QImage(W, H, QImage.Format_RGB32)
    img.fill(QColor(PAGE))
    qp = QPainter(img)
    qp.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    g = Pen(qp)
    left, right = MARGIN, MARGIN + COL + GUTTER
    al = Qt.AlignLeft | Qt.AlignVCenter
    g.text((left, 22, W, 54), "How your voice crosses the radio", 44, INK, True, al)
    g.text((left, 78, W, 34), "Each step on the right undoes the step beside it, or makes use of it. "
           "The amounts are for one 40 ms frame of speech in the std profile.", 24, MUTED, align=al)
    g.text((left, 136, COL, 40), "Sending: read down", 30, TX, True, al)
    g.text((right, 136, COL, 40), "Receiving: read up", 30, RX, True, al)
    y = head
    for h, a, b in zip(heights, SEND, RECEIVE):
        g.arrow(left + COL + GUTTER / 2, y + h / 2, left + COL + 8, y + h / 2, FAINT, 3, 8)
        g.arrow(left + COL + GUTTER / 2, y + h / 2, right - 8, y + h / 2, FAINT, 3, 8)
        card(g, s, left, y, h, a, TX)
        card(g, s, right, y, h, b, RX)
        y += h
        g.arrow(left + 60, y + 7, left + 60, y + GAP - 6, TX, 5, 12)
        g.arrow(right + 60, y + GAP - 7, right + 60, y + 6, RX, 5, 12)
        if a[5]:
            g.text((left + 88, y, COL, GAP), a[5], 23, TX, True, al)
        y += GAP
    # labels on the receive side name what goes up from the card below
    y = head
    for h, a in zip(heights, RECEIVE):
        y += h
        if a[5]:
            g.text((right + 88, y, COL, GAP), a[5], 23, RX, True, al)
        y += GAP
    g.text((left + 88, y - GAP, COL, GAP), "radio waves", 23, TX, True, al)
    g.text((right + 88, y - GAP, COL, GAP), "radio waves, much weaker", 23, RX, True, al)
    g.box(MARGIN, y, W - 2 * MARGIN, air, CARD, 12, LINE)
    g.dot(MARGIN + PAD + 19, y + PAD + 17, 20, AIR)
    g.text((MARGIN + PAD - 1, y + PAD - 3, 40, 40), "10", 22, "#ffffff", True)
    g.text((MARGIN + PAD + 52, y + PAD - 3, 1400, 40), "The air, or the built-in simulator", 29, INK, True, al)
    g.text((MARGIN + PAD + 500, y + PAD - 2, 1000, 40), "Four things go wrong on the way. Each one has steps that deal with it.", 24, MUTED, align=al)
    cell = (W - 2 * MARGIN - 2 * PAD + 20) / 4
    for i, (name, text, fix, plot) in enumerate(IMPAIR):
        x = MARGIN + PAD + i * cell
        g.box(x, y + 78, cell - 20, 128, WELL, 8)
        plot(g, s, x + 22, y + 90, cell - 64, 104)
        g.text((x, y + 214, cell, 32), name, 25, INK, True, al)
        g.text((x, y + 245, cell, 30), text, 23, MUTED, align=al)
        g.text((x, y + 276, cell, 30), fix, 23, AIR, True, al)
    qp.end()
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "img", "flow.png")
    img.save(out)
    print(f"{os.path.normpath(out)}: {W} x {H}")


if __name__ == "__main__":
    main()
