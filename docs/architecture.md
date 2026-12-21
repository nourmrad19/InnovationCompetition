# Architecture

```mermaid
flowchart LR
  subgraph Field
    S1[Station ESP32<br/>pressure · vibration] -->|MQTT / LoRaWAN| GW((Gateway))
    M[Inlet flow meter] --> GW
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
| `dataset/` | Fetch public benchmarks (LeakDB, BattLeDIM), WNTR/EPANET scenario simulator, sensor measurement model |
| `ai/` | Sensor placement, features, 3-stage pipeline, training, LeakDB evaluation, trained artifacts |
| `agents/` | Ops agent (LLM + tools, offline fallback) and `skills/` for CodeArts Agent |
| `middleware/` | FastAPI API, storage (SQLite/RDS), cache (memory/Redis), notifications (console/SMN), IoTDA adapter, replay tool |
| `frontend/` | SABIL dashboard in French (plain HTML/JS, Leaflet, ECharts, logo colours) - no build step. Pages: Supervision (KPIs incl. water lost/saved, map with drop-shaped stations, leak zone and valves to close, alerts, charts), Vannes & isolement (valve plan per alert, valves ticked as closed, work order from the plan), Stations (cards + station page with normal band), Interventions (assigned / on site / done board, SMN notifications), Huawei Cloud (which services are live). Sidebar drop gauge = network health (`/api/health/network`). Floating assistant (MaaS or offline). |
| `firmware/` | ESP32 station sketch (Wi-Fi + MQTT to IoTDA) |
| `infra/` | Dockerfile, compose, Terraform for Huawei Cloud, IoTDA product model and setup |
| `docs/` | This file, migration guide, checkpoints, measured metrics, development log |
| `tests/` | One test file per checkpoint (CP1-CP5) |

## The AI pipeline (`ai/pipeline.py`)

Every 30 minutes a district sends one *frame*: pressure at each station + inlet flow.

1. **Reference profile.** For each station, the median value at the same time of day over the
   last 3 normal days. It is never updated while an alarm is open, so a leak cannot become "normal".
2. **Detect.** Residuals (reading minus reference) and their step changes, scaled by normal
   variability, feed two detectors whose scores are calibrated on normal data:
   - an **autoencoder** (MLP 32-8-32) on the last 2 hours of all channels: it learns how stations
     normally move together, so any unusual pattern gives a high reconstruction error;
   - **step rules** on inlet flow and mean pressure: a burst is a sudden jump; the rules catch
     it even when the autoencoder dilutes one strong channel.
   An alarm opens when the score stays above the threshold for 2 steps (1 hour). The threshold is
   set from a false-alarm budget (about 1 per month per district).
3. **Classify.** 19 features of the event window (size and speed of the jump, flow/pressure ratio,
   uniformity across stations, slope, recovery, flat/zero/spiky sensor signs) go into an
   **XGBoost** classifier with 6 classes: burst, growing leak, background leak, unusual consumption,
   operational change, sensor fault. It is re-run every step while the alarm is open, so confidence
   grows with evidence.
4. **Locate.** For leak classes, the observed pressure-change pattern is compared (cosine
   similarity) with the pattern EPANET predicts for a leak at each node (sensitivity matrix),
   after removing the "whole town uses more water" direction. Output: top 3 nodes with probability
   and an estimated leak size.

Station placement (`ai/placement.py`) uses the same sensitivity matrix: greedy maximum coverage,
then a second station on leaks seen by only one, since two are needed to locate.

## Design rules we follow

- One code path: training, evaluation, API and replay all use `DistrictMonitor`.
- 12-factor config: all cloud endpoints and secrets come from environment variables.
- Local first: the whole system runs and is tested without any account or network.
- Each checkpoint has its own tests; `pytest` must pass before merging.
