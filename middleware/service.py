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
from middleware import events, notify
from middleware.cache import cache
from middleware.db import Alert, Reading, WorkOrder, as_dict, init_db, session, utcnow
from middleware.settings import settings

RANK = {"ignore": 0, "info": 1, "maintenance": 2, "medium": 3, "high": 4, "critical": 5}
BASELINE_AWARENESS_H = 72
WO_STATUSES = ("assigned", "on_site", "done")
LEAKS = ("burst", "growing_leak", "background_leak")
STALE_S = 2 * 3600          # no reading for 2 h (4 slots) -> station flagged
LOW_BATTERY_V = 3.5
WEAK_RSSI_DBM = -115   # report: without monitoring a leak is typically found after days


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
                "stations": self.pipe.sensors, "note": "réseau de référence LeakDB (Hanoï), placé sur Sousse pour la démo"}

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
            prev = cache.get(f"latest:{district}", {}).get("ts")
            prev = datetime.fromisoformat(str(prev).replace(" ", "T")) if prev else None
            if district in self.monitors and prev and ts == prev:
                return {"accepted": False, "reason": "duplicate frame"}
            if district in self.monitors and prev and ts < prev:
                # time went backwards: a new replay or a station clock reset -> start a fresh monitor,
                # so the next leak opens a NEW alert (banner + siren) instead of updating the old one
                self.monitors.pop(district, None)
                self.open_alert.pop(district, None)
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
                    self._push(as_dict(a), "new")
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
                    instructions = (f"Aller au nœud {cands[0]['node']} (puis {', '.join(c['node'] for c in cands[1:])}). "
                                    f"Pour isoler : fermer les conduites {', '.join(iso['close_pipes'])}. "
                                    f"Confirmer à la tige d'écoute avant de creuser.")
                else:
                    instructions = f"Vérifier l'événement '{a.cls}' dans le secteur {a.district}."
            w = WorkOrder(alert_id=alert_id, team=team, instructions=instructions)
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
        band = self._normal_band(node, [r.ts for r in rows])
        return {**st, "ts": [r.ts.isoformat() for r in rows], "pressure_m": p,
                "normal_low": band[0], "normal_high": band[1],
                "stats": {"min": round(float(vals.min()), 2), "max": round(float(vals.max()), 2),
                          "mean": round(float(vals.mean()), 2)} if len(vals) else None,
                "alerts": alerts[:20]}

    def _normal_band(self, node: str, ts: list[datetime]) -> tuple[list, list]:
        with session() as s:
            hist = [(r.ts, r.pressures.get(node)) for r in s.scalars(select(Reading).order_by(Reading.ts.desc()).limit(2000))]
        by_slot: dict[int, list[float]] = {}
        for t, v in hist:
            if v is not None:
                by_slot.setdefault(t.hour * 2 + t.minute // 30, []).append(v)
        lo, hi = [], []
        for t in ts:
            v = by_slot.get(t.hour * 2 + t.minute // 30, [])
            if len(v) >= 3:
                q = np.percentile(v, [10, 90])
                lo.append(round(float(q[0]), 2)); hi.append(round(float(q[1]), 2))
            else:
                lo.append(None); hi.append(None)
        return lo, hi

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
            score -= 5 * len(bad)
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
            for pid, p in self._wn.pipes():
                G.add_edge(p.start_node_name, p.end_node_name, pipe=pid, length=float(p.length),
                           diameter_mm=round(p.diameter * 1000))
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
        stations = []
        for n in self.pipe.sensors:
            st = status.get(f"AQ-{n}", {})
            p_now = last.pressures.get(n) if last else None
            p_base = baseline(lambda r: r.pressures.get(n), last.ts) if last else None
            band = self._normal_band(n, [last.ts]) if last else ([None], [None])
            dist = nx.shortest_path_length(G, lead, n, weight="length") if lead in G and n in G else None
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
        return {"services": [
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
            {"id": "maas", "name": "ModelArts Studio (MaaS)", "short": "MaaS", "role": "Assistant d'exploitation",
             "cloud": bool(settings.llm_base_url and settings.llm_api_key),
             "detail": settings.llm_model if settings.llm_base_url and settings.llm_api_key else "mode hors ligne"},
            {"id": "modelarts", "name": "ModelArts", "short": "ModelArts", "role": "Modèles de détection et classification",
             "cloud": "modelarts" in str(self.pipe.meta.get("trained_on", "")).lower(),
             "detail": ("entraînés sur " + self.pipe.meta["trained_on"]) if "modelarts" in str(self.pipe.meta.get("trained_on", "")).lower()
             else "entraînés en local"},
        ]}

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
