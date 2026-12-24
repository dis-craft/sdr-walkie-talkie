"""Frame building, QPSK mapping, pulse shaping and symbol-level frame sync.

TX:  seq|payload -> +CRC16 -> conv K=7 r1/2 -> interleave -> whiten -> Gray QPSK
     -> [SYNC | data | pad] -> RRC pulse shaping
RX:  symbols (after timing + carrier recovery) -> sync-word correlation
     -> phase/amplitude correction from the sync word (resolves the 4-fold
        QPSK phase ambiguity, so no differential coding is needed)
     -> soft values -> de-whiten -> de-interleave -> soft Viterbi -> CRC16
"""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from . import fec
from .profiles import ALPHA, SYNC_SYMS, Profile

SQRT_HALF = np.float32(np.sqrt(0.5))

# 32-symbol QPSK sync word, chosen for low aperiodic autocorrelation
# (peak sidelobe 4.1 / 32 = -17.8 dB).
_SYNC_IDX = np.array([int(c) for c in "31223132022221003213230012013122"])
SYNC = np.exp(1j * (np.pi / 4 + np.pi / 2 * _SYNC_IDX)).astype(np.complex64)


def bits_to_qpsk(bits: np.ndarray) -> np.ndarray:
    """Gray QPSK: bit pair (b0, b1) -> ((1-2*b0) + j(1-2*b1)) / sqrt(2)."""
    b = np.asarray(bits, dtype=np.float32).reshape(-1, 2)
    return ((1 - 2 * b[:, 0]) + 1j * (1 - 2 * b[:, 1])).astype(np.complex64) * SQRT_HALF


def qpsk_soft(sym: np.ndarray) -> np.ndarray:
    out = np.empty(2 * len(sym), dtype=np.float32)
    out[0::2] = sym.real
    out[1::2] = sym.imag
    return out


def rrc_taps(sps: int, span: int = 10, alpha: float = ALPHA) -> np.ndarray:
    """Root-raised-cosine taps (span symbols, span*sps+1 taps), sum(h^2) = sps."""
    t = (np.arange(span * sps + 1) - span * sps / 2) / sps
    h = np.empty_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-9:
            h[i] = 1 - alpha + 4 * alpha / np.pi
        elif abs(abs(ti) - 1 / (4 * alpha)) < 1e-9:
            h[i] = alpha / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * alpha))
                                         + (1 - 2 / np.pi) * np.cos(np.pi / (4 * alpha)))
        else:
            h[i] = (np.sin(np.pi * ti * (1 - alpha)) + 4 * alpha * ti * np.cos(np.pi * ti * (1 + alpha))) / (
                np.pi * ti * (1 - (4 * alpha * ti) ** 2))
    return (h * np.sqrt(sps / np.sum(h ** 2))).astype(np.float32)


class PulseShaper:
    """Stateful polyphase RRC interpolator: symbols -> samples at sps.

    Output RMS is 1.0 for unit-energy random symbols.
    """

    def __init__(self, sps: int, span: int = 10):
        self.sps, self.span = sps, span
        h = rrc_taps(sps, span)
        hp = np.zeros((span + 1) * sps, dtype=np.float32)
        hp[: len(h)] = h
        self.H = hp.reshape(span + 1, sps)          # H[k, p] = h[k*sps + p]
        self.hist = np.zeros(span, dtype=np.complex64)

    def reset(self):
        self.hist[:] = 0

    def __call__(self, syms: np.ndarray) -> np.ndarray:
        x = np.concatenate((self.hist, np.asarray(syms, dtype=np.complex64)))
        X = sliding_window_view(x, self.span + 1)[:, ::-1]   # rows: x[n], x[n-1], ...
        self.hist = x[-self.span:].copy()
        return (X @ self.H).astype(np.complex64).reshape(-1)

    def flush_syms(self) -> int:
        """Number of zero symbols needed to push the filter tail out."""
        return self.span


class FrameCodec:
    """Builds and decodes one radio frame for a given profile."""

    def __init__(self, profile: Profile):
        self.p = profile
        n = profile.coded_bits
        self.perm = fec.interleaver_perm(n)
        self.pn = fec.whitening(n)
        self.pn_sign = (1.0 - 2.0 * self.pn).astype(np.float32)
        k = np.arange(profile.pad_syms)
        self.pad = np.exp(1j * (np.pi / 4 + np.pi / 2 * ((k * 7 + 3) % 4))).astype(np.complex64)

    def _layers(self, seq: int, payload: bytes):
        body = (seq & 0xFFFF).to_bytes(2, "big") + payload
        crc = fec.crc16(body).to_bytes(2, "big")
        info = np.unpackbits(np.frombuffer(body + crc, dtype=np.uint8))
        coded = fec.conv_encode(info)
        tx_bits = coded[self.perm] ^ self.pn
        return body + crc, info, coded, tx_bits

    def encode(self, seq: int, payload: bytes):
        """Returns (frame_symbols, layers) where layers is for visualisation."""
        assert len(payload) == self.p.payload_bytes
        packet, info, coded, tx_bits = self._layers(seq, payload)
        data = bits_to_qpsk(tx_bits)
        syms = np.concatenate((SYNC, data, self.pad))
        layers = {"seq": seq & 0xFFFF, "packet": packet, "info_bits": info,
                  "coded_bits": coded, "tx_bits": tx_bits, "symbols": syms}
        return syms, layers

    def decode(self, data_syms: np.ndarray):
        """data_syms: phase/amplitude corrected data symbols (len data_syms).

        Returns dict with ok, seq, payload, pre_fec_errors and visual layers.
        """
        soft = qpsk_soft(data_syms) * self.pn_sign
        coded_soft = np.empty_like(soft)
        coded_soft[self.perm] = soft
        bits, metric = fec.viterbi_decode(coded_soft)
        raw = np.packbits(bits).tobytes()
        body, crc = raw[:-2], raw[-2:]
        ok = fec.crc16(body).to_bytes(2, "big") == crc
        res = {"ok": ok, "metric": metric, "rx_bits": (qpsk_soft(data_syms) < 0).astype(np.uint8)}
        if ok:
            res["seq"] = int.from_bytes(body[:2], "big")
            res["payload"] = body[2:]
            _, _, _, tx_bits = self._layers(res["seq"], res["payload"])
            res["error_mask"] = (res["rx_bits"] != tx_bits)
            res["pre_fec_errors"] = int(np.count_nonzero(res["error_mask"]))
        return res


class Deframer:
    """Finds frames in a stream of recovered QPSK symbols and decodes them."""

    def __init__(self, profile: Profile, threshold: float = 0.6, track_window: int = 64):
        self.p = profile
        self.codec = FrameCodec(profile)
        self.threshold = threshold
        self.track_window = track_window
        self.last_resid_hz = 0.0
        # frequency hypotheses (cycles/symbol) tried while searching; the
        # non-coherent sync metric tolerates about +/-0.03 around each one
        self.hyps = [0.0, 0.05, -0.05, 0.1, -0.1]
        self.fll_jumped = False     # set by the GNU Radio block after it re-tunes the FLL
        self.sync_events = 0
        self.reset()

    def reset(self):
        """Forget the current over and search again."""
        self.h = 0.0
        self.skip = 0
        self.buf = np.zeros(0, dtype=np.complex64)
        self.tracking = False
        self.misses = 0

    def _rho(self, buf: np.ndarray):
        """Sync metric per position, in [0, 1].

        Non-coherent over 4 sub-blocks of 8 symbols, so the sync word is still
        found with a residual frequency error of up to ~0.03 cycles/symbol.
        The coherent sum c gives the phase anchor.
        """
        e = np.convolve(np.abs(buf) ** 2, np.ones(SYNC_SYMS), "valid")
        n = len(e)
        parts = [np.correlate(buf[8 * b:], SYNC[8 * b:8 * b + 8], "valid")[:n] for b in range(4)]
        c = sum(parts)
        rho = sum(np.abs(q) for q in parts) / np.sqrt(np.maximum(e, 1e-20) * SYNC_SYMS)
        return c, rho

    def _track_phase(self, seg: np.ndarray) -> np.ndarray:
        """Feed-forward carrier phase tracking (Viterbi & Viterbi, 4th power).

        seg is already de-rotated by the sync-word phase, so the residual starts
        near 0. Raising to the 4th power strips the QPSK data (45 deg points map
        to -1). A moving average smooths it, and unwrapping with period pi/2,
        anchored at the sync word, follows residual frequency error across the
        frame without the cycle slips a Costas loop suffers at low SNR. The window
        is long (64 symbols) because short windows cycle-slip below about 5 dB Es/N0.
        """
        w = self.track_window
        if w <= 1 or len(seg) < 2 * w:
            return seg
        z = -(np.abs(seg) ** 2) * np.exp(4j * np.angle(seg))   # |r|^2 weighting resists noise outliers
        # 1) residual frequency over the whole frame: peak of the zero-padded FFT
        #    of the 4th-power signal (near-ML), refined by parabolic interpolation.
        #    Search limited to |f| < 0.03 cycles/symbol (the FLL removes the rest).
        nfft = 4096
        Z = np.abs(np.fft.fft(z, nfft))
        lim = int(4 * 0.03 * nfft)
        idx = np.r_[0:lim, nfft - lim:nfft]
        kpk = int(idx[np.argmax(Z[idx])])
        a_, b_, c_ = Z[(kpk - 1) % nfft], Z[kpk], Z[(kpk + 1) % nfft]
        frac = 0.5 * (a_ - c_) / (a_ - 2 * b_ + c_ + 1e-20)
        f4 = ((kpk + frac + nfft / 2) % nfft - nfft / 2) / nfft     # cycles/symbol of z
        dphi = 2 * np.pi * f4 / 4
        k = np.arange(len(seg)) - SYNC_SYMS / 2                 # anchor at the sync centre
        ramp = np.exp(-1j * dphi * k).astype(np.complex64)
        seg = seg * ramp
        z = z * ramp ** 4
        self.last_resid_hz = dphi / (2 * np.pi) * self.p.symbol_rate
        # 2) remaining slow phase wander: centred moving average, unwrapped
        avg = np.convolve(z, np.ones(w), "same")
        phi = np.unwrap(np.concatenate(([0.0], np.angle(avg)))) [1:] / 4.0
        return seg * np.exp(-1j * phi).astype(np.complex64)

    def _decode_at(self, k: int, c: complex, rho: float):
        p = self.p
        a = np.abs(c) / SYNC_SYMS
        rot = np.conj(c) / (np.abs(c) * a + 1e-20)                # undo phase and gain
        L = SYNC_SYMS + p.data_syms
        seg = self.buf[k:k + L] * rot
        if self.h:
            # same absolute-index rotation that was applied when c was computed
            seg = seg * np.exp(-2j * np.pi * self.h * (k + np.arange(L))).astype(np.complex64)
        seg = self._track_phase(seg)
        sync = seg[:SYNC_SYMS]
        noise = float(np.mean(np.abs(sync - SYNC) ** 2))
        data = seg[SYNC_SYMS:]
        res = self.codec.decode(data)
        res["freq_hz"] = self.h * p.symbol_rate + self.last_resid_hz   # carrier error seen here
        res.update(rho=float(rho), esn0_db=float(10 * np.log10(1.0 / max(noise, 1e-6))),
                   phase_deg=float(np.degrees(np.angle(c))), data_syms=data)
        return res

    def _advance(self, idx: int):
        """Drop idx symbols, even if that is more than the buffer holds."""
        if idx > len(self.buf):
            self.skip = idx - len(self.buf)
            self.buf = self.buf[:0]
        else:
            self.buf = self.buf[idx:]

    def push(self, syms: np.ndarray):
        """Feed symbols; returns a list of decode results (ok or failed)."""
        syms = np.asarray(syms, dtype=np.complex64)
        if self.skip:                         # finish a skip that ran past the old buffer end
            d = min(self.skip, len(syms))
            syms, self.skip = syms[d:], self.skip - d
        self.buf = np.concatenate((self.buf, syms))
        p, out = self.p, []
        need = SYNC_SYMS + p.data_syms
        while True:
            n = len(self.buf)
            if n < need + 4:
                break
            if self.tracking and self.h:
                c, rho = self._rho(self.buf * np.exp(-2j * np.pi * self.h * np.arange(n)).astype(np.complex64))
            else:
                c, rho = self._rho(self.buf)
            if self.tracking:
                # next sync expected at index 2 (+/- 2 symbols of timing slip)
                k = int(np.argmax(rho[:5]))
                thr = 0.6 * self.threshold
            else:
                # search: also try a few carrier-offset hypotheses (data-aided acquisition)
                best = None
                for h in self.hyps:
                    if h:
                        rot = np.exp(-2j * np.pi * h * np.arange(n)).astype(np.complex64)
                        ch, rh = self._rho(self.buf * rot)
                    else:
                        ch, rh = c, rho
                    cand = np.nonzero(rh > self.threshold)[0]
                    if len(cand) and (best is None or cand[0] < best[0] - 2 or
                                      (abs(cand[0] - best[0]) <= 2 and rh[cand[0]] > best[3][best[0]])):
                        best = (int(cand[0]), h, ch, rh)
                if best is None:
                    self.buf = self.buf[len(rho):]        # keep the last SYNC_SYMS-1
                    break
                k0, self.h, c, rho = best
                if k0 + need + 3 > n:
                    self.buf = self.buf[k0:]
                    break
                k = k0 + int(np.argmax(rho[k0:k0 + 4]))
                thr = self.threshold
            if k + need > n:
                self.buf = self.buf[k:]
                break
            if rho[k] >= thr:
                self.sync_events += 1
                res = self._decode_at(k, c[k], rho[k])
                out.append(res)
            else:
                res = {"ok": False}
            if res["ok"]:
                self.tracking, self.misses = True, 0
                self.h = 0.0 if self.fll_jumped else self.h
                self._advance(k + p.frame_syms - 2)   # land 2 symbols before next sync
            elif self.tracking:
                self.misses += 1
                if self.misses >= 3:
                    self.tracking = False
                    self.h = 0.0
                    self.buf = self.buf[k + 1:]
                else:
                    self._advance(k + p.frame_syms - 2)
            else:
                self.buf = self.buf[k + 1:]
        return out

