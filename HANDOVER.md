# Handover: make the ops agent agentic (3 agents)

Read `CLAUDE.md` first: its rules apply. Delete this file when the work below is done and merged.

## State on 2026-12-21
- `main` = `origin/main` (4f7422b). The project runs only on L-Town; Hanoi code, models and docs were removed.
- All 46 tests pass. Dashboard, siren, IoTDA path, work orders and the chat agent work end to end
  (`replay --cls burst` with the default seed 10 gives a clean "burst" alert in about a minute).
- Today the agent (`agents/agent.py`) is reactive only: it answers chat questions with 7 tools
  (`network_status`, `list_alerts`, `explain_alert`, `isolation_plan`, `create_work_order`, `record_feedback`,
  `station_health`). It never starts on its own and never checks results.
- Known quirk: many simulated bursts start as "burst" and are lowered to "growing leak" after 4 h
  (`DOWNGRADE_FRAMES` in `middleware/service.py`). Agent 2 is the natural place to hold the class with a reason.

## Goal
Three behaviours that a jury can watch in a 3-minute demo: sense -> decide -> act with approval -> check the result.
Keep it small: one new module, a few endpoints, one dashboard card, one test file.

### 1. Autonomous incident responder
Trigger: a new leak alert (the place is `AquaLeakService._push(alert, why)` with `why == "new"`, called from
`_handle_event`; `_known_leak` pushes growth). For each new leak alert, without any human input:
1. run the verification (agent 2) first;
2. take location and size from `alert.details["candidates"]`, the valve plan from `service.isolate(node)`;
3. draft the work order text (reuse the text built in `service.create_work_order`) and the team SMS (`notify.format_alert`);
4. publish an "incident card" event (`events.publish("incident", ...)`) that the dashboard shows with
   **Approuver / Modifier / Rejeter**. Nothing is sent and no work order is created before approval.
5. Approve -> create the work order + send the SMS + log it. Edit -> same with the operator's text. Reject -> record why
   (and `feedback(..., "false_alarm")` if the operator says so).

### 2. Verification before escalating
Cross-check, write each check with its result, then decide **raise / hold / lower** and write why:
- station health of the sensors involved: `service.station_status()` (stale, low battery, sensor_fault), and
  `alert.details["faulty_sensor"]`;
- recent operations: pump flow and tank level of the last hours are in `Reading.aux` (`pump_m3h`, `tank_m`);
  a recent `operational_change` alert in the same district also counts. There is no valve-operation log: do not invent one;
- nearby sensors agree: the 33 stations sorted by distance with their pressure change are in `service.alert_context(id)`;
- similar past alerts: earlier alerts whose first candidate is within ~300 m (graph: `service._graph()`), with their
  final status (`false_alarm`, `resolved`).
The decision is deterministic code (testable, works offline). The LLM, when configured, only writes the explanation
sentence; offline, a French template does it.

### 3. Follow-up until the leak is closed
A small loop (one background thread or asyncio task started with the app, every 60 s; interval and thresholds as
module constants, short values in tests):
- work order `assigned` too long -> reminder to the team; still not accepted after a second delay -> escalate to the
  supervisor (same SMN topic, subject prefixed "ESCALADE");
- `on_site` too long -> reminder;
- after `done`: compare the pressure at the leak's nearest stations with the level before the leak
  (frames from `Reading`); not recovered after N frames -> reopen the alert and publish an incident event.
`WorkOrder` has no status timestamps. Do not migrate the schema for this: keep the timeline
(`assigned_at`, `on_site_at`, `done_at`, reminders sent) in `alert.details["incident"]`.

## Suggested shape (minimum)
- `agents/incident.py`: `verify(alert_id)`, `respond(alert_id)`, `approve/edit/reject(alert_id, ...)`, `follow_up_tick(now)`.
  State lives in `alert.details["incident"]` = {status: proposed|approved|rejected, checks: [...], decision, why,
  plan: {node, close_pipes, work_order_text, sms}, timeline: [...]}.
- `middleware/service.py`: call `incident.respond` after a new leak alert. Run it in a thread so ingestion stays fast.
- `middleware/app.py`: `POST /api/alerts/{id}/incident` with `{"action": "approve"|"edit"|"reject", "text"?, "reason"?}`;
  start the follow-up loop on startup.
- `frontend/app.js` + `index.html`: the incident card (checks with icons, decision and why, plan, 3 buttons), opened from
  the `incident` live event, in French. Reuse the existing alert pop-up and SSE code.
- `agents/tools.py`: add `get_incident(alert_id)` so the chat can explain what the agent did.
- Tests in one new file `tests/test_incident_agent.py`: burst -> card proposed with checks and plan, nothing sent before
  approval; approve -> work order + SMS; a broken sensor -> lowered/held with the reason; follow-up reminder, escalation,
  and reopen when pressure does not recover (call `follow_up_tick` with a fake clock; no sleeps).
- Update `README.md` (one line in "What it does") and `docs/architecture.md` (one short section). No new doc files.

## Done when
- `python -m pytest -q` is green and the new test file covers the three agents.
- Live demo works: `replay --cls burst` -> siren -> incident card within seconds -> Approuver -> work order + SMS in
  "Interventions" -> mark done -> the follow-up confirms recovery (or reopens).
- No unused code or files left behind; this file deleted.
