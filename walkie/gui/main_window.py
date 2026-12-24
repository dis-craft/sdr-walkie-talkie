"""Main dashboard window: live view of every stage, with controls for testing."""

import math
import os
import sys

import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets

try:
    from PyQt5 import sip
except ImportError:  # older PyQt5
    import sip

from .. import linkbudget as lb, radios, txrxlog
from ..flowgraph import WalkieTalkie
from ..profiles import ALPHA, PROFILES, RF_RATE, RX_SPS, SYNC_SYMS
from ..stats import Stats
from . import widgets as W
from .texts import HELP_HTML, STAGES

# Typical datasheet figures. They are starting points only: calibrate with a power meter.
RADIO_PRESETS = {
    "B200 / B210 / B200mini": dict(pmax=10.0, gmax=89.75, nf=8.0, rx_fs0=-15.0),
    "N200 / N210 + WBX": dict(pmax=17.0, gmax=31.5, nf=5.0, rx_fs0=-10.0),
    "X300 / X310 + UBX": dict(pmax=18.0, gmax=31.5, nf=5.0, rx_fs0=-10.0),
    "B205mini / E3xx": dict(pmax=10.0, gmax=89.75, nf=8.0, rx_fs0=-15.0),
    "ADALM-Pluto": dict(pmax=7.0, gmax=89.75, nf=5.0, rx_fs0=-15.0),
    "Other": dict(pmax=5.0, gmax=60.0, nf=8.0, rx_fs0=-10.0),
}

RADIOS = [("sim", "Simulator (no radio)"), ("uhd", "USRP"), ("pluto", "ADALM-Pluto"), ("soapy", "Other (SoapySDR)")]

BANDS = [
    ("Custom", None),
    ("2 m amateur 144-146 MHz (licence): best range", 145.0e6),
    ("70 cm amateur 430-440 MHz (licence)", 433.5e6),
    ("433.92 MHz ISM / LPD433 (licence-free, ~10 mW ERP)", 433.92e6),
    ("865-867 MHz India licence-free (1 W / 4 W ERP)", 866.0e6),
    ("868 MHz EU SRD (licence-free, 25 mW ERP)", 868.3e6),
    ("902-928 MHz US ISM", 915.0e6),
]

STYLE = """
QWidget { background: #0d1117; color: #d8dee9; font-size: 10pt; }
QGroupBox { border: 1px solid #26303a; border-radius: 6px; margin-top: 14px; padding: 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; color: #4fc3f7; font-weight: bold; }
QPushButton { background: #1f2933; border: 1px solid #3a4652; border-radius: 4px; padding: 5px 10px; }
QPushButton:hover { background: #2b3845; }
QTabBar::tab { background: #161c23; padding: 7px 12px; border: 1px solid #26303a; }
QTabBar::tab:selected { background: #22303d; color: #4fc3f7; }
QDoubleSpinBox, QSpinBox, QComboBox, QLineEdit { background: #161c23; border: 1px solid #3a4652; padding: 2px; }
QTextBrowser { background: #11161c; border: 1px solid #26303a; }
QTableWidget { background: #11161c; gridline-color: #26303a; }
QHeaderView::section { background: #161c23; color: #4fc3f7; }
"""


def fmt_w(w):
    if w >= 1:
        return f"{w:.2f} W"
    if w >= 1e-3:
        return f"{w * 1e3:.1f} mW"
    return f"{w * 1e6:.1f} uW"


class Dashboard(QtWidgets.QMainWindow):
    def __init__(self, args, cfg):
        super().__init__()
        self.args, self.cfg = args, cfg
        self.stats = Stats()
        self.tb = WalkieTalkie(cfg, self.stats)
        self.p = PROFILES[cfg.profile]
        self.radio_name = self.stats.get("radio_name", "")
        self.can_tx = self.stats.get("can_tx", True)
        self.preset = RADIO_PRESETS[self.tb.radio.preset if self.tb.radio else "B200 / B210 / B200mini"]
        self.last_tx_seq = self.last_rx_seq = None
        self.setWindowTitle(f"SDR Digital Voice Walkie-Talkie: {self.p.name} [{self.radio_name or 'SIMULATOR'}]")
        self.resize(1600, 980)
        self.setStyleSheet(STYLE)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        v = QtWidgets.QVBoxLayout(central)
        v.addWidget(self._header())
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        split.addWidget(self._controls())
        split.addWidget(self._tabs())
        split.setStretchFactor(1, 1)
        split.setSizes([360, 1240])
        v.addWidget(split, 1)
        self.status = self.statusBar()
        self.status.showMessage("SIMULATION: nothing is transmitted on air" if cfg.sim
                                else f"{self.radio_name} LIVE RF: you are responsible for licence and power limits" if self.can_tx
                                else f"{self.radio_name}: this radio can only receive")

        QtWidgets.QApplication.instance().installEventFilter(self)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(200)
        self.tb.start()
        self._recalc_budget()
        if cfg.ptt:
            self.latch.setChecked(True)      # started with --ptt: show it, and let the user release it

    # ================================================================ header
    def _header(self):
        f = QtWidgets.QFrame()
        f.setStyleSheet("QFrame { background: #11161c; border-bottom: 1px solid #26303a; }")
        h = QtWidgets.QHBoxLayout(f)
        title = QtWidgets.QLabel(f"<b style='font-size:15pt'>SDR Walkie-Talkie</b><br>"
                                 f"<span style='color:#4fc3f7'>{self.p.name}</span> | "
                                 f"{self.p.summary}<br><span style='color:#ffca28'>"
                                 f"{'SIMULATED CHANNEL' if self.cfg.sim else self.radio_name + ' LIVE RF'}</span>")
        h.addWidget(title)
        self.ptt_btn = QtWidgets.QPushButton("PUSH TO TALK\n(hold SPACE)")
        self.ptt_btn.setMinimumSize(190, 64)
        self.ptt_btn.setStyleSheet("QPushButton { background:#263238; font-size:13pt; font-weight:bold; border-radius:10px; }")
        self.ptt_btn.pressed.connect(lambda: self.set_ptt(True))
        self.ptt_btn.released.connect(lambda: None if self.latch.isChecked() else self.set_ptt(False))
        self.latch = QtWidgets.QCheckBox("latch")
        if not self.can_tx:
            self.ptt_btn.setText("LISTEN ONLY")
            self.ptt_btn.setEnabled(False)
            self.latch.setEnabled(False)
        self.latch.toggled.connect(lambda on: self.set_ptt(on))
        pv = QtWidgets.QVBoxLayout()
        pv.addWidget(self.ptt_btn)
        pv.addWidget(self.latch)
        h.addLayout(pv)
        leds = QtWidgets.QVBoxLayout()
        self.led_tx = W.Led("TRANSMIT", W.TXC)
        self.led_lock = W.Led("RX LOCK", W.GOOD)
        self.led_sync = W.Led("SYNC SEEN", W.ACCENT)
        self.led_clip = W.Led("MIC CLIP", W.BAD)
        for l in (self.led_tx, self.led_lock, self.led_sync, self.led_clip):
            leds.addWidget(l)
        h.addLayout(leds)
        self.big = {}
        grid = QtWidgets.QGridLayout()
        for i, (k, name) in enumerate([("freq", "Frequency"), ("txp", "TX power (est.)"), ("rxl", "RX level"),
                                       ("snr", "SNR (Es/N0)"), ("ber", "Raw BER"), ("fer", "Frame loss"),
                                       ("off", "Carrier offset"), ("lat", "Latency")]):
            box = QtWidgets.QLabel()
            box.setAlignment(QtCore.Qt.AlignCenter)
            box.setMinimumWidth(130)
            box.setStyleSheet("QLabel { background:#161c23; border:1px solid #26303a; border-radius:6px; padding:4px; }")
            self.big[k] = (box, name)
            grid.addWidget(box, i // 4, i % 4)
        h.addLayout(grid, 1)
        return f

    def _big(self, key, value, sub="", color="#d8dee9"):
        box, name = self.big[key]
        box.setText(f"<span style='color:#5c6773'>{name}</span><br>"
                    f"<b style='font-size:14pt;color:{color}'>{value}</b><br>"
                    f"<span style='color:#5c6773;font-size:8pt'>{sub}</span>")

    # ================================================================ controls
    def _spin(self, lo, hi, val, step=1.0, dec=1, suffix="", cb=None):
        s = QtWidgets.QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(dec)
        s.setSingleStep(step)
        s.setValue(val)
        if suffix:
            s.setSuffix(" " + suffix)
        if cb:
            s.valueChanged.connect(cb)
        return s

    def _slider(self, form, label, lo, hi, val, step, dec, suffix, cb, tip=""):
        """Slider + spin box bound together."""
        row = QtWidgets.QWidget()
        hl = QtWidgets.QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        sl = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        n = int(round((hi - lo) / step))
        sl.setRange(0, n)
        sp = self._spin(lo, hi, val, step, dec, suffix)
        sl.setValue(int(round((val - lo) / step)))
        sl.valueChanged.connect(lambda i: sp.setValue(lo + i * step))
        sp.valueChanged.connect(lambda x: (sl.blockSignals(True), sl.setValue(int(round((x - lo) / step))),
                                           sl.blockSignals(False), cb(x)))
        hl.addWidget(sl, 1)
        hl.addWidget(sp)
        lab = QtWidgets.QLabel(label)
        if tip:
            lab.setToolTip(tip)
            row.setToolTip(tip)
        form.addRow(lab, row)
        return sp

    def _controls(self):
        tb, cfg = self.tb, self.cfg
        inner = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(inner)

        # ---- voice
        g = QtWidgets.QGroupBox("Voice input / output")
        f = QtWidgets.QFormLayout(g)
        src = QtWidgets.QComboBox()
        src.addItems(["Microphone", "Test tone", "Microphone + tone"])
        if cfg.audio_in == "none":
            src.setCurrentIndex(1)
            src.setEnabled(False)
        src.currentIndexChanged.connect(lambda i: tb.set_input(*[(1, 0), (0, 1), (1, 1)][i]))
        f.addRow("Source", src)
        self.tone_f = self._slider(f, "Tone freq", 100, 3500, 800, 10, 0, "Hz",
                                   lambda x: tb.set_tone(x, self.tone_a.value()))
        self.tone_a = self._slider(f, "Tone level", 0.0, 0.9, 0.3, 0.01, 2, "",
                                   lambda x: tb.set_tone(self.tone_f.value(), x))
        self._slider(f, "Mic gain", 0.1, 8.0, 1.0, 0.1, 1, "x", tb.set_mic_gain,
                     "Digital gain before the limiter. Aim for -20..-10 dBFS while speaking.")
        agc = QtWidgets.QCheckBox("Mic AGC (evens out loud / quiet voices)")
        agc.toggled.connect(tb.set_mic_agc)
        f.addRow(agc)
        self._slider(f, "Limiter drive", 0.5, 6.0, 2.0, 0.1, 1, "", tb.set_limiter,
                     "Higher = more compression (louder, denser speech), lower = cleaner.")
        self._slider(f, "RX volume", 0.0, 3.0, 1.0, 0.05, 2, "x", tb.set_rx_volume)
        if cfg.sidetone:
            self._slider(f, "Sidetone", 0.0, 1.0, 0.0, 0.05, 2, "", tb.set_sidetone)
        v.addWidget(g)

        # ---- RF
        g = QtWidgets.QGroupBox("Radio (RF)")
        f = QtWidgets.QFormLayout(g)
        band = QtWidgets.QComboBox()
        for name, _ in BANDS:
            band.addItem(name)
        f.addRow("Band", band)
        flo, fhi = self.stats.get("freq_range", (50e6, 6000e6))
        self.txf = self._spin(flo / 1e6, fhi / 1e6, cfg.tx_freq / 1e6, 0.0125, 4, "MHz")
        self.rxf = self._spin(flo / 1e6, fhi / 1e6, cfg.rx_freq / 1e6, 0.0125, 4, "MHz")
        self.link_f = QtWidgets.QCheckBox("RX = TX (simplex)")
        self.link_f.setChecked(abs(cfg.tx_freq - cfg.rx_freq) < 1)
        self.txf.valueChanged.connect(self._on_txf)
        self.rxf.valueChanged.connect(lambda x: tb.set_rx_freq(x * 1e6))
        band.currentIndexChanged.connect(lambda i: BANDS[i][1] and self.txf.setValue(BANDS[i][1] / 1e6))
        f.addRow("TX freq", self.txf)
        f.addRow("RX freq", self.rxf)
        f.addRow(self.link_f)
        self.ant_lab = QtWidgets.QLabel()
        f.addRow("Antenna", self.ant_lab)
        tgr = self.stats.get("tx_gain_range", (0, 89.75))
        rgr = self.stats.get("rx_gain_range", (0, 76))
        self.txg = self._slider(f, "TX gain", tgr[0], tgr[1], min(max(cfg.tx_gain, tgr[0]), tgr[1]), 0.25, 2, "dB",
                                lambda x: (tb.set_tx_gain(x), self._recalc_budget()))
        self.rxg = self._slider(f, "RX gain", rgr[0], rgr[1], min(max(cfg.rx_gain, rgr[0]), rgr[1]), 0.5, 1, "dB", tb.set_rx_gain)
        ragc = QtWidgets.QCheckBox("Automatic RX gain (in the radio)")
        ragc.toggled.connect(tb.set_radio_rx_agc)
        ragc.setEnabled(not cfg.sim)
        f.addRow(ragc)
        self.txl = self._slider(f, "TX digital level", 0.05, 0.9, cfg.tx_level, 0.01, 2, "FS",
                                lambda x: (tb.set_tx_level(x), self._recalc_budget()),
                                "RMS amplitude sent to the DAC (1.0 = full scale). Peaks are ~5 dB higher: keep below 0.5.")
        v.addWidget(g)

        # ---- power calibration
        g = QtWidgets.QGroupBox("Power chain && calibration")
        f = QtWidgets.QFormLayout(g)
        pre = QtWidgets.QComboBox()
        pre.addItems(list(RADIO_PRESETS))
        pre.setCurrentText(next(k for k, v in RADIO_PRESETS.items() if v is self.preset))
        f.addRow("Radio", pre)
        self.pmax = self._spin(-30, 30, self.preset["pmax"], 0.5, 1, "dBm", lambda _: self._recalc_budget())
        self.pmax.setToolTip("Output at full-scale CW and maximum TX gain. Measure it with a power meter!")
        f.addRow("Max out @ full gain", self.pmax)
        self.pa = self._spin(0, 50, 0, 0.5, 1, "dB", lambda _: self._recalc_budget())
        f.addRow("External PA gain", self.pa)
        self.cable = self._spin(0, 20, 1.0, 0.1, 1, "dB", lambda _: self._recalc_budget())
        f.addRow("Cable loss", self.cable)
        self.antg = self._spin(-10, 20, 0.0, 0.5, 1, "dBi", lambda _: self._recalc_budget())
        f.addRow("Antenna gain", self.antg)
        self.rxfs = self._spin(-60, 20, self.preset["rx_fs0"], 0.5, 1, "dBm",
                               lambda _: None)
        self.rxfs.setToolTip("Input power that gives 0 dBFS at 0 dB RX gain (calibrate with a signal generator).")
        f.addRow("RX full-scale @0 dB", self.rxfs)
        pre.currentTextChanged.connect(self._on_preset)
        v.addWidget(g)

        # ---- modem
        g = QtWidgets.QGroupBox("Modem / profile")
        f = QtWidgets.QFormLayout(g)
        self.prof = QtWidgets.QComboBox()
        for k, p in PROFILES.items():
            self.prof.addItem(f"{p.name}  ({p.codec} {p.codec_rate / 1000:g} kb/s, {p.occupied_bw / 1e3:.1f} kHz)", k)
        self.prof.setCurrentIndex(list(PROFILES).index(cfg.profile))
        f.addRow("Profile", self.prof)
        self.radio = QtWidgets.QComboBox()
        for k, text in RADIOS:
            self.radio.addItem(text, k)
        self.radio.setCurrentIndex([k for k, _ in RADIOS].index(cfg.radio))
        f.addRow("Radio", self.radio)
        self.radio_args = QtWidgets.QLineEdit(cfg.radio_args)
        self.radio_args.setPlaceholderText("first one found")
        self.radio_args.setToolTip('Which device, when there are several or it is on the network:\n'
                                   'USRP "serial=..." or "addr=192.168.10.2", Pluto "ip:192.168.2.1", other "driver=lime"')
        f.addRow("Device", self.radio_args)
        self.radio.currentIndexChanged.connect(lambda _: self.radio_args.clear())
        btn = QtWidgets.QPushButton("Apply profile / radio && restart")
        btn.clicked.connect(self.restart)
        f.addRow(btn)
        self._slider(f, "Preamble", 20, 400, cfg.preamble_ms, 10, 0, "ms", tb.set_preamble_ms,
                     "Training signal at the start of each over, so the receiver can lock.")
        self._slider(f, "Sync threshold", 0.3, 0.95, cfg.sync_threshold, 0.01, 2, "", tb.set_sync_threshold,
                     "Sync-word match needed to start decoding. Lower = more sensitive, more false starts.")
        self._slider(f, "Jitter buffer", 1, 10, self.tb.jb.target, 1, 0, "frames",
                     lambda x: tb.set_jitter_target(int(x)), "More frames = smoother, but more delay.")
        v.addWidget(g)

        # ---- simulator
        g = QtWidgets.QGroupBox("Channel simulator")
        g.setEnabled(cfg.sim)
        f = QtWidgets.QFormLayout(g)
        self.sim_snr = self._slider(f, "Es/N0", -5, 30, cfg.esn0_db, 0.5, 1, "dB", tb.set_esn0_db,
                                    "Signal-to-noise per symbol. The modem threshold is about 5 dB.")
        self._slider(f, "Carrier offset", -3000, 3000, cfg.sim_freq_offset_hz, 10, 0, "Hz", tb.set_sim_freq_offset,
                     "Frequency error between the two radios' crystals.")
        self._slider(f, "Clock error", -100, 100, cfg.sim_ppm, 1, 0, "ppm", tb.set_sim_ppm,
                     "Sample-clock difference between the two radios.")
        self._slider(f, "Fading Doppler", 0, 100, cfg.sim_fading_hz, 1, 0, "Hz", tb.set_sim_fading,
                     "0 = static. Walking ~2 Hz, car at 50 km/h on 433 MHz ~20 Hz (Rayleigh, no line of sight).")
        v.addWidget(g)
        v.addStretch(1)
        sc = QtWidgets.QScrollArea()
        sc.setWidget(inner)
        sc.setWidgetResizable(True)
        sc.setMinimumWidth(340)
        self._on_txf(self.txf.value(), init=True)
        return sc

    def _on_txf(self, mhz, init=False):
        if not init:
            self.tb.set_tx_freq(mhz * 1e6)
            if self.link_f.isChecked():
                self.rxf.setValue(mhz)
        lam = lb.C / (mhz * 1e6)
        self.ant_lab.setText(f"1/4 wave {lam / 4 * 100:.1f} cm, 1/2 wave {lam / 2 * 100:.1f} cm")
        if not init:
            self._recalc_budget()

    def _on_preset(self, name):
        self.preset = RADIO_PRESETS[name]
        self.pmax.setValue(self.preset["pmax"])
        self.rxfs.setValue(self.preset["rx_fs0"])
        self.lb_in["nf"].setValue(self.preset["nf"])

    # ================================================================ tabs
    def _sink(self, name):
        s = self.tb.sinks.get(name)
        if s is None:
            return QtWidgets.QLabel(f"({name} unavailable)")
        return sip.wrapinstance(s.qwidget(), QtWidgets.QWidget)

    def _tabs(self):
        t = QtWidgets.QTabWidget()
        t.addTab(self._tab_chain(), "1 Signal chain")
        t.addTab(self._tab_voice(), "2 Voice")
        t.addTab(self._tab_bits(), "3 Bits && frames")
        t.addTab(self._tab_mod(), "4 Modulation")
        t.addTab(self._tab_spec(), "5 Spectrum && bandwidth")
        t.addTab(self._tab_rf(), "6 RF power && range")
        t.addTab(self._tab_sync(), "7 Receiver sync")
        hb = QtWidgets.QTextBrowser()
        hb.setHtml(HELP_HTML)
        t.addTab(hb, "8 Help")
        t.addTab(self._tab_log(), "9 TX/RX log")
        names = [t.tabText(i).split(" ", 1)[1].replace("&&", "&").lower() for i in range(t.count())]
        if self.args.tab and self.args.tab.lower() in names:
            t.setCurrentIndex(names.index(self.args.tab.lower()))
        return t

    def _tab_chain(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.chain = W.ChainDiagram()
        self.chain.clicked.connect(self._explain)
        sc = QtWidgets.QScrollArea()
        sc.setWidget(self.chain)
        sc.setWidgetResizable(True)
        v.addWidget(sc, 3)
        self.explain = QtWidgets.QTextBrowser()
        self.explain.setHtml("<p>Click any block to see what it does and what its numbers mean.</p>")
        v.addWidget(self.explain, 1)
        return w

    def _explain(self, key):
        title, txt = STAGES.get(key, (key, ""))
        self.explain.setHtml(f"<h3 style='color:#4fc3f7'>{title}</h3><p>{txt}</p>")

    def _tab_voice(self):
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        g.addWidget(self._sink("tx_audio"), 0, 0)
        g.addWidget(self._sink("rx_audio"), 0, 1)
        g.addWidget(self._sink("audio_fft"), 1, 0, 1, 2)
        side = QtWidgets.QVBoxLayout()
        self.m_mic = W.Meter("Mic level (after conditioning)", -60, 0, "dBFS", warn=-6, bad=-1)
        self.m_rxa = W.Meter("Received voice level", -60, 0, "dBFS", warn=-6, bad=-1)
        self.play_lab = QtWidgets.QLabel()
        self.play_lab.setWordWrap(True)
        for x in (self.m_mic, self.m_rxa, self.play_lab):
            side.addWidget(x)
        side.addStretch(1)
        box = QtWidgets.QWidget()
        box.setLayout(side)
        box.setMaximumWidth(320)
        g.addWidget(box, 0, 2, 2, 1)
        return w

    def _tab_bits(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        p = self.p
        self.frame_lab = QtWidgets.QLabel(
            f"<b>One radio frame every {p.frame_ms} ms</b> = {p.frame_syms} QPSK symbols = "
            f"<span style='color:#ffca28'>[SYNC {SYNC_SYMS} sym]</span> "
            f"<span style='color:#4fc3f7'>[DATA {p.data_syms} sym = {p.coded_bits} coded bits]</span> "
            f"<span style='color:#5c6773'>[PAD {p.pad_syms}]</span> at {p.symbol_rate / 1000:g} ksym/s. "
            f"Voice payload {p.payload_bytes} B, efficiency {100 * p.efficiency:.0f} %.")
        self.frame_lab.setWordWrap(True)
        v.addWidget(self.frame_lab)
        self.tx_hex = QtWidgets.QLabel()
        self.tx_hex.setFont(QtGui.QFont("Monospace", 9))
        self.tx_hex.setWordWrap(True)
        self.tx_hex.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        v.addWidget(self.tx_hex)
        self.g_info = W.BitGrid("TX packet bits (before FEC)", 64)
        self.g_air = W.BitGrid("TX on-air bits (after FEC + interleave + whitening)", 96)
        self.g_rx = W.BitGrid("RX on-air bits (hard decisions). Red = wrong bits the FEC fixed", 96)
        for x in (self.g_info, self.g_air, self.g_rx):
            v.addWidget(x)
        self.rx_hex = QtWidgets.QLabel()
        self.rx_hex.setFont(QtGui.QFont("Monospace", 9))
        self.rx_hex.setWordWrap(True)
        v.addWidget(self.rx_hex)
        self.counters = QtWidgets.QLabel()
        v.addWidget(self.counters)
        v.addStretch(1)
        sc = QtWidgets.QScrollArea()
        sc.setWidget(w)
        sc.setWidgetResizable(True)
        return sc

    def _tab_mod(self):
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        g.addWidget(self._sink("tx_iq"), 0, 0)
        g.addWidget(self._sink("tx_pass"), 0, 1)
        self.eye = W.EyeDiagram(RX_SPS)
        g.addWidget(self.eye, 1, 0)
        g.addWidget(self._sink("const"), 1, 1)
        self.cview = W.ConstellationView("Last frame: data symbols after sync-word phase correction")
        g.addWidget(self.cview, 0, 2, 2, 1)
        note = QtWidgets.QLabel(
            "<b>How to read this:</b> I/Q are the two halves of the complex baseband. Their combination sets the "
            "carrier's amplitude and phase. The carrier view shows the same signal moved to a visible "
            f"{self.tb.if_hz / 1000:g} kHz carrier (the real one is at the RF frequency). Each QPSK symbol is one "
            "of 4 phases carrying 2 bits. The eye opens widest at the sampling instant. Tight dots on the "
            "constellation mean a clean signal; fuzzy clouds mean noise.")
        note.setWordWrap(True)
        g.addWidget(note, 2, 0, 1, 3)
        return w

    def _tab_spec(self):
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        g.addWidget(self._sink("tx_fft"), 0, 0)
        g.addWidget(self._sink("rx_fft"), 0, 1)
        g.addWidget(self._sink("rx_wf"), 1, 0, 1, 2)
        self.bw_lab = QtWidgets.QLabel()
        self.bw_lab.setWordWrap(True)
        g.addWidget(self.bw_lab, 2, 0, 1, 2)
        return w

    def _tab_rf(self):
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        left = QtWidgets.QVBoxLayout()
        self.pwr_table = QtWidgets.QTableWidget(0, 3)
        self.pwr_table.setHorizontalHeaderLabels(["Stage", "dBm", "Watts"])
        self.pwr_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.pwr_table.verticalHeader().setVisible(False)
        left.addWidget(QtWidgets.QLabel("<b>Transmit power chain</b> (live while PTT is pressed)"))
        left.addWidget(self.pwr_table, 2)
        self.m_txw = W.Meter("Radiated (ERP)", -10, 50, "dBm", warn=30, bad=37)
        left.addWidget(self.m_txw)
        self.rx_table = QtWidgets.QLabel()
        self.rx_table.setWordWrap(True)
        left.addWidget(QtWidgets.QLabel("<b>Receive side</b>"))
        left.addWidget(self.rx_table)
        h.addLayout(left, 1)

        right = QtWidgets.QVBoxLayout()
        right.addWidget(QtWidgets.QLabel("<b>Range calculator</b> (free space / two-ray ground / knife-edge "
                                         "diffraction, limited by the radio horizon)"))
        form = QtWidgets.QFormLayout()
        self.lb_in = {}
        self.lb_auto = QtWidgets.QCheckBox("use live TX power estimate")
        self.lb_auto.setChecked(not self.cfg.sim)   # in simulation: plan with a 5 W (37 dBm) PA
        self.lb_auto.toggled.connect(self._recalc_budget)
        form.addRow(self.lb_auto)
        for key, label, lo, hi, val, step, suf in [
                ("tx_dbm", "TX power at PA output", -60, 60, 37, 0.5, "dBm"),
                ("rx_ant", "RX antenna gain", -10, 20, 0, 0.5, "dBi"),
                ("nf", "RX noise figure", 0.5, 15, self.preset["nf"], 0.5, "dB"),
                ("h1", "TX antenna height", 0.5, 500, 1.5, 0.5, "m"),
                ("h2", "RX antenna height", 0.5, 500, 1.5, 0.5, "m"),
                ("extra", "Body / foliage / building loss", 0, 60, 10, 1, "dB"),
                ("obst", "Hill / obstacle above line of sight", 0, 500, 0, 1, "m"),
                ("fade", "Fade margin", 0, 30, 10, 1, "dB"),
                ("dist", "Distance to evaluate", 0.01, 200, 5, 0.1, "km")]:
            s = self._spin(lo, hi, val, step, 2 if step < 1 else 1, suf, lambda _: self._recalc_budget())
            self.lb_in[key] = s
            form.addRow(label, s)
        right.addLayout(form)
        self.lb_out = QtWidgets.QLabel()
        self.lb_out.setWordWrap(True)
        right.addWidget(self.lb_out)
        self.lb_table = QtWidgets.QTableWidget(len(PROFILES), 4)
        self.lb_table.setHorizontalHeaderLabels(["Profile", "Sensitivity", "Max range", "Bandwidth"])
        self.lb_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.lb_table.verticalHeader().setVisible(False)
        right.addWidget(self.lb_table)
        sim_btn = QtWidgets.QPushButton("Simulate this distance: set the simulator SNR to the predicted value")
        sim_btn.setEnabled(self.cfg.sim)
        sim_btn.clicked.connect(self._sim_distance)
        right.addWidget(sim_btn)
        right.addStretch(1)
        h.addLayout(right, 1)
        return w

    def _tab_log(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        top = QtWidgets.QHBoxLayout()
        self.log_all = QtWidgets.QCheckBox("show every frame (otherwise overs, losses and lock changes only)")
        self.log_all.toggled.connect(lambda _: self._refresh_log(True))
        top.addWidget(self.log_all)
        top.addStretch(1)
        path = txrxlog.setup()
        lab = QtWidgets.QLabel("not saved to a file" if path == "none" else f"saved to {path}")
        lab.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        top.addWidget(lab)
        v.addLayout(top)
        self.log_view = QtWidgets.QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QtGui.QFont("Monospace", 9))
        v.addWidget(self.log_view)
        self.log_shown = -1
        return w

    def _refresh_log(self, force=False):
        if not force and (not self.log_view.isVisible() or self.log_shown == txrxlog.recent.count):
            return
        self.log_shown = txrxlog.recent.count
        self.log_view.setPlainText("\n".join(txrxlog.recent.lines(self.log_all.isChecked())))
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _tab_sync(self):
        w = QtWidgets.QWidget()
        g = QtWidgets.QGridLayout(w)
        self.h_freq = W.HistoryChart("Carrier frequency error", "Hz")
        self.h_time = W.HistoryChart("Symbol clock error (Gardner)", "ppm")
        self.h_snr = W.HistoryChart("Es/N0 per frame", "dB")
        self.h_snr.hline = (5.0, "decode threshold ~5 dB")
        self.h_rho = W.HistoryChart("Sync-word match rho", "", 0, 1)
        self.h_rho.hline = (self.cfg.sync_threshold, "threshold")
        self.h_err = W.HistoryChart("Error rates", "%", 0, None)
        self.h_lvl = W.HistoryChart("RF levels", "dBFS")
        for i, c in enumerate((self.h_freq, self.h_time, self.h_snr, self.h_rho, self.h_err, self.h_lvl)):
            g.addWidget(c, i // 3, i % 3)
        g.addWidget(self._sink("rx_iq"), 2, 0, 1, 2)
        self.sync_lab = QtWidgets.QLabel()
        self.sync_lab.setWordWrap(True)
        g.addWidget(self.sync_lab, 2, 2)
        return w

    # ================================================================ actions
    def set_ptt(self, on):
        if not self.can_tx:
            return
        self.tb.set_ptt(on)
        self.ptt_btn.setStyleSheet("QPushButton { background:%s; font-size:13pt; font-weight:bold; border-radius:10px; }"
                                   % ("#c62828" if on else "#263238"))
        self.ptt_btn.setText("TRANSMITTING" if on else "PUSH TO TALK\n(hold SPACE)")

    def eventFilter(self, obj, ev):
        if obj is self and ev.type() == QtCore.QEvent.WindowDeactivate and self.cfg.ptt and not self.latch.isChecked():
            self.set_ptt(False)         # the key release would go to another window and leave us transmitting
        if ev.type() in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease) and ev.key() == QtCore.Qt.Key_Space:
            focus = QtWidgets.QApplication.focusWidget()
            if isinstance(focus, (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox)):
                return False
            if not ev.isAutoRepeat() and not self.latch.isChecked():
                self.set_ptt(ev.type() == QtCore.QEvent.KeyPress)
            return True
        return super().eventFilter(obj, ev)

    def restart(self):
        a, kind, dev = self.args, self.radio.currentData(), self.radio_args.text().strip()
        if kind not in ("sim", self.cfg.radio) and not dev:      # look before closing what works
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                found = radios.BACKENDS[kind].find()
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            if not found:
                QtWidgets.QMessageBox.warning(self, "Radio not found", radios.missing(kind))
                return
            dev = found[0].args
        same = kind == self.cfg.radio                            # another radio has another gain scale
        argv = [os.path.abspath(sys.argv[0]), "--radio", kind, "--radio-args", dev, "--ppm", str(a.ppm),
                "--profile", self.prof.currentData(), "--freq", str(self.txf.value() * 1e6),
                "--rx-freq", str(self.rxf.value() * 1e6), "--tx-level", str(self.txl.value()),
                "--tx-antenna", a.tx_antenna, "--rx-antenna", a.rx_antenna,
                "--audio-in", a.audio_in, "--audio-out", a.audio_out, "--esn0", str(self.cfg.esn0_db),
                "--sim-offset", str(self.cfg.sim_freq_offset_hz), "--sim-ppm", str(self.cfg.sim_ppm),
                "--sim-fading", str(self.cfg.sim_fading_hz), "--preamble-ms", str(self.tb.vtx.preamble_ms)]
        argv += ["--log-file", a.log_file]
        if same:
            argv += ["--tx-gain", str(self.txg.value()), "--rx-gain", str(self.rxg.value())]
        if a.sidetone:
            argv.append("--sidetone")
        if a.duplex:
            argv.append("--duplex")
        if a.no_opus_fec:
            argv.append("--no-opus-fec")
        self.timer.stop()
        self.tb.stop()
        self.tb.wait()
        os.execv(sys.executable, [sys.executable] + argv)

    def _sim_distance(self):
        r = self._budget_result
        if r and "esn0_db" in r:
            self.sim_snr.setValue(max(-5.0, min(30.0, round(r["esn0_db"] * 2) / 2)))

    # ================================================================ estimates
    def _tx_chain(self, s):
        dbfs = s.get("tx_frame_dbfs")
        out = self.pmax.value() + (self.txg.value() - self.preset["gmax"]) + (dbfs if dbfs is not None else 0)
        pa = out + self.pa.value()
        ant = pa - self.cable.value()
        eirp = ant + self.antg.value()
        return dbfs, out, pa, ant, eirp, eirp - 2.15

    def _recalc_budget(self, *_):
        if not hasattr(self, "lb_in"):
            return
        s = self.stats.snapshot()
        if self.lb_auto.isChecked():
            if s.get("tx_frame_dbfs") is None:
                s["tx_frame_dbfs"] = 20 * math.log10(max(self.txl.value(), 1e-6))
            self.lb_in["tx_dbm"].blockSignals(True)
            self.lb_in["tx_dbm"].setValue(self._tx_chain(s)[2])
            self.lb_in["tx_dbm"].blockSignals(False)
        i = self.lb_in
        f = self.txf.value() * 1e6
        kw = dict(tx_dbm=i["tx_dbm"].value(), tx_ant_dbi=self.antg.value(), rx_ant_dbi=i["rx_ant"].value(),
                  cable_loss_db=self.cable.value(), nf_db=i["nf"].value(), h1=i["h1"].value(), h2=i["h2"].value(),
                  extra_loss_db=i["extra"].value(), fade_margin_db=i["fade"].value(), obstacle_m=i["obst"].value())
        r = lb.budget(self.p.key, f, distance_m=i["dist"].value() * 1e3, **kw)
        self._budget_result = r
        ok = r["margin_db"] >= i["fade"].value()
        self.lb_out.setText(
            f"EIRP <b>{r['eirp_dbm']:.1f} dBm ({fmt_w(r['eirp_w'])})</b>, ERP {r['erp_dbm']:.1f} dBm. "
            f"Sensitivity ({self.p.name}) <b>{r['sensitivity_dbm']:.1f} dBm</b>, noise floor "
            f"{r['noise_floor_dbm']:.1f} dBm in {self.p.symbol_rate / 1e3:g} kHz.<br>"
            f"Max range <b style='color:#66bb6a'>{r['max_range_m'] / 1e3:.2f} km</b>"
            f"{' (limited by radio horizon ' + format(r['horizon_m'] / 1e3, '.1f') + ' km)' if r['horizon_limited'] else ''}. "
            f"Radio horizon {r['horizon_m'] / 1e3:.1f} km.<br>"
            f"At {i['dist'].value():.2f} km: path loss {r['path_loss_db']:.1f} dB, RX {r['rx_dbm']:.1f} dBm, "
            f"Es/N0 {r['esn0_db']:.1f} dB, margin "
            f"<b style='color:{'#66bb6a' if ok else '#ef5350'}'>{r['margin_db']:.1f} dB</b> "
            f"({'link OK' if ok else 'below fade margin' if r['margin_db'] > 0 else 'no link'}).")
        for row, (k, p) in enumerate(PROFILES.items()):
            rr = lb.budget(k, f, **kw)
            vals = [p.name, f"{rr['sensitivity_dbm']:.1f} dBm",
                    f"{rr['max_range_m'] / 1e3:.2f} km" + (" (horizon)" if rr["horizon_limited"] else ""),
                    f"{p.occupied_bw / 1e3:.1f} kHz"]
            for c, val in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(val)
                if k == self.p.key:
                    it.setForeground(QtGui.QColor("#4fc3f7"))
                self.lb_table.setItem(row, c, it)

    # ================================================================ refresh
    def refresh(self):
        s = self.stats.snapshot()
        p, now = self.p, __import__("time").time()
        for k in ("rx_esn0_db", "rx_rho", "rx_resid_hz", "rx_rms_dbfs"):
            if k in s:
                self.stats.push_hist(k, s[k])
        self.stats.push_hist("rx_ber_pct", 100 * s.get("rx_ber", 0))
        self.stats.push_hist("rx_fer_pct", 100 * s.get("rx_fer", 0))
        locked = now - s.get("rx_last_ok", 0) < 0.5
        tx_on = bool(s.get("tx_on"))
        self.led_tx.set(tx_on)
        self.led_lock.set(locked)
        self.led_sync.set(s.get("rx_rho", 0) > self.cfg.sync_threshold and locked)
        self.led_clip.set(s.get("mic_peak", 0) > 0.98)

        dbfs, out, pa, ant, eirp, erp = self._tx_chain(s)
        self._big("freq", f"{self.txf.value():.4f} MHz",
                  "simplex" if self.link_f.isChecked() else f"RX {self.rxf.value():.4f} MHz")
        if tx_on and dbfs is not None:
            self._big("txp", fmt_w(lb.dbm_to_w(pa)), f"{pa:.1f} dBm at PA | ERP {erp:.1f} dBm", "#ff7043")
        else:
            self._big("txp", "standby", f"would be {pa:.1f} dBm ({fmt_w(lb.dbm_to_w(pa))})")
        rx_dbfs = s.get("rx_rms_dbfs", -120)
        rx_dbm = rx_dbfs - self.rxg.value() + self.rxfs.value()
        self._big("rxl", f"{rx_dbm:.1f} dBm", f"{rx_dbfs:.1f} dBFS (est.)")
        esn0 = s.get("rx_esn0_db")
        if locked and esn0 is not None:
            col = "#66bb6a" if esn0 > 8 else "#ffca28" if esn0 > 5 else "#ef5350"
            self._big("snr", f"{esn0:.1f} dB", f"margin {esn0 - 5.0:+.1f} dB vs threshold", col)
        else:
            self._big("snr", "-", "no signal")
        ber, fer = s.get("rx_ber", 0), s.get("rx_fer", 0)
        self._big("ber", f"{100 * ber:.2f} %", "before FEC (corrected)", "#66bb6a" if ber < 0.03 else "#ffca28")
        self._big("fer", f"{100 * fer:.1f} %", "after FEC", "#66bb6a" if fer < 0.03 else "#ef5350" if fer > 0.1 else "#ffca28")
        foff = s.get("fll_hz", 0) * -1 + s.get("rx_resid_hz", 0)
        self._big("off", f"{foff:+.0f} Hz", f"{foff / (self.rxf.value() * 1e6) * 1e6:+.2f} ppm | {s.get('fll_mode', '-')}")
        # TX framing + RX frame + jitter buffer (actual depth) + audio device buffers
        lat = p.frame_ms * 2 + max(s.get("jb_depth", 0), s.get("jb_target", 2)) * p.frame_ms + 64 + 20
        self._big("lat", f"~{lat:.0f} ms", f"jitter buffer {s.get('jb_depth', 0)}/{s.get('jb_target', 0)}")

        self._refresh_chain(s, locked, dbfs, pa, rx_dbfs)
        self.m_mic.set(s.get("mic_rms_dbfs", -120))
        self.m_rxa.set(s.get("rx_audio_rms_dbfs", -120))
        jbs = s.get("jb_stats", {})
        self.play_lab.setText(f"<b>Playout:</b> {s.get('play_state', '-')}<br>"
                              f"voice frames {jbs.get('played', 0)}, rebuilt by Opus FEC {jbs.get('fec', 0)}, "
                              f"concealed {jbs.get('plc', 0)}, dropped (latency control) {jbs.get('dropped', 0)}, "
                              f"late {jbs.get('late', 0)}")
        self._refresh_bits(s)
        self.eye.set_samples(s.get("eye"))
        rl = s.get("rx_layers")
        if rl is not None and "data_syms" in rl:
            self.cview.set_syms(rl["data_syms"])
        self._refresh_spec(s)
        self._refresh_rf(s, dbfs, out, pa, ant, eirp, erp, rx_dbfs, rx_dbm)
        self._refresh_sync(s)
        self._refresh_log()
        if s.get("warning"):
            self.status.showMessage("WARNING: " + s["warning"])
        if tx_on and self.lb_auto.isChecked():
            self._recalc_budget()

    def _refresh_chain(self, s, locked, dbfs, pa, rx_dbfs):
        p = self.p
        tl = s.get("tx_layers") or {}
        tx = [("mic", "Microphone", f"{s.get('mic_rms_dbfs', -120):.1f} dBFS\npeak {s.get('mic_peak', 0):.2f}",
               None if s.get("mic_peak", 0) < 0.98 else False),
              ("cond", "Conditioning", "DC block, HPF 150 Hz\nLPF, AGC, limiter", None),
              ("codec", f"{p.codec.title()} encoder", f"{p.codec_rate / 1000:g} kb/s\n{p.payload_bytes} B / {p.frame_ms} ms", None),
              ("packet", "Packet + CRC", f"seq {tl.get('seq', '-')}\n{p.info_bits} bits", None),
              ("fec", "FEC K=7 r1/2", f"{p.coded_bits} bits\n(2x redundancy)", None),
              ("inter", "Interleave + whiten", "burst errors\nspread out", None),
              ("qpsk", "QPSK + sync", f"{p.frame_syms} symbols\n{p.symbol_rate / 1e3:g} ksym/s", None),
              ("rrc", "RRC pulse shape", f"alpha {ALPHA}\nBW {p.occupied_bw / 1e3:.1f} kHz", None),
              ("rfout", "RF out", f"{self.txf.value():.3f} MHz\n{pa:.1f} dBm" if s.get("tx_on") else "standby\n(PA off)",
               True if s.get("tx_on") else None)]
        freq = -s.get("fll_hz", 0)
        tav = s.get("ssync_tavg", RX_SPS) or RX_SPS
        jbs = s.get("jb_stats", {})
        rx = [("rfin", "RF in", f"{rx_dbfs:.1f} dBFS\n{self.rxf.value():.3f} MHz", None),
              ("agc", "Channel filter + level", f"{RF_RATE / 1e3:g} -> {p.rx_rate / 1e3:g} kS/s\n{RX_SPS} samp/sym", None),
              ("fll", "Freq lock (FLL)", f"{freq:+.0f} Hz\n{s.get('fll_mode', '-')}", locked or None),
              ("timing", "Matched filter + timing", f"T {tav:.4f}\n{(tav / RX_SPS - 1) * 1e6:+.0f} ppm", locked or None),
              ("sync", "Frame sync", f"rho {s.get('rx_rho', 0):.2f}\nphase {s.get('rx_phase_deg', 0):+.0f} deg", locked or None),
              ("phase", "Phase tracking", f"resid {s.get('rx_resid_hz', 0):+.1f} Hz\nEs/N0 {s.get('rx_esn0_db', 0):.1f} dB", locked or None),
              ("viterbi", "Soft Viterbi", f"raw BER\n{100 * s.get('rx_ber', 0):.2f} %", locked or None),
              ("crc", "CRC-16", f"ok {s.get('rx_frames', 0)}\nfail {s.get('rx_crc_fail', 0)}",
               (s.get("rx_fer", 0) < 0.05) if locked else None),
              ("jb", "Jitter buffer", f"{s.get('jb_depth', 0)} frames\nfec {jbs.get('fec', 0)} plc {jbs.get('plc', 0)}", None),
              ("dec", f"{p.codec.title()} decoder", f"{s.get('play_state', '-')}", None),
              ("spk", "Speaker", f"{s.get('rx_audio_rms_dbfs', -120):.1f} dBFS", None)]
        self.chain.set_rows([("TRANSMIT  (voice -> radio)", W.TXC, tx), ("RECEIVE  (radio -> voice)", W.RXC, rx)])

    def _refresh_bits(self, s):
        p = self.p
        tl = s.get("tx_layers")
        if tl is not None and tl.get("seq") != self.last_tx_seq:
            self.last_tx_seq = tl["seq"]
            pk = tl["packet"]
            self.tx_hex.setText(f"<b>TX packet #{tl['seq']}</b>: <span style='color:#ffca28'>{pk[:2].hex(' ')}</span> "
                                f"<span style='color:#66bb6a'>{pk[2:-2].hex(' ')}</span> "
                                f"<span style='color:#ff7043'>{pk[-2:].hex(' ')}</span>  (seq | voice | CRC)")
            nb = 8 * p.payload_bytes
            self.g_info.set_bits(tl["info_bits"], sections=[(0, 16, "sequence", W.WARN), (16, nb, "voice codec", W.GOOD),
                                                            (16 + nb, 16, "CRC-16", W.TXC)])
            self.g_air.set_bits(tl["tx_bits"], sections=[(0, p.coded_bits, "coded + interleaved + whitened", W.ACCENT)])
        rl = s.get("rx_layers")
        if rl is not None and rl.get("seq") != self.last_rx_seq:
            self.last_rx_seq = rl.get("seq")
            self.g_rx.set_bits(rl["rx_bits"], rl.get("error_mask"),
                               sections=[(0, p.coded_bits, "received", W.RXC)])
            pl = rl.get("payload", b"")
            self.rx_hex.setText(f"<b>RX packet #{rl.get('seq')}</b> CRC <span style='color:#66bb6a'>OK</span>: "
                                f"{pl.hex(' ')}<br>Es/N0 {rl.get('esn0_db', 0):.1f} dB, sync rho "
                                f"{rl.get('rho', 0):.2f}, {rl.get('pre_fec_errors', 0)} raw bit errors corrected "
                                f"({100 * rl.get('pre_fec_errors', 0) / p.coded_bits:.1f} %)")
        self.counters.setText(f"TX frames {s.get('tx_frames', 0)} in {s.get('tx_bursts', 0)} overs | RX frames "
                              f"{s.get('rx_frames', 0)}, CRC failures {s.get('rx_crc_fail', 0)} | raw BER "
                              f"{100 * s.get('rx_ber', 0):.2f} % | frame loss {100 * s.get('rx_fer', 0):.1f} %")

    def _refresh_spec(self, s):
        p = self.p
        self.bw_lab.setText(
            f"<b>Bandwidth.</b> Symbol rate {p.symbol_rate / 1e3:g} ksym/s x (1 + roll-off {ALPHA}) = theoretical "
            f"<b>{p.occupied_bw / 1e3:.2f} kHz</b>. Measured 99 % power bandwidth: TX "
            f"<b>{s.get('tx_obw_hz', 0) / 1e3:.2f} kHz</b> (while transmitting), RX {s.get('rx_obw_hz', 0) / 1e3:.2f} kHz. "
            f"Fits a {'12.5' if p.occupied_bw <= 11e3 else '25'} kHz channel. The display spans the full "
            f"{RF_RATE / 1e3:g} kS/s the modem works at. RX noise floor {s.get('rx_floor_dbfs', -120):.1f} dBFS over the band.")

    def _refresh_rf(self, s, dbfs, out, pa, ant, eirp, erp, rx_dbfs, rx_dbm):
        rows = [("DAC level (digital RMS)", f"{dbfs:.1f} dBFS" if dbfs is not None else "-", ""),
                ("Radio output", f"{out:.1f}", fmt_w(lb.dbm_to_w(out))),
                ("External PA output", f"{pa:.1f}", fmt_w(lb.dbm_to_w(pa))),
                ("At antenna (after cable)", f"{ant:.1f}", fmt_w(lb.dbm_to_w(ant))),
                ("EIRP (isotropic)", f"{eirp:.1f}", fmt_w(lb.dbm_to_w(eirp))),
                ("ERP (vs dipole, legal limit)", f"{erp:.1f}", fmt_w(lb.dbm_to_w(erp)))]
        self.pwr_table.setRowCount(len(rows))
        for r, vals in enumerate(rows):
            for c, val in enumerate(vals):
                self.pwr_table.setItem(r, c, QtWidgets.QTableWidgetItem(val))
        self.m_txw.set(erp, f"{erp:.1f} dBm = {fmt_w(lb.dbm_to_w(erp))}")
        p = self.p
        esn0 = s.get("rx_esn0_db")
        floor_dbm = s.get("rx_floor_dbfs", -120) - self.rxg.value() + self.rxfs.value()
        self.rx_table.setText(
            f"Total RX power {rx_dbfs:.1f} dBFS = <b>{rx_dbm:.1f} dBm</b> (est., gain {self.rxg.value():.0f} dB)<br>"
            f"Noise over the {RF_RATE / 1e3:g} kHz band: {floor_dbm:.1f} dBm<br>"
            f"Signal Es/N0: <b>{esn0:.1f} dB</b> (needs ~5 dB)<br>" if esn0 is not None else
            f"Total RX power {rx_dbfs:.1f} dBFS = {rx_dbm:.1f} dBm (est.). No frames decoded yet.<br>")
        self.rx_table.setText(self.rx_table.text() +
                              f"Theoretical sensitivity of {p.name}: "
                              f"{lb.sensitivity_dbm(p.key, self.lb_in['nf'].value()):.1f} dBm. "
                              "dBm values need calibrating against a known signal.")

    def _refresh_sync(self, s):
        st = self.stats
        self.h_freq.set_series("FLL", [-v for v in st.hist("fll_hz")])
        self.h_freq.set_series("residual", st.hist("rx_resid_hz"))
        self.h_time.set_series("clock", [(v / RX_SPS - 1) * 1e6 for v in st.hist("ssync_tavg") if v])
        self.h_snr.set_series("Es/N0", st.hist("rx_esn0_db"))
        self.h_rho.set_series("rho", st.hist("rx_rho"))
        self.h_err.set_series("raw BER %", st.hist("rx_ber_pct"))
        self.h_err.set_series("frame loss %", st.hist("rx_fer_pct"))
        self.h_lvl.set_series("RX", st.hist("rx_rms_dbfs"))
        self.h_lvl.set_series("TX", st.hist("tx_rms_dbfs"))
        for c in (self.h_freq, self.h_time, self.h_snr, self.h_rho, self.h_err, self.h_lvl):
            c.update()
        self.sync_lab.setText(
            f"<b>FLL state:</b> {s.get('fll_mode', '-')}<br>last frequency jump {s.get('fll_jump_hz', 0):+.0f} Hz<br>"
            "<b>acquire</b>: wide loop, fast pull-in. <b>tuned</b>: offset measured from the preamble. "
            "<b>track</b>: narrow loop once frames decode. <b>hold</b>: frozen on the last lock between overs, so the next over locks instantly.")

    def closeEvent(self, ev):
        self.timer.stop()
        self.tb.stop()
        self.tb.wait()
        ev.accept()


def _screenshots(win, outdir):
    """Save one PNG per tab (WALKIE_SCREENSHOT=dir), then quit. Used for docs and CI."""
    os.makedirs(outdir, exist_ok=True)
    tabs = win.findChild(QtWidgets.QTabWidget)
    seq = list(range(tabs.count()))

    def shot():
        if seq:
            i = seq.pop(0)
            tabs.setCurrentIndex(i)
            QtCore.QTimer.singleShot(1500, lambda: (win.grab().save(os.path.join(outdir, f"tab{i + 1}.png")), shot()))
        else:
            win.close()
    QtCore.QTimer.singleShot(int(float(os.environ.get("WALKIE_SCREENSHOT_DELAY", "6")) * 1000), shot)


def _leave_snap():
    """The terminal of the VS Code snap passes on GTK settings of its own, and GTK then aborts the program."""
    if "XDG_DATA_DIRS_VSCODE_SNAP_ORIG" in os.environ:
        for k in list(os.environ):
            if k.startswith("GTK_") or k in ("GSETTINGS_SCHEMA_DIR", "GIO_MODULE_DIR", "LOCPATH"):
                del os.environ[k]
        os.environ["XDG_DATA_DIRS"] = os.environ["XDG_DATA_DIRS_VSCODE_SNAP_ORIG"]


def run_gui(args, cfg):
    _leave_snap()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setApplicationName("SDR Walkie-Talkie")
    try:
        win = Dashboard(args, cfg)
    except radios.RadioError as exc:
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "The radio cannot be used", str(exc))
        sim = box.addButton("Open the simulator", QtWidgets.QMessageBox.AcceptRole)
        box.addButton("Quit", QtWidgets.QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() is not sim:
            return 2
        args.radio = cfg.radio = "sim"
        args.radio_args = cfg.radio_args = ""
        cfg.tx_gain = cfg.rx_gain = None
        win = Dashboard(args, cfg)
    win.show()
    if os.environ.get("WALKIE_SCREENSHOT"):
        _screenshots(win, os.environ["WALKIE_SCREENSHOT"])
    return app.exec_()
