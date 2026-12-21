"""Checkpoint 5 - system / migration readiness. Run: pytest tests/test_cp5_system.py -q"""
import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.schema import CreateTable

from middleware.app import app
from middleware.db import Base
from middleware.replay import frames, iotda_messages
from middleware.service import get_service

ROOT = Path(__file__).resolve().parent.parent


def test_schema_compiles_for_rds_postgresql():
    from sqlalchemy.dialects import postgresql
    ddl = "\n".join(str(CreateTable(t).compile(dialect=postgresql.dialect())) for t in Base.metadata.sorted_tables)
    assert "CREATE TABLE alerts" in ddl and "JSON" in ddl and "REFERENCES alerts" in ddl


def test_redis_cache_against_redis_protocol():
    fakeredis = pytest.importorskip("fakeredis")
    import redis
    from middleware import cache as cache_mod
    orig = redis.Redis.from_url
    redis.Redis.from_url = lambda url, **kw: fakeredis.FakeRedis(**kw)
    try:
        c = cache_mod.RedisCache("redis://fake:6379/0")
        c.set("latest:D1", {"flow_m3h": 4000.5, "ts": datetime(2027, 1, 1)})
        assert c.get("latest:D1")["flow_m3h"] == 4000.5
    finally:
        redis.Redis.from_url = orig


def test_end_to_end_iotda_path_and_dashboard():
    """The weeks before the burst go in as whole frames (fast); the days around it as one IoTDA message per device."""
    client = TestClient(app)
    alerts = []
    for lab, fr in frames("burst", 10, datetime(2027, 3, 1)):
        t = (datetime.fromisoformat(fr["ts"]) - datetime(2027, 3, 1)).total_seconds() / 1800
        if t < lab["onset"] - 48:
            assert client.post("/api/readings", json=fr).json()["accepted"]
            continue
        for m in iotda_messages(fr):                 # IoTDA frames go to the default district, D1
            r = client.post("/iot/iotda", json=m).json()
            alerts += [f["alert"] for f in r["frames"] if f.get("alert")]
        if t > lab["onset"] + 48:
            break
    assert alerts and alerts[-1]["cls"] == "burst" and alerts[-1]["priority"] == "critical"
    assert get_service().monitors["D1"].t > lab["onset"]
    html = client.get("/").text
    assert "SABIL" in html and client.get("/static/img/sabil-logo.png").status_code == 200 and client.get("/static/app.js").status_code == 200


def test_repo_layout_and_docs():
    for p in ["dataset", "ai", "agents/skills", "middleware", "frontend", "firmware", "infra", "docs", "tests"]:
        assert (ROOT / p).exists(), p
    for d in ["architecture.md", "huawei-migration.md", "checkpoints.md", "dev-log.md", "metrics-ltown.md"]:
        assert (ROOT / "docs" / d).exists(), d
    json.loads((ROOT / "infra/huawei/iotda_product_model.json").read_text())

