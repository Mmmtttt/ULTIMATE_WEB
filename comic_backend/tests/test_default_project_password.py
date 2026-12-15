import json
import sys
from pathlib import Path

import pytest
import werkzeug
from flask import Flask

if not hasattr(werkzeug, "__version__"):
    werkzeug.__version__ = "test"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import api.v1.auth as auth_api
import core.config_paths as config_paths


def _make_auth_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.config["SPACE_MODE"] = "normal"
    app.register_blueprint(auth_api.auth_bp, url_prefix="/api/v1/auth")
    return app


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    config_path = tmp_path / "server_config.json"
    monkeypatch.delenv("BACKEND_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("BACKEND_AUTH_PASSWORD", raising=False)
    monkeypatch.setenv("SERVER_CONFIG_PATH", str(config_path))
    monkeypatch.setattr(config_paths, "SERVER_CONFIG_PATH", str(config_path))
    monkeypatch.setattr(auth_api, "SERVER_CONFIG_PATH", str(config_path))
    return config_path


@pytest.mark.parametrize("use_template", [True, False])
def test_first_start_requires_login_and_isolates_clients(config_path, monkeypatch, use_template):
    if not use_template:
        monkeypatch.setattr(config_paths, "SERVER_CONFIG_TEMPLATE_PATH", str(config_path.parent / "missing"))
    config_paths.resolve_server_config_path()
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["auth"]["enabled"] is True
    assert saved["auth"]["password"] == "123456"
    app = _make_auth_app()
    first, other = app.test_client(), app.test_client()
    status = first.get("/api/v1/auth/status").get_json()["data"]
    assert status == {"enabled": True, "authenticated": False, "mode": "private"}
    assert first.put("/api/v1/auth/password", json={"password": "changed"}).status_code == 401
    assert first.post("/api/v1/auth/login", json={"password": "123456"}).get_json()["data"]["mode"] == "normal"
    assert other.get("/api/v1/auth/status").get_json()["data"] == status
    assert other.post("/api/v1/auth/login", json={"password": "wrong"}).get_json()["data"]["mode"] == "private"
    assert first.put("/api/v1/auth/password", json={"password": "changed"}).status_code == 200
    config_paths.resolve_server_config_path()
    assert other.post("/api/v1/auth/login", json={"password": "123456"}).get_json()["data"]["mode"] == "private"
    assert other.post("/api/v1/auth/login", json={"password": "changed"}).get_json()["data"]["mode"] == "normal"


@pytest.mark.parametrize("legacy", [{}, {"auth": {}}, {"auth": {"password": None}},
                                    {"auth": {"password": ""}}, {"auth": {"password": "   "}},
                                    {"auth": {"enabled": True}}, {"auth": {"password": "custom"}}])
def test_migration_preserves_existing_values_and_runs_once(config_path, monkeypatch, legacy):
    legacy["storage"] = {"data_dir": "existing"}
    config_path.write_text(json.dumps(legacy), encoding="utf-8")
    config_paths.resolve_server_config_path()
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["storage"] == legacy["storage"]
    assert saved["auth"]["enabled"] is True
    assert saved["auth"]["password"] == (str(legacy.get("auth", {}).get("password") or "").strip() or "123456")
    monkeypatch.setattr(config_paths, "save_server_config", lambda *_: pytest.fail("unexpected write"))
    config_paths.resolve_server_config_path()
    assert config_paths._load_server_config() == saved


def test_environment_override_is_used_but_not_saved(config_path, monkeypatch):
    monkeypatch.setenv("BACKEND_AUTH_PASSWORD", "override")
    config_paths.resolve_server_config_path()
    client = _make_auth_app().test_client()
    assert client.post("/api/v1/auth/login", json={"password": "123456"}).get_json()["data"]["mode"] == "private"
    assert client.post("/api/v1/auth/login", json={"password": "override"}).get_json()["data"]["mode"] == "normal"
    assert client.put("/api/v1/auth/password", json={"password": "ignored"}).status_code == 409
    assert config_paths._load_server_config()["auth"]["password"] == "123456"
    monkeypatch.setenv("BACKEND_AUTH_ENABLED", "off")
    assert client.get("/api/v1/auth/status").get_json()["data"]["enabled"] is False


def test_broken_config_is_not_replaced_with_defaults(config_path):
    config_path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        config_paths.resolve_server_config_path()
    assert config_path.read_text(encoding="utf-8") == "{"


def test_failed_migration_keeps_original_file(config_path, monkeypatch):
    config_path.write_text("{}", encoding="utf-8")
    def fail_replace(*args):
        raise PermissionError()
    monkeypatch.setattr(config_paths.os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        config_paths.resolve_server_config_path()
    assert config_path.read_text(encoding="utf-8") == "{}"
    assert list(config_path.parent.iterdir()) == [config_path]


def test_auth_remains_disabled_when_legacy_config_has_no_password(config_path):
    config_path.write_text(json.dumps({"auth": {"enabled": False}}), encoding="utf-8")
    config_paths.resolve_server_config_path()
    assert config_paths._load_server_config()["auth"]["password"] == "123456"

    response = _make_auth_app().test_client().get("/api/v1/auth/status")

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "enabled": False,
        "authenticated": True,
        "mode": "normal",
    }
