#!/usr/bin/env python3
"""Simulated USRPs, to run the USRP mode without the hardware.

    python3 tests/usrp_simulator.py A          # the dashboard on simulated USRP "A"
    python3 tests/usrp_simulator.py B          # in a second terminal: they hear each other
All options of walkie_talkie.py work too, for example --profile lr (same profile on both).

install() replaces gnuradio.uhd.usrp_sink / usrp_source. The device argument names the radio;
radios that share an Air folder hear each other, also across processes. What is modelled,
because the simulator mode has none of it:

  - a device clock: the DAC takes samples in real time; late samples are an underflow
  - bursts: samples count only between tx_sob and tx_eob tags, and nothing plays outside them
  - weak signals: path loss puts the other radio near -58 dBFS, on top of receiver noise
  - half duplex: while a radio transmits it hears its own leakage, not the antenna

It checks the software only: it says nothing about real RF performance. tests/two_radios.py runs
two of these against each other.
"""

import os
import sys
import tempfile
import time

import numpy as np
import pmt
from gnuradio import gr

SECONDS = 30          # of signal kept per radio


class Air:
    def __init__(self, folder, t0=None, rate=200_000, path_db=-50.0, leak_db=-35.0, noise_dbfs=-61.0, offset_hz=0.0):
        self.folder, self.rate, self.t0 = folder, rate, t0 or time.time()
        self.path, self.leak = 10 ** (path_db / 20), 10 ** (leak_db / 20)
        self.sigma = 10 ** (noise_dbfs / 20) / np.sqrt(2)
        self.offset_hz = offset_hz          # heard between two different radios
        self.tx, self.radios = {}, {}       # radios: name -> {"sink": .., "source": ..}

    def now(self):
        return int((time.time() - self.t0) * self.rate)

    def stream(self, name):
        """What radio `name` sends: a ring buffer indexed by sample time, shared between processes."""
        if name not in self.tx:
            path = os.path.join(self.folder, name + ".iq")
            with open(path, "ab") as fh:
                fh.truncate(SECONDS * self.rate * 8)
            self.tx[name] = np.memmap(path, np.complex64, "r+")
        return self.tx[name]

    def _at(self, pos, n):
        return np.arange(pos, pos + n) % (SECONDS * self.rate)

    def read(self, name, pos, n):
        """n samples of radio `name` from pos. What everybody has heard long ago is erased for the next round."""
        ring = self.stream(name)
        x = ring[self._at(pos, n)]
        ring[self._at(pos - 10 * self.rate, n)] = 0
        return x

    def write(self, name, pos, x):
        self.stream(name)[self._at(pos, len(x))] = x

    def remove(self, name):
        path = os.path.join(self.folder, name + ".iq")
        if os.path.exists(path):
            os.remove(path)

    def others(self, name):
        for f in os.listdir(self.folder):
            if f.endswith(".iq") and f[:-3] != name:
                yield f[:-3]


class _Usrp:
    """Settings calls shared by both directions (same names as gr-uhd)."""

    def _init(self, air, name, kind):
        self.air, self.radio, self.set = air, name, {}
        air.radios.setdefault(name, {})[kind] = self

    def set_samp_rate(self, r): assert r == self.air.rate
    def get_samp_rate(self): return float(self.air.rate)
    def set_center_freq(self, f, chan=0): self.set["freq"] = getattr(f, "target_freq", f)
    def set_gain(self, g, chan=0): self.set["gain"] = g
    def set_antenna(self, a, chan=0): self.set["antenna"] = a
    def set_bandwidth(self, b, chan=0): self.set["bandwidth"] = b
    def set_auto_dc_offset(self, on, chan=0): self.set["dc"] = on
    def set_rx_agc(self, on, chan=0): self.set["agc"] = on
    def get_usrp_info(self, chan=0): return {"mboard_id": f"SIMULATED {self.radio}"}

    def get_freq_range(self, chan=0):
        from gnuradio import uhd
        return uhd.meta_range_t(50e6, 6000e6, 1.0)

    def get_gain_range(self, chan=0):
        from gnuradio import uhd
        return uhd.meta_range_t(0.0, 89.75, 0.25)


class SimSink(gr.sync_block, _Usrp):
    DEVICE_BUFFER_S = 0.05
    START_DELAY_S = 0.003

    def __init__(self, air, name):
        gr.sync_block.__init__(self, name="sim_usrp_sink", in_sig=[np.complex64], out_sig=None)
        self._init(air, name, "sink")
        self.on, self.pos = False, 0
        self.bursts, self.underflows, self.orphans = [], 0, 0
        self.min_lead_ms = 1e9

    def work(self, input_items, output_items):
        x, air, n0 = input_items[0], self.air, self.nitems_read(0)
        tags = {t.offset - n0: pmt.symbol_to_string(t.key) for t in self.get_tags_in_window(0, 0, len(x))}
        cuts = sorted({0, len(x)} | {k for k, v in tags.items() if v == "tx_sob"} | {k + 1 for k, v in tags.items() if v == "tx_eob"})
        for a, b in zip(cuts, cuts[1:]):
            if tags.get(a) == "tx_sob":
                self.on, self.pos = True, air.now() + int(self.START_DELAY_S * air.rate)
                self.bursts.append([self.pos, None])
            if not self.on:
                self.orphans += b - a
                continue
            lead = self.pos - air.now()
            if self.pos > self.bursts[-1][0]:
                self.min_lead_ms = min(self.min_lead_ms, 1e3 * lead / air.rate)
            if lead < 0:                                      # DAC already ran dry
                self.underflows += 1
                self.pos = air.now() + int(self.START_DELAY_S * air.rate)
            air.write(self.radio, self.pos, x[a:b])
            self.pos += b - a
            if tags.get(b - 1) == "tx_eob":
                self.on, self.bursts[-1][1] = False, self.pos
            wait = (self.pos - air.now()) / air.rate - self.DEVICE_BUFFER_S
            if wait > 0:
                time.sleep(wait)                              # send() blocks when the device is full
        return len(x)


class SimSource(gr.sync_block, _Usrp):
    LATENCY_S = 0.06                                          # more than the sink's buffer

    def __init__(self, air, name):
        gr.sync_block.__init__(self, name="sim_usrp_source", in_sig=None, out_sig=[np.complex64])
        self._init(air, name, "source")
        air.stream(name)
        self.pos, self.overflows = air.now(), 0
        rng = np.random.default_rng(ord(name[0]))             # 1 s of noise, reused from random places
        self.noise = (air.sigma * (rng.standard_normal(air.rate) + 1j * rng.standard_normal(air.rate))).astype(np.complex64)
        self.rng = rng

    def work(self, input_items, output_items):
        out, air = output_items[0], self.air
        want = min(len(out), 1024)
        while True:                                           # like recv(): wait for a packet
            end = air.now() - int(self.LATENCY_S * air.rate)
            if end - self.pos >= want:
                break
            time.sleep(0.003)
        if end - self.pos > 0.25 * air.rate:                  # host too slow
            self.overflows += 1
            self.pos = end
        n = min(len(out), max(end - self.pos, want))
        own = air.read(self.radio, self.pos, n)
        heard = np.zeros(n, np.complex64)
        for other in air.others(self.radio):
            heard += air.read(other, self.pos, n) * air.path
        if air.offset_hz:
            heard = heard * np.exp(2j * np.pi * air.offset_hz / air.rate * (np.arange(n) + self.pos))
        x = np.where(own != 0, own * air.leak, heard)         # T/R switch
        k = int(self.rng.integers(0, air.rate - n))
        x = x + self.noise[k:k + n]
        out[:n] = np.round(x * 32768) / 32768                 # 16-bit samples
        self.pos += n
        return n


def install(setattr_, air):
    from gnuradio import uhd
    setattr_(uhd, "usrp_sink", lambda args, stream_args, tsb="": SimSink(air, args))
    setattr_(uhd, "usrp_source", lambda args, stream_args: SimSource(air, args))


def main(argv):
    """The normal program, with the USRP driver replaced."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import walkie_talkie
    if argv and not argv[0].startswith("-"):
        argv = ["--radio", "uhd", "--radio-args", argv[0]] + argv[1:]
    a = walkie_talkie.parse(argv)               # the dashboard restarts itself with --radio / --radio-args
    if a.radio != "uhd":
        return walkie_talkie.main(argv)
    folder = os.path.join("/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir(), "walkie_usrp_simulator")
    os.makedirs(folder, exist_ok=True)
    name = a.radio_args or "A"
    air = Air(folder, t0=1.7e9, offset_hz={"A": -900.0, "B": 900.0}.get(name, 0.0))     # any fixed moment will do
    air.remove(name)
    install(setattr, air)
    try:
        return walkie_talkie.main(argv if a.radio_args else argv + ["--radio-args", name])
    finally:
        air.remove(name)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
