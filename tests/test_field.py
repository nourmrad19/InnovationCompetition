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
    assert [e["kind"] for e in m["events"]] == ["assigned", "en_route", "on_site", "done"]
    assert m["alert"]["status"] == "resolved"
    assert client.get("/tech/1").status_code == 200


def test_sms_to_residents_of_the_zone(client, alert_id):
    assert client.post("/api/residents/demo").json()["created"] > 0
    imp = client.post("/api/residents/import", json={"csv": "node,phone,lang,name\nn500,+21655111222,both,Test\n"
                                                             "n500,+21655111333,ar,\nbadnode,+216,ar,\n"}).json()
    assert imp == {"imported": 2, "rejected": 1}
    d = client.get(f"/api/alerts/{alert_id}/residents?hours=3&start=14:00").json()
    iso = get_service().isolate("n500")
    assert set(iso["nodes_without_water"]) <= set(d["nodes"]) and d["residents"] >= 2
    assert "14:00" in d["text_en"] and "سبيل" in d["text_ar"] and "Danger" in d["text_en"]
    n = client.post(f"/api/alerts/{alert_id}/residents/notify",
                    json={"text_ar": d["text_ar"], "text_en": d["text_en"]}).json()
    assert n["recipients"] == d["residents"] and n["sent"] == 2 and n["demo_skipped"] == d["residents"] - 2
    assert n["channel"] == "console"
