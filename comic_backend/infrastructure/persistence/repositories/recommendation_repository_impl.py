from typing import Any, Dict, List, Optional
from domain.recommendation import Recommendation, RecommendationRepository
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.repositories.base_repository_impl import JsonRepositoryBatchMixin
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.progress_maintenance import discard_records, finalize_clamp_record
from core.utils import get_current_date


class RecommendationJsonRepository(JsonRepositoryBatchMixin[Recommendation], RecommendationRepository):
    """推荐漫画 JSON 仓库实现 - 使用独立的 JSON 文件存储"""
    _data_key = "recommendations"
    _total_key = "total_recommendations"
    _progress_source = "preview"
    
    def __init__(self, storage: JsonStorage = None):
        if storage is not None:
            self._storage = storage
        else:
            from core.constants import RECOMMENDATION_JSON_FILE as ACTIVE_RECOMMENDATION_JSON_FILE

            self._storage = JsonStorage(ACTIVE_RECOMMENDATION_JSON_FILE)

    def _get_entity_class(self):
        return Recommendation

    def _touch_data(self, data: Dict[str, Any], recommendations: List[Dict[str, Any]]) -> None:
        data["total_recommendations"] = len(recommendations)
        data["last_updated"] = get_current_date()
    
    def get_by_id(self, recommendation_id: str) -> Optional[Recommendation]:
        """根据ID获取推荐漫画"""
        data = self._storage.read()
        recommendations = data.get("recommendations", [])
        rec_data = next((r for r in recommendations if r["id"] == recommendation_id), None)
        if not rec_data:
            return None
        recommendation = Recommendation.from_dict(rec_data)
        self._apply_progress([recommendation])
        return recommendation
    
    def get_all(self) -> List[Recommendation]:
        """获取所有推荐漫画"""
        data = self._storage.read()
        recommendations = data.get("recommendations", [])
        return self._apply_progress([Recommendation.from_dict(r) for r in recommendations])
    
    def save(self, recommendation: Recommendation) -> bool:
        """保存推荐漫画 - 使用原子更新防止并发竞争"""
        try:
            app_logger.info(f"[RecommendationRepo.save] 保存推荐: id={recommendation.id}")
            previous_total_page = 0
            clamp_record_id = None
            
            def update_data(data):
                nonlocal previous_total_page, clamp_record_id
                recommendations = data.get("recommendations", [])
                
                index = next((i for i, r in enumerate(recommendations) if r["id"] == recommendation.id), -1)
                
                if index >= 0:
                    previous_total_page = recommendations[index].get(
                        "total_page", recommendations[index].get("total_units", 0)
                    )
                    try:
                        old_total = int(previous_total_page or 0)
                        new_total = int(recommendation.total_page or 0)
                    except (TypeError, ValueError):
                        old_total = new_total = 0
                    if new_total > 0 and old_total > new_total:
                        clamp_record_id = self._prepare_clamp_journal(recommendation.id, new_total)
                    serialized = recommendation.to_dict()
                    self._serialize_entity_preserving_progress(recommendations[index], serialized)
                    recommendations[index] = serialized
                else:
                    self._finalize_pending_delete_for_new_id(recommendation.id)
                    recommendations.append(recommendation.to_dict())
                
                data["recommendations"] = recommendations
                data["total_recommendations"] = len(recommendations)
                data["last_updated"] = get_current_date()
                return data
            
            result = self._storage.atomic_update(update_data, catalog_index_changed_ids=[recommendation.id])
            app_logger.info(f"[RecommendationRepo.save] 写入结果: {result}")
            if result:
                if self._clamp_progress_after_total_page_change(
                    recommendation.id,
                    previous_total_page,
                    recommendation.total_page,
                ):
                    finalize_clamp_record(clamp_record_id)
            else:
                discard_records([clamp_record_id] if clamp_record_id else [])
            return result
        except Exception as e:
            error_logger.error(f"保存推荐漫画失败: {e}")
            return False
    
    def delete(self, recommendation_id: str) -> bool:
        """删除推荐漫画 - 使用原子更新防止并发竞争"""
        try:
            def update_data(data):
                recommendations = data.get("recommendations", [])
                recommendations = [r for r in recommendations if r["id"] != recommendation_id]
                data["recommendations"] = recommendations
                data["total_recommendations"] = len(recommendations)
                data["last_updated"] = get_current_date()
                return data
            
            record_ids = self._prepare_delete_journal([recommendation_id])
            deleted = self._storage.atomic_update(update_data, catalog_index_changed_ids=[recommendation_id])
            if deleted:
                if self._delete_progress_for_ids([recommendation_id]):
                    self._finish_delete_journal(record_ids)
            else:
                self._finish_delete_journal(record_ids)
            return deleted
        except Exception as e:
            error_logger.error(f"删除推荐漫画失败: {e}")
            return False
    
    def search(self, keyword: str) -> List[Recommendation]:
        """搜索推荐漫画"""
        data = self._storage.read()
        recommendations = data.get("recommendations", [])
        keyword_lower = keyword.lower()
        
        results = []
        for r in recommendations:
            if (keyword_lower in r.get("title", "").lower() or
                keyword_lower in r.get("author", "").lower() or
                keyword_lower in r.get("desc", "").lower()):
                results.append(Recommendation.from_dict(r))
        
        return self._apply_progress(results)
    
    def filter_by_tags(self, include_tags: List[str], exclude_tags: List[str]) -> List[Recommendation]:
        """根据标签筛选"""
        data = self._storage.read()
        recommendations = data.get("recommendations", [])
        
        results = []
        for r in recommendations:
            tag_ids = set(r.get("tag_ids", []))
            
            # 检查是否包含所有必需标签
            if include_tags and not all(tag in tag_ids for tag in include_tags):
                continue
            
            # 检查是否包含任何排除标签
            if exclude_tags and any(tag in tag_ids for tag in exclude_tags):
                continue
            
            results.append(Recommendation.from_dict(r))
        
        return self._apply_progress(results)
    
    def filter_multi(self, include_tags: List[str] = None, exclude_tags: List[str] = None,
                     authors: List[str] = None, list_ids: List[str] = None) -> List[Recommendation]:
        """多条件筛选：标签、作者、清单"""
        data = self._storage.read()
        recommendations = data.get("recommendations", [])
        
        results = []
        for r in recommendations:
            tag_ids = set(r.get("tag_ids", []))
            author = r.get("author", "")
            rec_list_ids = set(r.get("list_ids", []))
            
            # 标签筛选
            if include_tags and not all(tag in tag_ids for tag in include_tags):
                continue
            
            if exclude_tags and any(tag in tag_ids for tag in exclude_tags):
                continue
            
            # 作者筛选
            if authors and author not in authors:
                continue
            
            # 清单筛选
            if list_ids and not any(lid in rec_list_ids for lid in list_ids):
                continue
            
            results.append(Recommendation.from_dict(r))
        
        return self._apply_progress(results)
