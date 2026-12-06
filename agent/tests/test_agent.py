from __future__ import annotations

import json
import logging

import pytest
from pydantic import ValidationError

from windows_agent.config import AgentSettings
from windows_agent.logging_setup import JsonFormatter
from windows_agent.main import check_backend


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in AgentSettings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_valid_settings():
    settings = AgentSettings(agent_api_url="http://localhost/api/", agent_environment="local")
    assert settings.agent_api_url == "http://localhost/api"


def test_missing_url_fails():
    with pytest.raises(ValidationError):
        AgentSettings(agent_environment="local")


def test_bad_url_scheme_fails():
    with pytest.raises(ValidationError):
        AgentSettings(agent_api_url="file:///etc/passwd", agent_environment="local")


def test_json_log_line():
    record = logging.LogRecord("agent", logging.INFO, __file__, 1, "hi", (), None)
    data = json.loads(JsonFormatter("local").format(record))
    assert data["service"] == "agent"
    assert data["level"] == "info"


def test_check_backend_false_when_unreachable():
    assert check_backend("http://127.0.0.1:9", timeout=0.5) is False
