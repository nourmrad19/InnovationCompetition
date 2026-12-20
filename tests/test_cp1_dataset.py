"""Checkpoint 1 - dataset. Run: pytest tests/test_cp1_dataset.py -q"""
import json

import numpy as np
import pytest

from dataset import simulate
from dataset.config import CLASSES, DATA_DIR, SIM_DAYS, STEPS_PER_DAY
from dataset.measure import measure


def test_simulator_builds_every_class(tmp_path):
    rng = np.random.default_rng(1)
    for cls in [None, *CLASSES]:
        wn, lab = simulate.build(rng, cls)
        p, f = simulate._run(wn)
        assert p.shape == (SIM_DAYS * STEPS_PER_DAY, 31)
        assert np.isfinite(p).all() and (p > 0).all(), cls
        assert lab["cls"] == (cls or "normal")


def test_burst_increases_inlet_flow():
    rng = np.random.default_rng(3)
    wn, lab = simulate.build(rng, "burst")
    p, f = simulate._run(wn)
    t0 = lab["onset"]
    before = f[t0 - STEPS_PER_DAY]          # same time of day, one day earlier
    assert f[t0] - before > 0.5 * lab["size_m3h"]


def test_sensor_fault_applied_to_one_sensor():
    rng = np.random.default_rng(0)
    T = SIM_DAYS * STEPS_PER_DAY
    p = np.full((T, 31), 60.0, np.float32)
    lab = {"cls": "sensor_fault", "onset": 200, "detail": {"fault": "dead", "slot": 4, "drift_m_per_day": 1}}
    pm, fm, k = measure(p, np.full(T, 3000.0, np.float32), [0, 5, 9], lab, rng)
    assert k == 4 % 3 and (pm[200:, k] == 0).all() and pm[:200, k].mean() > 50


@pytest.mark.skipif(not (DATA_DIR / "scenarios.json").exists(), reason="run python -m dataset.simulate")
def test_generated_dataset_is_balanced():
    labels = json.loads((DATA_DIR / "scenarios.json").read_text())
    counts = {c: sum(l["cls"] == c for l in labels) for c in ["normal", *CLASSES]}
    assert all(v >= 20 for v in counts.values()), counts
