"""Link budget and range estimation.

The required Es/N0 values are measured, not assumed. They are the frame error
rate of about 1-3 % through the complete GNU Radio receiver (resampler, AGC,
FLL, matched filter, Gardner timing, deframer with phase tracking). The tests
used a 500 Hz carrier offset and real-time pacing, start-of-over acquisition
included; tools/rx_sweep.py reproduces them. With ideal synchronisation
(tools/modem_sim.py) the same frames need 1-1.5 dB less.

IMPL_LOSS_DB covers what the simulator cannot model: phase noise, IQ
imbalance, PA non-linearity. All results are planning estimates: real range
depends on terrain, so verify with a field test.
"""

import math

from .profiles import PROFILES

REQ_ESN0_DB = {"hd": 5.0, "std": 5.0, "lr": 5.0, "c2_3200": 5.0, "c2_1600": 5.0}
IMPL_LOSS_DB = 1.0
C = 299_792_458.0


def dbm_to_w(dbm: float) -> float:
    return 10 ** ((dbm - 30) / 10)


def w_to_dbm(w: float) -> float:
    return 10 * math.log10(max(w, 1e-15)) + 30


def sensitivity_dbm(profile_key: str, nf_db: float, impl_loss_db: float = IMPL_LOSS_DB) -> float:
    p = PROFILES[profile_key]
    return -174 + nf_db + 10 * math.log10(p.symbol_rate) + REQ_ESN0_DB[profile_key] + impl_loss_db


def noise_floor_dbm(bw_hz: float, nf_db: float) -> float:
    return -174 + nf_db + 10 * math.log10(bw_hz)


def fspl_db(f_hz: float, d_m: float) -> float:
    return 20 * math.log10(max(d_m, 1e-3)) + 20 * math.log10(f_hz) - 147.55


def plane_earth_db(d_m: float, h1: float, h2: float) -> float:
    return 40 * math.log10(max(d_m, 1e-3)) - 20 * math.log10(h1) - 20 * math.log10(h2)


def knife_edge_db(f_hz: float, d_m: float, obstacle_m: float) -> float:
    """ITU-R P.526 single knife-edge diffraction loss for an obstacle at mid-path.

    obstacle_m = how far the obstacle (hill, building) rises above the direct
    line of sight. This is where lower frequencies win clearly.
    """
    if obstacle_m <= 0:
        return 0.0
    lam = C / f_hz
    nu = obstacle_m * math.sqrt(8.0 / (lam * max(d_m, 1.0)))
    if nu <= -0.78:
        return 0.0
    return 6.9 + 20 * math.log10(math.sqrt((nu - 0.1) ** 2 + 1) + nu - 0.1)


def path_loss_db(f_hz: float, d_m: float, h1: float, h2: float, obstacle_m: float = 0.0) -> float:
    """Free space up to the two-ray breakpoint, plane-earth (40 dB/decade) beyond,
    plus knife-edge diffraction over an optional mid-path obstacle."""
    return max(fspl_db(f_hz, d_m), plane_earth_db(d_m, h1, h2)) + knife_edge_db(f_hz, d_m, obstacle_m)


def radio_horizon_m(h1: float, h2: float) -> float:
    """4/3-earth radio horizon."""
    return 4120.0 * (math.sqrt(h1) + math.sqrt(h2))


def max_range_m(allowed_loss_db: float, f_hz: float, h1: float, h2: float, obstacle_m: float = 0.0):
    """Largest distance with path loss <= allowed (bisection). Returns (d, horizon_limited)."""
    hor = radio_horizon_m(h1, h2)
    if path_loss_db(f_hz, hor, h1, h2, obstacle_m) <= allowed_loss_db:
        return hor, True
    lo, hi = 1.0, hor
    if path_loss_db(f_hz, lo, h1, h2, obstacle_m) > allowed_loss_db:
        return 0.0, False
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        if path_loss_db(f_hz, mid, h1, h2, obstacle_m) <= allowed_loss_db:
            lo = mid
        else:
            hi = mid
    return lo, False


def budget(profile_key: str, f_hz: float, tx_dbm: float, tx_ant_dbi: float = 0.0,
           rx_ant_dbi: float = 0.0, cable_loss_db: float = 1.0, nf_db: float = 8.0,
           h1: float = 1.5, h2: float = 1.5, extra_loss_db: float = 10.0,
           fade_margin_db: float = 10.0, obstacle_m: float = 0.0, distance_m: float = None) -> dict:
    """Full link budget. extra_loss_db covers body, foliage, buildings and terrain."""
    p = PROFILES[profile_key]
    eirp = tx_dbm - cable_loss_db + tx_ant_dbi
    sens = sensitivity_dbm(profile_key, nf_db)
    allowed = eirp + rx_ant_dbi - cable_loss_db - sens - extra_loss_db - fade_margin_db
    d, hz = max_range_m(allowed, f_hz, h1, h2, obstacle_m)
    out = {
        "eirp_dbm": eirp, "eirp_w": dbm_to_w(eirp), "erp_dbm": eirp - 2.15,
        "sensitivity_dbm": sens, "noise_floor_dbm": noise_floor_dbm(p.symbol_rate, nf_db),
        "allowed_path_loss_db": allowed, "max_range_m": d, "horizon_limited": hz,
        "horizon_m": radio_horizon_m(h1, h2), "wavelength_m": C / f_hz,
        "quarter_wave_m": C / f_hz / 4,
    }
    if distance_m:
        pl = path_loss_db(f_hz, distance_m, h1, h2, obstacle_m)
        prx = eirp + rx_ant_dbi - cable_loss_db - pl - extra_loss_db
        out.update(path_loss_db=pl, rx_dbm=prx,
                   esn0_db=prx - noise_floor_dbm(p.symbol_rate, nf_db),
                   margin_db=prx - sens)
    return out
