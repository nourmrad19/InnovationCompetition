# Architecture

```mermaid
flowchart LR
  subgraph Field
    S1[Station ESP32<br/>pressure · vibration] -->|MQTT / LoRaWAN| GW((Gateway))
    M[Inlet, pump and tank meters] --> GW
  end
  GW --> IOT[IoTDA<br/>devices · data forwarding]
  IOT -->|HTTP push| API
  subgraph Huawei Cloud
    API[AquaLeak API<br/>FastAPI on ECS] --> AI[AI pipeline<br/>detect · classify · locate]
    API <--> REDIS[(DCS Redis<br/>live values)]
    API <--> RDS[(RDS PostgreSQL<br/>alerts · work orders · history)]
    API --> SMN[SMN<br/>SMS · e-mail]
    AGENT[Ops agent] -->|tools| API
    AGENT <-->|OpenAI-compatible| MAAS[ModelArts Studio MaaS<br/>LLM]
    TRAIN[ModelArts training] -->|artifacts| AI
    OBS[(OBS<br/>datasets)] --> TRAIN
  end
  API --> UI[Dashboard + technician view]
  UI <--> AGENT
```

## Repository map

| Folder | What lives there |
|---|---|
| `dataset/` | BattLeDIM download (checksums) and loading, L-Town network file, EPANET scenario simulator with sensor noise and faults |
| `ai/` | Monitor (`ltown.py`), training, BattLeDIM evaluation and report, sensor placement, trained artifacts in `artifacts/ltown/` |
| `agents/` | Ops agent (LLM + tools, offline fallback), incident agent (`incident.py`) and `skills/` for CodeArts Agent |
| `middleware/` | FastAPI API, storage (SQLite/RDS), cache (memory/Redis), notifications (console/SMN), IoTDA adapter, replay tool |
| `frontend/` | SABIL dashboard in English (plain HTML/JS, Leaflet, ECharts, logo colours) - no build step. Pages: Supervision (KPIs incl. water lost/saved, map with drop-shaped stations, leak zone and valves to close, alerts, charts), Valves & isolation (valve plan per alert, valves ticked as closed, work order from the plan), Stations (cards + station page with normal band), Interventions (assigned / on site / done board, SMN notifications), Huawei Cloud (which services are live). Sidebar drop gauge = network health (`/api/health/network`). Floating assistant (MaaS or offline). |
| `firmware/` | ESP32 station sketch (Wi-Fi + MQTT to IoTDA) |
| `infra/` | Dockerfile, compose, Terraform for Huawei Cloud, IoTDA product model and setup |
| `docs/` | This file, migration guide, checkpoints, measured metrics, development log |
| `tests/` | AI (`test_ltown_ai.py`), service (`test_ltown_service.py`), API, agent and system checkpoints (CP3-CP5), incident agent (`test_incident_agent.py`) |

## The pipeline (`ai/ltown.py`)

Every 30 minutes the district sends one *frame*: 33 pressures, inlet flow, pump flow, tank level. Missing values are allowed.

1. **Reference.** L-Town leaks (5-35 m3/h) are smaller than the daily change of demand, so "the usual value at this hour" is not
   precise enough. The expected pressure is computed from inflow, pump flow and tank level: a regression on the last 14 stable days,
   pulled towards the coefficients of the hydraulic model where the data cannot decide (for example when the pump never stops).
2. **Detect.** The residuals of the 33 sensors are compared with the simulated signature of a leak at each of the 782 nodes
   (matched filter), over 2 h for bursts and 24 h for smaller leaks. An autoencoder covers patterns that are not leaks.
   Once a day a **slow-drift check** compares the last 3 days with 4 weeks that ended 6 weeks ago; it finds leaks that grow over
   months and hide in any recent reference.
3. **Classify.** 19 features -> XGBoost, 6 classes. Impossible classes are excluded: rising pressure is not a leak, a change of many sensors is not
   one broken sensor, higher consumption that lasts more than 12 h is not temporary.
4. **Locate.** The three nodes whose signature fits best, with the estimated leak size (calibrated on 2018).
5. **Follow.** After 24 h the effect becomes part of the reference, so the next leak stays visible. Known leaks are remembered: more of the same
   signature = growth (same alert), the mirrored signature = repair (alert closed), a broken sensor is ignored until an operator closes its alert.

The state of the monitor is saved in the database after each frame, so an API restart loses nothing.

**From messages to frames** (`middleware/iot.py`): reports of a half-hour are averaged into one frame, closed by the first report of the next half-hour.
A silent station is listed as missing and does not stop the others.

**Data used:** simulation for signatures, autoencoder and classifier; 2018 SCADA for alarm levels and leak size; 2019 SCADA only for the test.

Station placement (`ai/placement.py`) uses the leak signatures: greedy maximum coverage,
then a second station on leaks seen by only one, since two are needed to locate. Training uses it to rank
the 33 installed BattLeDIM sensors by how many leak positions they see.

## Incident agent (`agents/incident.py`)

Sense -> decide -> act with approval -> check the result. A new leak alert starts it in a thread (ingestion stays fast).
1. **Verify.** Four deterministic checks, each written with its result: health of the 3 nearest stations (sensor fault,
   stale, low battery), recent operations (pump flow and tank level vs the day before, a recent `operational_change`
   alert), the nearest stations agree (mean pressure change), past alerts within 300 m and how they ended.
   Decision: any doubt on the sensors -> **lower**, an unexplained point -> **hold**, else **raise**. The MaaS LLM, when
   configured, only words the explanation; offline an English template does it.
2. **Propose.** Location, size, valve plan, work order text and team SMS go to the dashboard as an incident card
   (live event `incident`): Approuver / Modifier / Rejeter. Nothing is sent before approval
   (`POST /api/alerts/{id}/incident`). A rejection can be recorded as a false alarm.
3. **Follow up.** A loop started with the API (every 60 s) reminds the team when the work order waits, escalates to the
   supervisor (SMN, subject "ESCALADE"), and after "done" compares the pressure at the nearest stations with the level
   before the leak: recovered -> incident closed, not recovered after 4 frames -> alert reopened.

The state and timeline live in `alert.details["incident"]` (no schema change). The chat reads it with `get_incident`.

## Design rules we follow

- One code path: training, evaluation, API and replay all use the same monitor (`LTownMonitor`).
- 12-factor config: all cloud endpoints and secrets come from environment variables.
- Local first: the whole system runs and is tested without any account or network.
- Each checkpoint has its own tests; `pytest` must pass before merging.
