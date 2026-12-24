"""Waveform profiles: the trade-off between voice quality and range.

Every profile uses the same frame structure (see modem.py):

    [32-symbol sync word][rate-1/2 K=7 coded data][pad]   repeated every frame_ms

Lowering the bit rate lowers the symbol rate. That narrows the occupied bandwidth,
lets in less noise and so improves sensitivity:

    sensitivity gain (dB) = 10*log10(Rs_old / Rs_new)

All symbol rates divide RF_RATE exactly, so the TX pulse shaper works at an
integer number of samples per symbol and a USRP can produce RF_RATE
exactly on every model (B2xx auto clock, N2xx 100 MHz, X3xx 200 MHz).
"""

from dataclasses import dataclass

AUDIO_RATE = 16_000      # Hz, mic / speaker sample rate
RF_RATE = 200_000        # complex samples/s exchanged with the radio backend
RX_SPS = 8               # samples/symbol inside the RX synchroniser (room for band edges + offset)
ALPHA = 0.25             # root-raised-cosine roll-off
SYNC_SYMS = 32           # QPSK symbols in each frame's sync word
HDR_BYTES = 2            # 16-bit sequence number
CRC_BYTES = 2            # CRC-16/CCITT
TAIL_BITS = 6            # K=7 encoder termination


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    summary: str
    codec: str            # "opus" or "codec2"
    codec_rate: int       # voice codec bit rate, bit/s
    frame_ms: int         # voice frame period (one radio frame per voice frame)
    payload_bytes: int    # codec bytes per radio frame
    symbol_rate: int      # QPSK symbols/s on air

    # ---- derived quantities -------------------------------------------------
    @property
    def info_bits(self) -> int:
        return 8 * (HDR_BYTES + self.payload_bytes + CRC_BYTES)

    @property
    def coded_bits(self) -> int:
        return 2 * (self.info_bits + TAIL_BITS)

    @property
    def data_syms(self) -> int:
        return self.coded_bits // 2

    @property
    def frame_syms(self) -> int:
        return self.symbol_rate * self.frame_ms // 1000

    @property
    def pad_syms(self) -> int:
        return self.frame_syms - SYNC_SYMS - self.data_syms

    @property
    def frames_per_s(self) -> float:
        return 1000.0 / self.frame_ms

    @property
    def audio_frame(self) -> int:
        return AUDIO_RATE * self.frame_ms // 1000

    @property
    def tx_sps(self) -> int:
        return RF_RATE // self.symbol_rate

    @property
    def rx_rate(self) -> int:
        return self.symbol_rate * RX_SPS

    @property
    def gross_bitrate(self) -> int:
        return 2 * self.symbol_rate

    @property
    def occupied_bw(self) -> float:
        return self.symbol_rate * (1 + ALPHA)

    @property
    def efficiency(self) -> float:
        """Fraction of on-air bits that carry voice codec bits."""
        return 8 * self.payload_bytes / (self.gross_bitrate * self.frame_ms / 1000)

    def check(self) -> None:
        assert self.pad_syms >= 0, f"{self.key}: frame does not fit"
        assert RF_RATE % self.symbol_rate == 0, f"{self.key}: Rs must divide RF_RATE"
        assert self.codec_rate * self.frame_ms // 8000 == self.payload_bytes, self.key


PROFILES = {
    p.key: p
    for p in (
        Profile("hd", "HD Voice", "Opus 16 kb/s wideband: best audio, shortest range",
                "opus", 16000, 20, 40, 20000),
        Profile("std", "Standard", "Opus 10 kb/s wideband: good audio, +2 dB over HD",
                "opus", 10000, 40, 50, 12500),
        Profile("lr", "Long Range", "Opus 6 kb/s: clear speech, +4 dB over HD",
                "opus", 6000, 40, 30, 8000),
        Profile("c2_3200", "Codec2 3200", "Codec2 3.2 kb/s: +6 dB over HD",
                "codec2", 3200, 40, 16, 5000),
        Profile("c2_1600", "Codec2 1600 (max range)", "Codec2 1.6 kb/s: +7 dB over HD",
                "codec2", 1600, 40, 8, 4000),
    )
}

for _p in PROFILES.values():
    _p.check()

DEFAULT_PROFILE = "std"
