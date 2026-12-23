"""Stand-in for the USRP hardware, so the UHD code path can run without a radio.

install() replaces gnuradio.uhd.usrp_sink / usrp_source. The device argument names the radio
("A", "B"); radios that share an Air directory hear each other, also across processes. What is
modelled, because the simulator mode has none of it:

  - a device clock: the DAC takes samples in real time; late samples are an underflow
  - bursts: samples count only between tx_sob and tx_eob tags, and nothing plays outside them
  - weak signals: path loss puts the other radio near -58 dBFS, on top of receiver noise
  - half duplex: while a radio transmits it hears its own leakage, not the antenna

Run as a program it is one radio following a push-to-talk schedule (see main); converse() runs
two of them. It checks the software only: it says nothing about real RF performance.
"""

import json
import os
import subprocess
import sys
import time

import numpy as np
import pmt
from gnuradio import gr

SECONDS = 60          # longest test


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
        """What radio `name` sends, by sample time (a sparse file shared between processes)."""
        if name not in self.tx:
            path = os.path.join(self.folder, name + ".iq")
            with open(path, "ab") as fh:
                fh.truncate(SECONDS * self.rate * 8)
            self.tx[name] = np.memmap(path, np.complex64, "r+")
        return self.tx[name]

    def others(self, name):
        for f in os.listdir(self.folder):
            if f.endswith(".iq") and f[:-3] != name:
                yield self.stream(f[:-3])


class _Usrp:
    """Settings calls shared by both directions (same names as gr-uhd)."""

    def _init(self, air, name, kind):
        self.air, self.radio, self.set = air, name, {}
        air.radios.setdefault(name, {})[kind] = self

    def set_samp_rate(self, r): assert r == self.air.rate
    def get_samp_rate(self): return float(self.air.rate)
    def set_center_freq(self, f, chan=0): self.set["freq"] = f
    def set_gain(self, g, chan=0): self.set["gain"] = g
    def set_antenna(self, a, chan=0): self.set["antenna"] = a
    def set_bandwidth(self, b, chan=0): self.set["bandwidth"] = b
    def set_auto_dc_offset(self, on, chan=0): self.set["dc"] = on
    def set_rx_agc(self, on, chan=0): self.set["agc"] = on
    def get_usrp_info(self, chan=0): return {"mboard_id": "FAKE"}

    def get_gain_range(self, chan=0):
        from gnuradio import uhd
        return uhd.meta_range_t(0.0, 89.75, 0.25)


class FakeSink(gr.sync_block, _Usrp):
    DEVICE_BUFFER_S = 0.05
    START_DELAY_S = 0.003

    def __init__(self, air, name):
        gr.sync_block.__init__(self, name="fake_usrp_sink", in_sig=[np.complex64], out_sig=None)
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
            air.stream(self.radio)[self.pos:self.pos + b - a] = x[a:b]
            self.pos += b - a
            if tags.get(b - 1) == "tx_eob":
                self.on, self.bursts[-1][1] = False, self.pos
            wait = (self.pos - air.now()) / air.rate - self.DEVICE_BUFFER_S
            if wait > 0:
                time.sleep(wait)                              # send() blocks when the device is full
        return len(x)


class FakeSource(gr.sync_block, _Usrp):
    LATENCY_S = 0.06                                          # more than the sink's buffer

    def __init__(self, air, name):
        gr.sync_block.__init__(self, name="fake_usrp_source", in_sig=None, out_sig=[np.complex64])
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
        i = slice(self.pos, self.pos + n)
        own = air.stream(self.radio)[i]
        heard = np.zeros(n, np.complex64)
        for other in air.others(self.radio):
            heard += other[i] * air.path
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
    setattr_(uhd, "usrp_sink", lambda args, stream_args, tsb="": FakeSink(air, args))
    setattr_(uhd, "usrp_source", lambda args, stream_args: FakeSource(air, args))


def main(folder, t0, name, profile, offset_hz, seq, schedule):
    """One radio: press PTT in each [start, stop] of `schedule` (s after t0), report after each check time."""
    from walkie import txrxlog
    from walkie.flowgraph import Config, WalkieTalkie
    from walkie.stats import Stats
    air, st = Air(folder, float(t0), offset_hz=float(offset_hz)), Stats()
    install(setattr, air)
    txrxlog.setup(os.path.join(folder, name + ".log"), console=False)
    tb = WalkieTalkie(Config(mode="usrp", usrp_args=name, profile=profile, audio_in="none", audio_out="none", gui=False), st)
    tb.vtx.seq = int(seq)
    schedule = json.loads(schedule)
    events = sorted([(a, "on") for a, _ in schedule["ptt"].get(name, [])] + [(b, "off") for _, b in schedule["ptt"].get(name, [])]
                    + [(c, "check") for c in schedule["check"]])
    tb.start()
    out = []
    for t, what in events:
        time.sleep(max(0, air.t0 + t - time.time()))
        if what == "check":
            out.append(dict(tx=st.get("tx_frames", 0), rx=st.get("rx_frames", 0), **tb.jb.stats))
        else:
            tb.set_ptt(what == "on")
    tb.stop()
    tb.wait()
    k, s = air.radios[name]["sink"], air.radios[name]["source"]
    print(json.dumps(dict(checks=out, bursts=len(k.bursts), closed=all(b[1] for b in k.bursts), underflows=k.underflows,
                          lead_ms=k.min_lead_ms, orphans=k.orphans, overflows=s.overflows, settings=[k.set, s.set],
                          rx_dbfs=st.get("rx_rms_dbfs"))))


def converse(folder, profile, ptt, check, offset_hz=300.0, seq=(100, 40000)):
    """Run radios A and B as two processes. ptt = {"A": [[start, stop], ..], "B": ..}. Returns {"A": report, "B": report}."""
    t0 = time.time() + 5                    # both must be up by then
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    env = dict(os.environ, PYTHONPATH=root)
    procs = {n: subprocess.Popen([sys.executable, os.path.abspath(__file__), str(folder), repr(t0), n, profile, str(offset_hz * d),
                                  str(q), json.dumps(dict(ptt=ptt, check=check))], env=env, stdout=subprocess.PIPE, text=True)
             for n, q, d in zip("AB", seq, (-1, 1))}
    return {n: json.loads([ln for ln in p.communicate(timeout=SECONDS + 20)[0].splitlines() if ln.startswith("{")][-1])
            for n, p in procs.items()}


if __name__ == "__main__":
    main(*sys.argv[1:])
