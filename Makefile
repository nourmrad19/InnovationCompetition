PY ?= python
setup:            ## install Python dependencies
	$(PY) -m pip install -r requirements.txt

# ---- L-Town (BattLeDIM)
data:             ## fetch BattLeDIM + simulate labelled scenarios (about 10 min)
	$(PY) -m dataset.fetch
	$(PY) -m dataset.simulate_ltown

train:            ## train models -> ai/artifacts/ltown
	$(PY) -m ai.train_ltown

eval:             ## test on the 2018 + 2019 SCADA data + write docs/metrics-ltown.md
	$(PY) -m ai.evaluate_battledim
	$(PY) -m ai.report_ltown

run:              ## start API + dashboard on http://localhost:8000
	$(PY) -m uvicorn middleware.app:app --reload --port 8000

replay:           ## play a burst into the running API
	$(PY) -m middleware.replay --cls burst --url http://localhost:8000

replay-scada:     ## play 40 recorded days with two real benchmark leaks
	$(PY) -m middleware.replay --scada 2019-01-05 --days 40 --url http://localhost:8000

test:             ## all tests
	$(PY) -m pytest -q

.PHONY: setup data train eval run replay replay-scada test
