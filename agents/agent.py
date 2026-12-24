"""AquaLeak Ops Agent: answers operators in French, Arabic or English and acts through tools.

LLM mode   : any OpenAI-compatible chat endpoint with tool calling. On Huawei Cloud use
             ModelArts Studio (MaaS): LLM_BASE_URL=https://api-ap-southeast-1.modelarts-maas.com/openai/v1
             LLM_API_KEY=<MaaS API key>  LLM_MODEL=<model name shown in MaaS>
             Open-source models on Groq: LLM_BASE_URL=https://api.groq.com/openai/v1
             LLM_API_KEY=<Groq key>  LLM_MODEL=openai/gpt-oss-120b (or llama-3.3-70b-versatile)
Offline    : no key configured (or the LLM is unreachable) -> a small rule-based router uses
             the same tools, so demos and tests never depend on network access.

    python -m agents.agent "why was alert 1 raised?"
"""
from __future__ import annotations

import json
import re
import sys

import httpx

from agents import tools
from middleware.settings import settings

SYSTEM = """You are SABIL, the operations assistant for a Tunisian drinking-water utility.
You help the on-call operator understand alerts and act fast. Rules:
- Always ground answers in tool results; never invent readings, alerts or locations.
- Answer in the operator's language (French, Arabic or English), short and practical.
- For a leak: say what happened, how sure the AI is, where to go first, which pipes to close.
- Explain confidence honestly; if the AI is unsure, recommend confirming on site.
- Only create work orders or record verdicts when the operator asks for it.
- Priorities: burst=critical (go now), growing_leak=high (today), background_leak=medium (this week),
  unusual_consumption=info, operational_change=ignore, sensor_fault=maintenance (72 h)."""


class OpsAgent:
    def __init__(self, max_steps: int = 6):
        self.max_steps = max_steps

    def chat(self, message: str, history: list[dict] | None = None) -> dict:
        if settings.llm_base_url and settings.llm_api_key:
            try:
                return self._llm(message, history or [])
            except Exception as exc:          # fall back rather than fail the operator
                out = self._offline(message)
                out["note"] = f"LLM unavailable ({type(exc).__name__}); answered offline."
                return out
        return self._offline(message)

    # ------------------------------------------------------------------ LLM loop
    def _llm(self, message: str, history: list[dict]) -> dict:
        msgs = [{"role": "system", "content": SYSTEM}, *history[-8:], {"role": "user", "content": message}]
        trace = []
        with httpx.Client(timeout=60) as http:
            for _ in range(self.max_steps):
                r = http.post(f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                              headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                              json={"model": settings.llm_model, "messages": msgs,
                                    "tools": tools.openai_tools(), "temperature": 0.2})
                r.raise_for_status()
                m = r.json()["choices"][0]["message"]
                calls = m.get("tool_calls") or []
                if not calls:
                    return {"reply": m.get("content") or "", "tool_calls": trace, "mode": "llm", "model": settings.llm_model}
                msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
                for c in calls:
                    name = c["function"]["name"]
                    args = json.loads(c["function"].get("arguments") or "{}")
                    try:
                        result = tools.call(name, args)
                    except Exception as exc:
                        result = {"error": str(exc)}
                    trace.append({"tool": name, "args": args})
                    msgs.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": json.dumps(result, default=str)[:6000]})
        return {"reply": "I could not finish within the step limit.", "tool_calls": trace, "mode": "llm",
                "model": settings.llm_model}

    # ------------------------------------------------------------------ offline router
    def _offline(self, message: str) -> dict:
        m = message.lower()
        lang = "fr" if re.search(r"\b(pourquoi|fuites?|alertes?|vannes?|équipes?|ordre|état|rapport|quel(le)?s?|fermer|isoler|conduites?|dernière|stations? de)\b", m) else \
            "ar" if re.search(r"[\u0600-\u06FF]", m) else "en"
        num = re.search(r"#?\b(\d+)\b", m)
        place = re.search(r"\bn\d+\b", m)                 # nodes are called n1, n2 ...; a bare number is an alert
        trace: list[dict] = []

        def use(name, **args):
            trace.append({"tool": name, "args": args})
            return tools.call(name, args)

        def latest_alert_id():
            al = use("list_alerts", limit=1)
            return al[0]["id"] if al else None

        if re.search(r"isol|vanne|valve|close|fermer|سك", m):
            node = place.group(0) if place else None
            if not node:
                aid = int(num.group(1)) if num else latest_alert_id()
                ex = use("explain_alert", alert_id=aid) if aid else {}
                node = (ex.get("likely_locations") or [{}])[0].get("node")
            if not node:
                return self._out({"en": "No location to isolate yet.", "fr": "Aucune zone de fuite à isoler pour l'instant.",
                                  "ar": "لا يوجد موقع لعزله بعد."}[lang], trace)
            p = use("isolation_plan", node=node)
            if "error" in p:
                return self._out(p["error"], trace)
            txt = {"en": f"To isolate node {node}, close pipes {', '.join(p['close_pipes'])}. "
                         f"Nodes without water: {', '.join(p['nodes_without_water'])} (~{p['demand_cut_m3h']} m3/h of demand).",
                   "fr": f"Pour isoler le nœud {node}, fermez les conduites {', '.join(p['close_pipes'])}. "
                         f"Nœuds privés d'eau : {', '.join(p['nodes_without_water'])} (~{p['demand_cut_m3h']} m3/h).",
                   "ar": f"لعزل العقدة {node} أغلق الأنابيب {', '.join(p['close_pipes'])}."}[lang]
            return self._out(txt, trace)

        if re.search(r"work order|ordre|send|envoy|team|équipe|فريق", m):
            aid = int(num.group(1)) if num else latest_alert_id()
            if not aid:
                return self._out("There is no alert to assign.", trace)
            w = use("create_work_order", alert_id=aid)
            return self._out({"en": f"Work order #{w['id']} created for alert #{aid} ({w['team']}). {w['instructions']}",
                              "fr": f"Ordre de travail n°{w['id']} créé pour l'alerte n°{aid} ({w['team']}). {w['instructions']}",
                              "ar": f"تم إنشاء أمر العمل رقم {w['id']} للتنبيه رقم {aid}."}[lang], trace)

        if re.search(r"incident|vérif|verif|check", m):
            aid = int(num.group(1)) if num else latest_alert_id()
            inc = use("get_incident", alert_id=aid) if aid else {"error": "no alert"}
            if "error" in inc:
                return self._out({"en": "The incident agent has not handled this alert.", "fr": "L'agent d'incident n'a pas traité cette alerte.",
                                  "ar": "لم يعالج وكيل الحوادث هذا التنبيه."}[lang], trace)
            steps = " ".join(f"{e['at'][11:16]} {e['text']}." for e in inc["timeline"])
            return self._out(f"{inc['why']} [{inc['status']}] {steps}", trace)

        if re.search(r"why|explain|pourquoi|expli|détail|لماذا", m) or (num and "alert" in m):
            aid = int(num.group(1)) if num else latest_alert_id()
            if not aid:
                return self._out({"en": "There is no alert yet.", "fr": "Aucune alerte pour l'instant.", "ar": "لا توجد تنبيهات بعد."}[lang], trace)
            e = use("explain_alert", alert_id=aid)
            if "error" in e:
                return self._out(e["error"], trace)
            ev, locs = e["evidence"], e["likely_locations"]
            where = ", ".join(f"node {c['node']} ({c['score']:.0%})" for c in locs) or "no location (not a leak)"
            if lang == "fr":
                txt = (f"Alerte n°{e['id']} : {e['class'].replace('_', ' ')} (priorité {e['priority']}), "
                       f"confiance {e['confidence']:.0%}. Indices : débit d'entrée {ev['inlet_flow_change_pct']} %, "
                       f"pression moyenne {ev['mean_pressure_change_m']} m. Zones probables : {where}.")
            else:
                txt = (f"Alert #{e['id']} is a {e['class'].replace('_', ' ')} ({e['priority']} priority), "
                       f"{e['confidence']:.0%} confidence. The AI saw {e['why']}: inlet flow "
                       f"{ev['inlet_flow_change_pct']:+} %, mean pressure {ev['mean_pressure_change_m']:+} m in the first hours "
                       f"(alert open for {ev['hours_observed']} h). Most likely: {where}.")
                if e["confidence"] < 0.6:
                    txt += " Confidence is moderate: confirm on site before closing valves."
            return self._out(txt, trace)

        if re.search(r"station|battery|batterie|signal", m):
            st = use("station_health")
            bad = [s for s in st if s.get("state") not in ("ok", None)]
            if lang == "fr":
                head = f"{len(st) - len(bad)} station(s) sur {len(st)} sans problème."
                tail = " ".join(f"AQ-{s['node']} : {', '.join(s.get('issues', []))}." for s in bad)
            else:
                head = f"{len(st) - len(bad)} of {len(st)} stations OK."
                tail = " ".join(f"AQ-{s['node']}: {', '.join(s.get('issues', []))}." for s in bad)
            return self._out((head + " " + tail).strip(), trace)

        s = use("network_status")
        k = s["kpis"]
        crit = [a for a in s["open_alerts"] if a["priority"] in ("critical", "high")]
        if lang == "fr":
            txt = (f"Réseau : {k['open_alerts']} alerte(s) ouverte(s) dont {k['critical_open']} critique(s). "
                   f"{k['stations']} stations actives." + (f" Priorité : alerte n°{crit[0]['id']} ({crit[0]['cls']})." if crit else ""))
        else:
            txt = (f"Network: {k['open_alerts']} open alert(s), {k['critical_open']} critical. "
                   f"{k['stations']} stations reporting." + (f" Act first on alert #{crit[0]['id']} ({crit[0]['cls']})." if crit else " Nothing urgent."))
        return self._out(txt, trace)

    @staticmethod
    def _out(reply: str, trace: list) -> dict:
        return {"reply": reply, "tool_calls": trace, "mode": "offline"}


if __name__ == "__main__":
    print(json.dumps(OpsAgent().chat(" ".join(sys.argv[1:]) or "status"), indent=2, ensure_ascii=False))
