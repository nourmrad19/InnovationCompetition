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
    assert "fermer les conduites" in w["instructions"]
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


def test_dashboard_stations_and_station_page(client, burst_run):
    st = client.get("/api/stations").json()
    pipe = __import__("middleware.service", fromlist=["x"]).get_service().pipe
    assert [s["node"] for s in st] == pipe.sensors
    assert all(s["last_seen"] and s["state"] in ("ok", "low_battery", "weak_signal", "stale", "sensor_fault") for s in st)
    page = client.get(f"/api/stations/{pipe.sensors[0]}?last=48").json()
    assert len(page["pressure_m"]) == 48 and len(page["normal_low"]) == 48 and page["stats"]["min"] > 0
    assert client.get("/api/stations/does-not-exist").status_code == 404


def test_station_health_flags_from_iotda(client):
    iot.add_reading({"device": "AQ-31", "ts": datetime(2027, 1, 18), "pressure_m": 40.0,
                     "battery_v": 3.2, "rssi_dbm": -120}, ["31"], district="T2")
    s = next(x for x in client.get("/api/stations").json() if x["node"] == "31")
    assert "low_battery" in s["issues"] and "weak_signal" in s["issues"] and s["source"] == "iotda"


def test_work_order_progress_resolves_alert(client, burst_run):
    aid = burst_run[1][0]["id"]
    client.post(f"/api/alerts/{aid}/feedback", json={"verdict": "confirmed"})
    w = client.post("/api/workorders", json={"alert_id": aid, "team": "Équipe B"}).json()
    assert client.patch(f"/api/workorders/{w['id']}", json={"status": "on_site"}).json()["status"] == "on_site"
    assert client.patch(f"/api/workorders/{w['id']}", json={"status": "done"}).json()["status"] == "done"
    assert client.get(f"/api/alerts/{aid}").json()["status"] == "resolved"
    listed = client.get("/api/workorders").json()
    assert listed[0]["alert"]["cls"] == "burst"
    assert client.patch(f"/api/workorders/{w['id']}", json={"status": "bogus"}).status_code == 422
    assert client.patch("/api/workorders/99999", json={"status": "done"}).status_code == 404


def test_notifications_and_cloud_status(client, burst_run):
    n = client.get("/api/notifications").json()
    assert n and n[0]["priority"] and n[0]["channel"] == "console"
    svc = {s["id"]: s for s in client.get("/api/system").json()["services"]}
    assert set(svc) == {"iotda", "rds", "dcs", "smn", "maas", "modelarts"}
    assert not svc["rds"]["cloud"] and not svc["smn"]["cloud"] and not svc["iotda"]["cloud"]   # tests run fully local


def test_network_health_and_water_lost(client, burst_run):
    h = client.get("/api/health/network").json()
    assert 0 <= h["score"] <= 100 and h["level"] in ("bon", "surveillé", "dégradé")
    k = client.get("/api/kpis").json()
    assert k["health"]["score"] == h["score"] and k["water_lost_open_m3"] >= 0
