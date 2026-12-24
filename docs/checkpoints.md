# Checkpoints

Each checkpoint is a commit on the branch. Everything is tested with `make test` (or `python -m pytest -q`).

| # | What it proves | Command | Status |
|---|---|---|---|
| CP1-2 | Data and AI on L-Town (BattLeDIM): 1,284 labelled scenarios simulated, signatures, detection, classification, location trained; tested on two years of SCADA data and guarded against regressions | `make data && make train && make eval`, `tests/test_ltown_ai.py` | done |
| CP3 | Middleware: readings in (frames and IoTDA messages), alerts, feedback, work orders, KPIs, isolation plan, restarts, repairs | `tests/test_cp3_middleware.py`, `tests/test_ltown_service.py` | done |
| CP4 | Ops agent: tools, LLM tool-calling loop (tested against a fake MaaS endpoint), offline FR/EN/AR mode, skills | `tests/test_cp4_agent.py` | done |
| CP5 | System: RDS schema, Redis cache, IoTDA end-to-end path, dashboard served, docs present | `tests/test_cp5_system.py` | done |
| CP5b | SABIL dashboard (English): stations, station page, valves on map, work-order follow-up, notifications, Huawei services status, live siren | `make run` | done |
| CP6 | Cloud: deployed on Huawei Cloud, smoke test passes on the ECS URL | `docs/huawei-migration.md` steps 1-10 | **to do (team)** |
| CP7 | Hardware: test rig with 2-3 ESP32 stations sending to IoTDA, a real burst detected | `firmware/` | **to do (team)** |

## Next work, in order of value for the jury

1. CP6 on the free tier, with screenshots and timings in `docs/dev-log.md`.
2. Test rig (CP7) and a 2-3 minute demo video: open the valve -> alert + SMS + agent explanation.
3. Leaks below 8 m3/h and slow leaks in their first weeks, the weakest point today (docs/metrics-ltown.md).
4. Fine-tune the classifier with overlapping leaks, repairs and operator feedback from RDS.
5. Pipe risk score (anticipation) as a monthly report from the agent.
