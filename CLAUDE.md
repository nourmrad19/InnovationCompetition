# AquaLeak (SABIL) - rules for every session

## How we work (always)
- Act as a lazy senior team lead: perfect result, minimum code. Reuse what exists before writing anything new.
- Keep the repo simple and clean. A file, function, setting or doc that nothing uses or that does not help: delete it.
  Dead code, old experiments, duplicate docs, copies of patches: delete. Git history keeps them.
- No new abstraction, config option, dependency or file unless the task cannot be done without it.
- Change the fewest files. Match the existing style. No comments that repeat the code.
- Every change keeps `python -m pytest -q` green. Add a test only for new behaviour, in an existing test file when it fits.
- Never tune anything on the 2019 BattLeDIM data: it is the test year (2018 and simulation only).
- Do not commit or push unless the user asks. When the user asks for commands, give commands; do not run them.
- User-facing dashboard text is in French; code, comments and docs in English.

## Project in one paragraph
Leak detection for a drinking-water network (L-Town, BattLeDIM benchmark: 782 nodes, 33 pressure sensors, 2 inlet
meters, pump, tank). Stations report through Huawei IoTDA; the API averages reports into one frame per half-hour;
`ai/ltown.py` (`LTownMonitor`) detects, classifies (6 classes), locates and follows leaks; alerts go to the SABIL
dashboard (siren), SMN SMS and work orders; an ops agent (OpenAI-compatible LLM: ModelArts Studio MaaS or Groq open-source models, + tools, offline fallback) answers
operators in French, Arabic or English. Results: blind 2019 test 9/19 leaks, 0 false alarms (docs/metrics-ltown.md).

## Map
| Path | What |
|---|---|
| `dataset/` | BattLeDIM download (`fetch.py`), loading (`battledim.py`), simulator (`simulate_ltown.py`), settings (`config.py`) |
| `ai/` | Monitor `ltown.py`, `train_ltown.py`, `evaluate_battledim.py`, `report_ltown.py`, `placement.py`, `artifacts/ltown/` |
| `middleware/` | FastAPI `app.py`, business logic `service.py`, IoTDA frames `iot.py`, SSE `events.py`, SMS `notify.py`, DB `db.py`, `replay.py` |
| `agents/` | Ops agent `agent.py` (LLM loop + offline router), `tools.py`, incident agent `incident.py` (verify, propose, follow up), `skills/` (CodeArts Agent) |
| `frontend/` | Dashboard, plain HTML/JS, no build |
| `tests/` | `test_ltown_ai.py`, `test_ltown_service.py`, `test_cp3_middleware.py`, `test_cp4_agent.py`, `test_cp5_system.py`, `test_incident_agent.py` |

## Commands (Windows, project venv: `.venv\Scripts\python`, Python 3.12)
- Run: `python -m uvicorn middleware.app:app --port 8000 --env-file .env` (`.env`: copy of `.env.example`), then `python -m middleware.replay --cls burst --url http://localhost:8000`
- Real data demo: `python -m middleware.replay --scada 2019-01-05 --days 40 --url http://localhost:8000`
- Tests: about 6 min in one process. To go faster run the 6 test files in parallel, one process each.
- Local DB is `aqualeak.db` (SQLite, git-ignored). Delete it after a schema change.
