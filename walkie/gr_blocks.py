"""GNU Radio Python blocks that wrap the numpy modem/codec core."""

import os
import time
from collections import deque

import numpy as np
import pmt
from gnuradio import gr

from . import txrxlog
from .codecs import make_codec
from .jitter import JitterBuffer
from .modem import Deframer, FrameCodec, PulseShaper
from .profiles import AUDIO_RATE, RF_RATE, Profile
from .stats import Stats

SOB, EOB, TRUE = pmt.intern("tx_sob"), pmt.intern("tx_eob"), pmt.PMT_T


def _dbfs(power: float) -> float:
    return 10 * np.log10(max(power, 1e-12))


class VoiceTx(gr.basic_block):
    """Audio (float, 16 kHz) in -> RRC-shaped QPSK (complex, RF_RATE) out.

    PTT pressed : [preamble][frame][frame]... each frame = one codec frame.
    PTT released: tail flush, then
                  burst mode (USRP): no samples at all, tx_sob/tx_eob tags
                  frame the burst so the USRP switches its PA and T/R
                  switch off between overs (fixes the carrier leak).
                  fill mode (Pluto and other radios that always want samples):
                  zeros, just enough to keep FILL_S queued. The radio's clock
                  sets the pace, so the delay cannot build up from over to over.
                  Speech is queued at once: it is the reserve that bridges the
                  moments when Python gets no CPU time.
                  neither (simulation): zeros at the pace of the audio, so the
                  channel simulator keeps producing noise.
    """

    FILL_S = 0.04

    def __init__(self, profile: Profile, stats: Stats, burst_mode: bool,
                 opus_fec: bool = True, preamble_ms: int = 80, level: float = 0.4, fill=None):
        gr.basic_block.__init__(self, name="voice_tx", in_sig=[np.float32], out_sig=[np.complex64])
        self.p, self.stats, self.burst_mode = profile, stats, burst_mode
        self.fill = fill        # fill mode: a function that returns how many samples the radio has taken
        self.codec = make_codec(profile, inband_fec=opus_fec)
        self.fc = FrameCodec(profile)
        self.shaper = PulseShaper(profile.tx_sps)
        self.preamble_ms, self.level = preamble_ms, level
        self.ptt = False
        self.in_burst = False
        self.seq = int.from_bytes(os.urandom(2), "big")     # random, so receivers can tell radios apart
        self.sent = deque(maxlen=100)        # latest (seq, payload)
        self.air_end = 0.0                   # when the queued samples will all have been sent
        self.hang = 0.0                      # delay through the radio, added to that (seconds)
        self.keyer, self.keyed = None, False  # keyer(on) switches the transmitter
        self.audio = np.zeros(0, np.float32)
        self.pending = np.zeros(0, np.complex64)
        self.tags = []          # [index into pending, key]
        self.burst_t0 = None
        self.set_tag_propagation_policy(gr.TPP_DONT)

    def forecast(self, noutput_items, ninputs):
        # with samples still queued we can produce without new audio
        return [0 if len(self.pending) or (self.fill and not self.in_burst) else 1] * ninputs

    def set_ptt(self, on: bool):
        self.ptt = bool(on)

    def on_air(self) -> bool:
        """True from pressing PTT until the last sample has left the antenna."""
        return self.ptt or self.in_burst or time.time() < self.air_end + self.hang

    def is_own(self, seq: int, payload: bytes) -> bool:
        return (seq, payload) in self.sent

    def _key(self, on: bool):
        if self.keyer and on != self.keyed:
            self.keyed = on
            self.keyer(on)

    def _emit(self, samples, sob=False, eob=False):
        if sob:
            self.tags.append([len(self.pending), SOB])
        self.pending = np.concatenate((self.pending, samples.astype(np.complex64)))
        if eob:
            self.tags.append([len(self.pending) - 1, EOB])
        if self.in_burst:
            self.air_end = max(self.air_end, time.time()) + len(samples) / RF_RATE

    def _frame(self, pcm):
        p, st = self.p, self.stats
        st.set(mic_rms_dbfs=_dbfs(float(np.mean(pcm ** 2))), mic_peak=float(np.max(np.abs(pcm))))
        if self.ptt:
            if not self.in_burst:
                self.in_burst, self.burst_t0 = True, time.time()
                self._key(True)
                self.shaper.reset()
                n = max(2, int(self.preamble_ms * p.symbol_rate / 1000) // 2 * 2)
                pre = np.tile(np.array([1 + 1j, -1 - 1j], np.complex64) * np.float32(np.sqrt(0.5)), n // 2)
                self._emit(self.shaper(pre) * self.level, sob=self.burst_mode)
                st.add("tx_bursts")
                self.over_frames = 0
                txrxlog.event("TX", "START", over=st.get("tx_bursts"), profile=p.key, seq=self.seq)
            payload = self.codec.encode(pcm)
            syms, layers = self.fc.encode(self.seq, payload)
            self.over_frames += 1
            txrxlog.detail("TX", "FRAME", seq=self.seq, bytes=len(payload), mic_dbfs=_dbfs(float(np.mean(pcm ** 2))))
            self.sent.append((self.seq, payload))
            self.seq = (self.seq + 1) & 0xFFFF
            out = self.shaper(syms) * self.level
            self._emit(out)
            st.set(tx_layers=layers, tx_seq=self.seq, tx_on=True,
                   tx_frame_dbfs=_dbfs(float(np.mean(np.abs(out) ** 2))),
                   tx_frame_peak=float(np.max(np.abs(out))), tx_burst_s=time.time() - self.burst_t0)
            st.add("tx_frames")
        else:
            if self.in_burst:
                tail = self.shaper(np.zeros(self.shaper.flush_syms(), np.complex64)) * self.level
                self._emit(tail, eob=self.burst_mode)
                self.in_burst = False
                self._log_end()
            elif not (self.burst_mode or self.fill):
                self._emit(np.zeros(p.frame_syms * p.tx_sps, np.complex64))
            if not self.on_air():
                self._key(False)
            st.set(tx_on=False)

    def _log_end(self):
        txrxlog.event("TX", "END", over=self.stats.get("tx_bursts"), frames=self.over_frames,
                      seconds=time.time() - self.burst_t0)

    def stop(self):
        if self.in_burst:
            self.in_burst = False
            self._log_end()
        return True

    def general_work(self, input_items, output_items):
        x = input_items[0]
        if len(x):
            self.audio = np.concatenate((self.audio, x))
            self.consume(0, len(x))
        F = self.p.audio_frame
        while len(self.audio) >= F:
            self._frame(self.audio[:F])
            self.audio = self.audio[F:]
        if len(self.pending) > 2 * self.p.tx_sps * self.p.symbol_rate:   # >2 s queued: radio stalled
            cut = len(self.pending) - self.p.frame_syms * self.p.tx_sps
            self.pending = self.pending[cut:]
            self.tags = [[max(i - cut, 0), key] for i, key in self.tags]    # a lost tx_eob would leave the PA on
            self.stats.add("tx_audio_drops")
        out = output_items[0]
        n = min(len(out), len(self.pending))
        if n == 0:
            if self.fill and not self.in_burst:
                want = int(self.FILL_S * RF_RATE - (self.nitems_written(0) - self.fill()))
                if want < 0.01 * RF_RATE:
                    time.sleep(0.01)
                    return 0
                out[:want] = 0
                return min(want, len(out))
            return 0
        out[:n] = self.pending[:n]
        self.pending = self.pending[n:]
        base = self.nitems_written(0)
        keep = []
        for t in self.tags:
            if t[0] < n:
                self.add_item_tag(0, base + t[0], t[1], TRUE)
            else:
                keep.append([t[0] - n, t[1]])
        self.tags = keep
        return n


class VoiceRx(gr.sync_block):
    """Recovered QPSK symbols in -> frames into the jitter buffer (sink)."""

    FLL_WIDE, FLL_TUNED, FLL_NARROW = 0.012, 0.004, 0.004   # loop bandwidth in acquire, tuned and track
    HOLD_S = 8.0                          # remember the last lock this long between overs

    def __init__(self, profile: Profile, stats: Stats, jb: JitterBuffer, threshold: float = 0.6, fll=None, front=None):
        gr.sync_block.__init__(self, name="voice_rx", in_sig=[np.complex64], out_sig=None)
        self.p, self.stats, self.jb = profile, stats, jb
        self.deframer = Deframer(profile, threshold)
        self.last_seq = None
        self.win = deque(maxlen=50)          # (ok, lost, bit_errors, coded_bits)
        self.deaf = lambda: False            # half duplex: True while our own signal is on the air
        self.is_own = lambda seq, payload: False
        self.front = front                   # receiver.RxChain, when there is a tunable front end
        self.fll = front.fll if front else fll
        self.fll_state = "acquire"
        self.locked_freq = None
        self.t = 0.0                         # seconds of signal received
        self.last_ok = self.last_sync = 0.0
        self.over = None                     # running totals of the over being received
        if self.fll is not None:
            self.fll.set_loop_bandwidth(self.FLL_WIDE)
            stats.set(fll_mode="acquire (wide)")

    def _state(self, name: str, text: str, **kw):
        self.fll_state = name
        self.stats.set(fll_mode=text)
        txrxlog.event("RX", "FLL", state=name, **kw)

    def _gear(self, locked: bool, freq_hz: float = None):
        """Frequency-lock state machine.

        acquire: wide FLL loop, fast pull-in.
        tuned:   the carrier finder measured the preamble and centred the tuner on it.
        track:   on the first sync, jump the FLL by the carrier error the
                 deframer measured, then use a narrow loop (low jitter).
        hold:    signal gone (between overs): keep the FLL frozen on the last
                 locked frequency, so the next over locks instantly. After
                 HOLD_S without any signal, go back to acquire.

        On a noisy channel, chance sync matches keep arriving between overs, so
        the FLL normally stays in track there. Leaving track on CRC failures
        instead was tried and lost more frames at the start of the next over.
        """
        if self.fll is None:
            return
        if locked and freq_hz is not None:
            if self.fll_state != "track":
                f = self.fll.get_frequency() - 2 * np.pi * freq_hz / self.p.rx_rate
                self.fll.set_frequency(f)
                self.fll.set_loop_bandwidth(self.FLL_NARROW)
                self.deframer.fll_jumped = True
                self.stats.set(fll_jump_hz=freq_hz)
                self._state("track", "track (narrow)", jump_hz=float(freq_hz))
            self.locked_freq = self.fll.get_frequency()
        elif not locked:
            if self.fll_state in ("track", "tuned") and self.locked_freq is not None:
                self._state("hold", "hold (last lock)")
            if self.fll_state == "hold":
                if self.t - self.last_sync > self.HOLD_S:
                    self.fll.set_loop_bandwidth(self.FLL_WIDE)
                    self.deframer.fll_jumped = False
                    self._state("acquire", "acquire (wide)")
                else:
                    self.fll.set_frequency(self.locked_freq)   # frozen while nobody talks

    def receiving(self) -> bool:
        """In the middle of an over."""
        return self.last_ok > 0 and self.t - self.last_ok < 2 * self.p.frame_ms / 1000

    def retune(self, hz: float):
        """The carrier finder saw a preamble hz away from the channel centre."""
        if self.receiving():
            return
        here = self.front.tuned_hz - self.fll.get_frequency() * self.p.rx_rate / (2 * np.pi)
        if self.fll_state != "acquire" and abs(hz - here) < 0.01 * self.p.symbol_rate:
            return
        self.front.tune(hz)
        self.fll.set_frequency(0.0)
        self.fll.set_loop_bandwidth(self.FLL_TUNED)
        self.locked_freq, self.last_sync = 0.0, self.t
        self._state("tuned", "tuned to preamble", offset_hz=float(hz))

    def set_threshold(self, t: float):
        self.deframer.threshold = float(t)

    def _log_frame(self, r, lost):
        jbs = self.jb.stats
        if self.over is None:
            lost = 0                         # numbering before this over says nothing about it
            self.over = dict(frames=0, lost=0, err=0, esn0=0.0, jb=dict(jbs))
            txrxlog.event("RX", "START", seq=r["seq"], esn0=r["esn0_db"], offset_hz=float(r["freq_hz"]))
        o = self.over
        o["frames"] += 1
        o["lost"] += lost
        o["err"] += r["pre_fec_errors"]
        o["esn0"] += r["esn0_db"]
        if lost:
            txrxlog.event("RX", "LOST", frames=lost, before_seq=r["seq"])
        txrxlog.detail("RX", "FRAME", seq=r["seq"], esn0=r["esn0_db"], biterr=r["pre_fec_errors"],
                       bits=self.p.coded_bits, rho=r["rho"], offset_hz=float(r["freq_hz"]), jb=len(self.jb.buf))

    def _log_end(self):
        o, self.over = self.over, None
        d = {k: self.jb.stats[k] - o["jb"][k] for k in ("plc", "fec", "late", "dropped")}
        txrxlog.event("RX", "END", frames=o["frames"], lost=o["lost"], esn0=o["esn0"] / o["frames"],
                      raw_ber_pct=100 * o["err"] / (o["frames"] * self.p.coded_bits),
                      concealed=d["plc"], rebuilt=d["fec"], late=d["late"], skipped=d["dropped"])

    def stop(self):
        if self.over:
            self._log_end()
        return True

    def work(self, input_items, output_items):
        # When running late a call can hold several frames. Go through it in
        # pieces, so each frame reaches the jitter buffer as soon as it is decoded.
        x, step = input_items[0], max(64, self.p.frame_syms // 4)
        for i in range(0, len(x), step):
            self._receive(x[i:i + step])
        return len(x)

    def _receive(self, syms):
        st = self.stats
        dt = len(syms) / self.p.symbol_rate
        self.t += dt
        if self.deaf():
            self.deframer.reset()
            if self.fll is not None:              # do not follow our own signal: stay where the others are
                self.fll.set_frequency(self.locked_freq or 0.0)
            self.last_sync += dt
            syms = syms[:0]
        for r in self.deframer.push(syms):
            if r["ok"] and self.is_own(r["seq"], r["payload"]):
                continue                          # our own signal, delayed by a busy computer
            st.set(rx_rho=r.get("rho", 0.0))
            self.last_sync = self.t               # sync word seen: carrier is close enough
            if "freq_hz" in r and (r["ok"] or r.get("esn0_db", -9) > 3):
                self._gear(True, r["freq_hz"])
            if not r["ok"]:
                st.add("rx_crc_fail")
                if "rho" in r:
                    txrxlog.detail("RX", "BADCRC", rho=r["rho"], esn0=r["esn0_db"])
                self.win.append((0, 1, 0, 0))
                continue
            lost = 0
            if self.last_seq is not None:
                gap = (r["seq"] - self.last_seq - 1) & 0xFFFF
                lost = gap if gap < 64 else 0
            self.last_seq = r["seq"]
            self._log_frame(r, lost)
            self.win.append((1, lost, r["pre_fec_errors"], self.p.coded_bits))
            ok = sum(w[0] for w in self.win)
            lost_w = sum(w[1] for w in self.win)
            bits = sum(w[3] for w in self.win)
            st.add("rx_frames")
            st.set(rx_esn0_db=r["esn0_db"], rx_phase_deg=r["phase_deg"], rx_seq=r["seq"],
                   rx_layers=r, rx_last_ok=time.time(),
                   rx_ber=sum(w[2] for w in self.win) / max(bits, 1),
                   rx_fer=lost_w / max(ok + lost_w, 1))
            self.last_ok = self.t
            st.set(rx_resid_hz=getattr(self.deframer, "last_resid_hz", 0.0))
            self.jb.push(r["seq"], r["payload"])
        gone = 0.5 + 3 * self.p.frame_ms / 1000
        if self.t - self.last_sync > gone:
            self._gear(False)
        if self.over and self.t - self.last_ok > gone:
            self._log_end()


class AudioPlayout(gr.sync_block):
    """Source of decoded audio, paced by the audio sink (speaker clock).

    Port 0 -> speaker (kept to a small buffer for low latency).
    Port 1 -> displays (Qt sinks may enlarge that buffer without adding delay).
    """

    def __init__(self, profile: Profile, stats: Stats, jb: JitterBuffer):
        gr.sync_block.__init__(self, name="audio_playout", in_sig=None, out_sig=[np.float32, np.float32])
        self.p, self.stats, self.jb = profile, stats, jb
        self.codec = make_codec(profile)
        self.q = np.zeros(0, np.float32)
        self.volume = 1.0

    def _next(self):
        F = self.p.audio_frame
        kind, payload = self.jb.pop()
        if kind == "voice":
            pcm = self.codec.decode(payload)
        elif kind == "fec":
            pcm = self.codec.decode_fec(payload)
            if pcm is None:
                pcm = self.codec.conceal()
        elif kind == "plc":
            pcm = self.codec.conceal()
        else:
            pcm = np.zeros(F, np.float32)
        if len(pcm) != F:
            pcm = np.resize(pcm, F)
        self.stats.set(play_state=kind, jb_depth=len(self.jb.buf), jb_stats=dict(self.jb.stats),
                       rx_audio_rms_dbfs=_dbfs(float(np.mean(pcm ** 2))))
        return pcm * self.volume

    def work(self, input_items, output_items):
        out = output_items[0]
        while len(self.q) < len(out):
            self.q = np.concatenate((self.q, self._next()))
        out[:] = self.q[:len(out)]
        output_items[1][:len(out)] = out
        self.q = self.q[len(out):]
        return len(out)


class RFProbe(gr.sync_block):
    """Measures RMS/peak power and the 99 % occupied bandwidth of a complex stream."""

    def __init__(self, stats: Stats, prefix: str, rate: float, nfft: int = 1024):
        gr.sync_block.__init__(self, name=f"rf_probe_{prefix}", in_sig=[np.complex64], out_sig=None)
        self.stats, self.prefix, self.rate, self.nfft = stats, prefix, rate, nfft
        self.win = np.hanning(nfft).astype(np.float32)
        self.psd = None
        self.acc, self.n = 0.0, 0
        self.peak = 0.0
        self.last = self.last_fft = time.time()

    def work(self, input_items, output_items):
        x = input_items[0]
        power = x.real ** 2 + x.imag ** 2
        self.acc += float(np.sum(power))
        self.n += len(x)
        if len(x):
            self.peak = max(self.peak, float(np.max(power)) ** 0.5)
        if len(x) >= self.nfft and time.time() - self.last_fft > 0.04:     # 25 spectra/s are plenty
            self.last_fft = time.time()
            seg = x[-self.nfft:] * self.win
            s = np.abs(np.fft.fftshift(np.fft.fft(seg))) ** 2
            self.psd = s if self.psd is None else 0.8 * self.psd + 0.2 * s
        now = time.time()
        if now - self.last > 0.2 and self.n:
            pw = self.acc / self.n
            d = {f"{self.prefix}_rms_dbfs": _dbfs(pw), f"{self.prefix}_peak": self.peak}
            if self.psd is not None:
                c = np.cumsum(self.psd) / max(np.sum(self.psd), 1e-20)
                lo, hi = np.searchsorted(c, 0.005), np.searchsorted(c, 0.995)
                d[f"{self.prefix}_obw_hz"] = (hi - lo) * self.rate / self.nfft
                # white-noise floor over the whole sampled band (median of an
                # exponential distribution = 0.693 x mean)
                d[f"{self.prefix}_floor_dbfs"] = _dbfs(float(np.median(self.psd)) / 0.693 / float(np.sum(self.win ** 2)))
            self.stats.set(**d)
            self.stats.push_hist(f"{self.prefix}_rms_dbfs", d[f"{self.prefix}_rms_dbfs"])
            self.acc, self.n, self.peak, self.last = 0.0, 0, 0.0, now
        return len(x)


class ValueProbe(gr.sync_block):
    """Averages a float stream (e.g. FLL frequency) into a stats key, with scaling and an optional live offset."""

    def __init__(self, stats: Stats, key: str, scale: float = 1.0, plus=lambda: 0.0):
        gr.sync_block.__init__(self, name=f"probe_{key}", in_sig=[np.float32], out_sig=None)
        self.stats, self.key, self.scale, self.plus = stats, key, scale, plus
        self.last = time.time()

    def work(self, input_items, output_items):
        x = input_items[0]
        now = time.time()
        if len(x) and now - self.last > 0.2:
            v = float(np.mean(x[-256:])) * self.scale + self.plus()
            self.stats.set(**{self.key: v})
            self.stats.push_hist(self.key, v)
            self.last = now
        return len(x)


class SnapshotProbe(gr.sync_block):
    """Keeps the most recent N complex samples (for the eye diagram)."""

    def __init__(self, stats: Stats, key: str, n: int = 4096):
        gr.sync_block.__init__(self, name=f"snap_{key}", in_sig=[np.complex64], out_sig=None)
        self.stats, self.key, self.n = stats, key, n
        self.last = time.time()

    def work(self, input_items, output_items):
        x = input_items[0]
        now = time.time()
        if now - self.last > 0.25 and len(x):
            self.stats.set(**{self.key: np.array(x[-self.n:], copy=True)})
            self.last = now
        return len(x)
