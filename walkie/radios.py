"""Radio hardware: one small class per driver, all with the same interface.

    uhd     USRP through UHD                       transmit + receive, burst tags
    pluto   ADALM-Pluto through gr-iio             transmit + receive
    soapy   anything with a SoapySDR driver        LimeSDR and bladeRF transmit + receive, the rest listen only

The modem always works at RF_RATE (200 kS/s) centred on the channel. A backend picks a rate the
hardware can do and converts. It also tunes the receiver's oscillator a little beside the channel,
because every direct-conversion receiver has a spur (DC offset) exactly where it is tuned.

To add a radio: subclass Radio, set the class attributes, build rx_chain / tx_chain in open(),
implement the _set_* methods and key(), and add the class to BACKENDS.

Nothing here has been run on real hardware yet (see docs/HANDOFF.md). The Pluto backend is tested
with the real driver against a simulated device, the USRP backend against simulated UHD blocks.
"""

import ctypes
import ctypes.util
import glob
import os
import socket
from dataclasses import dataclass

import pmt
from gnuradio import filter, gr
from gnuradio.filter import firdes

from .profiles import RF_RATE


class RadioError(RuntimeError):
    """The radio cannot be used. The text is written for the user."""


@dataclass
class Found:
    key: str        # backend
    args: str       # what to pass as --radio-args
    name: str


# ---------------------------------------------------------------------- common part
class Radio:
    kind = label = ""
    can_tx = True
    burst_tags = False      # honours tx_sob / tx_eob; otherwise it wants samples all the time
    tolerance_ppm = 25.0    # crystal accuracy
    rate = RF_RATE          # samples/s at the hardware
    hang_s = 0.1            # from the last sample we queue to hearing the end of our own signal
    preset = ""             # entry of the dashboard's power table

    def __init__(self, cfg, stats):
        self.cfg, self.stats = cfg, stats
        self.rx_chain, self.tx_chain = [], []
        self.keyed = False
        self.freq_range = (0.0, 1e12)
        self.tx_range, self.rx_range = (0.0, 0.0), (0.0, 0.0)
        self.name = self.label
        self.open()
        for side, f in (("receive", cfg.rx_freq),) + ((("transmit", cfg.tx_freq),) if self.can_tx else ()):
            if not self._tunable(f):
                raise RadioError(f"{self.name} cannot {side} on {f / 1e6:g} MHz. {self._range_text()}")
        self.set_rx_freq(cfg.rx_freq)
        cfg.rx_gain = self.set_rx_gain(self._default_gain(self.rx_range, 0.55) if cfg.rx_gain is None else cfg.rx_gain)
        if self.can_tx:
            self.set_tx_freq(cfg.tx_freq)
            cfg.tx_gain = self.set_tx_gain(self._default_gain(self.tx_range, 0.55) if cfg.tx_gain is None else cfg.tx_gain)
            self.key(False)
        else:
            cfg.tx_gain = 0.0
        stats.set(radio_name=self.name, can_tx=self.can_tx, freq_range=self.freq_range,
                  tx_gain_range=self.tx_range, rx_gain_range=self.rx_range)

    @staticmethod
    def _default_gain(span, share):
        return round(span[0] + share * (span[1] - span[0]))

    def _tunable(self, f):
        return self.freq_range[0] <= f <= self.freq_range[1]

    def _range_text(self):
        return f"It covers {self.freq_range[0] / 1e6:g} to {self.freq_range[1] / 1e6:g} MHz."

    def _dial(self, f):
        """What to ask the radio for, so that it really lands on f in spite of its crystal error."""
        return f / (1 + self.cfg.ppm * 1e-6)

    def _set_freq(self, f, setter):
        if self._tunable(f):
            setter(self._dial(f))
        else:
            self.stats.set(warning=f"{f / 1e6:g} MHz is out of range. {self._range_text()}")

    def set_tx_freq(self, f):
        if self.can_tx:
            self._set_freq(f, self._set_tx_freq)

    def set_rx_freq(self, f):
        self._set_freq(f, self._set_rx_freq)

    def set_tx_gain(self, g):
        g = min(max(g, self.tx_range[0]), self.tx_range[1])
        if self.can_tx:
            self._set_tx_gain(g)
        return g

    def set_rx_gain(self, g):
        g = min(max(g, self.rx_range[0]), self.rx_range[1])
        self._set_rx_gain(g)
        return g

    def attach(self, tb, vtx):
        """Connect to the flowgraph. Returns the block that delivers the received samples."""
        self.rx_chain[-1].set_min_output_buffer(1 << 17)    # 0.6 s: a busy computer must not make the radio drop samples
        if len(self.rx_chain) > 1:
            tb.connect(*self.rx_chain)
        if self.can_tx:
            tb.connect(vtx, *self.tx_chain)
        return self.rx_chain[-1]

    def taken(self):
        """Samples at RF_RATE that the transmitter has accepted so far."""
        return self.tx_chain[-1].nitems_read(0) * RF_RATE // self.rate

    def key(self, on: bool):
        """Transmitter on / off, called around each over. Radios with burst tags do it by themselves."""
        self.keyed = on

    # for subclasses
    def open(self): raise NotImplementedError
    def _set_tx_freq(self, f): pass
    def _set_rx_freq(self, f): raise NotImplementedError
    def _set_tx_gain(self, g): pass
    def _set_rx_gain(self, g): raise NotImplementedError
    def set_rx_agc(self, on): self.stats.set(warning="This radio has no automatic RX gain")

    @staticmethod
    def _down(rate, offset):
        """Channel at +offset in a stream of `rate` -> centred at RF_RATE."""
        return filter.freq_xlating_fir_filter_ccf(round(rate / RF_RATE), firdes.low_pass(1, rate, 90e3, 20e3), offset, rate)

    @staticmethod
    def _up(rate):
        n = round(rate / RF_RATE)
        return filter.interp_fir_filter_ccf(n, firdes.low_pass(n, rate, 100e3, 100e3))


# ---------------------------------------------------------------------- USRP
class UhdRadio(Radio):
    kind, label, preset = "uhd", "USRP", "B200 / B210 / B200mini"
    burst_tags = True
    tolerance_ppm = 2.5
    RX_LO_OFFSET = 300e3        # taken out again by the USRP's own digital mixer

    def open(self):
        try:
            from gnuradio import uhd
        except ImportError as exc:
            raise RadioError(f"GNU Radio has no USRP support here ({exc}).\nInstall it: sudo apt install gnuradio uhd-host") from None
        self.uhd, cfg = uhd, self.cfg
        try:
            self.sink = uhd.usrp_sink(cfg.radio_args, uhd.stream_args(cpu_format="fc32", args="", channels=[0]), "")
            self.source = uhd.usrp_source(cfg.radio_args, uhd.stream_args(cpu_format="fc32", args="", channels=[0]))
        except RuntimeError as exc:
            raise RadioError(self._explain(str(exc))) from None
        for dev in (self.sink, self.source):
            dev.set_samp_rate(RF_RATE)
            if abs(dev.get_samp_rate() - RF_RATE) > 1:
                raise RadioError(f"This USRP cannot run at {RF_RATE / 1e3:g} kS/s (it offers {dev.get_samp_rate() / 1e3:g} kS/s).")
        for dev, ant in ((self.sink, cfg.tx_antenna), (self.source, cfg.rx_antenna)):
            try:
                dev.set_antenna(ant, 0)
            except (RuntimeError, ValueError) as exc:
                self.stats.set(warning=f"antenna {ant}: {exc}")
        for what in (lambda: self.source.set_bandwidth(2 * self.RX_LO_OFFSET + RF_RATE, 0),
                     lambda: self.sink.set_bandwidth(RF_RATE, 0),
                     lambda: self.source.set_auto_dc_offset(True, 0)):
            try:
                what()                      # not every daughterboard has these
            except RuntimeError:
                pass
        t, r = self.sink.get_gain_range(0), self.source.get_gain_range(0)
        self.tx_range, self.rx_range = (t.start(), t.stop()), (r.start(), r.stop())
        t, r = self.sink.get_freq_range(0), self.source.get_freq_range(0)
        self.freq_range = (max(t.start(), r.start()), min(t.stop(), r.stop()))
        self.name = "USRP " + (self.source.get_usrp_info(0).get("mboard_id") or "")
        self.rx_chain, self.tx_chain = [self.source], [self.sink]

    @staticmethod
    def _explain(text):
        if "No devices found" in text:
            return missing("uhd")
        if "image" in text.lower() or "firmware" in text.lower():
            return f"The USRP needs its FPGA/firmware images: sudo apt install uhd-host && sudo uhd_images_downloader\n({text.strip()})"
        return f"The USRP could not be opened: {text.strip()}"

    def _set_tx_freq(self, f): self.sink.set_center_freq(f, 0)
    def _set_rx_freq(self, f): self.source.set_center_freq(self.uhd.tune_request(f, self.RX_LO_OFFSET), 0)
    def _set_tx_gain(self, g): self.sink.set_gain(g, 0)
    def _set_rx_gain(self, g): self.source.set_gain(g, 0)

    def set_rx_agc(self, on):
        try:
            self.source.set_rx_agc(bool(on), 0)
        except RuntimeError as exc:
            self.stats.set(warning=f"RX AGC not supported: {exc}")

    @staticmethod
    def find():
        lib = _lib("uhd")
        if lib is None:
            return []
        out, n, text = ctypes.c_void_p(), ctypes.c_size_t(), ctypes.create_string_buffer(512)
        lib.uhd_string_vector_make(ctypes.byref(out))
        found = []
        if lib.uhd_usrp_find(b"", ctypes.byref(out)) == 0:
            lib.uhd_string_vector_size(out, ctypes.byref(n))
            for i in range(n.value):
                lib.uhd_string_vector_at(out, ctypes.c_size_t(i), text, ctypes.c_size_t(len(text)))
                kv = dict(p.split("=", 1) for p in text.value.decode().split(",") if "=" in p)
                pick = next((k for k in ("serial", "addr", "type") if kv.get(k)), None)
                found.append(Found("uhd", f"{pick}={kv[pick]}" if pick else "",
                                   f"USRP {kv.get('product') or kv.get('type', '')} {kv.get('name', '')}".strip()))
        lib.uhd_string_vector_free(ctypes.byref(out))
        return found


# ---------------------------------------------------------------------- ADALM-Pluto
class Iio:
    """The few libiio 0.x calls needed before gr-iio takes over the device."""

    def __init__(self, uri):
        lib = self.lib = _lib("iio")
        if lib is None:
            raise RadioError("libiio is not installed: sudo apt install gnuradio libiio0")
        for f in ("iio_create_context_from_uri", "iio_context_find_device", "iio_device_find_channel", "iio_context_get_attr_value"):
            getattr(lib, f).restype = ctypes.c_void_p
        lib.iio_context_get_attr_value.restype = ctypes.c_char_p
        lib.iio_channel_attr_read.restype = lib.iio_channel_attr_write.restype = ctypes.c_ssize_t
        self.ctx = ctypes.c_void_p(lib.iio_create_context_from_uri(uri.encode()))
        if not self.ctx:
            raise RadioError(f"No Pluto answers at {uri}.\n" + missing("pluto"))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.lib.iio_context_destroy(self.ctx)

    def info(self, name):
        return (self.lib.iio_context_get_attr_value(self.ctx, name.encode()) or b"").decode()

    def _channel(self, dev, chan, out):
        d = ctypes.c_void_p(self.lib.iio_context_find_device(self.ctx, dev.encode()))
        c = ctypes.c_void_p(self.lib.iio_device_find_channel(d, chan.encode(), ctypes.c_bool(out))) if d else d
        if not c:
            raise RadioError(f"This device has no {dev} {chan}: it is not a Pluto (AD936x).")
        return c

    def read(self, dev, chan, out, attr):
        buf = ctypes.create_string_buffer(256)
        n = self.lib.iio_channel_attr_read(self._channel(dev, chan, out), attr.encode(), buf, ctypes.c_size_t(len(buf)))
        return buf.value.decode() if n > 0 else ""

    def write(self, dev, chan, out, attr, value):
        n = self.lib.iio_channel_attr_write(self._channel(dev, chan, out), attr.encode(), str(value).encode())
        if n < 0:
            raise RadioError(f"The Pluto refused {chan} {attr} = {value} (error {n}).")

    def span(self, dev, chan, out, attr, default):
        """'[low step high]' -> (low, high)"""
        v = self.read(dev, chan, out, attr).strip("[] ").split()
        return (float(v[0]), float(v[2])) if len(v) == 3 else default


class _Sender(gr.basic_block):
    """Sends settings to gr-iio's attribute writer, which shares the USB connection with the sample streams."""

    def __init__(self):
        gr.basic_block.__init__(self, name="iio_settings", in_sig=None, out_sig=None)
        self.message_port_register_out(pmt.intern("attr"))

    def send(self, name, value):
        self.message_port_pub(pmt.intern("attr"), pmt.dict_add(pmt.make_dict(), pmt.intern(name), pmt.intern(str(value))))


class PlutoRadio(Radio):
    """The Pluto has separate TX and RX connectors, no T/R switch, and its transmitter never stops by itself.
    Between overs it gets zeros, full attenuation, and its TX oscillator is powered down: the
    oscillator leaks, and it sits exactly on the channel we want to hear."""

    kind, label, preset = "pluto", "ADALM-Pluto", "ADALM-Pluto"
    rate = 600_000              # lowest multiple of RF_RATE the AD9363 runs at by itself (its minimum is 520.8 kS/s)
    RX_LO_OFFSET = -200e3
    BUFFER = 6144               # samples per transmit transfer, 10 ms; the kernel queues 4 of them
    RX_BUFFER = 2 * BUFFER      # fewer, larger pieces save a lot of CPU time
    MAX_ATT = 89.75             # TX gain is a pure attenuator; shown as 0..89.75 dB like on a B200 (same chip family)
    hang_s = 0.15
    PHY, TX_LO, RX_LO = "ad9361-phy", "altvoltage1", "altvoltage0"

    def open(self):
        uri = self.cfg.radio_args or next((f.args for f in self.find()), "")
        if not uri:
            raise RadioError(missing("pluto"))
        if ":" not in uri:
            uri = "ip:" + uri
        try:
            from gnuradio import iio
        except ImportError as exc:
            raise RadioError(f"GNU Radio has no Pluto support here ({exc}).\nIt comes with GNU Radio 3.10: sudo apt install gnuradio") from None
        with Iio(uri) as dev:
            # silence first: a Pluto powers up with its transmitter at -10 dB and the oscillator running
            dev.write(self.PHY, "voltage0", True, "hardwaregain", -self.MAX_ATT)
            dev.write(self.PHY, self.TX_LO, True, "powerdown", 1)
            dev.write(self.PHY, "voltage0", False, "rf_bandwidth", 1_000_000)
            self.freq_range = dev.span(self.PHY, self.TX_LO, True, "frequency_available", (325e6, 3800e6))
            self.rx_range = dev.span(self.PHY, "voltage0", False, "hardwaregain_available", (0.0, 71.0))
            model = dev.info("hw_model")
            self.name = "ADALM-Pluto" + (f" ({model})" if model else "")
        self.tx_range = (0.0, self.MAX_ATT)
        self.att = self.MAX_ATT
        try:
            self.source = iio.fmcomms2_source_fc32(uri, [True, True], self.RX_BUFFER)
            self.sink = iio.fmcomms2_sink_fc32(uri, [True, True], self.BUFFER, False)
            self.lo = iio.attr_sink(uri, self.PHY, self.TX_LO, iio.attr_type_t.CHANNEL, True)
            self.source.set_samplerate(self.rate)
            self.sink.set_samplerate(self.rate)
        except RuntimeError as exc:
            raise RadioError(f"The Pluto at {uri} could not be opened: {exc}") from None
        self.sink.set_bandwidth(1_000_000)
        self.sink.set_max_noutput_items(self.BUFFER)    # it takes whole buffers only; the flowgraph's limit is lower
        self.source.set_gain_mode(0, "manual")
        self.source.set_quadrature(True)
        self.source.set_rfdc(True)
        self.source.set_bbdc(True)
        self.settings = _Sender()
        self.rx_chain = [self.source, self._down(self.rate, -self.RX_LO_OFFSET)]
        self.tx_chain = [self._up(self.rate), self.sink]

    def attach(self, tb, vtx):
        tb.msg_connect(self.settings, "attr", self.lo, "attr")
        return super().attach(tb, vtx)

    def _range_text(self):
        return super()._range_text() + (" Some owners unlock 70-6000 MHz with a firmware setting."
                                        if self.freq_range[0] > 300e6 else "")

    def key(self, on):
        if on:
            self.settings.send("powerdown", 0)
        self.sink.set_attenuation(0, self.att if on else self.MAX_ATT)
        if not on:
            self.settings.send("powerdown", 1)
        self.keyed = on

    def _set_tx_freq(self, f): self.sink.set_frequency(round(f))
    def _set_rx_freq(self, f): self.source.set_frequency(round(f + self.RX_LO_OFFSET))
    def _set_rx_gain(self, g): self.source.set_gain(0, g)
    def set_rx_agc(self, on): self.source.set_gain_mode(0, "slow_attack" if on else "manual")

    def _set_tx_gain(self, g):
        self.att = self.MAX_ATT - g
        if self.keyed:
            self.sink.set_attenuation(0, self.att)

    @staticmethod
    def find():
        lib, found = _lib("iio"), []
        if lib is None:
            return []
        lib.iio_create_scan_context.restype = ctypes.c_void_p
        lib.iio_scan_context_get_info_list.restype = ctypes.c_ssize_t
        lib.iio_context_info_get_uri.restype = lib.iio_context_info_get_description.restype = ctypes.c_char_p
        scan = ctypes.c_void_p(lib.iio_create_scan_context(b"usb", 0))
        if scan:
            info = ctypes.POINTER(ctypes.c_void_p)()
            for i in range(max(0, lib.iio_scan_context_get_info_list(scan, ctypes.byref(info)))):
                entry = ctypes.c_void_p(info[i])
                text = lib.iio_context_info_get_description(entry).decode()
                if "pluto" in text.lower() or "0456:b673" in text:
                    found.append(Found("pluto", lib.iio_context_info_get_uri(entry).decode(), text))
            lib.iio_context_info_list_free(info) if info else None
            lib.iio_scan_context_destroy(scan)
        if not found:                       # USB access may be blocked, but it is also a network card
            try:
                socket.create_connection((PLUTO_IP, 30431), 0.5).close()
                found.append(Found("pluto", f"ip:{PLUTO_IP}", f"ADALM-Pluto at {PLUTO_IP}"))
            except OSError:
                pass
        return found


PLUTO_IP = "192.168.2.1"        # factory setting


# ---------------------------------------------------------------------- SoapySDR
class SoapyRadio(Radio):
    kind, label, preset = "soapy", "SoapySDR radio", "Other"
    hang_s = 0.3
    # driver: (name, may transmit, lowest sensible rate, crystal ppm). Unlisted drivers listen only.
    DRIVERS = {
        "lime": ("LimeSDR", True, 2_000_000, 4.0),
        "bladerf": ("bladeRF", True, 800_000, 25.0),
        "hackrf": ("HackRF (listen only: it cannot switch between RX and TX here yet)", False, 2_000_000, 25.0),
        "rtlsdr": ("RTL-SDR", False, 800_000, 25.0),
        "airspy": ("Airspy", False, 800_000, 25.0),
    }

    def open(self):
        args = self.cfg.radio_args or next((f.args for f in self.find()), "")
        if not args:
            raise RadioError(missing("soapy"))
        if "=" not in args:
            args = "driver=" + args
        driver = dict(p.strip().split("=", 1) for p in args.split(",") if "=" in p).get("driver", "")
        self.label, self.can_tx, least, self.tolerance_ppm = self.DRIVERS.get(driver, (f"{driver} (SoapySDR)", False, 800_000, 25.0))
        self.name = self.label
        try:
            from gnuradio import soapy
        except ImportError as exc:
            raise RadioError(f"GNU Radio has no SoapySDR support here ({exc}).\nInstall it: sudo apt install gnuradio soapysdr-module-all") from None
        try:
            self.source = soapy.source(args, "fc32", 1, "", "", [""], [""])
            self.sink = soapy.sink(args, "fc32", 1, "", "", [""], [""]) if self.can_tx else None
        except (RuntimeError, ValueError) as exc:
            raise RadioError(f"{self.name} could not be opened: {exc}\n" + missing("soapy")) from None
        rates = [(r.minimum(), r.maximum()) for r in self.source.get_sample_rate_range(0)]
        self.rate = pick_rate(rates, least)
        if not self.rate:
            raise RadioError(f"{self.name} offers no sample rate that is a multiple of {RF_RATE / 1e3:g} kS/s.")
        self.offset = self.rate / 4
        for dev, ant in ((self.source, self.cfg.rx_antenna), (self.sink, self.cfg.tx_antenna)):
            if dev:
                dev.set_sample_rate(0, self.rate)
                if ant in dev.list_antennas(0):         # otherwise keep the driver's choice
                    dev.set_antenna(0, ant)
        if self.source.has_gain_mode(0):
            self.source.set_gain_mode(0, False)
        spans = [(r.minimum(), r.maximum()) for d in (self.source, self.sink) if d for r in [d.get_frequency_range(0)]
                 for r in (r if isinstance(r, (list, tuple)) else [r])]
        if spans:
            self.freq_range = (min(s[0] for s in spans), max(s[1] for s in spans))
        r = self.source.get_gain_range(0)
        self.rx_range = (r.minimum(), r.maximum())
        self.rx_chain = [self.source, self._down(self.rate, self.offset)]
        if self.can_tx:
            t = self.sink.get_gain_range(0)
            self.tx_range = (t.minimum(), t.maximum())
            self.tx_chain = [self._up(self.rate), self.sink]
            self.tx_gain = self.tx_range[0]

    def key(self, on):
        self.sink.set_gain(0, self.tx_gain if on else self.tx_range[0])
        self.keyed = on

    def _set_tx_freq(self, f): self.sink.set_frequency(0, f)
    def _set_rx_freq(self, f): self.source.set_frequency(0, f - self.offset)
    def _set_rx_gain(self, g): self.source.set_gain(0, g)

    def _set_tx_gain(self, g):
        self.tx_gain = g
        if self.keyed:
            self.sink.set_gain(0, g)

    def set_rx_agc(self, on):
        if self.source.has_gain_mode(0):
            self.source.set_gain_mode(0, bool(on))
        else:
            super().set_rx_agc(on)

    @staticmethod
    def find():
        lib, found = _lib("SoapySDR"), []
        if lib is None:
            return []

        class Kwargs(ctypes.Structure):
            _fields_ = [("size", ctypes.c_size_t), ("keys", ctypes.POINTER(ctypes.c_char_p)), ("vals", ctypes.POINTER(ctypes.c_char_p))]
        n = ctypes.c_size_t()
        lib.SoapySDRDevice_enumerateStrArgs.restype = ctypes.POINTER(Kwargs)
        rows = lib.SoapySDRDevice_enumerateStrArgs(b"", ctypes.byref(n))
        for i in range(n.value):
            kv = {rows[i].keys[j].decode(): rows[i].vals[j].decode() for j in range(rows[i].size)}
            driver = kv.get("driver", "")
            if driver in ("", "audio", "uhd", "null", "remote"):        # sound cards, and USRPs have their own backend
                continue
            args = f"driver={driver}" + (f",serial={kv['serial']}" if kv.get("serial") else "")
            found.append(Found("soapy", args, kv.get("label") or SoapyRadio.DRIVERS.get(driver, (driver,))[0]))
        return found


def pick_rate(ranges, least):
    """Lowest multiple of RF_RATE, at least `least`, that lies in one of the (low, high) ranges. 0 if none."""
    for k in range(-(-int(least) // RF_RATE), 101):
        if any(lo - 1 <= k * RF_RATE <= hi + 1 for lo, hi in ranges):
            return k * RF_RATE
    return 0


# ---------------------------------------------------------------------- choosing one
BACKENDS = {c.kind: c for c in (UhdRadio, PlutoRadio, SoapyRadio)}       # the order "auto" prefers

_USB = {        # vendor:product -> (backend, name)
    "0456:b673": ("pluto", "ADALM-Pluto"),
    "2500:0020": ("uhd", "USRP B200/B210"), "2500:0021": ("uhd", "USRP B200mini"), "2500:0022": ("uhd", "USRP B205mini"),
    "3923:7813": ("uhd", "USRP B200 (NI)"), "3923:7814": ("uhd", "USRP B210 (NI)"),
    "1d50:6089": ("soapy", "HackRF One"), "1d50:6108": ("soapy", "LimeSDR-USB"),
    "0bda:2832": ("soapy", "RTL-SDR"), "0bda:2838": ("soapy", "RTL-SDR"),
    "2cf0:5246": ("soapy", "bladeRF"), "2cf0:5250": ("soapy", "bladeRF 2.0"),
}
_HINT = {
    "pluto": "Pluto: connect its middle USB port and wait about 30 s for it to start. If it is plugged in but not found, "
             "install ADI's udev rule (53-adi-plutosdr-usb.rules), or use its network address: "
             f"--radio pluto --radio-args ip:{PLUTO_IP}",
    "uhd": "USRP: sudo apt install uhd-host && sudo uhd_images_downloader, then uhd_find_devices must list it. "
           'For a network USRP: --radio uhd --radio-args "addr=192.168.10.2"',
    "soapy": "Other radios: sudo apt install soapysdr-module-all soapysdr-tools, then SoapySDRUtil --find must list it.",
}


def _lib(name):
    path = ctypes.util.find_library(name)
    try:
        return ctypes.CDLL(path) if path else None
    except OSError:
        return None


def _plugged():
    """Known radios on the USB bus, whether or not a driver can open them: [(backend, name)]."""
    ids = []
    for d in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        try:
            with open(d) as v, open(os.path.join(os.path.dirname(d), "idProduct")) as p:
                ids.append(f"{v.read().strip()}:{p.read().strip()}")
        except OSError:
            pass
    return [_USB[i] for i in ids if i in _USB]


def missing(*keys):
    """Why no radio of these kinds was found, and what to do about it."""
    lines = [f"No {' or '.join(BACKENDS[k].label for k in keys)} found."]
    lines += [f"But a {name} is plugged in: its driver or the permission to use it is missing." for k, name in _plugged() if k in keys]
    return "\n".join(lines + [_HINT[k] for k in keys])


def find_all():
    return [f for c in BACKENDS.values() for f in c.find()]


def list_text():
    found = find_all()
    if not found:
        return missing(*BACKENDS)
    rows = [f"  --radio {f.key} --radio-args \"{f.args}\"    {f.name}" for f in found]
    return "\n".join(["Radios found:"] + rows)


def open_radio(cfg, stats) -> Radio:
    """The radio chosen by cfg.radio / cfg.radio_args, ready to connect. Raises RadioError."""
    if cfg.radio == "auto":
        found = find_all()
        if not found:
            raise RadioError(missing(*BACKENDS) + "\nWithout a radio, use the simulator: --radio sim")
        cfg.radio, cfg.radio_args = found[0].key, found[0].args
        print(f"Using {found[0].name}  (--radio {cfg.radio} --radio-args \"{cfg.radio_args}\")", flush=True)
    return BACKENDS[cfg.radio](cfg, stats)
