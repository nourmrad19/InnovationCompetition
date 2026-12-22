"""Field work: send a team to a leak, follow it to the site, and warn the residents of the zone by SMS.

- Teams live in the database (RDS on Huawei Cloud); three are created at first start, edit them with
  POST /api/teams.
- The technician opens /tech/<work order>?t=<token> on the phone: it sends GPS positions, opens Google Maps
  navigation, and has "on site" / "mission done" buttons. Positions go to the cache (DCS for Redis).
- Residents come from the utility's customer file (POST /api/residents/import, one line per address:
  node,phone,lang,name). The SMS goes out through Huawei Cloud Message & SMS (MSGSMS) when RESIDENT_SMS_MODE=msgsms,
  otherwise it is only logged. Fictional demo residents are never sent for real.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import logging
import math
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import networkx as nx
from sqlalchemy import func, select

from middleware import events
from middleware.cache import cache
from middleware.db import (Alert, MissionEvent, Resident, ResidentNotice, Team, WorkOrder, as_dict, session,
                           utcnow)
from middleware.settings import settings

log = logging.getLogger("aqualeak.field")

ARRIVE_M = 60            # the team is "on site" within 60 m of the leak
SPEED_KMH = 30           # urban driving speed for the arrival estimate
TRAIL = 400              # positions kept per mission
LEAKS = ("burst", "growing_leak", "background_leak")
ROOT = Path(__file__).resolve().parents[1]


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def _f(x) -> float:
    return round(float(x), 6)


def _row(x) -> dict:
    return as_dict(x)


class Field:
    def __init__(self, svc):
        self.svc = svc

    # ---------------- data files (teams, residents) ----------------
    @staticmethod
    def _path(name: str) -> Path:
        p = Path(name)
        return p if p.is_absolute() else ROOT / p

    def _changed(self, name: str) -> Path | None:
        """The file, if it exists and changed since it was last loaded (edits are picked up without a restart)."""
        p = self._path(name)
        if not p.exists():
            return None
        stamp = f"{p.stat().st_mtime_ns}:{p.stat().st_size}"
        if cache.get(f"file:{p}") == stamp:
            return None
        cache.set(f"file:{p}", stamp)
        return p

    def sync_files(self) -> None:
        """data/teams.csv and data/residents.csv -> database (RDS on Huawei Cloud)."""
        p = self._changed(settings.teams_file)
        if p:
            for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig")), skipinitialspace=True):
                r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
                if not r.get("name") or r["name"].startswith("#"):
                    continue
                d = {k: r.get(k) or None for k in ("name", "leader", "phone", "vehicle", "base_label")}
                d["phone"] = (r.get("phone") or "").replace(" ", "")
                for k in ("base_lat", "base_lon"):
                    d[k] = float(r[k]) if r.get(k) else None
                self.seed_teams()
                self.upsert_team(d)
            log.info("teams loaded from %s", p)
        p = self._changed(settings.residents_file)
        if p:
            n = self.import_residents(p.read_text(encoding="utf-8-sig"), replace=True)
            log.info("residents loaded from %s: %s", p, n)

    # ---------------- teams ----------------
    def seed_teams(self) -> None:
        with session() as s:
            if s.scalar(select(func.count(Team.id))):
                return
            wn, geo = self.svc._wn, self.svc._geo
            bases = [*wn.reservoir_name_list, *wn.tank_name_list][:3] or [wn.junction_name_list[0]]
            labels = {"R": "Station de pompage", "T": "Réservoir"}
            for i, (b, letter) in enumerate(zip(bases, "ABC")):
                s.add(Team(name=f"Équipe {letter}", leader=f"Chef d'équipe {letter}", phone="",
                           vehicle=f"Camion d'intervention 0{i + 1}", base_lat=_f(geo[b][0]), base_lon=_f(geo[b][1]),
                           base_label=f"{labels.get(b[0], 'Dépôt')} {b}"))
            s.commit()

    def upsert_team(self, d: dict) -> dict:
        with session() as s:
            t = s.get(Team, d["id"]) if d.get("id") else s.scalar(select(Team).where(Team.name == d["name"]))
            if t is None:
                t = Team(name=d["name"], base_lat=d.get("base_lat", settings.map_lat),
                         base_lon=d.get("base_lon", settings.map_lon))
                s.add(t)
            for k in ("name", "leader", "phone", "vehicle", "base_lat", "base_lon", "base_label"):
                if d.get(k) is not None:
                    setattr(t, k, d[k])
            s.commit()
            return _row(t)

    def leak_point(self, alert: Alert | dict) -> tuple[str, float, float] | None:
        d = alert["details"] if isinstance(alert, dict) else alert.details
        cands = d.get("candidates") or []
        node = cands[0]["node"] if cands else (str(d["faulty_sensor"]) if d.get("faulty_sensor") else None)
        if not node or node not in self.svc._geo:
            return None
        return node, _f(self.svc._geo[node][0]), _f(self.svc._geo[node][1])

    def teams(self, alert_id: int | None = None) -> list[dict]:
        self.seed_teams()
        self.sync_files()
        with session() as s:
            target = None
            if alert_id:
                a = s.get(Alert, alert_id)
                target = self.leak_point(a) if a else None
            active = {}
            for w in s.scalars(select(WorkOrder).where(WorkOrder.status != "done")):
                active.setdefault(w.team, w)
            out = []
            for t in s.scalars(select(Team).order_by(Team.name)):
                w = active.get(t.name)
                here = self._last_pos(w.id) if w else None
                at = (here["lat"], here["lon"]) if here else (t.base_lat, t.base_lon)
                dist = haversine_m(at, target[1:]) if target else None
                out.append({**_row(t), "busy": w is not None, "work_order_id": w.id if w else None,
                            "mission_status": w.status if w else None,
                            "distance_m": round(dist) if dist is not None else None,
                            "eta_min": round(dist / 1000 / SPEED_KMH * 60) if dist is not None else None})
            out.sort(key=lambda x: (x["busy"], x["distance_m"] if x["distance_m"] is not None else 1e12))
            return out

    # ---------------- missions ----------------
    def dispatch(self, alert_id: int, team_id: int, base_url: str = "") -> dict:
        self.seed_teams()
        self.sync_files()
        with session() as s:
            t = s.get(Team, team_id)
            if not t:
                raise KeyError(f"team {team_id}")
            name, phone = t.name, t.phone
            a = s.get(Alert, alert_id)
            where = self.leak_point(a) if a else None
            cls = a.cls if a else ""
        wo = self.svc.create_work_order(alert_id, team=name)
        token = secrets.token_urlsafe(12)
        cache.set(f"mission:token:{wo['id']}", token)
        self._event(wo["id"], "assigned", note=f"{name} envoyée")
        url = (settings.public_url or base_url).rstrip("/") + f"/tech/{wo['id']}?t={token}"
        sms = self.sms_technician(wo["id"], phone, url, cls, where[0] if where else "")
        events.publish("mission", {"work_order_id": wo["id"], "status": "assigned", "team": name, "alert_id": alert_id})
        return {**wo, "token": token, "tech_url": f"/tech/{wo['id']}?t={token}", "sms": sms}

    def sms_technician(self, wo_id: int, phone: str, url: str, cls: str, node: str) -> dict:
        """The mission link goes to the team leader's phone by SMS (no button to press)."""
        kind = {"burst": "casse", "growing_leak": "fuite", "background_leak": "fuite"}.get(cls, "intervention")
        geo = self.svc._geo.get(node)
        nav = (f" Itinéraire Google Maps : https://www.google.com/maps/dir/?api=1&destination={_f(geo[0])},{_f(geo[1])}"
               "&travelmode=driving" if geo else "")
        text = (f"SABIL - mission n°{wo_id} : {kind} au noeud {node}. "
                f"Ouvrez votre page de mission et appuyez sur Démarrer : {url}.{nav}")
        mode = settings.resident_sms_mode
        if not phone:
            out = {"sent": False, "to": "", "channel": mode, "reason": "no_phone"}
            note = "pas de numéro pour cette équipe : SMS non envoyé"
        elif mode == "msgsms":
            ok = send_msgsms([phone], text) > 0
            out = {"sent": ok, "to": phone, "channel": mode}
            note = f"lien envoyé par SMS au {phone}" if ok else f"échec de l'envoi du SMS au {phone}"
        else:
            log.warning("SMS to technician %s (local mode, not sent):\n%s", phone, text)
            out = {"sent": False, "to": phone, "channel": mode, "reason": "local"}
            note = f"mode local : SMS au {phone} écrit dans le journal du serveur"
        out.update(url=url, text=text, at=utcnow().isoformat(timespec="seconds"))
        cache.set(f"mission:sms:{wo_id}", out)
        self._event(wo_id, "link_sms", note=note)
        return out

    # ---------------- the technician presses "start" ----------------
    def start(self, wo_id: int) -> dict:
        """'Démarrer la mission': the team takes the road. With DEMO_DRIVE_SECONDS > 0 the drive from the team's
        base to the leak is simulated (positions every second); otherwise the phone sends its real GPS."""
        m = self.mission(wo_id)
        st = m["work_order"]["status"]
        if st == "done":
            return {"status": st, "mode": "none"}
        demo = settings.demo_drive_seconds > 0
        base = (m["team"]["base_lat"], m["team"]["base_lon"])
        if demo:
            cache.set(f"mission:trail:{wo_id}", [])               # the simulated drive starts at the team's base
        d0 = m["road"]["total_m"] if m["road"] else None
        cache.set(f"mission:d0:{wo_id}", d0)
        if st == "assigned":
            self.set_status(wo_id, "en_route", *base, note="départ (démonstration)" if demo else "départ")
        if demo and m["leak"]:
            threading.Thread(target=self._drive, args=(wo_id, settings.demo_drive_seconds), daemon=True).start()
        return {"status": "en_route" if st == "assigned" else st, "mode": "demo" if demo else "gps",
                "seconds": settings.demo_drive_seconds if demo else None}

    # ---------------- road from the team's base to the leak ----------------
    def road(self, wo_id: int) -> dict | None:
        """Driving route along the streets (OSRM, free, no key), kept for the whole mission; falls back to the
        network pipes when the routing service cannot be reached. Shown as the line the vehicle follows."""
        key = f"mission:road:{wo_id}"
        r = cache.get(key)
        if r:
            return r
        with session() as s:
            w = s.get(WorkOrder, wo_id)
            if not w:
                raise KeyError(wo_id)
            a = s.get(Alert, w.alert_id)
            t = s.scalar(select(Team).where(Team.name == w.team))
            target = self.leak_point(a) if a else None
            base = (t.base_lat, t.base_lon) if t else (settings.map_lat, settings.map_lon)
        if not target:
            return None
        pts, dur, src = None, None, "network"
        if settings.routing_url.lower() not in ("off", "none", "0"):
            try:
                import httpx
                u = (f"{settings.routing_url.rstrip('/')}/route/v1/driving/{base[1]},{base[0]};{target[2]},{target[1]}"
                     "?overview=full&geometries=geojson")
                j = httpx.get(u, timeout=6).json()
                if j.get("code") == "Ok":
                    pts = [[_f(lat), _f(lon)] for lon, lat in j["routes"][0]["geometry"]["coordinates"]]
                    dur, src = float(j["routes"][0]["duration"]), "osrm"
            except Exception as exc:
                log.info("routing service unreachable (%s): road drawn along the network", exc)
        if not pts:
            pts = [[_f(base[0]), _f(base[1])], *[[p["lat"], p["lon"]] for p in self.route(wo_id, from_base=True)]]
        if haversine_m(tuple(pts[-1]), target[1:]) > 5:          # the road ends at the street: walk to the leak
            pts.append([target[1], target[2]])
        cum = [0.0]
        for a_, b_ in zip(pts, pts[1:]):
            cum.append(cum[-1] + haversine_m(tuple(a_), tuple(b_)))
        r = {"pts": pts, "cum": [round(c, 1) for c in cum], "total_m": round(cum[-1]), "duration_s": dur, "source": src}
        cache.set(key, r)
        return r

    @staticmethod
    def _along(road: dict, p: tuple[float, float]) -> tuple[int, float]:
        """Index of the road vertex reached and metres left to the end of the road."""
        pts, cum = road["pts"], road["cum"]
        i = min(range(len(pts)), key=lambda k: haversine_m(tuple(pts[k]), p))
        if i < len(pts) - 1 and haversine_m(p, tuple(pts[i + 1])) < haversine_m(tuple(pts[i]), tuple(pts[i + 1])):
            i += 1                                               # already past vertex i
        return i, haversine_m(p, tuple(pts[i])) + (cum[-1] - cum[i])

    def _points(self, wo_id: int, step_m: float = 15) -> list[tuple[float, float]]:
        pts = [tuple(p) for p in self.road(wo_id)["pts"]]
        out = []
        for a, b in zip(pts, pts[1:]):
            n = max(1, int(haversine_m(a, b) // step_m))
            out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n)]
        return out + [pts[-1]]

    def _drive(self, wo_id: int, seconds: float) -> None:
        try:
            pts = self._points(wo_id)
            k = max(1, int(seconds))                             # one position per second
            idx = [round(i * (len(pts) - 1) / k) for i in range(1, k + 1)]
            for i in idx:
                time.sleep(seconds / k)
                r = self.position(wo_id, *pts[i], accuracy=8)
                if r["status"] in ("on_site", "done"):
                    return
        except Exception as exc:
            log.error("demo drive of mission %s failed: %s", wo_id, exc)

    def _event(self, wo_id: int, kind: str, lat=None, lon=None, note: str = "") -> None:
        with session() as s:
            s.add(MissionEvent(work_order_id=wo_id, kind=kind, lat=lat, lon=lon, note=note[:500]))
            s.commit()

    def _last_pos(self, wo_id: int) -> dict | None:
        trail = cache.get(f"mission:trail:{wo_id}", [])
        return trail[-1] if trail else None

    def check_token(self, wo_id: int, token: str | None) -> bool:
        good = cache.get(f"mission:token:{wo_id}")
        return bool(good) and secrets.compare_digest(str(good), str(token or ""))

    def token(self, wo_id: int) -> str:
        """Operators can (re)open the technician link from the dashboard."""
        tok = cache.get(f"mission:token:{wo_id}")
        if not tok:
            tok = secrets.token_urlsafe(12)
            cache.set(f"mission:token:{wo_id}", tok)
        return tok

    def position(self, wo_id: int, lat: float, lon: float, accuracy: float | None = None) -> dict:
        with session() as s:
            w = s.get(WorkOrder, wo_id)
            if not w:
                raise KeyError(wo_id)
            a = s.get(Alert, w.alert_id)
            status = w.status
        if status == "done":                                    # a finished mission is not tracked any more
            return {"status": status, "distance_m": None}
        trail = cache.get(f"mission:trail:{wo_id}", [])
        p = {"lat": _f(lat), "lon": _f(lon), "acc": accuracy,
             "at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")}
        trail.append(p)
        cache.set(f"mission:trail:{wo_id}", trail[-TRAIL:])
        target = self.leak_point(a) if a else None
        dist = haversine_m((lat, lon), target[1:]) if target else None
        if status == "assigned":
            self.set_status(wo_id, "en_route", lat, lon)
            status = "en_route"
        if dist is not None and dist <= ARRIVE_M and status in ("assigned", "en_route"):
            self.set_status(wo_id, "on_site", lat, lon, note=f"arrivée détectée à {round(dist)} m de la fuite")
            status = "on_site"
        return {"status": status, "distance_m": round(dist) if dist is not None else None}

    def set_status(self, wo_id: int, status: str, lat=None, lon=None, note: str = "") -> dict:
        w = self.svc.update_work_order(wo_id, status)
        self._event(wo_id, status, lat, lon, note)
        events.publish("mission", {"work_order_id": wo_id, "status": status, "team": w["team"], "alert_id": w["alert_id"]})
        return w

    def route(self, wo_id: int, from_base: bool = False) -> list[dict]:
        """Path along the network pipes from the team's base (or last position) to the leak: the fallback road
        when the routing service is unreachable."""
        with session() as s:
            w = s.get(WorkOrder, wo_id)
            if not w:
                raise KeyError(wo_id)
            a = s.get(Alert, w.alert_id)
            t = s.scalar(select(Team).where(Team.name == w.team))
            target = self.leak_point(a) if a else None
            base = (t.base_lat, t.base_lon) if t else (settings.map_lat, settings.map_lon)
        if not target:
            return []
        pos = None if from_base else self._last_pos(wo_id)
        here = (pos["lat"], pos["lon"]) if pos else base
        geo = self.svc._geo
        start = min(geo, key=lambda n: haversine_m(here, geo[n]))
        G = self.svc._graph()
        try:
            path = nx.shortest_path(G, start, target[0], weight="length")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            path = [start, target[0]]
        return [{"lat": _f(geo[n][0]), "lon": _f(geo[n][1])} for n in path]

    def mission(self, wo_id: int) -> dict:
        with session() as s:
            w = s.get(WorkOrder, wo_id)
            if not w:
                raise KeyError(wo_id)
            a = s.get(Alert, w.alert_id)
            t = s.scalar(select(Team).where(Team.name == w.team))
            ev = [_row(e) for e in s.scalars(select(MissionEvent).where(MissionEvent.work_order_id == wo_id)
                                              .order_by(MissionEvent.id))]
            notices = [_row(n) for n in s.scalars(select(ResidentNotice).where(ResidentNotice.alert_id == w.alert_id)
                                                   .order_by(ResidentNotice.id.desc()))]
            wd, ad = _row(w), (_row(a) if a else None)
        target = self.leak_point(ad) if ad else None
        pos = self._last_pos(wo_id)
        team = _row(t) if t else {"name": wd["team"], "base_lat": settings.map_lat, "base_lon": settings.map_lon}
        frm = (pos["lat"], pos["lon"]) if pos else (team["base_lat"], team["base_lon"])
        dist = haversine_m(frm, target[1:]) if target else None
        road = self.road(wo_id) if target else None
        idx, eta = 0, (round(dist / 1000 / SPEED_KMH * 60) if dist is not None else None)
        if road:
            idx, left = self._along(road, frm)
            if wd["status"] in ("on_site", "done"):
                idx, left = len(road["pts"]) - 1, 0
            dist = left
            eta = round((road["duration_s"] * left / max(road["total_m"], 1) if road["duration_s"]
                         else left / 1000 / SPEED_KMH * 3600) / 60)
        dest = f"{target[1]},{target[2]}" if target else ""
        origin = f"{frm[0]},{frm[1]}"
        return {
            "work_order": wd, "alert": ad, "team": team, "position": pos,
            "trail": cache.get(f"mission:trail:{wo_id}", [])[-120:],
            "leak": {"node": target[0], "lat": target[1], "lon": target[2]} if target else None,
            "distance_m": round(dist) if dist is not None else None,
            "eta_min": eta,
            "road": {"pts": road["pts"], "reached": idx, "total_m": road["total_m"], "source": road["source"]} if road else None,
            "arrive_m": ARRIVE_M, "events": ev, "notices": notices,
            "start_distance_m": cache.get(f"mission:d0:{wo_id}"),
            "link_sms": cache.get(f"mission:sms:{wo_id}"),
            "demo_drive_seconds": settings.demo_drive_seconds,
            "google": {
                "directions": f"https://www.google.com/maps/dir/?api=1&origin={origin}&destination={dest}&travelmode=driving"
                if dest else None,
                "navigate": f"https://www.google.com/maps/dir/?api=1&destination={dest}&travelmode=driving" if dest else None,
                "embed": (f"https://maps.google.com/maps?saddr={origin}&daddr={dest}&output=embed" if dest else None),
                "place": f"https://maps.google.com/maps?q={dest}&z=17&output=embed" if dest else None,
            },
        }

    # ---------------- residents ----------------
    def import_residents(self, text: str, replace: bool = False) -> dict:
        rows, bad = [], 0
        for r in csv.reader(io.StringIO(text)):
            if not r or r[0].strip().lower() in ("node", "noeud", "nœud") or r[0].startswith("#"):
                continue
            node, phone = r[0].strip(), (r[1].strip() if len(r) > 1 else "")
            lang = (r[2].strip().lower() if len(r) > 2 and r[2].strip() else "ar")
            if (node != "*" and node not in self.svc._geo) or not phone.lstrip("+").replace(" ", "").isdigit() \
                    or lang not in ("ar", "en", "both"):
                log.warning("residents file: line refused: %s", ",".join(r))
                bad += 1
                continue
            rows.append(Resident(node=node, phone=phone.replace(" ", ""), lang=lang,
                                 name=(r[3].strip() if len(r) > 3 else "")[:64]))
        with session() as s:
            if replace:
                s.query(Resident).delete()
            s.add_all(rows)
            s.commit()
        return {"imported": len(rows), "rejected": bad}

    def zone(self, alert_id: int) -> dict:
        """Nodes that lose water during the repair + the leak zone, and the residents living there."""
        with session() as s:
            a = s.get(Alert, alert_id)
            if not a:
                raise KeyError(alert_id)
            ad = _row(a)
        cands = [c["node"] for c in (ad["details"].get("candidates") or []) if c["node"] in self.svc._geo]
        iso = self.svc.isolate(cands[0]) if cands else None
        nodes = sorted(set((iso["nodes_without_water"] if iso else []) + cands))
        self.sync_files()
        with session() as s:
            # node "*" in the residents file = receives the SMS of every zone (e.g. the utility's duty officer)
            res = list(s.scalars(select(Resident).where(Resident.node.in_([*nodes, "*"])))) if nodes else []
            total = s.scalar(select(func.count(Resident.id)))
        by_lang = {k: sum(r.lang == k for r in res) for k in ("ar", "en", "both")}
        return {"alert": ad, "nodes": nodes, "isolation": iso, "residents": len(res),
                "file": settings.residents_file,
                "demo_residents": sum(bool(r.demo) for r in res), "by_lang": by_lang, "registered_total": total or 0,
                "sample": [{"node": r.node, "phone": r.phone[:-4] + "••••", "lang": r.lang} for r in res[:5]]}

    def draft(self, alert_id: int, hours: float = 4, start: str | None = None) -> dict:
        z = self.zone(alert_id)
        a = z["alert"]
        node = (a["details"].get("candidates") or [{}])[0].get("node", "")
        tunis = timezone(timedelta(hours=1))           # Tunisia: UTC+1 all year
        when = start or (datetime.now(tunis) + timedelta(hours=1)).strftime("%H:%M")
        burst = a["cls"] == "burst"
        ar = (f"سبيل - إشعار: سيتم قطع الماء في منطقتكم (الحي القريب من النقطة {node}) ابتداءً من الساعة {when} "
              f"لمدة {hours:g} ساعات تقريبًا بسبب أشغال إصلاح {'انفجار في قناة الماء' if burst else 'تسرب في شبكة الماء'}. "
              + ("خطر: تجمع المياه وانهيار محتمل للطريق قرب مكان الأشغال، يرجى الابتعاد عنه. " if burst else
                 "يرجى عدم الاقتراب من مكان الحفر. ")
              + "ننصح بتخزين الماء. بعد عودة الماء اتركوا الحنفية مفتوحة دقيقتين. نعتذر عن الإزعاج.")
        en = (f"SABIL notice: water will be cut in your area (near point {node}) from {when} for about {hours:g} hours "
              f"for {'burst pipe' if burst else 'leak'} repair works. "
              + ("Danger: flooding and possible road collapse near the works, please keep away. " if burst else
                 "Please keep away from the excavation. ")
              + "Please store water. When water returns, let the tap run for 2 minutes. Sorry for the inconvenience.")
        return {**z, "text_ar": ar, "text_en": en, "start": when, "hours": hours, "channel": settings.resident_sms_mode}

    def notices(self, limit: int = 30) -> list[dict]:
        """SMS campaigns already sent to residents, newest first."""
        with session() as s:
            out = []
            for n in s.scalars(select(ResidentNotice).order_by(ResidentNotice.id.desc()).limit(limit)):
                a = s.get(Alert, n.alert_id)
                out.append({**_row(n), "alert": {"cls": a.cls, "status": a.status} if a else None})
            return out

    def residents_summary(self) -> dict:
        self.sync_files()
        with session() as s:
            rows = list(s.scalars(select(Resident)))
        return {"total": len(rows), "all_zones": sum(r.node == "*" for r in rows),
                "nodes": len({r.node for r in rows if r.node != "*"}), "file": settings.residents_file,
                "channel": settings.resident_sms_mode}

    def notify_residents(self, alert_id: int, text_ar: str, text_en: str, work_order_id: int | None = None) -> dict:
        z = self.zone(alert_id)
        with session() as s:
            res = list(s.scalars(select(Resident).where(Resident.node.in_([*z["nodes"], "*"])))) if z["nodes"] else []
        real = [r for r in res if not r.demo]
        groups = {"ar": [r.phone for r in real if r.lang == "ar"], "en": [r.phone for r in real if r.lang == "en"],
                  "both": [r.phone for r in real if r.lang == "both"]}
        texts = {"ar": text_ar, "en": text_en, "both": f"{text_ar}\n\n{text_en}"}
        mode = settings.resident_sms_mode
        sent = 0
        for lang, phones in groups.items():
            if not phones:
                continue
            if mode == "msgsms":
                sent += send_msgsms(phones, texts[lang])
            else:
                log.warning("SMS (%s) to %d residents:\n%s", mode, len(phones), texts[lang])
                sent += len(phones) if mode == "console" else 0
        with session() as s:
            n = ResidentNotice(alert_id=alert_id, work_order_id=work_order_id, channel=mode, recipients=len(res),
                               sent=sent, text_ar=text_ar[:1000], text_en=text_en[:1000], nodes=z["nodes"])
            s.add(n)
            s.commit()
            out = _row(n)
        if work_order_id:
            self._event(work_order_id, "residents_sms", note=f"SMS à {len(res)} habitant(s) ({mode})")
        events.publish("residents_sms", {"alert_id": alert_id, "recipients": len(res), "channel": mode})
        return {**out, "demo_skipped": len(res) - len(real)}


def send_msgsms(phones: list[str], text: str) -> int:
    """Huawei Cloud Message & SMS (MSGSMS) batch send. Needs an approved signature, a template whose single
    variable is the whole text, and MSGSMS_* in .env. Returns how many numbers were accepted."""
    import httpx
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    nonce = uuid.uuid4().hex
    digest = base64.b64encode(hashlib.sha256((nonce + now + settings.msgsms_app_secret).encode()).digest()).decode()
    headers = {"Authorization": 'WSSE realm="SDP",profile="UsernameToken",type="Appkey"',
               "X-WSSE": f'UsernameToken Username="{settings.msgsms_app_key}",PasswordDigest="{digest}",'
                         f'Nonce="{nonce}",Created="{now}"'}
    ok = 0
    for i in range(0, len(phones), 500):                     # API limit per call
        chunk = phones[i:i + 500]
        body = {"from": settings.msgsms_sender, "to": ",".join(chunk), "templateId": settings.msgsms_template_id,
                "templateParas": f'["{text[:480]}"]'}
        try:
            r = httpx.post(settings.msgsms_url, data=body, headers=headers, timeout=20)
            r.raise_for_status()
            ok += sum(1 for x in r.json().get("result", []) if x.get("status") == "000000")
        except Exception as exc:     # never break the dashboard because the SMS gateway failed
            log.error("MSGSMS send failed (%s)", exc)
    return ok
