#!/usr/bin/env python3
"""Simulated ADALM-Plutos on the loopback network, so --radio pluto can run without hardware.

    python3 tests/pluto_simulator.py                                    # two Plutos: 127.0.0.2 and 127.0.0.3
    python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.2
    python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.3      # they hear each other

It speaks the network protocol of libiio 0.x (iiod), so the real libiio, libad9361 and gr-iio code
runs against it. Attribute names, ranges and power-up values are those of a Pluto Rev.C with
firmware 0.32. Modelled: the device clock and its queue of 4 buffers, crystal error, tuning,
attenuator, TX oscillator leakage and power-down, the receiver's DC spur, noise, 12-bit samples.
Not modelled: analog filters, distortion, overload, USB. It says nothing about RF performance.
"""

import argparse
import json
import signal
import socketserver
import sys
import threading
import time
from collections import deque

import numpy as np

RATE = 600_000                                            # the only rate the air is simulated at
PHY, DAC, ADC = "iio:device0", "iio:device2", "iio:device3"
DTD = "".join(f"<!ELEMENT {e}>" for e in (
    "context (device | context-attribute)*", "context-attribute EMPTY",
    "device (channel | attribute | debug-attribute | buffer-attribute)*", "channel (scan-element?, attribute*)",
    "attribute EMPTY", "scan-element EMPTY", "debug-attribute EMPTY", "buffer-attribute EMPTY")) + "".join(
    f"<!ATTLIST {e} " + " ".join(f"{a} CDATA #IMPLIED" for a in attrs.split()) + ">" for e, attrs in {
        "context": "name description", "context-attribute": "name value", "device": "id name", "channel": "id type name",
        "scan-element": "index format scale", "attribute": "name filename value", "debug-attribute": "name value",
        "buffer-attribute": "name value"}.items())
LO_RANGE = "[325000000 1 3800000000]"
OUT, IN = "OUTPUT", "INPUT"


def _defaults():
    chan = {(PHY, OUT, "altvoltage0"): dict(frequency="2400000000", frequency_available=LO_RANGE, powerdown="0"),
            (PHY, OUT, "altvoltage1"): dict(frequency="2450000000", frequency_available=LO_RANGE, powerdown="0"),
            (PHY, IN, "voltage0"): dict(
                bb_dc_offset_tracking_en="1", rf_dc_offset_tracking_en="1", quadrature_tracking_en="1", filter_fir_en="0",
                gain_control_mode="slow_attack", hardwaregain="71.000000 dB", hardwaregain_available="[-3 1 71]",
                rf_bandwidth="18000000", sampling_frequency="30720000"),
            (PHY, OUT, "voltage0"): dict(
                hardwaregain="-10.000000 dB", hardwaregain_available="[-89.750000 0.250000 0.000000]", filter_fir_en="0",
                rf_bandwidth="18000000", rf_port_select="A", sampling_frequency="30720000"),
            (PHY, IN, "out"): dict(voltage_filter_fir_en="0")}
    for dev, way in ((DAC, OUT), (ADC, IN)):
        for c in ("voltage0", "voltage1"):
            chan[dev, way, c] = dict(sampling_frequency="30720000", sampling_frequency_available="30720000 3840000 ")
    dev = {(PHY, "filter_fir_config"): "FIR Rx: 0,0 Tx: 0,0", (PHY, "xo_correction"): "40000000",
           (PHY, "tx_path_rates"): "BBPLL:983040002 DAC:122880000 T2:122880000 T1:61440000 TF:30720000 TXSAMP:30720000"}
    return chan, dev


def _filename(way, c, attr):
    lo = {"altvoltage0": "_RX_LO", "altvoltage1": "_TX_LO"}.get(c, "")
    shared = c == "voltage0" and not attr.startswith(("hardwaregain", "gain_control_mode", "rf_port_select"))
    return f"{'out' if way == OUT else 'in'}_{c.rstrip('0123456789') if shared else c}{lo}_{attr}"


class Pluto:
    QUEUE = 4                                             # kernel buffers

    def __init__(self, air, ppm):
        self.air, self.ppm = air, ppm
        self.chan, self.dev = _defaults()
        self.lock = threading.Lock()
        self.pos = 0                                      # where the next transmitted sample goes
        self.blocks = deque()                             # (start, samples) on the air, latest 2 s
        self.keyed = [[0, True, 10.0, 2.45e9]]            # history: (from sample, oscillator on, attenuation, frequency)
        self.bursts, self.underflows, self.overflows, self.sent = [], 0, 0, 0
        self.refused = []

    def xml(self):
        name = {PHY: "ad9361-phy", DAC: "cf-ad9361-dds-core-lpc", ADC: "cf-ad9361-lpc"}
        s = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE context [' + DTD + ']><context name="network" description="simulated Pluto">'
             '<context-attribute name="hw_model" value="Simulated PlutoSDR"/>')
        for d in (PHY, DAC, ADC):
            s += f'<device id="{d}" name="{name[d]}">'
            for (dd, way, c), attrs in self.chan.items():
                if dd == d:
                    label = {"altvoltage0": ' name="RX_LO"', "altvoltage1": ' name="TX_LO"'}.get(c, "")
                    s += f'<channel id="{c}"{label} type="{way.lower()}">'
                    if d != PHY:
                        s += f'<scan-element index="{c[-1]}" format="le:S{16 if d == DAC else 12}/16&gt;&gt;0"/>'
                    s += "".join(f'<attribute name="{a}" filename="{_filename(way, c, a)}"/>' for a in attrs) + "</channel>"
            s += "".join(f'<attribute name="{a}"/>' for dd, a in self.dev if dd == d)
            s += "" if d == PHY else '<debug-attribute name="direct_reg_access"/>'
            s += "</device>"
        return s + "</context>"

    # ---- settings
    def write(self, dev, way, c, attr, value):
        value = value.split("\0")[0].strip()
        if way is None:
            if (dev, attr) not in self.dev:
                return attr == "direct_reg_access"
            self.dev[dev, attr] = value
            return True
        attrs = self.chan.get((dev, way, c), {})
        if attr not in attrs:
            return False
        if attr == "frequency" and not 325e6 <= int(value) <= 3800e6:
            return False
        if attr == "hardwaregain" and not (-89.75 <= float(value) <= 0 if way == OUT else -3 <= float(value) <= 71):
            return False
        if attr == "sampling_frequency" and dev == PHY:
            fir = self.chan[PHY, IN, "out"]["voltage_filter_fir_en"] == "1"
            if not (520_833 if fir else 2_083_333) <= int(value) <= 61_440_000:
                return False
            for way2, c2 in ((IN, "voltage0"), (OUT, "voltage0")):
                self.chan[PHY, way2, c2][attr] = value
            self.dev[PHY, "tx_path_rates"] = f"BBPLL:0 DAC:{int(value) * 32} T2:0 T1:0 TF:0 TXSAMP:{value}"
        attrs[attr] = value
        if dev == PHY and way == OUT:
            tx, lo = self.chan[PHY, OUT, "voltage0"], self.chan[PHY, OUT, "altvoltage1"]
            now = [self.air.now(), lo["powerdown"] == "0", -float(tx["hardwaregain"].split()[0]), float(lo["frequency"])]
            if now[1:] != self.keyed[-1][1:]:
                self.keyed.append(now)
        return True

    def read(self, dev, way, c, attr):
        return "0" if attr == "direct_reg_access" else self.dev.get((dev, attr)) if way is None else self.chan.get((dev, way, c), {}).get(attr)

    def ready(self, dev):
        """Streaming makes sense only at the simulated rate, without the extra /8 filters."""
        c = self.chan[dev, OUT if dev == DAC else IN, "voltage0"]["sampling_frequency"]
        return int(self.chan[PHY, IN, "voltage0"]["sampling_frequency"]) == RATE and c == "30720000"

    # ---- samples
    def play(self, iq):
        x = (iq[0::2].astype(np.float32) + 1j * iq[1::2]).astype(np.complex64) / 32768
        with self.lock:
            if self.pos < self.air.now():
                self.underflows += self.sent > 0 and self.bursts != [] and self.bursts[-1][1] is None
                self.pos = self.air.now() + 200
            on = np.flatnonzero(x)
            if len(on):
                if not self.bursts or self.bursts[-1][1] is not None:
                    self.bursts.append([self.pos + int(on[0]), None])
            if self.bursts and self.bursts[-1][1] is None and (not len(on) or on[-1] < len(x) - 200):
                self.bursts[-1][1] = self.pos + (int(on[-1]) if len(on) else 0)
            self.blocks.append((self.pos, x))
            self.pos += len(x)
            self.sent += len(x)
            while self.blocks and self.blocks[0][0] < self.pos - 2 * RATE:
                self.blocks.popleft()
        ahead = (self.pos - self.air.now()) - (self.QUEUE - 1) * len(x)
        if ahead > 0:
            time.sleep(ahead / RATE)

    def radiated(self, a, n):
        """(samples a..a+n at the connector, frequency). Oscillator leakage included."""
        _, on, att, f = next((k for k in reversed(self.keyed) if k[0] <= a), self.keyed[0])
        out = np.zeros(n, np.complex64)
        if on:
            with self.lock:
                for p, x in self.blocks:
                    i, j = max(p, a), min(p + len(x), a + n)
                    if i < j:
                        out[i - a:j - a] = x[i - p:j - p]
            out = (out + 10 ** (-40 / 20)) * 10 ** (-att / 20)
        return out, f * (1 + self.ppm * 1e-6)


class Air:
    PATH_DB, OWN_DB, NOISE_DBFS, SPUR_DBFS = -10.0, 5.0, -57.0, -40.0     # at 40 dB RX gain; noise in 600 kHz

    def __init__(self, ppm):
        self.t0 = time.time()
        self.plutos = [Pluto(self, p) for p in ppm]
        rng = self.rng = np.random.default_rng(5)
        self.noise = (10 ** (self.NOISE_DBFS / 20) / np.sqrt(2) * (rng.standard_normal(RATE) + 1j * rng.standard_normal(RATE))).astype(np.complex64)

    def now(self):
        return int((time.time() - self.t0) * RATE)

    def receive(self, me, a, n):
        lo = float(me.chan[PHY, OUT, "altvoltage0"]["frequency"]) * (1 + me.ppm * 1e-6)
        k = int(self.rng.integers(0, RATE - n))
        x = self.noise[k:k + n].astype(np.complex128)
        for p in self.plutos:
            y, f = p.radiated(a, n)
            if abs(f - lo) < RATE / 2 and y.any():
                cyc = (f - lo) / RATE
                x += y * 10 ** ((self.OWN_DB if p is me else self.PATH_DB) / 20) * np.exp(2j * np.pi * ((cyc * a) % 1 + cyc * np.arange(n)))
        x = x * 10 ** ((float(me.chan[PHY, IN, "voltage0"]["hardwaregain"].split()[0]) - 40) / 20) + 10 ** (self.SPUR_DBFS / 20)
        iq = np.empty(2 * n, np.int16)
        iq[0::2], iq[1::2] = np.clip(np.round(x.real * 2048), -2048, 2047), np.clip(np.round(x.imag * 2048), -2048, 2047)
        return iq


class Client(socketserver.StreamRequestHandler):
    """One iiod connection."""
    disable_nagle_algorithm = True              # small replies must not wait 40 ms for an acknowledgement

    def reply(self, value):
        self.wfile.write(f"{value}\n".encode())

    def handle(self):
        try:
            self.serve()
        except (ConnectionError, ValueError):
            pass

    def serve(self):
        me, rx_pos = self.server.pluto, None
        while True:
            w = self.rfile.readline().decode().split()
            if not w or w[0] == "EXIT":
                return
            cmd = w[0]
            if cmd == "VERSION":
                self.wfile.write(b"0.25.v0.25  \n")
            elif cmd == "PRINT":
                x = me.xml()
                self.reply(len(x))
                self.wfile.write(x.encode() + b"\n")
            elif cmd in ("TIMEOUT", "SET", "CLOSE"):
                self.reply(0)
            elif cmd in ("READ", "WRITE"):
                size = int(w.pop()) if cmd == "WRITE" else 0
                way, c = (w[2], w[3]) if w[2] in (IN, OUT) else (None, None)
                if cmd == "READ":
                    v = me.read(w[1], way, c, w[-1])
                    self.reply(-2 if v is None else len(v))
                    if v is not None:
                        self.wfile.write(v.encode() + b"\n")
                else:
                    v = self.rfile.read(size).decode()
                    good = me.write(w[1], way, c, w[-1], v)
                    if not good:
                        me.refused.append(f"{c or w[1]} {w[-1]} = {v[:30]!r}")
                    self.reply(size if good else -22)
            elif cmd == "OPEN":
                self.reply(0)
            elif cmd in ("WRITEBUF", "READBUF") and not me.ready(w[1]):
                me.refused.append(f"{cmd} at {me.chan[PHY, IN, 'voltage0']['sampling_frequency']} S/s")
                self.reply(-22)
            elif cmd == "WRITEBUF":
                self.reply(w[2])
                data = self.rfile.read(int(w[2]))
                me.play(np.frombuffer(data, "<i2"))
                self.reply(w[2])
            elif cmd == "READBUF":
                n = int(w[2]) // 4
                now = me.air.now()
                if rx_pos is None or now - rx_pos > me.QUEUE * n:           # first call, or the kernel queue ran over
                    me.overflows += rx_pos is not None
                    rx_pos = now
                time.sleep(max(0, (rx_pos + n - now) / RATE + 0.002))
                self.reply(w[2])
                self.wfile.write(b"00000003\n" + me.air.receive(me, rx_pos, n).tobytes())
                rx_pos += n
            else:                                                          # ZPRINT, GETTRIG, ...
                self.reply(-22)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ppm", default="12,-9", help="crystal error of each Pluto; their number is how many there are")
    ap.add_argument("--report", action="store_true", help="on SIGTERM print what each Pluto did, as JSON")
    a = ap.parse_args()
    air = Air([float(p) for p in a.ppm.split(",")])
    for i, p in enumerate(air.plutos):
        s = Server((f"127.0.0.{i + 2}", 30431), Client)
        s.pluto = p
        threading.Thread(target=s.serve_forever, daemon=True).start()
        print(f"Pluto {i + 1}: ip:127.0.0.{i + 2}  (crystal {p.ppm:+g} ppm)", file=sys.stderr, flush=True)
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    if a.report:
        print(json.dumps([dict(t0=air.t0, rate=RATE, bursts=p.bursts, underflows=int(p.underflows), overflows=p.overflows, keyed=p.keyed, refused=p.refused,
                               rx_lo=p.chan[PHY, OUT, "altvoltage0"]["frequency"], tx_lo=p.chan[PHY, OUT, "altvoltage1"]["frequency"])
                          for p in air.plutos]))


if __name__ == "__main__":
    main()
