"""Business logic between the AI pipeline, storage, cache and notifications."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from urllib.parse import urlparse

import networkx as nx
import numpy as np
import wntr
from sqlalchemy import func, select

from ai.ltown import ARTIFACTS, LTownMonitor, LTownPipeline
from dataset.config import LEAK_CLASSES, LTOWN_INP, PRIORITY, STEPS_PER_DAY, TIMESTEP_S
from middleware import events, notify
from middleware.cache import cache
from middleware.db import Alert, MonitorState, Reading, WorkOrder, as_dict, init_db, session, utcnow
from middleware.iot import slot_of
from middleware.settings import settings

RANK = {"ignore": 0, "info": 1, "maintenance": 2, "medium": 3, "high": 4, "critical": 5}
BASELINE_AWARENESS_H = 72    # report: without monitoring a leak is typically found after days
WO_STATUSES = ("assigned", "en_route", "on_site", "done")
LEAKS = ("burst", "growing_leak", "background_leak")
STALE_S = 2 * 3600          # no reading for 2 h (4 slots) -> station flagged
LOW_BATTERY_V = 3.5
WEAK_RSSI_DBM = -115
NOTE = "réseau de référence L-Town (BattLeDIM), placé sur Sousse pour la démo"
STATE_KEY = "ltown:{}"       # database key of the saved monitor of a district
DOWNGRADE_FRAMES = 8         # 4 h of a lower priority before an alert is lowered
MAX_GAP = timedelta(days=7)  # after a longer silence the monitor learns the network again
NEW_RUN = timedelta(days=1)  # older than this = a new replay; less = a late frame, ignored


def _plain(v):
    """numpy values -> plain Python, so they fit in a JSON column."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v.item() if isinstance(v, np.generic) else v


class AquaLeakService:
    def __init__(self, pipe: LTownPipeline | None = None):
        init_db()
        self.pipe = pipe or LTownPipeline.load()
        self.lock = threading.Lock()
        self.monitors: dict[str, LTownMonitor] = {}
        self.t0: dict[str, datetime] = {}
        self.open_alert: dict[str, int] = {}
        self._wn = wntr.network.WaterNetworkModel(str(LTOWN_INP))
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
        pipes = [{"id": pid, "from": p.start_node_name, "to": p.end_node_name, "type": p.link_type,
                  "diameter_mm": round(getattr(p, "diameter", 0) * 1000), "length_m": round(getattr(p, "length", 0) or 0)}
                 for pid, p in self._wn.links()]
        return {"district": settings.district, "nodes": nodes, "pipes": pipes,
                "stations": self.pipe.sensors, "note": NOTE}

    def isolate(self, node: str) -> dict:
        """Pipes to close around `node` and who loses water (graph analysis)."""
        G = nx.Graph()
        for pid, p in self._wn.links():
            G.add_edge(p.start_node_name, p.end_node_name, pipe=pid)
        if node not in G:
            raise KeyError(node)
        close = [G.edges[node, nb]["pipe"] for nb in G.neighbors(node)]
        H = G.copy()
        H.remove_node(node)
        reach = set().union(*(nx.node_connected_component(H, r) for r in self._wn.reservoir_name_list if r in H))
        cut = [n for n in self._wn.junction_name_list if n != node and n not in reach]
        dem = lambda n: sum(d.base_value for d in self._wn.get_node(n).demand_timeseries_list) * 3600
        return {"node": node, "close_pipes": close, "nodes_without_water": [node, *cut],
                "demand_cut_m3h": round(sum(dem(n) for n in [node, *cut]), 1)}

    # ---------------- ingestion ----------------
    def _start(self, district: str, ts: datetime) -> None:
        """Create the monitor of a district, or restore it after a restart."""
        with session() as s:
            m = s.get(MonitorState, STATE_KEY.format(district))
            if m is not None and ts > m.updated_at and ts - m.updated_at < MAX_GAP:
                self.monitors[district] = LTownMonitor.from_bytes(self.pipe, m.state)
                self.t0[district] = m.t0
                if m.open_alert:
                    self.open_alert[district] = m.open_alert
                return
        self._unlink(district)
        start = (ts.hour * 3600 + ts.minute * 60) // TIMESTEP_S
        self.monitors[district] = LTownMonitor(self.pipe, start_step=int(start))
        self.t0[district] = ts
        self.open_alert.pop(district, None)

    def _unlink(self, district: str) -> None:
        """A new monitor numbers its leaks from 1 again: alerts of the previous run must not be mixed up with them."""
        with session() as s:
            for a in s.scalars(select(Alert).where(Alert.district == district, Alert.closed_at.is_(None))):
                a.details = {**a.details, "leak_id": None}
            s.commit()

    def _new_run(self, district: str, ts: datetime) -> str | None:
        """Time standing still or going back. Returns why the frame is refused, or None when it can be used.
        A new replay (or a station clock reset) gets a fresh monitor, so the next leak opens a NEW alert
        (banner + siren) instead of updating the old one."""
        if district not in self.monitors:
            return None
        prev = self._step_time(district, self.monitors[district].t)
        if ts > prev:
            return None
        if ts == prev:
            return "duplicate frame"
        if prev - ts < NEW_RUN:
            return "late frame"
        self.monitors.pop(district, None)
        self.open_alert.pop(district, None)
        return None

    def ingest_frame(self, district: str, ts: datetime, pressures: dict, flow_m3h: float | None,
                     pump_m3h: float | None = None, tank_m: float | None = None) -> dict:
        with self.lock:
            ts = slot_of(ts)
            refused = self._new_run(district, ts)
            if refused:
                return {"accepted": False, "reason": refused}
            if district not in self.monitors:
                self._start(district, ts)
            return self._ingest(district, ts, pressures, flow_m3h, pump_m3h, tank_m)

    def _ingest(self, district, ts, pressures, flow, pump, tank) -> dict:
        mon = self.monitors[district]
        step = round((ts - self.t0[district]).total_seconds() / TIMESTEP_S)
        if (step - mon.t) * timedelta(seconds=TIMESTEP_S) > MAX_GAP:      # too long without data: learn again
            self.monitors.pop(district)
            with session() as s:
                old = s.get(MonitorState, STATE_KEY.format(district))
                if old:
                    s.delete(old)
                    s.commit()
            self._start(district, ts)
            mon, step = self.monitors[district], 0
        nan = float("nan")
        num = lambda v: nan if v is None else float(v)
        while mon.t + 1 < step:                                            # keep the clock right over a gap
            ev = mon.push([nan] * mon.K, nan, nan, nan)
            if ev:
                self._handle_event(district, ev)
        row = [num(pressures.get(n)) for n in self.pipe.sensors]
        ev = mon.push(row, num(flow), num(pump), num(tank))
        clean = {n: v for n, v in zip(self.pipe.sensors, row) if v == v}
        if flow is not None:
            self._store(district, ts, clean, float(flow), mon.last_score, {"pump_m3h": pump, "tank_m": tank})
        alert = self._handle_event(district, ev) if ev else None
        with session() as s:
            s.merge(MonitorState(key=STATE_KEY.format(district), t0=self.t0[district], updated_at=ts,
                                 open_alert=self.open_alert.get(district), state=mon.to_bytes()))
            s.commit()
        missing = [n for n in self.pipe.sensors if n not in clean]
        missing += [k for k, v in (("inlet", flow), ("pump", pump), ("tank", tank)) if v is None]
        return {"accepted": True, "score": round(mon.last_score, 3), "alert": alert, "learning": not mon.ready,
                "missing": missing}

    def _store(self, district, ts, pressures, flow, score, aux=None) -> None:
        with session() as s:
            s.add(Reading(district=district, ts=ts, pressures=pressures, flow_m3h=flow, score=score, aux=aux))
            s.commit()
        cache.set(f"latest:{district}", {"ts": ts, "pressures": pressures, "flow_m3h": flow, "score": score, **(aux or {})})

    def _step_time(self, district: str, step: int) -> datetime:
        return self.t0[district] + timedelta(seconds=step * TIMESTEP_S)

    def _handle_event(self, district: str, ev: dict) -> dict | None:
        """Turn the monitor's event into an alert. `kind` (L-Town only) links it to a leak that already runs:
        growth updates that leak's alert, repair closes it."""
        now, kind = utcnow(), ev.get("kind", "new")
        over = "closed_step" in ev or "settled_step" in ev
        with session() as s:
            aid = self.open_alert.get(district)
            a = s.get(Alert, aid) if aid else None
            if kind != "new" and "cls" in ev:
                out = self._known_leak(s, district, ev, a)
                if out is not None or kind != "growth":
                    if out is None and a is not None and over:             # that leak was already closed by an operator
                        a.status, a.closed_at = "closed", self._step_time(district, ev["step"])
                        self.open_alert.pop(district, None)
                        s.commit()
                    return out
                # it grows although an operator closed its alert: report it again
            if a is None and ("cls" not in ev or ("closed_step" in ev)):
                return None
            details = {k: _plain(ev[k]) for k in ("proba", "candidates", "flow_change_pct", "pressure_change_m", "window_steps",
                                                  "score", "faulty_sensor", "leak_id", "slow_drift") if k in ev}
            notify_it, why = False, "escalated"
            if a is None:
                a = Alert(district=district, opened_at=self._step_time(district, ev["start_step"]), updated_at=now,
                          cls=ev["cls"], priority=PRIORITY[ev["cls"]], confidence=ev["confidence"],
                          details={**details, "received_at": now.isoformat(timespec="seconds")})
                s.add(a)
                s.commit()
                self.open_alert[district] = a.id
                notify_it, why = PRIORITY[ev["cls"]] != "ignore", "new"
            else:
                notify_it = RANK[PRIORITY.get(ev.get("cls"), a.priority)] > RANK[a.priority]
                if "cls" in ev:
                    # A single reading must not switch a critical alert off and on again (and send the SMS twice):
                    # a higher priority counts at once, a lower one only after 4 h.
                    lower = RANK[PRIORITY[ev["cls"]]] < RANK[a.priority]
                    wait = a.details.get("downgrade_wait", 0) + 1 if lower else 0
                    a.details = {**a.details, "downgrade_wait": wait}
                    top = max(a.details.get("notified_rank", 0), RANK[a.priority])
                    notify_it = RANK[PRIORITY[ev["cls"]]] > top
                    a.details = {**a.details, "notified_rank": max(top, RANK[PRIORITY[ev["cls"]]])}
                    if lower and wait < DOWNGRADE_FRAMES and not over:
                        a.updated_at = now
                        s.commit()
                        return as_dict(a)
                if "cls" in ev:
                    a.cls, a.priority, a.confidence = ev["cls"], PRIORITY[ev["cls"]], ev["confidence"]
                    a.details = {**a.details, **details}
            a.updated_at = now
            if over:
                self.open_alert.pop(district, None)
                if "settled_step" in ev and ev["cls"] in LEAK_CLASSES | {"sensor_fault"}:
                    a.details = {**a.details, "ongoing": True}         # still there: the alert stays open
                else:
                    a.closed_at = self._step_time(district, ev.get("closed_step", ev.get("settled_step")))
                    if a.status == "open":
                        a.status = "closed"
            s.commit()
            if notify_it:
                notify.send(as_dict(a))
                self._push(as_dict(a), why)
                if a.cls in LEAKS and not a.details.get("incident"):     # the incident agent verifies and proposes a plan
                    from agents import incident
                    threading.Thread(target=incident.respond, args=(a.id, self), daemon=True).start()
            return as_dict(a)

    def _known_leak(self, s, district: str, ev: dict, own: Alert | None) -> dict | None:
        """Growth / repair of a running leak. `own`: alert this event opened before it was recognised."""
        q = select(Alert).where(Alert.district == district, Alert.closed_at.is_(None)).order_by(Alert.id.desc())
        a = next((x for x in s.scalars(q) if x.details.get("ongoing") and x.details.get("leak_id") == ev["leak_id"]
                  and x.id != (own.id if own else None)), None)
        if a is None:
            return None
        when = self._step_time(district, ev["step"])
        if own is not None:
            own.status, own.closed_at = "closed", when
            own.details = {**own.details, "merged_into": a.id, "leak_id": None}
            self.open_alert.pop(district, None)
        grown = False
        if ev["kind"] == "growth":
            grown = a.details.get("grown_at_step") != ev["start_step"]
            a.details = {**a.details, "candidates": _plain(ev["candidates"]), "grown_at_step": ev["start_step"],
                         "grown_at": self._step_time(district, ev["start_step"]).isoformat()}
        elif ev["kind"] == "repair" and "settled_step" in ev:
            a.status, a.closed_at = "resolved", when
            a.details = {**a.details, "ongoing": False, "repaired_at": self._step_time(district, ev["start_step"]).isoformat()}
        a.updated_at = utcnow()
        s.commit()
        if grown:
            notify.send(as_dict(a), "aggravation : ")
            self._push(as_dict(a), "escalated")
        return as_dict(a)

    @staticmethod
    def _push(alert: dict, why: str) -> None:
        """Live event for the dashboard; the siren sounds for leaks and bursts."""
        siren = "burst" if alert["cls"] == "burst" else "leak" if alert["cls"] in LEAKS else None
        events.publish("alert", {"why": why, "siren": siren, "alert": alert})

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
            self._trust(a)
            s.commit()
            return as_dict(a)

    def _trust(self, a: Alert) -> None:
        """A closed sensor-fault alert: use this sensor again (the monitor ignores faulty sensors)."""
        sensor, mon = a.details.get("faulty_sensor"), self.monitors.get(a.district)
        if sensor and mon is not None and a.closed_at:
            mon.sensor_repaired(sensor)

    def instructions(self, a: dict) -> str:
        """Default work order text: where to go and which pipes to close."""
        cands = a["details"].get("candidates") or []
        if not cands:
            return f"Vérifier l'événement '{a['cls']}' dans le secteur {a['district']}."
        iso = self.isolate(cands[0]["node"])
        return (f"Aller au nœud {cands[0]['node']} (puis {', '.join(c['node'] for c in cands[1:])}). "
                f"Pour isoler : fermer les conduites {', '.join(iso['close_pipes'])}. "
                f"Confirmer à la tige d'écoute avant de creuser.")

    def create_work_order(self, alert_id: int, team: str = "Team A", instructions: str = "") -> dict:
        with session() as s:
            a = s.get(Alert, alert_id)
            if not a:
                raise KeyError(alert_id)
            w = WorkOrder(alert_id=alert_id, team=team, instructions=instructions or self.instructions(as_dict(a)))
            s.add(w)
            if a.status == "open":
                a.status = "confirmed"
            s.commit()
            return as_dict(w)

    def work_orders(self, status: str | None = None) -> list[dict]:
        with session() as s:
            q = select(WorkOrder).order_by(WorkOrder.id.desc())
            if status:
                q = q.where(WorkOrder.status == status)
            out = []
            for w in s.scalars(q):
                a = s.get(Alert, w.alert_id)
                out.append({**as_dict(w), "alert": {"cls": a.cls, "priority": a.priority, "district": a.district,
                                                    "status": a.status} if a else None})
            return out

    def update_work_order(self, wo_id: int, status: str) -> dict:
        """Field progress: assigned -> on_site -> done. 'done' resolves the alert (label for retraining)."""
        assert status in WO_STATUSES
        with session() as s:
            w = s.get(WorkOrder, wo_id)
            if not w:
                raise KeyError(wo_id)
            w.status = status
            if status == "done":
                a = s.get(Alert, w.alert_id)
                if a and a.status in ("open", "confirmed", "closed"):
                    a.status = "resolved"
                    a.closed_at = a.closed_at or utcnow()
                    self._trust(a)
            s.commit()
            return as_dict(w)

    # ---------------- stations ----------------
    def _now(self, district: str | None = None) -> datetime | None:
        """'Now' for staleness = time of the latest frame (replays run on simulated dates)."""
        ts = cache.get(f"latest:{district or settings.district}", {}).get("ts")
        return datetime.fromisoformat(ts) if ts else None

    def station_status(self, district: str | None = None) -> list[dict]:
        district = district or settings.district
        latest = cache.get(f"latest:{district}", {})
        status = cache.get("stations", {})
        now = self._now(district)
        faulty = set()
        with session() as s:
            for a in s.scalars(select(Alert).where(Alert.cls == "sensor_fault",
                                                   Alert.status.in_(("open", "confirmed")))):
                if a.details.get("faulty_sensor"):
                    faulty.add(str(a.details["faulty_sensor"]))
        out = []
        for n in self.pipe.sensors:
            st = status.get(f"AQ-{n}", {})
            seen = datetime.fromisoformat(st["last_seen"]) if st.get("last_seen") else None
            issues = []
            if n in faulty:
                issues.append("sensor_fault")
            if seen is None:
                issues.append("no_data")
            elif now and (now - seen).total_seconds() > STALE_S:
                issues.append("stale")
            if st.get("battery_v") is not None and st["battery_v"] < LOW_BATTERY_V:
                issues.append("low_battery")
            if st.get("rssi_dbm") is not None and st["rssi_dbm"] < WEAK_RSSI_DBM:
                issues.append("weak_signal")
            lat, lon = self._geo[n]
            out.append({"node": n, "station": f"AQ-{n}", "lat": lat, "lon": lon,
                        "pressure_m": latest.get("pressures", {}).get(n),
                        "battery_v": st.get("battery_v"), "rssi_dbm": st.get("rssi_dbm"), "temp_c": st.get("temp_c"),
                        "last_seen": st.get("last_seen"), "source": st.get("source", "iotda" if st else None),
                        "issues": issues, "state": "ok" if not issues else issues[0]})
        return out

    def station(self, node: str, last: int = 96) -> dict:
        if node not in self.pipe.sensors:
            raise KeyError(node)
        st = next(x for x in self.station_status() if x["node"] == node)
        with session() as s:
            rows = list(s.scalars(select(Reading).order_by(Reading.ts.desc()).limit(last)))[::-1]
            alerts = [as_dict(a) for a in s.scalars(select(Alert).order_by(Alert.opened_at.desc()).limit(200))
                      if str(a.details.get("faulty_sensor")) == node
                      or node in [c["node"] for c in (a.details.get("candidates") or [])]]
        p = [r.pressures.get(node) for r in rows]
        vals = np.array([v for v in p if v is not None], dtype=float)
        # normal band per time of day (same half-hour slot), from all stored history
        band = self._normal_bands([node], [r.ts for r in rows])[node]
        return {**st, "ts": [r.ts.isoformat() for r in rows], "pressure_m": p,
                "normal_low": band[0], "normal_high": band[1],
                "stats": {"min": round(float(vals.min()), 2), "max": round(float(vals.max()), 2),
                          "mean": round(float(vals.mean()), 2)} if len(vals) else None,
                "alerts": alerts[:20]}

    def _normal_bands(self, nodes: list[str], ts: list[datetime]) -> dict[str, tuple[list, list]]:
        """10th-90th percentile of each station at the same half-hour of the day."""
        slot, wanted = lambda t: t.hour * 2 + t.minute // 30, {t.hour * 2 + t.minute // 30 for t in ts}
        by: dict[tuple, list[float]] = {}
        with session() as s:
            for t, p in s.execute(select(Reading.ts, Reading.pressures).order_by(Reading.ts.desc()).limit(2000)):
                if slot(t) in wanted:
                    for n in nodes:
                        if p.get(n) is not None:
                            by.setdefault((n, slot(t)), []).append(p[n])
        q = {k: [round(float(x), 2) for x in np.percentile(v, [10, 90])] for k, v in by.items() if len(v) >= 3}
        return {n: tuple([q.get((n, slot(t)), (None, None))[i] for t in ts] for i in (0, 1)) for n in nodes}

    def health(self, open_alerts: list | None = None) -> dict:
        """Network health 0-100 shown as the SABIL drop: open alerts, stations, live anomaly score."""
        if open_alerts is None:
            with session() as s:
                open_alerts = list(s.scalars(select(Alert).where(Alert.status.in_(("open", "confirmed")))))
        reasons, score = [], 100
        for a in open_alerts:
            if _penalty(a.priority):
                score -= _penalty(a.priority)
                reasons.append(f"alerte n°{a.id} ({PRIO_FR.get(a.priority, a.priority)})")
        bad = [x["station"] for x in self.station_status() if x["state"] not in ("ok", "no_data")]
        if bad:
            score -= round(30 * len(bad) / len(self.pipe.sensors))       # the share of stations counts
            reasons.append(f"{len(bad)} station(s) à vérifier")
        latest = cache.get(f"latest:{settings.district}", {})
        thr = self.monitors[settings.district].threshold if settings.district in self.monitors else self.pipe.threshold
        if latest.get("score", 0) > thr:
            score -= 10
            reasons.append("score d'anomalie au-dessus du seuil")
        score = max(0, min(100, score))
        level = "bon" if score >= 80 else "surveillé" if score >= 50 else "dégradé"
        return {"score": score, "level": level, "reasons": reasons}

    # ---------------- leak zone pop-up: everything known about one alert ----------------
    def _graph(self) -> nx.Graph:
        if not hasattr(self, "_G"):
            G = nx.Graph()
            for pid, p in self._wn.links():                  # valves and pumps connect parts of L-Town
                G.add_edge(p.start_node_name, p.end_node_name, pipe=pid, length=float(getattr(p, "length", 0) or 0),
                           diameter_mm=round((getattr(p, "diameter", 0) or 0) * 1000))
            self._G = G
        return self._G

    def alert_context(self, alert_id: int) -> dict:
        a = self.alert(alert_id)
        if not a:
            raise KeyError(alert_id)
        G, d = self._graph(), a["details"]
        now = self._now(a["district"])
        opened = datetime.fromisoformat(a["opened_at"])
        end = datetime.fromisoformat(a["closed_at"]) if a.get("closed_at") and a["status"] != "open" else now
        duration_h = max((end - opened).total_seconds() / 3600, 0) if end else None
        cands = d.get("candidates") or []
        lead = cands[0]["node"] if cands else (str(d["faulty_sensor"]) if d.get("faulty_sensor") else None)
        size = cands[0].get("est_size_m3h", 0) if cands else 0      # size at the most likely location

        zone = []
        for c in cands:
            n = c["node"]
            zone.append({**c, "lat": self._geo[n][0], "lon": self._geo[n][1],
                         "pipes": [{"id": G.edges[n, nb]["pipe"], "to": nb, "length_m": round(G.edges[n, nb]["length"]),
                                    "diameter_mm": G.edges[n, nb]["diameter_mm"]} for nb in G.neighbors(n)]})

        # readings around the event: 24 h before onset -> now
        with session() as s:
            rows = list(s.scalars(select(Reading).where(Reading.district == a["district"],
                                                         Reading.ts >= opened - timedelta(hours=24))
                                  .order_by(Reading.ts).limit(400)))
            before = list(s.scalars(select(Reading).where(Reading.district == a["district"], Reading.ts < opened)
                                    .order_by(Reading.ts.desc()).limit(STEPS_PER_DAY * 3)))
        slot = lambda t: t.hour * 2 + t.minute // 30
        last = rows[-1] if rows else None

        def baseline(get, t):
            v = [get(r) for r in before if slot(r.ts) == slot(t) and get(r) is not None]
            return float(np.mean(v)) if v else None

        flow_now = last.flow_m3h if last else None
        flow_base = baseline(lambda r: r.flow_m3h, last.ts) if last else None
        thr = self.monitors[a["district"]].threshold if a["district"] in self.monitors else self.pipe.threshold

        status = cache.get("stations", {})
        bands = self._normal_bands(self.pipe.sensors, [last.ts]) if last else {}
        far = nx.single_source_dijkstra_path_length(G, lead, weight="length") if lead in G else {}
        stations = []
        for n in self.pipe.sensors:
            st = status.get(f"AQ-{n}", {})
            p_now = last.pressures.get(n) if last else None
            p_base = baseline(lambda r: r.pressures.get(n), last.ts) if last else None
            band = bands.get(n, ([None], [None]))
            dist = far.get(n)
            since = opened - timedelta(minutes=60)
            hist = [h for h in cache.get(f"telemetry:AQ-{n}", [])
                    if datetime.fromisoformat(str(h["ts"]).replace(" ", "T")) >= since]
            drops = [h["max_drop_bar_s"] for h in hist if h.get("max_drop_bar_s") is not None]
            vibs = [h["vibration"] for h in hist if h.get("vibration") is not None]
            stations.append({
                "peak_drop_bar_s": min(drops) if drops else None, "peak_vibration": max(vibs) if vibs else None,
                "station": f"AQ-{n}", "node": n, "distance_m": round(dist) if dist is not None else None,
                "pressure_m": p_now, "pressure_normal_m": round(p_base, 2) if p_base is not None else None,
                "delta_m": round(p_now - p_base, 2) if p_now is not None and p_base is not None else None,
                "normal_low": band[0][0], "normal_high": band[1][0],
                **{k: st.get(k) for k in ("pressure_min_bar", "pressure_max_bar", "pressure_sd_bar", "max_drop_bar_s",
                                          "vibration", "battery_v", "rssi_dbm", "temp_c", "msg_type", "last_seen", "source")}})
        stations.sort(key=lambda x: (x["distance_m"] is None, x["distance_m"] or 0))
        near = [x["node"] for x in stations[:3]]
        vib = {f"AQ-{n}": [{"ts": h["ts"], "v": h.get("vibration")} for h in cache.get(f"telemetry:AQ-{n}", [])
                           if h.get("vibration") is not None] for n in near}

        sysd = {x["id"]: x for x in self.system()["services"]}
        sent = [n for n in notify.SENT if n["alert_id"] == alert_id]
        hw = [
            {**sysd["iotda"], "what": f"Mesures des stations {', '.join('AQ-' + n for n in near)} reçues par IoTDA "
                                      f"(pression, débit, vibration, batterie, signal)"},
            {**sysd["dcs"], "what": "Dernières valeurs et alerte diffusées en direct au tableau de bord"},
            {**sysd["modelarts"], "what": f"Détection (seuil {thr:.2f}), classification XGBoost, localisation par sensibilité"},
            {**sysd["rds"], "what": f"Alerte n°{alert_id} et {len(rows)} mesures enregistrées"},
            {**sysd["smn"], "what": f"{len(sent)} notification(s) SMS / e-mail envoyée(s)"},
            {**sysd["maas"], "what": "Explication de l'alerte par l'assistant (bouton « Expliquer »)"},
        ]
        return {
            "alert": a, "now": now.isoformat() if now else None, "duration_h": round(duration_h, 1) if duration_h is not None else None,
            "leak": {"node": lead, "est_size_m3h": size,
                     "water_lost_m3": round(size * duration_h) if duration_h is not None and a["cls"] in LEAKS else None},
            "zone": zone,
            "flow": {"now_m3h": flow_now, "normal_m3h": round(flow_base, 1) if flow_base is not None else None,
                     "change_pct": round((flow_now - flow_base) / flow_base * 100, 1) if flow_now and flow_base else None,
                     "first_4h_change_pct": d.get("flow_change_pct"), "first_4h_pressure_change_m": d.get("pressure_change_m")},
            "score": {"now": round(last.score, 3) if last else None, "threshold": round(thr, 3)},
            "classification": d.get("proba") or {},
            "stations": stations,
            "series": {"ts": [r.ts.isoformat() for r in rows], "flow_m3h": [r.flow_m3h for r in rows],
                       "score": [round(r.score, 3) for r in rows],
                       "pressures": {f"AQ-{n}": [r.pressures.get(n) for r in rows] for n in near},
                       "vibration": vib, "onset": a["opened_at"]},
            "isolation": self.isolate(lead) if cands and lead in G else None,
            "notifications": sent,
            "huawei": hw,
        }

    # ---------------- Huawei Cloud services in use ----------------
    def system(self) -> dict:
        db = settings.database_url.split(":", 1)[0]
        iot_last = cache.get("iotda:last")
        llm = bool(settings.llm_base_url and settings.llm_api_key)
        host = urlparse(settings.llm_base_url).hostname or ""
        maas = not llm or "modelarts" in host               # else an outside endpoint, e.g. api.groq.com -> "Groq"
        with session() as s:
            n = {m: s.scalar(select(func.count()).select_from(m)) for m in (Reading, Alert, WorkOrder)}
            leak = next((a for a in s.scalars(select(Alert).where(Alert.cls.in_(LEAKS)).order_by(Alert.id.desc()).limit(20))
                         if "received_at" in a.details and not a.details.get("slow_drift")), None)
        journey = None
        if leak:
            d = leak.details
            sms = next((x["at"] for x in notify.SENT if x["alert_id"] == leak.id), None)
            seconds = lambda t: max((datetime.fromisoformat(t) - datetime.fromisoformat(d["received_at"])).total_seconds(), 0)
            journey = {"alert_id": leak.id, "cls": leak.cls, "detect_h": d.get("window_steps", 1) * TIMESTEP_S / 3600,
                       "sms_s": seconds(sms) if sms else None,
                       "plan_s": seconds(d["incident"]["timeline"][0]["at"]) if d.get("incident") else None}
        blind = json.loads((ARTIFACTS / "battledim_first_run.json").read_text())["2019"]
        model = {"classes": len(self.pipe.meta["classes"]), "trained_on": self.pipe.meta.get("trained_on"),
                 "trained_at": self.pipe.meta.get("trained_at"), "found": blind["found"], "leaks": blind["leaks"],
                 "false_alarms": blind["false_alarms"], "top3_m": blind["median_top3_m"]}
        count = {"iotda": n[Reading], "rds": sum(n.values()), "dcs": events.last_seq(), "smn": len(notify.SENT),
                 "maas": int(cache.get("chat:n", 0)), "modelarts": n[Alert]}
        services = [
            {"id": "iotda", "name": "IoTDA", "short": "IoTDA", "role": "Réception des mesures des stations",
             "cloud": bool(settings.iotda_endpoint),
             "detail": (f"dernier message {iot_last}" if iot_last else "aucun message reçu")
             + ("" if settings.iotda_endpoint else " (format IoTDA, envoi local)")},
            {"id": "rds", "name": "RDS for PostgreSQL", "short": "RDS", "role": "Historique, alertes, ordres de travail",
             "cloud": db.startswith("postgres"), "detail": "PostgreSQL" if db.startswith("postgres") else "SQLite local"},
            {"id": "dcs", "name": "DCS for Redis", "short": "DCS", "role": "Dernières valeurs, état des stations",
             "cloud": bool(settings.redis_url), "detail": "Redis" if settings.redis_url else "cache mémoire local"},
            {"id": "smn", "name": "SMN", "short": "SMN", "role": "SMS et e-mails d'alerte",
             "cloud": settings.notify_mode == "smn", "detail": "topic SMN" if settings.notify_mode == "smn" else "console"},
            {"id": "maas", "name": "ModelArts Studio (MaaS)" if maas else f"LLM en ligne ({host})",
             "short": "MaaS" if maas else host.split(".")[-2:][0].capitalize(), "role": "Assistant d'exploitation",
             "cloud": llm and maas, "online": llm, "detail": settings.llm_model if llm else "mode hors ligne"},
            {"id": "modelarts", "name": "ModelArts", "short": "ModelArts", "role": "Modèles de détection et classification",
             "cloud": "modelarts" in str(self.pipe.meta.get("trained_on", "")).lower(),
             "detail": ("entraînés sur " + self.pipe.meta["trained_on"]) if "modelarts" in str(self.pipe.meta.get("trained_on", "")).lower()
             else "entraînés en local"},
        ]
        return {"services": [{**x, "count": count[x["id"]]} for x in services], "journey": journey, "model": model}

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
        saved = sum(((a.details.get("candidates") or [{}])[0]).get("est_size_m3h", 0) * BASELINE_AWARENESS_H for a in leaks)
        # water lost by leaks still open: estimated size x time since onset (simulated clock = latest frame)
        now = self._now()
        lost = 0.0
        for a in open_:
            if a.cls in ("burst", "growing_leak", "background_leak") and now:
                size = ((a.details.get("candidates") or [{}])[0]).get("est_size_m3h", 0)
                lost += size * max((now - a.opened_at).total_seconds(), 0) / 3600
        health = self.health(open_)
        return {"open_alerts": len(open_), "critical_open": sum(a.priority == "critical" for a in open_),
                "water_lost_open_m3": round(lost), "health": health,
                "alerts_total": len(alerts),
                "false_alarm_rate": round(sum(a.status == "false_alarm" for a in judged) / len(judged), 3) if judged else None,
                "confirmed_leaks": len(leaks), "water_saved_m3_estimate": round(saved),
                "stations": len(self.pipe.sensors), "model": self.pipe.meta.get("network")}


PRIO_FR = {"critical": "critique", "high": "haute", "medium": "moyenne", "maintenance": "maintenance"}


def _penalty(prio: str) -> int:
    return {"critical": 40, "high": 20, "medium": 10, "maintenance": 5}.get(prio, 0)


_service: AquaLeakService | None = None


def get_service() -> AquaLeakService:
    global _service
    if _service is None:
        _service = AquaLeakService()
    return _service
