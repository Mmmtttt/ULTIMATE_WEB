from typing import Any, Dict, List, Optional, Tuple
import base64
import json
import os
import re
from application.content_sorting import (
    normalize_custom_order_records,
    sort_content_items,
)
from application.catalog_query_service import CatalogQueryService
from application.semantic_search_app_service import get_semantic_search_service
from application.comic_online_update import build_update_check_payload, extract_remote_total_page
from application.cover_thumbnail_service import warm_cover_thumbnails_for_items
from application.cover_versioning import annotate_cover_url
from application.list_query_support import (
    build_paginated_payload,
    extract_available_authors,
    matches_keyword,
    normalize_page,
    normalize_page_size,
    filter_media_items,
)
from application.persisted_content_metadata import (
    build_persisted_annotation,
    normalize_data_relative_path,
    resolve_data_relative_path,
)
from application.storage_usage_service import annotate_comic_storage_usage
from domain.comic import Comic, ComicRepository
from domain.recommendation import Recommendation
from domain.tag import TagRepository
from infrastructure.persistence.repositories import ComicJsonRepository, RecommendationJsonRepository, TagJsonRepository
from infrastructure.persistence.repositories.document_repository import JsonDocumentRepository
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.common.result import ServiceResult
from infrastructure.logger import app_logger, error_logger
from core.constants import COMIC_DIR, LOCAL_PICTURES_DIR, JSON_FILE, RECOMMENDATION_JSON_FILE, TAGS_JSON_FILE
from core.host_platform_fallback import infer_existing_host_comic_dir
from core.utils import get_current_time, get_preview_pages, normalize_total_page
from core.enums import ContentType
from application.tag_content_type_guard import validate_tag_ids_for_content_type
from protocol.gateway import get_protocol_gateway
from protocol.platform_meta import (
    build_platform_root_dir,
    get_capability_default_params,
    resolve_manifest_host_prefix,
    resolve_manifest_platform_label,
    resolve_platform_manifest,
    split_prefixed_id,
)

FAVORITES_LIST_ID = "list_favorites_comic"


class ComicAppService:
    @staticmethod
    def _debug_cover_file_state(path: str) -> dict:
        """Collect cover diagnostics without allowing logging to affect repair."""
        state = {"path": path, "exists": False, "is_file": False, "size": 0}
        try:
            state["exists"] = os.path.exists(path)
            state["is_file"] = os.path.isfile(path)
            if state["is_file"]:
                state["size"] = os.path.getsize(path)
        except OSError as exc:
            state["stat_error"] = repr(exc)
            return state

        if state["is_file"] and state["size"] > 0:
            try:
                from infrastructure.logger.app_logger import is_debug_mode
                if is_debug_mode():
                    from PIL import Image
                    with Image.open(path) as image:
                        image.verify()
                    state["decodable"] = True
            except Exception as exc:
                state["decodable"] = False
                state["decode_error"] = repr(exc)
        return state

    def __init__(
        self,
        comic_repo: ComicRepository = None,
        tag_repo: TagRepository = None
    ):
        self._comic_repo = comic_repo or ComicJsonRepository()
        self._recommendation_repo = RecommendationJsonRepository()
        self._tag_repo = tag_repo or TagJsonRepository()
        self._comic_document_repo = JsonDocumentRepository(JSON_FILE, "comics", "total_comics")
        self._recommendation_document_repo = JsonDocumentRepository(
            RECOMMENDATION_JSON_FILE,
            "recommendations",
            "total_recommendations",
        )
        self._tag_document_repo = JsonDocumentRepository(TAGS_JSON_FILE, "tags")
        self._catalog_query_service = CatalogQueryService()
        self._semantic_search_service = get_semantic_search_service()

    # ---------- 语义检索（可选引擎） ----------
    def _semantic_ranked_ids(self, keyword: str, *, limit: int = 500) -> Optional[Dict[str, int]]:
        """语义引擎开启时返回 {comic_id: 名次}；未开启/不可用时返回 None。"""
        text = str(keyword or "").strip()
        if not text:
            return None
        try:
            if not self._semantic_search_service.is_enabled():
                return None
            item_ids = self._semantic_search_service.search(
                text,
                source="local",
                media_type="comic",
                limit=limit,
            )
        except Exception as exc:  # 任何异常都不能影响列表主链路
            error_logger.warning(f"语义检索不可用，回落到关键词匹配: {exc}")
            return None
        if not item_ids:
            return None
        return {str(item_id): rank for rank, item_id in enumerate(item_ids)}

    @staticmethod
    def _is_progress_degraded() -> bool:
        try:
            from infrastructure.persistence.reading_progress import degraded_reason

            return degraded_reason() is not None
        except Exception:
            return False

    @staticmethod
    def _apply_persisted_fields(target: Any, updates: Dict[str, Any]) -> bool:
        changed = False
        for key, value in (updates or {}).items():
            if isinstance(target, dict):
                current = target.get(key)
                if current != value:
                    target[key] = value
                    changed = True
                continue

            if getattr(target, key, None) != value:
                setattr(target, key, value)
                changed = True
        return changed

    def _build_comic_persisted_metadata(
        self,
        comic_payload: Dict[str, Any],
        *,
        storage_path: str = "",
        storage_kind: str = "",
        platform_name: str = "",
        plugin_id: str = "",
    ) -> Dict[str, Any]:
        persisted = build_persisted_annotation(
            comic_payload,
            media_type="comic",
            plugin_id=plugin_id or None,
            platform_name=platform_name or None,
        )
        if storage_path:
            relative_path = normalize_data_relative_path(storage_path)
            if relative_path:
                persisted["storage_path_relative"] = relative_path
        if storage_kind:
            persisted["storage_path_kind"] = storage_kind
        return persisted

    def _resolve_comic_chapters(self, comic: Comic) -> List[Dict[str, Any]]:
        from utils.file_parser import file_parser

        comic_id = str(getattr(comic, "id", "") or "").strip()
        if not comic_id:
            return []

        try:
            if str(getattr(comic, "storage_mode", "") or "").strip().lower() == "soft_ref":
                from application.softref_reader_protocol import require_softref_reader

                softref_comic_reader = require_softref_reader("comic")
                chapter_builder = getattr(softref_comic_reader, "get_chapter_outline", None)
                if callable(chapter_builder):
                    chapters = chapter_builder(comic_id)
                    return chapters if isinstance(chapters, list) else []

            chapters = file_parser.parse_comic_chapters(comic_id)
            return chapters if isinstance(chapters, list) else []
        except Exception as e:
            error_logger.warning(f"解析漫画章节失败: {comic_id}, {e}")
            return []

    @staticmethod
    def _comic_to_summary_dict(comic: Comic, tag_map: Dict[str, str], *, include_progress: bool = True) -> Dict[str, Any]:
        payload = comic.to_dict() if hasattr(comic, "to_dict") else {}
        payload.update(ComicAppService._storage_fields_from_item(comic))
        payload["tags"] = [{"id": tid, "name": tag_map.get(tid, tid)} for tid in comic.tag_ids]
        annotate_cover_url(payload, preferred_keys=("cover_path",))
        if not include_progress:
            payload.pop("current_page", None)
            payload.pop("last_read_time", None)
            payload.pop("list_ids", None)
        return payload

    @staticmethod
    def _storage_fields_from_item(item: Any) -> Dict[str, Any]:
        fields: Dict[str, Any] = {}
        for key in (
            "storage_size_bytes",
            "storage_size_label",
            "storage_file_count",
            "storage_size_scope",
            "storage_is_soft_ref",
            "storage_excluded_reason",
        ):
            value = getattr(item, key, None)
            if value is not None:
                fields[key] = value
        return fields

    @staticmethod
    def _comic_to_card_dict(comic: Comic) -> Dict[str, Any]:
        payload = {
            "id": comic.id,
            "title": comic.title,
            "title_jp": comic.title_jp,
            "author": comic.author,
            "cover_path": comic.cover_path,
            "total_page": normalize_total_page(comic.total_page),
            "current_page": normalize_total_page(comic.current_page, default=1),
            "score": comic.score,
            "tag_ids": list(comic.tag_ids or []),
            "list_ids": list(comic.list_ids or []),
            "create_time": comic.create_time,
            "last_read_time": comic.last_read_time,
            "platform": comic.platform,
            "plugin_id": comic.plugin_id,
            "plugin_name": comic.plugin_name,
            "display": dict(comic.display or {}),
            "custom_order": comic.custom_order,
        }
        payload.update(ComicAppService._storage_fields_from_item(comic))
        annotate_cover_url(payload, preferred_keys=("cover_path",))
        return payload

    @staticmethod
    def _commit_custom_order(document_repo: JsonDocumentRepository, ordered_ids: List[str] = None) -> bool:
        changed = False
        processed = False

        def update_items(items: List[Dict[str, Any]]):
            nonlocal changed, processed
            normalized_items, did_change = normalize_custom_order_records(items, ordered_ids)
            changed = did_change
            processed = True
            return normalized_items if did_change else None

        updated = document_repo.update_items(update_items)
        if updated:
            return True
        return processed and not changed
    
    def get_comic_list(
        self,
        sort_type: str = None,
        sort_order: str = "desc",
        min_score: float = None,
        max_score: float = None,
        keyword: str = "",
        include_tags: List[str] = None,
        exclude_tags: List[str] = None,
        authors: List[str] = None,
        list_ids: List[str] = None,
        unread_only: bool = False,
        page: int = 1,
        page_size: int = 24,
        paginate: bool = False,
        summary_only: bool = False,
        include_available_authors: bool = False,
        include_storage_usage: bool = False,
        rules=None,
    ) -> ServiceResult:
        try:
            app_logger.info(
                f"[get_comic_list] sort_type={sort_type}, sort_order={sort_order}, "
                f"min_score={min_score}, max_score={max_score}, paginate={paginate}"
            )
            semantic_order = self._semantic_ranked_ids(keyword) if keyword else None

            if paginate and not include_storage_usage and semantic_order is None:
                tags = self._tag_repo.get_all()
                tag_map = {t.id: t.name for t in tags}
                base_serializer = self._comic_to_card_dict if summary_only else (
                    lambda comic: self._comic_to_summary_dict(comic, tag_map)
                )

                def indexed_serializer(item: Dict[str, Any]) -> Dict[str, Any]:
                    return base_serializer(Comic.from_dict(item))

                indexed_payload = self._catalog_query_service.query_local_page(
                    media_type="comic",
                    serializer=indexed_serializer,
                    sort_type=sort_type,
                    sort_order=sort_order,
                    min_score=min_score,
                    max_score=max_score,
                    keyword=keyword,
                    include_tags=include_tags,
                    exclude_tags=exclude_tags,
                    authors=authors,
                    list_ids=list_ids, rules=rules,
                    unread_only=unread_only,
                    page=page,
                    page_size=page_size,
                    include_available_authors=include_available_authors,
                )
                if indexed_payload is not None:
                    app_logger.info(
                        f"通过 SQLite 索引获取漫画分页列表成功，页 {indexed_payload['page']}/"
                        f"{indexed_payload['total_pages']}，总计 {indexed_payload['total']} 个漫画"
                    )
                    indexed_payload["progress_degraded"] = self._is_progress_degraded()
                    warm_cover_thumbnails_for_items(indexed_payload.get("items", []))
                    return ServiceResult.ok(indexed_payload)

            comics = self._comic_repo.get_all()
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}

            comics = filter_media_items(
                comics, include_tags=include_tags, exclude_tags=exclude_tags, authors=authors,
                rules=rules, media_type="comic", source="local",
                list_ids=list_ids, min_score=min_score, max_score=max_score, unread_only=unread_only,
            )
            semantic_applied = False
            if keyword:
                if semantic_order is not None:
                    comics = [c for c in comics if str(c.id) in semantic_order]
                    comics.sort(key=lambda c: semantic_order[str(c.id)])
                    semantic_applied = True
                else:
                    comics = [c for c in comics if matches_keyword(c, keyword, tag_map=tag_map)]

            app_logger.info(f"[get_comic_list] 排序前漫画数量: {len(comics)}")
            if sort_type:
                app_logger.info(f"[get_comic_list] 执行排序: {sort_type}")
                comics = sort_content_items(comics, sort_type, sort_order)
            elif semantic_applied:
                app_logger.info("[get_comic_list] 语义检索模式，保持相关度排序")

            app_logger.info(f"[get_comic_list] 排序后漫画数量: {len(comics)}")

            base_serializer = self._comic_to_card_dict if summary_only else (lambda comic: self._comic_to_summary_dict(comic, tag_map))

            def serializer(comic):
                if include_storage_usage:
                    annotate_comic_storage_usage([comic], source="local")
                return base_serializer(comic)

            if paginate:
                payload = build_paginated_payload(
                    comics,
                    page=normalize_page(page, 1),
                    page_size=normalize_page_size(page_size),
                    serializer=serializer,
                    extra={
                        "available_authors": extract_available_authors(comics) if include_available_authors else [],
                        **({"performance": {"index": "semantic", "keyword": keyword}} if semantic_applied else {}),
                    },
                )
                app_logger.info(
                    f"获取漫画分页列表成功，页 {payload['page']}/{payload['total_pages']}，总计 {payload['total']} 个漫画"
                )
                payload["progress_degraded"] = self._is_progress_degraded()
                warm_cover_thumbnails_for_items(payload.get("items", []))
                return ServiceResult.ok(payload)

            comic_list = [serializer(c) for c in comics]
            warm_cover_thumbnails_for_items(comic_list)
            app_logger.info(f"获取漫画列表成功，共 {len(comic_list)} 个漫画")
            return ServiceResult.ok(comic_list)
        except Exception as e:
            error_logger.error(f"获取漫画列表失败: {e}")
            return ServiceResult.error("获取漫画列表失败")

    def update_custom_order(self, comic_ids: List[str]) -> ServiceResult:
        try:
            normalized_ids = [
                str(comic_id or "").strip()
                for comic_id in (comic_ids or [])
                if str(comic_id or "").strip()
            ]
            if not normalized_ids:
                return ServiceResult.error("缺少参数: comic_ids")

            if not self._commit_custom_order(self._comic_document_repo, normalized_ids):
                return ServiceResult.error("保存自定义排序失败")

            return ServiceResult.ok({"updated_count": len(normalized_ids)}, "自定义排序已保存")
        except Exception as e:
            error_logger.error(f"保存漫画自定义排序失败: {e}")
            return ServiceResult.error("保存自定义排序失败")
    
    def get_comic_detail(self, comic_id: str, include_chapters: bool = True) -> ServiceResult:
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")

            try:
                if (not str(getattr(comic, "storage_path_relative", "") or "").strip()) or (not str(getattr(comic, "storage_path_kind", "") or "").strip()):
                    if self._refresh_comic_persisted_metadata(comic, source="local"):
                        self._comic_repo.save(comic)
            except Exception as persisted_error:
                error_logger.error(f"回填漫画存储路径失败（详情）: {comic_id}, {persisted_error}")
            
            # 确保封面存在（如果缺失或文件不存在，用第 1 张图片生成）
            try:
                self._ensure_cover(comic)
            except Exception as e:
                error_logger.error(f"确保漫画封面失败（详情）: {comic_id}, {e}")
            
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}
            
            preview_pages = get_preview_pages(comic.total_page)
            
            is_favorited = FAVORITES_LIST_ID in comic.list_ids
            storage_path, storage_path_kind = self._resolve_comic_storage_path(comic)
            annotate_comic_storage_usage([comic], source="local")
            
            detail = comic.to_dict()
            detail.update(self._storage_fields_from_item(comic))
            detail["tags"] = [{"id": tid, "name": tag_map.get(tid, tid)} for tid in comic.tag_ids]
            detail["preview_images"] = [f"/api/v1/comic/image?comic_id={comic_id}&page_num={p}" for p in preview_pages]
            detail["preview_pages"] = preview_pages
            detail["is_favorited"] = is_favorited
            detail["source"] = "local"
            detail["storage_path"] = storage_path
            detail["storage_path_kind"] = storage_path_kind or str(detail.get("storage_path_kind", "")).strip()
            if include_chapters:
                detail["chapters"] = self._resolve_comic_chapters(comic)
            detail["progress_degraded"] = self._is_progress_degraded()
            
            app_logger.info(f"获取漫画详情成功: {comic_id}")
            return ServiceResult.ok(detail)
        except Exception as e:
            error_logger.error(f"获取漫画详情失败: {e}")
            return ServiceResult.error("获取漫画详情失败")
    
    def update_score(self, comic_id: str, score: float) -> ServiceResult:
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            if not comic.update_score(score):
                return ServiceResult.error("评分验证失败")
            
            if not self._comic_repo.save(comic):
                return ServiceResult.error("保存评分失败")
            
            app_logger.info(f"更新漫画评分成功: {comic_id}, 评分: {score}")
            return ServiceResult.ok({"comic_id": comic_id, "score": score}, "评分保存成功")
        except Exception as e:
            error_logger.error(f"更新漫画评分失败: {e}")
            return ServiceResult.error("更新评分失败")
    
    def update_progress(self, comic_id: str, current_page: int) -> ServiceResult:
        try:
            from application.reading_progress_service import update_comic_progress

            outcome = update_comic_progress("local", comic_id, current_page)
            if not outcome.ok:
                return ServiceResult.error(outcome.message or "保存进度失败")
            app_logger.info(
                f"保存阅读进度成功: {comic_id}, 页码: {outcome.current_page}, 变更: {outcome.changed}"
            )
            return ServiceResult.ok(
                {"comic_id": comic_id, "current_page": outcome.current_page},
                "进度保存成功",
            )
        except Exception as e:
            error_logger.error(f"保存阅读进度失败: {e}")
            return ServiceResult.error("保存进度失败")
    
    def bind_tags(self, comic_id: str, tag_ids: List[str]) -> ServiceResult:
        try:
            validated_tag_ids, validation_error = validate_tag_ids_for_content_type(
                self._tag_repo,
                tag_ids,
                ContentType.COMIC,
            )
            if validation_error:
                return ServiceResult.error(validation_error)
            
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            comic.bind_tags(validated_tag_ids)
            
            if not self._comic_repo.save(comic):
                return ServiceResult.error("绑定标签失败")
            
            app_logger.info(f"绑定漫画标签成功: {comic_id}, 标签: {validated_tag_ids}")
            return ServiceResult.ok({"comic_id": comic_id, "tag_ids": validated_tag_ids}, "标签绑定成功")
        except Exception as e:
            error_logger.error(f"绑定漫画标签失败: {e}")
            return ServiceResult.error("绑定标签失败")
    
    def update_meta(self, comic_id: str, meta: dict) -> ServiceResult:
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            comic.update_meta(meta)
            
            if not self._comic_repo.save(comic):
                return ServiceResult.error("更新元数据失败")
            
            app_logger.info(f"更新漫画元数据成功: {comic_id}")
            return ServiceResult.ok(comic.to_dict(), "更新成功")
        except Exception as e:
            error_logger.error(f"更新漫画元数据失败: {e}")
            return ServiceResult.error("更新元数据失败")
    
    def search(self, keyword: str) -> ServiceResult:
        try:
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}

            semantic_order = self._semantic_ranked_ids(keyword)
            if semantic_order is not None:
                comics = [
                    comic for comic in self._comic_repo.get_all()
                    if not comic.is_deleted and str(comic.id) in semantic_order
                ]
                comics.sort(key=lambda comic: semantic_order[str(comic.id)])
                results = [self._comic_to_summary_dict(c, tag_map, include_progress=False) for c in comics]
                warm_cover_thumbnails_for_items(results)
                app_logger.info(
                    f"通过语义索引搜索漫画成功: 关键词 '{keyword}', 结果数量: {len(results)}"
                )
                return ServiceResult.ok(results)

            indexed_payload = self._catalog_query_service.query_local_all(
                media_type="comic",
                serializer=lambda item: self._comic_to_summary_dict(
                    Comic.from_dict(item),
                    tag_map,
                    include_progress=False,
                ),
                keyword=keyword,
            )
            if indexed_payload is not None:
                results = indexed_payload["items"]
                app_logger.info(
                    f"通过 SQLite 索引搜索漫画成功: 关键词 '{keyword}', 结果数量: {len(results)}"
                )
                warm_cover_thumbnails_for_items(results)
                return ServiceResult.ok(results)

            comics = self._comic_repo.search(keyword)
            
            results = []
            for c in comics:
                results.append(self._comic_to_summary_dict(c, tag_map, include_progress=False))
            
            warm_cover_thumbnails_for_items(results)
            app_logger.info(f"搜索成功: 关键词 '{keyword}', 结果数量: {len(results)}")
            return ServiceResult.ok(results)
        except Exception as e:
            error_logger.error(f"搜索失败: {e}")
            return ServiceResult.error("搜索失败")
    
    def filter_by_tags(self, include_tags: List[str], exclude_tags: List[str]) -> ServiceResult:
        try:
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}

            indexed_payload = self._catalog_query_service.query_local_all(
                media_type="comic",
                serializer=lambda item: self._comic_to_summary_dict(
                    Comic.from_dict(item),
                    tag_map,
                    include_progress=False,
                ),
                include_tags=include_tags,
                exclude_tags=exclude_tags,
            )
            if indexed_payload is not None:
                results = indexed_payload["items"]
                app_logger.info(
                    f"通过 SQLite 索引筛选漫画成功: 包含 {include_tags}, 排除 {exclude_tags}, 结果数量: {len(results)}"
                )
                warm_cover_thumbnails_for_items(results)
                return ServiceResult.ok(results)

            comics = self._comic_repo.filter_by_tags(include_tags, exclude_tags)
            
            results = []
            for c in comics:
                results.append(self._comic_to_summary_dict(c, tag_map, include_progress=False))
            
            warm_cover_thumbnails_for_items(results)
            app_logger.info(f"筛选成功: 包含 {include_tags}, 排除 {exclude_tags}, 结果数量: {len(results)}")
            return ServiceResult.ok(results)
        except Exception as e:
            error_logger.error(f"筛选失败: {e}")
            return ServiceResult.error("筛选失败")
    
    def filter_multi(self, include_tags: List[str] = None, exclude_tags: List[str] = None,
                     authors: List[str] = None, list_ids: List[str] = None) -> ServiceResult:
        try:
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}

            indexed_payload = self._catalog_query_service.query_local_all(
                media_type="comic",
                serializer=lambda item: self._comic_to_summary_dict(Comic.from_dict(item), tag_map),
                include_tags=include_tags,
                exclude_tags=exclude_tags,
                authors=authors,
                list_ids=list_ids,
            )
            if indexed_payload is not None:
                results = indexed_payload["items"]
                app_logger.info(
                    f"通过 SQLite 索引多条件筛选漫画成功: 包含 {include_tags}, 排除 {exclude_tags}, "
                    f"作者 {authors}, 清单 {list_ids}, 结果数量: {len(results)}"
                )
                warm_cover_thumbnails_for_items(results)
                return ServiceResult.ok(results)

            comics = self._comic_repo.filter_multi(include_tags, exclude_tags, authors, list_ids)
            
            results = []
            for c in comics:
                results.append(self._comic_to_summary_dict(c, tag_map))
            
            warm_cover_thumbnails_for_items(results)
            app_logger.info(f"筛选成功: 包含 {include_tags}, 排除 {exclude_tags}, 作者 {authors}, 清单 {list_ids}, 结果数量: {len(results)}")
            return ServiceResult.ok(results)
        except Exception as e:
            error_logger.error(f"筛选失败: {e}")
            return ServiceResult.error("筛选失败")
    
    def batch_add_tags(self, comic_ids: List[str], tag_ids: List[str]) -> ServiceResult:
        try:
            validated_tag_ids, validation_error = validate_tag_ids_for_content_type(
                self._tag_repo,
                tag_ids,
                ContentType.COMIC,
            )
            if validation_error:
                return ServiceResult.error(validation_error)
            
            if hasattr(self._comic_repo, "update_many_by_ids"):
                updated_count = self._comic_repo.update_many_by_ids(
                    comic_ids,
                    lambda comic: comic.add_tags(validated_tag_ids),
                )
            else:
                updated_count = 0
                for comic_id in comic_ids:
                    comic = self._comic_repo.get_by_id(comic_id)
                    if comic:
                        comic.add_tags(validated_tag_ids)
                        if self._comic_repo.save(comic):
                            updated_count += 1
            
            if updated_count == 0:
                return ServiceResult.error("没有找到有效的漫画")
            
            app_logger.info(f"批量添加标签成功: {updated_count}个漫画, 标签: {validated_tag_ids}")
            return ServiceResult.ok({"updated_count": updated_count, "tag_ids": validated_tag_ids}, f"成功为{updated_count}个漫画添加标签")
        except Exception as e:
            error_logger.error(f"批量添加标签失败: {e}")
            return ServiceResult.error("批量添加标签失败")
    
    def batch_remove_tags(self, comic_ids: List[str], tag_ids: List[str]) -> ServiceResult:
        try:
            if hasattr(self._comic_repo, "update_many_by_ids"):
                updated_count = self._comic_repo.update_many_by_ids(
                    comic_ids,
                    lambda comic: comic.remove_tags(tag_ids),
                )
            else:
                updated_count = 0
                for comic_id in comic_ids:
                    comic = self._comic_repo.get_by_id(comic_id)
                    if comic:
                        comic.remove_tags(tag_ids)
                        if self._comic_repo.save(comic):
                            updated_count += 1
            
            if updated_count == 0:
                return ServiceResult.error("没有找到有效的漫画")
            
            app_logger.info(f"批量移除标签成功: {updated_count}个漫画, 标签: {tag_ids}")
            return ServiceResult.ok({"updated_count": updated_count, "tag_ids": tag_ids}, f"成功从{updated_count}个漫画移除标签")
        except Exception as e:
            error_logger.error(f"批量移除标签失败: {e}")
            return ServiceResult.error("批量移除标签失败")
    
    def get_trash_list(self) -> ServiceResult:
        """获取回收站漫画列表"""
        try:
            comics = self._comic_repo.get_all()
            tags = self._tag_repo.get_all()
            tag_map = {t.id: t.name for t in tags}
            
            # 只获取已删除的漫画
            trash_comics = [c for c in comics if c.is_deleted]
            
            comic_list = []
            for c in trash_comics:
                comic_list.append(self._comic_to_summary_dict(c, tag_map))
            
            app_logger.info(f"获取回收站列表成功，共 {len(comic_list)} 个漫画")
            return ServiceResult.ok(comic_list)
        except Exception as e:
            error_logger.error(f"获取回收站列表失败: {e}")
            return ServiceResult.error("获取回收站列表失败")
    
    def move_to_trash(self, comic_id: str) -> ServiceResult:
        """移动漫画到回收站"""
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            comic.move_to_trash()
            
            if not self._comic_repo.save(comic):
                return ServiceResult.error("移入回收站失败")
            
            app_logger.info(f"漫画移入回收站: {comic_id}")
            return ServiceResult.ok({"comic_id": comic_id}, "已移入回收站")
        except Exception as e:
            error_logger.error(f"移入回收站失败: {e}")
            return ServiceResult.error("移入回收站失败")
    
    def restore_from_trash(self, comic_id: str) -> ServiceResult:
        """从回收站恢复漫画"""
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            comic.restore_from_trash()
            
            if not self._comic_repo.save(comic):
                return ServiceResult.error("恢复失败")
            
            app_logger.info(f"漫画从回收站恢复: {comic_id}")
            return ServiceResult.ok({"comic_id": comic_id}, "已从回收站恢复")
        except Exception as e:
            error_logger.error(f"从回收站恢复失败: {e}")
            return ServiceResult.error("从回收站恢复失败")
    
    def batch_move_to_trash(self, comic_ids: List[str]) -> ServiceResult:
        """批量移动漫画到回收站"""
        try:
            if hasattr(self._comic_repo, "update_many_by_ids"):
                updated_count = self._comic_repo.update_many_by_ids(
                    comic_ids,
                    lambda comic: comic.move_to_trash(),
                )
            else:
                updated_count = 0
                for comic_id in comic_ids:
                    comic = self._comic_repo.get_by_id(comic_id)
                    if comic:
                        comic.move_to_trash()
                        if self._comic_repo.save(comic):
                            updated_count += 1
            
            if updated_count == 0:
                return ServiceResult.error("没有找到有效的漫画")
            
            app_logger.info(f"批量移入回收站成功: {updated_count}个漫画")
            return ServiceResult.ok({"updated_count": updated_count}, f"已将{updated_count}个漫画移入回收站")
        except Exception as e:
            error_logger.error(f"批量移入回收站失败: {e}")
            return ServiceResult.error("批量移入回收站失败")
    
    def batch_restore_from_trash(self, comic_ids: List[str]) -> ServiceResult:
        """批量从回收站恢复漫画"""
        try:
            if hasattr(self._comic_repo, "update_many_by_ids"):
                updated_count = self._comic_repo.update_many_by_ids(
                    comic_ids,
                    lambda comic: comic.restore_from_trash(),
                )
            else:
                updated_count = 0
                for comic_id in comic_ids:
                    comic = self._comic_repo.get_by_id(comic_id)
                    if comic:
                        comic.restore_from_trash()
                        if self._comic_repo.save(comic):
                            updated_count += 1
            
            if updated_count == 0:
                return ServiceResult.error("没有找到有效的漫画")
            
            app_logger.info(f"批量从回收站恢复成功: {updated_count}个漫画")
            return ServiceResult.ok({"updated_count": updated_count}, f"已恢复{updated_count}个漫画")
        except Exception as e:
            error_logger.error(f"批量从回收站恢复失败: {e}")
            return ServiceResult.error("批量从回收站恢复失败")
    
    def delete_permanently(self, comic_id: str) -> ServiceResult:
        """永久删除漫画"""
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("漫画不存在")
            
            self._cleanup_comic_files(comic)
            
            if not self._comic_repo.delete(comic_id):
                return ServiceResult.error("永久删除失败")
            
            app_logger.info(f"漫画已永久删除: {comic_id}")
            return ServiceResult.ok({"comic_id": comic_id}, "已永久删除")
        except Exception as e:
            error_logger.error(f"永久删除失败: {e}")
            return ServiceResult.error("永久删除失败")
    
    @staticmethod
    def _is_soft_ref_storage_mode(storage_mode: str) -> bool:
        return str(storage_mode or "").strip().lower() == "soft_ref"

    @staticmethod
    def _decode_softref_locator(locator: str) -> Dict[str, Any]:
        raw = str(locator or "").strip()
        if not raw.startswith("softref://"):
            return {}
        encoded = raw[len("softref://") :]
        if not encoded:
            return {}
        try:
            padding = "=" * ((4 - len(encoded) % 4) % 4)
            decoded = base64.urlsafe_b64decode((encoded + padding).encode("ascii")).decode("utf-8")
            payload = json.loads(decoded)
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _normalize_display_path(raw_path: str) -> str:
        path = str(raw_path or "").strip()
        if not path:
            return ""
        if path.startswith("softref://"):
            return ""
        if path.startswith(("http://", "https://")):
            return path
        try:
            return os.path.abspath(os.path.expandvars(os.path.expanduser(path)))
        except Exception:
            return path

    def _resolve_comic_storage_path(self, comic: Comic) -> Tuple[str, str]:
        if not comic:
            return "", ""

        stored_relative = str(getattr(comic, "storage_path_relative", "") or "").strip()
        stored_kind = str(getattr(comic, "storage_path_kind", "") or "").strip()
        if stored_relative:
            stored_abs = resolve_data_relative_path(stored_relative)
            if stored_abs and os.path.isdir(stored_abs):
                return self._normalize_display_path(stored_abs), stored_kind or "local_dir"

        if self._is_soft_ref_storage_mode(getattr(comic, "storage_mode", "")):
            locator = str(getattr(comic, "soft_ref_locator", "") or getattr(comic, "import_source", "")).strip()
            payload = self._decode_softref_locator(locator) if locator.startswith("softref://") else {}
            kind = str(payload.get("kind", "")).strip().lower()
            if kind == "archive_dir":
                archive_path = self._normalize_display_path(payload.get("top_archive_path", ""))
                if archive_path:
                    return archive_path, "archive"
            source_path = self._normalize_display_path(getattr(comic, "import_source", ""))
            if source_path:
                return source_path, "source"
            locator_path = self._normalize_display_path(locator)
            if locator_path:
                return locator_path, "source"
            return "", ""

        payload = comic.to_dict() if hasattr(comic, "to_dict") else {}
        host_resolved_dir = infer_existing_host_comic_dir(
            getattr(comic, "id", ""),
            payload,
            comic_root=COMIC_DIR,
            local_root=LOCAL_PICTURES_DIR,
        )
        if host_resolved_dir:
            return self._normalize_display_path(host_resolved_dir), "local_dir"

        try:
            from utils.file_parser import file_parser

            comic_dir = file_parser._get_comic_dir(comic.id)
            if comic_dir and os.path.isdir(comic_dir):
                return self._normalize_display_path(comic_dir), "local_dir"
        except Exception:
            pass

        source_path = self._normalize_display_path(getattr(comic, "import_source", ""))
        if source_path:
            return source_path, "source"
        return "", ""

    def _refresh_comic_persisted_metadata(self, comic: Any, *, source: str) -> bool:
        if not comic:
            return False

        payload = comic.to_dict() if hasattr(comic, "to_dict") else dict(comic or {})
        comic_id = str(payload.get("id") or "").strip()
        platform_name = str(payload.get("platform") or "").strip()
        plugin_id = str(payload.get("plugin_id") or "").strip()

        if comic_id and not comic_id.upper().startswith("LOCAL"):
            resolved_platform, _original_id, manifest, _host_prefix = self._resolve_comic_platform_context(comic_id)
            if resolved_platform:
                platform_name = platform_name or str(resolved_platform or "").strip()
            if manifest is not None and not plugin_id:
                plugin_id = str(getattr(manifest, "plugin_id", "") or "").strip()

        storage_path = ""
        storage_kind = str(payload.get("storage_path_kind") or "").strip()
        if source == "local":
            storage_path, resolved_kind = self._resolve_comic_storage_path(comic if hasattr(comic, "id") else Comic.from_dict(payload))
            storage_kind = resolved_kind or storage_kind
        else:
            try:
                from infrastructure.recommendation_cache_manager import recommendation_cache_manager

                storage_path = recommendation_cache_manager._get_comic_cache_dir(comic_id)
                storage_kind = storage_kind or "preview_cache_dir"
            except Exception:
                storage_path = ""

        updates = self._build_comic_persisted_metadata(
            payload,
            storage_path=storage_path,
            storage_kind=storage_kind,
            platform_name=platform_name,
            plugin_id=plugin_id,
        )
        return self._apply_persisted_fields(comic, updates)

    @staticmethod
    def _is_missing_cover_path(cover_path: str) -> bool:
        normalized = str(cover_path or "").strip()
        if not normalized:
            return True
        return normalized == "/static/default/default_cover.jpg"

    @staticmethod
    def _build_page1_cover_url(comic_id: str) -> str:
        return f"/api/v1/comic/image?comic_id={comic_id}&page_num=1"

    @staticmethod
    def _is_local_import_comic_id(comic_id: str) -> bool:
        try:
            _platform_key, original_id, _manifest = split_prefixed_id(comic_id, media_type="comic")
            original_id = str(original_id or "").strip().upper()
            return original_id.startswith("LOCAL")
        except Exception:
            return False

    def _generate_static_cover_from_soft_ref(self, comic_id: str) -> str:
        from application.softref_reader_protocol import require_softref_reader
        from core.constants import COVER_DIR

        try:
            softref_comic_reader = require_softref_reader("comic")
            stream, mimetype = softref_comic_reader.get_image_stream(comic_id, 1)
            image_bytes = stream.read() if stream else b""
            if not image_bytes:
                return ""

            _platform_key, original_id, _manifest, cover_prefix = self._resolve_comic_platform_context(comic_id)
            cover_prefix = cover_prefix or str(_platform_key or "").strip().upper()
            if not cover_prefix:
                return ""
            cover_dir = os.path.join(COVER_DIR, cover_prefix)
            os.makedirs(cover_dir, exist_ok=True)
            lowered_mime = str(mimetype or "").lower()
            suffix = ".jpg"
            if "png" in lowered_mime:
                suffix = ".png"
            elif "webp" in lowered_mime:
                suffix = ".webp"

            cover_abs_path = os.path.join(cover_dir, f"{original_id}{suffix}")
            with open(cover_abs_path, "wb") as f:
                f.write(image_bytes)

            if not os.path.exists(cover_abs_path):
                return ""
            return f"/static/cover/{cover_prefix}/{original_id}{suffix}"
        except Exception as e:
            error_logger.error(f"Generate soft_ref cover failed: {comic_id}, {e}")
            return ""

    def _repair_soft_ref_cover_for_record(self, comic_data: dict) -> tuple:
        if not isinstance(comic_data, dict):
            return False, False, False
        if not self._is_soft_ref_storage_mode(comic_data.get("storage_mode", "")):
            return False, False, False

        comic_id = str(comic_data.get("id") or "").strip()
        if not comic_id:
            app_logger.debug("[comic-cover-repair] soft-ref branch skipped: missing comic id")
            return False, False, False

        current_cover = str(comic_data.get("cover_path") or "").strip()
        app_logger.debug(
            "[comic-cover-repair] soft-ref inspect comic_id=%s current_cover=%r",
            comic_id,
            current_cover,
        )
        if current_cover.startswith("/static/cover/"):
            from core.constants import COVER_DIR

            relative_cover = current_cover[len("/static/cover/") :].replace("/", os.sep)
            local_cover_path = os.path.join(COVER_DIR, relative_cover)
            file_state = self._debug_cover_file_state(local_cover_path)
            app_logger.debug(
                "[comic-cover-repair] soft-ref static cover state comic_id=%s state=%s",
                comic_id,
                file_state,
            )
            if file_state["is_file"] and file_state["size"] > 0:
                app_logger.debug("[comic-cover-repair] soft-ref accepted existing static cover comic_id=%s", comic_id)
                return False, False, False

        static_cover = self._generate_static_cover_from_soft_ref(comic_id)
        app_logger.debug(
            "[comic-cover-repair] soft-ref generated candidate comic_id=%s candidate=%r",
            comic_id,
            static_cover,
        )
        if static_cover:
            if current_cover == static_cover:
                app_logger.debug("[comic-cover-repair] soft-ref candidate equals current path comic_id=%s", comic_id)
                return False, False, False
            comic_data["cover_path"] = static_cover
            return True, True, False

        fallback_cover = self._build_page1_cover_url(comic_id)
        app_logger.debug(
            "[comic-cover-repair] soft-ref fallback evaluation comic_id=%s current_missing=%s fallback=%r",
            comic_id,
            self._is_missing_cover_path(current_cover),
            fallback_cover,
        )
        if self._is_missing_cover_path(current_cover) and current_cover != fallback_cover:
            comic_data["cover_path"] = fallback_cover
            return True, False, True

        return False, False, False

    def _repair_local_import_cover_for_record(self, comic_data: dict) -> tuple:
        if not isinstance(comic_data, dict):
            return False, False

        comic_id = str(comic_data.get("id") or "").strip()
        if not comic_id or not self._is_local_import_comic_id(comic_id):
            app_logger.debug("[comic-cover-repair] local-import branch skipped comic_id=%s", comic_id)
            return False, False

        from utils.file_parser import file_parser
        from utils.image_handler import ImageHandler

        try:
            image_paths = file_parser.parse_comic_images(comic_id)
            app_logger.debug(
                "[comic-cover-repair] local-import pages comic_id=%s count=%s first=%r",
                comic_id,
                len(image_paths),
                image_paths[0] if image_paths else "",
            )
        except Exception as exc:
            app_logger.debug("[comic-cover-repair] local-import page scan failed comic_id=%s error=%r", comic_id, exc)
            image_paths = []

        next_cover = ""
        if image_paths:
            generated_cover = ImageHandler().generate_cover(comic_id, image_paths[0])
            if generated_cover and generated_cover != "/static/default/default_cover.jpg":
                next_cover = generated_cover
            else:
                next_cover = self._build_page1_cover_url(comic_id)
        elif self._is_missing_cover_path(comic_data.get("cover_path", "")):
            # 数据存在但图片目录暂不可读时，仍给出可读接口兜底，避免列表空白。
            next_cover = self._build_page1_cover_url(comic_id)

        if not next_cover:
            app_logger.debug(
                "[comic-cover-repair] local-import no candidate comic_id=%s current_cover=%r",
                comic_id,
                comic_data.get("cover_path"),
            )
            return False, False
        if str(comic_data.get("cover_path") or "").strip() == next_cover:
            app_logger.debug("[comic-cover-repair] local-import candidate equals current path comic_id=%s", comic_id)
            return False, False

        comic_data["cover_path"] = next_cover
        return True, True

    def _cleanup_comic_files(self, comic):
        """清理漫画相关的所有文件"""
        import shutil
        from core.constants import COVER_DIR
        from utils.file_parser import file_parser

        pictures_dir = None
        try:
            pictures_dir = file_parser._get_comic_dir(comic.id)
        except Exception as e:
            error_logger.error(f"推断漫画图片目录失败: {e}")
        
        if pictures_dir and os.path.exists(pictures_dir):
            try:
                shutil.rmtree(pictures_dir)
                app_logger.info(f"已删除漫画图片目录: {pictures_dir}")
            except Exception as e:
                error_logger.error(f"删除漫画图片目录失败: {e}")
        
        if comic.cover_path:
            # 移除开头的 / (如果是 web 路径)
            relative_path = comic.cover_path.lstrip('/')
            # 如果路径包含 static/cover，也尝试移除（因为 COVER_DIR 可能已经指向 static/cover）
            # 这里假设 COVER_DIR 是绝对路径，指向 static/cover
            if relative_path.startswith('static/cover/'):
                relative_path = relative_path.replace('static/cover/', '', 1)
            
            cover_path_full = os.path.join(COVER_DIR, relative_path)
            if os.path.exists(cover_path_full):
                try:
                    os.remove(cover_path_full)
                    app_logger.info(f"已删除漫画封面: {cover_path_full}")
                except Exception as e:
                    error_logger.error(f"删除漫画封面失败: {e}")
    
    def batch_delete_permanently(self, comic_ids: List[str]) -> ServiceResult:
        """批量永久删除漫画"""
        try:
            if hasattr(self._comic_repo, "get_many_by_ids") and hasattr(self._comic_repo, "delete_many_by_ids"):
                for comic in self._comic_repo.get_many_by_ids(comic_ids):
                    self._cleanup_comic_files(comic)
                deleted_count = self._comic_repo.delete_many_by_ids(comic_ids)
            else:
                deleted_count = 0
                for comic_id in comic_ids:
                    comic = self._comic_repo.get_by_id(comic_id)
                    if comic:
                        self._cleanup_comic_files(comic)
                    if self._comic_repo.delete(comic_id):
                        deleted_count += 1
            
            if deleted_count == 0:
                return ServiceResult.error("没有找到有效的漫画")
            
            app_logger.info(f"批量永久删除成功: {deleted_count}个漫画")
            return ServiceResult.ok({"deleted_count": deleted_count}, f"已永久删除{deleted_count}个漫画")
        except Exception as e:
            error_logger.error(f"批量永久删除失败: {e}")
            return ServiceResult.error("批量永久删除失败")
    
    def _ensure_cover(self, comic: Comic):
        """
        确保漫画有可用封面：
        - 如果本地封面文件不存在，则尝试用第 1 张图片生成封面
        - 成功后会更新并持久化 cover_path
        """
        from core.constants import COVER_DIR
        from utils.file_parser import file_parser
        from utils.image_handler import ImageHandler

        if self._is_soft_ref_storage_mode(getattr(comic, "storage_mode", "")):
            if self._is_missing_cover_path(comic.cover_path):
                fallback_cover_path = self._build_page1_cover_url(comic.id)
                if comic.cover_path != fallback_cover_path:
                    comic.cover_path = fallback_cover_path
                    self._comic_repo.save(comic)
            return
        
        platform_key, original_id, _manifest, host_prefix = self._resolve_comic_platform_context(comic.id)
        if not platform_key or not original_id:
            return

        cover_dir = os.path.join(COVER_DIR, host_prefix)
        expected_prefix = host_prefix
        
        cover_full_path = os.path.join(cover_dir, f"{original_id}.jpg")
        
        # 如果本地封面文件已经存在，只需确保 cover_path 正确即可
        if os.path.exists(cover_full_path):
            expected_url = f"/static/cover/{expected_prefix}/{original_id}.jpg"
            if comic.cover_path != expected_url:
                comic.cover_path = expected_url
                self._comic_repo.save(comic)
            return
        
        # 本地没有封面文件：用第 1 张图片生成封面
        image_paths = file_parser.parse_comic_images(comic.id)
        if not image_paths:
            return
        
        handler = ImageHandler()
        new_cover_path = handler.generate_cover(comic.id, image_paths[0])
        if not new_cover_path or new_cover_path == "/static/default/default_cover.jpg":
            fallback_cover_path = f"/api/v1/comic/image?comic_id={comic.id}&page_num=1"
            if comic.cover_path != fallback_cover_path:
                comic.cover_path = fallback_cover_path
                self._comic_repo.save(comic)
            return

        if comic.cover_path != new_cover_path:
            comic.cover_path = new_cover_path
            self._comic_repo.save(comic)

    def _get_local_page_count(self, comic_id: str) -> int:
        """Count local downloaded image pages."""
        try:
            from utils.file_parser import file_parser
            return normalize_total_page(len(file_parser.parse_comic_images(comic_id)), default=0)
        except Exception as e:
            error_logger.error(f"Count local pages failed: {comic_id}, {e}")
            return 0

    def _extract_remote_total_page(self, meta_data: dict) -> int:
        """Extract remote total pages from adapter meta response."""
        return extract_remote_total_page(meta_data)

    @staticmethod
    def _resolve_comic_platform_context(comic_id: str):
        platform_key, original_id, manifest = split_prefixed_id(comic_id, media_type="comic")
        host_prefix = resolve_manifest_host_prefix(manifest, fallback=platform_key)
        return platform_key, original_id, manifest, host_prefix

    @staticmethod
    def _list_comic_search_platforms() -> List[str]:
        platform_keys: List[str] = []
        seen = set()
        for manifest in get_protocol_gateway().list_manifests(media_type="comic", capability="catalog.search"):
            platform_key = resolve_manifest_platform_label(manifest, fallback=manifest.config_key)
            normalized_key = str(platform_key or "").strip().upper()
            if not normalized_key or normalized_key in seen:
                continue
            seen.add(normalized_key)
            platform_keys.append(normalized_key)
        return platform_keys

    @staticmethod
    def _count_platform_match(counter_map: Dict[str, int], platform_key: str) -> None:
        normalized_key = str(platform_key or "").strip().upper()
        if not normalized_key:
            return
        counter_map[normalized_key] = int(counter_map.get(normalized_key, 0)) + 1

    @staticmethod
    def _payload_field_has_value(payload: Dict[str, Any], field_name: str) -> bool:
        value = payload.get(field_name)
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (list, tuple, set, dict)):
            return len(value) > 0
        return value is not None

    @classmethod
    def _should_skip_remote_detail(cls, manifest, first_album: Dict[str, Any]) -> bool:
        if manifest is None or not hasattr(manifest, "get_capability_entry"):
            return False

        search_entry = dict(manifest.get_capability_entry("catalog.search") or {})
        detail_policy = dict(search_entry.get("result_detail_policy") or {})
        mode = str(detail_policy.get("mode") or "").strip().lower()
        fields = [
            str(item or "").strip()
            for item in (detail_policy.get("fields") or [])
            if str(item or "").strip()
        ]

        if mode in {"search_payload", "search_payload_only", "prefer_search_payload"}:
            return True

        if mode == "search_payload_if_fields_present":
            if not fields:
                return False
            return all(cls._payload_field_has_value(first_album, field_name) for field_name in fields)

        return False

    def _get_download_dir(self, platform):
        from core.constants import COMIC_DIR

        platform_key = str(getattr(platform, "value", platform) or "").strip()
        manifest = resolve_platform_manifest(platform_key, media_type="comic") if platform_key else None
        download_dir = build_platform_root_dir(COMIC_DIR, manifest=manifest, platform_name=platform_key)
        return download_dir if download_dir else None

    def _sync_cover_for_record(self, comic_data: dict, platform_service) -> tuple:
        """
        Ensure local cover file and web cover_path for one record.
        Returns: (downloaded_cover, updated_cover_path)
        """
        from core.constants import COVER_DIR

        if self._is_soft_ref_storage_mode(comic_data.get("storage_mode", "")):
            app_logger.debug("[comic-cover-repair] remote sync skipped for soft-ref comic_id=%s", comic_data.get("id"))
            return False, False

        if self._is_local_import_comic_id(comic_data.get("id", "")):
            app_logger.debug("[comic-cover-repair] remote sync redirected to local-import comic_id=%s", comic_data.get("id"))
            updated, _ = self._repair_local_import_cover_for_record(comic_data)
            return False, updated

        comic_id = comic_data.get("id")
        platform_key, original_id, _manifest, host_prefix = self._resolve_comic_platform_context(comic_id)
        if not platform_key or not original_id:
            app_logger.warning(
                "[comic-cover-repair] remote sync cannot resolve platform comic_id=%s",
                comic_id,
            )
            return False, False

        cover_dir = os.path.join(COVER_DIR, host_prefix)
        cover_prefix = host_prefix
        cover_file = os.path.join(cover_dir, f"{original_id}.jpg")
        cover_url = f"/static/cover/{cover_prefix}/{original_id}.jpg"

        downloaded = False
        updated = False
        app_logger.debug(
            "[comic-cover-repair] remote sync inspect comic_id=%s platform=%s original_id=%s cover_file=%r exists=%s current_cover=%r expected_url=%r",
            comic_id,
            platform_key,
            original_id,
            cover_file,
            os.path.isfile(cover_file),
            comic_data.get("cover_path"),
            cover_url,
        )

        if not os.path.exists(cover_file):
            _, success = platform_service.download_cover(
                platform_key,
                original_id,
                save_path=cover_file,
                show_progress=False
            )
            downloaded = bool(success and os.path.exists(cover_file))
            download_state = self._debug_cover_file_state(cover_file)
            app_logger.debug(
                "[comic-cover-repair] remote cover download result comic_id=%s success=%s state=%s",
                comic_id,
                success,
                download_state,
            )
        else:
            app_logger.debug("[comic-cover-repair] remote cover download skipped existing file comic_id=%s", comic_id)

        if os.path.exists(cover_file) and comic_data.get("cover_path") != cover_url:
            comic_data["cover_path"] = cover_url
            updated = True

        return downloaded, updated

    def repair_single_cover(self, comic_id: str, *, source: str = "local") -> ServiceResult:
        """Repair cover for one local or preview-library comic record."""
        normalized_id = str(comic_id or "").strip()
        source_key = str(source or "local").strip().lower()
        is_recommendation = source_key in {"preview", "recommendation", "recommendation_library"}
        app_logger.debug(
            "[comic-cover-repair] normalized request raw_id=%r comic_id=%s source=%s recommendation=%s",
            comic_id,
            normalized_id,
            source_key,
            is_recommendation,
        )
        if not normalized_id:
            return ServiceResult.error("missing parameter: comic_id")

        try:
            repo = self._recommendation_repo if is_recommendation else self._comic_repo
            record = repo.get_by_id(normalized_id)
            app_logger.debug(
                "[comic-cover-repair] record lookup comic_id=%s source=%s found=%s deleted=%s repo=%s",
                normalized_id,
                source_key,
                bool(record),
                bool(getattr(record, "is_deleted", False)) if record else False,
                type(repo).__name__,
            )
            if not record or getattr(record, "is_deleted", False):
                return ServiceResult.error("漫画不存在")

            before_cover_path = str(getattr(record, "cover_path", "") or "").strip()
            payload = record.to_dict()
            app_logger.debug(
                "[comic-cover-repair] before state comic_id=%s storage_mode=%r cover_path=%r cover_url=%r cover_path_local=%r",
                normalized_id,
                payload.get("storage_mode"),
                before_cover_path,
                payload.get("cover_url"),
                payload.get("cover_path_local"),
            )
            soft_ref_updated = False
            soft_ref_generated = False
            soft_ref_fallback = False

            if not is_recommendation:
                soft_ref_updated, soft_ref_generated, soft_ref_fallback = self._repair_soft_ref_cover_for_record(payload)
            else:
                app_logger.debug("[comic-cover-repair] soft-ref branch skipped for recommendation comic_id=%s", normalized_id)

            if not soft_ref_updated:
                if not is_recommendation and self._is_local_import_comic_id(normalized_id):
                    app_logger.debug("[comic-cover-repair] selecting local-import repair branch comic_id=%s", normalized_id)
                    cover_updated, _ = self._repair_local_import_cover_for_record(payload)
                    downloaded = False
                else:
                    app_logger.debug("[comic-cover-repair] selecting remote cover sync branch comic_id=%s", normalized_id)
                    from protocol.platform_service import get_platform_service

                    platform_service = get_platform_service()
                    downloaded, cover_updated = self._sync_cover_for_record(payload, platform_service)
            else:
                app_logger.debug(
                    "[comic-cover-repair] selecting soft-ref result branch comic_id=%s generated=%s fallback=%s",
                    normalized_id,
                    soft_ref_generated,
                    soft_ref_fallback,
                )
                downloaded = soft_ref_generated
                cover_updated = True

            after_cover_path = str(payload.get("cover_path") or "").strip()
            changed = after_cover_path != before_cover_path
            app_logger.debug(
                "[comic-cover-repair] after state comic_id=%s before=%r after=%r changed=%s downloaded=%s updated=%s",
                normalized_id,
                before_cover_path,
                after_cover_path,
                changed,
                downloaded,
                cover_updated,
            )
            if changed:
                record.cover_path = after_cover_path
                saved = repo.save(record)
                app_logger.debug("[comic-cover-repair] persistence result comic_id=%s saved=%s", normalized_id, saved)
                if not saved:
                    return ServiceResult.error("封面修复结果保存失败")

            app_logger.debug(
                "[comic-cover-repair] final decision comic_id=%s needs_repair=%s message=%s",
                normalized_id,
                bool(changed or cover_updated),
                "封面修复完成" if changed or cover_updated else "封面无需修复",
            )
            return ServiceResult.ok(
                {
                    "comic_id": normalized_id,
                    "source": "preview" if is_recommendation else "local",
                    "cover_path": after_cover_path,
                    "previous_cover_path": before_cover_path,
                    "downloaded_cover": bool(downloaded),
                    "updated_cover_path": bool(changed or cover_updated),
                    "changed": bool(changed),
                    "soft_ref_generated_cover": bool(soft_ref_generated),
                    "soft_ref_fallback_cover": bool(soft_ref_fallback),
                },
                "封面修复完成" if changed or cover_updated else "封面无需修复",
            )
        except Exception as e:
            error_logger.exception("Repair single comic cover failed: %s, source=%s, %s", normalized_id, source_key, e)
            return ServiceResult.error("封面修复失败")

    @staticmethod
    def _strip_bracket_segments(raw_title: str) -> str:
        text = str(raw_title or "")
        if not text:
            return ""

        patterns = (
            r"\([^()]*\)",
            r"（[^（）]*）",
            r"\[[^\[\]]*\]",
            r"【[^【】]*】",
            r"\{[^{}]*\}",
            r"＜[^＜＞]*＞",
            r"<[^<>]*>",
        )

        previous = None
        current = text
        while previous != current:
            previous = current
            for pattern in patterns:
                current = re.sub(pattern, "", current)
        return current

    @classmethod
    def _normalize_title_for_compare(cls, raw_title: str) -> str:
        text = cls._strip_bracket_segments(raw_title)
        text = re.sub(r"\s+", "", text).strip().lower()
        return text

    @staticmethod
    def _chinese_numeral_to_int(raw_value: str) -> Optional[int]:
        text = str(raw_value or "").strip()
        if not text:
            return None
        if text.isdigit():
            return int(text)

        digits = {
            "零": 0,
            "〇": 0,
            "一": 1,
            "二": 2,
            "两": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }
        units = {"十": 10, "百": 100, "千": 1000}

        total = 0
        current_digit = 0
        has_value = False
        for char in text:
            if char in digits:
                current_digit = digits[char]
                has_value = True
                continue
            if char in units:
                has_value = True
                if current_digit == 0:
                    current_digit = 1
                total += current_digit * units[char]
                current_digit = 0
                continue
            return None

        if not has_value:
            return None
        total += current_digit
        return total if total > 0 else None

    @classmethod
    def _extract_chapter_signature(cls, raw_title: str) -> str:
        title_text = cls._strip_bracket_segments(raw_title)
        if not title_text:
            return ""
        text = title_text.lower()

        token_list: List[str] = []

        for match in re.finditer(r"第\s*([0-9零〇一二两三四五六七八九十百千]+)\s*(章|话|回|卷|册|集)", text):
            raw_num = str(match.group(1) or "").strip()
            suffix = str(match.group(2) or "").strip()
            normalized_num = cls._chinese_numeral_to_int(raw_num)
            number_text = str(normalized_num) if normalized_num is not None else raw_num
            if suffix and number_text:
                token_list.append(f"{suffix}:{number_text}")

        for match in re.finditer(r"(上|中|下|前|后)\s*(卷|册|篇|部)", text):
            position = str(match.group(1) or "").strip()
            category = str(match.group(2) or "").strip()
            if position and category:
                token_list.append(f"{category}:{position}")

        for match in re.finditer(r"\b(vol(?:ume)?|ch(?:apter)?|ep(?:isode)?)\s*\.?\s*([0-9]+)\b", text):
            raw_prefix = str(match.group(1) or "").strip().lower()
            number_text = str(match.group(2) or "").strip()
            if not number_text:
                continue
            if raw_prefix.startswith("vol"):
                prefix = "vol"
            elif raw_prefix.startswith("ch"):
                prefix = "ch"
            else:
                prefix = "ep"
            token_list.append(f"{prefix}:{number_text}")

        for match in re.finditer(r"\b([0-9]+)\s*(卷|册|章|话|回|集)\b", text):
            number_text = str(match.group(1) or "").strip()
            suffix = str(match.group(2) or "").strip()
            if suffix and number_text:
                token_list.append(f"{suffix}:{number_text}")

        unique_tokens: List[str] = []
        seen_tokens = set()
        for token in token_list:
            normalized_token = str(token or "").strip().lower()
            if not normalized_token or normalized_token in seen_tokens:
                continue
            seen_tokens.add(normalized_token)
            unique_tokens.append(normalized_token)

        return "|".join(unique_tokens)

    @classmethod
    def _build_dedupe_key(cls, raw_title: str) -> Tuple[str, str]:
        clean_title = cls._normalize_title_for_compare(raw_title)
        chapter_signature = cls._extract_chapter_signature(raw_title)
        chapter_key = chapter_signature or "__no_chapter__"
        return clean_title, chapter_key

    def _deduplicate_records_by_title(self, records: List[dict]) -> Dict[str, Any]:
        grouped: Dict[Tuple[str, str], List[dict]] = {}
        stats = {
            "total_records": len(records),
            "candidate_records": 0,
            "skipped_deleted_records": 0,
            "skipped_invalid_title_records": 0,
            "duplicate_groups": 0,
            "kept_records": 0,
            "moved_to_trash": 0,
            "moved_ids": [],
        }

        for record in records:
            if not isinstance(record, dict):
                stats["skipped_invalid_title_records"] += 1
                continue

            if bool(record.get("is_deleted", False)):
                stats["skipped_deleted_records"] += 1
                continue

            clean_title, chapter_key = self._build_dedupe_key(record.get("title", ""))
            if not clean_title:
                stats["skipped_invalid_title_records"] += 1
                continue

            stats["candidate_records"] += 1
            grouped.setdefault((clean_title, chapter_key), []).append(record)

        for group_records in grouped.values():
            if len(group_records) <= 1:
                continue
            stats["duplicate_groups"] += 1
            stats["kept_records"] += 1
            for duplicate in group_records[1:]:
                if bool(duplicate.get("is_deleted", False)):
                    continue
                duplicate["is_deleted"] = True
                stats["moved_to_trash"] += 1
                duplicate_id = str(duplicate.get("id") or "").strip()
                if duplicate_id:
                    stats["moved_ids"].append(duplicate_id)

        return stats

    def organize_deduplicate_by_title(self) -> ServiceResult:
        try:
            home_records = self._comic_document_repo.read_items()
            home_stats = self._deduplicate_records_by_title(home_records)
            if not self._comic_document_repo.write_items(home_records):
                return ServiceResult.error("Failed to write home database")

            rec_records = self._recommendation_document_repo.read_items()
            rec_stats = self._deduplicate_records_by_title(rec_records)
            if not self._recommendation_document_repo.write_items(rec_records):
                return ServiceResult.error("Failed to write recommendation database")

            moved_total = int(home_stats.get("moved_to_trash", 0)) + int(rec_stats.get("moved_to_trash", 0))
            summary = (
                f"查重完成：本地库移入回收站 {home_stats.get('moved_to_trash', 0)} 项，"
                f"预览库移入回收站 {rec_stats.get('moved_to_trash', 0)} 项，"
                f"合计 {moved_total} 项"
            )

            return ServiceResult.ok(
                {
                    "home": home_stats,
                    "recommendation": rec_stats,
                    "summary": summary,
                },
                "Deduplicate completed",
            )
        except Exception as e:
            error_logger.error(f"Organize deduplicate failed: {e}")
            return ServiceResult.error("Deduplicate failed")

    @staticmethod
    def _normalize_tag_name(raw_name: Any) -> str:
        text = str(raw_name or "").strip()
        if not text:
            return ""
        text = re.sub(r"\s+", " ", text)
        return text

    def _build_comic_tag_lookup(self, tags_data: dict) -> Tuple[Dict[str, str], int]:
        tag_name_to_id: Dict[str, str] = {}
        max_tag_num = 0
        tag_items = tags_data.get("tags", [])
        if not isinstance(tag_items, list):
            tag_items = []
            tags_data["tags"] = tag_items

        for tag in tag_items:
            if not isinstance(tag, dict):
                continue
            tag_name = self._normalize_tag_name(tag.get("name", ""))
            tag_id = str(tag.get("id") or "").strip()
            if not tag_name or not tag_id:
                continue

            content_type = str(tag.get("content_type", ContentType.COMIC.value) or "").strip().lower()
            if content_type not in {ContentType.COMIC.value, ContentType.VIDEO.value}:
                content_type = ContentType.COMIC.value
            if content_type != ContentType.COMIC.value:
                continue

            tag_key = tag_name.lower()
            if tag_key not in tag_name_to_id:
                tag_name_to_id[tag_key] = tag_id

            if tag_id.startswith("tag_"):
                try:
                    tag_num = int(tag_id[4:])
                    max_tag_num = max(max_tag_num, tag_num)
                except Exception:
                    continue

        return tag_name_to_id, max_tag_num

    def _ensure_comic_tags_for_record(
        self,
        comic_data: dict,
        raw_tag_names: List[Any],
        tags_data: dict,
        tag_name_to_id: Dict[str, str],
        max_tag_num_holder: List[int],
    ) -> Tuple[int, int]:
        if not isinstance(comic_data, dict):
            return 0, 0

        normalized_tag_names: List[str] = []
        seen_names = set()
        for raw_tag_name in raw_tag_names or []:
            tag_name = self._normalize_tag_name(raw_tag_name)
            if not tag_name:
                continue
            tag_key = tag_name.lower()
            if tag_key in seen_names:
                continue
            seen_names.add(tag_key)
            normalized_tag_names.append(tag_name)

        if not normalized_tag_names:
            return 0, 0

        tag_items = tags_data.setdefault("tags", [])
        if not isinstance(tag_items, list):
            tag_items = []
            tags_data["tags"] = tag_items

        created_count = 0
        append_ids: List[str] = []

        for tag_name in normalized_tag_names:
            tag_key = tag_name.lower()
            tag_id = tag_name_to_id.get(tag_key, "")
            if not tag_id:
                max_tag_num_holder[0] += 1
                tag_id = f"tag_{max_tag_num_holder[0]:03d}"
                tag_name_to_id[tag_key] = tag_id
                tag_items.append(
                    {
                        "id": tag_id,
                        "name": tag_name,
                        "content_type": ContentType.COMIC.value,
                        "create_time": get_current_time(),
                    }
                )
                created_count += 1
            append_ids.append(tag_id)

        existing_tag_ids = comic_data.get("tag_ids", [])
        if not isinstance(existing_tag_ids, list):
            existing_tag_ids = []
        merged_tag_ids = list(existing_tag_ids)
        bound_count = 0
        for tag_id in append_ids:
            if tag_id in merged_tag_ids:
                continue
            merged_tag_ids.append(tag_id)
            bound_count += 1

        comic_data["tag_ids"] = merged_tag_ids
        return created_count, bound_count

    def _match_first_search_result(self, platform_service, platform, clean_title: str, chapter_key: str) -> Dict[str, Any]:
        if not clean_title:
            return {}

        # Use lightweight search and only inspect the first candidate, then fetch detail for that one item.
        search_result = platform_service.search_albums(platform, clean_title, max_pages=1, fast_mode=True) or {}
        albums = search_result.get("albums") or []
        if not albums or not isinstance(albums[0], dict):
            return {}

        first_album = albums[0]
        remote_album_id = str(first_album.get("album_id") or first_album.get("id") or "").strip()
        if not remote_album_id:
            return {}

        platform_value = str(getattr(platform, "value", platform) or "").strip().upper()
        manifest = resolve_platform_manifest(platform_value, media_type="comic") if platform_value else None
        detail = first_album
        skip_remote_detail = self._should_skip_remote_detail(manifest, first_album)
        app_logger.info(
            f"local metadata first hit: platform={platform_value}, album_id={remote_album_id}, "
            f"title={str(first_album.get('title') or '')[:80]}, skip_remote_detail={skip_remote_detail}"
        )

        try:
            if not skip_remote_detail:
                detail_result = platform_service.get_album_by_id(platform, remote_album_id) or {}
                detail_albums = detail_result.get("albums") or []
                if detail_albums and isinstance(detail_albums[0], dict):
                    detail = detail_albums[0]
        except Exception as detail_error:
            error_logger.error(
                f"Fetch remote detail failed: platform={getattr(platform, 'value', platform)}, album_id={remote_album_id}, error={detail_error}"
            )

        return {
            "platform": platform_value or getattr(platform, "value", str(platform)),
            "album_id": remote_album_id,
            "detail": detail,
        }

    def organize_enrich_local_metadata(self) -> ServiceResult:
        try:
            from core.runtime_profile import is_third_party_enabled

            home_records = self._comic_document_repo.read_items()

            search_platforms = self._list_comic_search_platforms()
            stats = {
                "total_records": len(home_records),
                "total_local_candidates": 0,
                "processed_candidates": 0,
                "skipped_deleted": 0,
                "skipped_already_enriched": 0,
                "skipped_invalid_title": 0,
                "skipped_no_match": 0,
                "skipped_third_party_disabled": 0,
                "search_platform_order": search_platforms,
                "matched_by_platform": {},
                "updated_records": 0,
                "updated_authors": 0,
                "updated_tag_bindings": 0,
                "created_tags": 0,
                "failed_records": 0,
                "updated_ids": [],
            }

            if not is_third_party_enabled():
                for comic in home_records:
                    if not isinstance(comic, dict):
                        continue
                    if bool(comic.get("is_deleted", False)):
                        continue
                    comic_id = str(comic.get("id") or "").strip()
                    if not self._is_local_import_comic_id(comic_id):
                        continue
                    stats["total_local_candidates"] += 1
                    stats["skipped_third_party_disabled"] += 1

                summary = f"LOCAL 补全跳过：当前运行配置关闭第三方能力，跳过 {stats['skipped_third_party_disabled']} 项"
                stats["summary"] = summary
                return ServiceResult.ok(stats, "Local metadata enrich skipped")

            from protocol.platform_service import get_platform_service

            platform_service = get_platform_service()
            tags_data = self._tag_document_repo.read_document()
            tag_name_to_id, max_tag_num = self._build_comic_tag_lookup(tags_data)
            max_tag_num_holder = [max_tag_num]
            tag_changed = False
            match_cache: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}

            for comic in home_records:
                if not isinstance(comic, dict):
                    continue

                if bool(comic.get("is_deleted", False)):
                    stats["skipped_deleted"] += 1
                    continue

                comic_id = str(comic.get("id") or "").strip()
                if not self._is_local_import_comic_id(comic_id):
                    continue

                stats["total_local_candidates"] += 1

                if bool(comic.get("local_metadata_enriched", False)):
                    stats["skipped_already_enriched"] += 1
                    continue

                clean_title, chapter_key = self._build_dedupe_key(comic.get("title", ""))
                if not clean_title:
                    stats["skipped_invalid_title"] += 1
                    continue

                stats["processed_candidates"] += 1
                matched = {}
                cache_key = (clean_title, chapter_key)
                if cache_key in match_cache:
                    cached = match_cache.get(cache_key)
                    matched = dict(cached) if isinstance(cached, dict) else {}
                else:
                    platform_errors = []
                    for platform_key in search_platforms:
                        try:
                            matched = self._match_first_search_result(platform_service, platform_key, clean_title, chapter_key)
                            if matched:
                                break
                        except Exception as match_error:
                            platform_errors.append(platform_key)
                            error_logger.error(
                                f"Match on comic platform failed: comic_id={comic_id}, "
                                f"platform={platform_key}, error={match_error}"
                            )

                    if not matched and platform_errors:
                        stats["failed_records"] += 1

                    match_cache[cache_key] = dict(matched) if isinstance(matched, dict) and matched else None

                if not matched:
                    stats["skipped_no_match"] += 1
                    continue

                matched_platform = str(matched.get("platform") or "").strip().upper()
                self._count_platform_match(stats["matched_by_platform"], matched_platform)

                detail = matched.get("detail") if isinstance(matched.get("detail"), dict) else {}
                updated = False

                remote_author = str(detail.get("author") or "").strip()
                if remote_author and remote_author != str(comic.get("author") or "").strip():
                    comic["author"] = remote_author
                    stats["updated_authors"] += 1
                    updated = True

                remote_tags = detail.get("tags") if isinstance(detail.get("tags"), list) else []
                created_count, bound_count = self._ensure_comic_tags_for_record(
                    comic,
                    remote_tags,
                    tags_data,
                    tag_name_to_id,
                    max_tag_num_holder,
                )
                if created_count > 0:
                    stats["created_tags"] += created_count
                    tag_changed = True
                    updated = True
                if bound_count > 0:
                    stats["updated_tag_bindings"] += bound_count
                    updated = True

                persisted_updated = self._apply_persisted_fields(
                    comic,
                    self._build_comic_persisted_metadata(
                        comic,
                        storage_path=self._resolve_comic_storage_path(Comic.from_dict(comic))[0],
                        storage_kind=self._resolve_comic_storage_path(Comic.from_dict(comic))[1],
                        platform_name=matched_platform,
                    ),
                )
                if persisted_updated:
                    updated = True

                comic["local_metadata_enriched"] = True
                if updated:
                    stats["updated_records"] += 1
                    if comic_id:
                        stats["updated_ids"].append(comic_id)

            if tag_changed:
                if not self._tag_document_repo.write_items(tags_data.get("tags", [])):
                    return ServiceResult.error("Failed to write tags database")

            if not self._comic_document_repo.write_items(home_records):
                return ServiceResult.error("Failed to write home database")

            summary = (
                f"LOCAL 补全完成：成功 {stats['updated_records']}，"
                f"无匹配 {stats['skipped_no_match']}，"
                f"已补全跳过 {stats['skipped_already_enriched']}，"
                f"新增标签 {stats['created_tags']}"
            )
            stats["summary"] = summary

            return ServiceResult.ok(stats, "Local metadata enrich completed")
        except Exception as e:
            error_logger.error(f"Organize enrich local metadata failed: {e}")
            return ServiceResult.error("Local metadata enrich failed")

    def _normalize_comic_remote_tags(self, raw_tags: Any) -> List[str]:
        if not isinstance(raw_tags, list):
            return []
        normalized: List[str] = []
        seen = set()
        for item in raw_tags:
            if isinstance(item, dict):
                name = self._normalize_tag_name(item.get("name") or item.get("tag") or "")
            else:
                name = self._normalize_tag_name(item)
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            normalized.append(name)
        return normalized

    def _ensure_comic_tags_for_entity(
        self,
        comic: Comic,
        remote_tags: Any,
        tag_name_to_id: Dict[str, str],
    ) -> Tuple[int, int]:
        remote_tag_names = self._normalize_comic_remote_tags(remote_tags)
        if not remote_tag_names:
            return 0, 0

        current_tag_ids = list(comic.tag_ids or [])
        created_count = 0
        bound_count = 0

        for tag_name in remote_tag_names:
            key = tag_name.lower()
            tag_id = tag_name_to_id.get(key, "")
            if not tag_id:
                created_tag = self._tag_repo.create(tag_name, ContentType.COMIC)
                if created_tag:
                    tag_id = created_tag.id
                    tag_name_to_id[key] = tag_id
                    created_count += 1
                else:
                    comic_tags = self._tag_repo.get_all(ContentType.COMIC)
                    for tag in comic_tags:
                        if self._normalize_tag_name(tag.name).lower() == key:
                            tag_id = tag.id
                            tag_name_to_id[key] = tag_id
                            break

            if not tag_id:
                continue
            if tag_id in current_tag_ids:
                continue
            current_tag_ids.append(tag_id)
            bound_count += 1

        if bound_count > 0:
            comic.tag_ids = current_tag_ids
        return created_count, bound_count

    def refresh_local_comic_metadata(self, comic_id: str) -> ServiceResult:
        try:
            from core.runtime_profile import is_third_party_enabled

            target_comic_id = str(comic_id or "").strip()
            if not target_comic_id:
                return ServiceResult.error("missing parameter: comic_id")

            comic = self._comic_repo.get_by_id(target_comic_id)
            if not comic:
                return ServiceResult.error("comic not found")
            if bool(comic.is_deleted):
                return ServiceResult.error("comic is deleted")
            if not self._is_local_import_comic_id(comic.id):
                return ServiceResult.error("only LOCAL comics support metadata refresh")

            if not is_third_party_enabled():
                return ServiceResult.error("third-party integration is disabled in current runtime profile")

            clean_title, chapter_key = self._build_dedupe_key(comic.title or "")
            if not clean_title:
                return ServiceResult.error("comic title is invalid for metadata matching")

            from protocol.platform_service import get_platform_service
            platform_service = get_platform_service()
            search_platforms = self._list_comic_search_platforms()

            matched = {}
            matched_platform = ""
            for platform_key in search_platforms:
                try:
                    matched = self._match_first_search_result(platform_service, platform_key, clean_title, chapter_key)
                    if matched:
                        matched_platform = str(matched.get("platform") or platform_key).strip().upper()
                        break
                except Exception as match_error:
                    error_logger.error(
                        f"refresh local comic metadata match failed: comic_id={target_comic_id}, "
                        f"platform={platform_key}, error={match_error}"
                    )

            if not matched:
                return ServiceResult.error("no remote match found for current comic")

            detail = matched.get("detail") if isinstance(matched.get("detail"), dict) else {}

            updated_fields = 0
            remote_author = str(detail.get("author") or "").strip()
            if remote_author and remote_author != str(comic.author or "").strip():
                comic.author = remote_author
                updated_fields += 1

            comic_tags = self._tag_repo.get_all(ContentType.COMIC)
            tag_name_to_id = {
                self._normalize_tag_name(tag.name).lower(): tag.id
                for tag in comic_tags
                if self._normalize_tag_name(tag.name)
            }
            created_tags, bound_tags = self._ensure_comic_tags_for_entity(comic, detail.get("tags"), tag_name_to_id)
            if bound_tags > 0:
                updated_fields += 1

            if not bool(getattr(comic, "local_metadata_enriched", False)):
                comic.local_metadata_enriched = True
                updated_fields += 1

            persisted_updates = self._build_comic_persisted_metadata(
                comic.to_dict(),
                storage_path=self._resolve_comic_storage_path(comic)[0],
                storage_kind=self._resolve_comic_storage_path(comic)[1],
                platform_name=matched_platform,
            )
            if self._apply_persisted_fields(comic, persisted_updates):
                updated_fields += 1

            if not self._comic_repo.save(comic):
                return ServiceResult.error("save comic metadata failed")

            detail_result = self.get_comic_detail(comic.id)
            detail_payload = detail_result.data if detail_result.success else (comic.to_dict() if hasattr(comic, "to_dict") else {})
            if isinstance(detail_payload, dict):
                detail_payload["metadata_refresh"] = {
                    "matched_platform": matched_platform,
                    "updated_fields": updated_fields,
                    "created_tags": created_tags,
                    "bound_tags": bound_tags,
                }
            return ServiceResult.ok(detail_payload, "local comic metadata refreshed")
        except Exception as e:
            error_logger.error(f"refresh local comic metadata failed: {comic_id}, {e}")
            return ServiceResult.error("refresh local comic metadata failed")

    def check_comic_update(self, comic_id: str) -> ServiceResult:
        """Check whether remote comic has more pages than local files."""
        try:
            from protocol.platform_service import get_platform_service

            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("Comic not found")

            platform_key, original_id, _manifest, _host_prefix = self._resolve_comic_platform_context(comic_id)
            if not platform_key or not original_id:
                return ServiceResult.error("Current platform does not support update check")

            local_page_count = self._get_local_page_count(comic_id)
            db_total_page = normalize_total_page(comic.total_page, default=0)

            platform_service = get_platform_service()
            remote_meta = platform_service.get_album_by_id(platform_key, original_id)
            remote_total_page = self._extract_remote_total_page(remote_meta)
            if remote_total_page <= 0:
                return ServiceResult.error("Failed to get remote page count")

            payload = build_update_check_payload(
                content_id=comic_id,
                id_key="comic_id",
                db_total_page=db_total_page,
                known_page_count=local_page_count,
                remote_total_page=remote_total_page,
                known_page_key="local_page_count",
            )
            return ServiceResult.ok(payload, "Update check completed")
        except Exception as e:
            error_logger.error(f"Check comic update failed: {comic_id}, {e}")
            return ServiceResult.error("Update check failed")

    def download_comic_update(self, comic_id: str, force: bool = False) -> ServiceResult:
        """Download update and sync total_page with local file count."""
        try:
            from protocol.platform_service import get_platform_service

            comic = self._comic_repo.get_by_id(comic_id)
            if not comic:
                return ServiceResult.error("Comic not found")

            check_result = self.check_comic_update(comic_id)
            if not check_result.success:
                return check_result

            check_data = check_result.data or {}
            has_update = bool(check_data.get("has_update"))
            if not has_update and not force:
                return ServiceResult.error("No downloadable update found")

            platform_key, original_id, manifest, _host_prefix = self._resolve_comic_platform_context(comic_id)
            if not platform_key or not original_id:
                return ServiceResult.error("Current platform does not support update download")

            download_dir = self._get_download_dir(platform_key)
            if not download_dir:
                return ServiceResult.error("Download directory not found")

            platform_service = get_platform_service()
            kwargs = get_capability_default_params(manifest, "asset.bundle.fetch")

            _, success = platform_service.download_album(
                platform_key,
                original_id,
                download_dir=download_dir,
                show_progress=False,
                **kwargs
            )
            if not success:
                return ServiceResult.error("Update download failed")

            local_page_count = self._get_local_page_count(comic_id)
            if local_page_count <= 0:
                return ServiceResult.error("No local pages found after download")

            old_total_page = normalize_total_page(comic.total_page, default=0)
            old_current_page = normalize_total_page(comic.current_page, default=1)
            comic.total_page = local_page_count
            comic.current_page = max(1, min(old_current_page, local_page_count))

            if not self._comic_repo.save(comic):
                return ServiceResult.error("Failed to persist updated page count")

            try:
                self._ensure_cover(comic)
            except Exception as cover_error:
                error_logger.error(f"Ensure cover after update failed: {comic_id}, {cover_error}")

            return ServiceResult.ok({
                "comic_id": comic_id,
                "had_update": has_update,
                "old_total_page": old_total_page,
                "local_page_count": local_page_count,
                "current_page": comic.current_page
            }, "Update download completed")
        except Exception as e:
            error_logger.error(f"Download comic update failed: {comic_id}, {e}")
            return ServiceResult.error("Update download failed")

    def organize_database_v2(self) -> ServiceResult:
        """
        New organize flow:
        1) Repair missing covers for home/recommendation DB.
        2) Rewrite home comics total_page from local downloaded image count.
        3) Clamp current_page into [1, total_page] when local pages exist.
        """
        try:
            from protocol.platform_service import get_platform_service

            platform_service = get_platform_service()

            # Home DB
            home_comics = self._comic_document_repo.read_items()

            home_stats = {
                "total_comics": len(home_comics),
                "downloaded_covers": 0,
                "updated_cover_paths": 0,
                "soft_ref_generated_covers": 0,
                "soft_ref_fallback_covers": 0,
                "rewritten_total_pages": 0,
                "corrected_current_pages": 0,
                "skipped_empty_local_pages": 0,
                "failed_comics": 0,
                # keep legacy field for compatibility
                "re_downloaded_comics": 0
            }

            pending_page_clamps = []
            progress_store = None
            try:
                from infrastructure.persistence.progress_maintenance import (
                    discard_records,
                    finalize_clamp_record,
                    record_clamp_pending,
                )
                from infrastructure.persistence.reading_progress import get_default_progress_store

                progress_store = get_default_progress_store()
            except Exception as progress_import_error:
                error_logger.warning(f"初始化进度修正依赖失败: {progress_import_error}")

            for comic in home_comics:
                comic_id = comic.get("id", "")
                try:
                    soft_ref_updated, generated_static_cover, fallback_cover = self._repair_soft_ref_cover_for_record(comic)
                    if soft_ref_updated:
                        home_stats["updated_cover_paths"] += 1
                    if generated_static_cover:
                        home_stats["downloaded_covers"] += 1
                        home_stats["soft_ref_generated_covers"] += 1
                    if fallback_cover:
                        home_stats["soft_ref_fallback_covers"] += 1

                    if self._is_soft_ref_storage_mode(comic.get("storage_mode", "")):
                        continue

                    downloaded, cover_updated = self._sync_cover_for_record(comic, platform_service)
                    if downloaded:
                        home_stats["downloaded_covers"] += 1
                    if cover_updated:
                        home_stats["updated_cover_paths"] += 1

                    local_page_count = self._get_local_page_count(comic_id)
                    db_total_page = normalize_total_page(comic.get("total_page", 0), default=0)
                    db_current_page = normalize_total_page(comic.get("current_page", 1), default=1)

                    if local_page_count > 0:
                        if db_total_page != local_page_count:
                            comic["total_page"] = local_page_count
                            home_stats["rewritten_total_pages"] += 1

                        corrected_current = max(1, min(db_current_page, local_page_count))
                        if corrected_current != db_current_page:
                            comic["current_page"] = corrected_current
                            home_stats["corrected_current_pages"] += 1
                        if progress_store is not None:
                            try:
                                progress = progress_store.get_progress("local", comic_id)
                                record_id = record_clamp_pending(
                                    "local",
                                    comic_id,
                                    progress,
                                    local_page_count,
                                )
                                if record_id:
                                    pending_page_clamps.append(
                                        (comic_id, int(local_page_count), record_id)
                                    )
                            except Exception as progress_error:
                                error_logger.warning(
                                    f"记录进度页码修正失败: comic_id={comic_id}, {progress_error}"
                                )
                    else:
                        # Do not overwrite total_page to 0 when local files are not found.
                        home_stats["skipped_empty_local_pages"] += 1
                except Exception as item_error:
                    home_stats["failed_comics"] += 1
                    error_logger.error(f"Organize home comic failed: {comic_id}, {item_error}")

            if not self._comic_document_repo.write_items(home_comics):
                try:
                    discard_records([record_id for _cid, _total, record_id in pending_page_clamps])
                except Exception:
                    pass
                return ServiceResult.error("Failed to write home database")

            for clamp_comic_id, clamp_total, record_id in pending_page_clamps:
                try:
                    if progress_store is not None:
                        progress_store.clamp_progress("local", clamp_comic_id, clamp_total)
                except Exception as progress_error:
                    error_logger.warning(
                        f"修正漫画进度页码失败: comic_id={clamp_comic_id}, {progress_error}"
                    )
                else:
                    try:
                        finalize_clamp_record(record_id)
                    except Exception as progress_error:
                        error_logger.warning(
                            f"清理进度修正记录失败: comic_id={clamp_comic_id}, {progress_error}"
                        )

            # Recommendation DB (cover repair only)
            rec_comics = self._recommendation_document_repo.read_items()

            rec_stats = {
                "total_comics": len(rec_comics),
                "downloaded_covers": 0,
                "updated_cover_paths": 0,
                "failed_comics": 0
            }

            for comic in rec_comics:
                comic_id = comic.get("id", "")
                try:
                    downloaded, cover_updated = self._sync_cover_for_record(comic, platform_service)
                    if downloaded:
                        rec_stats["downloaded_covers"] += 1
                    if cover_updated:
                        rec_stats["updated_cover_paths"] += 1
                except Exception as item_error:
                    rec_stats["failed_comics"] += 1
                    error_logger.error(f"Organize recommendation comic failed: {comic_id}, {item_error}")

            if not self._recommendation_document_repo.write_items(rec_comics):
                return ServiceResult.error("Failed to write recommendation database")

            return ServiceResult.ok({
                "home": home_stats,
                "recommendation": rec_stats
            }, "Database organize completed")
        except Exception as e:
            error_logger.error(f"Organize database v2 failed: {e}")
            return ServiceResult.error("Database organize failed")

    def organize_refresh_persisted_metadata(self) -> ServiceResult:
        try:
            from infrastructure.persistence.repositories import RecommendationJsonRepository

            recommendation_repo = RecommendationJsonRepository()
            home_stats = {
                "total_records": 0,
                "updated_records": 0,
                "skipped_deleted": 0,
            }
            recommendation_stats = {
                "total_records": 0,
                "updated_records": 0,
                "skipped_deleted": 0,
            }

            updated_home = []
            updated_recommendations = []

            # 批量补全期间延迟并合并 catalog index 同步；落库合并为每库一次写
            with JsonStorage.defer_catalog_index_sync():
                for comic in self._comic_repo.get_all():
                    if not isinstance(comic, Comic):
                        continue
                    home_stats["total_records"] += 1
                    if bool(comic.is_deleted):
                        home_stats["skipped_deleted"] += 1
                        continue
                    if self._refresh_comic_persisted_metadata(comic, source="local"):
                        updated_home.append(comic)

                for recommendation in recommendation_repo.get_all():
                    recommendation_stats["total_records"] += 1
                    if bool(getattr(recommendation, "is_deleted", False)):
                        recommendation_stats["skipped_deleted"] += 1
                        continue
                    if self._refresh_comic_persisted_metadata(recommendation, source="recommendation"):
                        updated_recommendations.append(recommendation)

                if hasattr(self._comic_repo, "save_many"):
                    home_stats["updated_records"] = self._comic_repo.save_many(updated_home)
                else:
                    home_stats["updated_records"] = sum(1 for c in updated_home if self._comic_repo.save(c))

                if hasattr(recommendation_repo, "save_many"):
                    recommendation_stats["updated_records"] = recommendation_repo.save_many(updated_recommendations)
                else:
                    recommendation_stats["updated_records"] = sum(
                        1 for r in updated_recommendations if recommendation_repo.save(r)
                    )

            summary = (
                f"漫画新版元数据补全完成：本地库更新 {home_stats['updated_records']} 条，"
                f"预览库更新 {recommendation_stats['updated_records']} 条"
            )
            return ServiceResult.ok(
                {
                    "home": home_stats,
                    "recommendation": recommendation_stats,
                    "summary": summary,
                },
                "comic persisted metadata refresh completed",
            )
        except Exception as e:
            error_logger.error(f"refresh comic persisted metadata failed: {e}")
            return ServiceResult.error("refresh comic persisted metadata failed")
    
    def organize_database(self) -> ServiceResult:
        """兼容旧入口，统一转发到协议化的新整理流程。"""
        return self.organize_database_v2()
