"""Checkpoint 4 - ops agent. Run: pytest tests/test_cp4_agent.py -q

Offline mode is tested for real; LLM mode is tested against a fake OpenAI-compatible
endpoint that asks for a tool call, so the tool-calling protocol is covered without a key.
"""
import json
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from agents import agent as agent_mod
from agents.agent import OpsAgent
from agents.tools import openai_tools
from middleware.app import app
from middleware.replay import frames
from middleware.service import get_service

@pytest.fixture(scope="module", autouse=True)
def seeded():
    client = TestClient(app)
    if not any(a["cls"] == "burst" for a in get_service().alerts()):
        for _, fr in frames("burst", 10, datetime(2027, 1, 11)):
            client.post("/api/readings", json={**fr, "district": "C4"})
    return client


def test_tool_schemas_are_valid():
    names = {t["function"]["name"] for t in openai_tools()}
    assert {"explain_alert", "isolation_plan", "create_work_order"} <= names


def test_offline_status_and_explain():
    a = OpsAgent()
    s = a.chat("what is the network status?")
    assert s["mode"] == "offline" and "alert" in s["reply"].lower()
    aid = get_service().alerts()[-1]["id"]
    e = a.chat(f"why was alert {aid} raised?")
    assert "burst" in e["reply"] and any(c["tool"] == "explain_alert" for c in e["tool_calls"])


def test_offline_french_isolation():
    r = OpsAgent().chat("quelles vannes fermer pour isoler la fuite ?")
    assert "conduites" in r["reply"]
    aid = get_service().alerts()[-1]["id"]
    r = OpsAgent().chat(f"isoler la fuite de l'alerte {aid}")      # a number is an alert, not a node
    node = r["tool_calls"][-1]["args"]["node"]
    assert node.startswith("n") and node in r["reply"] and "conduites" in r["reply"]


def test_llm_tool_calling_loop(monkeypatch):
    calls = {"n": 0}
    aid = get_service().alerts()[-1]["id"]

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        calls["n"] += 1
        if calls["n"] == 1:
            assert body["tools"] and body["messages"][0]["role"] == "system"
            msg = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "explain_alert", "arguments": json.dumps({"alert_id": aid})}}]}
        else:
            tool_msg = body["messages"][-1]
            assert tool_msg["role"] == "tool" and "burst" in tool_msg["content"]
            msg = {"role": "assistant", "content": "Burst confirmed by the tools."}
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    real_client = httpx.Client
    monkeypatch.setattr(agent_mod.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(agent_mod, "settings", type("S", (), {
        "llm_base_url": "https://fake-maas/openai/v1", "llm_api_key": "k", "llm_model": "m"})())
    out = OpsAgent().chat("explain the last alert")
    assert out["mode"] == "llm" and out["tool_calls"][0]["tool"] == "explain_alert"
    assert out["reply"] == "Burst confirmed by the tools." and out["model"] == "m"


def test_chat_endpoint(seeded):
    r = seeded.post("/api/agent/chat", json={"message": "status"}).json()
    assert r["reply"]


def test_skills_have_frontmatter():
    from pathlib import Path
    for p in (Path(__file__).parent.parent / "agents/skills").glob("*/SKILL.md"):
        head = p.read_text().split("---")[1]
        assert "name:" in head and "description:" in head, p
