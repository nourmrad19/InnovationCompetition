"""Feature engineering shared by training and the live pipeline (one code path = no drift).

Every channel is compared with a *reference profile*: the median value at the same time of
day over recent normal days. Pressures are kept in metres, inlet flow in % of reference.
"""
from __future__ import annotations

import numpy as np

from dataset.config import PRESSURE_NOISE_M, STEPS_PER_DAY

WINDOW = 4  # detector input = last 2 hours (4 x 30 min)


def reference(hist_p: np.ndarray, hist_f: np.ndarray, start_step: int) -> dict:
    """Build the reference profile from whole days of history.

    hist_*: readings of the reference days; start_step: absolute step index of hist[0]
    (so time of day is known). Returns per-time-of-day medians and residual scales.
    """
    n = (len(hist_p) // STEPS_PER_DAY) * STEPS_PER_DAY
    first = start_step + (len(hist_p) - n)          # keep the most recent whole days
    hist_p, hist_f = hist_p[len(hist_p) - n:], hist_f[len(hist_f) - n:]
    tod = (np.arange(n) + first) % STEPS_PER_DAY
    prof_p = np.zeros((STEPS_PER_DAY, hist_p.shape[1]), np.float32)
    prof_f = np.zeros(STEPS_PER_DAY, np.float32)
    for s in range(STEPS_PER_DAY):
        prof_p[s] = np.median(hist_p[tod == s], axis=0)
        prof_f[s] = np.median(hist_f[tod == s])
    rp = hist_p - prof_p[tod]
    rf = (hist_f - prof_f[tod]) / prof_f[tod] * 100
    days = n // STEPS_PER_DAY
    corr = np.sqrt(days / max(days - 1, 1))         # median of few days underestimates spread
    sp = np.maximum(rp.std(0) * corr, PRESSURE_NOISE_M)
    sf = max(float(rf.std() * corr), 0.5)
    # step-to-step changes: blind to slow day-to-day demand swings, sharp for bursts
    dsp = np.maximum(_step(rp).std(0), PRESSURE_NOISE_M)
    dsf = max(float(_step(rf).std()), 0.5)
    return {"p": prof_p, "f": prof_f, "sp": sp.astype(np.float32), "sf": sf,
            "dsp": dsp.astype(np.float32), "dsf": dsf}


def residuals(p: np.ndarray, f: np.ndarray, ref: dict, start_step: int):
    """Residuals vs reference. Returns (rp metres [T,K], rf percent [T], z [T,K+1])."""
    tod = (np.arange(len(p)) + start_step) % STEPS_PER_DAY
    rp = p - ref["p"][tod]
    rf = (f - ref["f"][tod]) / ref["f"][tod] * 100
    level = np.concatenate([rp / ref["sp"], (rf / ref["sf"])[:, None]], 1)
    step = np.concatenate([_step(rp) / ref["dsp"], (_step(rf) / ref["dsf"])[:, None]], 1)
    z = np.concatenate([level, step], 1)
    return rp.astype(np.float32), rf.astype(np.float32), np.clip(z, -30, 30).astype(np.float32)


def _step(r: np.ndarray) -> np.ndarray:
    """Change since the previous step (zero for the first step)."""
    return np.diff(r, axis=0, prepend=r[:1]).astype(np.float32)


def step2(x: np.ndarray) -> np.ndarray:
    """Mean of the last 2 steps minus mean of the 4 steps before (stays high ~2 h after a jump)."""
    c = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    out = np.zeros(len(x), np.float32)
    t = np.arange(5, len(x))
    out[t] = (c[t + 1] - c[t - 1]) / 2 - (c[t - 1] - c[t - 5]) / 4
    return out


def windows(z: np.ndarray) -> np.ndarray:
    """Sliding windows of the last WINDOW steps, flattened: [T-WINDOW+1, WINDOW*C]."""
    T, C = z.shape
    idx = np.arange(WINDOW)[None, :] + np.arange(T - WINDOW + 1)[:, None]
    return z[idx].reshape(-1, WINDOW * C)


FEATURE_NAMES = [
    "p_mean", "p_min", "p_spread", "p_single", "p_jump", "p_slope", "p_recovery",
    "p_flat", "p_spiky", "p_zero",
    "f_mean", "f_max", "f_jump", "f_slope", "f_recovery",
    "p_per_flow", "n_steps", "f_step_ratio", "p_step_ratio",
]


def event_features(rp: np.ndarray, rf: np.ndarray, raw_p: np.ndarray, prev_rp: np.ndarray,
                   prev_rf: np.ndarray) -> np.ndarray:
    """Describe an event window (after the alarm) for the classifier.

    rp [H,K] pressure residuals (m), rf [H] flow residuals (%), raw_p [H,K] raw readings,
    prev_*: the two steps before the window (to measure the size of the first jump).
    """
    H = len(rp)
    mean_k = rp.mean(0)                                   # per-sensor mean shift
    p_mean = float(mean_k.mean())
    order = np.argsort(np.abs(mean_k))
    single = float(np.abs(mean_k[order[-1]]) - np.abs(mean_k[order[:-1]]).mean())
    pm_series = rp.mean(1)
    t = np.arange(H) - (H - 1) / 2
    slope = lambda y: float((t * y).sum() / max((t * t).sum(), 1e-9))
    third = max(H // 3, 1)
    p_jump = float(pm_series[0] - prev_rp.mean())
    f_jump = float(rf[0] - prev_rf.mean())
    diffs = np.abs(np.diff(raw_p, axis=0)) if H > 1 else np.zeros((1, rp.shape[1]))
    flat = float((diffs < 1e-4).mean(0).max())
    spiky = float((np.abs(np.diff(rp, axis=0)) if H > 1 else np.zeros((1, 1))).max())
    zero = float((raw_p < 1.0).mean())
    f_mean = float(rf.mean())
    return np.array([
        p_mean, float(rp.min()), float(mean_k.std()), single, p_jump, slope(pm_series),
        float(np.abs(pm_series[-third:]).mean() / (np.abs(pm_series).max() + 1e-6)),
        flat, spiky, zero,
        f_mean, float(rf.max()), f_jump, slope(rf),
        float(np.abs(rf[-third:]).mean() / (np.abs(rf).max() + 1e-6)),
        p_mean / (abs(f_mean) + 1.0), float(H),
        _step_ratio(np.concatenate([prev_rf, rf])),
        _step_ratio(np.concatenate([prev_rp.mean(1), pm_series])),
    ], np.float32)


def _step_ratio(y: np.ndarray) -> float:
    """Largest single step / total change: ~1 for a burst, small for a slow ramp."""
    if len(y) < 2:
        return 0.0
    return float(np.abs(np.diff(y)).max() / (abs(float(y.max() - y.min())) + 1e-6))
