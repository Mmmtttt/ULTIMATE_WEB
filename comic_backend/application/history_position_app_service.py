from __future__ import annotations

import math
import hashlib
from typing import Any, Dict, Mapping, Optional

from core.utils import get_current_time
from infrastructure.common.result import ServiceResult
from infrastructure.logger import error_logger
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.repositories.comic_repository_impl import ComicJsonRepository
from infrastructure.persistence.repositories.recommendation_repository_impl import RecommendationJsonRepository
from infrastructure.persistence.repositories.video_repository_impl import VideoJsonRepository
from infrastructure.persistence.repositories.video_recommendation_repository_impl import VideoRecommendationJsonRepository
from application.list_query_support import (
    extract_available_authors,
    filter_media_items,
    normalize_page,
    normalize_page_size,
)


class HistoryPositionAppService:
    """Persist independent bookmarks and resume positions."""

    VALID_KINDS = {"bookmark", "resume"}
    VALID_CONTENT_TYPES = {"comic", "video"}
    VALID_SOURCES = {"local", "preview"}

    def __init__(
        self,
        storage: Optional[JsonStorage] = None,
        comic_repository: Optional[Any] = None,
        recommendation_repository: Optional[Any] = None,
        video_repository: Optional[Any] = None,
        video_recommendation_repository: Optional[Any] = None,
    ):
        self._storage = storage or JsonStorage("history_positions_database.json")
        self._repositories: Mapping[tuple[str, str], Any] = {
            ("comic", "local"): comic_repository or ComicJsonRepository(),
            ("comic", "preview"): recommendation_repository or RecommendationJsonRepository(),
            ("video", "local"): video_repository or VideoJsonRepository(),
            ("video", "preview"): video_recommendation_repository or VideoRecommendationJsonRepository(),
        }

    def list_positions(self, content_type: str, kind: str, source: str = "", content_id: str = "") -> ServiceResult:
        normalized = self._normalize_query(content_type, kind, source, content_id)
        if isinstance(normalized, str):
            return ServiceResult.error(normalized)
        content_type, kind, source, content_id = normalized
        try:
            stored = self._read_items()
            items = []
            content_cache = {}
            for entry in stored:
                if entry.get("kind") != kind or entry.get("content_type") != content_type:
                    continue
                if source and entry.get("source") != source:
                    continue
                if content_id and entry.get("content_id") != content_id:
                    continue
                hydrated = self._hydrate(entry, content_cache)
                if hydrated:
                    items.append(hydrated)
            items.sort(key=lambda item: item["updated_at"], reverse=True)
            return ServiceResult.ok({"items": items})
        except Exception as exc:
            error_logger.error(f"读取书签/续看记录失败: {exc}")
            return ServiceResult.error("读取书签/续看记录失败")

    def list_bookmark_wall(self, payload: Dict[str, Any]) -> ServiceResult:
        """Return a filtered, paginated wall of comic bookmarks without per-item reads."""
        payload = payload if isinstance(payload, dict) else {}
        order = str(payload.get("order") or "latest").strip().lower()
        if order not in {"latest", "oldest", "random"}:
            return ServiceResult.error("order 必须是 latest、oldest 或 random")
        filters = payload.get("filters") or {}
        if not isinstance(filters, dict):
            return ServiceResult.error("filters 必须是对象")
        for name in ("include_tag_ids", "exclude_tag_ids", "authors", "list_ids"):
            if filters.get(name) is not None and not isinstance(filters[name], list):
                return ServiceResult.error(f"filters.{name} 必须是数组")
        min_score = filters.get("min_score")
        if min_score is not None:
            min_score = self._number(min_score)
            if min_score is None:
                return ServiceResult.error("min_score 必须是有效数值")

        try:
            stored = self._read_items()
            bookmarks = [
                entry for entry in stored
                if entry.get("kind") == "bookmark" and entry.get("content_type") == "comic"
                and entry.get("source") in self.VALID_SOURCES
                and str(entry.get("content_id") or "").strip()
            ]

            # A missing page cache is fine, but a removed work must not be exposed.
            ids_by_source = {
                source: {str(entry["content_id"]).strip() for entry in bookmarks if entry["source"] == source}
                for source in self.VALID_SOURCES
            }
            content_by_key = {}
            for source, content_ids in ids_by_source.items():
                repository = self._repositories[("comic", source)]
                if not content_ids:
                    continue
                if hasattr(repository, "get_many_by_ids"):
                    contents = repository.get_many_by_ids(list(content_ids))
                else:
                    contents = repository.get_all()
                for content in contents or []:
                    data = content.to_dict() if hasattr(content, "to_dict") else dict(content)
                    content_id = str(data.get("id") or "").strip()
                    if content_id in content_ids:
                        content_by_key[(source, content_id)] = data

            candidates = []
            for entry in bookmarks:
                source = entry["source"]
                content_id = str(entry["content_id"]).strip()
                data = content_by_key.get((source, content_id))
                if not data or data.get("is_deleted"):
                    continue
                item = dict(data or {})
                item.update({
                    "kind": "bookmark", "content_type": "comic", "source": source,
                    "content_id": content_id, "position": entry.get("position"),
                    "updated_at": str(entry.get("updated_at") or ""),
                })
                if "note" in entry:
                    item["note"] = entry["note"]
                candidates.append(item)

            filtered = filter_media_items(
                candidates,
                include_tags=filters.get("include_tag_ids"),
                exclude_tags=filters.get("exclude_tag_ids"),
                authors=filters.get("authors"),
                list_ids=filters.get("list_ids"),
                min_score=min_score,
                unread_only=bool(filters.get("unread_only", False)),
            )
            if filters.get("rules"):
                from application.media_rules import MediaRules
                predicates = {src: MediaRules(filters["rules"], "comic", src) for src in ("local", "preview")}
                filtered = [row for row in filtered if predicates[row["source"]].matches(row)]
            if order == "random":
                seed = str(payload.get("seed") or "")
                filtered.sort(key=lambda item: hashlib.sha256(
                    (seed + "\0" + item["source"] + "\0" + item["content_id"] + "\0" +
                     str(item.get("position")) + "\0" + str(item.get("updated_at"))).encode("utf-8")
                ).digest())
            else:
                filtered.sort(
                    key=lambda item: (str(item.get("updated_at") or ""), item["source"],
                                      item["content_id"], str(item.get("position"))),
                    reverse=(order == "latest"),
                )

            total = len(filtered)
            page = normalize_page(payload.get("page"), 1)
            page_size = normalize_page_size(payload.get("page_size"), 24)
            start = (page - 1) * page_size
            page_items = filtered[start:start + page_size]
            fields = ("title", "title_jp", "author", "creator", "score", "tag_ids", "list_ids",
                      "cover_path", "total_page", "current_page")
            items = []
            for candidate in page_items:
                item = {key: candidate[key] for key in fields if key in candidate}
                item.setdefault("title", "")
                item.update({key: candidate[key] for key in (
                    "content_id", "source", "position", "updated_at", "note"
                ) if key in candidate})
                item.setdefault("note", "")
                items.append(item)
            return ServiceResult.ok({
                "items": items,
                "total": total,
                "has_more": start + len(items) < total,
                "available_authors": extract_available_authors(candidates) if page == 1 else [],
            })
        except Exception as exc:
            error_logger.error(f"读取漫画书签墙失败: {exc}")
            return ServiceResult.error("读取漫画书签墙失败")

    def watched_video_keys(self) -> set[tuple[str, str]]:
        """Return in-progress and completed videos without hydrating their content."""
        try:
            return {
                (entry["source"], entry["content_id"])
                for entry in self._read_items()
                if entry.get("kind") in ("resume", "completed")
                and entry.get("content_type") == "video"
                and isinstance(entry.get("source"), str)
                and entry.get("source") in self.VALID_SOURCES
                and isinstance(entry.get("content_id"), str)
                and entry["content_id"].strip()
            }
        except Exception as exc:
            error_logger.error(f"读取视频观看状态失败: {exc}")
            return set()

    def save_position(self, payload: Dict[str, Any]) -> ServiceResult:
        normalized = self._normalize_payload(payload)
        if isinstance(normalized, str):
            return ServiceResult.error(normalized)
        content = self._get_content(normalized)
        if content is None or self._is_deleted(content):
            return ServiceResult.error("内容不存在或已删除")

        normalized["updated_at"] = get_current_time()
        try:
            def update(data: Dict[str, Any]) -> Dict[str, Any]:
                items = data.get("items")
                if not isinstance(items, list):
                    items = []
                items = [
                    item for item in items
                    if not isinstance(item, dict) or not self._same_key(item, normalized)
                ]
                if normalized["kind"] == "bookmark" and "note" not in normalized:
                    previous = next(
                        (item for item in data.get("items", []) if isinstance(item, dict) and self._same_key(item, normalized)),
                        None,
                    )
                    if previous is not None and "note" in previous:
                        normalized["note"] = previous["note"]
                items.append(dict(normalized))
                data["items"] = items
                data["last_updated"] = normalized["updated_at"]
                return data

            if not self._storage.atomic_update(update):
                return ServiceResult.error("保存书签/续看记录失败")
            return ServiceResult.ok(self._serialize(normalized, content))
        except Exception as exc:
            error_logger.error(f"保存书签/续看记录失败: {exc}")
            return ServiceResult.error("保存书签/续看记录失败")

    def remove_position(self, payload: Dict[str, Any]) -> ServiceResult:
        normalized = self._normalize_payload(payload, require_position=False)
        if isinstance(normalized, str):
            return ServiceResult.error(normalized)
        try:
            def update(data: Dict[str, Any]) -> Dict[str, Any]:
                items = data.get("items")
                data["items"] = [
                    item for item in (items if isinstance(items, list) else [])
                    if not isinstance(item, dict) or not self._same_key(item, normalized)
                ]
                if (payload.get("completed") is True and normalized["kind"] == "resume"
                        and normalized["content_type"] == "video"):
                    # No timestamp, bookmarks or resume position are needed for this flag.
                    data["items"].append({**normalized, "kind": "completed"})
                data["last_updated"] = get_current_time()
                return data

            if not self._storage.atomic_update(update):
                return ServiceResult.error("删除书签/续看记录失败")
            return ServiceResult.ok({"removed": True})
        except Exception as exc:
            error_logger.error(f"删除书签/续看记录失败: {exc}")
            return ServiceResult.error("删除书签/续看记录失败")

    def _normalize_query(self, content_type: str, kind: str, source: str, content_id: str):
        content_type = str(content_type or "").strip().lower()
        kind = str(kind or "").strip().lower()
        source = str(source or "").strip().lower()
        content_id = str(content_id or "").strip()
        if content_type not in self.VALID_CONTENT_TYPES:
            return "content_type 必须是 comic 或 video"
        if kind not in self.VALID_KINDS:
            return "kind 必须是 bookmark 或 resume"
        if source and source not in self.VALID_SOURCES:
            return "source 必须是 local 或 preview"
        return content_type, kind, source, content_id

    def _normalize_payload(self, payload: Dict[str, Any], require_position: bool = True):
        payload = payload if isinstance(payload, dict) else {}
        kind = str(payload.get("kind") or "").strip().lower()
        content_type = str(payload.get("content_type") or "").strip().lower()
        source = str(payload.get("source") or "").strip().lower()
        content_id = str(payload.get("content_id") or "").strip()
        if kind not in self.VALID_KINDS:
            return "kind 必须是 bookmark 或 resume"
        if content_type not in self.VALID_CONTENT_TYPES:
            return "content_type 必须是 comic 或 video"
        if source not in self.VALID_SOURCES:
            return "source 必须是 local 或 preview"
        if not content_id:
            return "缺少 content_id"

        result = {"kind": kind, "content_type": content_type, "source": source, "content_id": content_id}
        if not require_position:
            if kind == "bookmark":
                position = self._number(payload.get("position"))
                part = self._number(payload.get("part", 0))
                minimum = 1 if content_type == "comic" else 0
                if position is None or not position.is_integer() or position < minimum:
                    return "书签删除必须提供有效的整数 position"
                if part is None or not part.is_integer() or part < 0:
                    return "书签删除必须提供有效的 part"
                result.update({"position": position, "part": int(part)})
            return result
        position = self._number(payload.get("position"))
        total = self._number(payload.get("total"))
        if position is None or total is None or total <= 0 or position < 0 or position > total:
            return "position 和 total 必须是有效数值，且 position 不得超出 total"
        part = self._number(payload.get("part", 0))
        if part is None or part < 0 or not part.is_integer():
            return "part 必须是非负整数"
        if content_type == "comic":
            if not position.is_integer() or position < 1 or not total.is_integer():
                return "漫画 position 和 total 必须是正整数页数"
            if part != 0:
                return "漫画 part 必须为 0"
        if kind == "bookmark" and (not position.is_integer()):
            return "书签 position 必须是整数"
        result.update({"position": position, "total": total, "part": int(part)})
        note = payload.get("note")
        if note is not None:
            note = str(note)
            if len(note) > 500:
                return "note 不能超过 500 个字符"
            result["note"] = note
        chapter = payload.get("chapter")
        if chapter is not None:
            if not isinstance(chapter, str):
                return "chapter 必须是字符串"
            result["chapter"] = chapter
        return result

    @staticmethod
    def _number(value):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _get_content(self, item):
        repository = self._repositories.get((item["content_type"], item["source"]))
        return repository.get_by_id(item["content_id"]) if repository else None

    @staticmethod
    def _is_deleted(content):
        data = content.to_dict() if hasattr(content, "to_dict") else content
        return bool(data.get("is_deleted", False)) if isinstance(data, dict) else False

    @staticmethod
    def _same_key(left, right):
        common = all(left.get(key) == right.get(key) for key in ("content_type", "source", "content_id"))
        if not common:
            return False
        if right["kind"] == "resume":
            return left.get("kind") in ("resume", "completed")
        return left.get("kind") == "bookmark" and (
            left.get("part") == right.get("part") and left.get("position") == right.get("position")
        )

    def _read_items(self):
        data = self._storage.read()
        items = data.get("items") if isinstance(data, dict) else []
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def _hydrate(self, entry, content_cache=None):
        cache_key = (entry.get("content_type"), entry.get("source"), entry.get("content_id"))
        if content_cache is None:
            content = self._get_content(entry)
        else:
            if cache_key not in content_cache:
                content_cache[cache_key] = self._get_content(entry)
            content = content_cache[cache_key]
        if content is None or self._is_deleted(content):
            return None
        return self._serialize(entry, content)

    @staticmethod
    def _serialize(entry, content):
        data = content.to_dict() if hasattr(content, "to_dict") else dict(content)
        item = {key: entry[key] for key in ("kind", "content_type", "source", "content_id", "position", "total", "part") if key in entry}
        item.update({"title": data.get("title", ""), "cover_path": data.get("cover_path", ""), "updated_at": str(entry.get("updated_at") or "")})
        if "note" in entry:
            item["note"] = entry["note"]
        if "chapter" in entry:
            item["chapter"] = entry["chapter"]
        return item
