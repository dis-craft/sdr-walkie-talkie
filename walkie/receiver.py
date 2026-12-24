"""Receiver front end: RF samples in, recovered QPSK symbols out.

    tuner -> channel filter + resampler (8 samples/symbol) -> level control -> FLL (band edge)
          -> RRC matched filter -> Gardner symbol sync

The channel filter comes before the level control on purpose. A real radio also delivers
neighbouring channels and spurs that can be much stronger than the wanted signal; if they set
the gain, the loops behind it hardly see the signal.

CarrierFinder watches the raw samples for the preamble and re-centres the tuner, so crystal
errors far outside the FLL's reach still lock at the start of an over.
"""

import math

import numpy as np
from gnuradio import blocks, digital, filter, gr
from gnuradio.fft import window
from gnuradio.filter import firdes

from .profiles import ALPHA, RF_RATE, RX_SPS, Profile


class RxChain:
    """The GNU Radio blocks, in order, in .chain. Used by the radio and by tools/rx_sweep.py."""

    LEVEL_SYMBOLS = 24          # time constant of the level control

    def __init__(self, p: Profile):
        rs, g = p.symbol_rate, math.gcd(p.rx_rate, RF_RATE)
        interp, decim = p.rx_rate // g, RF_RATE // g
        passband = rs * (1 + ALPHA) / 2 + max(0.3 * rs, 3000)       # signal + what the FLL can pull in alone
        transition = 0.5 * rs
        self.tuner = blocks.rotator_cc(0.0)
        self.tuned_hz = 0.0
        self.resamp = filter.rational_resampler_ccf(interpolation=interp, decimation=decim, taps=firdes.low_pass(
            interp, RF_RATE * interp, passband + transition / 2, transition, window.WIN_HAMMING))
        # Level control: divide by the running RMS. It settles as fast at -100 dBFS as at -10 dBFS.
        # (agc2_cc steps its gain by a fixed amount, so on weak signals it needed 10 s and more.)
        self.rms = blocks.rms_cf(1.0 / (self.LEVEL_SYMBOLS * RX_SPS))
        self.floor = blocks.add_const_ff(1e-9)
        self.to_c = blocks.float_to_complex()
        self.level = blocks.divide_cc()
        self.fll = digital.fll_band_edge_cc(RX_SPS, ALPHA, 11 * RX_SPS + 1, 0.012)
        self.rrc = filter.fir_filter_ccf(1, firdes.root_raised_cosine(1.0, p.rx_rate, rs, ALPHA, 11 * RX_SPS))
        self.ssync = digital.symbol_sync_cc(digital.TED_GARDNER, RX_SPS, 0.02, 1.0, 1.0, 1.5, 1,
                                            digital.constellation_qpsk().base(), digital.IR_MMSE_8TAP, 128, [])

    def connect(self, tb, src, dst):
        tb.connect(src, self.tuner, self.resamp, (self.level, 0))
        tb.connect(self.resamp, self.rms, self.floor, self.to_c, (self.level, 1))
        tb.connect(self.level, self.fll, self.rrc, self.ssync, dst)

    def tune(self, hz: float):
        """Move the signal found hz away from the channel centre to 0 Hz."""
        self.tuned_hz = hz
        self.tuner.set_phase_inc(-2 * math.pi * hz / RF_RATE)


class CarrierFinder(gr.sync_block):
    """Finds the preamble and measures how far off frequency it is (sink, runs at RF_RATE).

    The preamble alternates between two opposite symbols, which on air is a pair of equally
    strong tones exactly one symbol rate apart. Nothing else in the waveform looks like that:
    data and noise spread their power evenly. When a pair holds most of the power around it,
    its midpoint is the carrier, and found(hz) is called.
    """

    BLOCK = 4000                # 20 ms, 50 Hz per bin: half of every symbol rate is a whole number of bins
    HOP = 3 * BLOCK // 4        # every 35 ms of preamble contain a whole block
    SHARE = 0.5                 # least share of the local power in the two tones (noise: below 0.1)

    def __init__(self, p: Profile, search_hz: float, found, enabled=lambda: True):
        gr.sync_block.__init__(self, name="carrier_finder", in_sig=[np.complex64], out_sig=None)
        self.found, self.enabled = found, enabled
        self.bin = RF_RATE / self.BLOCK
        self.half = int(p.symbol_rate / 2 / self.bin)               # tone distance from the carrier, in bins
        self.around = int(1.5 * self.half)                          # +/- 0.75 symbol rates
        reach = int(min(search_hz, RF_RATE / 2 - self.around * self.bin - 500) / self.bin)
        self.centres = self.BLOCK // 2 + np.arange(-reach, reach + 1)
        self.win = np.hanning(self.BLOCK).astype(np.float32)
        self.buf = np.zeros(0, np.complex64)

    def measure(self, x):
        """Carrier offset (Hz) of a preamble in the BLOCK samples x, or None."""
        spec = np.abs(np.fft.fftshift(np.fft.fft(x * self.win))) ** 2
        total = np.concatenate(([0.0], np.cumsum(spec)))
        c, h, a = self.centres, self.half, self.around
        lo, hi = total[c - h + 3] - total[c - h - 2], total[c + h + 3] - total[c + h - 2]      # 5 bins each
        both = lo + hi
        good = (both > self.SHARE * (total[c + a + 1] - total[c - a])) & (np.minimum(lo, hi) > 0.2 * both)
        if not good.any():
            return None
        k = int(c[np.argmax(np.where(good, both, 0))])
        i = np.arange(-2, 3)
        fine = [np.sum(i * spec[m - 2:m + 3]) / np.sum(spec[m - 2:m + 3]) for m in (k - h, k + h)]
        return float((k + np.mean(fine) - self.BLOCK // 2) * self.bin)

    def work(self, input_items, output_items):
        x = input_items[0]
        if not self.enabled():
            self.buf = self.buf[:0]
            return len(x)
        self.buf = np.concatenate((self.buf, x))
        while len(self.buf) >= self.BLOCK:
            hz = self.measure(self.buf[:self.BLOCK])
            self.buf = self.buf[self.HOP:]
            if hz is not None:
                self.found(hz)
        return len(x)
