"""Incident agent: verify -> propose -> act after approval -> follow up. Run: pytest tests/test_incident_agent.py -q"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agents import incident
from agents.agent import OpsAgent
from middleware import notify
from middleware.app import app
from middleware.db import Alert, Reading, session, utcnow
from middleware.replay import frames
from middleware.service import get_service

D = "INC"


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def run(client):
    """The demo burst up to its alert, and the frames that follow it (the leak is still there)."""
    src = frames("burst", 10, datetime(2027, 1, 11))
    for _, fr in src:
        r = client.post("/api/readings", json={**fr, "district": D}).json()
        if r["alert"]:
            break
    return r["alert"], [fr for _, (_, fr) in zip(range(incident.RECOVERY_FRAMES), src)]


def sent(aid, word):
    return [n for n in notify.SENT if n["alert_id"] == aid and word in n["subject"]]


def fake_alert(a, **details):
    with session() as s:
        x = Alert(district=D, opened_at=datetime.fromisoformat(a["opened_at"]), updated_at=utcnow(), cls="burst",
                  priority="critical", confidence=.8, details={**a["details"], **details})
        s.add(x)
        s.commit()
        return x.id


def test_burst_gets_a_proposed_card_and_nothing_is_sent(client, run):
    a = run[0]
    inc = incident.respond(a["id"])                   # also started in a thread by the alert: only one is kept
    assert inc["status"] == "proposed" and inc["decision"] == "raise", inc["why"]
    assert [c["check"] for c in inc["checks"]] == ["Santé des stations", "Manœuvres récentes", "Stations voisines", "Alertes passées"]
    assert inc["plan"]["node"] == a["details"]["candidates"][0]["node"] and inc["plan"]["close_pipes"]
    assert "INTERVENTION" in inc["plan"]["sms"] and len(inc["stations"]) == 3
    assert [e["who"] for e in inc["timeline"]] == ["verify", "dispatch"]
    assert not client.get(f"/api/alerts/{a['id']}").json()["work_orders"] and not sent(a["id"], "INTERVENTION")
    ev = [e for e in client.get("/api/events?after=0").json()["events"] if e["type"] == "incident" and e["alert"]["id"] == a["id"]]
    assert len(ev) == 1 and ev[0]["incident"]["status"] == "proposed"


def test_broken_sensor_near_the_leak_lowers_the_decision(run):
    a = run[0]
    near = incident.verify(a["id"])["stations"][0]
    xid = fake_alert(a, faulty_sensor=near)
    v = incident.verify(xid)
    assert v["decision"] == "lower" and f"AQ-{near}" in v["why"]
    with session() as s:
        s.delete(s.get(Alert, xid))
        s.commit()


def test_approve_then_reminder_escalation_and_reopen(client, run):
    a, rest = run
    aid = a["id"]
    inc = client.post(f"/api/alerts/{aid}/incident", json={"action": "approve"}).json()
    assert inc["status"] == "approved"
    assert client.post(f"/api/alerts/{aid}/incident", json={"action": "approve"}).status_code == 409
    wos = client.get(f"/api/alerts/{aid}").json()["work_orders"]
    assert len(wos) == 1 and wos[0]["instructions"] == inc["plan"]["work_order_text"] and len(sent(aid, "INTERVENTION")) == 1

    t0 = utcnow()
    incident.follow_up_tick(t0 + timedelta(minutes=5))
    assert not sent(aid, "RAPPEL")
    incident.follow_up_tick(t0 + timedelta(minutes=20))
    assert len(sent(aid, "RAPPEL")) == 1
    incident.follow_up_tick(t0 + timedelta(minutes=50))
    incident.follow_up_tick(t0 + timedelta(minutes=55))
    assert len(sent(aid, "ESCALADE")) == 1 and len(sent(aid, "RAPPEL")) == 1

    get_service().update_work_order(wos[0]["id"], "en_route")        # the team accepted: no pressure check yet
    incident.follow_up_tick(t0 + timedelta(minutes=58))
    assert "done_ts" not in client.get(f"/api/alerts/{aid}").json()["details"]["incident"]["follow"]

    client.patch(f"/api/workorders/{wos[0]['id']}", json={"status": "done"})
    incident.follow_up_tick(t0 + timedelta(hours=1))
    for fr in rest:
        client.post("/api/readings", json={**fr, "district": D})
    incident.follow_up_tick(t0 + timedelta(hours=3))
    al = client.get(f"/api/alerts/{aid}").json()
    assert al["status"] == "open" and al["details"]["incident"]["status"] == "reopened"


def test_edit_after_reopen_then_recovery_closes(client, run):
    a, rest = run
    aid = a["id"]
    inc = client.post(f"/api/alerts/{aid}/incident", json={"action": "edit", "text": "Chercher la fuite près de la vanne."}).json()
    w = client.get(f"/api/alerts/{aid}").json()["work_orders"][-1]
    assert inc["status"] == "approved" and w["instructions"] == "Chercher la fuite près de la vanne."
    client.patch(f"/api/workorders/{w['id']}", json={"status": "done"})
    incident.follow_up_tick()
    last = datetime.fromisoformat(rest[-1]["ts"])
    with session() as s:                              # the repair worked: the next frames look like two days before
        for k in range(1, incident.RECOVERY_FRAMES + 1):
            ts = last + timedelta(minutes=30 * k)
            old = s.scalars(select(Reading).where(Reading.district == D, Reading.ts == ts - timedelta(days=2))).one()
            s.add(Reading(district=D, ts=ts, pressures=old.pressures, flow_m3h=old.flow_m3h, score=0.0))
        s.commit()
    incident.follow_up_tick()
    inc = client.get(f"/api/alerts/{aid}").json()["details"]["incident"]
    assert inc["status"] == "closed", inc["timeline"][-1]


def test_reject_records_a_false_alarm_and_chat_explains(client, run):
    a = run[0]
    xid = fake_alert(a)
    incident.respond(xid)
    inc = client.post(f"/api/alerts/{xid}/incident", json={"action": "reject", "reason": "essai de vanne", "false_alarm": True}).json()
    assert inc["status"] == "rejected" and "essai de vanne" in inc["timeline"][-1]["text"]
    x = client.get(f"/api/alerts/{xid}").json()
    assert x["status"] == "false_alarm" and not x["work_orders"]
    assert client.post("/api/alerts/999999/incident", json={"action": "approve"}).status_code == 404
    r = OpsAgent().chat(f"qu'a fait l'agent pour l'incident {a['id']} ?")
    assert r["tool_calls"][-1]["tool"] == "get_incident" and "[closed]" in r["reply"]
