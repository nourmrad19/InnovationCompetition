<p align="center">
  <img src="frontend/img/sabil-logo.png" alt="SABIL" width="220">
</p>

<h3 align="center">Every drop counts: find a water leak in the first hour, not the first week</h3>

<p align="center">
  AI and IoT for drinking-water networks, powered by Huawei Cloud<br>
  <b>Huawei ICT Competition 2026-2027 · Innovation Competition · Northern Africa, Tunisia · Team Zoumourouda</b>
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.12%2B-0B2E59">
  <img alt="Huawei Cloud" src="https://img.shields.io/badge/Huawei%20Cloud-IoTDA%20%C2%B7%20ModelArts%20%C2%B7%20MaaS-C7000B">
  <img alt="Benchmark" src="https://img.shields.io/badge/BattLeDIM%202019-11%2F19%20leaks%20found-1AA3D1">
  <img alt="Tests" src="https://img.shields.io/badge/tests-56-2E8B57">
</p>

<p align="center">
  <img src="docs/img/dashboard.png" alt="SABIL dashboard" width="900">
</p>

---

## Why SABIL

Tunisia has about **380 m³ of renewable water per person and per year**, far under the scarcity line, yet about
**130 million m³** of drinking water are lost every year in ageing pipes and the distribution efficiency of SONEDE is
**76 %** on average (**50-60 %** in the South). A leak loses *flow × time*, and today the time is long: a burst is
often discovered when a resident calls the next morning.

**SABIL** places a few low-cost pressure stations where they see most of the network, detects, classifies and locates
leaks with AI, verifies each alert with an agent, sends the nearest team with a moving map and warns the residents by
SMS in Arabic and English, all on Huawei Cloud.

## Quick start (Windows): double-click `start.bat`

> **FR :** double-cliquez sur `start.bat`. Tout se fait tout seul : environnement Python, installation, serveur,
> tableau de bord dans le navigateur et une fuite de démonstration. Pour arrêter : `stop.bat`.

`start.bat` does everything for you:

1. finds Python 3.12+ (opens the download page if it is missing),
2. creates `.venv` and installs `requirements.txt` (first time only, then skipped),
3. creates `.env` from `.env.example` (local mode, no cloud account needed) and the `data/` example files,
4. starts the server in a window called **SABIL server** (database kept in `%LOCALAPPDATA%\SABIL`, outside OneDrive),
5. opens the dashboard at **http://localhost:8000**,
6. replays a burst in a window called **SABIL demo**: after a few minutes the siren sounds and the alert appears.

| Command | What it does |
|---|---|
| `start.bat` | server + dashboard + burst demo |
| `start.bat scada` | server + dashboard + 40 recorded days of L-Town with two real leaks |
| `start.bat nodemo` | server + dashboard only |
| `stop.bat` | stops the server and the demo |

**Linux / macOS**

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
make run          # API + dashboard on http://localhost:8000
make replay       # in another terminal: play a simulated burst
```

The trained models are in the repository, so the demo works right after installation. To rebuild everything:
`make data` (about 15 min), `make train` (about 5 min), `make eval`, `make test`.

## Screenshots

| Leak-zone pop-up | Incident agent (verify, propose, wait for approval) |
|---|---|
| ![Leak zone](docs/img/leak-zone.png) | ![Incident agent](docs/img/incident-agent.png) |

| Mission followed live | Technician phone (no app, a link in an SMS) |
|---|---|
| ![Mission](docs/img/mission-live.png) | <img src="docs/img/technician-phone.png" alt="Technician" width="380"> |

| Resident SMS, Arabic and English (Huawei Message & SMS) | Valves & isolation plan |
|---|---|
| ![Resident SMS](docs/img/resident-sms.png) | ![Valves](docs/img/valves.png) |

| Stations health | Field teams |
|---|---|
| ![Stations](docs/img/stations.png) | ![Teams](docs/img/teams.png) |

**Huawei Cloud page: from the leak to the SMS, and the four agents of the control room**

![Huawei Cloud agents](docs/img/huawei-cloud-agents.png)
![Huawei Cloud services](docs/img/huawei-cloud-services.png)

*Screenshots taken offline from the L-Town replay, so the map background tiles are not shown.*

## How it works

```mermaid
flowchart LR
  P[Place<br/>sensor & gateway sites] --> S[Sense<br/>pressure · flow · vibration]
  S --> A[Alert<br/>detect · classify · locate]
  A --> C[Coordinate<br/>agent verifies · operator approves]
  C --> R[Respond<br/>team on a moving map · resident SMS]
  R --> N[Anticipate<br/>retrain · risk per pipe]
  N --> P
```

```mermaid
flowchart LR
  subgraph Field
    ST[SABIL stations<br/>ESP32 · pressure · vibration] -->|LoRaWAN| GW((Gateway))
  end
  GW -->|MQTT| IOT[IoTDA<br/>device twins · forwarding rule]
  IOT -->|HTTP push| API
  subgraph Huawei Cloud
    API[SABIL API + AI monitor<br/>FastAPI on ECS] <--> REDIS[(DCS for Redis<br/>live events)]
    API <--> RDS[(RDS for PostgreSQL<br/>alerts · missions · history)]
    API --> INC[Incident agent<br/>verify · propose · follow]
    INC --> SMN[SMN<br/>on-call · escalation]
    INC --> SMS[Message & SMS<br/>team · residents]
    ASSIST[Ops assistant] <--> MAAS[ModelArts Studio MaaS<br/>LLM]
    OBS[(OBS datasets)] --> TRAIN[ModelArts training] -->|models| API
  end
  API --> UI[Dashboard · technician page]
  UI <--> ASSIST
```

| Stage | How |
|---|---|
| Reference | Expected pressure at each sensor from inflow, pump and tank level |
| Detect | Residuals matched with the simulated leak signature of each of the 782 nodes (2 h, 24 h, several weeks) + autoencoder |
| Classify | XGBoost, 6 classes: burst, growing leak, background leak, unusual consumption, operational change, sensor fault |
| Locate | Top-3 nodes and pipes + leak size |
| Verify | **Incident agent**: station health, recent pump/tank operations, nearby stations, past alerts → raise / hold / lower, with the reason |
| Act | Work order, valve plan, team SMS and resident SMS, sent only after the operator approves |
| Follow | Reminder after 15 min, escalation after 45 min, alert closed when pressure recovers (or reopened) |
| Explain | Ops assistant (ModelArts Studio MaaS or Groq open-source LLM + tools, offline fallback), answers in English, French or Arabic |

## Results

Measured on **L-Town / BattLeDIM 2020** (782 nodes, 905 pipes, 33 pressure sensors, real leak schedule) and on
1,284 simulated scenarios. Details: [docs/metrics-ltown.md](docs/metrics-ltown.md).

| BattLeDIM | 2018 (tuning) | 2019 blind | 2019 current |
|---|---|---|---|
| Leaks found | 10 / 14 | 9 / 19 | **11 / 19** |
| False alarms | 0 | 0 | 1 |
| Median distance, best of 3 candidates | 70 m | 26 m | **27 m** |
| Repairs recognised | 10 / 10 | 5 / 7 | 5 / 7 |

| Detection on the simulated test set | BattLeDIM 2019 by leak size |
|---|---|
| ![Detection by class](docs/img/detection-by-class.png) | ![By size](docs/img/battledim-size.png) |

| Sensor placement: 9 stations see 99 % of leak positions | Classification (82 % correct after 12 h) |
|---|---|
| ![Coverage](docs/img/coverage-curve.png) | ![Confusion matrix](docs/img/confusion.png) |

- **0 false alarms** in 2,161 simulated normal days; **94 %** of bursts detected (median 2 h on 30-minute data).
- Location: **94 %** of simulated leaks have a candidate within 300 m.
- Training takes about **4 minutes** on a laptop CPU.
- Weak points: leaks under about 8 m³/h and leaks that grow over months.

## The station

ESP32 + 0-10 bar stainless pressure transmitter (ADS1115 16-bit), flow pulses, ADXL345 vibration, LoRaWAN radio,
5 W solar panel and two 18650 cells in an IP68 box: about **200 USD installed**, about **4 months** of autonomy
without sun. Firmware: [firmware/aqualeak_station](firmware/aqualeak_station).

<p align="center"><img src="docs/img/energy-budget.png" alt="Energy budget" width="620"></p>

## Huawei Cloud services

| Service | Role in SABIL |
|---|---|
| [IoTDA](https://www.huaweicloud.com/intl/en-us/product/iotda.html) | Stations (MQTT/MQTTS, LoRaWAN bridge, NB-IoT), device twins, forwarding rule to the API |
| [ECS](https://www.huaweicloud.com/intl/en-us/product/ecs.html) | SABIL API, AI monitor and LoRaWAN server in Docker |
| [RDS for PostgreSQL](https://www.huaweicloud.com/intl/en-us/product/pg.html) | Alerts, work orders, teams, missions, history |
| [DCS for Redis](https://www.huaweicloud.com/intl/en-us/product/dcs.html) | Latest values and live events shared by all API instances |
| [OBS](https://www.huaweicloud.com/intl/en-us/product/obs.html) | Datasets and trained models |
| [ModelArts](https://support.huaweicloud.com/intl/en-us/productdesc-modelarts/modelarts_01_0063.html) | Training notebooks and jobs |
| [ModelArts Studio (MaaS)](https://support.huaweicloud.com/intl/en-us/usermanual-maas-modelarts/maas-modelarts-0002.html) | LLM of the ops assistant and wording of the agent's explanations |
| [SMN](https://www.huaweicloud.com/intl/en-us/product/smn.html) | On-call alerts, reminders and escalations |
| [Message & SMS](https://support.huaweicloud.com/intl/en-us/api-msgsms/sms_05_0001.html) | Mission SMS to team leaders, resident SMS in Arabic and English |
| [CodeArts Agent](https://www.huaweicloud.com/intl/en-us/product/codearts/ai.html) | AI coding assistant with our skills in [agents/skills](agents/skills) (deploy, explain, retrain) |

Everything runs locally without an account (SQLite, in-memory cache, console SMS, offline agent). To switch a
service to Huawei Cloud, fill its lines in `.env`: see [.env.example](.env.example) and the step-by-step guide
[docs/huawei-migration.md](docs/huawei-migration.md) (Terraform in [infra/huawei](infra/huawei)).

## Business case (pilot district, estimates)

33 stations + 2 gateways: about **10,800 USD (33,300 TND)** to install and **3,600 USD per year** to run.
With losses reduced by 10 %, payback in about **8 months**.

<p align="center"><img src="docs/img/cashflow.png" alt="Cumulative cash flow" width="620"></p>

## Repository

```
start.bat / stop.bat  one-click start and stop on Windows
dataset/     BattLeDIM download and loading, EPANET scenario simulator
ai/          monitor (ltown.py), training, evaluation, sensor placement, trained artifacts
agents/      ops assistant, incident agent (incident.py), skills for CodeArts Agent
middleware/  FastAPI API, storage, cache, notifications, IoTDA adapter, field missions and SMS, replay tool
frontend/    dashboard and technician page (no build step)
firmware/    ESP32 station
infra/       Docker, Terraform (Huawei Cloud), IoTDA product model
data/        teams and residents (examples committed, real files stay local)
docs/        architecture, Huawei migration, checkpoints, metrics, images
tests/       AI, API, agents, system and field tests
```

More: [architecture](docs/architecture.md) · [checkpoints](docs/checkpoints.md) · [field data](data/README.md)

## Data sources

- BattLeDIM 2020 (KIOS Research, CC BY 4.0, [doi 10.5281/zenodo.4017659](https://doi.org/10.5281/zenodo.4017659)): L-Town network, SCADA data 2018-2019 and leak list.
- Simulations: [WNTR](https://github.com/USEPA/WNTR) / EPANET (US EPA / Sandia).
- Tunisian water figures: SONEDE, World Bank and press sources listed in the project report.

## Team

**Team Zoumourouda**, SUP'COM, Tunisia · Huawei ICT Competition 2026-2027, Innovation Competition.
