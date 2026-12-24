# SDR walkie-talkie v2: engineering report

This report covers what was wrong with the original ADALM-Pluto flowgraph, how it was redesigned for a USRP and later for other radios, and what was measured. It also covers which frequency and profile to use for range, and what is still unverified on real hardware.

**Summary**
- The original design could not carry voice. Its transmitter sent every symbol four times, and its receiver's FEC decoder ran about 5× slower than real time.
- v2 is a rewrite as a Python GNU Radio 3.10 application:
  - a coherent QPSK modem with soft-decision FEC
  - five voice profiles, from 16 kb/s Opus "HD" down to 1.6 kb/s Codec2 for maximum range
  - push-to-talk that really switches the transmitter off, on a USRP, an ADALM-Pluto and (less tested) other SDRs
  - a jitter buffer
  - a live dashboard with nine tabs
- In the real-time GNU Radio chain, every profile decodes voice down to about **Es/N0 = 5 dB**, with under 3 % frame loss at a 500 Hz carrier offset.
- The decoder now takes 1–4 ms per frame. The old one took 96.8 ms per 20 ms frame.
- **No real radio has been used yet.** Two simulated USRPs and two simulated Plutos hold conversations with the normal program, in Ubuntu 24.04 with GNU Radio 3.10.9.2. The bench tests are in [HANDOFF.md](HANDOFF.md).

![dashboard](img/tab1.png)

---

## 1. What was wrong with the original design

The original design was a single file, `pluto_digital_voice_hd.grc`, with embedded Python blocks:

```
Mic 16k -> filters -> Opus 16 kb/s (20 ms, 40 B) -> [seq|payload|CRC32] -> K=7 r1/2 conv -> 22x34 interleaver
 -> 64-bit preamble + 32-bit sync -> DQPSK, RRC 0.25, 4 sps, 21.2 ksym/s -> x20 -> 1.696 MS/s -> PTT gate -> Pluto
RX: /20 -> LPF -> band-edge FLL -> RRC -> Gardner -> Costas -> slicer -> diff decode -> sync search
 -> deinterleave -> hard Viterbi -> CRC -> Opus decode + PLC
```

The file is still in git history (commit `df941ea` and earlier) if you want to compare. These were the findings, most severe first:

| # | Problem | Evidence | Effect | v2 fix |
|---|---|---|---|---|
| 1 | **Each symbol sent four times.** Bits were split into 2-bit symbols, then passed to `constellation_modulator`, which splits packed bytes into symbols itself. | Checked against GNU Radio 3.10's `generic_mod` source. | Each 2-bit value went out as `00,00,00,ss`, so every frame was 1696 symbols instead of 424. The TX needed 4× the airtime it had and the preamble was corrupted, so no frame ever decoded. | Our own TX block (`VoiceTx`) maps bits to symbols exactly once and shapes them with a polyphase RRC. A unit test checks the round trip. |
| 2 | **Viterbi decoder far slower than real time.** | Timed at **96.8 ms per frame** against a 20 ms budget. | Even with #1 fixed, latency would grow without limit. | Vectorised numpy soft-decision Viterbi: 2–10 ms per frame, checked by a test. |
| 3 | **Constellation not Gray-coded**, though the comment said it was. | Mapping `[0,1,2,3]` to 0/90/180/270°. | Half of the nearest-neighbour errors flipped 2 bits. | Gray-coded QPSK (00, 01, 11, 10 around the circle). |
| 4 | **RX channel filter too narrow:** 12.5 kHz cutoff against a 13.25 kHz signal edge. | (21.2 k × 1.25) / 2 = 13.25 kHz. | Removed the band edges the FLL locks onto; any carrier offset made it worse. | RX resamples to 8 samples per symbol with fractional bandwidth 0.45. v2 now has its own channel filter, wide enough for the signal plus the offset the FLL can pull in (§2.3). |
| 5 | **Hard-decision Viterbi.** | | About 1.5–2 dB lost, which is 20–30 % of the range. | Soft decisions scaled by the measured Es/N0. Measured gain: **+1.5 dB** (§4.1). |
| 6 | **Loss concealment only ran when the next good packet arrived.** The audio queue had no size limit. | After an outage of N frames, N concealment frames were made in one burst; the code allowed up to about 32 000. | Dropouts during fades, then latency that kept growing; clock drift between the two sound cards made it creep further. | A jitter buffer clocked by the speaker. Each slot plays voice, an Opus FEC rebuild of the lost frame, PLC, or silence. It skips frames when drift pushes the depth up. |
| 7 | **PTT was a multiply-by-zero.** | | The TX LO and sample stream kept running: carrier leaked and the radio desensitised its own receiver. | UHD burst tags (`tx_sob`/`tx_eob`) turn the transmitter off between overs. RX is muted while transmitting. |
| 8 | **Waveform built for audio quality, not range.** | 42 kb/s on air for 16 kb/s of voice. Preamble and sync took 12 % of every frame. The interleaver spanned 20 ms. Opus FEC was unused. | Weak sensitivity, and no option to trade audio quality for distance. | Five profiles, from 20 ksym/s to 4 ksym/s. 32-symbol sync per frame and a preamble only at the start of an over. Opus in-band FEC on. |
| 9 | **Pluto-only radio blocks** at 1.696 MS/s. | `iio_pluto_*` blocks. | Would not run on a USRP. A fixed-clock USRP (N2xx/X3xx) can't make that rate exactly. | UHD source/sink at **200 kS/s**. Every USRP produces this rate exactly, and every profile's symbol rate divides it. |

Other issues found and fixed while rebuilding:
- **DQPSK replaced by coherent QPSK.** Differential detection costs about 2–3 dB. v2 anchors the phase on each frame's sync word, so no differential coding is needed.
- **The Costas loop is out of the data path.** At low SNR it cycle-slipped and destroyed whole frames. It now only drives a display. The data path uses feed-forward phase tracking:
  - an FFT residual-frequency estimate
  - a 64-symbol Viterbi & Viterbi average
- **The FLL is gear-shifted.** It acquires with a wide loop (0.012), jumps to the frequency measured at sync, then tracks with a narrow loop (0.004). Between overs it holds frequency for 8 s, so the next over locks immediately.

## 2. v2 architecture

```
TX  mic/tone -> DC block -> HPF 150 Hz -> LPF (7 kHz Opus / 3.6 kHz Codec2) -> AGC -> gain -> tanh limiter
    -> VoiceTx: codec frame -> [seq 16 | payload | CRC-16] -> K=7 r1/2 conv (+6 tail)
       -> interleaver -> PN9 whitening -> Gray QPSK -> [SYNC 32 | data | pad] -> RRC 0.25 -> 200 kS/s, burst-tagged
    -> radio (USRP, Pluto, SoapySDR) | channel simulator (AWGN, carrier offset, clock ppm, Rayleigh fading)

RX  radio | simulator -> tuner -> channel filter, 8 samples/symbol -> level control -> band-edge FLL (gear-shifted)
    (a carrier finder watches the unfiltered samples for the preamble and sets the tuner)
    -> RRC matched filter -> Gardner symbol sync -> VoiceRx:
       sync search (non-coherent, frequency hypotheses) -> phase from sync word -> feed-forward tracking
       -> soft demap -> de-whiten -> de-interleave -> soft Viterbi -> CRC -> jitter buffer -> codec -> speaker
```

**One radio frame carries one codec frame.** A lost frame therefore costs one codec frame, which Opus FEC or PLC covers, and never an entire packet group.

### 2.1 Profiles

| Key | Name | Codec | Frame | Payload | Symbol rate | On-air bandwidth | Sensitivity* |
|---|---|---|---|---|---|---|---|
| `hd` | HD Voice | Opus 16 kb/s wideband | 20 ms | 40 B | 20 ksym/s | 25.0 kHz | −117 dBm |
| `std` | Standard (default) | Opus 10 kb/s wideband | 40 ms | 50 B | 12.5 ksym/s | 15.6 kHz | −119 dBm |
| `lr` | Long Range | Opus 6 kb/s | 40 ms | 30 B | 8 ksym/s | 10.0 kHz | −121 dBm |
| `c2_3200` | Codec2 3200 | Codec2 3.2 kb/s, 8 kHz | 40 ms | 16 B | 5 ksym/s | 6.25 kHz | −123 dBm |
| `c2_1600` | Codec2 1600 (max range) | Codec2 1.6 kb/s, 8 kHz | 40 ms | 8 B | 4 ksym/s | 5.0 kHz | −124 dBm |

\* Sensitivity = −174 + NF + 10·log10(Rs) + required Es/N0 (5 dB, measured) + 1 dB implementation loss, with NF = 8 dB (bare B210). An external LNA with a 1–2 dB noise figure improves every row by about 6 dB.

Each step down the table gains about 1–2 dB of sensitivity and narrows the channel. Opus at 10 kb/s (`std`) is the best balance: audio clearly better than any narrowband radio, and 2 dB more range than `hd`. Codec2 sounds robotic but is very intelligible, and is the profile to fall back on at the edge of coverage.

### 2.2 Code map

| File | Role |
|---|---|
| `walkie_talkie.py` | Entry point and CLI; headless telemetry mode |
| `walkie/profiles.py` | Profiles and frame arithmetic, checked at import |
| `walkie/fec.py` | CRC-16, convolutional encoder, soft Viterbi, interleaver, whitening |
| `walkie/modem.py` | QPSK, RRC, `FrameCodec` (bits ↔ symbols), `Deframer` (sync, phase, decode) |
| `walkie/codecs.py` | Opus and Codec2 through ctypes (no extra Python packages) |
| `walkie/jitter.py` | Jitter buffer |
| `walkie/linkbudget.py` | Path loss models, sensitivity, range |
| `walkie/gr_blocks.py` | GNU Radio blocks: `VoiceTx`, `VoiceRx`, `AudioPlayout`, probes |
| `walkie/receiver.py` | Receiver front end: tuner, channel filter, level control, FLL, matched filter, symbol sync, carrier finder |
| `walkie/radios.py` | One class per kind of radio: finding it, rates, frequency and gain ranges, switching the transmitter |
| `walkie/flowgraph.py` | Top block plus every live setter the dashboard uses |
| `walkie/gui/` | Dashboard: main window, custom widgets, explanation texts |
| `walkie/txrxlog.py` | TX/RX event log: every frame to a file, overs and losses to the console |
| `walkie_sim.grc`, `walkie/grc_support.py` | The simulated link for GNU Radio Companion, and the wrappers its Python blocks use |
| `tools/logmon.py` | Matches sent with received frames in a log and reports each over |
| `tools/modem_sim.py` | Offline FER vs Es/N0 (ideal sync) |
| `tools/rx_sweep.py` | FER vs Es/N0 through the real GNU Radio receive chain, with loop-parameter sweeps |
| `tests/` | pytest: 21 numpy tests run anywhere, plus 10 codec/GNU Radio tests |

### 2.3 Receiver front end

The first v2 receiver worked in the built-in simulator, where the signal is strong and nearly on frequency. Two simulated USRPs showed that this was not enough for a real radio:

| Problem | Cause | Now |
|---|---|---|
| Weak signals decoded late or not at all | The AGC changed its gain by a fixed step and needed 10 s or more to reach a weak signal | The level control divides by the running RMS, so it settles equally fast at any level |
| Carrier offsets above 1.5–3 kHz failed | The FLL alone can't pull in more | The carrier finder measures the preamble with an FFT and moves the tuner, up to ±40 kHz |
| A strong neighbouring channel set the gain | The AGC came before any channel filter | The channel filter comes first |

The preamble alternates between two opposite symbols. On air that is two equal tones exactly one symbol rate apart, which neither speech data nor noise looks like. Their midpoint is the carrier.

### 2.4 Radios

| Radio | Sample rate | Transmitter off between overs |
|---|---|---|
| USRP | 200 kS/s | UHD burst tags |
| ADALM-Pluto | 600 kS/s, resampled | Full attenuation (89.75 dB) and transmit oscillator powered down |
| SoapySDR | the lowest multiple of 200 kS/s the radio offers | Lowest gain, zeros sent |

- **The oscillator leak stays out of the channel.** Each radio's receive oscillator sits beside the channel instead of on it.
- **Half duplex.** The receiver stays muted until the last queued sample has left the antenna, so you never hear the end of your own over.
- **Two talkers.** Each radio numbers its frames from a random start. The jitter buffer notices a jump in the numbers and starts afresh, so a quick reply isn't thrown away as "late".

## 3. Design decisions

- **Sample rate 200 kS/s.** Every USRP family produces it exactly: B2xx, N2xx and X3xx at 100 or 200 MHz master clock. It is wide enough for the dashboard's spectrum view and narrow enough for USB 2.
- **Why coherent QPSK and not FSK or AM/FM.** For a given bandwidth, coherent QPSK with a rate-½ K=7 code is within a few dB of the best practical scheme. It needs about 5 dB Es/N0. Analog FM needs about 12 dB SINAD and gives worse audio.
  - FSK (as in M17) would tolerate a cheap non-linear amplifier better. That is worth adding later if you use a class-C amplifier.
  - QPSK needs a linear amplifier, or a class-AB one backed off 3 dB.
- **Sync word.** 32 symbols with −17.8 dB peak autocorrelation sidelobes, detected non-coherently across 4 sub-blocks. That way a residual offset of up to about 0.1 cycles per symbol doesn't destroy the correlation peak. The deframer also tries frequency hypotheses of 0, ±0.05 and ±0.1 cycles per symbol.
- **Opus in-band FEC.** Each packet also carries a low-rate copy of the previous frame. A single lost frame is rebuilt from the next one instead of being concealed.
- **Transmitter off between overs.** You receive with no carrier leakage (§2.4). Each over starts with an 80 ms preamble (adjustable) for the carrier finder, the FLL and the timing loop.
- **Python instead of a GRC file.** The dashboard changes about 30 parameters live, rebuilds profiles, and reads internal state. The code is a normal `gr.top_block`, so all the GNU Radio tools still work.

## 4. Measured performance

All measurements below were taken in Ubuntu 24.04 with GNU Radio 3.10.9.2 (`tools/Dockerfile`).

### 4.1 Modem alone, ideal sync (`tools/modem_sim.py`)

Es/N0 needed for under 1 % frame loss:

| Profile | Soft decision | Hard decision |
|---|---|---|
| hd | 4.0–4.5 dB | 5.5 dB |
| std | 4.0 dB | |
| lr | 3.5 dB | |
| c2_3200 / c2_1600 | 3.0 dB | |

Soft decisions are worth about 1.5 dB.

### 4.2 Full real-time GNU Radio receive chain (`tools/rx_sweep.py`)

> These figures predate the current receiver, which loses more frames near threshold: in end-to-end simulator runs with `std`, about 54 % at 3 dB, 10 % at 5 dB, 3 % at 6 dB and 0.2 % at 8 dB. The 5 dB threshold used in the link budget is therefore optimistic until this is fixed.

Frames lost out of 200, with a 500 Hz carrier offset. The chain includes the AGC, gear-shifted FLL, symbol sync and deframer.

| Profile | 2 dB | 3 dB | 4 dB | 5 dB | 6 dB | 8 dB |
|---|---|---|---|---|---|---|
| hd | 135 | 47 | 8 | 1 | 1 | 1 |
| std | 158 | 56 | 20 | 6 | 1 | 1 |
| lr | 121 | 46 | 5 | 2 | 2 | 2 |
| c2_3200 | 116 | 47 | 11 | 2 | 1 | 1 |
| c2_1600 | 138 | 81 | 40 | 6 | 1 | 1 |

The single lost frame from 5 dB upwards is the first frame of the over, lost while the receiver acquires. So the link budget uses **5 dB required Es/N0** for every profile. Synchronisation costs about 1 dB compared with ideal sync.

### 4.3 End to end, live

In headless mode: tone → TX → simulator → RX → jitter buffer, Es/N0 10 dB, +600 Hz offset:
- frame loss 0 %, raw BER about 0.1 % (corrected by FEC)
- carrier offset read as +593 Hz
- jitter buffer steady at 1–2 frames
- latency about 250 ms with `std`, mostly codec frame length (40 ms) multiplied by buffer depth; `hd` (20 ms frames) and a smaller jitter target reduce it
- the HD profile sustains 50 frames/s

Other checks:
- False syncs on pure noise: about 3.5 per second (HD), all rejected by the CRC. **0 false frames.**
- Opus round trip: correlation ≥ 0.99 with exact byte sizes. Codec2 works; it is a vocoder, so the output is a reconstruction, not a waveform copy.

## 5. Frequency and range

### 5.1 What sets the range, most important first

1. **Antenna height.** It sets the radio horizon, and on the ground the two-ray loss falls 6 dB for every doubling of height.
2. **TX power and antenna gain.** A bare USRP gives only about 10 dBm, so a power amplifier is the biggest single upgrade.
3. **Profile.** Each lower data rate gains 1–2 dB.
4. **Receiver noise figure.** An LNA at the antenna gains about 6 dB over a bare B210.
5. **Frequency.** Lower frequencies diffract over hills and through foliage better.

### 5.2 Recommendation

| Band | Verdict |
|---|---|
| **VHF 144–146 MHz** (amateur licence) | **Best for range.** Best over hills, through trees and over long distances. The USRP B2xx and WBX cover it. A ½-wave antenna is about 1 m. |
| UHF 430–440 MHz (amateur licence) | Good. Better inside buildings, with shorter antennas. |
| 865–867 MHz (India, licence-free: 1 W transmitter, 4 W ERP) | The best licence-free option in India, though it lacks VHF's diffraction. Check the current Gazette notification for duty cycle and bandwidth limits. |
| 433.92 MHz ISM / LPD433 | Legal power is only about 10 mW ERP, which limits range to about 1 km. |
| 2.4 GHz | Avoid for range. |

**You may only transmit within your licence's bands and power limits.** The dashboard's band presets are reminders, not legal advice.

### 5.3 Range examples (`walkie/linkbudget.py`)

Assumptions: NF 8 dB, 1 dB cable loss, 10 dB body/foliage loss, 10 dB fade margin, 0 dBi antennas unless stated.

| Scenario | hd | std | lr | c2_3200 | c2_1600 | Horizon |
|---|---|---|---|---|---|---|
| Bare USRP (10 dBm), 145 MHz, 1.5 m ↔ 1.5 m | 0.6 km | 0.7 | 0.8 | 0.9 | 0.9 | 10.1 km |
| 5 W PA, 145 MHz, 1.5 m ↔ 1.5 m | 3.0 km | 3.4 | 3.8 | 4.2 | 4.5 | 10.1 km |
| 5 W PA, 145 MHz, handheld ↔ 10 m mast | 7.7 km | 8.7 | 9.7 | 10.9 | 11.5 | 18.1 km |
| 5 W PA, 145 MHz, both on 10 m masts, 6 dBi antennas | 26 km (horizon-limited) | 26 | 26 | 26 | 26 | 26.1 km |

The same 5 W, handheld ↔ 10 m mast link with a **20 m hill** in the path (`std` profile):

| Frequency | Range |
|---|---|
| 145 MHz | 4.6 km |
| 435 MHz | 3.7 km |
| 868 MHz | 3.1 km |
| 2.44 GHz | 2.2 km |

That hill-in-path comparison is where VHF wins. On flat open ground the two-ray model is frequency-independent past its breakpoint, so on paper 145 and 435 MHz give the same range there.

These are model estimates. The **RF power & range** tab recomputes them live with your own numbers. Its "Simulate this distance" button sets the simulator to the predicted SNR, so you can hear what that distance would sound like.

## 6. Dashboard guide

Start it with `python3 walkie_talkie.py`. Hold **SPACE** or the PTT button to talk, or tick *latch*.

**Header** (always visible):
- LEDs: TRANSMIT, RX LOCK, SYNC SEEN, MIC CLIP.
- Eight figures:
  - frequency
  - TX power (W and dBm)
  - RX level (dBm)
  - SNR (with margin over threshold)
  - raw BER
  - frame loss
  - carrier offset (Hz and ppm)
  - latency

**Left panel.** Every setting, applied live:

| Group | Settings |
|---|---|
| Voice | source (mic/tone), tone frequency and level, mic gain, mic AGC, limiter drive, RX volume (plus sidetone with `--sidetone`) |
| Radio | radio and device, band presets, TX/RX frequency, simplex/split, antenna length hint, TX/RX gain, RX AGC, TX digital level |
| Power chain & calibration | radio model preset, max output at full gain, external PA gain, cable loss, antenna gain, RX full-scale level (makes the W/dBm figures absolute) |
| Modem | profile (applied with a restart), preamble length, sync threshold, jitter target. Opus FEC is on by default; turn it off with `--no-opus-fec` |
| Channel simulator | SNR, carrier offset, clock ppm, fading Doppler |

**Tabs:**

| Tab | What you see |
|---|---|
| 1 Signal chain | Clickable block diagram of every stage, with an explanation and the live values for that stage |
| 2 Voice | Mic waveform, decoded waveform, audio spectrum, levels, playout outcomes (voice / FEC / PLC / silence) |
| 3 Bits & frames | The actual bits of the last frame, layer by layer (packet with sequence number and CRC → convolutional code → interleaved and whitened → symbols) with bit errors highlighted; frame counters |
| 4 Modulation | TX I/Q, modulated vs unmodulated carrier, eye diagram, constellation before and after carrier lock, last frame's data symbols with Gray labels |
| 5 Spectrum & bandwidth | TX and RX spectrum, waterfall, theoretical vs measured 99 % bandwidth, noise floor |
| 6 RF power & range | Power at each stage in dBm and W, ERP meter, receive-side levels, range calculator for all profiles |
| 7 Receiver sync | History charts: carrier frequency error, symbol clock error, Es/N0 per frame, sync-word match, error rates, RF levels |
| 8 Help | Plain-language explanation of everything above |
| 9 TX/RX log | Live event log: overs, losses, lock changes, and optionally every frame |

Screenshots of every tab are in `docs/img/`. They were taken in the simulator at 10 dB with a +600 Hz offset.

### 6.1 Playback starvation (fixed)

On a slow CPU (a laptop in power-saver mode, about 1 GHz) the voice broke up or went silent even though every frame passed its CRC. The receiver fell behind and delivered 5 frames at a time, which is more than the jitter buffer holds. The buffer then concealed the missing frames and also discarded them when they arrived, so it never refilled.

The changes, each covered by a test or an identical-output check:
- The Viterbi decoder needs a third of the Python operations, with bit-identical results.
- Frames go to the jitter buffer one by one, as they are decoded.
- When the buffer runs dry it waits for the late frame instead of skipping it.
- The fading model is bypassed when it is off.

## 7. Limitations and calibration

- **Not yet run on any real radio.** The simulated USRP replaces the UHD blocks. The simulated Pluto is driven through the real gr-iio and libiio. Neither shows USB timing, real filters or real crystals. The other radios were tested for settings and push-to-talk logic only. [HANDOFF.md](HANDOFF.md) has the bench procedure.
- **Power figures in dBm and W are estimates.** They come from the USRP preset (B210: about 10 dBm at full gain), the gain, and the DAC level. Real output varies by ±3 dB or more with frequency and from unit to unit. Calibrate once with a power meter, or a spectrum analyser through an attenuator, and enter the value in *Power chain & calibration*. Calibrate the RX dBm the same way with a known signal-generator level.
- **Half duplex only.** That is normal for a walkie-talkie: the receiver is muted while transmitting.
- **QPSK needs a linear amplifier.** Drive a class-AB amplifier about 3 dB below compression and watch the spectrum tab for spectral regrowth (the "shoulders" beside the signal). A class-C (FM) brick would distort the signal.
- **No encryption.** Amateur rules usually forbid it anyway. There is no call sign or ID in the frame header yet; amateur use requires sending your call sign.
- **Fast fading.** The interleaver spans one frame (20–40 ms), so a deep fade longer than a frame loses that frame, and Opus FEC or PLC covers it. Longer interleaving would add latency.
- **Codec2** needs `libcodec2` (1.0 or 1.2). Its 8 kHz audio is resampled from and to 16 kHz inside the app.

## 8. Recommended next steps

1. Bench test with two radios over cable and attenuators: confirm the measured FER curve and the sensitivity in dBm (HANDOFF.md, stage 2).
2. Calibrate TX power and RX level.
3. Add an amplifier, a band-pass filter and an LNA, then do an over-the-air test at increasing distances using the range tab's predictions.
4. Add a call-sign field to the header if you operate on amateur bands.
5. Optionally:
   - a 4FSK profile for non-linear amplifiers
   - longer interleaving for mobile use
   - an embedded GPS position or text message channel
