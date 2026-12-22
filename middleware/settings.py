"""All configuration comes from environment variables (12-factor). Local defaults need
nothing installed; set the variables in .env (see .env.example) to switch to Huawei Cloud."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name) or default   # an empty value in .env means: use the default


@dataclass(frozen=True)
class Settings:
    # Storage: SQLite locally -> RDS for PostgreSQL on Huawei Cloud
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///./aqualeak.db"))
    # Cache: in-memory locally -> DCS for Redis on Huawei Cloud (redis://:pwd@host:6379/0)
    redis_url: str = field(default_factory=lambda: _env("REDIS_URL"))
    # Notifications: console locally -> SMN (Simple Message Notification)
    notify_mode: str = field(default_factory=lambda: _env("NOTIFY_MODE", "console"))
    smn_region: str = field(default_factory=lambda: _env("SMN_REGION", "ap-southeast-1"))
    smn_project_id: str = field(default_factory=lambda: _env("SMN_PROJECT_ID"))
    smn_topic_urn: str = field(default_factory=lambda: _env("SMN_TOPIC_URN"))
    hw_ak: str = field(default_factory=lambda: _env("HUAWEICLOUD_SDK_AK"))
    hw_sk: str = field(default_factory=lambda: _env("HUAWEICLOUD_SDK_SK"))
    # Public address of the dashboard, used in the mission link sent by SMS (e.g. https://sabil.example.tn)
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL"))
    # Demo: seconds of a simulated drive to the leak when the technician presses "start" (0 = real phone GPS only)
    demo_drive_seconds: float = field(default_factory=lambda: float(_env("DEMO_DRIVE_SECONDS", "30")))
    # Driving routes for the missions (OSRM; the public demo server needs no key - run your own in production)
    routing_url: str = field(default_factory=lambda: _env("ROUTING_URL", "https://router.project-osrm.org"))
    # Field data edited by the utility (kept out of git: they hold phone numbers). See data/*.example.csv
    teams_file: str = field(default_factory=lambda: _env("TEAMS_FILE", "data/teams.csv"))
    residents_file: str = field(default_factory=lambda: _env("RESIDENTS_FILE", "data/residents.csv"))
    # SMS to residents of a leak zone: console (log only) | msgsms (Huawei Cloud Message & SMS)
    resident_sms_mode: str = field(default_factory=lambda: _env("RESIDENT_SMS_MODE", "console"))
    msgsms_url: str = field(default_factory=lambda: _env(
        "MSGSMS_URL", "https://smsapi.ap-southeast-1.myhuaweicloud.com:443/sms/batchSendSms/v1"))
    msgsms_app_key: str = field(default_factory=lambda: _env("MSGSMS_APP_KEY"))
    msgsms_app_secret: str = field(default_factory=lambda: _env("MSGSMS_APP_SECRET"))
    msgsms_sender: str = field(default_factory=lambda: _env("MSGSMS_SENDER"))
    msgsms_template_id: str = field(default_factory=lambda: _env("MSGSMS_TEMPLATE_ID"))
    # IoTDA instance (set once devices are registered; also used by infra/huawei/iotda_setup.py)
    iotda_endpoint: str = field(default_factory=lambda: _env("IOTDA_ENDPOINT"))
    # LLM for the ops agent: any OpenAI-compatible endpoint (ModelArts Studio MaaS)
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "deepseek-v3"))
    # Demo map placement of the benchmark network (Sousse, Tunisia)
    map_lat: float = field(default_factory=lambda: float(_env("MAP_LAT", "35.8256")))
    map_lon: float = field(default_factory=lambda: float(_env("MAP_LON", "10.6084")))
    district: str = field(default_factory=lambda: _env("DISTRICT_ID", "D1"))
    start_time: str = field(default_factory=lambda: _env("START_TIME", "2027-01-11T00:00:00"))


settings = Settings()
