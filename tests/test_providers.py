import logging

import pytest
import requests

from core import providers
from core.providers import sophon


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("VOICE_PROVIDER", "SOPHON_URL", "SOPHON_API_KEY", "SOPHON_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)


def test_legacy_is_the_default():
    assert providers.selected() == "legacy"


def test_unknown_provider_is_logged_and_becomes_legacy(monkeypatch, caplog):
    monkeypatch.setenv("VOICE_PROVIDER", "gpt-live")
    with caplog.at_level(logging.WARNING, logger="tutor"):
        assert providers.selected() == "legacy"
    assert "gpt-live" in caplog.text


def test_choosing_sophon_still_runs_legacy_and_says_so(monkeypatch, caplog):
    monkeypatch.setenv("VOICE_PROVIDER", "sophon")
    with caplog.at_level(logging.WARNING, logger="tutor"):
        assert providers.active().name == "legacy"
    assert "only tests the connection" in caplog.text


def test_unconfigured_sophon_explains_itself():
    health = sophon.SophonProvider().health()
    assert not health["ok"] and not health["configured"] and "SOPHON_URL" in health["detail"]


def test_bad_url_scheme(monkeypatch):
    monkeypatch.setenv("SOPHON_URL", "gpu-box:8000")
    assert "http" in sophon.SophonProvider().health()["detail"]


def test_unreachable_server_is_reported_not_raised(monkeypatch):
    monkeypatch.setenv("SOPHON_URL", "http://gpu-box:8000")
    def boom(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(sophon.requests, "get", boom)
    health = sophon.SophonProvider().health()
    assert not health["ok"] and "Cannot reach" in health["detail"]


class Reply:
    def __init__(self, code):
        self.status_code, self.ok = code, code < 400


def test_a_probe_that_answers_is_ok_but_not_proof_of_inference(monkeypatch):
    monkeypatch.setenv("SOPHON_URL", "http://gpu-box:8000/")
    seen = []
    monkeypatch.setattr(sophon.requests, "get", lambda url, **k: seen.append(url) or Reply(200))
    health = sophon.SophonProvider().health()
    assert health["ok"] and "not prove" in health["detail"] and seen == ["http://gpu-box:8000/health"]


def test_key_is_sent_as_bearer_and_never_returned(monkeypatch):
    monkeypatch.setenv("SOPHON_URL", "http://gpu-box:8000")
    monkeypatch.setenv("SOPHON_API_KEY", "s3cret-key")
    sent = {}
    monkeypatch.setattr(sophon.requests, "get", lambda url, headers, **k: sent.update(headers) or Reply(401))
    health = sophon.SophonProvider().health()
    assert sent["Authorization"] == "Bearer s3cret-key" and not health["ok"] and "s3cret-key" not in str(health)


def test_status_only_probes_sophon_when_chosen(monkeypatch):
    monkeypatch.setattr(providers.LegacyProvider, "health", lambda self: {"ok": True, "detail": "ready"})
    assert "sophon" not in providers.status()
    monkeypatch.setenv("VOICE_PROVIDER", "sophon")
    out = providers.status()
    assert out["selected"] == "sophon" and out["running"] == "legacy" and out["sophon"]["configured"] is False


def test_provider_status_endpoint_is_staff_only(database, monkeypatch):
    from fastapi.testclient import TestClient

    from admin import auth
    from server import app
    monkeypatch.setattr(providers.LegacyProvider, "health", lambda self: {"ok": True, "detail": "ready"})
    auth.create_user("asha", "correct horse battery", "teacher")
    browser = TestClient(app)
    assert browser.get("/api/voice-provider").status_code in (401, 403)
    browser.post("/api/auth/login", json={"username": "asha", "password": "correct horse battery"})
    assert browser.get("/api/voice-provider").json()["running"] == "legacy"
