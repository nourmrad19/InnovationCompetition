# AquaLeak

Detect, classify and locate leaks in drinking-water networks within the hour, with low-cost
stations, an AI pipeline and an operations agent on Huawei Cloud.
*11th Huawei ICT Competition - Innovation track, Topic 1: AI applications powered by Huawei Cloud.*

## Quick start (local, no cloud account needed)

Python 3.12 or newer.

```bash
pip install -r requirements.txt
make run            # API + dashboard on http://localhost:8000
make replay         # in another terminal: play a simulated burst
make replay-scada   # or: play 40 recorded days with two benchmark leaks
```
The trained models are in the repository, so this works right after `pip install`. To rebuild them:

```bash
make data      # BattLeDIM download + 1,284 simulated scenarios (about 15 min)
make train     # detector, classifier, signatures -> ai/artifacts/ltown (about 5 min)
make eval      # replay the 2018 and 2019 SCADA data -> docs/metrics-ltown.md
make test      # all tests (about 6 min)
```
On Windows without `make`, run the commands inside the Makefile directly (e.g. `python -m ai.train_ltown`).

## Network

L-Town from the BattLeDIM 2020 competition: 782 nodes, 905 pipes, 3 pressure valves, a pump and a tank, watched by
33 pressure sensors, 2 inlet flow meters, a pump flow meter and a tank level. Two years of recorded data (2018-2019)
contain 33 real benchmark leaks of 5 to 35 m3/h.

## What it does

| Stage | How |
|---|---|
| Reference | Expected pressure at each sensor from inflow, pump and tank level (regression, stabilised by the hydraulic model) |
| Detect | Residuals matched with the simulated signature of a leak at each of the 782 nodes, over 2 h, 24 h and several weeks; autoencoder for other patterns |
| Classify | XGBoost, 6 classes: burst, growing leak, background leak, unusual consumption, operational change, sensor fault; physically impossible classes are excluded |
| Locate | Best-matching signatures: top 3 nodes + leak size |
| Follow | A known leak that grows updates the same alert; a repair closes it; the next leak is still seen |
| Act | Alerts with siren, SMN SMS, work orders with valve plan, operator feedback |
| Respond | Incident agent: on a new leak it checks stations, recent operations, nearby sensors and past alerts, decides raise / hold / lower with the reason, proposes the work order and SMS (sent only after the operator approves), then follows the work order until the pressure recovers or reopens the alert |
| Explain | Ops agent (ModelArts Studio MaaS or Groq open-source LLM + tools, offline fallback) answers in French, Arabic or English |

**Measured results** ([docs/metrics-ltown.md](docs/metrics-ltown.md)): in the blind 2019 test, 9 of 19 new leaks found with no false alarm,
best candidate 26 m from the leak (median). The current version, improved after that test, finds 11 of 19 with one false alarm.
Leaks below about 8 m3/h and leaks that grow over months are the weak point.

## Repository

```
dataset/     BattLeDIM download and loading, EPANET scenario simulator
ai/          monitor (ltown.py), training, evaluation, report, sensor placement, artifacts/ltown/
agents/      ops agent + skills/ (CodeArts Agent / Huawei Cloud Skills format)
middleware/  FastAPI API, storage, cache, notifications, IoTDA adapter, replay
frontend/    dashboard (no build step)
firmware/    ESP32 station
infra/       Docker, Terraform (Huawei Cloud), IoTDA product model
docs/        architecture, Huawei migration, checkpoints, metrics, dev log
tests/       API, agent, system and AI tests
```

- Architecture: [docs/architecture.md](docs/architecture.md)
- Moving to Huawei Cloud (free tier first): [docs/huawei-migration.md](docs/huawei-migration.md)
- Checkpoints and next steps: [docs/checkpoints.md](docs/checkpoints.md)

## Data sources

- BattLeDIM 2020 (KIOS Research, CC BY 4.0, doi 10.5281/zenodo.4017659) - L-Town network, SCADA data 2018-2019 and leak list.
- Simulations: WNTR / EPANET (US EPA / Sandia).
