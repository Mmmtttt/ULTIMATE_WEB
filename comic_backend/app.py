import atexit
import os
import secrets
import sys
import threading
import uuid
from datetime import datetime, timezone

# Ultimate Web - Mmmtttt

from flask import Flask, make_response, send_from_directory, g, request, session, jsonify
from flask_cors import CORS
from werkzeug.serving import WSGIRequestHandler

from api import register_blueprints
from api.v1.auth import is_authenticated
from application.list_app_service import ListAppService
from core.constants import (
    CACHE_MAX_AGE,
    CACHE_ROOT_DIR,
    COMIC_DIR,
    COVER_DIR,
    DATA_DIR,
    SERVER_CONFIG_PATH,
    STATIC_DIR,
    VIDEO_DIR,
    ensure_storage_layout,
)
from core.config_paths import load_server_config, resolve_auth_enabled, resolve_auth_password
from core.storage_layout import (
    SPACE_MODE_NORMAL,
    SPACE_MODE_PRIVATE,
    set_current_space_mode,
    get_data_dir,
    get_static_dir,
    get_cover_dir,
    get_cache_root_dir,
    get_comic_dir,
    get_video_dir,
    get_recommendation_cache_dir,
)
from core.ssl_cert import get_ssl_context_tuple
from infrastructure.archive import ensure_rar_backend_configured, probe_7z_encryption_capability
from infrastructure.backup_manager import init_backup_system, shutdown_backup_system
from infrastructure.logger import app_logger, access_logger, configure_debug_mode
from infrastructure.performance.timing import request_elapsed_ms, start_request_timer
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.repositories.tag_repository_impl import TagJsonRepository
from infrastructure.persistence.repositories.config_repository_impl import ConfigJsonRepository


SERVER_CONFIG = load_server_config(SERVER_CONFIG_PATH)
# Both spaces must verify the same tokens, but separate installations must not.
_RUNTIME_SECRET = secrets.token_hex(32)


class _QuietHealthRequestHandler(WSGIRequestHandler):
    """Keep launcher health probes out of the development server console."""

    def log_request(self, code="-", size="-"):
        path = str(getattr(self, "path", "")).split("?", 1)[0]
        if path == "/health":
            return
        super().log_request(code, size)


def _write_runtime_boot_log(message: str) -> None:
    """Write startup/runtime diagnostics to the packaged bootstrap log when configured."""
    log_path = str(os.environ.get("ULTIMATE_PROTOCOL_BOOT_LOG", "") or "").strip()
    if not log_path:
        return
    try:
        with open(log_path, "a", encoding="utf-8") as fp:
            fp.write(f"{datetime.now(timezone.utc).isoformat()} {message}\n")
    except Exception:
        pass

try:
    env_debug = os.environ.get("BACKEND_DEBUG")
    if env_debug is not None:
        configure_debug_mode(str(env_debug).strip().lower() in {"1", "true", "yes", "on"})
    else:
        configure_debug_mode(ConfigJsonRepository().get().debug_mode)
except Exception as exc:
    app_logger.warning("读取日志模式配置失败，使用默认日志模式: %s", exc)


def _as_bool(value, default=False):
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _is_android_runtime() -> bool:
    runtime_profile = str(os.environ.get("BACKEND_RUNTIME_PROFILE", "")).strip().lower()
    android_files_dir = str(os.environ.get("ANDROID_APP_FILES_DIR", "")).strip()
    return runtime_profile == "android" or bool(android_files_dir)


# ========== Auth 配置 ==========

def _resolve_auth_enabled() -> bool:
    return resolve_auth_enabled(SERVER_CONFIG)


def _resolve_auth_password() -> str:
    return resolve_auth_password(SERVER_CONFIG)


def _resolve_private_port() -> int:
    env_port = str(os.environ.get("BACKEND_PRIVATE_PORT", "")).strip()
    if env_port:
        try:
            return int(env_port)
        except Exception:
            pass
    return int(SERVER_CONFIG.get("auth", {}).get("private_port", 5000))


def _resolve_normal_port() -> int:
    env_port = str(os.environ.get("BACKEND_NORMAL_PORT", "")).strip()
    if env_port:
        try:
            return int(env_port)
        except Exception:
            pass
    return int(SERVER_CONFIG.get("auth", {}).get("normal_port", 5001))


def _resolve_secret_key() -> str:
    env_key = str(os.environ.get("BACKEND_SECRET_KEY", "")).strip()
    if env_key:
        return env_key
    cfg_key = str(SERVER_CONFIG.get("auth", {}).get("secret_key", "") or "").strip()
    if cfg_key and cfg_key != "ultimate-web-default-secret-key-change-me":
        return cfg_key
    return _RUNTIME_SECRET


def _is_sync_request_allowed_without_session(path: str) -> bool:
    """Server-to-server sync requests authenticate with pairing tokens, not browser sessions."""
    normalized_path = str(path or "").strip()
    if normalized_path == "/api/v1/sync/pairing/claim":
        return True

    token = str(request.headers.get("X-Sync-Token", "") or "").strip()
    if not token:
        return False

    token_authenticated_paths = {
        "/api/v1/sync/directional/inventory",
        "/api/v1/sync/directional/assets/inventory",
        "/api/v1/sync/directional/assets/apply",
        "/api/v1/sync/directional/assets/delta/download",
        "/api/v1/sync/directional/estimate",
        "/api/v1/sync/directional/delta",
        "/api/v1/sync/directional/apply",
        "/api/v1/sync/list-scope/options",
        "/api/v1/sync/list-scope/delta",
    }
    return normalized_path in token_authenticated_paths


# ========== 后端 host/ssl 配置 ==========

def _resolve_backend_host():
    env_host = str(os.environ.get("BACKEND_HOST", "")).strip()
    if env_host:
        return env_host
    return SERVER_CONFIG.get("backend", {}).get("host", "0.0.0.0")


def _resolve_backend_port():
    """auth 未启用时的默认端口"""
    env_port = str(os.environ.get("BACKEND_PORT", "")).strip()
    if env_port:
        try:
            return int(env_port)
        except Exception:
            pass
    return int(SERVER_CONFIG.get("backend", {}).get("port", 5035))


def _resolve_backend_debug():
    env_debug = os.environ.get("BACKEND_DEBUG")
    if env_debug is not None:
        return _as_bool(env_debug, default=False)
    return not getattr(sys, "frozen", False)


def _resolve_backend_serve_frontend_enabled() -> bool:
    env_enabled = os.environ.get("BACKEND_SERVE_FRONTEND")
    if env_enabled is not None:
        return _as_bool(env_enabled, default=True)
    return True


def _resolve_ssl_enabled() -> bool:
    env_ssl = os.environ.get("BACKEND_SSL_ENABLED")
    if env_ssl is not None:
        return _as_bool(env_ssl, default=False)
    if _is_android_runtime():
        return False
    config_val = SERVER_CONFIG.get("backend", {}).get("ssl_enabled")
    if config_val is None:
        return not _is_android_runtime()
    return _as_bool(config_val, default=not _is_android_runtime())


def _resolve_ssl_auto_generate() -> bool:
    env_auto = os.environ.get("BACKEND_SSL_AUTO_GENERATE")
    if env_auto is not None:
        return _as_bool(env_auto, default=True)
    return _as_bool(
        SERVER_CONFIG.get("backend", {}).get("ssl_auto_generate", True),
        default=True,
    )


def _resolve_ssl_cert_path() -> str:
    env_cert = str(os.environ.get("BACKEND_SSL_CERT_PATH", "")).strip()
    if env_cert:
        return os.path.abspath(os.path.expanduser(env_cert))
    config_cert = str(SERVER_CONFIG.get("backend", {}).get("ssl_cert_path", "")).strip()
    if config_cert:
        return os.path.abspath(os.path.expanduser(config_cert))
    return ""


def _resolve_ssl_key_path() -> str:
    env_key = str(os.environ.get("BACKEND_SSL_KEY_PATH", "")).strip()
    if env_key:
        return os.path.abspath(os.path.expanduser(env_key))
    config_key = str(SERVER_CONFIG.get("backend", {}).get("ssl_key_path", "")).strip()
    if config_key:
        return os.path.abspath(os.path.expanduser(config_key))
    return ""


def _resolve_ssl_context():
    if not _resolve_ssl_enabled():
        return None
    cert_path = _resolve_ssl_cert_path()
    key_path = _resolve_ssl_key_path()
    auto_generate = _resolve_ssl_auto_generate()
    try:
        result = get_ssl_context_tuple(
            cert_path=cert_path or None,
            key_path=key_path or None,
            auto_generate=auto_generate,
        )
        if result:
            app_logger.info(
                f"SSL enabled: cert={result[0]}, key={result[1]}"
            )
            return result
        app_logger.warning("SSL enabled but certificate unavailable, falling back to HTTP")
    except Exception as e:
        app_logger.warning(f"SSL setup failed, falling back to HTTP: {e}")
    return None


HOST = _resolve_backend_host()
DEBUG = _resolve_backend_debug()


# ========== App 工厂函数 ==========

def resolve_frontend_dist_dir() -> str:
    env_path = str(os.environ.get("FRONTEND_DIST_DIR", "")).strip()
    if env_path and os.path.isdir(env_path):
        return os.path.abspath(env_path)

    project_dist = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "comic_frontend", "dist")
    )
    if os.path.isdir(project_dist):
        return project_dist

    bundled_dist = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "frontend_dist")
    )
    if os.path.isdir(bundled_dist):
        return bundled_dist

    adjacent = os.path.abspath(os.path.join(os.getcwd(), "frontend_dist"))
    if os.path.isdir(adjacent):
        return adjacent
    return ""


FRONTEND_DIST_DIR = resolve_frontend_dist_dir()
BACKEND_SERVE_FRONTEND = _resolve_backend_serve_frontend_enabled()
FRONTEND_ENABLED = bool(BACKEND_SERVE_FRONTEND and FRONTEND_DIST_DIR and os.path.isdir(FRONTEND_DIST_DIR))


def _apply_static_asset_cache_headers(response):
    version = str(request.args.get("v", "") or "").strip()
    if version:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = f"public, max-age={CACHE_MAX_AGE}"
    return response


def _detect_image_content_type(path: str, fallback: str = "application/octet-stream") -> str:
    """Use the file signature when a provider used a misleading extension."""
    try:
        with open(path, "rb") as asset:
            header = asset.read(16)
    except OSError:
        return fallback

    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"BM"):
        return "image/bmp"
    return fallback


def success_response(data=None):
    return {
        "code": 200,
        "msg": "success",
        "data": data
    }


def create_app(space_mode: str = SPACE_MODE_NORMAL, require_auth: bool = False) -> Flask:
    """
    创建一个 Flask app 实例

    Args:
        space_mode: 空间模式 - normal 或 private
        require_auth: 是否需要密码认证才能访问
    """
    # 设置当前线程的空间模式（用于初始化阶段）
    set_current_space_mode(space_mode)

    # 确保该空间的目录结构存在
    ensure_storage_layout(space_mode)

    app = Flask(__name__)
    app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 300
    app.config['SECRET_KEY'] = _resolve_secret_key()
    app.config['SPACE_MODE'] = space_mode
    app.config['REQUIRE_AUTH'] = require_auth
    # Ports do not isolate browser cookies. Keep normal/private sessions separate
    # so a previous normal login cannot authenticate the private bootstrap app.
    app.config['SESSION_COOKIE_NAME'] = f'ultimate_web_{space_mode}_session'

    CORS(app, supports_credentials=True)

    # 注册蓝图
    register_blueprints(app)

    # 静态文件目录 - 动态获取
    app.static_folder = get_static_dir(space_mode)

    # before_request: 设置当前线程的空间模式 + 认证检查
    @app.before_request
    def set_space_mode_on_request():
        start_request_timer()
        g.request_id = uuid.uuid4().hex[:12]
        set_current_space_mode(space_mode)
        g.space_mode = space_mode

        # CORS preflight requests intentionally do not carry session cookies.
        # Let Flask-CORS answer them before the normal-space auth guard runs.
        if request.method == 'OPTIONS':
            message = (
                "cors preflight allowed "
                f"space={space_mode!r} path={request.path!r} "
                f"origin={request.headers.get('Origin')!r} "
                f"requested_method={request.headers.get('Access-Control-Request-Method')!r} "
                f"requested_headers={request.headers.get('Access-Control-Request-Headers')!r}"
            )
            app_logger.info(message)
            _write_runtime_boot_log(message)
            return

        # 认证检查（仅 normal 空间需要）
        if require_auth:
            # 白名单：认证接口和健康检查不需要正常空间登录。
            path = request.path
            public_paths = (
                '/api/v1/auth/login',
                '/api/v1/auth/status',
                '/api/v1/auth/logout',
                '/health',
            )
            if path in public_paths:
                return
            if _is_sync_request_allowed_without_session(path):
                return
            if not is_authenticated():
                message = (
                    "auth rejected "
                    f"space={space_mode!r} path={request.path!r} "
                    f"remote={request.remote_addr!r} "
                    f"session_cookie={app.config.get('SESSION_COOKIE_NAME')!r}"
                )
                app_logger.warning(message)
                _write_runtime_boot_log(message)
                return jsonify({
                    "code": 401,
                    "msg": "Authentication required",
                    "data": {"authenticated": False, "mode": "private"}
                }), 401

    @app.after_request
    def add_performance_headers(response):
        elapsed_ms = request_elapsed_ms()
        if elapsed_ms is not None:
            response.headers["X-Ultimate-Elapsed-Ms"] = f"{elapsed_ms:.3f}"
            response.headers["Server-Timing"] = f"app;dur={elapsed_ms:.3f}"
            log_message = (
                "request_id=%s method=%s path=%s status=%s elapsed_ms=%.3f"
                % (getattr(g, "request_id", "-"), request.method, request.path, response.status_code, elapsed_ms)
            )
            if response.status_code >= 400:
                access_logger.warning(log_message)
            else:
                access_logger.debug(log_message)
        return response

    # ========== 路由 ==========

    @app.route('/')
    def index():
        if FRONTEND_ENABLED:
            return send_from_directory(FRONTEND_DIST_DIR, "index.html")
        return f"Comic Backend API ({space_mode})"

    @app.route('/health')
    def health():
        return success_response({"status": "ok", "mode": space_mode})

    @app.route('/<path:path>')
    def frontend_fallback(path):
        if not FRONTEND_ENABLED:
            return make_response("Not Found", 404)

        normalized = str(path or "").lstrip("/")
        if not normalized:
            return send_from_directory(FRONTEND_DIST_DIR, "index.html")

        reserved_prefixes = ("api/", "static/", "media/")
        if normalized.startswith(reserved_prefixes) or normalized in ("api", "static", "media", "health"):
            return make_response("Not Found", 404)

        candidate = os.path.abspath(os.path.join(FRONTEND_DIST_DIR, normalized))
        frontend_root = os.path.abspath(FRONTEND_DIST_DIR)
        try:
            if os.path.commonpath([frontend_root, candidate]) != frontend_root:
                return make_response("Not Found", 404)
        except Exception:
            return make_response("Not Found", 404)

        if os.path.isfile(candidate):
            return send_from_directory(FRONTEND_DIST_DIR, normalized)
        return send_from_directory(FRONTEND_DIST_DIR, "index.html")

    @app.route('/static/cover/<path:filename>')
    def serve_cover(filename):
        cover_dir = get_cover_dir(space_mode)
        target_path = os.path.abspath(os.path.join(cover_dir, str(filename).replace('/', os.sep)))
        try:
            is_in_root = os.path.commonpath([os.path.abspath(cover_dir), target_path]) == os.path.abspath(cover_dir)
        except Exception:
            is_in_root = False
        try:
            exists = os.path.exists(target_path)
            is_file = os.path.isfile(target_path)
            size = os.path.getsize(target_path) if is_file else 0
            stat_error = ""
        except OSError as exc:
            exists = False
            is_file = False
            size = 0
            stat_error = repr(exc)
        app_logger.debug(
            "[cover-debug] serve request filename=%r root=%r target=%r in_root=%s exists=%s is_file=%s size=%s suffix=%r stat_error=%r",
            filename,
            cover_dir,
            target_path,
            is_in_root,
            exists,
            is_file,
            size,
            os.path.splitext(target_path)[1].lower(),
            stat_error,
        )
        if not is_in_root or not is_file:
            app_logger.warning(
                "[cover-debug] cover unavailable filename=%r target=%r in_root=%s exists=%s is_file=%s",
                filename,
                target_path,
                is_in_root,
                exists,
                is_file,
            )
        response = make_response(send_from_directory(cover_dir, filename))
        extension_content_type = response.content_type or 'application/octet-stream'
        detected_content_type = _detect_image_content_type(target_path, extension_content_type)
        app_logger.debug(
            "[cover-debug] serve response filename=%r status=%s content_type=%r detected_content_type=%r content_length=%r",
            filename,
            response.status_code,
            response.content_type,
            detected_content_type,
            response.content_length,
        )
        response.headers['Content-Type'] = detected_content_type
        _apply_static_asset_cache_headers(response)
        return response

    @app.route('/static/cover/<platform>/author_cache/<filename>')
    def serve_author_cover(platform, filename):
        platform_key = str(platform or "").strip().upper()
        if not platform_key:
            return make_response("Not Found", 404)
        cache_dir = os.path.join(get_cache_root_dir(space_mode), "author_cover", platform_key)
        response = make_response(send_from_directory(cache_dir, filename))
        if filename.endswith('.jpg') or filename.endswith('.jpeg'):
            response.headers['Content-Type'] = 'image/jpeg'
        elif filename.endswith('.png'):
            response.headers['Content-Type'] = 'image/png'
        _apply_static_asset_cache_headers(response)
        return response

    @app.route('/media/<path:filename>')
    def serve_media(filename):
        data_dir = get_data_dir(space_mode)
        recommendation_cache_dir = get_recommendation_cache_dir(space_mode)
        video_dir = get_video_dir(space_mode)
        comic_dir = get_comic_dir(space_mode)

        relative_path = str(filename or "").replace("\\", "/").lstrip("/")
        if not relative_path:
            return make_response("Not Found", 404)

        allowed_prefixes = []
        for root_dir in (recommendation_cache_dir, video_dir, comic_dir):
            rel_dir = os.path.relpath(os.path.abspath(root_dir), os.path.abspath(data_dir)).replace("\\", "/").strip("/")
            if rel_dir and rel_dir != ".":
                allowed_prefixes.append(rel_dir)

        if not any(relative_path == prefix or relative_path.startswith(f"{prefix}/") for prefix in allowed_prefixes):
            return make_response("Not Found", 404)

        target_path = os.path.abspath(os.path.join(data_dir, relative_path.replace("/", os.sep)))
        data_root = os.path.abspath(data_dir)
        try:
            if os.path.commonpath([data_root, target_path]) != data_root:
                return make_response("Not Found", 404)
        except Exception:
            return make_response("Not Found", 404)

        if not os.path.isfile(target_path):
            return make_response("Not Found", 404)

        response = make_response(send_from_directory(data_dir, relative_path))
        lowered = relative_path.lower()
        if lowered.endswith(".m3u8"):
            response.headers["Content-Type"] = "application/vnd.apple.mpegurl"
        elif lowered.endswith(".ts"):
            response.headers["Content-Type"] = "video/mp2t"
        elif lowered.endswith(".mp4"):
            response.headers["Content-Type"] = "video/mp4"
        elif lowered.endswith(".webm"):
            response.headers["Content-Type"] = "video/webm"
        elif lowered.endswith(".jpg") or lowered.endswith(".jpeg"):
            response.headers["Content-Type"] = "image/jpeg"
        elif lowered.endswith(".png"):
            response.headers["Content-Type"] = "image/png"
        elif lowered.endswith(".webp"):
            response.headers["Content-Type"] = "image/webp"
        if lowered.endswith((".jpg", ".jpeg", ".png", ".webp")):
            _apply_static_asset_cache_headers(response)
        return response

    return app


# ========== 单 app 兼容（旧模式）==========
# 保留全局 app 变量，供外部模块引用（向后兼容）
app = create_app(space_mode=SPACE_MODE_NORMAL, require_auth=_resolve_auth_enabled())


# ========== 初始化函数 ==========

def init_default_data_for_mode(mode: str):
    try:
        set_current_space_mode(mode)
        list_service = ListAppService()
        list_service.ensure_default_list()
        app_logger.info(f"Default list initialized for {mode} mode")
    except Exception as e:
        app_logger.error(f"Failed to initialize default list for {mode} mode: {e}")


def init_backup_for_mode(mode: str):
    """Initialize backup scheduler for a space mode."""
    try:
        set_current_space_mode(mode)
        init_backup_system()
        app_logger.info(f"Backup scheduler initialized for {mode} mode")
    except Exception as e:
        app_logger.error(f"Failed to initialize backup for {mode} mode: {e}")


def init_temp_file_cleanup_for_mode(mode: str):
    try:
        set_current_space_mode(mode)
        cleaned = JsonStorage().cleanup_stale_meta_temp_files()
        if cleaned > 0:
            app_logger.info(f"Cleaned {cleaned} stale .tmp files for {mode} mode")
    except Exception as e:
        app_logger.warning(f"Failed to clean .tmp files for {mode} mode: {e}")


def init_progress_maintenance_for_mode(mode: str):
    """Finish unfinished delete/clamp progress maintenance after a restart."""
    try:
        set_current_space_mode(mode)
        from infrastructure.persistence.progress_maintenance import reconcile_progress_maintenance

        summary = reconcile_progress_maintenance()
        if summary.get("completed") or summary.get("discarded") or summary.get("remaining"):
            app_logger.info(f"Progress maintenance reconciled for {mode} mode: {summary}")
    except Exception as e:
        app_logger.warning(f"Failed to reconcile progress maintenance for {mode} mode: {e}")


def init_download_auto_import_for_mode(mode: str):
    """启动下载完成自动导入后台服务（仅当第三方插件启用时）"""
    try:
        from core.runtime_profile import is_third_party_enabled

        if not is_third_party_enabled():
            return
        from application.download_auto_import_service import get_download_auto_import_service

        service = get_download_auto_import_service(space_mode=mode)
        service.start()
        app_logger.info(f"Download auto-import service initialized for {mode} mode")
    except Exception as e:
        app_logger.error(f"Failed to initialize download auto-import for {mode} mode: {e}")


def init_tag_schema_for_mode(mode: str):
    try:
        set_current_space_mode(mode)
        result = TagJsonRepository().ensure_content_type_schema()
        updated_count = int((result or {}).get("updated_count", 0))
        if updated_count > 0:
            app_logger.info(f"Tag schema normalized for {mode} mode: {updated_count} tags updated")
    except Exception as e:
        app_logger.warning(f"Failed to normalize tag schema for {mode} mode: {e}")


def run_common_init():
    """运行两个空间都需要的公共初始化（只运行一次）"""
    ensure_rar_backend_configured(logger=app_logger, force=True)
    sevenzip_capability = probe_7z_encryption_capability()
    app_logger.info(
        "7z encrypted archive capability: "
        f"enabled={bool(sevenzip_capability.get('enabled', False))} "
        f"py7zr_installed={bool(sevenzip_capability.get('py7zr_installed', False))} "
        f"py7zr_version={sevenzip_capability.get('py7zr_version', '') or '<unknown>'} "
        f"cryptodome_installed={bool(sevenzip_capability.get('cryptodome_installed', False))}"
    )
    if not bool(sevenzip_capability.get("enabled", False)):
        app_logger.warning(
            "7z encrypted archive capability unavailable: "
            f"{sevenzip_capability.get('error', '') or 'unknown error'}"
        )

    # 注册退出时的清理
    atexit.register(shutdown_backup_system)


def run_space_init(mode: str):
    """运行单个空间的初始化"""
    init_temp_file_cleanup_for_mode(mode)
    init_progress_maintenance_for_mode(mode)
    init_tag_schema_for_mode(mode)
    init_default_data_for_mode(mode)
    init_backup_for_mode(mode)
    init_download_auto_import_for_mode(mode)


# ========== 启动函数 ==========

def _run_app_in_thread(app_instance, port: int, ssl_context):
    """在当前线程运行 app（用于子线程）"""
    protocol = "https" if ssl_context else "http"
    mode = app_instance.config.get('SPACE_MODE', 'unknown')
    message = (
        f"space listener starting mode={mode!r} protocol={protocol!r} "
        f"host={HOST!r} port={port} "
        f"require_auth={bool(app_instance.config.get('REQUIRE_AUTH'))} "
        f"session_cookie={app_instance.config.get('SESSION_COOKIE_NAME')!r}"
    )
    app_logger.info(message)
    _write_runtime_boot_log(message)
    try:
        app_instance.run(
            host=HOST,
            port=port,
            debug=False,
            use_reloader=False,
            threaded=True,
            ssl_context=ssl_context,
            request_handler=_QuietHealthRequestHandler,
        )
    except BaseException as exc:
        message = f"space listener stopped mode={mode!r} port={port} error={exc!r}"
        app_logger.exception(message)
        _write_runtime_boot_log(message)
        raise


def run_backend_server(host=None, port=None, debug=None):
    """
    启动后端服务

    - 如果 auth 未启用：启动单个 normal 模式的 app（兼容旧行为）
    - 如果 auth 已启用：启动两个 app，private 端口和 normal 端口
    """
    global HOST, DEBUG
    resolved_host = str(host or HOST).strip() or HOST
    try:
        resolved_port = int(port if port is not None else _resolve_backend_port())
    except Exception:
        resolved_port = _resolve_backend_port()
    resolved_debug = DEBUG if debug is None else bool(debug)

    HOST = resolved_host
    DEBUG = resolved_debug

    ssl_context = _resolve_ssl_context()
    protocol = "https" if ssl_context else "http"

    run_common_init()

    auth_enabled = _resolve_auth_enabled()
    password = _resolve_auth_password()
    app_logger.info(
        "Backend auth startup: enabled=%s password_configured=%s private_port=%s normal_port=%s",
        auth_enabled,
        bool(password),
        _resolve_private_port(),
        _resolve_normal_port(),
    )

    if not auth_enabled:
        # 旧模式：单 app 启动
        run_space_init(SPACE_MODE_NORMAL)
        _write_runtime_boot_log(
            f"single-space listener mode='normal' protocol={protocol!r} "
            f"host={resolved_host!r} port={resolved_port}"
        )
        app_logger.info(f"Starting backend service at {protocol}://{resolved_host}:{resolved_port}")
        app.run(
            host=resolved_host,
            port=resolved_port,
            debug=resolved_debug,
            use_reloader=False,
            threaded=True,
            ssl_context=ssl_context,
            request_handler=_QuietHealthRequestHandler,
        )
        return

    # 双空间模式
    private_port = _resolve_private_port()
    normal_port = _resolve_normal_port()

    # 创建两个 app 实例
    private_app = create_app(space_mode=SPACE_MODE_PRIVATE, require_auth=False)
    normal_app = create_app(space_mode=SPACE_MODE_NORMAL, require_auth=True)

    # 初始化两个空间
    run_space_init(SPACE_MODE_PRIVATE)
    run_space_init(SPACE_MODE_NORMAL)

    app_logger.info("=" * 60)
    app_logger.info(f"Auth enabled - dual space mode")
    app_logger.info(f"  Private mode: {protocol}://{resolved_host}:{private_port} (no auth required)")
    app_logger.info(f"  Normal mode:  {protocol}://{resolved_host}:{normal_port} (auth required)")
    app_logger.info("=" * 60)

    # 在子线程启动 private app
    private_thread = threading.Thread(
        target=_run_app_in_thread,
        args=(private_app, private_port, ssl_context),
        daemon=True,
        name="private-backend",
    )
    private_thread.start()
    _write_runtime_boot_log(
        f"space listener thread started mode='private' port={private_port} "
        f"alive={private_thread.is_alive()}"
    )

    # 在主线程运行 normal app
    _run_app_in_thread(normal_app, normal_port, ssl_context)


if __name__ == '__main__':
    run_backend_server()
