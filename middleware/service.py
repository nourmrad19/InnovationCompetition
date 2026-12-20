"""Business logic between the AI pipeline, storage, cache and notifications."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

import networkx as nx
import numpy as np
from sqlalchemy import select

from ai.pipeline import DistrictMonitor, LeakPipeline
from dataset import simulate
from dataset.config import PRIORITY, STEPS_PER_DAY, TIMESTEP_S
from middleware import notify
from middleware.cache import cache
from middleware.db import Alert, Reading, WorkOrder, as_dict, init_db, session, utcnow
from middleware.settings import settings

RANK = {"ignore": 0, "info": 1, "maintenance": 2, "medium": 3, "high": 4, "critical": 5}
BASELINE_AWARENESS_H = 72   # report: without monitoring a leak is typically found after days


class AquaLeakService:
    def __init__(self, pipe: LeakPipeline | None = None):
        init_db()
        self.pipe = pipe or LeakPipeline.load()
        self.lock = threading.Lock()
        self.monitors: dict[str, DistrictMonitor] = {}
        self.t0: dict[str, datetime] = {}
        self.open_alert: dict[str, int] = {}
        self._wn = simulate.load_network()
        self._geo = self._make_geo()

    # ---------------- network & geography ----------------
    def _make_geo(self) -> dict[str, tuple[float, float]]:
        xy = np.array([self._wn.get_node(n).coordinates for n in self._wn.node_name_list])
        span = float(np.ptp(xy, 0).max()) or 1.0
        k = 3000.0 / span / 111_000.0              # network drawn ~3 km wide
        mid = xy.mean(0)
        return {n: (settings.map_lat + (y - mid[1]) * k, settings.map_lon + (x - mid[0]) * k)
                for n, (x, y) in zip(self._wn.node_name_list, xy)}

    def network(self) -> dict:
        nodes = [{"id": n, "lat": self._geo[n][0], "lon": self._geo[n][1],
                  "type": self._wn.get_node(n).node_type, "station": n in self.pipe.sensors}
                 for n in self._wn.node_name_list]
        pipes = [{"id": pid, "from": p.start_node_name, "to": p.end_node_name,
                  "diameter_mm": round(p.diameter * 1000), "length_m": round(p.length)}
                 for pid, p in self._wn.pipes()]
        return {"district": settings.district, "nodes": nodes, "pipes": pipes,
                "stations": self.pipe.sensors, "note": "LeakDB Hanoi benchmark network, drawn over Sousse for the demo"}

    def isolate(self, node: str) -> dict:
        """Pipes to close around `node` and who loses water (graph analysis)."""
        G = nx.Graph()
        for pid, p in self._wn.pipes():
            G.add_edge(p.start_node_name, p.end_node_name, pipe=pid)
        close = [G.edges[node, nb]["pipe"] for nb in G.neighbors(node)]
        H = G.copy()
        H.remove_node(node)
        src = self._wn.reservoir_name_list[0]
        reach = nx.node_connected_component(H, src) if src in H else set()
        cut = [n for n in self._wn.junction_name_list if n != node and n not in reach]
        dem = lambda n: self._wn.get_node(n).demand_timeseries_list[0].base_value * 3600
        return {"node": node, "close_pipes": close, "nodes_without_water": [node, *cut],
                "demand_cut_m3h": round(sum(dem(n) for n in [node, *cut]), 1)}

    # ---------------- ingestion ----------------
    def ingest_frame(self, district: str, ts: datetime, pressures: dict, flow_m3h: float) -> dict:
        with self.lock:
            if district not in self.monitors:
                start = (ts.hour * 3600 + ts.minute * 60) // TIMESTEP_S
                self.monitors[district] = DistrictMonitor(self.pipe, start_step=int(start))
                self.t0[district] = ts
            mon = self.monitors[district]
            last = cache.get(f"latest:{district}", {}).get("pressures", {})
            row = [float(pressures.get(n, last.get(n, np.nan))) for n in self.pipe.sensors]
            if any(np.isnan(row)):
                return {"accepted": False, "reason": "missing station values", "missing":
                        [n for n, v in zip(self.pipe.sensors, row) if np.isnan(v)]}
            ev = mon.push(row, flow_m3h)
            with session() as s:
                s.add(Reading(district=district, ts=ts, pressures=dict(zip(self.pipe.sensors, row)),
                              flow_m3h=flow_m3h, score=mon.last_score))
                s.commit()
            cache.set(f"latest:{district}", {"ts": ts, "pressures": dict(zip(self.pipe.sensors, row)),
                                             "flow_m3h": flow_m3h, "score": mon.last_score})
            alert = self._handle_event(district, ev) if ev else None
            return {"accepted": True, "score": round(mon.last_score, 3), "alert": alert}

    def _step_time(self, district: str, step: int) -> datetime:
        return self.t0[district] + timedelta(seconds=step * TIMESTEP_S)

    def _handle_event(self, district: str, ev: dict) -> dict | None:
        now = utcnow()
        with session() as s:
            aid = self.open_alert.get(district)
            a = s.get(Alert, aid) if aid else None
            if a is None and "cls" not in ev:
                return None
            details = {k: ev.get(k) for k in ("proba", "candidates", "flow_change_pct", "pressure_change_m",
                                              "window_steps", "score", "faulty_sensor")}
            if a is None:
                a = Alert(district=district, opened_at=self._step_time(district, ev["start_step"]), updated_at=now,
                          cls=ev["cls"], priority=PRIORITY[ev["cls"]], confidence=ev["confidence"], details=details)
                s.add(a)
                s.commit()
                self.open_alert[district] = a.id
                if PRIORITY[ev["cls"]] != "ignore":
                    notify.send(as_dict(a))
            else:
                escalated = RANK[PRIORITY.get(ev.get("cls"), a.priority)] > RANK[a.priority]
                if "cls" in ev:
                    a.cls, a.priority, a.confidence = ev["cls"], PRIORITY[ev["cls"]], ev["confidence"]
                    a.details = {**a.details, **details}
                a.updated_at = now
                if "closed_step" in ev:
                    a.closed_at = self._step_time(district, ev["closed_step"])
                    if a.status == "open":
                        a.status = "closed"
                    self.open_alert.pop(district, None)
                s.commit()
                if escalated:
                    notify.send(as_dict(a))
            return as_dict(a)

    # ---------------- queries & actions ----------------
    def alerts(self, status: str | None = None, limit: int = 50) -> list[dict]:
        with session() as s:
            q = select(Alert).order_by(Alert.opened_at.desc()).limit(limit)
            if status:
                q = q.where(Alert.status == status)
            return [as_dict(a) for a in s.scalars(q)]

    def alert(self, alert_id: int) -> dict | None:
        with session() as s:
            a = s.get(Alert, alert_id)
            if not a:
                return None
            out = as_dict(a)
            out["work_orders"] = [as_dict(w) for w in s.scalars(select(WorkOrder).where(WorkOrder.alert_id == alert_id))]
            return out

    def feedback(self, alert_id: int, verdict: str) -> dict:
        """Operator verdict - also the label used to retrain the models later."""
        assert verdict in ("confirmed", "false_alarm", "resolved")
        with session() as s:
            a = s.get(Alert, alert_id)
            if not a:
                raise KeyError(alert_id)
            a.status = verdict
            if verdict in ("false_alarm", "resolved") and not a.closed_at:
                a.closed_at = utcnow()
            s.commit()
            return as_dict(a)

    def create_work_order(self, alert_id: int, team: str = "Team A", instructions: str = "") -> dict:
        with session() as s:
            a = s.get(Alert, alert_id)
            if not a:
                raise KeyError(alert_id)
            if not instructions:
                cands = a.details.get("candidates") or []
                if cands:
                    iso = self.isolate(cands[0]["node"])
                    instructions = (f"Go to node {cands[0]['node']} (then {', '.join(c['node'] for c in cands[1:])}). "
                                    f"To isolate: close pipes {', '.join(iso['close_pipes'])}. "
                                    f"Confirm with an acoustic listening stick before digging.")
                else:
                    instructions = f"Check event '{a.cls}' in district {a.district}."
            w = WorkOrder(alert_id=alert_id, team=team, instructions=instructions)
            s.add(w)
            if a.status == "open":
                a.status = "confirmed"
            s.commit()
            return as_dict(w)

    def work_orders(self) -> list[dict]:
        with session() as s:
            return [as_dict(w) for w in s.scalars(select(WorkOrder).order_by(WorkOrder.id.desc()))]

    def series(self, district: str, last: int = 96) -> dict:
        with session() as s:
            rows = list(s.scalars(select(Reading).where(Reading.district == district)
                                  .order_by(Reading.ts.desc()).limit(last)))[::-1]
        return {"ts": [r.ts.isoformat() for r in rows], "flow_m3h": [r.flow_m3h for r in rows],
                "score": [round(r.score, 3) for r in rows],
                "pressures": {n: [r.pressures.get(n) for r in rows] for n in self.pipe.sensors},
                "threshold": self.monitors[district].threshold if district in self.monitors else self.pipe.threshold}

    def kpis(self) -> dict:
        with session() as s:
            alerts = list(s.scalars(select(Alert)))
        open_ = [a for a in alerts if a.status in ("open", "confirmed")]
        judged = [a for a in alerts if a.status in ("confirmed", "false_alarm", "resolved")]
        leaks = [a for a in alerts if a.cls in ("burst", "growing_leak", "background_leak")
                 and a.status in ("confirmed", "resolved")]
        saved = sum(max(c.get("est_size_m3h", 0) for c in (a.details.get("candidates") or [{"est_size_m3h": 0}]))
                    * BASELINE_AWARENESS_H for a in leaks)
        return {"open_alerts": len(open_), "critical_open": sum(a.priority == "critical" for a in open_),
                "alerts_total": len(alerts),
                "false_alarm_rate": round(sum(a.status == "false_alarm" for a in judged) / len(judged), 3) if judged else None,
                "confirmed_leaks": len(leaks), "water_saved_m3_estimate": round(saved),
                "stations": len(self.pipe.sensors), "model": self.pipe.meta.get("network")}


_service: AquaLeakService | None = None


def get_service() -> AquaLeakService:
    global _service
    if _service is None:
        _service = AquaLeakService()
    return _service
