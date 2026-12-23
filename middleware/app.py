"""AquaLeak API.  Run:  uvicorn middleware.app:app --reload   then open http://localhost:8000

On Huawei Cloud the same container runs on ECS (or CCE); only .env changes.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
import asyncio
import json
import threading

from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agents import incident
from middleware import events, iot, notify
from middleware.cache import cache
from middleware.service import get_service


@asynccontextmanager
async def lifespan(_):
    threading.Thread(target=incident.follow_up_loop, daemon=True).start()
    yield


app = FastAPI(title="SABIL API", version="0.1.0", lifespan=lifespan)
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


class Frame(BaseModel):
    district: str = "D1"
    ts: datetime
    pressures: dict[str, float | None] = Field(description="metres of water per station node")
    flow_m3h: float | None = None
    pump_m3h: float | None = Field(None, description="L-Town: flow of the pump that fills the tank")
    tank_m: float | None = Field(None, description="L-Town: water level of the tank")


class Feedback(BaseModel):
    verdict: str = Field(pattern="^(confirmed|false_alarm|resolved)$")


class WorkOrderIn(BaseModel):
    alert_id: int
    team: str = "Team A"
    instructions: str = ""


class WorkOrderUpdate(BaseModel):
    status: str = Field(pattern="^(assigned|en_route|on_site|done)$")


class TeamIn(BaseModel):
    id: int | None = None
    name: str = Field(min_length=1, max_length=64)
    leader: str | None = None
    phone: str | None = None
    vehicle: str | None = None
    base_lat: float | None = None
    base_lon: float | None = None
    base_label: str | None = None


class DispatchIn(BaseModel):
    alert_id: int
    team_id: int


class PositionIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy: float | None = None
    t: str = ""                       # technician token from the mission link


class TokenIn(BaseModel):
    t: str = ""


class TechStatusIn(BaseModel):
    status: str = Field(pattern="^(en_route|on_site|done)$")
    t: str = ""


class NoticeIn(BaseModel):
    text_ar: str = Field(min_length=1, max_length=1000)
    text_en: str = Field(min_length=1, max_length=1000)
    work_order_id: int | None = None


class IncidentIn(BaseModel):
    action: str = Field(pattern="^(approve|edit|reject)$")
    text: str = ""
    reason: str = ""
    false_alarm: bool = False


class ChatIn(BaseModel):
    message: str
    history: list[dict] = []


@app.get("/api/health")
def health():
    svc = get_service()
    return {"status": "ok", "network": "ltown", "stations": svc.pipe.sensors, "districts": list(svc.monitors)}


@app.get("/api/network")
def network():
    return get_service().network()


@app.post("/api/readings")
def post_frame(f: Frame):
    iot.touch([n for n, v in f.pressures.items() if v is not None], f.ts.replace(tzinfo=None), source="api")
    return get_service().ingest_frame(f.district, f.ts.replace(tzinfo=None), f.pressures, f.flow_m3h,
                                      f.pump_m3h, f.tank_m)


@app.post("/iot/iotda")
def iotda_push(msg: dict):
    """Target of the IoTDA data-forwarding rule (HTTP push)."""
    svc = get_service()
    results = []
    readings = iot.parse_iotda(msg)
    if readings:
        cache.set("iotda:last", readings[-1]["ts"])
    for r in readings:
        frame = iot.add_reading(r, svc.pipe.sensors)
        if frame:
            results.append(svc.ingest_frame(frame["district"], frame["ts"], frame["pressures"], frame["flow_m3h"],
                                            frame.get("pump_m3h"), frame.get("tank_m")))
    return {"readings": len(results), "frames": results}


@app.get("/api/stations")
def stations():
    return get_service().station_status()


@app.get("/api/stations/{node}")
def station(node: str, last: int = 96):
    try:
        return get_service().station(node, last)
    except KeyError:
        raise HTTPException(404, "station not found")


@app.get("/api/system")
def system():
    return get_service().system()


@app.get("/api/alerts")
def alerts(status: str | None = None, limit: int = 50):
    return get_service().alerts(status, limit)


@app.get("/api/alerts/{alert_id}")
def alert(alert_id: int):
    a = get_service().alert(alert_id)
    if not a:
        raise HTTPException(404, "alert not found")
    return a


@app.get("/api/alerts/{alert_id}/context")
def alert_context(alert_id: int):
    """Everything for the leak-zone pop-up: sensors, flow, model outputs, isolation, Huawei trace."""
    try:
        return get_service().alert_context(alert_id)
    except KeyError:
        raise HTTPException(404, "alert not found")


@app.get("/api/events")
def list_events(after: int = 0):
    """Polling fallback for the live stream."""
    return {"last": events.last_seq(), "events": events.since(after)}


@app.get("/api/stream")
async def stream(after: int | None = None):
    """Server-Sent Events: new alerts are pushed to every open dashboard (siren)."""
    async def gen():
        seq = events.last_seq() if after is None else after
        yield f"event: hello\ndata: {json.dumps({'last': seq})}\n\n"
        beat = 0
        while True:
            for ev in events.since(seq):
                seq = ev["seq"]
                yield f"id: {seq}\nevent: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"
            beat += 1
            if beat % 15 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/alerts/{alert_id}/feedback")
def feedback(alert_id: int, fb: Feedback):
    try:
        return get_service().feedback(alert_id, fb.verdict)
    except KeyError:
        raise HTTPException(404, "alert not found")


@app.post("/api/alerts/{alert_id}/incident")
def incident_decision(alert_id: int, d: IncidentIn):
    """Operator answer to the incident card proposed by the agent."""
    try:
        return incident.decide(alert_id, d.action, d.text, d.reason, d.false_alarm)
    except KeyError:
        raise HTTPException(404, "no incident for this alert")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/isolate/{node}")
def isolate(node: str):
    try:
        return get_service().isolate(node)
    except KeyError:
        raise HTTPException(404, "node not found")


@app.get("/api/workorders")
def work_orders(status: str | None = None):
    return get_service().work_orders(status)


@app.patch("/api/workorders/{wo_id}")
def update_work_order(wo_id: int, u: WorkOrderUpdate):
    try:
        return get_service().update_work_order(wo_id, u.status)
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.post("/api/workorders")
def create_work_order(w: WorkOrderIn):
    try:
        return get_service().create_work_order(w.alert_id, w.team, w.instructions)
    except KeyError:
        raise HTTPException(404, "alert not found")


@app.get("/api/series/{district}")
def series(district: str, last: int = 96):
    return get_service().series(district, last)


@app.get("/api/kpis")
def kpis():
    return {**get_service().kpis(), "notifications": notify.SENT[-5:]}


@app.get("/api/health/network")
def network_health():
    return get_service().health()


@app.get("/api/notifications")
def notifications(limit: int = 20):
    return notify.SENT[-limit:][::-1]


# ---------------- field: teams, missions, residents ----------------
def field():
    from middleware.field import Field
    return Field(get_service())


@app.get("/api/teams")
def teams(alert_id: int | None = None):
    return field().teams(alert_id)


@app.post("/api/teams")
def upsert_team(t: TeamIn):
    return field().upsert_team(t.model_dump())


@app.post("/api/missions")
def dispatch(d: DispatchIn, request: Request):
    """Send a team to an alert: work order, and the mission link goes to the team leader by SMS."""
    try:
        return field().dispatch(d.alert_id, d.team_id, str(request.base_url))
    except KeyError as e:
        raise HTTPException(404, f"not found: {e}")


@app.get("/api/missions/{wo_id}")
def mission(wo_id: int):
    try:
        f = field()
        return {**f.mission(wo_id), "tech_url": f"/tech/{wo_id}?t={f.token(wo_id)}"}
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.get("/api/missions/{wo_id}/route")
def mission_route(wo_id: int):
    try:
        return field().route(wo_id)
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.post("/api/missions/{wo_id}/position")
def mission_position(wo_id: int, p: PositionIn):
    f = field()
    if not f.check_token(wo_id, p.t):
        raise HTTPException(403, "bad mission link")
    try:
        return f.position(wo_id, p.lat, p.lon, p.accuracy)
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.post("/api/missions/{wo_id}/start")
def mission_start(wo_id: int, u: TokenIn):
    """The technician presses 'Démarrer la mission'."""
    f = field()
    if not f.check_token(wo_id, u.t):
        raise HTTPException(403, "bad mission link")
    try:
        return f.start(wo_id)
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.post("/api/missions/{wo_id}/status")
def mission_status(wo_id: int, u: TechStatusIn):
    """Used by the technician page (with its link token)."""
    f = field()
    if not f.check_token(wo_id, u.t):
        raise HTTPException(403, "bad mission link")
    try:
        return f.set_status(wo_id, u.status)
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.post("/api/missions/{wo_id}/operator-status")
def mission_operator_status(wo_id: int, u: WorkOrderUpdate):
    """Same, from the dashboard (operator)."""
    try:
        return field().set_status(wo_id, u.status, note="par l'opérateur")
    except KeyError:
        raise HTTPException(404, "work order not found")


@app.get("/api/residents/notices")
def residents_notices(limit: int = 30):
    return field().notices(limit)


@app.get("/api/residents/summary")
def residents_summary():
    return field().residents_summary()


@app.get("/api/alerts/{alert_id}/residents")
def residents_draft(alert_id: int, hours: float = 4, start: str | None = None):
    try:
        return field().draft(alert_id, hours, start)
    except KeyError:
        raise HTTPException(404, "alert not found")


@app.post("/api/alerts/{alert_id}/residents/notify")
def residents_notify(alert_id: int, n: NoticeIn):
    try:
        return field().notify_residents(alert_id, n.text_ar, n.text_en, n.work_order_id)
    except KeyError:
        raise HTTPException(404, "alert not found")


@app.post("/api/agent/chat")
def agent_chat(c: ChatIn):
    from agents.agent import OpsAgent
    cache.set("chat:n", int(cache.get("chat:n", 0)) + 1)
    return OpsAgent().chat(c.message, c.history)


@app.middleware("http")
async def no_stale_dashboard(request, call_next):
    """Browsers must check for a newer dashboard on every load, so an update shows at once."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


if FRONTEND.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

    @app.get("/")
    def index():
        # ?v=<last change> on style.css and app.js: a new version is a new address, never an old cached copy
        v = str(int(max((FRONTEND / f).stat().st_mtime for f in ("style.css", "app.js", "livemap.js"))))
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        for f in ("style.css", "app.js", "livemap.js"):
            html = html.replace(f'/static/{f}"', f'/static/{f}?v={v}"')
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/tech/{wo_id}")
    def tech_page(wo_id: int):
        """Technician's phone page (GPS, Google Maps navigation, on site, mission done)."""
        return FileResponse(FRONTEND / "tech.html", headers={"Cache-Control": "no-cache"})
