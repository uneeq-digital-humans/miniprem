"""Install-time kiosk defaults (KIOSK_DEFAULTS_JSON, KIOSK_PERSONAS_JSON) under the on-box config."""
import json
import os

os.environ.setdefault("PROMPT_FILE", "/nonexistent")
os.environ.setdefault("REDIS_URL", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

PID_EN = "persona-en-test"
PID_ES = "persona-es-test"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "_KIOSK_CONFIG_FILE", str(tmp_path / "kiosk-config.json"))
    monkeypatch.setattr(main, "_KIOSK_DEFAULTS_FILE", str(tmp_path / "kiosk-defaults.json"))
    monkeypatch.delenv("KIOSK_DEFAULTS_JSON", raising=False)
    monkeypatch.delenv("KIOSK_PERSONAS_JSON", raising=False)
    return TestClient(main.app), tmp_path


def test_no_env_no_files_is_empty(client):
    c, _ = client
    assert c.get("/admin/kiosk-config").json() == {"_rev": 0}


def test_personas_map_becomes_miniprem_languages(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("KIOSK_PERSONAS_JSON", json.dumps({"en": PID_EN, "es": PID_ES}))
    j = c.get("/admin/kiosk-config").json()
    assert j["languages"]["en"]["miniprem"]["personaId"] == PID_EN
    assert j["languages"]["es"]["miniprem"]["personaId"] == PID_ES
    assert j["_rev"] == 0


def test_base_defaults_and_personas_merge(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("KIOSK_DEFAULTS_JSON", json.dumps(
        {"websocketUrl": "wss://kiosk.example.com/ws", "remoteMicEnabled": True}))
    monkeypatch.setenv("KIOSK_PERSONAS_JSON", json.dumps({"en": PID_EN}))
    j = c.get("/admin/kiosk-config").json()
    assert j["websocketUrl"] == "wss://kiosk.example.com/ws"
    assert j["remoteMicEnabled"] is True
    assert j["languages"]["en"]["miniprem"]["personaId"] == PID_EN


def test_operator_settings_win_over_install_defaults(client, monkeypatch):
    c, tmp = client
    monkeypatch.setenv("KIOSK_PERSONAS_JSON", json.dumps({"en": PID_EN}))
    monkeypatch.setenv("KIOSK_DEFAULTS_JSON", json.dumps({"remoteMicEnabled": True}))
    (tmp / "kiosk-config.json").write_text(json.dumps(
        {"_rev": 3, "remoteMicEnabled": False, "languages": {"en": {"miniprem": {"personaId": "operator-choice"}}}}))
    j = c.get("/admin/kiosk-config").json()
    assert j["remoteMicEnabled"] is False
    assert j["languages"]["en"]["miniprem"]["personaId"] == "operator-choice"
    assert j["_rev"] == 3


def test_defaults_file_layers_over_env(client, monkeypatch):
    c, tmp = client
    monkeypatch.setenv("KIOSK_DEFAULTS_JSON", json.dumps({"websocketUrl": "wss://a/ws", "remoteMicEnabled": True}))
    (tmp / "kiosk-defaults.json").write_text(json.dumps({"websocketUrl": "wss://b/ws"}))
    j = c.get("/admin/kiosk-config").json()
    assert j["websocketUrl"] == "wss://b/ws"
    assert j["remoteMicEnabled"] is True


@pytest.mark.parametrize("bad", ["not json", "[1,2]", json.dumps({"en": ""}), json.dumps({"en": 5})])
def test_bad_personas_are_ignored(client, monkeypatch, bad):
    c, _ = client
    monkeypatch.setenv("KIOSK_PERSONAS_JSON", bad)
    j = c.get("/admin/kiosk-config").json()
    assert "en" not in (j.get("languages") or {})


def test_defaults_never_seed_deploy_type(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("KIOSK_DEFAULTS_JSON", json.dumps({"deployType": "web", "_rev": 9, "disableQr": False}))
    j = c.get("/admin/kiosk-config").json()
    assert "deployType" not in j
    assert j["_rev"] == 0
    assert j["disableQr"] is False
