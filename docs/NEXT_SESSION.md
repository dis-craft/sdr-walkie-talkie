# Handoff to the next chat (stopped 2026-12-22 18:30 at the user's request)

**User's request in progress:** "check everything, it should work with USRP, everything live". They have no USRP yet.
Branch `grc-simulation-and-logs` is pushed at 92083dd. The user asked for that push; nothing after it is committed.

## Works
Simulator, dashboard with real mic and speaker, `walkie_sim.grc`, TX/RX logs, `tools/logmon.py`. 31 tests pass.

## USRP mode: NOT ready
Checked: the main UHD calls match the installed gr-uhd 3.10.9 signatures. Never run on hardware.

Proven, not fixed:
1. `uhd-host` and the FPGA images are not installed: `sudo apt install uhd-host && sudo uhd_images_downloader`.
2. No USRP plugged in: `--mode usrp` ends in a raw RuntimeError. From the dashboard, Apply & restart would close the window.
3. `walkie/jitter.py` with two radios (unrelated sequence numbers): a quick reply is dropped as "late", and a straggler
   frame left in the buffer gives endless PLC. Idea: resync when the sequence jump is over 64 either way; drop old frames.
4. A radio plays its own last frames after PTT release: `set_ptt` unmutes at once while queued samples are still on air.
   Seen in an earlier one-process fake run that was also overloaded. Idea: stay muted until the burst has ended.

Open, cause unknown:
5. `python3 tests/two_radio_check.py $PWD std 300` (two processes on a fake USRP): bursts are clean, 0 underflows,
   0 overflows, but **0 frames decoded** in every direction. The signal is about -58 dBFS. Either the fake
   (`tests/fake_uhd.py`, new and unvalidated) is wrong, or the receiver fails on weak input. First suspect: `agc2_cc` in
   `_build_rx` raises its gain by a fixed step, so it may need seconds to reach about 800x. Test: raise `path_db`, or
   feed scaled samples through the receive chain. The simulator never shows this because its signal is strong.

`tests/fake_uhd.py` and `tests/two_radio_check.py` are uncommitted work in progress.

## Also requested 1: detailed report (NOT written)
**User's words:** "make a detailed report, which is easy to understand on how this works, what it is, what its using, why,
everything in detail. technically sound ... why its the best choice for given hardware, how to improve this, how can others
just plug and play with other sdrs".

- An **empty** private Claude Doc exists: https://claude.ai/artifact/GmNMtMKaVJaq8CiKYxMQks (no outline or text in it).
  Fill it through the Claude Docs connector. `docs/REPORT.md` has most of the technical facts, but is written for engineers.
- Planned sections: summary and status; what it is; how a voice travels through it (diagram); what is in one radio frame;
  software used and why; the five profiles; how the receiver locks; what happens to lost frames; alternatives compared
  (analog FM, DMR/M17-style 4FSK, LoRa); measured results (chart from REPORT.md 4.2); range; other SDRs; improvements;
  try it; limits and legal; glossary.
- Say plainly: simulator only so far, USRP mode not working yet, no other SDR supported. "Best choice" is a design argument
  (narrowband, 5 dB Es/N0, linear transmitter), not a hardware result, and the user owns no USRP.
- Worked example, `std`, one 40 ms frame: 50 B voice + 2 B sequence + 2 B CRC = 432 bits, +6 tail, rate 1/2 = 876 bits =
  438 symbols, +32 sync +30 pad = 500 symbols at 12.5 ksym/s. 40 % of the on-air bits are voice.
- The sensitivity table and the four range scenarios in REPORT.md were recomputed from `walkie/linkbudget.py` and match.

## Also requested 2: plug and play with other SDRs (NOT started)
**User's words:** "if its not setup like that, ask main chat to build it that way." It is not: `Config.mode` is sim or usrp,
and `flowgraph.py` calls UHD directly in `_build_usrp` and in the freq/gain/AGC setters. Fix USRP items 2-5 first: they
affect every radio.

**Goal:** plug in a supported radio, run one command, and it works or says clearly what is missing.

**Suggested shape:** one backend module (e.g. `walkie/radios.py`) with a common interface: open, rates, frequency, gain
ranges, antennas, PTT on/off, capabilities (can_tx, full_duplex, burst_tags). Backends: uhd, pluto (gr-iio), soapy, sim.
CLI `--radio auto|sim|uhd|pluto|soapy`, `--radio-args`, `--list-radios`; keep `--mode` and `--usrp-args` as aliases. `auto`
must never transmit by itself. The modem stays at 200 kS/s; the backend picks a supported device rate and resamples.

**Checked on this machine:** `gnuradio.uhd`, `.iio` and `.soapy` import; `osmosdr` and Python `SoapySDR` do not. Soapy
factories: airspy, bladerf, hackrf, lime, miri, osmosdr, redpitaya, remote, rfspace, rtlsdr, uhd. None for Pluto, so use
gr-iio (`fmcomms2_source_fc32` / `fmcomms2_sink_fc32`; `get_pluto_uri` exists). `soapy.sink` has `set_length_tag_name`; no
tx_sob/tx_eob handling was found, so do not assume UHD burst tags work there.

| Radio | Confirmed limits | Source |
|---|---|---|
| USRP B200/B210 | +/-2 ppm, >10 dBm out, NF <8 dB, 12 bit | Ettus B200/B210 spec sheet |
| ADALM-Pluto | 325 MHz-3.8 GHz, 65.2 kS/s-61.44 MS/s, +/-25 ppm, 7 dBm, half or full duplex | search summaries of Farnell, RigPix |
| HackRF One | half duplex, 2-20 MS/s, 5-15 dBm from 10 to 2170 MHz, RX damage above -5 dBm | HackRF docs, hackrf_one.rst |
| RTL-SDR Blog V4 | 1 ppm TCXO; receive only (general knowledge) | RTL-SDR V4 datasheet |
| LimeSDR Mini 2.0 | 10 MHz-3.5 GHz, full duplex, +/-1 to 4 ppm | search summaries of CNX, RigPix |
| bladeRF 2.0 micro | 47 MHz-6 GHz, up to 61.44 MS/s; ppm and power not found | search summary |

**Traps (general knowledge, verify each):**
1. Without burst tags, PTT needs zeros between overs and less carrier leak (Pluto: maximum TX attenuation when PTT is off).
   `VoiceTx.burst_mode` is tied to mode == "usrp".
2. HackRF must stop RX to TX. RX-only radios should start listen-only with PTT disabled.
3. HackRF cannot run at 200 kS/s. Check the minimum rate of every other radio, and of Pluto through gr-iio.
4. DC spike and LO leakage land mid-signal; offset tuning at the higher device rate avoids it.
5. Crystal error: 25 ppm is 10.8 kHz at 433.92 MHz, probably beyond what the receiver pulls in. Expect to need at least a
   `--ppm` option. **The tolerance was not measured:** the sweep produced no results. Use
   `tools/rx_sweep.py --profile std --gear --offset <Hz>`. HANDOFF.md section 5 suggests about 2.5 kHz at 4 ksym/s.
6. Gain scales differ (Pluto TX is an attenuation), and GUI presets and texts say USRP.

**Done when:** existing tests pass and the simulator is unchanged; each backend is tested against a fake device (rate choice,
PTT on/off, RX-only); `--list-radios` and "no radio found" work with nothing plugged in; the docs mark each radio as untested
on hardware until someone runs it.

## Notes
- The laptop is in power-saver mode: run one simulation at a time. The user's dashboard was left running.
- `walkie_sim.grc` is simulator only; there is no GRC file for a USRP.
