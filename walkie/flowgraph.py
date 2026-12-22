"""GNU Radio top block: audio -> modem -> (USRP | channel simulator) -> modem -> audio.

    mic/tone -> DC block -> HPF -> LPF -> [AGC] -> gain -> soft limiter -> VoiceTx
    VoiceTx (RF_RATE) -> USRP sink (burst tags)       [usrp mode]
                      -> fading -> AWGN/offset/drift  [sim mode]
    USRP source / sim -> resample to 4 samples/symbol -> AGC -> FLL (band edge)
       -> RRC matched filter -> Gardner symbol sync -> Costas -> VoiceRx
    VoiceRx -> jitter buffer -> AudioPlayout -> volume -> speaker
"""

import math
from dataclasses import dataclass, field

from gnuradio import analog, blocks, channels, digital, filter, gr
from gnuradio.fft import window
from gnuradio.filter import firdes

from . import gr_blocks as wb
from .jitter import JitterBuffer
from .profiles import ALPHA, AUDIO_RATE, PROFILES, RF_RATE, RX_SPS
from .stats import Stats


def _clock(rate: int):
    """Stand-in for a sound card clock: a throttle that releases ~10 ms at a time
    (a plain throttle releases up to a whole 8192-sample buffer, which makes the
    jitter buffer see 0.5 s bursts that real audio hardware never produces)."""
    chunk = rate // 100
    try:
        th = blocks.throttle(gr.sizeof_float, rate, True, chunk)
    except TypeError:                                   # GNU Radio < 3.10.8
        th = blocks.throttle(gr.sizeof_float, rate, True)
    th.set_max_output_buffer(1024)                      # GR minimum (one page)
    return th


@dataclass
class Config:
    mode: str = "sim"                 # "sim" or "usrp"
    profile: str = "std"
    tx_freq: float = 433.92e6
    rx_freq: float = 433.92e6
    usrp_args: str = ""
    tx_gain: float = 50.0
    rx_gain: float = 40.0
    tx_antenna: str = "TX/RX"
    rx_antenna: str = "TX/RX"         # same port: half-duplex through the T/R switch
    audio_in: str = ""                # "" default device, "none" = test tone only
    audio_out: str = ""               # "" default device, "none" = discard
    sidetone: bool = False
    duplex: bool = False              # keep RX live while transmitting (single-USRP cable loopback)
    opus_fec: bool = True
    preamble_ms: int = 80
    tx_level: float = 0.4             # RMS amplitude at the DAC (full scale 1.0)
    jitter_frames: int = 0            # 0 = automatic (60-80 ms)
    sync_threshold: float = 0.6
    esn0_db: float = 20.0             # simulator
    sim_freq_offset_hz: float = 0.0
    sim_ppm: float = 0.0
    sim_fading_hz: float = 0.0
    ptt: bool = False
    gui: bool = True
    extras: dict = field(default_factory=dict)


MAX_NOUTPUT = 2048   # small work chunks keep latency and burstiness low


class WalkieTalkie(gr.top_block):
    def __init__(self, cfg: Config, stats: Stats):
        gr.top_block.__init__(self, "SDR Digital Voice Walkie-Talkie")
        self.cfg, self.stats = cfg, stats
        p = self.p = PROFILES[cfg.profile]
        self.sinks = {}
        jb_frames = cfg.jitter_frames or max(2, math.ceil(60 / p.frame_ms))
        self.jb = JitterBuffer(target_frames=jb_frames, max_frames=max(25, 1000 // p.frame_ms))
        stats.set(profile=p.key, mode=cfg.mode, tx_freq=cfg.tx_freq, rx_freq=cfg.rx_freq,
                  tx_gain=cfg.tx_gain, rx_gain=cfg.rx_gain, rf_rate=RF_RATE, ptt=cfg.ptt,
                  jb_target=jb_frames)
        self._build_audio_tx()
        self._build_modem_tx()
        if cfg.mode == "usrp":
            self._build_usrp()
        else:
            self._build_sim()
        self._build_rx()
        self._build_audio_rx()
        if cfg.gui:
            self._build_gui_sinks()
        else:
            self.viz_null = blocks.null_sink(gr.sizeof_float)   # display port unused headless
            self.connect(self.rx_audio, self.viz_null)
        self.set_ptt(cfg.ptt)

    # ------------------------------------------------------------------ TX audio
    def _build_audio_tx(self):
        cfg, p = self.cfg, self.p
        self.tone = analog.sig_source_f(AUDIO_RATE, analog.GR_SIN_WAVE, 800, 0.3, 0)
        self.w_mic = blocks.multiply_const_ff(1.0 if cfg.audio_in != "none" else 0.0)
        self.w_tone = blocks.multiply_const_ff(0.0 if cfg.audio_in != "none" else 1.0)
        self.src_add = blocks.add_ff()
        if cfg.audio_in == "none":
            self.audio_src = _clock(AUDIO_RATE)
            self.null_src = analog.sig_source_f(AUDIO_RATE, analog.GR_CONST_WAVE, 0, 0, 0)
            self.connect(self.null_src, self.audio_src)
            self.tone_th = _clock(AUDIO_RATE)
            self.connect(self.tone, self.tone_th, self.w_tone, (self.src_add, 1))
        else:
            from gnuradio import audio
            self.audio_src = audio.source(AUDIO_RATE, cfg.audio_in, True)
            self.connect(self.tone, self.w_tone, (self.src_add, 1))
        self.connect(self.audio_src, self.w_mic, (self.src_add, 0))

        lp_cut = 7000 if p.codec == "opus" else 3600
        self.dc = filter.dc_blocker_ff(64, True)
        self.hpf = filter.fir_filter_fff(1, firdes.high_pass(1, AUDIO_RATE, 150, 100, window.WIN_HAMMING))
        self.lpf = filter.fir_filter_fff(1, firdes.low_pass(1, AUDIO_RATE, lp_cut, 600, window.WIN_HAMMING))
        self.agc = analog.agc2_ff(1e-2, 2e-4, 0.25, 1.0)
        self.agc.set_max_gain(10.0)
        self.w_agc, self.w_noagc = blocks.multiply_const_ff(0.0), blocks.multiply_const_ff(1.0)
        self.agc_add = blocks.add_ff()
        self.mic_gain = blocks.multiply_const_ff(1.0)
        self.lim_in = blocks.multiply_const_ff(2.0)
        self.lim_tanh = blocks.transcendental("tanh", "float")
        self.lim_out = blocks.multiply_const_ff(1 / math.tanh(2.0))
        self.connect(self.src_add, self.dc, self.hpf, self.lpf)
        self.connect(self.lpf, self.agc, self.w_agc, (self.agc_add, 0))
        self.connect(self.lpf, self.w_noagc, (self.agc_add, 1))
        self.connect(self.agc_add, self.mic_gain, self.lim_in, self.lim_tanh, self.lim_out)
        self.tx_audio = self.lim_out

    # ------------------------------------------------------------------ TX modem
    def _build_modem_tx(self):
        cfg = self.cfg
        self.vtx = wb.VoiceTx(self.p, self.stats, burst_mode=(cfg.mode == "usrp"),
                              opus_fec=cfg.opus_fec, preamble_ms=cfg.preamble_ms, level=cfg.tx_level)
        self.vtx.set_min_output_buffer(1 << 17)
        self.connect(self.tx_audio, self.vtx)
        self.tx_probe = wb.RFProbe(self.stats, "tx", RF_RATE)
        self.connect(self.vtx, self.tx_probe)

    # ------------------------------------------------------------------ RF: USRP
    def _build_usrp(self):
        from gnuradio import uhd
        cfg = self.cfg
        sa = uhd.stream_args(cpu_format="fc32", args="", channels=[0])
        self.usrp_tx = uhd.usrp_sink(cfg.usrp_args, sa, "")          # "" -> honour tx_sob/tx_eob
        self.usrp_rx = uhd.usrp_source(cfg.usrp_args, uhd.stream_args(cpu_format="fc32", args="", channels=[0]))
        for dev in (self.usrp_tx, self.usrp_rx):
            dev.set_samp_rate(RF_RATE)
        self.usrp_tx.set_center_freq(cfg.tx_freq, 0)
        self.usrp_rx.set_center_freq(cfg.rx_freq, 0)
        self.usrp_tx.set_gain(cfg.tx_gain, 0)
        self.usrp_rx.set_gain(cfg.rx_gain, 0)
        for dev, ant in ((self.usrp_tx, cfg.tx_antenna), (self.usrp_rx, cfg.rx_antenna)):
            try:
                dev.set_antenna(ant, 0)
            except RuntimeError as exc:
                self.stats.set(warning=f"antenna {ant}: {exc}")
        try:
            self.usrp_rx.set_bandwidth(200e3, 0)
            self.usrp_tx.set_bandwidth(200e3, 0)
            self.usrp_rx.set_auto_dc_offset(True, 0)
        except Exception:
            pass
        tx_r, rx_r = self.usrp_tx.get_gain_range(0), self.usrp_rx.get_gain_range(0)
        self.stats.set(usrp_tx_rate=self.usrp_tx.get_samp_rate(), usrp_rx_rate=self.usrp_rx.get_samp_rate(),
                       tx_gain_range=(tx_r.start(), tx_r.stop()), rx_gain_range=(rx_r.start(), rx_r.stop()),
                       usrp_name=self.usrp_rx.get_usrp_info(0).get("mboard_id", "USRP")
                       if hasattr(self.usrp_rx, "get_usrp_info") else "USRP")
        if abs(self.usrp_rx.get_samp_rate() - RF_RATE) > 1:
            self.stats.set(warning=f"USRP rate {self.usrp_rx.get_samp_rate():.0f} != {RF_RATE}")
        self.connect(self.vtx, self.usrp_tx)
        self.rf_in = self.usrp_rx

    # ------------------------------------------------------------------ RF: simulator
    def _build_sim(self):
        cfg = self.cfg
        self.fading = channels.fading_model(8, max(cfg.sim_fading_hz, 0.01) / RF_RATE, False, 4.0, 7)
        # route samples through or around the fading model, so it costs no CPU when off
        on = int(cfg.sim_fading_hz > 0)
        self.fade_in = blocks.selector(gr.sizeof_gr_complex, 0, on)
        self.flat = blocks.copy(gr.sizeof_gr_complex)
        self.fade_out = blocks.selector(gr.sizeof_gr_complex, on, 0)
        self.chan = channels.channel_model(noise_voltage=0.0, frequency_offset=0.0, epsilon=1.0,
                                           taps=[1.0 + 0j], noise_seed=42, block_tags=False)
        self.connect(self.vtx, self.fade_in)
        self.connect((self.fade_in, 0), self.flat, (self.fade_out, 0))
        self.connect((self.fade_in, 1), self.fading, (self.fade_out, 1))
        self.connect(self.fade_out, self.chan)
        self.rf_in = self.chan
        self.set_esn0_db(cfg.esn0_db)
        self.set_sim_freq_offset(cfg.sim_freq_offset_hz)
        self.set_sim_ppm(cfg.sim_ppm)

    # ------------------------------------------------------------------ RX modem
    def _build_rx(self):
        p, cfg = self.p, self.cfg
        g = math.gcd(p.rx_rate, RF_RATE)
        self.rx_probe = wb.RFProbe(self.stats, "rx", RF_RATE)
        self.rx_resamp = filter.rational_resampler_ccc(interpolation=p.rx_rate // g,
                                                       decimation=RF_RATE // g, taps=[], fractional_bw=0.45)
        self.rx_agc = analog.agc2_cc(1e-2, 1e-3, 1.0, 1.0)
        self.rx_agc.set_max_gain(1e5)
        self.fll = digital.fll_band_edge_cc(RX_SPS, ALPHA, 11 * RX_SPS + 1, wb.VoiceRx.FLL_WIDE)
        self.rrc = filter.fir_filter_ccf(1, firdes.root_raised_cosine(1.0, p.rx_rate, p.symbol_rate,
                                                                       ALPHA, 11 * RX_SPS))
        self.ssync = digital.symbol_sync_cc(digital.TED_GARDNER, RX_SPS, 0.02, 1.0, 1.0, 1.5, 1,
                                            digital.constellation_qpsk().base(), digital.IR_MMSE_8TAP, 128, [])
        self.costas = digital.costas_loop_cc(0.02, 4, False)
        self.vrx = wb.VoiceRx(p, self.stats, self.jb, cfg.sync_threshold, fll=self.fll)
        self.connect(self.rf_in, self.rx_probe)
        # Data path: no Costas. Carrier phase comes from each frame's sync word
        # plus feed-forward tracking in the deframer (no cycle slips at low SNR).
        self.connect(self.rf_in, self.rx_resamp, self.rx_agc, self.fll, self.rrc, self.ssync, self.vrx)
        # Costas loop on a side branch, for the constellation display and telemetry only.
        self.connect(self.ssync, self.costas)
        # telemetry taps (Python blocks must stay referenced, or they are garbage-collected)
        self.probes = [
            # the band-edge FLL only fills its optional outputs when all 4 are connected
            ((self.fll, 1), wb.ValueProbe(self.stats, "fll_hz", p.rx_rate / (2 * math.pi))),
            ((self.fll, 2), blocks.null_sink(gr.sizeof_float)),
            ((self.fll, 3), blocks.null_sink(gr.sizeof_float)),
            ((self.costas, 1), wb.ValueProbe(self.stats, "costas_hz", p.symbol_rate / (2 * math.pi))),
            # symbol_sync optional outputs must be connected contiguously: 1=error, 2=T_inst, 3=T_avg
            ((self.ssync, 1), wb.ValueProbe(self.stats, "ssync_err", 1.0)),
            ((self.ssync, 2), blocks.null_sink(gr.sizeof_float)),
            ((self.ssync, 3), wb.ValueProbe(self.stats, "ssync_tavg", 1.0)),
        ]
        for src, dst in self.probes:
            self.connect(src, dst)
        self.eye = wb.SnapshotProbe(self.stats, "eye", 64 * RX_SPS)
        self.connect(self.rrc, self.eye)
        self.sym_snap = wb.SnapshotProbe(self.stats, "syms", 512)
        self.connect(self.costas, self.sym_snap)

    # ------------------------------------------------------------------ RX audio
    def _build_audio_rx(self):
        cfg = self.cfg
        self.playout = wb.AudioPlayout(self.p, self.stats, self.jb)
        self.playout.set_max_output_buffer(0, 1024)      # speaker port: ~64 ms max
        self.rx_audio = (self.playout, 1)                 # display port
        if cfg.sidetone and cfg.audio_in != "none":
            self.side = blocks.multiply_const_ff(0.0)
            self.mix = blocks.add_ff()
            self.connect(self.tx_audio, self.side, (self.mix, 1))
            self.connect((self.playout, 0), (self.mix, 0))
            out = self.mix
        else:
            out = (self.playout, 0)
        if cfg.audio_out == "none":
            self.out_th = _clock(AUDIO_RATE)
            self.out_null = blocks.null_sink(gr.sizeof_float)
            self.connect(out, self.out_th, self.out_null)
        else:
            from gnuradio import audio
            self.audio_sink = audio.sink(AUDIO_RATE, cfg.audio_out, True)
            self.connect(out, self.audio_sink)

    # ------------------------------------------------------------------ Qt sinks
    def _build_gui_sinks(self):
        from gnuradio import qtgui
        p, cfg = self.p, self.cfg
        S = self.sinks

        def tsink_f(name, n, rate, title, labels, ymin=-1, ymax=1):
            s = qtgui.time_sink_f(n, rate, title, len(labels), None)
            s.set_update_time(0.1)
            s.set_y_axis(ymin, ymax)
            s.enable_grid(True)
            s.enable_autoscale(False)
            s.enable_tags(False)
            for i, l in enumerate(labels):
                s.set_line_label(i, l)
            S[name] = s
            return s

        def fsink_c(name, fc, title, n=2048):
            s = qtgui.freq_sink_c(n, window.WIN_BLACKMAN_hARRIS, fc, RF_RATE, title, 1, None)
            s.set_update_time(0.1)
            s.set_y_axis(-140, 0)
            s.set_fft_average(0.2)
            s.enable_grid(True)
            s.set_line_label(0, title)
            S[name] = s
            return s

        self.connect(self.tx_audio, tsink_f("tx_audio", 1600, AUDIO_RATE, "Your voice (conditioned)", ["mic"]))
        self.connect(self.rx_audio, tsink_f("rx_audio", 1600, AUDIO_RATE, "Received voice", ["speaker"]))
        af = qtgui.freq_sink_f(1024, window.WIN_BLACKMAN_hARRIS, 0, AUDIO_RATE, "Audio spectrum", 2, None)
        af.set_update_time(0.1)
        af.set_y_axis(-120, 0)
        af.set_fft_average(0.2)
        af.enable_grid(True)
        af.set_plot_pos_half(True)
        af.set_line_label(0, "TX voice")
        af.set_line_label(1, "RX voice")
        S["audio_fft"] = af
        self.connect(self.tx_audio, (af, 0))
        self.connect(self.rx_audio, (af, 1))

        tiq = qtgui.time_sink_c(20 * p.tx_sps, RF_RATE, "TX baseband I/Q (20 symbols)", 1, None)
        tiq.set_update_time(0.1)
        tiq.set_y_axis(-1, 1)
        tiq.enable_grid(True)
        tiq.enable_tags(False)
        tiq.set_line_label(0, "I (in-phase)")
        tiq.set_line_label(1, "Q (quadrature)")
        S["tx_iq"] = tiq
        self.connect(self.vtx, tiq)

        # Illustrative passband: the baseband moved to a visible IF.
        self.if_hz = min(RF_RATE / 4, 2.5 * p.symbol_rate)
        lo = analog.sig_source_c(RF_RATE, analog.GR_COS_WAVE, self.if_hz, 1.0, 0)
        mix = blocks.multiply_cc()
        c2r = blocks.complex_to_real()
        ref = analog.sig_source_f(RF_RATE, analog.GR_COS_WAVE, self.if_hz, self.cfg.tx_level * 1.41, 0)
        tp = tsink_f("tx_pass", 8 * p.tx_sps, RF_RATE, "Carrier: modulated vs unmodulated", ["modulated carrier", "unmodulated carrier"])
        self.connect(self.vtx, (mix, 0))
        self.connect(lo, (mix, 1))
        self.connect(mix, c2r, (tp, 0))
        self.connect(ref, (tp, 1))

        self.connect(self.vtx, fsink_c("tx_fft", cfg.tx_freq, "TX spectrum"))
        self.connect(self.rf_in, fsink_c("rx_fft", cfg.rx_freq, "RX spectrum"))
        wf = qtgui.waterfall_sink_c(2048, window.WIN_BLACKMAN_hARRIS, cfg.rx_freq, RF_RATE, "RX waterfall", 1, None)
        wf.set_update_time(0.1)
        wf.set_intensity_range(-100, -20)
        S["rx_wf"] = wf
        self.connect(self.rf_in, wf)

        riq = qtgui.time_sink_c(1000, RF_RATE, "RX raw I/Q", 1, None)
        riq.set_update_time(0.1)
        riq.enable_autoscale(True)
        riq.enable_grid(True)
        riq.enable_tags(False)
        S["rx_iq"] = riq
        self.connect(self.rf_in, riq)

        cs = qtgui.const_sink_c(512, "Constellation", 2, None)
        cs.set_update_time(0.1)
        cs.set_x_axis(-2, 2)
        cs.set_y_axis(-2, 2)
        cs.enable_grid(True)
        cs.set_line_label(0, "after timing recovery")
        cs.set_line_label(1, "after carrier lock (Costas)")
        S["const"] = cs
        self.connect(self.ssync, (cs, 0))
        self.connect(self.costas, (cs, 1))

    def start(self, max_noutput_items=MAX_NOUTPUT):
        gr.top_block.start(self, max_noutput_items)

    # ------------------------------------------------------------------ live controls
    def set_ptt(self, on: bool):
        self.cfg.ptt = bool(on)
        self.vtx.set_ptt(on)
        self.vrx.mute = bool(on) and self.cfg.mode == "usrp" and not self.cfg.duplex   # half duplex
        self.stats.set(ptt=bool(on))

    def set_input(self, mic: float, tone: float):
        self.w_mic.set_k(mic)
        self.w_tone.set_k(tone)

    def set_tone(self, freq: float, amp: float):
        self.tone.set_frequency(freq)
        self.tone.set_amplitude(amp)

    def set_mic_gain(self, g: float):
        self.mic_gain.set_k(g)

    def set_limiter(self, drive: float):
        drive = max(drive, 0.05)
        self.lim_in.set_k(drive)
        self.lim_out.set_k(1 / math.tanh(drive))

    def set_mic_agc(self, on: bool):
        self.w_agc.set_k(1.0 if on else 0.0)
        self.w_noagc.set_k(0.0 if on else 1.0)

    def set_rx_volume(self, v: float):
        self.playout.volume = v

    def set_sidetone(self, v: float):
        if hasattr(self, "side"):
            self.side.set_k(v)

    def set_tx_level(self, lvl: float):
        self.cfg.tx_level = lvl
        self.vtx.level = lvl
        if self.cfg.mode == "sim":
            self.set_esn0_db(self.cfg.esn0_db)

    def set_preamble_ms(self, ms: int):
        self.vtx.preamble_ms = int(ms)

    def set_sync_threshold(self, t: float):
        self.vrx.set_threshold(t)

    def set_jitter_target(self, n: int):
        self.jb.target = int(n)
        self.stats.set(jb_target=int(n))

    def set_tx_freq(self, f: float):
        self.cfg.tx_freq = f
        if self.cfg.mode == "usrp":
            self.usrp_tx.set_center_freq(f, 0)
        if "tx_fft" in self.sinks:
            self.sinks["tx_fft"].set_frequency_range(f, RF_RATE)
        self.stats.set(tx_freq=f)

    def set_rx_freq(self, f: float):
        self.cfg.rx_freq = f
        if self.cfg.mode == "usrp":
            self.usrp_rx.set_center_freq(f, 0)
        for k in ("rx_fft", "rx_wf"):
            if k in self.sinks:
                self.sinks[k].set_frequency_range(f, RF_RATE)
        self.stats.set(rx_freq=f)

    def set_tx_gain(self, g: float):
        self.cfg.tx_gain = g
        if self.cfg.mode == "usrp":
            self.usrp_tx.set_gain(g, 0)
        self.stats.set(tx_gain=g)

    def set_rx_gain(self, g: float):
        self.cfg.rx_gain = g
        if self.cfg.mode == "usrp":
            self.usrp_rx.set_gain(g, 0)
        self.stats.set(rx_gain=g)

    def set_usrp_rx_agc(self, on: bool):
        if self.cfg.mode == "usrp":
            try:
                self.usrp_rx.set_rx_agc(bool(on), 0)
            except Exception as exc:
                self.stats.set(warning=f"RX AGC not supported: {exc}")

    # simulator
    def set_esn0_db(self, esn0_db: float):
        """Noise so that Es/N0 over the symbol rate equals esn0_db (while transmitting)."""
        if self.cfg.mode != "sim":
            return
        self.cfg.esn0_db = esn0_db
        ps = self.cfg.tx_level ** 2
        sigma2 = ps * RF_RATE / (self.p.symbol_rate * 10 ** (esn0_db / 10))
        self.chan.set_noise_voltage(math.sqrt(sigma2))
        self.stats.set(sim_esn0_db=esn0_db)

    def set_sim_freq_offset(self, hz: float):
        if self.cfg.mode == "sim":
            self.cfg.sim_freq_offset_hz = hz
            self.chan.set_frequency_offset(hz / RF_RATE)

    def set_sim_ppm(self, ppm: float):
        if self.cfg.mode == "sim":
            self.cfg.sim_ppm = ppm
            self.chan.set_timing_offset(1.0 + ppm * 1e-6)

    def set_sim_fading(self, doppler_hz: float):
        if self.cfg.mode != "sim":
            return
        self.cfg.sim_fading_hz = doppler_hz
        on = doppler_hz > 0
        if on:
            self.fading.set_fDTs(doppler_hz / RF_RATE)
        self.fade_in.set_output_index(int(on))
        self.fade_out.set_input_index(int(on))
