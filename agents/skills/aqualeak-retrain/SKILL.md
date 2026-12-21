---
name: aqualeak-retrain
description: Retrain and re-evaluate the AquaLeak detection, classification and localisation models (locally or as a ModelArts training job), using new simulations and operator feedback, then publish the new artifacts. Use for "retrain the model", "add the confirmed leaks to training", "evaluate on BattLeDIM".
---

# Retrain AquaLeak models

1. **Data.** `python -m dataset.fetch` (BattLeDIM benchmark) and `python -m dataset.simulate_ltown`
   (labelled scenarios). Export confirmed/false-alarm verdicts from RDS:
   `SELECT id, cls, status, details, opened_at FROM alerts WHERE status IN ('confirmed','false_alarm','resolved')`.
2. **Train.** `python -m ai.train_ltown` locally, or on Huawei Cloud as a ModelArts training job:
   upload `dataset/data/` to `obs://<bucket>/aqualeak/data/`, boot file `ai/train_ltown.py`,
   free CPU flavor, output to `obs://<bucket>/aqualeak/artifacts/`.
3. **Gate.** Run `python -m ai.evaluate_battledim`, then `pytest tests/test_ltown_ai.py` (regression guard).
   Do **not** publish if it fails. Tune on 2018 or on simulations only, never on 2019: it is the test year.
4. **Compare** `ai/artifacts/ltown/metrics.json` and `battledim_metrics.json` with the previous version and summarise the change
   in `docs/metrics-ltown.md` (`python -m ai.report_ltown`).
5. **Publish.** Commit the artifacts on a branch and open a PR; the API loads them at start-up.
