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


def test_live_event_with_siren_for_burst(client, burst_run):
    ev = client.get("/api/events?after=0").json()
    alerts = [e for e in ev["events"] if e["type"] == "alert"]
    assert alerts and ev["last"] >= alerts[-1]["seq"]
    burst = [e for e in alerts if e["alert"]["cls"] == "burst"]
    assert burst and burst[0]["siren"] == "burst" and burst[0]["why"] in ("new", "escalated")
    assert client.get(f"/api/events?after={ev['last']}").json()["events"] == []


def test_leak_zone_context(client, burst_run):
    aid = burst_run[1][0]["id"]
    c = client.get(f"/api/alerts/{aid}/context").json()
    assert c["alert"]["id"] == aid and c["leak"]["node"] and c["leak"]["est_size_m3h"] > 0
    assert c["zone"] and c["zone"][0]["pipes"] and c["isolation"]["close_pipes"]
    st = c["stations"]
    assert len(st) == 6 and st[0]["distance_m"] <= st[-1]["distance_m"]
    assert all(s["pressure_m"] is not None for s in st)
    assert c["flow"]["now_m3h"] > 0 and c["score"]["threshold"] > 0
    assert len(c["series"]["ts"]) > 48 and len(c["series"]["pressures"]) == 3
    assert {h["id"] for h in c["huawei"]} == {"iotda", "dcs", "modelarts", "rds", "smn", "maas"}
    assert sum(c["classification"].values()) > 0.99
    assert client.get("/api/alerts/99999/context").status_code == 404


def test_iotda_telemetry_kept_for_popup():
    fr = {"district": "D1", "ts": "2027-02-01T10:00:00", "pressures": {"31": 50.0}, "flow_m3h": 4000.0,
          "telemetry": {"31": {"vibration": 0.42, "max_drop_bar_s": -1.2, "battery_v": 3.8, "rssi_dbm": -101, "temp_c": 21.0}}}
    for m in iotda_messages(fr):
        for r in iot.parse_iotda(m):
            iot.add_reading(r, ["31"], district="T3")
    from middleware.cache import cache
    assert cache.get("stations")["AQ-31"]["vibration"] == 0.42
    assert cache.get("telemetry:AQ-31")[-1]["max_drop_bar_s"] == -1.2


def test_second_replay_opens_new_alert_with_siren(client, burst_run):
    from middleware.service import get_service
    pipe = get_service().pipe
    last = client.get("/api/events").json()["last"]
    new = []
    for _, fr in frames("burst", 21, pipe.sensor_idx, pipe.sensors, datetime(2027, 1, 11)):
        r = client.post("/api/readings", json=fr).json()
        if r["alert"] and r["alert"]["id"] not in new and r["alert"]["id"] != burst_run[1][0]["id"]:
            new.append(r["alert"]["id"])
    assert new, "replaying the same week did not open a new alert"
    ev = client.get(f"/api/events?after={last}").json()["events"]
    assert any(e["siren"] == "burst" for e in ev)
