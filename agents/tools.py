"""Tools ("skills") the ops agent can call. Each is a plain function + a JSON schema.

They read and write through the middleware service, so the agent sees exactly what the
dashboard shows: Redis for live values, RDS for alerts and work orders.
"""
from __future__ import annotations

from middleware.service import get_service

LEAK_EXPLAIN = {
    "burst": "a sudden pressure drop that spreads from one place, with extra water entering the district",
    "growing_leak": "inlet flow rising step after step while pressure slowly falls",
    "background_leak": "a small, stable excess flow compared with the usual profile",
    "unusual_consumption": "extra demand in one area that behaves like consumption (it returns to normal)",
    "operational_change": "pressures of a whole zone moved together without extra water - typical of a pump or valve change",
    "sensor_fault": "a single station behaving impossibly (stuck, drifting, zero or spiking) while the others agree",
}


def network_status() -> dict:
    svc = get_service()
    from middleware.cache import cache
    latest = {d: cache.get(f"latest:{d}") for d in svc.monitors} or {"D1": cache.get("latest:D1")}
    return {"kpis": svc.kpis(), "latest": latest, "open_alerts": svc.alerts("open", 10)}


def list_alerts(status: str = "", limit: int = 10) -> list[dict]:
    return [{k: a[k] for k in ("id", "district", "opened_at", "cls", "priority", "confidence", "status")}
            for a in get_service().alerts(status or None, limit)]


def explain_alert(alert_id: int) -> dict:
    a = get_service().alert(int(alert_id))
    if not a:
        return {"error": f"alert {alert_id} not found"}
    d = a["details"]
    proba = sorted((d.get("proba") or {}).items(), key=lambda kv: -kv[1])[:3]
    return {"id": a["id"], "class": a["cls"], "priority": a["priority"], "confidence": a["confidence"],
            "status": a["status"], "opened_at": a["opened_at"],
            "why": LEAK_EXPLAIN.get(a["cls"], ""),
            "evidence": {"inlet_flow_change_pct": d.get("flow_change_pct"),
                         "mean_pressure_change_m": d.get("pressure_change_m"),
                         "hours_observed": (d.get("window_steps") or 0) / 2,
                         "top_classes": proba, "faulty_sensor": d.get("faulty_sensor")},
            "leak_state": {k: d[k] for k in ("ongoing", "grown_at", "repaired_at", "merged_into") if d.get(k)},
            "likely_locations": d.get("candidates") or [],
            "work_orders": a.get("work_orders", [])}


def isolation_plan(node: str) -> dict:
    try:
        return get_service().isolate(str(node))
    except KeyError:
        return {"error": f"node {node} not found"}


def create_work_order(alert_id: int, team: str = "Team A") -> dict:
    return get_service().create_work_order(int(alert_id), team)


def record_feedback(alert_id: int, verdict: str) -> dict:
    return get_service().feedback(int(alert_id), verdict)


def get_incident(alert_id: int) -> dict:
    a = get_service().alert(int(alert_id))
    if not a:
        return {"error": f"alert {alert_id} not found"}
    return a["details"].get("incident") or {"error": f"the incident agent did not handle alert {alert_id}"}


def station_health() -> list[dict]:
    from middleware.app import stations
    return stations()


REGISTRY = {
    "network_status": (network_status, "Current KPIs, latest readings and open alerts.", {}),
    "list_alerts": (list_alerts, "List recent alerts, optionally filtered by status.",
                    {"status": {"type": "string", "enum": ["", "open", "confirmed", "false_alarm", "resolved", "closed"]},
                     "limit": {"type": "integer"}}),
    "explain_alert": (explain_alert, "Evidence behind one alert: class, confidence, flow/pressure change, likely locations.",
                      {"alert_id": {"type": "integer"}}),
    "isolation_plan": (isolation_plan, "Which pipes to close to isolate a node and which nodes lose water.",
                       {"node": {"type": "string"}}),
    "create_work_order": (create_work_order, "Create a work order for an alert and assign a field team.",
                          {"alert_id": {"type": "integer"}, "team": {"type": "string"}}),
    "record_feedback": (record_feedback, "Record the operator's verdict on an alert (used to retrain the AI).",
                        {"alert_id": {"type": "integer"},
                         "verdict": {"type": "string", "enum": ["confirmed", "false_alarm", "resolved"]}}),
    "get_incident": (get_incident, "What the incident agent did for an alert: checks, decision and why, proposed plan, "
                                   "operator answer, follow-up timeline.", {"alert_id": {"type": "integer"}}),
    "station_health": (station_health, "Latest value, battery and radio signal of every station.", {}),
}
REQUIRED = {"explain_alert": ["alert_id"], "get_incident": ["alert_id"], "isolation_plan": ["node"], "create_work_order": ["alert_id"],
            "record_feedback": ["alert_id", "verdict"]}


def openai_tools() -> list[dict]:
    return [{"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": REQUIRED.get(name, [])}}}
        for name, (_, desc, props) in REGISTRY.items()]


def call(name: str, args: dict):
    fn = REGISTRY[name][0]
    return fn(**args)
