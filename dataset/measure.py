"""Turn true hydraulics into what AquaLeak stations would actually report.

Adds sensor noise and, for 'sensor_fault' scenarios, the fault itself. Used both for
training and for the replay tool that feeds the API like real stations.
"""
from __future__ import annotations

import numpy as np

from dataset.config import FLOW_NOISE_REL, PRESSURE_NOISE_M, STEPS_PER_DAY


def measure(p_true: np.ndarray, f_true: np.ndarray, sensor_idx: list[int], label: dict,
            rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray, int | None]:
    """Return (pressures[T, K], inlet_flow[T], faulty_sensor_position or None)."""
    p = p_true[:, sensor_idx].astype(np.float64) + rng.normal(0, PRESSURE_NOISE_M, (len(p_true), len(sensor_idx)))
    f = f_true * (1 + rng.normal(0, FLOW_NOISE_REL, len(f_true)))
    faulty = None
    if label.get("cls") == "sensor_fault":
        d = label["detail"]
        k = d["slot"] % len(sensor_idx)
        t0 = label["onset"]
        kind = d["fault"]
        if kind == "stuck":
            p[t0:, k] = p[t0, k]
        elif kind == "drift":
            p[t0:, k] += d["drift_m_per_day"] * np.arange(len(p) - t0) / STEPS_PER_DAY
        elif kind == "dead":
            p[t0:, k] = 0.0
        elif kind == "spikes":
            idx = np.arange(t0, len(p))
            hit = idx[rng.random(len(idx)) < 0.25]
            p[hit, k] += rng.choice([-1, 1], len(hit)) * rng.uniform(8, 20, len(hit))
        faulty = k
    return p.astype(np.float32), f.astype(np.float32), faulty
