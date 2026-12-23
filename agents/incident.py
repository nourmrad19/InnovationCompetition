"""Incident agent: sense -> verify -> propose -> act after approval -> check the result.

On a new leak alert it runs the checks (verify), drafts the work order and the team SMS and proposes them on the
dashboard (respond). Nothing is sent before the operator approves (decide). Then it follows the work order until
the pressure near the leak is back to normal (follow_up_tick), or reopens the alert.

State of one incident: alert.details["incident"] =
    {status: proposed|approved|rejected|reopened|closed, checks, decision, why, stations, plan, follow, timeline}
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta

import httpx
import networkx as nx
import numpy as np
from sqlalchemy import select

from dataset.config import STEPS_PER_DAY
from middleware import events, notify
from middleware.db import Alert, Reading, WorkOrder, as_dict, session, utcnow
from middleware.service import get_service
from middleware.settings import settings

log = logging.getLogger("aqualeak.incident")

TICK_S = 60                                 # follow-up loop interval
REMIND_ASSIGNED = timedelta(minutes=15)     # work order not taken -> reminder to the team
ESCALATE_ASSIGNED = timedelta(minutes=45)   # still not taken -> supervisor
REMIND_ON_SITE = timedelta(hours=2)
RECOVERY_FRAMES = 4                         # frames after "done" before judging the repair
NEAR_DROP_M = -0.2                          # mean change of the 3 nearest stations that still means "leak"
PUMP_CHANGE_M3H = 10.0                      # pump flow vs the same hours the day before
OPS_WINDOW = timedelta(hours=6)             # an operational_change alert this recent can explain the event
SIMILAR_M = 300                             # past alerts this close (pipe distance) count as the same place
TEAM, OPEN = "INTERVENTION: ", ("proposed", "reopened")
DECISION_TEXT = {"raise": "Leak confirmed by the checks, intervention recommended",
                 "hold": "To be confirmed before intervening",
                 "lower": "Doubt on the measurement, check the sensors first"}


def _log(text: str, now: datetime | None = None, who: str = "follow") -> dict:
    """`who`: the agent that wrote it (verify | dispatch | follow), shown on the Huawei Cloud page."""
    return {"at": (now or utcnow()).isoformat(timespec="seconds"), "text": text, "who": who}


def _val(v, unit: str, d: int = 1) -> str:
    return "n/a" if v is None else f"{v:.{d}f} {unit}"


def verify(alert_id: int, svc=None) -> dict:
    """Cross-checks before escalating. Deterministic; the LLM (if any) only words the explanation."""
    svc = svc or get_service()
    c = svc.alert_context(alert_id)
    a, checks = c["alert"], []
    near = [x for x in c["stations"] if x["distance_m"] is not None][:3]
    names = ", ".join(x["station"] for x in near) or "none"
    opened = datetime.fromisoformat(a["opened_at"])

    def check(name: str, effect: str, result: str) -> None:
        checks.append({"check": name, "effect": effect, "result": result})

    issues = {x["node"]: x["issues"] for x in svc.station_status(a["district"])}
    faulty = [f"AQ-{x['node']}" for x in near if "sensor_fault" in issues.get(x["node"], [])]
    faulty += [f"AQ-{a['details']['faulty_sensor']}"] if a["details"].get("faulty_sensor") else []
    weak = [f"AQ-{x['node']} ({', '.join(i)})" for x in near
            if (i := [k for k in issues.get(x["node"], []) if k in ("stale", "low_battery")])]
    if faulty:
        check("Station health", "lower", f"faulty sensor: {', '.join(faulty)}, unreliable reading")
    elif weak:
        check("Station health", "hold", f"station(s) to check: {', '.join(weak)}")
    else:
        check("Station health", "ok", f"nearby stations in good condition ({names})")

    with session() as s:
        rows = list(s.scalars(select(Reading).where(Reading.district == a["district"],
                                                     Reading.ts >= opened - timedelta(hours=26),
                                                     Reading.ts < opened + timedelta(hours=2))))
        ops = list(s.scalars(select(Alert.id).where(Alert.district == a["district"], Alert.cls == "operational_change",
                                                     Alert.opened_at >= opened - OPS_WINDOW, Alert.opened_at <= opened)))

    def mean(key: str, h0: int, h1: int):
        v = [r.aux[key] for r in rows if r.aux and r.aux.get(key) is not None
             and opened + timedelta(hours=h0) <= r.ts < opened + timedelta(hours=h1)]
        return float(np.mean(v)) if v else None
    pump, pump_y, tank, tank_y = mean("pump_m3h", -2, 2), mean("pump_m3h", -26, -22), mean("tank_m", -2, 2), mean("tank_m", -26, -22)
    ops_txt = (f"pump {_val(pump, 'm³/h')} (day before {_val(pump_y, 'm³/h')}), "
               f"tank {_val(tank, 'm', 2)} (day before {_val(tank_y, 'm', 2)}), no valve log")
    if ops:
        check("Recent operations", "hold", f"operation detected just before (alert #{ops[0]}); {ops_txt}")
    elif pump is not None and pump_y is not None and abs(pump - pump_y) > PUMP_CHANGE_M3H:
        check("Recent operations", "hold", f"unusual pump flow: {ops_txt}")
    else:
        check("Recent operations", "ok", f"no operation: {ops_txt}")

    d = [x["delta_m"] for x in near if x["delta_m"] is not None]
    if not d:
        check("Nearby stations", "hold", "not enough history to compare the nearby stations")
    elif np.mean(d) <= NEAR_DROP_M:
        check("Nearby stations", "raise", f"the nearest stations ({names}) drop by {np.mean(d):+.2f} m on average")
    else:
        check("Nearby stations", "hold", f"the nearest stations ({names}) only drop by {np.mean(d):+.2f} m")

    lead, G = c["leak"]["node"], svc._graph()
    close = nx.single_source_dijkstra_path_length(G, lead, cutoff=SIMILAR_M, weight="length") if lead in G else {}
    with session() as s:
        past = [x for x in s.scalars(select(Alert).where(Alert.id < alert_id))
                if (x.details.get("candidates") or [{}])[0].get("node") in close]
    false = [f"#{x.id}" for x in past if x.status == "false_alarm"]
    real = [f"#{x.id}" for x in past if x.status in ("confirmed", "resolved")]
    if len(false) > len(real):
        check("Past alerts", "lower", f"{len(false)} false alarm(s) within {SIMILAR_M} m ({', '.join(false[-3:])})")
    elif real:
        check("Past alerts", "ok", f"{len(real)} leak(s) already confirmed within {SIMILAR_M} m ({', '.join(real[-3:])}): known weak point")
    else:
        check("Past alerts", "ok", f"no past alert within {SIMILAR_M} m")

    effects = {x["effect"] for x in checks}
    decision = "lower" if "lower" in effects else "hold" if "hold" in effects else "raise"
    return {"checks": checks, "decision": decision, "why": _why(decision, checks), "stations": [x["node"] for x in near]}


def _why(decision: str, checks: list[dict]) -> str:
    text = (f"{DECISION_TEXT[decision]}: " + "; ".join(x["result"] for x in checks if x["effect"] == decision) + "."
            + (" No other check goes against it." if decision == "raise" else ""))
    if settings.llm_base_url and settings.llm_api_key:
        try:
            r = httpx.post(f"{settings.llm_base_url.rstrip('/')}/chat/completions", timeout=30,
                           headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                           json={"model": settings.llm_model, "temperature": 0.2, "messages": [
                               {"role": "system", "content": "Explain in one or two sentences, in English, the decision "
                                                             "of a leak-detection agent. Do not invent anything."},
                               {"role": "user", "content": json.dumps({"decision": DECISION_TEXT[decision], "checks": checks},
                                                                      ensure_ascii=False)}]})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip() or text
        except Exception as exc:
            log.warning("LLM unavailable for the explanation (%s); template used", exc)
    return text


def _save(alert_id: int, inc: dict) -> dict:
    """Write the incident into the alert. Callers hold the service lock, like ingestion does."""
    with session() as s:
        a = s.get(Alert, alert_id)
        a.details = {**a.details, "incident": inc}
        s.commit()
        return as_dict(a)


def respond(alert_id: int, svc=None) -> dict:
    """New leak alert -> checks + plan, proposed to the operator. Sends nothing."""
    svc = svc or get_service()
    a = svc.alert(alert_id)
    if a["details"].get("incident"):
        return a["details"]["incident"]
    v = verify(alert_id, svc)
    cands = a["details"].get("candidates") or []
    node = cands[0]["node"] if cands else None
    text = svc.instructions(a)
    plan = {"node": node, "size_m3h": cands[0].get("est_size_m3h") if cands else None,
            "close_pipes": svc.isolate(node)["close_pipes"] if node else [],
            "work_order_text": text, "sms": notify.format_alert(a, TEAM, f"Instructions: {text}")[1]}
    inc = {"status": "proposed", **v, "plan": plan,
           "timeline": [_log(f"Checks done, plan proposed: {DECISION_TEXT[v['decision']].lower()}", who="verify"),
                        _log(f"Intervention prepared ({len(plan['close_pipes'])} valve(s) to close), waiting for the "
                             "operator's approval", who="dispatch")]}
    with svc.lock:
        done = svc.alert(alert_id)["details"].get("incident")
        if done:
            return done
        events.publish("incident", {"alert": _save(alert_id, inc), "incident": inc})
    return inc


def decide(alert_id: int, action: str, text: str = "", reason: str = "", false_alarm: bool = False, svc=None) -> dict:
    """Operator answer to the incident card: approve | edit (own work order text) | reject."""
    svc = svc or get_service()
    with svc.lock:
        a = svc.alert(alert_id)
        inc = a and a["details"].get("incident")
        if not inc:
            raise KeyError(alert_id)
        if inc["status"] not in OPEN:
            raise ValueError(f"incident already {inc['status']}")
        if action == "reject":
            inc["status"] = "rejected"
            inc["timeline"].append(_log(f"Rejected by the operator: {reason or 'no reason given'}"
                                        + (" (false alarm)" if false_alarm else ""), who="dispatch"))
            if false_alarm:
                svc.feedback(alert_id, "false_alarm")
        else:
            text = (text.strip() if action == "edit" else "") or inc["plan"]["work_order_text"]
            w = svc.create_work_order(alert_id, instructions=text)
            notify.send(a, TEAM, f"Instructions: {text}")
            inc["status"] = "approved"
            inc["follow"] = {"wo": w["id"], "assigned_at": utcnow().isoformat(), "sent": []}
            inc["timeline"].append(_log(f"{'Approved' if action == 'approve' else 'Edited and approved'}: "
                                        f"work order #{w['id']} created, SMS sent to {w['team']}", who="dispatch"))
        a = _save(alert_id, inc)
    events.publish("incident", {"alert": a, "incident": inc})
    return inc


def _gap(a: dict, nodes: list[str], rows: list[Reading]) -> float | None:
    """Mean pressure change at `nodes` in `rows` vs the same half-hours of the 3 days before the leak."""
    with session() as s:
        before = list(s.scalars(select(Reading).where(Reading.district == a["district"],
                                                       Reading.ts < datetime.fromisoformat(a["opened_at"]))
                                .order_by(Reading.ts.desc()).limit(STEPS_PER_DAY * 3)))
    slot = lambda t: t.hour * 2 + t.minute // 30
    d = []
    for r in rows:
        for n in nodes:
            base = [b.pressures[n] for b in before if slot(b.ts) == slot(r.ts) and b.pressures.get(n) is not None]
            if base and r.pressures.get(n) is not None:
                d.append(r.pressures[n] - np.mean(base))
    return float(np.mean(d)) if d else None


def follow_up_tick(now: datetime | None = None, svc=None) -> None:
    """One pass over approved incidents: reminders, escalation, and the pressure check after the repair."""
    svc, now = svc or get_service(), now or utcnow()
    with session() as s:
        ids = [a.id for a in s.scalars(select(Alert)) if (a.details.get("incident") or {}).get("status") == "approved"]
    for aid in ids:
        with svc.lock:
            a = svc.alert(aid)
            inc = a["details"]["incident"]
            f, n = inc["follow"], len(inc["timeline"])
            with session() as s:
                w = s.get(WorkOrder, f["wo"])
                status, wo, team = (w.status, w.id, w.team) if w else ("done", f["wo"], "the team")

            def once(key: str, text: str, prefix: str = "") -> None:
                if key not in f["sent"]:
                    f["sent"].append(key)
                    inc["timeline"].append(_log(text, now))
                    if prefix:
                        notify.send(a, prefix, text)
            age = lambda k: now - datetime.fromisoformat(f[k])

            if status == "assigned":
                if age("assigned_at") > ESCALATE_ASSIGNED:
                    once("escalated", f"Order #{wo} still not taken by {team}: escalated to the supervisor", "ESCALATION: ")
                elif age("assigned_at") > REMIND_ASSIGNED:
                    once("reminded", f"Reminder to {team}: order #{wo} waiting", "REMINDER: ")
            elif status == "en_route":
                once("en_route", f"{team} on the road")
            elif status == "on_site":
                f.setdefault("on_site_at", now.isoformat())
                once("on_site", f"{team} on site")
                if age("on_site_at") > REMIND_ON_SITE:
                    once("reminded_on_site", f"Reminder to {team}: intervention #{wo} on site for a long time", "REMINDER: ")
            elif "done_ts" not in f:
                frame = svc._now(a["district"])
                f["done_ts"] = frame.isoformat() if frame else a["opened_at"]
                once("done", "Intervention done: checking that the pressure comes back")
            else:
                with session() as s:
                    rows = list(s.scalars(select(Reading).where(Reading.district == a["district"],
                                                                 Reading.ts > datetime.fromisoformat(f["done_ts"]))
                                          .order_by(Reading.ts).limit(RECOVERY_FRAMES)))
                if len(rows) == RECOVERY_FRAMES:
                    gap = _gap(a, inc["stations"], rows)
                    if gap is None or gap > NEAR_DROP_M:
                        inc["status"] = "closed"
                        inc["timeline"].append(_log(f"Pressure back to normal ({_val(gap, 'm', 2)} at nearby stations): incident closed", now))
                    else:
                        inc["status"] = "reopened"
                        inc["timeline"].append(_log(f"Pressure did not come back ({gap:+.2f} m at nearby stations): alert reopened", now))
                        with session() as s:
                            x = s.get(Alert, aid)
                            x.status, x.closed_at = "open", None
                            s.commit()
            if len(inc["timeline"]) == n:
                continue
            a = _save(aid, inc)
        events.publish("incident", {"alert": a, "incident": inc})


def follow_up_loop() -> None:
    """Started with the API (one daemon thread)."""
    while True:
        time.sleep(TICK_S)
        try:
            follow_up_tick()
        except Exception:
            log.exception("follow-up failed")
