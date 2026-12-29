import os
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("ULTIMATE_CONFIG_DIR", str(BACKEND_ROOT / ".pytest_runtime_config"))

import api.v1.config as config_api
from core import config_paths
from core.constants import DEFAULT_SERVER_CONFIG, resolve_configured_data_dir


def test_config_api_uses_runtime_default_server_config():
    assert config_api._default_server_config() == DEFAULT_SERVER_CONFIG


def test_config_api_resolve_data_dir_matches_runtime_logic():
    assert config_api._resolve_data_dir("./../UltimateData") == resolve_configured_data_dir("./../UltimateData")
    assert config_api._resolve_data_dir("./custom_data_root") == resolve_configured_data_dir("./custom_data_root")
    assert config_api._resolve_data_dir("D:/tmp/ultimate-data-root") == resolve_configured_data_dir("D:/tmp/ultimate-data-root")


def test_default_data_dirs_follow_environment(monkeypatch):
    monkeypatch.delenv(config_paths.DEFAULT_DATA_DIR_ENV, raising=False)
    monkeypatch.delenv(config_paths.DEFAULT_PRIVATE_DATA_DIR_ENV, raising=False)
    assert "comic_backend/data" not in config_paths.resolve_default_data_dir()

    monkeypatch.setenv(config_paths.DEFAULT_DATA_DIR_ENV, "/srv/ultimate-data")
    monkeypatch.setenv(config_paths.DEFAULT_PRIVATE_DATA_DIR_ENV, "SecretSpace")

    assert config_paths.resolve_default_data_dir() == "/srv/ultimate-data"
    assert config_paths.resolve_default_private_data_dir() == "SecretSpace"
    assert resolve_configured_data_dir("") == os.path.abspath("/srv/ultimate-data")
    assert "/srv/ultimate-data" in config_paths._android_default_data_dir_values()


def test_generated_server_config_inherits_env_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv(config_paths.DEFAULT_DATA_DIR_ENV, "/srv/ultimate-data")
    monkeypatch.setenv(config_paths.DEFAULT_PRIVATE_DATA_DIR_ENV, "SecretSpace")

    target = tmp_path / "server_config.json"
    config_paths._create_config_from_template(
        str(target),
        config_paths.SERVER_CONFIG_TEMPLATE_PATH,
        config_paths.DEFAULT_SERVER_CONFIG,
    )
    payload = config_paths.load_server_config(str(target))

    assert payload["storage"]["data_dir"] == "/srv/ultimate-data"
    assert payload["auth"]["private_data_dir"] == "SecretSpace"

    from core import storage_layout
    assert storage_layout._legacy_private_dir_aliases() == {"../SecretSpace", "./../SecretSpace"}
