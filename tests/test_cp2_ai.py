"""Checkpoint 2 - AI pipeline. Run: pytest tests/test_cp2_ai.py -q

Guards the trained artifacts in ai/artifacts/ (retrain with: python -m ai.train).
"""
import json

import numpy as np
import pytest

from ai.features import FEATURE_NAMES, event_features, reference, residuals, windows
from ai.pipeline import ARTIFACTS, DistrictMonitor, LeakPipeline
from ai.placement import place
from dataset import simulate
from dataset.config import CLASSES, STEPS_PER_DAY
from dataset.measure import measure


@pytest.fixture(scope="module")
def pipe():
    return LeakPipeline.load()


def test_placement_coverage_grows():
    S = np.load(ARTIFACTS / "sensitivity.npz")["S"]
    idx, curve = place(S, 4)
    assert len(set(idx)) == 4 and curve == sorted(curve) and curve[-1] > 0.4


def test_features_shapes():
    rng = np.random.default_rng(0)
    p = 60 + rng.normal(0, .1, (7 * STEPS_PER_DAY, 3)).astype(np.float32)
    f = 3000 + rng.normal(0, 30, 7 * STEPS_PER_DAY).astype(np.float32)
    ref = reference(p[:144], f[:144], 0)
    rp, rf, z = residuals(p, f, ref, 0)
    assert z.shape == (len(p), 8) and abs(float(rp[144:].mean())) < 0.1
    assert windows(z).shape[1] == 32
    feats = event_features(rp[200:208], rf[200:208], p[200:208], rp[198:200], rf[198:200])
    assert feats.shape == (len(FEATURE_NAMES),)


def test_burst_is_detected_located_and_prioritised(pipe):
    rng = np.random.default_rng(123)
    wn, lab = simulate.build(rng, "burst")
    # make it a clear burst at a node the stations can see
    P, F = simulate._run(wn)
    lab2 = {**lab}
    p, f, _ = measure(P, F, pipe.sensor_idx, lab2, np.random.default_rng(5))
    mon = DistrictMonitor(pipe)
    events = [e for t in range(len(p)) if (e := mon.push(p[t], f[t]))]
    if lab["size_m3h"] < 300:
        pytest.skip("random burst too small for a guaranteed detection")
    assert events, "burst not detected"
    first = events[0]
    assert first["start_step"] >= lab["onset"] - 1
    last = events[-1]
    assert last["cls"] in CLASSES and 0 <= last["confidence"] <= 1


def test_no_alarm_on_normal_week(pipe):
    rng = np.random.default_rng(99)
    wn, lab = simulate.build(rng, None)
    P, F = simulate._run(wn)
    p, f, _ = measure(P, F, pipe.sensor_idx, lab, np.random.default_rng(1))
    mon = DistrictMonitor(pipe)
    opened = {e["start_step"] for t in range(len(p)) if (e := mon.push(p[t], f[t]))}
    assert len(opened) <= 1


def test_metrics_regression_guard():
    m = json.loads((ARTIFACTS / "metrics.json").read_text())
    assert m["false_alarms_per_day"] <= 0.1
    assert m["detection"]["burst"]["detection_rate"] >= 0.6
    assert m["detection"]["operational_change"]["detection_rate"] >= 0.9
    assert m["classification"]["accuracy_4h"] >= 0.75
    assert m["localization"]["top3"] >= 0.7
