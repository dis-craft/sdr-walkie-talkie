"""Voice codecs via ctypes: Opus (libopus) and Codec2 (libcodec2).

Both expose the same interface, working on float32 audio at 16 kHz:
    encode(pcm[audio_frame]) -> bytes[payload_bytes]
    decode(payload) -> pcm[audio_frame]
    conceal() -> pcm            (packet-loss concealment)
    decode_fec(next_payload) -> pcm or None   (recover a lost frame from the next one)
"""

import ctypes
import ctypes.util

import numpy as np

from .profiles import AUDIO_RATE, Profile


def _load(name: str, fallback: str, apt: str):
    path = ctypes.util.find_library(name) or fallback
    try:
        return ctypes.CDLL(path)
    except OSError as exc:
        raise RuntimeError(f"cannot load {name} ({path}); install it: sudo apt install {apt}") from exc


def _to_i16(pcm: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(pcm) * 32767.0, -32768, 32767).astype(np.int16)


class OpusCodec:
    APPLICATION_VOIP = 2048
    SET_BITRATE, SET_VBR, SET_COMPLEXITY = 4002, 4006, 4010
    SET_INBAND_FEC, SET_PACKET_LOSS_PERC, SET_SIGNAL = 4012, 4014, 4024
    SIGNAL_VOICE = 3001

    def __init__(self, profile: Profile, inband_fec: bool = True, loss_perc: int = 10):
        self.p = profile
        self.frame = profile.audio_frame
        self.nbytes = profile.payload_bytes
        lib = self.lib = _load("opus", "libopus.so.0", "libopus0")
        lib.opus_encoder_create.restype = ctypes.c_void_p
        lib.opus_encoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int)]
        lib.opus_decoder_create.restype = ctypes.c_void_p
        lib.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.opus_encode.restype = ctypes.c_int
        lib.opus_encode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int,
                                    ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int]
        lib.opus_decode.restype = ctypes.c_int
        lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int,
                                    ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
        lib.opus_packet_pad.restype = ctypes.c_int
        lib.opus_packet_pad.argtypes = [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int, ctypes.c_int]
        lib.opus_encoder_ctl.restype = ctypes.c_int
        err = ctypes.c_int()
        self.enc = lib.opus_encoder_create(AUDIO_RATE, 1, self.APPLICATION_VOIP, ctypes.byref(err))
        if not self.enc or err.value:
            raise RuntimeError(f"opus_encoder_create failed ({err.value})")
        self.dec = lib.opus_decoder_create(AUDIO_RATE, 1, ctypes.byref(err))
        if not self.dec or err.value:
            raise RuntimeError(f"opus_decoder_create failed ({err.value})")
        for req, val in ((self.SET_BITRATE, profile.codec_rate), (self.SET_VBR, 0),
                         (self.SET_COMPLEXITY, 10), (self.SET_SIGNAL, self.SIGNAL_VOICE),
                         (self.SET_INBAND_FEC, int(inband_fec)),
                         (self.SET_PACKET_LOSS_PERC, loss_perc if inband_fec else 0)):
            rc = lib.opus_encoder_ctl(ctypes.c_void_p(self.enc), ctypes.c_int(req), ctypes.c_int(val))
            if rc != 0:
                raise RuntimeError(f"opus_encoder_ctl({req}) failed ({rc})")
        self._pcm = (ctypes.c_int16 * self.frame)()
        self._out = (ctypes.c_ubyte * 1276)()

    def encode(self, pcm: np.ndarray) -> bytes:
        src = np.ascontiguousarray(_to_i16(pcm))
        n = self.lib.opus_encode(self.enc, src.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
                                 self.frame, self._out, self.nbytes)
        if n < 0:
            raise RuntimeError(f"opus_encode failed ({n})")
        if n < self.nbytes:  # CBR normally gives exactly nbytes; pad legally if not
            if self.lib.opus_packet_pad(self._out, n, self.nbytes) != 0:
                raise RuntimeError("opus_packet_pad failed")
        return bytes(self._out[: self.nbytes])

    def _decode(self, data, fec: int) -> np.ndarray:
        if data is None:
            n = self.lib.opus_decode(self.dec, None, 0, self._pcm, self.frame, 0)
        else:
            buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
            n = self.lib.opus_decode(self.dec, buf, len(data), self._pcm, self.frame, fec)
        if n < 0:
            return np.zeros(self.frame, np.float32)
        return np.ctypeslib.as_array(self._pcm)[:n].astype(np.float32) / 32767.0

    def decode(self, payload: bytes) -> np.ndarray:
        return self._decode(payload, 0)

    def conceal(self) -> np.ndarray:
        return self._decode(None, 0)

    def decode_fec(self, next_payload: bytes):
        return self._decode(next_payload, 1)


class _FirResampler2:
    """Stateful 2x decimator / interpolator for 16 kHz <-> 8 kHz (3.6 kHz cutoff)."""

    def __init__(self, ntaps: int = 63):
        n = np.arange(ntaps) - (ntaps - 1) / 2
        h = 2 * 3600 / AUDIO_RATE * np.sinc(2 * 3600 / AUDIO_RATE * n) * np.hamming(ntaps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hd = np.zeros(ntaps - 1, np.float32)
        self.hi = np.zeros(ntaps - 1, np.float32)

    def down(self, x):
        y = np.convolve(np.concatenate((self.hd, x)), self.h, "valid")
        self.hd = np.concatenate((self.hd, x))[-(len(self.h) - 1):]
        return y[::2]

    def up(self, x):
        z = np.zeros(2 * len(x), np.float32)
        z[::2] = 2 * x
        y = np.convolve(np.concatenate((self.hi, z)), self.h, "valid")
        self.hi = np.concatenate((self.hi, z))[-(len(self.h) - 1):]
        return y.astype(np.float32)


class Codec2Codec:
    MODES = {3200: 0, 2400: 1, 1600: 2, 1400: 3, 1300: 4, 1200: 5}

    def __init__(self, profile: Profile, **_):
        self.p = profile
        lib = self.lib = _load("codec2", "libcodec2.so.1.2", "libcodec2-1.2  (22.04: libcodec2-1.0)")
        lib.codec2_create.restype = ctypes.c_void_p
        lib.codec2_create.argtypes = [ctypes.c_int]
        for f in ("codec2_samples_per_frame", "codec2_bits_per_frame"):
            getattr(lib, f).argtypes = [ctypes.c_void_p]
            getattr(lib, f).restype = ctypes.c_int
        lib.codec2_encode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte),
                                      ctypes.POINTER(ctypes.c_int16)]
        lib.codec2_decode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16),
                                      ctypes.POINTER(ctypes.c_ubyte)]
        self.c2 = lib.codec2_create(self.MODES[profile.codec_rate])
        if not self.c2:
            raise RuntimeError("codec2_create failed")
        self.spf = lib.codec2_samples_per_frame(self.c2)          # at 8 kHz
        self.bpf = (lib.codec2_bits_per_frame(self.c2) + 7) // 8
        self.nsub = profile.payload_bytes // self.bpf
        assert self.nsub * self.spf * 2 == profile.audio_frame, "codec2 framing mismatch"
        self.rs_tx, self.rs_rx = _FirResampler2(), _FirResampler2()
        self.last = np.zeros(profile.audio_frame, np.float32)
        self.lost = 0

    def encode(self, pcm: np.ndarray) -> bytes:
        x8 = _to_i16(self.rs_tx.down(np.asarray(pcm, np.float32)))
        out = bytearray()
        bits = (ctypes.c_ubyte * self.bpf)()
        for i in range(self.nsub):
            seg = np.ascontiguousarray(x8[i * self.spf:(i + 1) * self.spf])
            self.lib.codec2_encode(self.c2, bits, seg.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)))
            out += bytes(bits)
        return bytes(out)

    def decode(self, payload: bytes) -> np.ndarray:
        pcm = (ctypes.c_int16 * self.spf)()
        parts = []
        for i in range(self.nsub):
            b = (ctypes.c_ubyte * self.bpf).from_buffer_copy(payload[i * self.bpf:(i + 1) * self.bpf])
            self.lib.codec2_decode(self.c2, pcm, b)
            parts.append(np.ctypeslib.as_array(pcm).astype(np.float32) / 32767.0)
        self.lost = 0
        self.last = self.rs_rx.up(np.concatenate(parts))
        return self.last

    def conceal(self) -> np.ndarray:
        # Codec2 has no built-in concealment: replay the last frame, fading out.
        self.lost += 1
        return self.last * (0.5 ** self.lost)

    def decode_fec(self, next_payload: bytes):
        return None


def make_codec(profile: Profile, **kw):
    return (OpusCodec if profile.codec == "opus" else Codec2Codec)(profile, **kw)
