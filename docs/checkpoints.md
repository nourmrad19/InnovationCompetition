# Checkpoints

Each checkpoint is a commit on the branch and has its own tests. Run one with
`make cp1` ... `make cp5`, or everything with `make test`.

| # | What it proves | Command | Status |
|---|---|---|---|
| CP1 | Data: public benchmarks fetched; 1,900 labelled scenarios (normal + 6 event classes) simulated on the LeakDB network | `make data && make cp1` | done |
| CP2 | AI: placement, detection, classification, localisation trained and measured; regression guard on metrics; independent LeakDB test | `make train && make eval && make cp2` | done |
| CP3 | Middleware: readings in (frames and IoTDA messages), alerts, feedback, work orders, KPIs, isolation plan | `make cp3` | done |
| CP4 | Ops agent: tools, LLM tool-calling loop (tested against a fake MaaS endpoint), offline FR/EN/AR mode, skills | `make cp4` | done |
| CP5 | System: RDS schema, Redis cache, IoTDA end-to-end path, dashboard served, docs present | `make cp5` | done |
| CP5b | Dashboard v2: the 6 zones of the report (stations, station page, valves on map, work-order follow-up, notifications, Huawei services status), in French | `make cp3 && make run` | done |
| CP6 | Cloud: deployed on Huawei Cloud, smoke test passes on the ECS URL | `docs/huawei-migration.md` steps 1-10 | **to do (team)** |
| CP7 | Hardware: test rig with 2-3 ESP32 stations sending to IoTDA, a real burst detected | `firmware/` | **to do (team)** |

## Next work, in order of value for the jury

1. CP6 on the free tier, with screenshots and timings in `docs/dev-log.md`.
2. Test rig (CP7) and a 2-3 minute demo video: open the valve -> alert + SMS + agent explanation.
3. Night-flow trend module for slow leaks (growing / background), the weakest class today.
4. Fine-tune the classifier with LeakDB-style leaks and operator feedback from RDS.
5. Pipe risk score (anticipation) as a monthly report from the agent.
