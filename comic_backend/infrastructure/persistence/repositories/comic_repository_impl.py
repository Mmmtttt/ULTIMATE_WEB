from typing import Any, Dict, List, Optional
from domain.comic import Comic, ComicRepository
from domain.comic.entity import Comic as ComicEntity
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.repositories.base_repository_impl import BaseContentJsonRepository, JsonRepositoryBatchMixin
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.progress_maintenance import discard_records, finalize_clamp_record
from core.utils import get_current_date


class ComicJsonRepository(JsonRepositoryBatchMixin[Comic], ComicRepository):
    _data_key = "comics"
    _total_key = "total_comics"
    _progress_source = "local"

    def __init__(self, storage: JsonStorage = None):
        if storage is not None:
            self._storage = storage
        else:
            from core.constants import JSON_FILE as ACTIVE_JSON_FILE

            self._storage = JsonStorage(ACTIVE_JSON_FILE)

    def _get_entity_class(self):
        return Comic

    def _touch_data(self, data: Dict[str, Any], comics: List[Dict[str, Any]]) -> None:
        data["total_comics"] = len(comics)
        data["last_updated"] = get_current_date()
    
    def get_by_id(self, comic_id: str) -> Optional[Comic]:
        data = self._storage.read()
        comics = data.get("comics", [])
        comic_data = next((c for c in comics if c["id"] == comic_id), None)
        if not comic_data:
            return None
        comic = Comic.from_dict(comic_data)
        self._apply_progress([comic])
        return comic
    
    def get_all(self) -> List[Comic]:
        data = self._storage.read()
        comics = data.get("comics", [])
        return self._apply_progress([Comic.from_dict(c) for c in comics])
    
    def save(self, comic: Comic) -> bool:
        try:
            app_logger.info(f"[ComicRepo.save] 保存漫画: id={comic.id}, list_ids={comic.list_ids}")
            previous_total_page = 0
            clamp_record_id = None
            
            def update_data(data):
                nonlocal previous_total_page, clamp_record_id
                comics = data.get("comics", [])
                
                index = next((i for i, c in enumerate(comics) if c["id"] == comic.id), -1)
                
                if index >= 0:
                    previous_total_page = comics[index].get("total_page", comics[index].get("total_units", 0))
                    try:
                        old_total = int(previous_total_page or 0)
                        new_total = int(comic.total_page or 0)
                    except (TypeError, ValueError):
                        old_total = new_total = 0
                    if new_total > 0 and old_total > new_total:
                        clamp_record_id = self._prepare_clamp_journal(comic.id, new_total)
                    serialized = comic.to_dict()
                    self._serialize_entity_preserving_progress(comics[index], serialized)
                    comics[index] = serialized
                else:
                    self._finalize_pending_delete_for_new_id(comic.id)
                    comics.append(comic.to_dict())
                
                data["comics"] = comics
                data["total_comics"] = len(comics)
                data["last_updated"] = get_current_date()
                return data
            
            result = self._storage.atomic_update(update_data, catalog_index_changed_ids=[comic.id])
            app_logger.info(f"[ComicRepo.save] 写入结果: {result}")
            if result:
                if self._clamp_progress_after_total_page_change(
                    comic.id,
                    previous_total_page,
                    comic.total_page,
                ):
                    finalize_clamp_record(clamp_record_id)
            else:
                discard_records([clamp_record_id] if clamp_record_id else [])
            return result
        except Exception as e:
            error_logger.error(f"保存漫画失败: {e}")
            return False
    
    def delete(self, comic_id: str) -> bool:
        try:
            def update_data(data):
                comics = data.get("comics", [])
                comics = [c for c in comics if c["id"] != comic_id]
                data["comics"] = comics
                data["total_comics"] = len(comics)
                data["last_updated"] = get_current_date()
                return data
            
            record_ids = self._prepare_delete_journal([comic_id])
            deleted = self._storage.atomic_update(update_data, catalog_index_changed_ids=[comic_id])
            if deleted:
                if self._delete_progress_for_ids([comic_id]):
                    self._finish_delete_journal(record_ids)
            else:
                self._finish_delete_journal(record_ids)
            return deleted
        except Exception as e:
            error_logger.error(f"删除漫画失败: {e}")
            return False
    
    def search(self, keyword: str) -> List[Comic]:
        data = self._storage.read()
        comics = data.get("comics", [])
        keyword_lower = keyword.lower()
        
        results = []
        for c in comics:
            if (keyword_lower in c.get("title", "").lower() or
                keyword_lower in c.get("author", "").lower() or
                keyword_lower in c.get("desc", "").lower()):
                results.append(Comic.from_dict(c))
        
        return self._apply_progress(results)
    
    def filter_by_tags(self, include_tags: List[str], exclude_tags: List[str]) -> List[Comic]:
        data = self._storage.read()
        comics = data.get("comics", [])
        
        results = []
        for c in comics:
            comic_tags = set(c.get("tag_ids", []))
            
            if include_tags and not all(t in comic_tags for t in include_tags):
                continue
            
            if exclude_tags and any(t in comic_tags for t in exclude_tags):
                continue
            
            results.append(Comic.from_dict(c))
        
        return self._apply_progress(results)
    
    def filter_multi(self, include_tags: List[str] = None, exclude_tags: List[str] = None, 
                     authors: List[str] = None, list_ids: List[str] = None) -> List[Comic]:
        data = self._storage.read()
        comics = data.get("comics", [])
        
        results = []
        for c in comics:
            comic_tags = set(c.get("tag_ids", []))
            comic_author = c.get("author", "")
            comic_list_ids = set(c.get("list_ids", []))
            
            if include_tags and not all(t in comic_tags for t in include_tags):
                continue
            
            if exclude_tags and any(t in comic_tags for t in exclude_tags):
                continue
            
            if authors and comic_author not in authors:
                continue
            
            if list_ids and not any(lid in comic_list_ids for lid in list_ids):
                continue
            
            results.append(Comic.from_dict(c))
        
        return self._apply_progress(results)


class ComicJsonRepositoryV2(BaseContentJsonRepository):
    _data_key = "comics"
    _total_key = "total_comics"
    _progress_source = "local"
    
    def __init__(self, storage: JsonStorage = None):
        if storage is not None:
            self._storage = storage
        else:
            from core.constants import JSON_FILE as ACTIVE_JSON_FILE

            self._storage = JsonStorage(ACTIVE_JSON_FILE)
    
    def _get_entity_class(self):
        return Comic
    
    def save(self, entity: Comic) -> bool:
        try:
            app_logger.info(f"[ComicRepo.save] 保存漫画: id={entity.id}, list_ids={entity.list_ids}")
            previous_total_page = 0
            clamp_record_id = None
            
            def update_data(data):
                nonlocal previous_total_page, clamp_record_id
                entities = data.get(self._data_key, [])
                index = next((i for i, e in enumerate(entities) if e["id"] == entity.id), -1)
                
                if index >= 0:
                    previous_total_page = entities[index].get(
                        "total_page", entities[index].get("total_units", 0)
                    )
                    try:
                        old_total = int(previous_total_page or 0)
                        new_total = int(entity.total_page or 0)
                    except (TypeError, ValueError):
                        old_total = new_total = 0
                    if new_total > 0 and old_total > new_total:
                        clamp_record_id = self._prepare_clamp_journal(entity.id, new_total)
                    serialized = entity.to_dict()
                    self._serialize_entity_preserving_progress(entities[index], serialized)
                    entities[index] = serialized
                else:
                    self._finalize_pending_delete_for_new_id(entity.id)
                    entities.append(entity.to_dict())
                
                data[self._data_key] = entities
                data["total_comics"] = len(entities)
                data["last_updated"] = get_current_date()
                return data
            
            result = self._storage.atomic_update(update_data, catalog_index_changed_ids=[entity.id])
            app_logger.info(f"[ComicRepo.save] 写入结果: {result}")
            if result:
                if self._clamp_progress_after_total_page_change(
                    entity.id,
                    previous_total_page,
                    entity.total_page,
                ):
                    finalize_clamp_record(clamp_record_id)
            else:
                discard_records([clamp_record_id] if clamp_record_id else [])
            return result
        except Exception as e:
            error_logger.error(f"保存漫画失败: {e}")
            return False
    
    def search(self, keyword: str) -> List[Comic]:
        data = self._storage.read()
        entities = data.get(self._data_key, [])
        keyword_lower = keyword.lower()
        
        results = []
        for e in entities:
            if (keyword_lower in e.get("title", "").lower() or
                keyword_lower in e.get("author", "").lower() or
                keyword_lower in e.get("creator", "").lower() or
                keyword_lower in e.get("desc", "").lower()):
                results.append(Comic.from_dict(e))
        
        return self._apply_progress(results)
