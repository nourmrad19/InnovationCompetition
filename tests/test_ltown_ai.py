"""L-Town: dataset, models and monitor. Run: pytest tests/test_ltown_ai.py -q"""
import json

import networkx as nx
import numpy as np
import pytest

from ai.ltown import ARTIFACTS, FEATURE_NAMES, LTownMonitor, LTownPipeline, drivers, fit
from dataset import battledim
from dataset import simulate_ltown as sim
from dataset.config import CLASSES, LEAK_CLASSES, LTOWN_RAW


@pytest.fixture(scope="module")
def pipe():
    return LTownPipeline.load()


@pytest.fixture(scope="module")
def eng():
    e = sim.Engine()
    yield e
    e.close()


@pytest.fixture(scope="module")
def burst(eng):
    """25 m3/h burst at node n500 after 15 normal days."""
    kw, lab = sim.build(np.random.default_rng(5), eng, None, days=18)
    on = 15 * 48 + 20
    kw["D"][on:, eng.nodes.index("n500")] += 25
    return sim.measure(eng.run(**kw), lab, np.random.default_rng(6)), on


def play(mon, x, a=0, b=None):
    return [e for t in range(a, b or len(x)) if (e := mon.push(x[t, :33], *x[t, 33:]))]


def test_simulator_builds_every_class(eng):
    for i, cls in enumerate([None, *CLASSES]):
        kw, lab = sim.build(np.random.default_rng(i), eng, cls, days=18)
        kw["D"] = kw["D"][:96]
        kw["valve"] = {v: s[:96] for v, s in kw.get("valve", {}).items()}
        x = eng.run(**kw)
        assert x.shape == (96, 36) and np.isfinite(x).all() and (x[:, :33] > 15).all(), cls
        assert lab["cls"] == (cls or "normal")


def test_every_valve_change_is_simulated_and_undone(eng):
    D = eng.demand(24)
    ref = eng.run(D)
    for v in eng.valves:
        assert np.abs(eng.run(D, valve={v: np.full(24, eng.set0[v] - 4.0)}) - ref)[:, :33].max() > 0.05, v
    assert np.allclose(eng.run(D), ref, atol=0.02)             # settings are back to normal


def test_reference_survives_a_pump_that_never_stops(pipe):
    """Regression test: in August 2018 the pump ran all week and a plain regression exploded."""
    rng = np.random.default_rng(0)
    F = np.column_stack([rng.uniform(80, 280, 336), 44 + rng.normal(0, .05, 336), 3 + rng.normal(0, .2, 336)])
    P = drivers(F) @ pipe.prior + rng.normal(0, .01, (336, 33))
    off = np.column_stack([rng.uniform(80, 280, 50), np.zeros(50), np.full(50, 3.0)])
    assert np.abs(drivers(off) @ (fit(P, F, pipe.prior) - pipe.prior)).max() < 0.2


def test_burst_is_detected_classified_and_located(pipe, burst):
    x, on = burst
    ev = play(LTownMonitor(pipe), x)
    assert ev and on <= ev[0]["start_step"] <= on + 6
    last = [e for e in ev if e.get("reason") == "settled"][0]
    assert last["cls"] in LEAK_CLASSES and last["kind"] == "new"
    G = battledim.graph()
    d = min(nx.shortest_path_length(G, "n500", c["node"], weight="length") for c in last["candidates"])
    assert d <= 300
    assert len(last["features"]) == len(FEATURE_NAMES)


def test_known_leak_is_not_reported_again_and_repair_is_seen(pipe, burst):
    x, on = burst
    mon = LTownMonitor(pipe)
    play(mon, x)
    assert len(mon.known) == 1 and mon.event is None           # still leaking, but the monitor is free again
    ev = play(mon, x[on - 96:on])                              # same time of day, without the leak
    assert ev and ev[-1]["kind"] == "repair" and not mon.known


def test_silent_sensors_and_gaps_do_not_stop_monitoring(pipe, burst):
    x, on = burst
    x = x.copy()
    x[:, 4] = np.nan                                           # never reports
    x[on - 60:, 9] = np.nan                                    # dies
    x[on - 100:on - 90] = np.nan                               # five hours without any data
    ev = play(LTownMonitor(pipe), x)
    assert ev and on <= ev[0]["start_step"] <= on + 6


def test_state_survives_a_restart(pipe, burst):
    x, on = burst
    a = LTownMonitor(pipe)
    play(a, x, 0, on + 10)                                     # stop in the middle of the event
    b = LTownMonitor.from_bytes(pipe, a.to_bytes())
    for t in range(on + 10, len(x)):
        ea, eb = a.push(x[t, :33], *x[t, 33:]), b.push(x[t, :33], *x[t, 33:])
        assert a.last_score == pytest.approx(b.last_score) and (ea is None) == (eb is None)
    assert len(a.known) == len(b.known) == 1


@pytest.mark.skipif(not (LTOWN_RAW / "2018_SCADA_Pressures.csv").exists(), reason="run python -m dataset.fetch")
def test_battledim_loader():
    y = battledim.load(2018)
    assert y.P.shape == (17520, 33) and y.F.shape == (17520, 3) and y.leaks.shape[1] == 14
    assert 20 < y.P.min() and y.P.max() < 80 and np.isfinite(y.F).all()


def slow_leak(pipe, node, size, days=110, on=60, ramp=40, seed=1):
    """Readings from the regression itself plus the leak signature: fast, and the truth is known."""
    rng, n = np.random.default_rng(seed), days * 48
    q = 160 + 60 * np.sin(np.arange(n) / 48 * 2 * np.pi) + rng.normal(0, 5, n)
    F = np.column_stack([q, np.where(np.arange(n) % 20 < 9, 44.0, 0.0), 3 + 0.5 * np.sin(np.arange(n) / 10)])
    grow = np.clip((np.arange(n) / 48 - on) / ramp, 0, 1)
    k = pipe.nodes.index(node)
    P = drivers(F) @ pipe.prior + rng.normal(0, .02, (n, 33)) + np.outer(grow * size / pipe.size, pipe.S[k])
    return np.column_stack([P, F])


def test_leak_that_grows_for_weeks_is_found(pipe):
    """The 14-day reference follows such a leak and never sees it; the drift check must."""
    x = slow_leak(pipe, "n500", 14)
    assert not [e for e in play(LTownMonitor(pipe, drift_level=1e9), x) if e["cls"] in LEAK_CLASSES]
    ev = [e for e in play(LTownMonitor(pipe), x) if e.get("slow_drift")]
    assert ev and ev[0]["kind"] == "new" and ev[0]["start_step"] > 60 * 48
    assert min(pipe.distance("n500", c["node"]) for c in ev[0]["candidates"]) <= 300
    assert all(e["kind"] == "growth" for e in ev[1:])          # further growth updates the same alert


def test_no_drift_alarm_without_leak_or_after_a_hidden_leak_is_repaired(pipe):
    assert not play(LTownMonitor(pipe), slow_leak(pipe, "n500", 0))
    x = slow_leak(pipe, "n500", 9, days=140)
    dry = slow_leak(pipe, "n500", 0, days=140)
    x[90 * 48:] = dry[90 * 48:]                                # repaired before anybody noticed it
    late = [e for e in play(LTownMonitor(pipe, drift_level=1e9), x)]
    mon = LTownMonitor(pipe)
    mon.p["drift_level"] = 1e9
    play(mon, x, 0, 95 * 48)
    mon.p["drift_level"] = pipe.meta["params"]["drift_level"]
    assert not [e for e in play(mon, x, 95 * 48) if e["cls"] in LEAK_CLASSES and e["kind"] == "new"], late


def test_impossible_classes_are_excluded(pipe):
    """2019: a change of many sensors was blamed on one of them, which was then ignored for months."""
    f = np.zeros(len(FEATURE_NAMES), np.float32)
    f[0], f[FEATURE_NAMES.index("single")] = 10, 2
    mon = LTownMonitor(pipe)
    w, no = np.ones(33), lambda *a: set(mon._impossible(*a))
    assert "sensor_fault" in no(1, .7, f, 4, np.zeros(33), w, 0, 1.0)
    f[FEATURE_NAMES.index("single")] = 30
    assert "sensor_fault" not in no(1, .7, f, 4, np.zeros(33), w, 0, 1.0)
    f[0] = 0.2
    assert LEAK_CLASSES <= no(1, .9, f, 4, np.zeros(33), w, 0, 1.0)
    assert LEAK_CLASSES <= no(-1, .99, f, 4, np.zeros(33), w, 0, 1.0)


def test_metrics_guard():
    """Do not publish a model that is worse than this."""
    m = json.loads((ARTIFACTS / "metrics.json").read_text())
    assert m["false_alarms_per_day"] <= 0.01 and m["slow_leaks"]["false_alarms"] <= 1
    assert m["detection"]["burst"]["detection_rate"] >= 0.85 and m["slow_leaks"]["detection_rate"] >= 0.6
    assert m["classification"]["leak_or_not_12h"] >= 0.9 and m["localization"]["within_300m_top3"] >= 0.85
    b = json.loads((ARTIFACTS / "battledim_metrics.json").read_text())
    assert b["2018"]["found"] >= 10 and b["2018"]["false_alarms"] == 0
    assert b["2019"]["found"] >= 10 and b["2019"]["false_alarms"] <= 2
