---
name: aqualeak-retrain
description: Retrain and re-evaluate the AquaLeak detection, classification and localisation models (locally or as a ModelArts training job), using new simulations and operator feedback, then publish the new artifacts. Use for "retrain the model", "add the confirmed leaks to training", "evaluate on LeakDB".
---

# Retrain AquaLeak models

1. **Data.** `python -m dataset.fetch` (public benchmarks) and `python -m dataset.simulate`
   (labelled scenarios). Export confirmed/false-alarm verdicts from RDS:
   `SELECT id, cls, status, details, opened_at FROM alerts WHERE status IN ('confirmed','false_alarm','resolved')`.
2. **Train.** `python -m ai.train` locally, or on Huawei Cloud as a ModelArts training job:
   upload `dataset/data/` to `obs://<bucket>/aqualeak/data/`, boot file `ai/train.py`,
   free CPU flavor, output to `obs://<bucket>/aqualeak/artifacts/`.
3. **Gate.** Run `pytest tests/test_cp2_ai.py` (regression guard) and `python -m ai.evaluate_leakdb`.
   Do **not** publish if false alarms/day rise above 0.1 or burst detection drops below 0.6.
4. **Compare** `ai/artifacts/metrics.json` with the previous version and summarise the change
   in `docs/metrics.md` (`python -m ai.report`).
5. **Publish.** Commit the artifacts on a branch and open a PR; the API loads them at start-up.
