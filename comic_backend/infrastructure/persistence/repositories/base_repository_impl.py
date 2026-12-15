from typing import Callable, List, Optional, TypeVar, Generic, Dict, Any
from abc import abstractmethod

from domain.base.entity import BaseEntity, BaseContent, BaseCreator
from domain.base.repository import BaseRepository, BaseContentRepository, BaseCreatorRepository
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.logger import app_logger, error_logger
from core.utils import get_current_time, get_current_date
from infrastructure.persistence.reading_progress import (
    PROGRESS_SOURCES,
    apply_effective_progress,
    get_default_progress_store,
)
from infrastructure.persistence.progress_maintenance import (
    discard_records,
    finalize_pending_delete_for_id,
    record_clamp_pending,
    record_delete_pending,
)


_PROGRESS_FIELD_GROUPS = (
    ("current_page", "current_unit"),
    ("last_read_time", "last_access_time"),
)

T = TypeVar('T', bound=BaseEntity)
C = TypeVar('C', bound=BaseContent)
R = TypeVar('R', bound=BaseCreator)


class JsonRepositoryBatchMixin(Generic[T]):
    _storage: JsonStorage
    _data_key: str
    _total_key: Optional[str] = None
    # Comic-style repositories set this to "local"/"preview".  Video
    # repositories leave it unset so they keep their existing JSON behaviour.
    _progress_source: Optional[str] = None

    def _get_entity_class(self):
        raise NotImplementedError

    def _apply_progress(self, entities: List[T]) -> List[T]:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES or not entities:
            return entities
        try:
            apply_effective_progress(entities, source)
        except Exception as exc:  # a damaged progress DB must not break metadata reads
            error_logger.warning(f"读取阅读进度失败，保留元数据旧值: {exc}")
        return entities

    def _serialize_entity_preserving_progress(
        self,
        raw: Optional[Dict[str, Any]],
        serialized: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Keep the JSON file's baseline progress fields when saving metadata.

        The authoritative page lives in SQLite.  A normal metadata save must not
        write the overlaid effective page back into the JSON document (the old
        JSON value is the fallback for spaces that have no progress row yet).
        Video repositories (``_progress_source`` unset) keep their existing
        JSON progress behaviour unchanged.
        """
        if getattr(self, "_progress_source", None) not in PROGRESS_SOURCES:
            return serialized
        raw = raw or {}
        for group in _PROGRESS_FIELD_GROUPS:
            present = [key for key in group if key in raw]
            if present:
                for key in present:
                    serialized[key] = raw[key]
                for key in group:
                    if key not in raw:
                        serialized.pop(key, None)
            else:
                for key in group:
                    serialized.pop(key, None)
        return serialized

    def _delete_progress_for_ids(self, entity_ids: List[str]) -> bool:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES:
            return True
        try:
            get_default_progress_store().delete_many(source, entity_ids)
            return True
        except Exception as exc:
            error_logger.error(f"清理阅读进度失败: {exc}")
            return False

    def _prepare_delete_journal(self, entity_ids: List[str]) -> List[str]:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES:
            return []
        try:
            existing = get_default_progress_store().get_many(source, entity_ids)
        except Exception as exc:
            error_logger.warning(f"读取待删除进度失败: {exc}")
            return []
        record_ids: List[str] = []
        for content_id, progress in existing.items():
            record_id = record_delete_pending(source, content_id, progress)
            if record_id:
                record_ids.append(record_id)
        return record_ids

    def _finish_delete_journal(self, record_ids: List[str]) -> None:
        if record_ids:
            discard_records(record_ids)

    def _finalize_pending_delete_for_new_id(self, entity_id: str) -> None:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES:
            return
        if not finalize_pending_delete_for_id(source, entity_id):
            raise OSError("清理待删除进度失败，已阻止重新创建同 ID 内容")

    def _prepare_clamp_journal(self, content_id: str, new_total_page: Any) -> Optional[str]:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES:
            return None
        try:
            expected_total = int(new_total_page or 0)
        except (TypeError, ValueError):
            return None
        if expected_total <= 0:
            return None
        try:
            progress = get_default_progress_store().get_progress(source, str(content_id))
        except Exception:
            return None
        if progress is None:
            return None
        return record_clamp_pending(source, str(content_id), progress, expected_total)

    def _clamp_progress_after_total_page_change(
        self,
        content_id: str,
        old_total_page: Any,
        new_total_page: Any,
    ) -> bool:
        source = getattr(self, "_progress_source", None)
        if not source or source not in PROGRESS_SOURCES:
            return True
        try:
            old_total = int(old_total_page or 0)
            new_total = int(new_total_page or 0)
        except (TypeError, ValueError):
            return True
        if new_total <= 0 or old_total <= 0 or new_total >= old_total:
            return True
        try:
            get_default_progress_store().clamp_progress(source, content_id, new_total)
            return True
        except Exception as exc:
            error_logger.error(f"修正阅读进度页码失败: {exc}")
            return False

    def _touch_data(self, data: Dict[str, Any], entities: List[Dict[str, Any]]) -> None:
        if self._total_key:
            data[self._total_key] = len(entities)
        data["last_updated"] = get_current_time()
    
    def get_by_id(self, entity_id: str) -> Optional[T]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        entity_data = next((e for e in entities if e["id"] == entity_id), None)
        if not entity_data:
            return None
        result = self._get_entity_class().from_dict(entity_data)
        self._apply_progress([result])
        return result
    
    def get_all(self) -> List[T]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        result = [self._get_entity_class().from_dict(e) for e in entities]
        return self._apply_progress(result)

    def get_many_by_ids(self, entity_ids: List[str]) -> List[T]:
        wanted_ids = self._normalize_entity_ids(entity_ids)
        if not wanted_ids:
            return []
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        result = [
            self._get_entity_class().from_dict(item)
            for item in entities
            if str(item.get("id") or "").strip() in wanted_ids
        ]
        return self._apply_progress(result)

    def update_many_by_ids(self, entity_ids: List[str], mutator: Callable[[T], Optional[bool]]) -> int:
        wanted_ids = self._normalize_entity_ids(entity_ids)
        if not wanted_ids:
            return 0

        updated_count = 0

        try:
            def update_data(data):
                nonlocal updated_count
                entities = list(data.get(self._data_key, []))
                next_entities: List[Dict[str, Any]] = []
                updated_count = 0

                for raw in entities:
                    if str(raw.get("id") or "").strip() not in wanted_ids:
                        next_entities.append(raw)
                        continue

                    entity = self._get_entity_class().from_dict(raw)
                    should_save = mutator(entity)
                    if should_save is False:
                        next_entities.append(raw)
                        continue

                    serialized = entity.to_dict()
                    self._serialize_entity_preserving_progress(raw, serialized)
                    next_entities.append(serialized)
                    updated_count += 1

                if updated_count == 0:
                    return None

                data[self._data_key] = next_entities
                self._touch_data(data, next_entities)
                return data

            return updated_count if self._storage.atomic_update(update_data, catalog_index_changed_ids=wanted_ids) else 0
        except Exception as e:
            error_logger.error(f"批量更新实体失败: {e}")
            return 0

    def save_many(self, entities: List[T]) -> int:
        """批量保存实体：一次读、一次改、一次写、一次索引同步。"""
        valid_entities = [
            entity
            for entity in (entities or [])
            if entity is not None and str(getattr(entity, "id", "") or "").strip()
        ]
        if not valid_entities:
            return 0

        valid_entity_ids = [
            str(entity.id).strip()
            for entity in valid_entities
        ]
        saved_count = 0

        try:
            def update_data(data):
                nonlocal saved_count
                pending_by_id = {
                    str(entity.id).strip(): entity
                    for entity in valid_entities
                }
                existing = list(data.get(self._data_key, []))
                next_entities: List[Dict[str, Any]] = []
                saved_count = 0

                for raw in existing:
                    raw_id = str(raw.get("id") or "").strip()
                    entity = pending_by_id.pop(raw_id, None)
                    if entity is None:
                        next_entities.append(raw)
                    else:
                        serialized = entity.to_dict()
                        self._serialize_entity_preserving_progress(raw, serialized)
                        next_entities.append(serialized)
                        saved_count += 1

                # 剩余的是新增实体
                for entity in pending_by_id.values():
                    self._finalize_pending_delete_for_new_id(str(entity.id).strip())
                    next_entities.append(entity.to_dict())
                    saved_count += 1

                if saved_count == 0:
                    return None

                data[self._data_key] = next_entities
                self._touch_data(data, next_entities)
                return data

            return saved_count if self._storage.atomic_update(
                update_data,
                catalog_index_changed_ids=valid_entity_ids,
            ) else 0
        except Exception as e:
            error_logger.error(f"批量保存实体失败: {e}")
            return 0

    def delete_many_by_ids(self, entity_ids: List[str]) -> int:
        wanted_ids = self._normalize_entity_ids(entity_ids)
        if not wanted_ids:
            return 0

        deleted_count = 0

        try:
            def update_data(data):
                nonlocal deleted_count
                entities = list(data.get(self._data_key, []))
                next_entities = [
                    item
                    for item in entities
                    if str(item.get("id") or "").strip() not in wanted_ids
                ]
                deleted_count = len(entities) - len(next_entities)
                if deleted_count == 0:
                    return None
                data[self._data_key] = next_entities
                self._touch_data(data, next_entities)
                return data

            record_ids = self._prepare_delete_journal(sorted(wanted_ids))
            deleted = deleted_count if self._storage.atomic_update(update_data, catalog_index_changed_ids=wanted_ids) else 0
            if deleted:
                if self._delete_progress_for_ids(sorted(wanted_ids)):
                    self._finish_delete_journal(record_ids)
            else:
                self._finish_delete_journal(record_ids)
            return deleted
        except Exception as e:
            error_logger.error(f"批量删除实体失败: {e}")
            return 0

    @staticmethod
    def _normalize_entity_ids(entity_ids: List[str]) -> set[str]:
        return {
            str(entity_id or "").strip()
            for entity_id in (entity_ids or [])
            if str(entity_id or "").strip()
        }


class BaseJsonRepository(JsonRepositoryBatchMixin[T], BaseRepository[T], Generic[T]):
    
    def save(self, entity: T) -> bool:
        try:
            def update_data(data):
                entities = data.get(self._data_key, [])
                index = next((i for i, e in enumerate(entities) if e["id"] == entity.id), -1)
                
                if index >= 0:
                    serialized = entity.to_dict()
                    self._serialize_entity_preserving_progress(entities[index], serialized)
                    entities[index] = serialized
                else:
                    self._finalize_pending_delete_for_new_id(entity.id)
                    entities.append(entity.to_dict())
                
                data[self._data_key] = entities
                self._touch_data(data, entities)
                return data
            
            return self._storage.atomic_update(update_data, catalog_index_changed_ids=[entity.id])
        except Exception as e:
            error_logger.error(f"保存实体失败: {e}")
            return False
    
    def delete(self, entity_id: str) -> bool:
        try:
            def update_data(data):
                entities = data.get(self._data_key, [])
                entities = [e for e in entities if e["id"] != entity_id]
                data[self._data_key] = entities
                self._touch_data(data, entities)
                return data
            
            record_ids = self._prepare_delete_journal([entity_id])
            deleted = self._storage.atomic_update(update_data, catalog_index_changed_ids=[entity_id])
            if deleted:
                if self._delete_progress_for_ids([entity_id]):
                    self._finish_delete_journal(record_ids)
            else:
                self._finish_delete_journal(record_ids)
            return deleted
        except Exception as e:
            error_logger.error(f"删除实体失败: {e}")
            return False


class BaseContentJsonRepository(BaseJsonRepository[C], Generic[C]):
    
    def search(self, keyword: str) -> List[C]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        keyword_lower = keyword.lower()
        
        results = []
        for e in entities:
            if (keyword_lower in e.get("title", "").lower() or
                keyword_lower in e.get("creator", "").lower() or
                keyword_lower in e.get("author", "").lower() or
                keyword_lower in e.get("desc", "").lower()):
                results.append(self._get_entity_class().from_dict(e))
        
        return results
    
    def filter_by_tags(self, include_tags: List[str], exclude_tags: List[str]) -> List[C]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        
        results = []
        for e in entities:
            if e.get("is_deleted", False):
                continue
            
            entity_tags = set(e.get("tag_ids", []))
            
            if include_tags and not all(t in entity_tags for t in include_tags):
                continue
            
            if exclude_tags and any(t in entity_tags for t in exclude_tags):
                continue
            
            results.append(self._get_entity_class().from_dict(e))
        
        return results
    
    def get_by_tag(self, tag_id: str) -> List[C]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        
        results = []
        for e in entities:
            if e.get("is_deleted", False):
                continue
            
            if tag_id in e.get("tag_ids", []):
                results.append(self._get_entity_class().from_dict(e))
        
        return results
    
    def get_by_list(self, list_id: str) -> List[C]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        
        results = []
        for e in entities:
            if e.get("is_deleted", False):
                continue
            
            if list_id in e.get("list_ids", []):
                results.append(self._get_entity_class().from_dict(e))
        
        return results
    
    def filter_multi(self, include_tags: List[str] = None, exclude_tags: List[str] = None,
                     authors: List[str] = None, list_ids: List[str] = None) -> List[C]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        
        results = []
        for e in entities:
            if e.get("is_deleted", False):
                continue
            
            entity_tags = set(e.get("tag_ids", []))
            entity_author = e.get("author", "") or e.get("creator", "")
            entity_list_ids = set(e.get("list_ids", []))
            
            if include_tags and not all(t in entity_tags for t in include_tags):
                continue
            
            if exclude_tags and any(t in entity_tags for t in exclude_tags):
                continue
            
            if authors and entity_author not in authors:
                continue
            
            if list_ids and not any(lid in entity_list_ids for lid in list_ids):
                continue
            
            results.append(self._get_entity_class().from_dict(e))
        
        return results


class BaseCreatorJsonRepository(BaseJsonRepository[R], Generic[R]):
    
    def get_by_name(self, name: str) -> Optional[R]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        entity_data = next((e for e in entities if e.get("name") == name), None)
        return self._get_entity_class().from_dict(entity_data) if entity_data else None
    
    def exists_by_name(self, name: str) -> bool:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        return any(e.get("name") == name for e in entities)
    
    def get_subscribed(self) -> List[R]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        
        results = []
        for e in entities:
            if e.get("is_subscribed", False):
                results.append(self._get_entity_class().from_dict(e))
        
        return results
