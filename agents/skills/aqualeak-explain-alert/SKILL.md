---
name: aqualeak-explain-alert
description: Explain an AquaLeak alert to an operator or engineer - what the AI detected, why, how confident it is, where to go and which pipes to close. Use for "why was alert N raised", "what is happening in district D1", "pourquoi cette alerte", or when preparing an intervention.
---

# Explain an AquaLeak alert

Data comes from the AquaLeak API (default `http://localhost:8000`, or the ECS URL in `.env`).

1. `GET /api/alerts?status=open` - pick the alert the user means (latest critical if unclear).
2. `GET /api/alerts/{id}` - read `cls`, `priority`, `confidence`, `details.proba`,
   `details.flow_change_pct`, `details.pressure_change_m`, `details.candidates`.
3. If it is a leak class (`burst`, `growing_leak`, `background_leak`) and has candidates:
   `GET /api/isolate/{top candidate node}` for the pipes to close and the customers affected.
4. Optionally `GET /api/series/{district}?last=48` to describe the curve (when the score
   crossed the threshold, how big the flow jump was).

## How to phrase the answer (operator's language, 4-6 lines)
1. What: class + priority + confidence ("Burst, critical, 84 %").
2. Why: the signature in plain words, with the numbers (flow +12 %, pressure -1.8 m within 30 min).
3. Where: top 3 nodes with probability; say it is a *zone*, to be pinpointed on site with acoustic equipment.
4. Action: pipes to close, customers without water, who to send (`POST /api/workorders` only if asked).
5. If confidence < 60 % or the second class is close: say so and recommend confirmation.

L-Town only: `details.ongoing` = the leak still runs, `grown_at` = it grew, `repaired_at` = the repair was seen,
`slow_drift` = found by comparing weeks, so the start date is the detection date and the leak is older.

Never invent values that the API did not return.
