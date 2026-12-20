PY ?= python

setup:            ## install Python dependencies
	$(PY) -m pip install -r requirements.txt

data:             ## fetch public benchmarks + simulate labelled scenarios
	$(PY) -m dataset.fetch
	$(PY) -m dataset.simulate

train:            ## train models -> ai/artifacts
	$(PY) -m ai.train

eval:             ## independent test on LeakDB + write docs/metrics.md
	$(PY) -m ai.evaluate_leakdb
	$(PY) -m ai.report

run:              ## start API + dashboard on http://localhost:8000
	$(PY) -m uvicorn middleware.app:app --reload --port 8000

replay:           ## play a burst into the running API
	$(PY) -m middleware.replay --cls burst --url http://localhost:8000

test:             ## all checkpoints
	$(PY) -m pytest -q

cp1: ; $(PY) -m pytest -q tests/test_cp1_dataset.py
cp2: ; $(PY) -m pytest -q tests/test_cp2_ai.py
cp3: ; $(PY) -m pytest -q tests/test_cp3_middleware.py
cp4: ; $(PY) -m pytest -q tests/test_cp4_agent.py
cp5: ; $(PY) -m pytest -q tests/test_cp5_system.py

.PHONY: setup data train eval run replay test cp1 cp2 cp3 cp4 cp5
