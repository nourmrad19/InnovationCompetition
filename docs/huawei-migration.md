# Moving AquaLeak to Huawei Cloud

Everything runs locally with zero cloud accounts. Each local piece has a Huawei Cloud
twin, and switching is **configuration, not code**: fill `.env` and redeploy.

| Layer | Local (default) | Huawei Cloud | How to switch |
|---|---|---|---|
| Station data in | `POST /api/readings`, `middleware.replay` | **IoTDA** (MQTT devices + HTTP-push data forwarding to `/iot/iotda`) | `infra/huawei/iotda_setup.py --apply` |
| History, alerts, work orders | SQLite file | **RDS for PostgreSQL** | `DATABASE_URL=postgresql+psycopg2://...` |
| Live values, frame assembly | in-memory dict | **DCS for Redis** | `REDIS_URL=redis://:pwd@host:6379/0` |
| Alerts to people | console log | **SMN** (SMS + e-mail topic) | `NOTIFY_MODE=smn`, `SMN_*` |
| Ops agent brain | offline rule router | **ModelArts Studio (MaaS)**, OpenAI-compatible API | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` |
| Model training | `python -m ai.train_ltown` | **ModelArts** notebook or training job | same script, data on OBS |
| Datasets, raw data, artifacts | `dataset/raw`, `dataset/data` | **OBS** bucket | `obsutil cp -r` |
| API + dashboard | `uvicorn` | **ECS** (Docker) or **CCE** | `infra/docker-compose.yml` |
| Infrastructure | - | VPC, RDS, DCS, SMN, ECS, EIP | `infra/huawei/terraform` |
| Coding / deploy assistant | - | **CodeArts Agent** + Huawei Cloud Skills | `agents/skills/*` |

## Free tier first

- Huawei Cloud gives each new account free trial packages (ECS, RDS, and others). Each product's
  trial can be used **once**. When a trial ends or its quota runs out, normal pay-per-use prices apply.
  Check what your account has under *Billing Center > Free Packages* before creating anything.
  Free packages are offered only in some regions (for example CN-Hong Kong, AP-Bangkok,
  AP-Singapore, AF-Johannesburg). This repo defaults to `ap-southeast-1`; change it if your free package is elsewhere.
- For the competition demo, keep the smallest sizes: 1 small ECS, the smallest RDS PostgreSQL
  flavor offered as a trial, DCS Redis 128 MB single node, a few IoTDA devices. L-Town has 37 devices (33 stations, 2 inlet meters, pump, tank).
- ModelArts: train on the free CPU notebook flavor (L-Town was trained in 4-5 min with 14 processes; expect much longer on 2 CPUs).
- **Delete everything after the demo**: `terraform destroy`.

## Step by step

1. **Account + keys.** Create an IAM user for the team and an access key (AK/SK).
   Install KooCLI (`hcloud`) and run `hcloud configure init`. Never commit keys; use `.env`.
2. **Dataset on OBS.** Create a bucket `aqualeak-<team>`, then
   `python -m dataset.fetch && python -m dataset.simulate_ltown` and
   `obsutil cp -r dataset/ obs://aqualeak-<team>/dataset/`.
3. **Train on ModelArts.** Open a CPU notebook, clone the repo, `pip install -r requirements.txt`,
   run `export AQUALEAK_TRAINED_ON=modelarts && python -m ai.train_ltown && python -m ai.evaluate_battledim && python -m ai.report_ltown`.
   Copy `ai/artifacts/` back to the repo (or to OBS). Take screenshots for the form (Question 2).
4. **Infrastructure.** `cd infra/huawei/terraform`, set `db_password` / `redis_password`
   (`terraform.tfvars`, git-ignored), pick trial flavors, then `terraform plan` -> review -> `terraform apply`.
   Or ask CodeArts Agent: *"Onboard district sousse-d1"* - the `aqualeak-deploy` skill runs the same steps
   and checks RDS/DCS with the official `huawei-cloud-rds-*` / DCS skills.
5. **`.env` on the ECS.** Copy `.env.example`, fill `DATABASE_URL`, `REDIS_URL`, `SMN_TOPIC_URN` from
   `terraform output`, and the MaaS key.
6. **Run the API.** On the ECS: `git clone ... && docker compose -f infra/docker-compose.yml up -d --build api`.
   Check `http://<eip>:8000/api/health`.
7. **IoTDA.** `python infra/huawei/iotda_setup.py --api-url http://<eip>:8000 --apply`, then activate the
   data-forwarding rule in the console. Flash the ESP32s with `firmware/` (fill `secrets.h`).
8. **SMN.** In the SMN console, add subscriptions to the topic (on-call phone via SMS, team e-mail) and confirm them.
9. **MaaS.** In ModelArts Studio, enable a chat model and create an API key; set `LLM_*` in `.env`;
   restart the API. Ask the dashboard assistant *"why was the last alert raised?"*: the reply now
   says `mode: llm`, and the tools it called are listed under it.
10. **Smoke test from your laptop:** `python -m middleware.replay --cls burst --url http://<eip>:8000 --iotda`
    -> a leak alert on the dashboard and an SMS.

## Live alerts and siren

New leak or burst alerts are pushed to every open dashboard through Server-Sent Events (`GET /api/stream`,
polling fallback `GET /api/events`). Events live in the shared cache, so with **DCS for Redis** every API instance
(several ECS or CCE pods behind ELB) sends the same events. Behind ELB or Nginx keep the idle timeout above 30 s
and disable response buffering for `/api/stream` (the API already sends `X-Accel-Buffering: no` and a keep-alive
every 15 s). The siren itself is generated in the browser: click "Sirène coupée" once to switch it on.
SMN still sends the SMS / e-mail to the on-call technician at the same moment.

Clicking the leak zone (or "Détails" on an alert) calls `GET /api/alerts/{id}/context`: sensor values from IoTDA
(pressure min/max/sd, fastest drop, vibration, battery, signal, temperature), flow vs normal, model outputs,
isolation plan, notifications, and the Huawei Cloud chain of that alert.

## Field teams, Google Maps follow-up and SMS to residents

- **Teams** come from `data/teams.csv` (copied into RDS, `teams` table; see `data/README.md`). The team leader's phone
  receives the mission link and the Google Maps route by SMS as soon as the team is chosen.
- **Send a team** from an alert ("Envoyer une équipe"): the dashboard shows the free teams sorted by distance, creates
  the work order and opens the mission window with the Google Maps route (team -> leak).
- **Technician phone**: the mission window gives a link `/tech/<id>?t=<token>`. On the phone it sends the GPS
  position every 5 s, opens Google Maps navigation, and has "Je suis sur place" / "Mission terminée". The browser only
  gives the GPS on **HTTPS**: put the ECS behind ELB with a certificate (or any HTTPS reverse proxy). Positions are kept
  in DCS for Redis, the timeline in RDS (`mission_events`). The team is set "on site" automatically within 60 m.
- **SMS to residents**: the utility's subscribers are in `data/residents.csv` (`node,phone,lang,name`, lang = ar / en /
  both, node `*` = every zone), copied into RDS. Both files hold phone numbers: they are not committed to git. "Prévenir les habitants" finds the nodes that lose water during the
  isolation, drafts the Arabic and English message (cut time, duration, danger) and sends it through **Huawei Cloud
  Message & SMS** when `RESIDENT_SMS_MODE=msgsms` (needs an approved signature and a template with one variable that
  holds the whole text; fill `MSGSMS_*` in `.env`). Otherwise the messages are only written to the server log.
- **Demo without a phone**: `python -m middleware.drive <work order id>` drives the team to the leak.

## Proof on the dashboard

The **Huawei Cloud** tab of the dashboard (`GET /api/system`) shows, for each service, whether the running
API really uses it: RDS (`DATABASE_URL` is PostgreSQL), DCS (`REDIS_URL` set), SMN (`NOTIFY_MODE=smn`),
MaaS (`LLM_*` set), IoTDA (`IOTDA_ENDPOINT` set, plus the time of the last forwarded message) and ModelArts
(models trained with `AQUALEAK_TRAINED_ON=modelarts`). The chips in the header turn red when a service is live.
Take a screenshot of this tab after step 10 for the entry form.

## Things to check yourself (they change often)

- Exact flavor names and trial availability per region (`hcloud RDS ListFlavors`, console).
- Which MaaS models support tool calling in your region (the agent falls back to offline mode if not).
- IoTDA endpoint hostnames: console > IoTDA > Overview > Access Details.
- The Terraform provider version: the attribute names here follow `huaweicloud/huaweicloud` >= 1.60.
  Run `terraform validate` and `terraform plan` before any `apply`.
