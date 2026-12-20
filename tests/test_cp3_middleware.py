"""Checkpoint 3 - middleware API. Run: pytest tests/test_cp3_middleware.py -q"""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from middleware import iot
from middleware.app import app
from middleware.replay import frames, iotda_messages


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def burst_run(client):
    pipe = client.app and __import__("middleware.service", fromlist=["x"]).get_service().pipe
    alerts = []
    for lab, fr in frames("burst", 21, pipe.sensor_idx, pipe.sensors, datetime(2027, 1, 11)):
        r = client.post("/api/readings", json=fr).json()
        assert r["accepted"]
        if r["alert"]:
            alerts.append(r["alert"])
    return lab, alerts


def test_health_and_network(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and len(h["stations"]) >= 4
    net = client.get("/api/network").json()
    assert len(net["nodes"]) == 32 and len(net["pipes"]) == 34
    assert all(-90 < n["lat"] < 90 for n in net["nodes"])


def test_burst_creates_critical_alert(client, burst_run):
    lab, alerts = burst_run
    assert alerts, "no alert raised for the burst"
    a = client.get(f"/api/alerts/{alerts[0]['id']}").json()
    assert a["cls"] == "burst" and a["priority"] == "critical"
    assert a["details"]["candidates"], "burst alert has no location candidates"


def test_feedback_workorder_and_kpis(client, burst_run):
    aid = burst_run[1][0]["id"]
    w = client.post("/api/workorders", json={"alert_id": aid}).json()
    assert "close pipes" in w["instructions"]
    assert client.post(f"/api/alerts/{aid}/feedback", json={"verdict": "resolved"}).json()["status"] == "resolved"
    k = client.get("/api/kpis").json()
    assert k["confirmed_leaks"] >= 1 and k["notifications"]


def test_series_and_isolation(client, burst_run):
    s = client.get("/api/series/D1?last=48").json()
    assert len(s["flow_m3h"]) == 48 and s["threshold"] > 0
    iso = client.get("/api/isolate/20").json()
    assert iso["close_pipes"] and "20" in iso["nodes_without_water"]


def test_iotda_messages_build_frames():
    fr = {"district": "D1", "ts": "2027-01-11T10:30:00", "pressures": {"31": 50.0, "16": 51.0}, "flow_m3h": 4000.0}
    frame = None
    for m in iotda_messages(fr):
        for r in iot.parse_iotda(m):
            frame = iot.add_reading(r, ["31", "16"], district="T") or frame
    assert frame and frame["flow_m3h"] == 4000.0 and frame["pressures"]["16"] == 51.0
    assert frame["ts"] == datetime(2027, 1, 11, 10, 30)
