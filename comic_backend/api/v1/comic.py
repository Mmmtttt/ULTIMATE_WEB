from flask import Blueprint, Response, request, jsonify, send_file, stream_with_context
from application.comic_app_service import ComicAppService
from application.database_organize_service import DatabaseOrganizeService
from application.local_comic_import_service import local_comic_import_service
from application.persisted_content_metadata import build_persisted_annotation, normalize_data_relative_path
from application.recommendation_app_service import RecommendationAppService
from application.softref_comic_reader import (
    SoftRefPasswordRequiredError,
    SoftRefSourceMissingError,
)
from application.softref_reader_protocol import require_softref_reader
from infrastructure.common.result import ServiceResult
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.repositories import JsonDocumentRepository
from infrastructure.recommendation_cache_manager import recommendation_cache_manager
from utils.file_parser import file_parser
from utils.image_handler import image_handler
from core.constants import (
    CACHE_MAX_AGE,
    COMIC_DIR,
    COVER_DIR,
    JSON_FILE,
    PICTURES_DIR,
    RECOMMENDATION_JSON_FILE,
    SUPPORTED_FORMATS,
    TAGS_JSON_FILE,
)
from core.utils import get_preview_pages, normalize_total_page
from protocol.compatibility import get_query_status_for_adapter_name
from protocol.gateway import get_protocol_gateway
from protocol.host_service import get_protocol_host_service
from protocol.presentation import annotate_items, annotate_item
from .runtime_guard import require_normal_space, require_third_party
from application.teledrive_app_service import (
    TeleDriveBridgeError,
    get_teledrive_app_service,
)
import os
import time
import requests
from urllib.parse import quote, urlparse

comic_bp = Blueprint('comic', __name__)
comic_service = ComicAppService()
recommendation_service = RecommendationAppService()
database_organize_service = DatabaseOrganizeService(comic_service)
softref_comic_reader = require_softref_reader("comic")


def _get_teledrive_comic_pages(comic_id: str):
    try:
        return get_teledrive_app_service().get_teledrive_comic_pages(
            comic_id,
            include_recommendation=False,
        )
    except Exception as exc:
        error_logger.error(f"读取 TeleDrive 漫画页失败: {comic_id}, {exc}")
        return None


def _stream_teledrive_comic_page(comic_id: str, page_num: int):
    service = get_teledrive_app_service()
    upstream = service.proxy_teledrive_comic_page(
        comic_id,
        page_num,
        method=request.method,
        incoming_headers=request.headers,
    )
    headers = service.filter_headers(upstream.headers, service.STREAM_RESPONSE_HEADERS)
    status_code = int(getattr(upstream, "status_code", 200) or 200)
    if request.method == "HEAD":
        service.close_response(upstream)
        return Response(status=status_code, headers=headers)

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=1024 * 256):
                if chunk:
                    yield chunk
        finally:
            service.close_response(upstream)

    return Response(
        stream_with_context(generate()),
        status=status_code,
        headers=headers,
        direct_passthrough=True,
    )


def _find_comic_cover_request_profile(target_url: str):
    parsed = urlparse(str(target_url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return None

    for manifest in get_protocol_gateway().list_manifests(media_type="comic"):
        policy = dict(getattr(manifest, "resource_policy", {}) or {})
        assets = dict(policy.get("assets") or {})
        cover_policy = dict(assets.get("cover") or {})
        for profile in cover_policy.get("request_profiles") or []:
            if not isinstance(profile, dict):
                continue
            hosts = [str(host or "").strip().lower() for host in profile.get("match_hosts", [])]
            host = parsed.hostname.lower()
            if not any(host == allowed or host.endswith(f".{allowed}") for allowed in hosts if allowed):
                continue
            prefixes = [str(prefix or "") for prefix in profile.get("path_prefixes", [])]
            if prefixes and not any(parsed.path.startswith(prefix) for prefix in prefixes):
                continue
            return profile
    return None


@comic_bp.route('/third-party/cover-proxy', methods=['GET', 'HEAD'])
def proxy_third_party_comic_cover():
    target_url = request.args.get("url", "")
    profile = _find_comic_cover_request_profile(target_url)
    if not profile:
        return Response("Unsupported comic cover URL", status=400)

    upstream = None
    try:
        headers = {
            "User-Agent": request.headers.get("User-Agent") or "Mozilla/5.0",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Referer": str(profile.get("referer") or ""),
        }
        upstream = requests.request(
            request.method,
            target_url,
            headers=headers,
            stream=True,
            timeout=(5, 20),
        )
        content_type = str(upstream.headers.get("Content-Type") or "").lower()
        if upstream.status_code != 200 or not content_type.startswith("image/"):
            status_code = upstream.status_code or 502
            upstream.close()
            return Response("Comic cover unavailable", status=status_code)

        def generate():
            try:
                for chunk in upstream.iter_content(chunk_size=65536):
                    if chunk:
                        yield chunk
            finally:
                upstream.close()

        return Response(
            stream_with_context(generate()),
            status=200,
            headers={
                "Content-Type": content_type,
                "Cache-Control": "public, max-age=3600",
            },
        )
    except requests.RequestException as exc:
        error_logger.warning("代理第三方漫画封面失败: %s", exc)
        if upstream is not None:
            upstream.close()
        return Response("Comic cover request failed", status=502)


def success_response(data=None, msg="成功"):
    return jsonify({
        "code": 200,
        "msg": msg,
        "data": data
    })


def error_response(code, msg):
    return jsonify({
        "code": code,
        "msg": msg,
        "data": None
    })


def _parse_bool_arg(name: str, default: bool = False) -> bool:
    raw = str(request.args.get(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _resolve_platform_manifest(platform_name: str, media_type: str = ""):
    gateway = get_protocol_gateway()
    normalized_name = str(platform_name or "").strip()
    normalized_media_type = str(media_type or "").strip().lower()
    if not normalized_name:
        return None

    manifest = gateway.get_manifest_by_lookup(
        normalized_name,
        media_type=normalized_media_type or None,
    )
    if manifest is not None:
        return manifest

    manifest = gateway.get_manifest_by_config_key(normalized_name)
    if manifest is None:
        return None

    if normalized_media_type:
        manifest_media_types = {str(item or "").strip().lower() for item in (manifest.media_types or [])}
        if normalized_media_type not in manifest_media_types:
            return None
    return manifest


def _resolve_manifest_platform_label(manifest) -> str:
    identity = manifest.identity if manifest is not None else {}
    for candidate in (
        identity.get("platform_label"),
        *(manifest.identity_aliases if manifest is not None else []),
        identity.get("host_id_prefix"),
        manifest.config_key if manifest is not None else "",
        manifest.name if manifest is not None else "",
    ):
        normalized = str(candidate or "").strip()
        if normalized:
            return normalized.upper()
    return ""


def _resolve_manifest_host_prefix(manifest) -> str:
    identity = manifest.identity if manifest is not None else {}
    host_prefix = str(identity.get("host_id_prefix") or "").strip().upper()
    if host_prefix:
        return host_prefix
    return _resolve_manifest_platform_label(manifest)


def _resolve_manifest_content_type(manifest) -> str:
    media_types = [str(item or "").strip().lower() for item in (manifest.media_types if manifest else [])]
    if "video" in media_types:
        return "video"
    return "comic"


def _resolve_cover_path_mode(manifest) -> str:
    try:
        cover = (((manifest.presentation or {}).get("media_card") or {}).get("cover") or {})
        return str(cover.get("path_mode") or "").strip().lower() or "local_static"
    except Exception:
        return "local_static"


def _build_prefixed_id(host_prefix: str, original_id: str) -> str:
    normalized_prefix = str(host_prefix or "").strip().upper()
    normalized_original_id = str(original_id or "").strip()
    if not normalized_original_id:
        return normalized_original_id
    if not normalized_prefix:
        return normalized_original_id
    if normalized_original_id.upper().startswith(normalized_prefix):
        return normalized_original_id
    return f"{normalized_prefix}{normalized_original_id}"


def _list_supported_platform_labels(media_type: str = "") -> list:
    gateway = get_protocol_gateway()
    manifests = gateway.list_manifests(media_type=str(media_type or "").strip().lower() or None)
    labels = []
    for manifest in manifests:
        label = _resolve_manifest_platform_label(manifest)
        if label:
            labels.append(label)
    return sorted(set(labels))


def _get_default_platform_name(media_type: str = "comic") -> str:
    manifests = list(
        get_protocol_gateway().list_manifests(
            media_type=str(media_type or "").strip().lower() or None
        )
    )
    if not manifests:
        return ""
    return _resolve_manifest_platform_label(manifests[0])


def _get_comic_document_repository(is_recommendation: bool = False) -> JsonDocumentRepository:
    return JsonDocumentRepository(
        RECOMMENDATION_JSON_FILE if is_recommendation else JSON_FILE,
        "recommendations" if is_recommendation else "comics",
        "total_recommendations" if is_recommendation else "total_comics",
    )


def _get_tag_document_repository() -> JsonDocumentRepository:
    return JsonDocumentRepository(TAGS_JSON_FILE, "tags")


@comic_bp.route('/init', methods=['POST'])
def comic_init():
    try:
        data = request.json
        if not data or 'comic_id' not in data:
            return error_response(400, "缺少参数")
        
        import time
        comic_id = data['comic_id']
        title = data.get('title', f"漫画_{comic_id}")

        document_repo = _get_comic_document_repository(False)
        db_data = document_repo.read_document()
        
        existing_comic = next((c for c in db_data.get('comics', []) if c['id'] == comic_id), None)
        if existing_comic:
            return error_response(400, "漫画已存在")
        
        image_paths = file_parser.parse_comic_images(comic_id)
        if not image_paths:
            return error_response(404, "漫画目录不存在或无有效图片")
        
        cover_path = image_handler.generate_cover(comic_id, image_paths[0])
        
        new_comic = {
            "id": comic_id,
            "title": title,
            "title_jp": "",
            "author": "",
            "desc": "",
            "cover_path": cover_path,
            "total_page": len(image_paths),
            "current_page": 1,
            "score": None,
            "tag_ids": [],
            "list_ids": [],
            "create_time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "last_read_time": time.strftime("%Y-%m-%dT%H:%M:%S")
        }
        
        db_data['comics'].append(new_comic)
        db_data['total_comics'] = len(db_data['comics'])
        db_data['last_updated'] = time.strftime("%Y-%m-%d")
        
        if not document_repo.write_document(db_data):
            return error_response(500, "数据写入失败")
        
        app_logger.info(f"漫画初始化成功: {comic_id}")
        return success_response(new_comic)
    except Exception as e:
        error_logger.error(f"漫画初始化失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/config', methods=['GET'])
@require_normal_space(error_response)
@require_third_party(error_response)
def get_third_party_config():
    try:
        from protocol.config_service import get_plugin_config_service

        return success_response(get_plugin_config_service().build_response())
    except Exception as e:
        error_logger.error(f"获取第三方库配置失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/config', methods=['POST'])
@require_normal_space(error_response)
@require_third_party(error_response)
def save_third_party_config():
    try:
        data = request.json
        if not data:
            return error_response(400, "缺少参数")

        from protocol.config_service import get_plugin_config_service

        result = get_plugin_config_service().save_updates(data)
        app_logger.info(f"保存第三方库配置成功: {result.get('updated_adapters')}")
        return success_response(result)
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"保存第三方库配置失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/extensions/install', methods=['POST'])
@require_normal_space(error_response)
@require_third_party(error_response)
def install_third_party_extension():
    try:
        upload = request.files.get('file')
        if upload is None:
            return error_response(400, "缺少扩展包文件")

        from protocol.extension_service import install_extension_zip

        result = install_extension_zip(upload)
        app_logger.info(f"第三方扩展安装成功: {result.get('plugin_id')}")
        return success_response(result)
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"安装第三方扩展失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/extensions/install-github', methods=['POST'])
@require_normal_space(error_response)
@require_third_party(error_response)
def install_third_party_extension_from_github():
    try:
        data = request.json or {}
        github_url = str(data.get('url') or '').strip()
        if not github_url:
            return error_response(400, "缺少 GitHub 仓库链接")

        from protocol.extension_service import install_extension_from_github

        result = install_extension_from_github(github_url)
        app_logger.info(f"GitHub 第三方扩展安装成功: {result.get('plugin_id')}")
        return success_response(result)
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"从 GitHub 安装第三方扩展失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/extensions/<path:plugin_id>/reinstall', methods=['POST'])
@require_normal_space(error_response)
@require_third_party(error_response)
def reinstall_third_party_extension(plugin_id):
    try:
        from protocol.extension_service import reinstall_saved_extension

        result = reinstall_saved_extension(plugin_id)
        app_logger.info(f"第三方扩展重新安装成功: {result.get('plugin_id')}")
        return success_response(result)
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"重新安装第三方扩展失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/extensions/<path:plugin_id>', methods=['DELETE'])
@require_normal_space(error_response)
@require_third_party(error_response)
def delete_third_party_extension(plugin_id):
    try:
        from protocol.extension_service import delete_extension

        result = delete_extension(plugin_id)
        app_logger.info(f"第三方扩展代码已删除: {result.get('plugin_id')}")
        return success_response(result)
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"删除第三方扩展失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/list', methods=['GET'])
def comic_list():
    try:
        sort_type = request.args.get('sort_type')
        sort_order = request.args.get('sort_order', 'desc')
        min_score = request.args.get('min_score', type=float)
        max_score = request.args.get('max_score', type=float)
        keyword = request.args.get('keyword', '')
        include_tag_ids = request.args.getlist('include_tag_ids')
        exclude_tag_ids = request.args.getlist('exclude_tag_ids')
        authors = request.args.getlist('authors')
        list_ids = request.args.getlist('list_ids')
        unread_only = _parse_bool_arg('unread_only')
        paginate = _parse_bool_arg('paginate')
        summary_only = _parse_bool_arg('summary')
        include_available_authors = _parse_bool_arg('include_available_authors')
        include_storage_usage = _parse_bool_arg('include_storage_usage')
        from application.media_rules import parse_rules
        try:
            rules = parse_rules(request.args.get("rules"))
        except (ValueError, TypeError):
            return error_response(400, "筛选条件无效")
        page = request.args.get('page', default=1, type=int)
        page_size = request.args.get('page_size', default=24, type=int)

        result = comic_service.get_comic_list(
            sort_type,
            sort_order,
            min_score,
            max_score,
            keyword=keyword,
            include_tags=include_tag_ids,
            exclude_tags=exclude_tag_ids,
            authors=authors,
            list_ids=list_ids,
            unread_only=unread_only,
            page=page,
            page_size=page_size,
            paginate=paginate,
            summary_only=summary_only,
            include_available_authors=include_available_authors,
            include_storage_usage=include_storage_usage,
            rules=rules,
        )
        if result.success:
            return success_response(result.data)
        else:
            return error_response(500, result.message)
    except Exception as e:
        error_logger.error(f"获取漫画列表失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/custom-order', methods=['PUT'])
def update_comic_custom_order():
    try:
        data = request.json or {}
        comic_ids = data.get('comic_ids', [])
        result = comic_service.update_custom_order(comic_ids)
        if result.success:
            return success_response(result.data, result.message or "自定义排序已保存")
        return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"保存漫画自定义排序失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/detail', methods=['GET'])
def comic_detail():
    try:
        comic_id = request.args.get('comic_id')
        if not comic_id:
            return error_response(400, "缺少参数")

        include_chapters = str(request.args.get('include_chapters', 'true')).strip().lower() not in {
            '0',
            'false',
            'no',
        }
        result = comic_service.get_comic_detail(comic_id, include_chapters=include_chapters)
        if result.success:
            return success_response(result.data)
        else:
            return error_response(404, result.message)
    except Exception as e:
        error_logger.error(f"获取漫画详情失败: {e}")
        return error_response(500, "服务器内部错误")


def _preview_links(pages, urls):
    result = {"preview_pages": [], "preview_urls": []}
    if not isinstance(urls, list):
        return result
    for index, url in enumerate(urls):
        if not isinstance(url, str) or not url.strip().startswith(("https://", "http://", "/")):
            continue
        page = normalize_total_page(pages[index]) if isinstance(pages, list) and index < len(pages) else 0
        result["preview_pages"].append(page or index + 1)
        result["preview_urls"].append(url.strip())
    return result


def _prepare_search_preview(detail, platform):
    # Only use metadata already available here. Resolving links may require network I/O.
    for key in ("preview_urls", "preview_image_urls", "preview_images", "preview_pages"):
        links = _preview_links(detail.get("preview_pages"), detail.get(key))
        if links["preview_urls"]:
            detail.update(links)
            return

    images = detail.get("image_urls")
    if isinstance(images, list) and images:
        pages = get_preview_pages(len(images))
        links = _preview_links(pages, [images[page - 1] for page in pages])
        if links["preview_urls"]:
            detail.update(links)
            return

    detail["preview_urls"] = []
    manifest = get_protocol_host_service().resolve_comic_adapter_manifest(platform, capability="catalog.detail")
    detail["can_resolve_preview"] = bool(manifest and manifest.has_capability("asset.preview.resolve"))


@comic_bp.route('/third-party/detail', methods=['GET'])
def third_party_comic_detail():
    from protocol.adapter_api import ProtocolAdapterAPI
    from protocol.presentation import annotate_item
    from core.runtime_profile import is_third_party_enabled

    if not is_third_party_enabled():
        return error_response(503, "third-party integration is disabled")

    try:
        comic_id = request.args.get('comic_id')
        platform = request.args.get('platform')

        if not comic_id:
            return error_response(400, "缺少参数")

        if not platform:
            return error_response(400, "缺少 platform 参数")

        adapter_api = ProtocolAdapterAPI()
        app_logger.info(f"第三方漫画详情: comic_id={comic_id}, platform={platform}")
        result = adapter_api.get_album_by_id(comic_id, adapter_name=platform)

        if result:
            albums = result.get('albums') or [result]
            if albums:
                detail = albums[0]
                if isinstance(detail, dict) and detail.get("found") is False:
                    error_logger.warning(f"第三方漫画详情未找到: comic_id={comic_id}, platform={platform}")
                    return error_response(404, "漫画在第三方平台不存在")
                annotated = annotate_item(detail, platform_name=platform, media_type="comic", capability="catalog.detail")
                _prepare_search_preview(annotated, platform)
                return success_response(annotated)
            else:
                error_logger.warning(f"第三方漫画详情返回空 albums: comic_id={comic_id}, platform={platform}")

        return error_response(404, "漫画不存在")
    except RuntimeError as e:
        error_logger.error(f"获取第三方漫画详情失败(配置/运行时): {e}")
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"获取第三方漫画详情失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/preview', methods=['GET'])
@require_third_party(error_response)
def third_party_comic_preview():
    comic_id = request.args.get("comic_id", "").strip()
    platform = request.args.get("platform", "").strip()
    total = request.args.get("total_page", type=int)
    if not comic_id or not platform or not total or total < 1:
        return error_response(400, "请提供漫画 ID、平台和有效页数")

    try:
        pages = get_preview_pages(total)
        urls = get_protocol_host_service().execute_comic_adapter(
            "asset.preview.resolve",
            {"album_id": comic_id, "preview_pages": pages},
            adapter_name=platform,
        )
        return success_response(_preview_links(pages, urls[:len(pages)] if isinstance(urls, list) else []))
    except (ValueError, RuntimeError) as exc:
        return error_response(400, str(exc))
    except Exception as exc:
        error_logger.warning(f"获取第三方漫画预览失败: comic_id={comic_id}, platform={platform}, {exc}")
        return error_response(500, "获取预览图失败")


@comic_bp.route('/images', methods=['GET'])
def comic_images():
    try:
        comic_id = request.args.get('comic_id')
        if not comic_id:
            return error_response(400, "缺少参数")

        teledrive_pages = _get_teledrive_comic_pages(comic_id)
        if teledrive_pages is not None:
            relative_paths = [
                f"/api/v1/comic/image?comic_id={comic_id}&page_num={index + 1}"
                for index in range(len(teledrive_pages))
            ]
            app_logger.info(f"获取 TeleDrive 漫画图片列表成功: {comic_id}, 共 {len(relative_paths)} 张图片")
            return success_response(relative_paths)

        if softref_comic_reader.is_soft_ref_content(comic_id):
            try:
                page_count = softref_comic_reader.get_page_count(comic_id)
                if page_count > 0:
                    # Trigger one real read to surface password challenge early.
                    softref_comic_reader.get_image_stream(comic_id, 1)
            except SoftRefPasswordRequiredError as exc:
                return success_response({
                    "images": [],
                    "password_required": softref_comic_reader.get_password_required_payload(comic_id, exc),
                })
            except SoftRefSourceMissingError as exc:
                return error_response(404, str(exc))
            except ValueError as exc:
                return error_response(404, str(exc))
            relative_paths = [f"/api/v1/comic/image?comic_id={comic_id}&page_num={i+1}" for i in range(page_count)]
            app_logger.info(f"获取软连接漫画图片列表成功: {comic_id}, 共 {len(relative_paths)} 张图片")
            return success_response(relative_paths)
        
        image_paths = file_parser.parse_comic_images(comic_id)
        if not image_paths:
            return error_response(404, "漫画图片不存在")
        
        relative_paths = [f"/api/v1/comic/image?comic_id={comic_id}&page_num={i+1}" for i in range(len(image_paths))]
        app_logger.info(f"获取图片列表成功: {comic_id}, 共 {len(relative_paths)} 张图片")
        return success_response(relative_paths)
    except Exception as e:
        error_logger.error(f"获取图片列表失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/image', methods=['GET'])
def comic_image():
    try:
        comic_id = request.args.get('comic_id')
        page_num = request.args.get('page_num', type=int)
        if not comic_id or not page_num:
            return error_response(400, "缺少参数")

        teledrive_pages = _get_teledrive_comic_pages(comic_id)
        if teledrive_pages is not None:
            try:
                return _stream_teledrive_comic_page(comic_id, page_num)
            except TeleDriveBridgeError as exc:
                return error_response(exc.status_code, str(exc))

        if softref_comic_reader.is_soft_ref_content(comic_id):
            try:
                stream, mimetype = softref_comic_reader.get_image_stream(comic_id, page_num)
            except SoftRefPasswordRequiredError:
                return error_response(428, "该压缩包需要密码，请先在阅读页输入密码")
            except SoftRefSourceMissingError as exc:
                return error_response(404, str(exc))
            except ValueError as exc:
                return error_response(404, str(exc))
            response = send_file(stream, mimetype=mimetype or 'image/jpeg')
            response.headers['Cache-Control'] = f'public, max-age={CACHE_MAX_AGE}'
            return response
        
        image_paths = file_parser.parse_comic_images(comic_id)
        if page_num < 1 or page_num > len(image_paths):
            return error_response(404, "图片不存在")

        image_path = image_paths[page_num - 1]
        if not os.path.isfile(image_path):
            file_parser.clear_image_cache(comic_id)
            image_paths = file_parser.parse_comic_images(comic_id)
            if page_num < 1 or page_num > len(image_paths):
                return error_response(404, "图片不存在")
            image_path = image_paths[page_num - 1]
            if not os.path.isfile(image_path):
                return error_response(404, "图片不存在")

        ext = os.path.splitext(image_path)[1].lstrip('.').lower()
        mimetype = f"image/{ext}" if ext else 'image/jpeg'
        if ext == 'jpg':
            mimetype = 'image/jpeg'
        
        app_logger.info(f"获取图片成功: {comic_id}, 第 {page_num} 页")
        response = send_file(image_path, mimetype=mimetype)
        response.headers['Cache-Control'] = f'public, max-age={CACHE_MAX_AGE}'
        return response
    except Exception as e:
        error_logger.error(f"获取图片失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/softref/password', methods=['POST'])
def comic_softref_set_password():
    try:
        data = request.json or {}
        comic_id = str(data.get('comic_id', '') or '').strip()
        archive_fingerprint = str(data.get('archive_fingerprint', '') or '').strip()
        password = str(data.get('password', '') or '')
        if not comic_id:
            return error_response(400, "缺少参数: comic_id")
        if not archive_fingerprint:
            return error_response(400, "缺少参数: archive_fingerprint")
        if not password:
            return error_response(400, "缺少参数: password")

        result = softref_comic_reader.set_archive_password(
            comic_id=comic_id,
            archive_fingerprint=archive_fingerprint,
            password=password,
        )
        return success_response(result, "密码保存成功")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"保存软连接压缩包密码失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/progress', methods=['PUT'])
def comic_progress():
    try:
        data = request.json
        if not data or 'comic_id' not in data or 'current_page' not in data:
            return error_response(400, "缺少参数")
        
        comic_id = data['comic_id']
        current_page = data['current_page']
        
        result = comic_service.update_progress(comic_id, current_page)
        if result.success:
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"保存阅读进度失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/tags', methods=['GET'])
def get_tags():
    try:
        from application.tag_app_service import TagAppService
        tag_service = TagAppService()
        result = tag_service.get_tag_list()
        
        if result.success:
            app_logger.info(f"获取标签列表成功，共 {len(result.data)} 个标签")
            return success_response(result.data)
        else:
            return error_response(500, result.message)
    except Exception as e:
        error_logger.error(f"获取标签列表失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/score', methods=['PUT'])
def update_score():
    try:
        data = request.json
        if not data or 'comic_id' not in data or 'score' not in data:
            return error_response(400, "缺少参数: comic_id 或 score")
        
        comic_id = data['comic_id']
        score = data['score']
        
        result = comic_service.update_score(comic_id, score)
        if result.success:
            app_logger.info(f"更新评分成功: {comic_id}, 评分: {score}")
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"更新评分失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/tag/bind', methods=['PUT'])
def bind_tags():
    try:
        data = request.json
        if not data or 'comic_id' not in data or 'tag_id_list' not in data:
            return error_response(400, "缺少参数: comic_id 或 tag_id_list")
        
        comic_id = data['comic_id']
        tag_id_list = data['tag_id_list']
        
        result = comic_service.bind_tags(comic_id, tag_id_list)
        if result.success:
            app_logger.info(f"绑定标签成功: {comic_id}, 标签: {tag_id_list}")
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"绑定标签失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/edit', methods=['PUT'])
def edit_comic():
    try:
        data = request.json
        if not data or 'comic_id' not in data:
            return error_response(400, "缺少参数: comic_id")
        
        comic_id = data['comic_id']
        meta = {
            'title': data.get('title'),
            'author': data.get('author'),
            'desc': data.get('desc'),
            'cover_path': data.get('cover_path'),
            # 语义检索元数据：气质梗概（喂向量）与收录速览（喂关键词）
            'vibe': data.get('vibe'),
            'catalog': data.get('catalog'),
        }
        meta = {k: v for k, v in meta.items() if v is not None}
        
        result = comic_service.update_meta(comic_id, meta)
        if result.success:
            if ('vibe' in meta) or ('catalog' in meta):
                try:
                    from application.semantic_search_app_service import get_semantic_search_service

                    get_semantic_search_service().start_rebuild(build_embeddings=True)
                except Exception as rebuild_exc:
                    app_logger.warning(f"元数据变更后触发语义索引重建失败: {rebuild_exc}")
            app_logger.info(f"编辑漫画元数据成功: {comic_id}")
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"编辑漫画元数据失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/search', methods=['GET'])
def search_comics():
    try:
        keyword = request.args.get('keyword')
        if not keyword:
            return error_response(400, "缺少参数: keyword")
        
        result = comic_service.search(keyword)
        if result.success:
            app_logger.info(f"搜索成功: 关键词 '{keyword}', 结果数量: {len(result.data)}")
            return success_response(result.data)
        else:
            return error_response(500, result.message)
    except Exception as e:
        error_logger.error(f"搜索失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/search-third-party', methods=['GET'])
@require_third_party(error_response)
def search_third_party_comics():
    try:
        keyword = request.args.get('keyword')
        platform = request.args.get('platform', 'all')
        page = int(request.args.get('page', 1))
        limit = int(request.args.get('limit', 40))
        
        if not keyword:
            return error_response(400, "缺少参数: keyword")
        
        from protocol.adapter_api import search_albums
        
        available_plugins = []
        platform_lookup = {}
        for manifest in get_protocol_gateway().list_manifests(media_type="comic", capability="catalog.search"):
            config_key = str(manifest.config_key or "").strip()
            if not config_key:
                continue

            platform_label = str((manifest.identity or {}).get("platform_label") or "").strip()
            if not platform_label:
                platform_label = str(
                    (
                        getattr(manifest, "identity_aliases", None)
                        or [str((manifest.identity or {}).get("platform_label") or "").strip(), manifest.name]
                    )[0]
                    or ""
                ).strip()
            if not platform_label:
                continue

            descriptor = {
                "manifest": manifest,
                "adapter_name": config_key,
                "platform_label": platform_label.upper(),
            }
            available_plugins.append(descriptor)
            platform_lookup[descriptor["platform_label"]] = descriptor

        supported_platforms = sorted(platform_lookup.keys())
        if platform == 'all':
            platforms_to_search = available_plugins
            is_multi_platform = False
        elif ',' in platform:
            platform_names = [p.strip().upper() for p in platform.split(',') if p.strip()]
            platforms_to_search = []
            for pname in platform_names:
                descriptor = platform_lookup.get(pname)
                if descriptor is None:
                    return error_response(400, f"不支持的漫画平台: {pname}，支持的平台: {supported_platforms}")
                platforms_to_search.append(descriptor)
            is_multi_platform = True
        else:
            is_multi_platform = False
            descriptor = platform_lookup.get(str(platform or "").strip().upper())
            if descriptor is None:
                return error_response(400, f"不支持的漫画平台: {platform}，支持的平台: {supported_platforms}")
            platforms_to_search = [descriptor]
        
        platform_results = {}
        platform_errors = {}
        all_albums = []
        
        for descriptor in platforms_to_search:
            manifest = descriptor["manifest"]
            plat = descriptor["platform_label"]
            adapter_name = descriptor["adapter_name"]

            credential_status = get_query_status_for_adapter_name(adapter_name)
            if not bool(credential_status.get("configured", False)):
                platform_errors[plat] = str(credential_status.get("message") or f"{plat} 平台未配置查询凭据")
                if not is_multi_platform and platform != 'all':
                    return error_response(400, platform_errors[plat])
                continue

            try:
                result = search_albums(
                    keyword, 
                    page=page, 
                    max_pages=1, 
                    adapter_name=adapter_name, 
                    fast_mode=True
                )
                
                if result and result.get('albums'):
                    albums_with_platform = []
                    for album in annotate_items(
                        result.get('albums', []),
                        plugin_id=manifest.plugin_id,
                        media_type="comic",
                        capability="catalog.search",
                    ):
                        album_with_platform = album.copy()
                        album_with_platform['platform'] = plat
                        album_with_platform['platform_page'] = result.get('page', 1)
                        album_with_platform['platform_total_pages'] = result.get('total_pages')
                        album_with_platform['platform_has_next'] = result.get('has_next', False)
                        cover_url = str(album_with_platform.get("cover_url") or "").strip()
                        cover_profile = _find_comic_cover_request_profile(cover_url)
                        if cover_profile and cover_profile.get("frontend_proxy") is True:
                            album_with_platform["cover_url"] = (
                                "/api/v1/comic/third-party/cover-proxy?url="
                                + quote(cover_url, safe="")
                            )
                        albums_with_platform.append(album_with_platform)
                    
                    platform_results[plat] = {
                        'page': result.get('page', 1),
                        'total_pages': result.get('total_pages'),
                        'has_next': result.get('has_next', False),
                        'albums': albums_with_platform
                    }
                    
                    all_albums.extend(albums_with_platform)
                    
            except RuntimeError as e:
                platform_errors[plat] = str(e)
                error_logger.error(f"搜索平台 {plat} 失败: {e}")
                if not is_multi_platform and platform != 'all':
                    return error_response(400, platform_errors[plat])
            except Exception as e:
                error_logger.error(f"搜索平台 {plat} 失败: {e}")
                platform_errors[plat] = f"{plat} 平台搜索失败"
                if not is_multi_platform and platform != 'all':
                    return error_response(500, platform_errors[plat])
                continue
        
        has_more = any(info.get('has_next', False) for info in platform_results.values())
        
        app_logger.info(f"第三方搜索成功: 关键词 '{keyword}', 平台 {platform}, page {page}, 结果数量: {len(all_albums)}")
        return success_response({
            'results': all_albums,
            'platform_info': platform_results,
            'page': page,
            'limit': limit,
            'has_more': has_more,
            'platform_errors': platform_errors,
        })
        
    except Exception as e:
        error_logger.error(f"第三方搜索失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/third-party/<platform>/health-status', methods=['GET'])
@require_third_party(error_response)
def comic_third_party_health_status(platform):
    try:
        from protocol.host_service import get_protocol_host_service
        host_service = get_protocol_host_service()
        payload = host_service.execute_comic_platform(platform, "health.query.status")
        return success_response(dict(payload or {}))
    except Exception as e:
        error_logger.error(f"检查漫画平台配置状态失败 platform={platform}: {e}")
        return error_response(500, "server error")


@comic_bp.route('/third-party/<platform>/tags', methods=['GET'])
@require_third_party(error_response)
def comic_third_party_tags(platform):
    try:
        keyword = (request.args.get('keyword') or '').strip().lower()
        category_filter = (request.args.get('category') or '').strip().lower()
        from protocol.host_service import get_protocol_host_service
        host_service = get_protocol_host_service()
        payload = host_service.execute_comic_platform(
            platform,
            "taxonomy.tags",
            params={
                "keyword": keyword,
                "category": category_filter,
            },
        )
        return success_response(dict(payload or {}))
    except Exception as e:
        error_logger.error(f"获取漫画平台标签失败 platform={platform}: {e}")
        return error_response(500, "server error")


@comic_bp.route('/third-party/<platform>/search-by-tags', methods=['GET', 'POST'])
@require_third_party(error_response)
def comic_third_party_tag_search(platform):
    try:
        page = request.args.get('page', 1, type=int) or 1
        page = max(page, 1)

        requested_tag_ids = request.args.getlist('tag_ids')
        if not requested_tag_ids:
            csv_tag_ids = (request.args.get('tag_ids') or '').strip()
            if csv_tag_ids:
                requested_tag_ids = [part.strip() for part in csv_tag_ids.split(',') if part.strip()]

        from protocol.host_service import get_protocol_host_service
        host_service = get_protocol_host_service()
        payload = host_service.execute_comic_platform(
            platform,
            "taxonomy.tag_search",
            params={
                "page": page,
                "tag_ids": requested_tag_ids,
            },
        )

        result = dict(payload or {})
        works = result.get('albums') or result.get('videos') or result.get('works') or []
        albums = []

        for work in works:
            album = dict(work or {})
            album['platform'] = platform
            albums.append(
                annotate_item(
                    album,
                    platform_name=platform,
                    media_type="comic",
                    capability="taxonomy.tag_search",
                )
            )

        return success_response({
            "platform": platform,
            "page": result.get('page', page),
            "has_next": result.get('has_next', False),
            "total_pages": result.get('total_pages'),
            "albums": albums,
            "videos": albums,  # 兼容前端 video 字段约定
            "query": result.get('query'),
            "requested_tag_ids": result.get('requested_tag_ids', requested_tag_ids),
            "effective_tag_ids": result.get('effective_tag_ids', []),
            "invalid_tag_ids": result.get('invalid_tag_ids', []),
            "overridden_tag_ids": result.get('overridden_tag_ids', []),
        })
    except ValueError as e:
        error_logger.error(f"漫画平台标签搜索失败(参数) platform={platform}: {e}")
        return error_response(400, str(e))
    except PermissionError as e:
        error_logger.error(f"漫画平台标签搜索失败(鉴权) platform={platform}: {e}")
        return error_response(403, str(e))
    except Exception as e:
        error_logger.error(f"漫画平台标签搜索失败 platform={platform}: {e}")
        return error_response(500, "server error")


@comic_bp.route('/filter', methods=['GET'])
def filter_comics():
    try:
        include_tag_ids = request.args.getlist('include_tag_ids')
        exclude_tag_ids = request.args.getlist('exclude_tag_ids')
        authors = request.args.getlist('authors')
        list_ids = request.args.getlist('list_ids')
        
        if authors or list_ids:
            result = comic_service.filter_multi(
                include_tags=include_tag_ids if include_tag_ids else None,
                exclude_tags=exclude_tag_ids if exclude_tag_ids else None,
                authors=authors if authors else None,
                list_ids=list_ids if list_ids else None
            )
        else:
            result = comic_service.filter_by_tags(include_tag_ids, exclude_tag_ids)
        
        if result.success:
            app_logger.info(f"筛选成功: 包含 {include_tag_ids}, 排除 {exclude_tag_ids}, 作者 {authors}, 清单 {list_ids}, 结果数量: {len(result.data)}")
            return success_response(result.data)
        else:
            return error_response(500, result.message)
    except Exception as e:
        error_logger.error(f"筛选失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/tag/batch-add', methods=['PUT'])
def batch_add_tags():
    try:
        data = request.json
        if not data or 'comic_ids' not in data or 'tag_ids' not in data:
            return error_response(400, "缺少参数: comic_ids 或 tag_ids")
        
        comic_ids = data['comic_ids']
        tag_ids = data['tag_ids']
        
        result = comic_service.batch_add_tags(comic_ids, tag_ids)
        if result.success:
            app_logger.info(f"批量添加标签成功: {len(comic_ids)}个漫画, 标签: {tag_ids}")
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"批量添加标签失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/tag/batch-remove', methods=['PUT'])
def batch_remove_tags():
    try:
        data = request.json
        if not data or 'comic_ids' not in data or 'tag_ids' not in data:
            return error_response(400, "缺少参数: comic_ids 或 tag_ids")
        
        comic_ids = data['comic_ids']
        tag_ids = data['tag_ids']
        
        result = comic_service.batch_remove_tags(comic_ids, tag_ids)
        if result.success:
            app_logger.info(f"批量移除标签成功: {len(comic_ids)}个漫画, 标签: {tag_ids}")
            return success_response(result.data)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"批量移除标签失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/download', methods=['GET'])
def download_comic():
    try:
        comic_id = request.args.get('comic_id')
        if not comic_id:
            return error_response(400, "缺少参数: comic_id")
        
        import zipfile
        import io
        import time
        
        image_paths = file_parser.parse_comic_images(comic_id)
        if not image_paths:
            return error_response(404, "漫画图片不存在")
        
        result = comic_service.get_comic_detail(comic_id)
        if not result.success:
            return error_response(404, result.message)
        
        comic_data = result.data
        comic_title = comic_data.get('title', comic_id)
        safe_title = "".join(c for c in comic_title if c.isalnum() or c in (' ', '-', '_')).strip()
        filename = f"{comic_id}-{safe_title}.zip"
        
        memory_file = io.BytesIO()
        with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zf:
            for i, image_path in enumerate(image_paths, 1):
                if os.path.exists(image_path):
                    ext = os.path.splitext(image_path)[1]
                    arcname = f"{i:04d}{ext}"
                    zf.write(image_path, arcname)
        
        memory_file.seek(0)
        
        app_logger.info(f"下载漫画成功: {comic_id}")
        response = send_file(
            memory_file,
            mimetype='application/zip',
            as_attachment=True,
            download_name=filename
        )
        return response
    except Exception as e:
        error_logger.error(f"下载漫画失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-download', methods=['POST'])
def batch_download_comics():
    try:
        data = request.json
        if not data or 'comic_ids' not in data:
            return error_response(400, "缺少参数: comic_ids")
        
        comic_ids = data['comic_ids']
        if not comic_ids or len(comic_ids) == 0:
            return error_response(400, "漫画ID列表为空")
        
        import zipfile
        import io
        import time
        
        memory_file = io.BytesIO()
        with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zf:
            for comic_id in comic_ids:
                image_paths = file_parser.parse_comic_images(comic_id)
                if not image_paths:
                    continue
                
                result = comic_service.get_comic_detail(comic_id)
                if not result.success:
                    continue
                
                comic_data = result.data
                comic_title = comic_data.get('title', comic_id)
                safe_title = "".join(c for c in comic_title if c.isalnum() or c in (' ', '-', '_')).strip()
                folder_name = f"{comic_id}-{safe_title}"
                
                for i, image_path in enumerate(image_paths, 1):
                    if os.path.exists(image_path):
                        ext = os.path.splitext(image_path)[1]
                        arcname = f"{folder_name}/{i:04d}{ext}"
                        zf.write(image_path, arcname)
        
        memory_file.seek(0)
        
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        filename = f"comics_batch_{timestamp}.zip"
        
        app_logger.info(f"批量下载漫画成功: {len(comic_ids)}个漫画")
        response = send_file(
            memory_file,
            mimetype='application/zip',
            as_attachment=True,
            download_name=filename
        )
        return response
    except Exception as e:
        error_logger.error(f"批量下载漫画失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/upload', methods=['POST'])
def upload_comic():
    try:
        if 'file' not in request.files:
            return error_response(400, "没有上传文件")
        
        file = request.files['file']
        if not file or not file.filename:
            return error_response(400, "文件无效")
        
        if not file.filename.lower().endswith('.zip'):
            return error_response(400, "只支持 .zip 格式")
        
        import zipfile
        import tempfile
        import shutil
        
        document_repo = _get_comic_document_repository(False)
        db_data = document_repo.read_document()
        
        comics = db_data.get('comics', [])
        max_id = 1000000000
        for c in comics:
            try:
                cid = int(c.get('id', '0'))
                if cid >= max_id:
                    max_id = cid + 1
            except:
                pass
        
        comic_id = str(max_id)
        
        filename = file.filename
        title = os.path.splitext(filename)[0]
        
        comic_dir = os.path.join(PICTURES_DIR, comic_id)
        if os.path.exists(comic_dir):
            shutil.rmtree(comic_dir)
        os.makedirs(comic_dir, exist_ok=True)
        
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix='.zip') as tmp_file:
                file.save(tmp_file.name)
                tmp_path = tmp_file.name
            
            image_count = 0
            with zipfile.ZipFile(tmp_path, 'r') as zf:
                for name in zf.namelist():
                    if name.endswith('/'):
                        continue
                    
                    ext = os.path.splitext(name)[1].lower()
                    if ext in SUPPORTED_FORMATS:
                        source = zf.open(name)
                        target_path = os.path.join(comic_dir, os.path.basename(name))
                        with open(target_path, 'wb') as target:
                            shutil.copyfileobj(source, target)
                        source.close()
                        image_count += 1
            
            if image_count == 0:
                shutil.rmtree(comic_dir)
                return error_response(400, "ZIP 文件中没有有效图片")
            
            image_paths = file_parser.parse_comic_images(comic_id)
            cover_path = image_handler.generate_cover(comic_id, image_paths[0])
            
            new_comic = {
                "id": comic_id,
                "title": title,
                "title_jp": "",
                "author": "",
                "desc": "",
                "cover_path": cover_path,
                "total_page": image_count,
                "current_page": 1,
                "score": 8.0,
                "tag_ids": [],
                "list_ids": [],
                "create_time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "last_read_time": time.strftime("%Y-%m-%dT%H:%M:%S")
            }
            
            db_data['comics'].append(new_comic)
            db_data['total_comics'] = len(db_data['comics'])
            db_data['last_updated'] = time.strftime("%Y-%m-%d")
            
            if not document_repo.write_document(db_data):
                shutil.rmtree(comic_dir)
                return error_response(500, "数据写入失败")
            
            app_logger.info(f"上传漫画成功: {comic_id}, 标题: {title}, 页数: {image_count}")
            return success_response(new_comic)
            
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except:
                    pass
                
    except Exception as e:
        error_logger.error(f"上传漫画失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload', methods=['POST'])
def batch_upload_comics():
    try:
        if 'files' not in request.files:
            return error_response(400, "没有上传文件")
        
        files = request.files.getlist('files')
        if not files:
            return error_response(400, "文件列表为空")
        
        import zipfile
        import tempfile
        import shutil
        
        document_repo = _get_comic_document_repository(False)
        db_data = document_repo.read_document()
        
        comics = db_data.get('comics', [])
        max_id = 1000000000
        for c in comics:
            try:
                cid = int(c.get('id', '0'))
                if cid >= max_id:
                    max_id = cid + 1
            except:
                pass
        
        uploaded_comics = []
        
        for file in files:
            if not file or not file.filename:
                continue
            
            if not file.filename.lower().endswith('.zip'):
                continue
            
            comic_id = str(max_id)
            max_id += 1
            
            filename = file.filename
            title = os.path.splitext(filename)[0]
            
            comic_dir = os.path.join(PICTURES_DIR, comic_id)
            if os.path.exists(comic_dir):
                shutil.rmtree(comic_dir)
            os.makedirs(comic_dir, exist_ok=True)
            
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix='.zip') as tmp_file:
                    file.save(tmp_file.name)
                    tmp_path = tmp_file.name
                
                image_count = 0
                with zipfile.ZipFile(tmp_path, 'r') as zf:
                    for name in zf.namelist():
                        if name.endswith('/'):
                            continue
                        
                        ext = os.path.splitext(name)[1].lower()
                        if ext in SUPPORTED_FORMATS:
                            source = zf.open(name)
                            target_path = os.path.join(comic_dir, os.path.basename(name))
                            with open(target_path, 'wb') as target:
                                shutil.copyfileobj(source, target)
                            source.close()
                            image_count += 1
                
                if image_count == 0:
                    shutil.rmtree(comic_dir)
                    continue
                
                image_paths = file_parser.parse_comic_images(comic_id)
                cover_path = image_handler.generate_cover(comic_id, image_paths[0])
                
                new_comic = {
                    "id": comic_id,
                    "title": title,
                    "title_jp": "",
                    "author": "",
                    "desc": "",
                    "cover_path": cover_path,
                    "total_page": image_count,
                    "current_page": 1,
                    "score": 8.0,
                    "tag_ids": [],
                    "list_ids": [],
                    "create_time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "last_read_time": time.strftime("%Y-%m-%dT%H:%M:%S")
                }
                
                db_data['comics'].append(new_comic)
                uploaded_comics.append(new_comic)
                
            except Exception as e:
                error_logger.error(f"处理文件 {filename} 失败: {e}")
                if os.path.exists(comic_dir):
                    shutil.rmtree(comic_dir)
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except:
                        pass
        
        if not uploaded_comics:
            return error_response(400, "没有成功上传任何漫画")
        
        db_data['total_comics'] = len(db_data['comics'])
        db_data['last_updated'] = time.strftime("%Y-%m-%d")
        
        if not document_repo.write_document(db_data):
            return error_response(500, "数据写入失败")
        
        app_logger.info(f"批量上传漫画成功: {len(uploaded_comics)} 部")
        return success_response({
            "count": len(uploaded_comics),
            "comics": uploaded_comics
        })
        
    except Exception as e:
        error_logger.error(f"批量上传漫画失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/from-path', methods=['POST'])
def batch_upload_create_session_from_path():
    """按服务端本机路径创建本地导入解析会话。"""
    try:
        data = request.json or {}
        source_path = str(data.get('source_path', '') or '').strip()
        if not source_path:
            return error_response(400, "缺少参数: source_path")

        import_mode = str(data.get('import_mode', 'copy_safe') or 'copy_safe').strip()
        archive_password = str(data.get('archive_password', '') or '').strip() or None
        result = local_comic_import_service.create_session_from_path(
            source_path,
            import_mode=import_mode,
            archive_password=archive_password,
        )
        return success_response(result, "解析会话创建成功")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"创建本地导入会话失败(path): {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/recoverable', methods=['GET'])
def batch_upload_list_recoverable_sessions():
    try:
        limit = request.args.get('limit', default=20, type=int)
        sessions = local_comic_import_service.list_recoverable_sessions(limit=limit)
        return success_response({
            "sessions": sessions,
            "count": len(sessions),
        })
    except Exception as e:
        error_logger.error(f"获取可恢复本地导入会话失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/resume', methods=['POST'])
def batch_upload_resume_session():
    try:
        data = request.json or {}
        session_id = str(data.get('session_id', '') or '').strip()
        if not session_id:
            return error_response(400, "缺少参数: session_id")

        result = local_comic_import_service.resume_session(session_id)
        return success_response(result, "会话恢复成功")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"恢复本地导入会话失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/upload', methods=['POST'])
def batch_upload_create_session_from_upload():
    """通过浏览器上传创建本地导入解析会话。"""
    try:
        files = request.files.getlist('files')
        if not files:
            return error_response(400, "没有上传文件")

        relative_paths = request.form.getlist('relative_paths')
        if not relative_paths:
            relative_paths = [f.filename or '' for f in files]

        result = local_comic_import_service.create_session_from_upload(files, relative_paths)
        return success_response(result, "解析会话创建成功")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"创建本地导入会话失败(upload): {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/<session_id>/tree', methods=['GET'])
def batch_upload_get_session_tree(session_id):
    try:
        result = local_comic_import_service.get_session_tree(session_id)
        return success_response(result)
    except ValueError as e:
        return error_response(404, str(e))
    except Exception as e:
        error_logger.error(f"获取本地导入会话目录树失败: {session_id}, {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/export', methods=['POST'])
def batch_upload_export_json():
    """根据层级标记生成解析结果 JSON。"""
    try:
        data = request.json or {}
        session_id = str(data.get('session_id', '') or '').strip()
        if not session_id:
            return error_response(400, "缺少参数: session_id")

        assignments = data.get('assignments', {}) or {}
        if not isinstance(assignments, dict):
            return error_response(400, "参数 assignments 格式错误")

        tag_assignments = data.get('tag_assignments', None)
        if tag_assignments is not None and not isinstance(tag_assignments, dict):
            return error_response(400, "参数 tag_assignments 格式错误")

        result = local_comic_import_service.export_session_items(session_id, assignments, tag_assignments)
        return success_response(result, "JSON 生成成功")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"导出本地导入 JSON 失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/commit', methods=['POST'])
def batch_upload_commit_session():
    """提交导入到本地漫画库。支持中断后继续执行。"""
    try:
        data = request.json or {}
        session_id = str(data.get('session_id', '') or '').strip()
        if not session_id:
            return error_response(400, "缺少参数: session_id")

        assignments = data.get('assignments', None)
        if assignments is not None and not isinstance(assignments, dict):
            return error_response(400, "参数 assignments 格式错误")

        tag_assignments = data.get('tag_assignments', None)
        if tag_assignments is not None and not isinstance(tag_assignments, dict):
            return error_response(400, "参数 tag_assignments 格式错误")

        result = local_comic_import_service.commit_session_import(session_id, assignments, tag_assignments)
        if result.get('failed_count', 0) > 0:
            return success_response(
                result,
                f"导入部分失败，可修复后继续: 成功 {result.get('imported_count', 0)}，失败 {result.get('failed_count', 0)}"
            )
        return success_response(result, "导入完成")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"提交本地导入会话失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/<session_id>/result.json', methods=['GET'])
def batch_upload_download_result_json(session_id):
    try:
        path = local_comic_import_service.get_result_file_path(session_id)
        return send_file(
            str(path),
            mimetype='application/json',
            as_attachment=True,
            download_name='result.json'
        )
    except ValueError as e:
        return error_response(404, str(e))
    except Exception as e:
        error_logger.error(f"下载本地导入结果 JSON 失败: {session_id}, {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/batch-upload/session/<session_id>', methods=['DELETE'])
def batch_upload_clear_session(session_id):
    try:
        local_comic_import_service.clear_session(session_id)
        return success_response({"session_id": session_id}, "会话已清理")
    except ValueError as e:
        return error_response(404, str(e))
    except Exception as e:
        error_logger.error(f"清理本地导入会话失败: {session_id}, {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/import/online', methods=['POST'])
@require_third_party(error_response)
def import_online():
    try:
        data = request.json
        if not data:
            return error_response(400, "缺少参数")
        
        import_type = data.get('import_type')
        target = data.get('target', 'home')
        requested_platform = str(data.get('platform', '') or '').strip() or _get_default_platform_name("comic")
        app_logger.info(
            "[comic-import] start type=%s target=%s platform=%s",
            import_type,
            target,
            requested_platform,
        )
        
        if import_type not in ['by_id', 'by_search', 'by_favorite']:
            return error_response(400, "无效的导入方式")
        
        if target not in ['home', 'recommendation']:
            return error_response(400, "无效的目标目录")

        manifest = _resolve_platform_manifest(requested_platform, media_type="comic")
        if manifest is None:
            return error_response(
                400,
                f"不支持的平台: {requested_platform}，支持的平台: {_list_supported_platform_labels('comic')}",
            )

        platform_name = _resolve_manifest_platform_label(manifest)
        host_prefix = _resolve_manifest_host_prefix(manifest)
        config_key = str(manifest.config_key or "").strip()
        cover_path_mode = _resolve_cover_path_mode(manifest)
        
        is_recommendation = (target == 'recommendation')
        
        from protocol.adapter_api import get_album_by_id, search_albums, get_favorites
        from protocol.metadata_adapter import MetaDataAdapter, DuplicateChecker

        document_repo = _get_comic_document_repository(is_recommendation)
        db_data = document_repo.read_document()
        
        comics_key = 'recommendations' if is_recommendation else 'comics'
        total_key = 'total_recommendations' if is_recommendation else 'total_comics'
        
        existing_ids = [c['id'] for c in db_data.get(comics_key, [])]
        checker = DuplicateChecker(existing_ids)
        
        # 无论导入到哪里，都从独立标签数据库读取标签
        tag_document_repo = _get_tag_document_repository()
        tag_db_data = tag_document_repo.read_document()
        existing_tags = tag_db_data.get('tags', [])
        adapter = MetaDataAdapter(
            is_recommendation=is_recommendation,
            existing_tags=existing_tags,
            platform=None,
            platform_prefix=host_prefix,
            cover_path_prefix=host_prefix,
            prefer_remote_cover=(cover_path_mode == "remote_first"),
        )
        
        meta_json = None
        
        adapter_name = config_key
        if not adapter_name:
            return error_response(400, f"平台未声明配置键: {platform_name}")
        credential_status = get_query_status_for_adapter_name(adapter_name)
        if not bool(credential_status.get("configured", False)):
            return error_response(400, str(credential_status.get("message") or f"{platform_name} 平台未配置查询凭据"))
        
        if import_type == 'by_id':
            comic_id = data.get('comic_id')
            if not comic_id:
                return error_response(400, "缺少漫画ID")

            full_comic_id = _build_prefixed_id(host_prefix, comic_id)
            
            if checker.is_duplicate(full_comic_id):
                return error_response(400, f"漫画 {full_comic_id} 已存在")
            
            meta_json = get_album_by_id(comic_id, adapter_name)
            
        elif import_type == 'by_search':
            keyword = data.get('keyword')
            if not keyword:
                return error_response(400, "缺少搜索关键词")
            
            max_pages = data.get('max_pages', 1)
            meta_json = search_albums(keyword, max_pages, adapter_name)
            
        elif import_type == 'by_favorite':
            meta_json = get_favorites(adapter_name)
        
        if not meta_json or not meta_json.get('albums'):
            return error_response(404, "未找到相关漫画")
        
        converted_data = adapter.parse_meta_data(meta_json)
        new_comics = converted_data.get(comics_key, [])

        for comic in new_comics:
            if not isinstance(comic, dict):
                continue
            comic.update(
                build_persisted_annotation(
                    comic,
                    media_type="comic",
                    plugin_id=getattr(manifest, "plugin_id", "") or None,
                    platform_name=platform_name,
                )
            )
        
        new_comics, skipped_ids = checker.filter_duplicates(new_comics)
        
        if not new_comics:
            return error_response(400, "所有漫画已存在，无需导入")
        
        downloaded_comics = []
        failed_downloads = []
        
        if not is_recommendation:
            try:
                from protocol.platform_service import get_platform_service
                from protocol.platform_meta import split_prefixed_id
                
                platform_service = get_platform_service()
                download_dir = os.path.join(COMIC_DIR, host_prefix)
                os.makedirs(download_dir, exist_ok=True)
                
                for comic in new_comics:
                    try:
                        _platform_key, original_id, _manifest = split_prefixed_id(
                            comic['id'],
                            media_type="comic",
                        )
                        detail, success = platform_service.download_album(
                            platform_name,
                            original_id,
                            download_dir=download_dir,
                            show_progress=False
                        )
                        
                        if success:
                            downloaded_comics.append(comic['id'])
                            comic['total_page'] = normalize_total_page(
                                detail.get('local_pages', detail.get('pages_count', comic['total_page'])),
                                default=normalize_total_page(comic.get('total_page', 0))
                            )
                            try:
                                resolved_dir = platform_service.get_comic_dir(
                                    platform_name,
                                    original_id,
                                    author=comic.get("author") or None,
                                    title=comic.get("title") or None,
                                    base_dir=download_dir
                                )
                                relative_dir = normalize_data_relative_path(resolved_dir)
                                if relative_dir:
                                    comic["storage_path_relative"] = relative_dir
                                    comic["storage_path_kind"] = "local_dir"
                            except Exception:
                                pass
                        else:
                            failed_downloads.append(comic['id'])
                    except Exception as e:
                        error_logger.error(f"下载漫画 {comic['id']} 失败: {e}")
                        failed_downloads.append(comic['id'])
                        
            except Exception as e:
                error_logger.warning(f"无法导入下载模块: {e}")
        
        if comics_key not in db_data:
            db_data[comics_key] = []
        db_data[comics_key].extend(new_comics)
        db_data[total_key] = len(db_data[comics_key])
        db_data['last_updated'] = time.strftime("%Y-%m-%d")
        
        # 保存新标签到主数据库
        new_tags = converted_data.get("tags", [])
        if new_tags:
            existing_tag_ids = {t["id"] for t in tag_db_data.get("tags", [])}
            for tag in new_tags:
                if tag["id"] not in existing_tag_ids:
                    tag_db_data.setdefault("tags", []).append(tag)
                    existing_tag_ids.add(tag["id"])
            # 保存主数据库
            tag_db_data['last_updated'] = time.strftime("%Y-%m-%d")
            tag_document_repo.write_document(tag_db_data)

        if not document_repo.write_document(db_data):
            return error_response(500, "数据写入失败")
        
        if not is_recommendation and downloaded_comics:
            try:
                from utils.file_parser import file_parser
                from utils.image_handler import ImageHandler
                
                image_handler = ImageHandler()
                
                for comic_id in downloaded_comics:
                    try:
                        image_paths = file_parser.parse_comic_images(comic_id)
                        if image_paths:
                            cover_path = image_handler.generate_cover(comic_id, image_paths[0])
                            if cover_path:
                                for comic in db_data[comics_key]:
                                    if comic['id'] == comic_id:
                                        comic['cover_path'] = cover_path
                                        break
                    except Exception as e:
                        error_logger.error(f"生成封面失败 {comic_id}: {e}")
                
                if not document_repo.write_document(db_data):
                    return error_response(500, "数据写入失败")
            except ImportError as e:
                error_logger.warning(f"无法导入封面生成模块: {e}")
        
        if is_recommendation:
            try:
                from protocol.platform_service import get_platform_service
                from core.utils import get_preview_pages
                from protocol.platform_meta import split_prefixed_id
                
                platform_service = get_platform_service()
                cover_dir = os.path.join(COVER_DIR, host_prefix)
                cover_url_prefix = host_prefix
                
                os.makedirs(cover_dir, exist_ok=True)
                
                for comic in new_comics:
                    comic_id = comic['id']
                    _platform_key, original_id, _manifest = split_prefixed_id(
                        comic_id,
                        media_type="comic",
                    )
                    try:
                        predicted_cache_dir = recommendation_cache_manager._get_comic_cache_dir(comic_id)
                        relative_cache_dir = normalize_data_relative_path(predicted_cache_dir)
                        if relative_cache_dir:
                            comic["storage_path_relative"] = relative_cache_dir
                            comic["storage_path_kind"] = "preview_cache_dir"
                    except Exception:
                        pass
                    cover_path = os.path.join(cover_dir, f"{original_id}.jpg")
                    
                    # 已有本地封面则跳过
                    if os.path.exists(cover_path):
                        comic['cover_path'] = f"/static/cover/{cover_url_prefix}/{original_id}.jpg"
                    else:
                        try:
                            # 通过 PlatformService 下载封面
                            detail, success = platform_service.download_cover(
                                platform_name,
                                original_id,
                                cover_path,
                                show_progress=False
                            )
                            if success and os.path.exists(cover_path):
                                comic['cover_path'] = f"/static/cover/{cover_url_prefix}/{original_id}.jpg"
                                app_logger.info(f"下载推荐页封面成功: {comic_id}")
                            else:
                                error_logger.warning(f"下载推荐页封面失败: {comic_id}")
                        except Exception as e:
                            error_logger.error(f"下载推荐页封面异常 {comic_id}: {e}")
                    
                    # 获取预览图片 URL
                    try:
                        total_page = normalize_total_page(comic.get('total_page', 0))
                        preview_pages = get_preview_pages(total_page)
                        
                        preview_urls = platform_service.get_preview_image_urls(
                            platform_name,
                            original_id,
                            preview_pages
                        )
                        
                        comic['preview_image_urls'] = preview_urls
                        comic['preview_pages'] = preview_pages
                        
                        app_logger.info(f"获取推荐页预览图片成功: {comic_id}, 共 {len(preview_urls)} 张")
                    except Exception as e:
                        error_logger.error(f"获取推荐页预览图片失败 {comic_id}: {e}")
                        comic['preview_image_urls'] = []
                        comic['preview_pages'] = []
            except Exception as e:
                error_logger.warning(f"无法处理推荐页导入: {e}")

        # 对推荐页导入，持久化可能更新过的 cover_path
        if is_recommendation:
            try:
                if not document_repo.write_document(db_data):
                    raise RuntimeError("数据写入失败")
            except Exception as e:
                error_logger.error(f"写入推荐页封面更新失败: {e}")
        
        # 保存新标签到独立标签数据库
        new_tags = converted_data.get("tags", [])
        if new_tags:
            def update_tags(data):
                existing_tag_ids = {t["id"] for t in data.get("tags", [])}
                for tag in new_tags:
                    if tag["id"] not in existing_tag_ids:
                        data.setdefault("tags", []).append(tag)
                        existing_tag_ids.add(tag["id"])
                        app_logger.info(f"添加新标签: {tag['id']} - {tag['name']}")
                data['last_updated'] = time.strftime("%Y-%m-%d")
                return data
            
            tag_document_repo.atomic_update_document(update_tags)
        
        app_logger.info(f"在线导入成功: 平台={platform_name}, 导入方式={import_type}, 目标={target}, 新增={len(new_comics)}, 跳过={len(skipped_ids)}, 下载成功={len(downloaded_comics)}, 下载失败={len(failed_downloads)}")
        
        return success_response({
            "imported_count": len(new_comics),
            "skipped_count": len(skipped_ids),
            "skipped_ids": skipped_ids,
            "downloaded_count": len(downloaded_comics),
            "failed_downloads": failed_downloads
        })
        
    except RuntimeError as e:
        error_logger.error(f"在线导入失败(配置): {e}")
        return error_response(400, str(e))
    except ImportError as e:
        error_logger.error(f"第三方库未安装: {e}")
        return error_response(500, "第三方库未配置，请先配置外部 API")
    except Exception as e:
        error_logger.error(f"在线导入失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/list', methods=['GET'])
def get_trash_list():
    """获取回收站漫画列表"""
    try:
        result = comic_service.get_trash_list()
        if result.success:
            return success_response(result.data)
        else:
            return error_response(500, result.message)
    except Exception as e:
        error_logger.error(f"获取回收站列表失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/move', methods=['PUT'])
def move_to_trash():
    """移动漫画到回收站"""
    try:
        data = request.json
        if not data or 'comic_id' not in data:
            return error_response(400, "缺少参数: comic_id")
        
        result = comic_service.move_to_trash(data['comic_id'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"移入回收站失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/organize', methods=['POST'])
def organize_database():
    """整理数据库"""
    try:
        result = database_organize_service.run("comic", "repair_cover")
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"整理数据库失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/cover/repair', methods=['POST'])
def repair_comic_cover():
    """Repair cover for one local or preview-library comic."""
    comic_id = ""
    source = "local"
    try:
        data = request.json or {}
        comic_id = data.get('comic_id') or data.get('recommendation_id') or data.get('content_id')
        source = str(data.get('source') or 'local').strip().lower()
        if not comic_id:
            return error_response(400, "missing parameter: comic_id")

        app_logger.info("[comic-cover-repair] start comic_id=%s source=%s", comic_id, source)
        result = comic_service.repair_single_cover(comic_id, source=source)
        if result.success:
            app_logger.info(
                "[comic-cover-repair] success comic_id=%s source=%s changed=%s downloaded=%s",
                comic_id,
                source,
                bool((result.data or {}).get("changed")),
                bool((result.data or {}).get("downloaded_cover")),
            )
            return success_response(result.data, result.message)
        app_logger.warning("[comic-cover-repair] rejected comic_id=%s source=%s reason=%s", comic_id, source, result.message)
        return error_response(400, result.message)
    except Exception as e:
        error_logger.exception("repair comic cover api failed: comic_id=%s source=%s error=%s", comic_id, source, e)
        return error_response(500, "internal server error")


@comic_bp.route('/local-metadata/refresh', methods=['POST'])
@require_third_party(error_response)
def refresh_local_comic_metadata():
    """Refresh a single LOCAL comic metadata from third-party sources."""
    try:
        data = request.json or {}
        comic_id = str(data.get('comic_id') or '').strip()
        if not comic_id:
            return error_response(400, "missing parameter: comic_id")

        result = comic_service.refresh_local_comic_metadata(comic_id)
        if result.success:
            return success_response(result.data, result.message or "LOCAL 漫画详情已更新")
        return error_response(400, result.message or "LOCAL 漫画详情更新失败")
    except Exception as e:
        error_logger.error(f"refresh local comic metadata api failed: {e}")
        return error_response(500, "internal server error")


@comic_bp.route('/local-metadata/refresh/batch', methods=['POST'])
@require_third_party(error_response)
def refresh_local_comic_metadata_batch():
    try:
        data = request.json or {}
        comic_ids = [
            str(item or "").strip()
            for item in (data.get('comic_ids') or [])
            if str(item or "").strip()
        ]
        if not comic_ids:
            return error_response(400, "missing parameter: comic_ids")

        from infrastructure.task_manager import task_manager

        task_id = task_manager.create_batch_task(
            task_type=task_manager.TASK_TYPE_COMIC_LOCAL_METADATA_REFRESH,
            content_type="comic",
            item_ids=comic_ids,
            title=f"批量补全本地漫画信息（{len(comic_ids)} 项）",
        )
        return success_response({
            "task_id": task_id,
            "count": len(comic_ids),
            "task_type": task_manager.TASK_TYPE_COMIC_LOCAL_METADATA_REFRESH,
        }, "批量补全任务已创建")
    except ValueError as e:
        return error_response(400, str(e))
    except Exception as e:
        error_logger.error(f"create batch local comic metadata task failed: {e}")
        return error_response(500, "internal server error")


@comic_bp.route('/update/check', methods=['POST'])
def check_comic_update():
    """Check whether a comic has online updates."""
    try:
        data = request.json or {}
        comic_id = data.get('comic_id') or data.get('recommendation_id') or data.get('content_id')
        if not comic_id:
            return error_response(400, "missing parameter: comic_id")

        source = str(data.get('source') or '').strip().lower()
        if source in {"preview", "recommendation", "recommendation_library"}:
            result = recommendation_service.check_recommendation_update(comic_id)
        else:
            result = comic_service.check_comic_update(comic_id)
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"Check comic update api failed: {e}")
        return error_response(500, "internal server error")


@comic_bp.route('/update/download', methods=['POST'])
def download_comic_update():
    """Download online updates for a comic and sync local page count."""
    try:
        data = request.json or {}
        comic_id = data.get('comic_id') or data.get('recommendation_id') or data.get('content_id')
        force = bool(data.get('force', False))
        if not comic_id:
            return error_response(400, "missing parameter: comic_id")

        source = str(data.get('source') or '').strip().lower()
        if source in {"preview", "recommendation", "recommendation_library"}:
            result = recommendation_service.download_recommendation_update(comic_id, force=force)
        else:
            result = comic_service.download_comic_update(comic_id, force=force)
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"Download comic update api failed: {e}")
        return error_response(500, "internal server error")


@comic_bp.route('/trash/restore', methods=['PUT'])
def restore_from_trash():
    """从回收站恢复漫画"""
    try:
        data = request.json
        if not data or 'comic_id' not in data:
            return error_response(400, "缺少参数: comic_id")
        
        result = comic_service.restore_from_trash(data['comic_id'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"从回收站恢复失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/batch-move', methods=['PUT'])
def batch_move_to_trash():
    """批量移动漫画到回收站"""
    try:
        data = request.json
        if not data or 'comic_ids' not in data:
            return error_response(400, "缺少参数: comic_ids")
        
        result = comic_service.batch_move_to_trash(data['comic_ids'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"批量移入回收站失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/batch-restore', methods=['PUT'])
def batch_restore_from_trash():
    """批量从回收站恢复漫画"""
    try:
        data = request.json
        if not data or 'comic_ids' not in data:
            return error_response(400, "缺少参数: comic_ids")
        
        result = comic_service.batch_restore_from_trash(data['comic_ids'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"批量从回收站恢复失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/delete', methods=['DELETE'])
def delete_permanently():
    """永久删除漫画"""
    try:
        data = request.json
        if not data or 'comic_id' not in data:
            return error_response(400, "缺少参数: comic_id")
        
        result = comic_service.delete_permanently(data['comic_id'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"永久删除失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/trash/batch-delete', methods=['DELETE'])
def batch_delete_permanently():
    """批量永久删除漫画"""
    try:
        data = request.json
        if not data or 'comic_ids' not in data:
            return error_response(400, "缺少参数: comic_ids")
        
        result = comic_service.batch_delete_permanently(data['comic_ids'])
        if result.success:
            return success_response(result.data, result.message)
        else:
            return error_response(400, result.message)
    except Exception as e:
        error_logger.error(f"批量永久删除失败: {e}")
        return error_response(500, "服务器内部错误")


# ==================== 异步导入任务 API ====================

@comic_bp.route('/import/async', methods=['POST'])
def import_async():
    """创建异步导入任务"""
    try:
        data = request.json
        if not data:
            return error_response(400, "缺少参数")
        
        import_type = data.get('import_type')
        target = data.get('target', 'home')
        raw_content_type = str(data.get('content_type', '') or '').strip().lower()
        default_media_type = raw_content_type if raw_content_type in ['comic', 'video'] else 'comic'
        requested_platform = str(data.get('platform', '') or '').strip() or _get_default_platform_name(default_media_type)
        manifest = _resolve_platform_manifest(requested_platform)
        if manifest is None:
            return error_response(
                400,
                f"不支持的平台: {requested_platform}，支持的平台: {_list_supported_platform_labels()}",
            )
        platform_name = _resolve_manifest_platform_label(manifest)
        host_prefix = _resolve_manifest_host_prefix(manifest)
        if raw_content_type in ['comic', 'video']:
            content_type = raw_content_type
        else:
            content_type = _resolve_manifest_content_type(manifest)
        item_id = data.get('item_id')
        item_ids = data.get('item_ids')
        keyword = data.get('keyword')
        platform_list_id = data.get('platform_list_id')
        platform_list_name = data.get('platform_list_name', '')
        source = data.get('source', 'local')

        if import_type not in ['by_id', 'by_search', 'by_list', 'by_platform_list']:
            return error_response(400, "无效的导入方式，支持: by_id, by_search, by_list, by_platform_list")
        
        if target not in ['home', 'recommendation']:
            return error_response(400, "无效的目标目录")

        if import_type == 'by_id' and not str(item_id or '').strip():
            return error_response(400, "缺少内容ID: item_id")

        if import_type == 'by_list' and not item_ids:
            return error_response(400, "缺少内容ID列表: item_ids")
        
        if content_type == 'comic' and import_type == 'by_id' and item_id:
            full_comic_id = _build_prefixed_id(host_prefix, item_id)
            
            db_data = _get_comic_document_repository(target != 'home').read_document()
            comics_key = 'comics' if target == 'home' else 'recommendations'
            
            existing_ids = {c['id'] for c in db_data.get(comics_key, [])}
            if full_comic_id in existing_ids:
                return error_response(400, f"漫画 {full_comic_id} 已存在")

        extra_data = {}
        if import_type == 'by_platform_list':
            if not platform_list_id:
                return error_response(400, "缺少平台清单ID: platform_list_id")
            item_id = str(platform_list_id).strip()
            keyword = str(platform_list_name or '').strip()
            item_ids = None
            extra_data = {
                "platform_list_id": item_id,
                "platform_list_name": keyword,
                "source": str(source or 'local').strip().lower() or 'local',
            }
        
        # 创建异步任务
        from infrastructure.task_manager import task_manager
        task_id = task_manager.create_task(
            platform=platform_name,
            import_type=import_type,
            target=target,
            comic_id=item_id,
            keyword=keyword,
            comic_ids=item_ids,
            content_type=content_type,
            extra_data=extra_data
        )
        app_logger.info(
            "[comic-import] async task created task_id=%s type=%s target=%s platform=%s",
            task_id,
            import_type,
            target,
            platform_name,
        )
        
        app_logger.info(
            f"创建异步导入任务: {task_id}, 内容类型={content_type}, 平台={platform_name}, 类型={import_type}, 目标={target}"
        )
        
        return success_response({
            "task_id": task_id,
            "message": "导入任务已创建",
            "content_type": content_type
        }, "导入任务已创建，请通过任务ID查询进度")
        
    except Exception as e:
        error_logger.exception(f"创建异步导入任务失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/import/tasks', methods=['GET'])
def get_import_tasks():
    """获取导入任务列表"""
    try:
        limit = request.args.get('limit', 50, type=int)
        
        from infrastructure.task_manager import task_manager
        tasks = task_manager.get_all_tasks(limit)
        
        tasks_data = [task.to_dict() for task in tasks]
        
        return success_response({
            "tasks": tasks_data,
            "count": len(tasks_data)
        })
        
    except Exception as e:
        error_logger.error(f"获取导入任务列表失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/import/task/<task_id>', methods=['GET'])
def get_import_task(task_id):
    """获取单个导入任务详情"""
    try:
        from infrastructure.task_manager import task_manager
        task = task_manager.get_task(task_id)
        
        if not task:
            return error_response(404, "任务不存在")
        
        return success_response(task.to_dict())
        
    except Exception as e:
        error_logger.error(f"获取导入任务详情失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/import/task/<task_id>/cancel', methods=['POST'])
def cancel_import_task(task_id):
    """取消导入任务"""
    try:
        from infrastructure.task_manager import task_manager
        success = task_manager.cancel_task(task_id)
        
        if success:
            return success_response(None, "任务已取消")
        else:
            return error_response(400, "任务不存在或已开始处理，无法取消")
        
    except Exception as e:
        error_logger.error(f"取消导入任务失败: {e}")
        return error_response(500, "服务器内部错误")


@comic_bp.route('/import/tasks/clear', methods=['POST'])
def clear_completed_tasks():
    """清理已完成的任务"""
    try:
        keep_count = request.json.get('keep_count', 20) if request.json else 20
        
        from infrastructure.task_manager import task_manager
        deleted_count = task_manager.clear_completed_tasks(keep_count)
        
        return success_response({
            "deleted_count": deleted_count
        }, f"已清理 {deleted_count} 个已完成任务")
        
    except Exception as e:
        error_logger.error(f"清理已完成任务失败: {e}")
        return error_response(500, "服务器内部错误")
