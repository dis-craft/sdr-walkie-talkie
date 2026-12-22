"""Channel coding: CRC-16, K=7 rate-1/2 convolutional code, soft Viterbi,
interleaver and whitening. Pure numpy, no GNU Radio dependency.

Convention for soft values: y > 0 means bit 0, y < 0 means bit 1, |y| = confidence.
"""

import binascii

import numpy as np

K = 7
G0 = 0o171
G1 = 0o133
NSTATES = 1 << (K - 1)


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF)."""
    return binascii.crc_hqx(data, 0xFFFF)


def _taps(g: int) -> np.ndarray:
    # bit k of the generator multiplies the input delayed by k
    return np.array([(g >> k) & 1 for k in range(K)], dtype=np.uint8)


_T0, _T1 = _taps(G0), _taps(G1)


def conv_encode(bits: np.ndarray) -> np.ndarray:
    """Terminated rate-1/2 encode: len(out) = 2*(len(bits)+6)."""
    x = np.concatenate((np.asarray(bits, dtype=np.uint8), np.zeros(K - 1, np.uint8)))
    o0 = np.convolve(x, _T0)[: len(x)] & 1
    o1 = np.convolve(x, _T1)[: len(x)] & 1
    out = np.empty(2 * len(x), dtype=np.uint8)
    out[0::2] = o0
    out[1::2] = o1
    return out


def _parity(v: int) -> int:
    return bin(v).count("1") & 1


# Trellis: state = last 6 input bits, newest in bit 0.
# next state ns has input bit b = ns & 1 and predecessors p = (ns >> 1) | (j << 5).
# The sign tables are indexed [j][ns >> 1][b], so one trellis step is a broadcast
# add over the two halves of the metric vector followed by one maximum.
_S0 = np.zeros((2, NSTATES // 2, 2), dtype=np.float32)
_S1 = np.zeros((2, NSTATES // 2, 2), dtype=np.float32)
for _ns in range(NSTATES):
    for _j in range(2):
        _r = (((_ns >> 1) | (_j << 5)) << 1 | (_ns & 1)) & 0x7F
        _S0[_j, _ns >> 1, _ns & 1] = 1 - 2 * _parity(_r & G0)
        _S1[_j, _ns >> 1, _ns & 1] = 1 - 2 * _parity(_r & G1)


def viterbi_decode(soft: np.ndarray):
    """Soft-decision Viterbi for a terminated block.

    soft: float array of length 2*n (coded soft values).
    Returns (bits[n - 6], path_metric). The metric is the correlation of the
    winning path with the input: higher is better.
    """
    y = np.asarray(soft, dtype=np.float32)
    n = len(y) // 2
    y0, y1 = y[0::2], y[1::2]
    bm = _S0[None] * y0[:, None, None, None] + _S1[None] * y1[:, None, None, None]   # (n,2,32,2)
    m = np.full((n + 1, NSTATES), -1e30, dtype=np.float32)     # metric history
    m[0, 0] = 0.0
    cand = np.empty((2, NSTATES // 2, 2), dtype=np.float32)
    c0, c1 = cand
    add, maximum = np.add, np.maximum
    # this loop runs in real time while holding the Python lock: keep it to two numpy calls
    for prev, b, nxt in zip(m[:-1].reshape(n, 2, NSTATES // 2, 1), bm, m[1:].reshape(n, NSTATES // 2, 2)):
        add(prev, b, cand)
        maximum(c0, c1, nxt)
    cands = m[:-1].reshape(n, 2, NSTATES // 2, 1) + bm
    dec = (cands[:, 1] > cands[:, 0]).tobytes()                # one byte per (step, state)
    out = bytearray(n)
    s = 0  # terminated: end in state 0
    for t in range(n - 1, -1, -1):
        out[t] = s & 1
        s = (s >> 1) | (dec[t * NSTATES + s] << 5)
    return np.frombuffer(bytes(out[: n - (K - 1)]), dtype=np.uint8), float(m[n, 0])


def interleaver_perm(n: int) -> np.ndarray:
    """Row-write / column-read block interleaver for any length n.

    Returns perm such that tx = coded[perm]. Adjacent coded bits end up about
    sqrt(n) positions apart on air, so a burst of channel errors is spread
    over the trellis.
    """
    cols = int(np.ceil(np.sqrt(n)))
    rows = int(np.ceil(n / cols))
    grid = np.full(rows * cols, -1, dtype=np.int64)
    grid[:n] = np.arange(n)
    perm = grid.reshape(rows, cols).T.flatten()
    return perm[perm >= 0]


def whitening(n: int, seed: int = 0x1FF) -> np.ndarray:
    """PN9 (x^9 + x^5 + 1) sequence of n bits, used to scramble coded bits."""
    state = seed
    out = np.empty(n, dtype=np.uint8)
    for i in range(n):
        b = ((state >> 8) ^ (state >> 4)) & 1
        out[i] = state & 1
        state = ((state << 1) | b) & 0x1FF
    return out
