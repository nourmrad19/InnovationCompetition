---
name: aqualeak-deploy
description: Provision and deploy the full AquaLeak stack for a new district or municipality on Huawei Cloud (VPC, RDS for PostgreSQL, DCS for Redis, SMN topic, IoTDA product and devices, ECS running the API). Use when the user says "onboard <city>", "deploy AquaLeak", "create the cloud environment" or "set up RDS/Redis for AquaLeak".
---

# AquaLeak deploy

Goal: one sentence ("Onboard the municipality of Sousse, 6 stations") becomes a running
AquaLeak environment and a filled `.env`, in minutes, with the operator confirming each
paid resource.

## Inputs to collect (ask once, in one message)
- `city` / district id (e.g. `sousse-d1`), region (default `ap-southeast-1`, a free-tier region)
- number of stations (default 6, from `ai/artifacts/pipeline.json`)
- on-call phone number and team e-mail for SMN
- whether to use free-tier sizes (default yes)

## Steps

1. **Check tools.** Run `hcloud version` (KooCLI) and `terraform version`. If KooCLI is not
   configured, run `hcloud configure init` and ask the user for AK/SK; never print them.
2. **Plan with Terraform** (source of truth, repeatable):
   `cd infra/huawei/terraform && terraform init && terraform plan -var="district=<id>" -var="region=<region>" -out=plan.tfplan`
   Show the user the resources and the price notes from `docs/huawei-migration.md`.
   **Ask for confirmation before `apply`.**
3. **Apply:** `terraform apply plan.tfplan`. Then read outputs with `terraform output -json`.
4. **Verify the database and cache with the official Huawei Cloud skills** (install once:
   `npx skills add huaweicloud/huaweicloud-skills --skill huawei-cloud-rds-query` and
   `--skill huawei-cloud-dds-dcs-instance-management`):
   - RDS instance status must be `ACTIVE`; DCS instance status `RUNNING`.
   - If not ready, poll every 60 s (RDS creation takes ~5-10 min).
5. **IoTDA:** run `python infra/huawei/iotda_setup.py --district <id> --stations <n>` which creates
   the product from `infra/huawei/iotda_product_model.json`, one device per station
   (`AQ-<node>`) plus `AQ-INLET`, and the HTTP-push forwarding rule to `http://<ecs_ip>:8000/iot/iotda`.
   Save the device secrets into `firmware/secrets.h` (git-ignored), never in chat.
6. **Write `.env`** from `.env.example` using the Terraform outputs:
   `DATABASE_URL=postgresql+psycopg2://aqualeak:<pwd>@<rds_ip>:5432/aqualeak`,
   `REDIS_URL=redis://:<pwd>@<dcs_ip>:6379/0`, `NOTIFY_MODE=smn`, `SMN_TOPIC_URN=<urn>`.
7. **Deploy the API on ECS:** `scp` the repo, then `docker compose -f infra/docker-compose.yml up -d api`
   (the ECS user-data in Terraform already installs Docker).
8. **Smoke test:** `curl http://<ecs_ip>:8000/api/health` then
   `python -m middleware.replay --cls burst --url http://<ecs_ip>:8000 --iotda`.
   Expect a `burst (critical)` alert and an SMN message on the on-call phone.
9. **Report** to the user: resources created, URLs, elapsed time (record it in `docs/dev-log.md`),
   and the command to destroy everything: `terraform destroy`.

## Guardrails
- Never create paid resources without an explicit "yes".
- Prefer pay-per-use + free-tier flavors; stop and ask if a free package is not available in the region.
- Keep secrets in `.env` / `secrets.h` only (both git-ignored).
