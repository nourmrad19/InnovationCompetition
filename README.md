# AquaLeak

Detect, classify and locate leaks in drinking-water networks within the hour, with low-cost
stations, an AI pipeline and an operations agent on Huawei Cloud.
*11th Huawei ICT Competition - Innovation track, Topic 1: AI applications powered by Huawei Cloud.*

## Quick start (local, no cloud account needed)

```bash
pip install -r requirements.txt
make data      # fetch LeakDB/BattLeDIM + simulate 1,900 labelled scenarios (~1 min)
make train     # train detector, classifier, localiser -> ai/artifacts (~1 min)
make eval      # independent test on real LeakDB scenarios + docs/metrics.md
make test      # checkpoints CP1-CP5
make run       # API + dashboard on http://localhost:8000
make replay    # in another terminal: play a pipe burst into the system
```
On Windows without `make`, run the commands inside the Makefile directly (e.g. `python -m ai.train`).
Trained artifacts are committed, so `make run` works right after `pip install`.

## What it does

| Stage | How |
|---|---|
| Place stations | Greedy max-coverage on an EPANET sensitivity matrix (`ai/placement.py`) |
| Detect | Autoencoder + step rules on residuals vs a time-of-day reference; false-alarm budget |
| Classify | XGBoost, 6 classes: burst, growing leak, background leak, unusual consumption, operational change, sensor fault |
| Locate | Pressure-change signature matched against simulated leaks at every node; top 3 + leak size |
| Act | Alerts with priority, SMN SMS, work orders with valve-isolation plan, operator feedback for retraining |
| Explain | Ops agent (ModelArts Studio MaaS LLM + tools) answers in French, Arabic or English |

Measured results: see [docs/metrics.md](docs/metrics.md). Highlights on the held-out test set:
**bursts > 300 m3/h detected 86 % within 30 min, ~1 false alarm per 17 days per district,
event class correct 83 % after 4 h, true leak node in the top 3 in 83 % of located leaks.**
On the real LeakDB benchmark: 1 false alarm in 3,370 monitored days.

## Repository

```
dataset/     data fetch, WNTR simulator, measurement model
ai/          placement, features, pipeline, training, evaluation, artifacts/
agents/      ops agent + skills/ (CodeArts Agent / Huawei Cloud Skills format)
middleware/  FastAPI API, storage, cache, notifications, IoTDA adapter, replay
frontend/    dashboard (no build step)
firmware/    ESP32 station
infra/       Docker, Terraform (Huawei Cloud), IoTDA product model
docs/        architecture, Huawei migration, checkpoints, metrics, dev log
tests/       one file per checkpoint
```

- Architecture: [docs/architecture.md](docs/architecture.md)
- Moving to Huawei Cloud (free tier first): [docs/huawei-migration.md](docs/huawei-migration.md)
- Checkpoints and next steps: [docs/checkpoints.md](docs/checkpoints.md)

## Data sources

- LeakDB (KIOS Research, University of Cyprus) - Hanoi benchmark scenarios, used for the network and as an independent test set.
- BattLeDIM 2020 (KIOS Research) - L-Town network and leak list, fetched for future work at city scale.
- Simulations: WNTR / EPANET (US EPA / Sandia).
