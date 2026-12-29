import copy
import errno
import json
import os
import shutil
import sys
import tempfile

from core.startup_lock import startup_lock


DEFAULT_PROJECT_PASSWORD = "123456"


# 数据目录默认值统一由环境变量提供，未设置时回退到与配置模板一致的命名值。
# 这两个回退常量是全项目唯一的默认值定义点，业务代码不再自行写死数据目录路径。
DEFAULT_DATA_DIR_ENV = "ULTIMATE_DATA_DIR"
DEFAULT_PRIVATE_DATA_DIR_ENV = "ULTIMATE_PRIVATE_DATA_DIR"
_FALLBACK_DEFAULT_DATA_DIR = "./../UltimateData"
_FALLBACK_DEFAULT_PRIVATE_DATA_DIR = "UltimateData_private"


def _read_env_value(env_key: str) -> str:
    return str(os.environ.get(env_key, "") or "").strip()


def resolve_default_data_dir() -> str:
    """正常空间默认数据目录；配置文件中显式的 storage.data_dir 仍优先于它。"""
    return _read_env_value(DEFAULT_DATA_DIR_ENV) or _FALLBACK_DEFAULT_DATA_DIR


def resolve_default_private_data_dir() -> str:
    """隐私空间默认目录名/绝对路径；配置文件中显式的 auth.private_data_dir 仍优先。"""
    return _read_env_value(DEFAULT_PRIVATE_DATA_DIR_ENV) or _FALLBACK_DEFAULT_PRIVATE_DATA_DIR


DEFAULT_SERVER_CONFIG = {
    "backend": {
        "host": "0.0.0.0",
        "port": 5000,
        "ssl_enabled": True,
        "ssl_auto_generate": True,
        "ssl_cert_path": "",
        "ssl_key_path": "",
    },
    "frontend": {
        "host": "0.0.0.0",
        "port": 5173,
        "ssl_enabled": True,
        "ssl_auto_generate": True,
        "ssl_cert_path": "",
        "ssl_key_path": "",
    },
    "storage": {"data_dir": resolve_default_data_dir()},
    "auth": {
        "enabled": True,
        "password": DEFAULT_PROJECT_PASSWORD,
        "private_data_dir": resolve_default_private_data_dir(),
        "private_port": 5000,
        "normal_port": 5001,
        "secret_key": "ultimate-web-default-secret-key-change-me",
    },
}

DEFAULT_THIRD_PARTY_CONFIG = {
    "default_adapter": "",
    "adapters": {},
}


SOURCE_BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SOURCE_PROJECT_ROOT = os.path.abspath(os.path.join(SOURCE_BACKEND_ROOT, ".."))
CONFIG_TEMPLATES_DIR = os.path.join(SOURCE_PROJECT_ROOT, "config_templates")
SERVER_CONFIG_TEMPLATE_PATH = os.path.join(CONFIG_TEMPLATES_DIR, "server_config.template.json")
THIRD_PARTY_CONFIG_TEMPLATE_PATH = os.path.join(CONFIG_TEMPLATES_DIR, "third_party_config.template.json")


def _expand_path(path_value: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(str(path_value or "").strip())))


def _resolve_project_root() -> str:
    if not getattr(sys, "frozen", False):
        return SOURCE_PROJECT_ROOT
    exe_dir = os.path.abspath(os.path.dirname(sys.executable))
    if os.path.basename(exe_dir).lower() == "bin":
        return os.path.abspath(os.path.join(exe_dir, ".."))
    return exe_dir


PROJECT_ROOT = _resolve_project_root()


def _is_same_path(path_a: str, path_b: str) -> bool:
    return os.path.normcase(os.path.abspath(path_a)) == os.path.normcase(os.path.abspath(path_b))


def _resolve_platform_default_config_dir() -> str:
    runtime_profile = str(os.environ.get("BACKEND_RUNTIME_PROFILE", "")).strip().lower()
    android_files_dir = str(os.environ.get("ANDROID_APP_FILES_DIR", "")).strip()
    if runtime_profile == "android" or android_files_dir:
        if android_files_dir:
            return os.path.abspath(os.path.join(_expand_path(android_files_dir), "config"))
        return os.path.abspath(os.path.join(os.path.expanduser("~"), ".config", "ULTIMATE_WEB"))

    if sys.platform.startswith("win"):
        base = str(os.environ.get("APPDATA", "")).strip() or str(os.environ.get("LOCALAPPDATA", "")).strip()
        if base:
            return os.path.abspath(os.path.join(_expand_path(base), "ULTIMATE_WEB"))
        return os.path.abspath(os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "ULTIMATE_WEB"))

    if sys.platform == "darwin":
        return os.path.abspath(os.path.join(os.path.expanduser("~"), "Library", "Application Support", "ULTIMATE_WEB"))

    xdg_config_home = str(os.environ.get("XDG_CONFIG_HOME", "")).strip()
    if xdg_config_home:
        return os.path.abspath(os.path.join(_expand_path(xdg_config_home), "ULTIMATE_WEB"))
    return os.path.abspath(os.path.join(os.path.expanduser("~"), ".config", "ULTIMATE_WEB"))


DEFAULT_APP_CONFIG_DIR = _resolve_platform_default_config_dir()
CONFIG_DIR_OVERRIDE_FILE = os.path.join(DEFAULT_APP_CONFIG_DIR, "config_dir.override.json")


def _load_persisted_config_dir() -> str:
    try:
        with open(CONFIG_DIR_OVERRIDE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        configured = str((payload or {}).get("config_dir", "")).strip()
        if configured:
            return _expand_path(configured)
    except Exception:
        pass
    return ""


def _write_persisted_config_dir(config_dir: str) -> None:
    os.makedirs(DEFAULT_APP_CONFIG_DIR, exist_ok=True)
    with open(CONFIG_DIR_OVERRIDE_FILE, "w", encoding="utf-8") as f:
        json.dump({"config_dir": config_dir}, f, ensure_ascii=False, indent=2)


def _clear_persisted_config_dir() -> None:
    if os.path.exists(CONFIG_DIR_OVERRIDE_FILE):
        try:
            os.remove(CONFIG_DIR_OVERRIDE_FILE)
        except Exception:
            pass


def _resolve_platform_config_dir():
    env_override = str(os.environ.get("ULTIMATE_CONFIG_DIR", "")).strip()
    if env_override:
        return _expand_path(env_override), "env"

    persisted = _load_persisted_config_dir()
    if persisted:
        return persisted, "persisted"

    return DEFAULT_APP_CONFIG_DIR, "default"


APP_CONFIG_DIR, APP_CONFIG_DIR_SOURCE = _resolve_platform_config_dir()


def _load_json_template(template_path: str, fallback: dict) -> dict:
    try:
        with open(template_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                return loaded
    except Exception:
        pass
    return copy.deepcopy(fallback)


def save_server_config(path: str, config: dict) -> None:
    """Publish complete JSON so the gateway never reads a half-written password."""
    path = os.path.realpath(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=parent, delete=False)
    try:
        with tmp:
            json.dump(config, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            os.replace(tmp.name, path)
        except OSError as exc:
            # Docker Compose can mount server_config.json as a single file.
            if exc.errno != errno.EBUSY or not os.path.isfile(path):
                raise
            shutil.copyfile(tmp.name, path)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def load_server_config(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as stream:
        config = json.load(stream)
    if not isinstance(config, dict) or not isinstance(config.get("auth", {}), dict):
        raise ValueError("Invalid server_config.json: expected an object with an optional auth object")
    return config


def resolve_auth_enabled(config: dict) -> bool:
    override = os.environ.get("BACKEND_AUTH_ENABLED", "").strip()
    value = override or config.get("auth", {}).get("enabled", True)
    return str(value).strip().lower() not in {"0", "false", "no", "off"}


def _configured_password(config: dict) -> str:
    password = config.get("auth", {}).get("password")
    return "" if password is None else str(password).strip()


def resolve_auth_password(config: dict) -> str:
    return os.environ.get("BACKEND_AUTH_PASSWORD", "").strip() or _configured_password(config) or DEFAULT_PROJECT_PASSWORD


def _create_config_from_template(path: str, template_path: str, fallback: dict) -> None:
    parent_dir = os.path.dirname(path) or "."
    os.makedirs(parent_dir, exist_ok=True)
    payload = _load_json_template(template_path, fallback)
    if fallback is DEFAULT_SERVER_CONFIG:
        # 首次生成的配置必须继承环境变量，否则模板里的静态路径会覆盖部署层设置。
        storage = payload.setdefault("storage", {})
        if isinstance(storage, dict):
            storage["data_dir"] = resolve_default_data_dir()
        auth = payload.setdefault("auth", {})
        if isinstance(auth, dict):
            auth["private_data_dir"] = resolve_default_private_data_dir()
        save_server_config(path, payload)
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _resolve_or_init_config_path(
    filename: str,
    env_key: str,
    template_path: str,
    fallback: dict,
    legacy_candidates,
) -> str:
    env_override = str(os.environ.get(env_key, "")).strip()
    if env_override:
        target_path = _expand_path(env_override)
        if not os.path.exists(target_path):
            _create_config_from_template(target_path, template_path, fallback)
        return target_path

    target_path = os.path.abspath(os.path.join(APP_CONFIG_DIR, filename))
    if os.path.exists(target_path):
        return target_path

    for candidate in legacy_candidates:
        if not candidate:
            continue
        source_path = os.path.abspath(candidate)
        if source_path == target_path:
            continue
        if os.path.exists(source_path):
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            try:
                shutil.copy2(source_path, target_path)
            except Exception:
                _create_config_from_template(target_path, template_path, fallback)
            return target_path

    _create_config_from_template(target_path, template_path, fallback)
    return target_path


def _resolve_backend_root() -> str:
    if not getattr(sys, "frozen", False):
        return SOURCE_BACKEND_ROOT

    candidates = (
        os.path.join(PROJECT_ROOT, "backend_source"),
        os.path.join(PROJECT_ROOT, "comic_backend"),
    )
    for candidate in candidates:
        if os.path.isdir(candidate):
            return os.path.abspath(candidate)
    return os.path.abspath(PROJECT_ROOT)


BACKEND_ROOT = _resolve_backend_root()


def resolve_server_config_path() -> str:
    override = os.environ.get("SERVER_CONFIG_PATH", "").strip()
    path = _expand_path(override) if override else os.path.join(APP_CONFIG_DIR, "server_config.json")
    if os.path.exists(path) or os.environ.get("ANDROID_APP_FILES_DIR"):
        return _initialize_server_config()
    # Both desktop processes may start before either has created the config.
    with startup_lock(path + ".init.lock"):
        return _initialize_server_config()


def _initialize_server_config() -> str:
    legacy_candidates = []

    if getattr(sys, "frozen", False):
        exe_dir = os.path.abspath(os.path.dirname(sys.executable))
        legacy_candidates.append(os.path.abspath(os.path.join(exe_dir, "server_config.json")))
        legacy_candidates.append(os.path.abspath(os.path.join(exe_dir, "..", "server_config.json")))

    legacy_candidates.append(os.path.abspath(os.path.join(SOURCE_PROJECT_ROOT, "server_config.json")))
    legacy_candidates.append(os.path.abspath(os.path.join(os.getcwd(), "server_config.json")))

    path = _resolve_or_init_config_path(
        filename="server_config.json",
        env_key="SERVER_CONFIG_PATH",
        template_path=SERVER_CONFIG_TEMPLATE_PATH,
        fallback=DEFAULT_SERVER_CONFIG,
        legacy_candidates=legacy_candidates,
    )
    # Only migrate on startup. Never persist an environment override or reset
    # an existing user's explicit opt-out when filling in a missing password.
    config = load_server_config(path)
    auth = config.setdefault("auth", {})
    missing_password = not _configured_password(config)
    if "enabled" not in auth or missing_password:
        auth.setdefault("enabled", True)
        if missing_password:
            auth["password"] = DEFAULT_PROJECT_PASSWORD
        save_server_config(path, config)
    return path


SERVER_CONFIG_PATH = resolve_server_config_path()


def resolve_third_party_config_path() -> str:
    legacy_candidates = []

    if getattr(sys, "frozen", False):
        exe_dir = os.path.abspath(os.path.dirname(sys.executable))
        legacy_candidates.append(os.path.abspath(os.path.join(exe_dir, "third_party_config.json")))
        legacy_candidates.append(os.path.abspath(os.path.join(exe_dir, "..", "third_party_config.json")))

    legacy_candidates.extend(
        [
            os.path.abspath(os.path.join(BACKEND_ROOT, "third_party_config.json")),
            os.path.abspath(os.path.join(PROJECT_ROOT, "backend_source", "third_party_config.json")),
            os.path.abspath(os.path.join(PROJECT_ROOT, "comic_backend", "third_party_config.json")),
            os.path.abspath(os.path.join(PROJECT_ROOT, "third_party_config.json")),
            os.path.abspath(os.path.join(SOURCE_BACKEND_ROOT, "third_party_config.json")),
            os.path.abspath(os.path.join(SOURCE_PROJECT_ROOT, "third_party_config.json")),
            os.path.abspath(os.path.join(os.getcwd(), "backend_source", "third_party_config.json")),
            os.path.abspath(os.path.join(os.getcwd(), "comic_backend", "third_party_config.json")),
            os.path.abspath(os.path.join(os.getcwd(), "third_party_config.json")),
        ]
    )

    return _resolve_or_init_config_path(
        filename="third_party_config.json",
        env_key="THIRD_PARTY_CONFIG_PATH",
        template_path=THIRD_PARTY_CONFIG_TEMPLATE_PATH,
        fallback=DEFAULT_THIRD_PARTY_CONFIG,
        legacy_candidates=legacy_candidates,
    )


THIRD_PARTY_CONFIG_PATH = resolve_third_party_config_path()


def _load_server_config():
    return load_server_config(SERVER_CONFIG_PATH)


def _android_default_data_dir_values() -> set[str]:
    """Android 打包运行时把当前默认目录视作历史默认值，统一改投 app_data。"""
    default_dir = resolve_default_data_dir().replace("\\", "/").strip().lower()
    canonical = os.path.normpath(default_dir).replace("\\", "/")
    return {"", ".", "./data", "data", canonical, f"./{canonical}"}


def resolve_configured_data_dir(configured_data_dir: str | None = None) -> str:
    default_data_dir = resolve_default_data_dir()
    if configured_data_dir is None:
        config = _load_server_config()
        storage = config.get("storage", {}) if isinstance(config, dict) else {}
        configured_data_dir = storage.get("data_dir", default_data_dir)

    configured_data_dir = str(configured_data_dir or default_data_dir).strip()
    configured_data_dir = os.path.expandvars(os.path.expanduser(configured_data_dir))
    runtime_profile = str(os.environ.get("BACKEND_RUNTIME_PROFILE", "")).strip().lower()
    android_files_dir = str(os.environ.get("ANDROID_APP_FILES_DIR", "")).strip()

    if runtime_profile == "android" and android_files_dir:
        default_values = _android_default_data_dir_values()
        if configured_data_dir.replace("\\", "/").strip().lower() in default_values:
            return os.path.abspath(os.path.join(android_files_dir, "app_data"))
        if not os.path.isabs(configured_data_dir):
            return os.path.abspath(os.path.join(android_files_dir, configured_data_dir))

    if os.path.isabs(configured_data_dir):
        return os.path.abspath(configured_data_dir)
    return os.path.abspath(os.path.join(PROJECT_ROOT, configured_data_dir))


def get_config_directory_info() -> dict:
    runtime_config_dir = os.path.abspath(os.path.dirname(SERVER_CONFIG_PATH))
    selected_config_dir = os.path.abspath(APP_CONFIG_DIR)
    return {
        "runtime_config_dir": runtime_config_dir,
        "selected_config_dir": selected_config_dir,
        "default_config_dir": os.path.abspath(DEFAULT_APP_CONFIG_DIR),
        "source": APP_CONFIG_DIR_SOURCE,
        "override_file_path": os.path.abspath(CONFIG_DIR_OVERRIDE_FILE),
        "server_config_path": os.path.abspath(SERVER_CONFIG_PATH),
        "third_party_config_path": os.path.abspath(THIRD_PARTY_CONFIG_PATH),
        "env_override": bool(str(os.environ.get("ULTIMATE_CONFIG_DIR", "")).strip()),
        "requires_restart": not _is_same_path(runtime_config_dir, selected_config_dir),
    }


def _prepare_config_file(
    target_dir: str,
    filename: str,
    source_path: str,
    template_path: str,
    fallback: dict,
    migrate_existing: bool,
) -> str:
    os.makedirs(target_dir, exist_ok=True)
    target_path = os.path.abspath(os.path.join(target_dir, filename))

    if migrate_existing and source_path and os.path.exists(source_path):
        try:
            if not _is_same_path(source_path, target_path):
                shutil.copy2(source_path, target_path)
            elif not os.path.exists(target_path):
                shutil.copy2(source_path, target_path)
        except Exception:
            pass

    if not os.path.exists(target_path):
        _create_config_from_template(target_path, template_path, fallback)

    return target_path


def set_app_config_dir(new_dir: str, migrate_existing: bool = True) -> dict:
    global APP_CONFIG_DIR, APP_CONFIG_DIR_SOURCE

    info = get_config_directory_info()
    if info.get("source") == "env":
        raise RuntimeError("当前配置目录由环境变量 ULTIMATE_CONFIG_DIR 控制，无法在页面中修改")

    target_dir = _expand_path(new_dir)
    if not str(target_dir or "").strip():
        raise ValueError("配置目录不能为空")

    previous_selected_dir = os.path.abspath(APP_CONFIG_DIR)

    next_server_path = _prepare_config_file(
        target_dir,
        "server_config.json",
        SERVER_CONFIG_PATH,
        SERVER_CONFIG_TEMPLATE_PATH,
        DEFAULT_SERVER_CONFIG,
        migrate_existing,
    )
    next_third_path = _prepare_config_file(
        target_dir,
        "third_party_config.json",
        THIRD_PARTY_CONFIG_PATH,
        THIRD_PARTY_CONFIG_TEMPLATE_PATH,
        DEFAULT_THIRD_PARTY_CONFIG,
        migrate_existing,
    )

    if _is_same_path(target_dir, DEFAULT_APP_CONFIG_DIR):
        _clear_persisted_config_dir()
        APP_CONFIG_DIR_SOURCE = "default"
    else:
        _write_persisted_config_dir(target_dir)
        APP_CONFIG_DIR_SOURCE = "persisted"

    APP_CONFIG_DIR = os.path.abspath(target_dir)
    changed = not _is_same_path(previous_selected_dir, APP_CONFIG_DIR)
    runtime_config_dir = os.path.abspath(os.path.dirname(SERVER_CONFIG_PATH))

    return {
        "changed": changed,
        "runtime_config_dir": runtime_config_dir,
        "selected_config_dir": APP_CONFIG_DIR,
        "default_config_dir": os.path.abspath(DEFAULT_APP_CONFIG_DIR),
        "source": APP_CONFIG_DIR_SOURCE,
        "override_file_path": os.path.abspath(CONFIG_DIR_OVERRIDE_FILE),
        "next_server_config_path": next_server_path,
        "next_third_party_config_path": next_third_path,
        "requires_restart": not _is_same_path(runtime_config_dir, APP_CONFIG_DIR),
    }

