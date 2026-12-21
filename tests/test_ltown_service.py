"""L-Town: API, IoT messages, alerts, restart, agent. Run: pytest tests/test_ltown_service.py -q"""
from datetime import datetime, timedelta

import numpy as np
import pytest
from fastapi.testclient import TestClient

from agents.agent import OpsAgent
from dataset import simulate_ltown as sim
from dataset.config import LEAK_CLASSES, LTOWN_PRESSURE
from middleware import iot, service
from middleware.app import app
from middleware.replay import _ltown_frame, iotda_messages

T0 = datetime(2027, 1, 11)
ON, OFF = 15 * 48 + 20, 18 * 48


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def data():
    """15 normal days, a 25 m3/h burst at n500 for 3 days, then the repair and 2 more days."""
    eng = sim.Engine()
    kw, lab = sim.build(np.random.default_rng(5), eng, None, days=20)
    kw["D"][ON:OFF, eng.nodes.index("n500")] += 25
    x = sim.measure(eng.run(**kw), lab, np.random.default_rng(6))
    eng.close()
    return x


def send(client, x, a, b, district="D1"):
    out = []
    for t in range(a, b):
        r = client.post("/api/readings", json={**_ltown_frame(T0 + timedelta(minutes=30 * t), x[t]), "district": district}).json()
        assert r["accepted"], r
        if r["alert"]:
            out.append(r["alert"])
    return out


@pytest.fixture(scope="module")
def story(client, data):
    first = send(client, data, 0, ON + 10)
    service._service = None                      # the API restarts in the middle of the event
    during = send(client, data, ON + 10, OFF)
    after = send(client, data, OFF, len(data))
    return first, during, after


def test_burst_gives_one_leak_alert_across_a_restart(client, story):
    first, during, _ = story
    assert first and first[0]["opened_at"] >= (T0 + timedelta(minutes=30 * ON)).isoformat()
    assert {a["id"] for a in first + during} == {first[0]["id"]}
    a = during[-1]
    assert a["cls"] in LEAK_CLASSES and a["status"] == "open" and a["details"]["ongoing"]
    assert 10 < a["details"]["candidates"][0]["est_size_m3h"] < 50


def test_repair_closes_the_alert(client, story):
    a = client.get(f"/api/alerts/{story[0][0]['id']}").json()
    assert a["status"] == "resolved" and a["details"]["repaired_at"] and a["closed_at"]


def test_duplicate_frame_is_refused_and_gap_is_bridged(client, data, story):
    fr = _ltown_frame(T0 + timedelta(minutes=30 * (len(data) - 1)), data[-1])
    assert not client.post("/api/readings", json=fr).json()["accepted"]
    mon = service.get_service().monitors["D1"]
    before = mon.t
    fr["ts"] = (T0 + timedelta(minutes=30 * (len(data) + 3))).isoformat()
    assert client.post("/api/readings", json=fr).json()["accepted"] and mon.t == before + 4


def test_one_report_per_minute_gives_one_frame_per_slot(data):
    frames = []
    for minute in range(0, 121):
        fr = _ltown_frame(T0 + timedelta(minutes=minute), data[minute // 30])
        for m in iotda_messages(fr):
            for r in iot.parse_iotda(m):
                f = iot.add_reading(r, LTOWN_PRESSURE, district="MIN")
                frames += [f] if f else []
    assert len(frames) == 4 and all(not f["missing"] for f in frames)
    assert frames[1]["pressures"]["n1"] == pytest.approx(data[1, 0], abs=0.01)
    assert frames[1]["flow_m3h"] == pytest.approx(data[1, 33], abs=0.02)


def test_silent_station_does_not_block_and_late_report_is_ignored(client, data):
    def push(t, skip=None):
        fr = _ltown_frame(T0 + timedelta(days=400, minutes=30 * t), data[t])
        out = []
        for m in iotda_messages(fr):
            if m["notify_data"]["header"]["node_id"] != skip:
                out += client.post("/iot/iotda", json=m).json()["frames"]
        return out
    push(0, skip="AQ-n54")
    r = push(1)
    assert len(r) == 1 and r[0]["accepted"] and r[0]["missing"] == ["n54"]
    assert push(0) == []


def test_network_isolation_kpis_and_dashboard(client, story):
    net = client.get("/api/network").json()
    assert len(net["nodes"]) == 785 and len(net["pipes"]) == 909 and len(net["stations"]) == 33 and "L-Town" in net["note"]
    iso = client.get("/api/isolate/n500").json()
    assert iso["close_pipes"] and "n500" in iso["nodes_without_water"]
    assert client.get("/api/isolate/nope").status_code == 404
    k = client.get("/api/kpis").json()
    assert k["stations"] == 33 and k["confirmed_leaks"] >= 1
    assert "SABIL" in client.get("/").text
    assert len(client.get("/api/stations").json()) == 33


def test_agent_understands_ltown_nodes(client, story):
    r = OpsAgent().chat("which valves should I close to isolate n500?")
    assert "n500" in r["reply"] and r["tool_calls"][-1]["args"] == {"node": "n500"}
    e = OpsAgent().chat(f"why was alert {story[0][0]['id']} raised?")
    assert any(c["tool"] == "explain_alert" for c in e["tool_calls"]) and "leak" in e["reply"] or "burst" in e["reply"]


def test_alert_does_not_flicker(client, monkeypatch):
    """January 2019: single readings changed the class of a burst, and every change back sent a new message."""
    svc, sent = service.get_service(), []
    monkeypatch.setattr(service.notify, "send", lambda *a, **k: sent.append(a))
    svc.t0["flicker"] = T0
    def ev(cls, step, **more):
        return svc._handle_event("flicker", {"start_step": 100, "step": step, "cls": cls, "confidence": .6, "proba": {}, "candidates": [],
                                             "kind": "new", "leak_id": None, "score": 2.0, **more})
    assert ev("burst", 100)["priority"] == "critical"
    for t in range(101, 107):
        assert ev("unusual_consumption" if t % 2 else "burst", t)["cls"] == "burst"
    assert len(sent) == 1
    assert [ev("unusual_consumption", 107 + i)["cls"] for i in range(9)][-1] == "unusual_consumption"      # it lasts: accept it
    assert ev("burst", 120)["cls"] == "burst" and len(sent) == 1
    assert ev("unusual_consumption", 121, closed_step=121)["status"] == "closed"


def test_live_events_and_leak_popup(client, story):
    aid = story[0][0]["id"]
    ev = [e for e in client.get("/api/events?after=0").json()["events"] if e["type"] == "alert" and e["alert"]["id"] == aid]
    assert ev and ev[0]["why"] == "new" and any(e["siren"] for e in ev)
    c = client.get(f"/api/alerts/{aid}/context").json()
    assert len(c["stations"]) == 33 and c["stations"][0]["distance_m"] <= c["stations"][-1]["distance_m"]
    assert c["zone"] and c["isolation"]["close_pipes"] and 10 < c["leak"]["est_size_m3h"] < 40
    assert len(c["series"]["pressures"]) == 3 and c["score"]["threshold"] == 1.0
    st = client.get("/api/stations").json()
    assert [s["node"] for s in st] == LTOWN_PRESSURE
    page = client.get(f"/api/stations/{LTOWN_PRESSURE[0]}?last=48").json()
    assert len(page["normal_low"]) == 48 and page["normal_low"][0] < page["normal_high"][0]


def test_replaying_the_same_days_opens_a_new_alert(client, data):
    """Demo case: the scenario is played again while the API keeps running."""
    a = send(client, data, 0, ON + 60, district="R")
    b = send(client, data, 0, ON + 60, district="R")
    assert a and b and a[0]["id"] != b[0]["id"] and b[-1]["cls"] in LEAK_CLASSES
    assert client.get(f"/api/alerts/{a[0]['id']}").json()["details"]["leak_id"] is None


def test_growth_of_a_leak_closed_by_the_operator_is_reported_again(client):
    svc = service.get_service()
    svc.t0["G"] = T0
    ev = {"start_step": 10, "step": 58, "cls": "burst", "confidence": .8, "proba": {}, "candidates": [], "score": 2.0,
          "leak_id": 77, "settled_step": 58}
    a = svc._handle_event("G", {**ev, "kind": "new"})
    assert svc._handle_event("G", {**ev, "kind": "growth", "start_step": 90, "step": 138, "settled_step": 138})["id"] == a["id"]
    client.post(f"/api/alerts/{a['id']}/feedback", json={"verdict": "resolved"})
    b = svc._handle_event("G", {**ev, "kind": "growth", "start_step": 200, "step": 248, "settled_step": 248})
    assert b["id"] != a["id"] and b["status"] == "open"
