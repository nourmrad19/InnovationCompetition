"""Field work: team dispatch, GPS follow-up to the leak, mission done, SMS to residents of the zone."""
import pytest
from fastapi.testclient import TestClient

from middleware.app import app
from middleware.db import Alert, init_db, session, utcnow
from middleware.field import ARRIVE_M, haversine_m
from middleware.service import get_service


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def alert_id():
    init_db()
    with session() as s:
        a = Alert(district="D1", opened_at=utcnow(), updated_at=utcnow(), cls="burst", priority="critical",
                  confidence=0.9, status="open",
                  details={"candidates": [{"node": "n500", "score": 0.8, "est_size_m3h": 25.0},
                                          {"node": "n501", "score": 0.1, "est_size_m3h": 20.0}]})
        s.add(a)
        s.commit()
        return a.id


def test_teams_are_seeded_with_distance_to_the_leak(client, alert_id):
    t = client.get(f"/api/teams?alert_id={alert_id}").json()
    assert len(t) >= 3 and all(x["distance_m"] > 0 and x["eta_min"] >= 0 for x in t if not x["busy"])
    free = [x for x in t if not x["busy"]]
    assert free == sorted(free, key=lambda x: x["distance_m"])


def test_mission_from_dispatch_to_done(client, alert_id):
    team = next(x for x in client.get(f"/api/teams?alert_id={alert_id}").json() if not x["busy"])
    wo = client.post("/api/missions", json={"alert_id": alert_id, "team_id": team["id"]}).json()
    assert wo["team"] == team["name"] and wo["tech_url"].startswith(f"/tech/{wo['id']}?t=")
    tok = wo["token"]
    busy = {x["name"]: x["busy"] for x in client.get("/api/teams").json()}
    assert busy[team["name"]]

    m = client.get(f"/api/missions/{wo['id']}").json()
    assert m["leak"]["node"] == "n500" and "google.com/maps" in m["google"]["navigate"]
    assert m["google"]["embed"].endswith("output=embed")

    # bad link refused
    assert client.post(f"/api/missions/{wo['id']}/position", json={"lat": 1, "lon": 1, "t": "x"}).status_code == 403

    route = client.get(f"/api/missions/{wo['id']}/route").json()
    assert len(route) >= 2
    r = client.post(f"/api/missions/{wo['id']}/position", json={**route[0], "t": tok}).json()
    assert r["status"] == "en_route"
    leak = (m["leak"]["lat"], m["leak"]["lon"])
    for p in route[1:]:
        r = client.post(f"/api/missions/{wo['id']}/position", json={**p, "t": tok}).json()
    assert haversine_m((route[-1]["lat"], route[-1]["lon"]), leak) <= ARRIVE_M
    assert r["status"] == "on_site"

    done = client.post(f"/api/missions/{wo['id']}/status", json={"status": "done", "t": tok}).json()
    assert done["status"] == "done"
    m = client.get(f"/api/missions/{wo['id']}").json()
    assert [e["kind"] for e in m["events"]] == ["assigned", "link_sms", "en_route", "on_site", "done"]
    assert m["alert"]["status"] == "resolved"
    assert client.get("/tech/1").status_code == 200


def test_sms_to_residents_of_the_zone(client, alert_id, tmp_path):
    from middleware.settings import settings
    f = tmp_path / "residents.csv"
    f.write_text("node,phone,lang,name\n# comment line\nn500,+21655111222,both,Test\nn500,+216 55 111 333,ar,\n"
                 "*,+21655000000,en,Astreinte\nbadnode,+216,ar,\n", encoding="utf-8")
    object.__setattr__(settings, "residents_file", str(f))
    d = client.get(f"/api/alerts/{alert_id}/residents?hours=3&start=14:00").json()
    iso = get_service().isolate("n500")
    assert set(iso["nodes_without_water"]) <= set(d["nodes"]) and d["residents"] == 3      # 2 in the zone + "*"
    assert d["by_lang"] == {"ar": 1, "en": 1, "both": 1}
    assert "14:00" in d["text_en"] and "سبيل" in d["text_ar"] and "Danger" in d["text_en"]
    n = client.post(f"/api/alerts/{alert_id}/residents/notify",
                    json={"text_ar": d["text_ar"], "text_en": d["text_en"]}).json()
    assert n["recipients"] == 3 and n["sent"] == 3 and n["channel"] == "console"
    f.write_text("node,phone,lang,name\nn999999,+21655111222,ar,\n", encoding="utf-8")   # edited: picked up at once
    import os, time
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert client.get(f"/api/alerts/{alert_id}/residents").json()["residents"] == 0
    assert client.post("/api/residents/import", json={"csv": "x"}).status_code in (404, 405)   # no upload from the UI


def test_start_button_drives_the_team_to_the_leak_in_demo(client, alert_id, tmp_path):
    import time
    from middleware.settings import settings
    object.__setattr__(settings, "demo_drive_seconds", 3.0)
    try:
        team = next(x for x in client.get(f"/api/teams?alert_id={alert_id}").json() if not x["busy"])
        tf = tmp_path / "teams.csv"
        tf.write_text(f"name,leader,phone,vehicle\n{team['name']},Chef,+216 98 000 000,Camion\n", encoding="utf-8")
        object.__setattr__(settings, "teams_file", str(tf))
        assert next(t for t in client.get("/api/teams").json() if t["id"] == team["id"])["phone"] == "+21698000000"
        wo = client.post("/api/missions", json={"alert_id": alert_id, "team_id": team["id"]}).json()
        assert wo["sms"]["to"] == "+21698000000" and wo["sms"]["reason"] == "local"
        assert wo["sms"]["url"].endswith(wo["tech_url"]) and "google.com/maps/dir" in wo["sms"]["text"]
        assert client.post(f"/api/missions/{wo['id']}/start", json={"t": "bad"}).status_code == 403
        r = client.post(f"/api/missions/{wo['id']}/start", json={"t": wo["token"]}).json()
        assert r == {"status": "en_route", "mode": "demo", "seconds": 3.0}
        seen = []
        for _ in range(40):
            m = client.get(f"/api/missions/{wo['id']}").json()
            seen.append(m["distance_m"])
            if m["work_order"]["status"] == "on_site":
                break
            time.sleep(0.2)
        assert m["work_order"]["status"] == "on_site" and m["start_distance_m"] > seen[-1]
        assert [e["kind"] for e in m["events"]][:3] == ["assigned", "link_sms", "en_route"]
        client.post(f"/api/missions/{wo['id']}/status", json={"status": "done", "t": wo["token"]})
        late = client.post(f"/api/missions/{wo['id']}/position", json={"lat": 1, "lon": 1, "t": wo["token"]}).json()
        assert late["status"] == "done"            # positions after the end are ignored
    finally:
        object.__setattr__(settings, "demo_drive_seconds", 30.0)


def test_residents_summary_and_history(client, alert_id):
    s = client.get("/api/residents/summary").json()
    assert set(s) >= {"total", "file", "channel"} and s["channel"] == "console"
    h = client.get("/api/residents/notices").json()
    assert isinstance(h, list) and (not h or "alert" in h[0])
