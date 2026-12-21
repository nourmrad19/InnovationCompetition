# Development log - evidence for the entry form

The form's Question 2 (up to 1,000 words) asks how Huawei Cloud was used at each stage:
requirement analysis, code generation, project building, troubleshooting, deployment.
Fill one row each time you use a Huawei tool. Keep the screenshot in `docs/img/`.

| Date | Stage | Huawei tool | What we asked / did | Result | Time saved (est.) | Screenshot |
|---|---|---|---|---|---|---|
| 2026-12-20 | Project building | (local) | Built skeleton, dataset, AI pipeline, API, agent, dashboard on branch `amir` | CP1-CP5 tests pass | - | - |
| 2026-12-21 | Project building | (local) | Ported data, models, service, dashboard and tests from Hanoi to L-Town (BattLeDIM) | Blind 2019 test: 9 of 19 leaks, 0 false alarms | - | - |
| | Requirement analysis | CodeArts Agent | "Turn docs/AquaLeak report into user stories and acceptance tests" | | | |
| | Code generation | CodeArts Agent | e.g. "add a night-flow trend detector to ai/ltown.py with tests" | | | |
| | Project building | CodeArts Agent + `aqualeak-deploy` skill + Huawei RDS/DCS skills | "Onboard district sousse-d1" | | | |
| | Troubleshooting | CodeArts Agent + `huawei-cloud-rds-*` skill | e.g. RDS connection refused from ECS | | | |
| | Deployment | ECS + Docker, IoTDA, SMN, MaaS | smoke test with `middleware.replay --iotda` | | | |
| | AI training | ModelArts notebook | `python -m ai.train_ltown` on OBS data | | | |

## Timings to measure (they become numbers in the form)

- Time to provision RDS + Redis + SMN + ECS with the agent vs. by hand in the console.
- Time from `git push` to the new version running on the ECS.
- Time from valve opening on the test rig to the SMS on the phone.
