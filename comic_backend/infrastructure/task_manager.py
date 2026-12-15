"""
异步任务管理器
用于管理漫画导入等耗时任务
"""

import os
import json
import time
import threading
import uuid
from typing import Dict, List, Optional, Any, Tuple
from enum import Enum
from dataclasses import dataclass, asdict
from core.constants import (
    IMPORT_TASKS_JSON_FILE,
    JSON_FILE,
    RECOMMENDATION_JSON_FILE,
)
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.repositories import JsonDocumentRepository
from infrastructure.persistence.json_storage import JsonStorage


class TaskStatus(Enum):
    """任务状态"""
    PENDING = "pending"      # 等待中
    PROCESSING = "processing" # 处理中
    COMPLETED = "completed"  # 已完成
    FAILED = "failed"        # 失败
    CANCELLED = "cancelled"  # 已取消


@dataclass
class ImportTask:
    """导入任务"""
    task_id: str
    status: TaskStatus
    platform: str
    import_type: str  # by_id, by_search, by_list, by_favorite, by_platform_list, migrate_to_local
    target: str       # home, recommendation
    comic_id: Optional[str]
    keyword: Optional[str]
    comic_ids: Optional[List[str]]
    title: str        # 漫画标题（用于显示）
    progress: int     # 0-100
    total_pages: int
    downloaded_pages: int
    message: str      # 状态描述
    create_time: str
    start_time: Optional[str]
    complete_time: Optional[str]
    error_msg: Optional[str]
    result: Optional[Dict]  # 导入结果
    content_type: str = "comic"  # comic, video
    extra_data: Optional[Dict[str, Any]] = None  # 扩展参数（如平台清单导入）
    cancel_requested: bool = False

    def to_dict(self) -> Dict:
        """转换为字典"""
        data = asdict(self)
        data['status'] = self.status.value
        return data


class TaskManager:
    """任务管理器（单例模式）"""
    
    _instance = None
    _lock = threading.Lock()
    TASK_TYPE_COMIC_LOCAL_METADATA_REFRESH = "comic_local_metadata_refresh"
    TASK_TYPE_VIDEO_LOCAL_METADATA_REFRESH = "video_local_metadata_refresh"
    TASK_TYPE_VIDEO_LOCAL_THUMBNAIL_GENERATE = "video_local_thumbnail_generate"
    BATCH_TASK_TYPES = {
        TASK_TYPE_COMIC_LOCAL_METADATA_REFRESH,
        TASK_TYPE_VIDEO_LOCAL_METADATA_REFRESH,
        TASK_TYPE_VIDEO_LOCAL_THUMBNAIL_GENERATE,
    }
    COMIC_RECENT_IMPORT_TAG_ID = "tag_recent_import"
    COMIC_RECENT_IMPORT_TAG_NAME = "最近导入"
    
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance
    
    def __init__(self, task_file: str = None):
        if hasattr(self, '_initialized') and self._initialized:
            return
        
        self.task_file = task_file or IMPORT_TASKS_JSON_FILE
        self._tasks: Dict[str, ImportTask] = {}
        self._task_lock = threading.RLock()
        self._worker_thread: Optional[threading.Thread] = None
        self._running = False
        
        # 确保目录存在
        os.makedirs(os.path.dirname(self.task_file), exist_ok=True)
        
        # 加载已有任务
        self._load_tasks()
        
        # 启动工作线程
        self._start_worker()
        
        self._initialized = True
        app_logger.info("任务管理器初始化完成")
    
    def _load_tasks(self):
        """加载任务列表"""
        if os.path.exists(self.task_file):
            try:
                with open(self.task_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    for task_data in data.get('tasks', []):
                        task = ImportTask(
                            task_id=task_data['task_id'],
                            status=TaskStatus(task_data['status']),
                            platform=task_data['platform'],
                            import_type=task_data['import_type'],
                            target=task_data['target'],
                            comic_id=task_data.get('comic_id'),
                            keyword=task_data.get('keyword'),
                            comic_ids=task_data.get('comic_ids'),
                            title=task_data.get('title', '未知漫画'),
                            progress=task_data.get('progress', 0),
                            total_pages=task_data.get('total_pages', 0),
                            downloaded_pages=task_data.get('downloaded_pages', 0),
                            message=task_data.get('message', ''),
                            create_time=task_data['create_time'],
                            start_time=task_data.get('start_time'),
                            complete_time=task_data.get('complete_time'),
                            error_msg=task_data.get('error_msg'),
                            result=task_data.get('result'),
                            content_type=self._normalize_content_type(
                                task_data.get('content_type', ''),
                                platform=task_data.get('platform', '')
                            ),
                            extra_data=task_data.get('extra_data') or {},
                            cancel_requested=bool(task_data.get('cancel_requested', False)),
                        )
                        self._tasks[task.task_id] = task
                app_logger.info(f"加载任务完成，共 {len(self._tasks)} 个任务")
            except Exception as e:
                error_logger.error(f"加载任务失败: {e}")
    
    def _save_tasks(self):
        """保存任务列表"""
        try:
            with self._task_lock:
                data = {
                    'tasks': [task.to_dict() for task in self._tasks.values()],
                    'last_updated': time.strftime("%Y-%m-%dT%H:%M:%S")
                }
                with open(self.task_file, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            error_logger.error(f"保存任务失败: {e}")
    
    def _start_worker(self):
        """启动工作线程"""
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._running = True
            self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker_thread.start()
            app_logger.info("任务工作线程已启动")
    
    def _worker_loop(self):
        """工作线程循环"""
        last_timeout_check = 0
        
        while self._running:
            try:
                # 每30秒检查一次超时任务
                current_time = time.time()
                if current_time - last_timeout_check > 30:
                    self._check_timeout_tasks()
                    last_timeout_check = current_time
                
                # 查找待处理的任务
                pending_task = None
                with self._task_lock:
                    for task in self._tasks.values():
                        if task.status == TaskStatus.PENDING:
                            pending_task = task
                            break
                
                if pending_task:
                    self._process_task(pending_task)
                else:
                    # 没有任务时休眠
                    time.sleep(1)
                    
            except Exception as e:
                error_logger.error(f"工作线程异常: {e}")
                time.sleep(1)
    
    def _check_timeout_tasks(self):
        """检查并处理超时任务"""
        try:
            with self._task_lock:
                current_time = time.time()
                for task in self._tasks.values():
                    if task.status == TaskStatus.PROCESSING:
                        # 检查任务是否超时（超过60分钟）
                        if task.start_time:
                            try:
                                start_timestamp = time.mktime(time.strptime(task.start_time, "%Y-%m-%dT%H:%M:%S"))
                                if current_time - start_timestamp > 3600:  # 60分钟
                                    task.status = TaskStatus.FAILED
                                    task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
                                    task.error_msg = "任务执行超时"
                                    task.message = "导入失败: 任务执行超时"
                                    error_logger.error(f"任务超时: {task.task_id}")
                            except Exception as e:
                                error_logger.error(f"检查任务超时失败: {e}")
            
            # 保存更新后的任务状态
            self._save_tasks()
        except Exception as e:
            error_logger.error(f"检查超时任务失败: {e}")
    
    def _process_task(self, task: ImportTask):
        """处理单个任务"""
        started_at = time.monotonic()
        app_logger.info(f"开始处理任务: {task.task_id}, 类型: {task.content_type}, 标题: {task.title}")
        
        # 更新任务状态
        task.status = TaskStatus.PROCESSING
        task.start_time = time.strftime("%Y-%m-%dT%H:%M:%S")
        task.cancel_requested = False
        task.message = "正在处理中..." if self._is_batch_task_type(task.import_type) else "正在导入..."
        self._save_tasks()
        
        try:
            # 执行导入
            app_logger.info(
                "[task] execute task_id=%s type=%s content_type=%s item_id=%s",
                task.task_id,
                task.import_type,
                task.content_type,
                task.comic_id or "",
            )
            result = self._execute_import(task)

            if result.get('cancelled'):
                task.status = TaskStatus.CANCELLED
                task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
                task.result = result
                task.message = result.get('message', '任务已取消')
                app_logger.info("任务取消完成: task_id=%s elapsed_ms=%.3f", task.task_id, (time.monotonic() - started_at) * 1000)
            elif result.get('success'):
                task.status = TaskStatus.COMPLETED
                task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
                task.progress = 100
                task.message = result.get('message', "任务完成" if self._is_batch_task_type(task.import_type) else "导入完成")
                task.result = result
                app_logger.info(
                    "任务完成: task_id=%s elapsed_ms=%.3f success=%s failed=%s skipped=%s",
                    task.task_id,
                    (time.monotonic() - started_at) * 1000,
                    (result or {}).get("success_count", "-"),
                    (result or {}).get("failed_count", "-"),
                    (result or {}).get("skipped_count", "-"),
                )
            else:
                task.status = TaskStatus.FAILED
                task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
                task.error_msg = result.get('error', '导入失败')
                task.message = f"{'任务失败' if self._is_batch_task_type(task.import_type) else '导入失败'}: {task.error_msg}"
                error_logger.error(
                    "任务失败: task_id=%s elapsed_ms=%.3f error=%s",
                    task.task_id,
                    (time.monotonic() - started_at) * 1000,
                    task.error_msg,
                )
                
        except Exception as e:
            task.status = TaskStatus.FAILED
            task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
            task.error_msg = str(e)
            task.message = f"导入异常: {str(e)}"
            error_logger.exception(
                "任务异常: task_id=%s elapsed_ms=%.3f error=%s",
                task.task_id,
                (time.monotonic() - started_at) * 1000,
                e,
            )
        
        self._save_tasks()
    
    def _execute_import(self, task: ImportTask) -> Dict:
        """执行导入操作"""
        if self._is_batch_task_type(task.import_type):
            return self._execute_batch_content_task(task)
        content_type = self._normalize_content_type(task.content_type, platform=task.platform)
        if task.import_type == "migrate_to_local":
            return self._execute_migrate_to_local(task)
        if task.import_type == "by_platform_list":
            return self._execute_platform_list_import(task)
        if content_type == "video":
            return self._execute_video_import(task)
        return self._execute_comic_import(task)

    @classmethod
    def _is_batch_task_type(cls, import_type: str) -> bool:
        return str(import_type or "").strip() in cls.BATCH_TASK_TYPES

    @staticmethod
    def _extract_task_item_ids(task: ImportTask) -> List[str]:
        item_ids = [str(item or "").strip() for item in (task.comic_ids or []) if str(item or "").strip()]
        if not item_ids and str(task.comic_id or "").strip():
            item_ids = [str(task.comic_id).strip()]
        return item_ids

    @staticmethod
    def _is_skip_error_message(message: str) -> bool:
        normalized = str(message or "").strip().lower()
        if not normalized:
            return False
        skip_markers = (
            "only local comics support metadata refresh",
            "only local videos support metadata refresh",
            "comic not found",
            "video not found",
            "comic is deleted",
            "video is deleted",
            "当前视频没有可用的本地源文件",
            "当前视频无法生成缩略图",
            "未找到可用的本地视频文件",
        )
        return any(marker in normalized for marker in skip_markers)

    def _is_cancel_requested(self, task: ImportTask) -> bool:
        current = self._tasks.get(task.task_id)
        if current is not None:
            return bool(getattr(current, "cancel_requested", False))
        return bool(getattr(task, "cancel_requested", False))

    def _update_batch_progress(self, task: ImportTask, completed_count: int, total_count: int, status_text: str) -> None:
        total = max(0, int(total_count or 0))
        completed = max(0, int(completed_count or 0))
        task.total_pages = total
        task.downloaded_pages = completed
        task.progress = int((completed / total) * 100) if total > 0 else 100
        task.message = f"{status_text} {completed} / {total}"
        self._save_tasks()

    def _execute_batch_content_task(self, task: ImportTask) -> Dict:
        item_ids = self._extract_task_item_ids(task)
        if not item_ids:
            return {"success": False, "error": "缺少待处理内容"}

        total_count = len(item_ids)
        self._update_batch_progress(task, 0, total_count, "正在处理")

        if task.import_type == self.TASK_TYPE_COMIC_LOCAL_METADATA_REFRESH:
            from core.runtime_profile import is_third_party_enabled
            from application.comic_app_service import ComicAppService

            if not is_third_party_enabled():
                return {"success": False, "error": "当前运行配置未启用第三方能力，无法批量补全本地漫画信息"}

            service = ComicAppService()
            processor = service.refresh_local_comic_metadata
        elif task.import_type == self.TASK_TYPE_VIDEO_LOCAL_METADATA_REFRESH:
            from core.runtime_profile import is_third_party_enabled
            from application.video_app_service import VideoAppService

            if not is_third_party_enabled():
                return {"success": False, "error": "当前运行配置未启用第三方能力，无法批量补全本地视频信息"}

            service = VideoAppService()
            processor = service.refresh_local_video_metadata
        elif task.import_type == self.TASK_TYPE_VIDEO_LOCAL_THUMBNAIL_GENERATE:
            from application.video_app_service import VideoAppService, probe_local_video_thumbnail_runtime

            runtime_capability = probe_local_video_thumbnail_runtime()
            if not bool(runtime_capability.get("supported")):
                reason = str(runtime_capability.get("reason") or "").strip() or "当前运行时不支持本地视频缩略图"
                return {"success": False, "error": reason}

            service = VideoAppService()
            processor = service.generate_local_video_thumbnails
        else:
            return {"success": False, "error": f"不支持的批量任务类型: {task.import_type}"}

        success_count = 0
        failed_count = 0
        skipped_count = 0
        failed_items = []
        skipped_items = []

        for index, item_id in enumerate(item_ids, start=1):
            if self._is_cancel_requested(task):
                return {
                    "cancelled": True,
                    "task_type": task.import_type,
                    "content_type": task.content_type,
                    "processed_count": success_count + failed_count + skipped_count,
                    "success_count": success_count,
                    "failed_count": failed_count,
                    "skipped_count": skipped_count,
                    "failed_items": failed_items,
                    "skipped_items": skipped_items,
                    "message": f"已取消（已完成 {success_count + failed_count + skipped_count} / {total_count}）",
                }

            try:
                result = processor(item_id)
            except Exception as exc:
                error_message = str(exc).strip() or "处理失败"
                failed_count += 1
                failed_items.append({
                    "id": item_id,
                    "error": error_message,
                })
                completed_count = index
                self._update_batch_progress(task, completed_count, total_count, "已完成")
                error_logger.exception("批量任务处理单项失败: task=%s item=%s", task.task_id, item_id)
                continue

            if getattr(result, "success", False):
                success_count += 1
            else:
                error_message = str(getattr(result, "message", "") or "").strip() or "处理失败"
                target_collection = skipped_items if self._is_skip_error_message(error_message) else failed_items
                if target_collection is skipped_items:
                    skipped_count += 1
                else:
                    failed_count += 1
                target_collection.append({
                    "id": item_id,
                    "error": error_message,
                })

            completed_count = index
            self._update_batch_progress(task, completed_count, total_count, "已完成")

        return {
            "success": True,
            "task_type": task.import_type,
            "content_type": task.content_type,
            "processed_count": total_count,
            "success_count": success_count,
            "failed_count": failed_count,
            "skipped_count": skipped_count,
            "failed_items": failed_items,
            "skipped_items": skipped_items,
            "message": f"已完成 {total_count} / {total_count}",
        }

    def _execute_migrate_to_local(self, task: ImportTask) -> Dict:
        """执行预览库迁移到本地库"""
        try:
            content_type = self._normalize_content_type(task.content_type, platform=task.platform)
            item_ids = [str(item or "").strip() for item in (task.comic_ids or []) if str(item or "").strip()]
            if not item_ids and str(task.comic_id or "").strip():
                item_ids = [str(task.comic_id).strip()]

            if not item_ids:
                return {"success": False, "error": "缺少待迁移内容"}

            task.total_pages = len(item_ids)
            task.downloaded_pages = 0
            task.progress = 10
            last_progress_save = 0.0

            def update_migration_progress(update: Dict[str, Any]) -> None:
                nonlocal last_progress_save
                try:
                    progress_value = update.get("progress")
                    if progress_value is not None:
                        task.progress = max(task.progress, min(94, int(progress_value)))

                    completed_items = update.get("completed_items")
                    if completed_items is not None:
                        task.downloaded_pages = max(0, min(len(item_ids), int(completed_items)))

                    total_items = update.get("total_items")
                    if total_items is not None:
                        task.total_pages = max(1, int(total_items))

                    message = str(update.get("message") or "").strip()
                    if message:
                        task.message = message

                    now = time.time()
                    if bool(update.get("force")) or now - last_progress_save >= 1.0:
                        last_progress_save = now
                        self._save_tasks()
                except Exception as progress_error:
                    error_logger.error(f"更新预览迁移进度失败: {progress_error}")

            if content_type == "video":
                from application.video_app_service import VideoAppService

                task.title = f"预览视频迁移本地 ({len(item_ids)} 项)"
                task.message = "正在迁移预览视频到本地库..."
                self._save_tasks()

                result = VideoAppService().migrate_recommendations_to_local(
                    item_ids,
                    progress_callback=update_migration_progress,
                )
            else:
                from application.recommendation_app_service import RecommendationAppService

                task.title = f"预览漫画迁移本地 ({len(item_ids)} 项)"
                task.message = "正在迁移预览漫画到本地库..."
                self._save_tasks()

                result = RecommendationAppService().migrate_to_local(item_ids)

            if not result.success:
                return {"success": False, "error": result.message or "迁移失败"}

            data = result.data or {}
            imported_count = int(data.get("imported_count", 0) or 0)
            skipped_count = int(data.get("skipped_count", 0) or 0)
            failed_count = int(data.get("failed_count", 0) or 0)
            task.downloaded_pages = imported_count + skipped_count + failed_count
            task.progress = 95

            return {
                "success": True,
                "imported_count": imported_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
                "imported_ids": data.get("imported_ids", []),
                "skipped_ids": data.get("skipped_ids", data.get("skipped_items", [])),
                "failed_items": data.get("failed_items", []),
                "content_type": content_type,
                "title": task.title,
            }
        except Exception as e:
            error_logger.error(f"执行预览迁移到本地失败: {e}")
            return {"success": False, "error": str(e)}

    @staticmethod
    def _normalize_content_type(content_type: str, platform: Optional[str] = None) -> str:
        normalized = str(content_type or "").strip().lower()
        if normalized in {"comic", "video"}:
            return normalized

        platform_key = str(platform or "").strip().upper()
        if platform_key:
            try:
                from protocol.platform_meta import resolve_manifest_media_type, resolve_platform_manifest

                manifest = resolve_platform_manifest(platform_key)
                if manifest is not None:
                    return resolve_manifest_media_type(manifest)
            except Exception:
                pass
        return "comic"

    @staticmethod
    def _normalize_platform_value(platform: Any) -> str:
        return str(getattr(platform, "value", platform) or "").strip()

    @classmethod
    def _resolve_comic_manifest(cls, platform: Any):
        from protocol.platform_meta import resolve_platform_manifest

        platform_name = cls._normalize_platform_value(platform)
        if not platform_name:
            return None
        return resolve_platform_manifest(platform_name, media_type="comic")

    @classmethod
    def _resolve_comic_host_prefix(cls, platform: Any) -> str:
        from protocol.platform_meta import resolve_manifest_host_prefix

        manifest = cls._resolve_comic_manifest(platform)
        fallback = cls._normalize_platform_value(platform).upper()
        return resolve_manifest_host_prefix(manifest, fallback=fallback)

    @classmethod
    def _build_comic_host_id(cls, platform: Any, album_id: str) -> str:
        from protocol.platform_meta import build_prefixed_id

        return build_prefixed_id(cls._resolve_comic_host_prefix(platform), album_id)

    @classmethod
    def _resolve_comic_download_dir(cls, platform: Any) -> str:
        from core.constants import COMIC_DIR
        from protocol.platform_meta import build_platform_root_dir

        manifest = cls._resolve_comic_manifest(platform)
        return build_platform_root_dir(
            COMIC_DIR,
            manifest=manifest,
            platform_name=cls._normalize_platform_value(platform),
        )

    @classmethod
    def _resolve_comic_cover_dir(cls, platform: Any) -> str:
        from core.constants import COVER_DIR
        from protocol.platform_meta import build_platform_root_dir

        manifest = cls._resolve_comic_manifest(platform)
        return build_platform_root_dir(
            COVER_DIR,
            manifest=manifest,
            platform_name=cls._normalize_platform_value(platform),
        )

    def _execute_comic_import(self, task: ImportTask) -> Dict:
        # 批量任务期间延迟并合并 catalog index 同步，避免逐条触发索引同步/重建
        with JsonStorage.defer_catalog_index_sync():
            return self._execute_comic_import_impl(task)

    def _execute_comic_import_impl(self, task: ImportTask) -> Dict:
        """执行漫画导入操作"""
        import sys
        import os
        
        # 添加项目路径
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if project_root not in sys.path:
            sys.path.insert(0, project_root)
        
        from protocol.platform_service import get_platform_service
        from application.comic_app_service import ComicAppService
        from core.constants import TAGS_JSON_FILE
        from core.utils import normalize_total_page
        
        try:
            from protocol.platform_meta import resolve_manifest_platform_label

            platform = self._normalize_platform_value(task.platform)
            if not platform:
                return {'success': False, 'error': '缺少平台标识'}

            manifest = self._resolve_comic_manifest(platform)
            if manifest is not None:
                platform = resolve_manifest_platform_label(manifest, fallback=platform)
            platform_service = get_platform_service()
            comic_service = ComicAppService()
            
            # 从独立的标签数据库读取tag
            tag_storage = JsonDocumentRepository(TAGS_JSON_FILE, "tags", "total_tags")
            tag_db_data = tag_storage.read_document()
            existing_tags = tag_db_data.get('tags', [])
            
            # 获取漫画/推荐漫画数据库文件
            db_file = JSON_FILE if task.target == 'home' else RECOMMENDATION_JSON_FILE
            storage = JsonDocumentRepository(
                db_file,
                "comics" if task.target == "home" else "recommendations",
                "total_comics" if task.target == "home" else "total_recommendations",
            )
            db_data = storage.read_document()
            from core.utils import normalize_total_page
            
            # 使用 PlatformService 获取数据
            # 搜索或获取详情
            if task.import_type == 'by_id':
                result = platform_service.get_album_by_id(platform, task.comic_id)
                albums = result.get('albums', [])
            elif task.import_type == 'by_search':
                result = platform_service.search_albums(platform, task.keyword, max_pages=1, fast_mode=False)
                albums = result.get('albums', [])
            elif task.import_type == 'by_list':
                # 批量导入：遍历所有ID
                albums = []
                comic_ids = task.comic_ids or []
                total_comics = len(comic_ids)
                for idx, comic_id in enumerate(comic_ids):
                    try:
                        result = platform_service.get_album_by_id(platform, comic_id)
                        if result.get('albums'):
                            albums.extend(result['albums'])
                        
                        # 更新任务信息 - 显示漫画进度
                        task.title = f"批量导入 ({idx+1}/{total_comics})"
                        task.message = f"正在处理第 {idx+1}/{total_comics} 部漫画..."
                        task.progress = int((idx + 1) / total_comics * 50) if total_comics > 0 else 0
                        self._save_tasks()
                    except Exception as e:
                        error_logger.error(f"获取漫画 {comic_id} 详情失败: {e}")
                        continue
            else:
                return {'success': False, 'error': '不支持的导入类型'}
            
            if not albums:
                return {'success': False, 'error': '未找到漫画'}
            
            # 如果是批量导入，更新任务标题
            if task.import_type == 'by_list':
                task.title = f"批量导入 ({len(albums)} 部漫画)"
                task.total_pages = len(albums)
                self._save_tasks()
            else:
                # 更新任务信息
                album = albums[0]
                task.title = album.get('title', '未知漫画')
                task.total_pages = normalize_total_page(album.get('pages', 0))
                self._save_tasks()
            
            # 转换数据
            converted_data = self._convert_to_standard_format(albums, existing_tags, platform)
            
            # 如果是主页导入，需要下载图片
            if task.target == 'home':
                from protocol.platform_meta import split_prefixed_id
                
                total_comics = len(converted_data.get('comics', []))
                failed_download_ids = set()
                for idx, comic in enumerate(converted_data.get('comics', [])):
                    try:
                        _platform_key, original_id, _manifest = split_prefixed_id(
                            comic['id'],
                            media_type="comic",
                        )
                        
                        # 如果是批量导入，更新进度 - 显示漫画进度
                        if task.import_type == 'by_list':
                            task.message = f"正在下载第 {idx+1}/{total_comics} 部漫画..."
                            task.progress = int(50 + (idx + 1) / total_comics * 40) if total_comics > 0 else 50
                            task.downloaded_pages = idx + 1
                            task.total_pages = total_comics
                            self._save_tasks()
                        
                        # 使用 PlatformService 下载漫画
                        download_dir = self._resolve_comic_download_dir(platform)
                        detail, success = platform_service.download_album(
                            platform,
                            original_id,
                            download_dir=download_dir,
                            show_progress=False
                        )
                        
                        download_detail = detail if isinstance(detail, dict) else {}
                        reported_pages = download_detail.get(
                            'local_pages', download_detail.get('pages_count')
                        )
                        local_pages = normalize_total_page(reported_pages or 0)
                        if not success or (reported_pages is not None and local_pages <= 0):
                            failed_download_ids.add(str(comic.get('id') or ''))
                            error_logger.error(
                                "漫画资源下载未完成，跳过本地库落库: comic_id=%s success=%s local_pages=%s",
                                comic.get('id'), success, local_pages,
                            )
                            continue

                        comic['total_page'] = normalize_total_page(
                            reported_pages,
                            default=normalize_total_page(comic.get('total_page', 0)),
                        )
                        
                    except Exception as e:
                        failed_download_ids.add(str(comic.get('id') or ''))
                        error_logger.error(f"下载漫画失败: {e}")

                if failed_download_ids:
                    converted_data['comics'] = [
                        comic for comic in converted_data.get('comics', [])
                        if str(comic.get('id') or '') not in failed_download_ids
                    ]
                    if not converted_data['comics']:
                        return {
                            'success': False,
                            'error': '漫画元数据已获取，但图片资源下载失败或为空，未写入本地库',
                            'failed_ids': sorted(failed_download_ids),
                        }

            comic_source = 'local' if task.target == 'home' else 'preview'
            for comic in converted_data.get('comics', []):
                if not isinstance(comic, dict):
                    continue
                try:
                    comic_service._refresh_comic_persisted_metadata(comic, source=comic_source)
                except Exception as persisted_error:
                    error_logger.error(f"刷新漫画存储路径元数据失败: {comic.get('id')}, 错误: {persisted_error}")
            
            # 保存到数据库
            actual_imported_count = self._save_to_database(converted_data, task.target)
            
            return {
                'success': actual_imported_count > 0 or not failed_download_ids,
                'imported_count': actual_imported_count,
                'failed_ids': sorted(failed_download_ids) if task.target == 'home' else [],
                'title': task.title,
                'content_type': 'comic'
            }
            
        except Exception as e:
            error_logger.error(f"执行导入失败: {e}")
            return {'success': False, 'error': str(e)}

    @staticmethod
    def _normalize_video_lookup(video_id: str, platform: str) -> Tuple[str, str]:
        from application.video_runtime_support import resolve_video_lookup_context

        resolved_platform, resolved_video_id, _manifest = resolve_video_lookup_context(
            video_id=str(video_id or "").strip(),
            platform_name=str(platform or "").strip().lower(),
        )
        return str(resolved_platform or "").strip().lower(), str(resolved_video_id or "").strip()

    def _execute_video_import(self, task: ImportTask) -> Dict:
        # 批量任务期间延迟并合并 catalog index 同步；落库通过 import_videos 批量写
        with JsonStorage.defer_catalog_index_sync():
            return self._execute_video_import_impl(task)

    def _execute_video_import_impl(self, task: ImportTask) -> Dict:
        """执行视频导入操作"""
        try:
            from application.video_app_service import VideoAppService
            from application.video_runtime_support import (
                build_video_host_id,
                get_video_adapter,
                platform_allows_preview_video_download,
                resolve_video_lookup_context,
                sanitize_preview_video_value,
                schedule_video_asset_cache,
                to_proxy_image_url,
            )
            from application.tag_app_service import TagAppService
            from domain.tag.entity import ContentType
            from core.constants import VIDEO_RECOMMENDATION_JSON_FILE
            from core.utils import get_current_time

            video_service = VideoAppService()
            platform_name, _lookup_id, _manifest = resolve_video_lookup_context(
                platform_name=str(task.platform or "").strip().lower(),
            )
            tag_service = TagAppService()
            existing_tags = tag_service.get_tag_list(ContentType.VIDEO).data or []
            tag_name_to_id = {
                str(tag.get("name", "")).strip(): str(tag.get("id", "")).strip()
                for tag in existing_tags
                if isinstance(tag, dict) and str(tag.get("name", "")).strip() and str(tag.get("id", "")).strip()
            }

            preview_storage = None
            preview_db_data = None
            preview_codes = set()
            preview_dirty = False
            if task.target == "recommendation":
                preview_storage = JsonDocumentRepository(
                    VIDEO_RECOMMENDATION_JSON_FILE,
                    "video_recommendations",
                    "total_video_recommendations",
                )
                preview_db_data = preview_storage.read_document()
                preview_codes = {
                    str((v or {}).get("code", "")).strip().upper()
                    for v in preview_db_data.get("video_recommendations", [])
                    if str((v or {}).get("code", "")).strip()
                }

            if task.import_type == "by_id":
                lookups = [str(task.comic_id or "").strip()]
            elif task.import_type == "by_list":
                lookups = [str(item or "").strip() for item in (task.comic_ids or [])]
            elif task.import_type == "by_search":
                adapter = get_video_adapter(platform_name, existing_tags)
                search_result = adapter.search_videos(str(task.keyword or "").strip(), page=1, max_pages=1)
                videos = search_result.get("videos", []) if isinstance(search_result, dict) else []
                lookups = [
                    str(video.get("video_id") or video.get("code") or "").strip()
                    for video in videos
                    if isinstance(video, dict)
                ]
            else:
                return {"success": False, "error": "不支持的视频导入类型"}

            lookups = [item for item in lookups if item]
            if not lookups:
                return {"success": False, "error": "未找到可导入的视频"}

            imported_count = 0
            skipped_count = 0
            failed_count = 0
            failed_items = []
            imported_ids = []
            total_items = len(lookups)
            local_video_cache = None
            pending_video_imports = []
            if task.target == "home" and hasattr(video_service, "_build_local_video_duplicate_cache"):
                local_video_cache = video_service._build_local_video_duplicate_cache()

            for idx, raw_lookup in enumerate(lookups):
                task.message = f"正在处理第 {idx + 1}/{total_items} 个视频..."
                task.progress = int((idx / total_items) * 85) if total_items > 0 else 0
                self._save_tasks()

                try:
                    resolved_platform, resolved_lookup = self._normalize_video_lookup(raw_lookup, platform_name)
                    adapter = get_video_adapter(resolved_platform, existing_tags)
                    detail = adapter.get_video_detail(resolved_lookup)
                    if not detail and hasattr(adapter, "get_video_by_code"):
                        detail = adapter.get_video_by_code(resolved_lookup)
                        if detail and detail.get("video_id"):
                            resolved_lookup = str(detail.get("video_id")).strip() or resolved_lookup

                    if not detail:
                        failed_count += 1
                        failed_items.append({"lookup": raw_lookup, "reason": "视频不存在"})
                        continue

                    video_code = str(detail.get("code", "") or "").strip()
                    if not video_code:
                        failed_count += 1
                        failed_items.append({"lookup": raw_lookup, "reason": "缺少视频番号"})
                        continue

                    video_id_full = build_video_host_id(resolved_platform, resolved_lookup)

                    if task.target == "home":
                        duplicate_id = None
                        find_duplicate = getattr(video_service, "_find_local_video_duplicate", None)
                        if callable(find_duplicate):
                            normalize_code = getattr(video_service, "_normalize_code_for_storage", None)
                            normalized_code = normalize_code(video_code) if callable(normalize_code) else video_code
                            duplicate_id = find_duplicate(
                                video_id_full,
                                normalized_code,
                                local_video_cache=local_video_cache,
                            )
                        if duplicate_id:
                            skipped_count += 1
                            continue
                    else:
                        normalized_code = video_code.upper()
                        if normalized_code in preview_codes:
                            skipped_count += 1
                            continue

                    tag_ids = []
                    seen_tag_ids = set()
                    for tag_name in detail.get("tags", []) or []:
                        normalized_name = str(tag_name or "").strip()
                        if not normalized_name:
                            continue
                        if normalized_name not in tag_name_to_id:
                            create_result = tag_service.create_tag(normalized_name, ContentType.VIDEO)
                            if create_result.success and create_result.data:
                                new_id = str(create_result.data.get("id", "")).strip()
                                if new_id:
                                    tag_name_to_id[normalized_name] = new_id
                        tag_id = tag_name_to_id.get(normalized_name)
                        if tag_id and tag_id not in seen_tag_ids:
                            seen_tag_ids.add(tag_id)
                            tag_ids.append(tag_id)

                    cover_url = str(detail.get("cover_url", "") or "").strip()
                    cover_path_fallback = (
                        to_proxy_image_url(
                            cover_url,
                            asset_kind="cover",
                            video_id=video_id_full,
                            platform_name=resolved_platform,
                            content_id=resolved_lookup,
                        )
                        if cover_url
                        else ""
                    )
                    video_data = {
                        "id": video_id_full,
                        "title": detail.get("title", ""),
                        "code": video_code,
                        "date": detail.get("date", ""),
                        "series": detail.get("series", ""),
                        "creator": detail.get("actors", [""])[0] if detail.get("actors") else "",
                        "actors": detail.get("actors", []),
                        "magnets": detail.get("magnets", []),
                        "thumbnail_images": detail.get("thumbnail_images", []),
                        "preview_video": sanitize_preview_video_value(detail.get("preview_video", "")),
                        "cover_path": cover_path_fallback,
                        "thumbnail_images_local": [],
                        "preview_video_local": "",
                        "cover_path_local": "",
                        "tag_ids": tag_ids,
                        "list_ids": [],
                    }
                    try:
                        video_service._refresh_video_persisted_metadata(
                            video_data,
                            source="local" if task.target == "home" else "preview",
                        )
                    except Exception as persisted_error:
                        error_logger.error(f"刷新视频存储路径元数据失败: {video_id_full}, 错误: {persisted_error}")

                    if task.target == "home":
                        # 本地库批量落库：先收集，循环结束后一次写入 + 一次索引同步
                        pending_video_imports.append((video_data, resolved_platform, cover_url))
                    else:
                        now = get_current_time()
                        video_data["create_time"] = now
                        video_data["last_access_time"] = now
                        preview_db_data.setdefault("video_recommendations", []).append(video_data)
                        preview_codes.add(video_code.upper())
                        preview_dirty = True
                        schedule_video_asset_cache(
                            video_id=video_data["id"],
                            source="preview",
                            cover_url=cover_url,
                            preview_video=video_data.get("preview_video", ""),
                            thumbnail_images=video_data.get("thumbnail_images", []),
                            allow_cover=True,
                            allow_preview_video=platform_allows_preview_video_download(
                                platform=resolved_platform,
                                video_id=video_data["id"],
                            ),
                            video_service=video_service,
                        )

                    task.title = str(detail.get("title", "") or task.title or "视频导入")
                    if task.target != "home":
                        # home 路径改为批量落库成功后统一计入
                        imported_ids.append(video_id_full)
                        imported_count += 1
                except Exception as item_error:
                    failed_count += 1
                    failed_items.append({"lookup": raw_lookup, "reason": str(item_error)})
                    error_logger.error(f"导入视频失败: {raw_lookup}, 错误: {item_error}")

            if pending_video_imports:
                import_videos = getattr(video_service, "import_videos", None)
                if callable(import_videos):
                    import_result = import_videos(
                        [item[0] for item in pending_video_imports],
                        local_video_cache=local_video_cache,
                    )
                else:
                    imported_videos = []
                    failed_import_items = []
                    for video_data, _resolved_platform, _cover_url in pending_video_imports:
                        result = video_service.import_video(video_data)
                        if result.success:
                            imported_videos.append(result.data or video_data)
                        else:
                            failed_import_items.append(
                                {
                                    "lookup": video_data.get("code") or video_data.get("id") or "-",
                                    "reason": result.message or "导入失败",
                                }
                            )
                    import_result = type(
                        "_BatchImportResult",
                        (),
                        {
                            "success": bool(imported_videos),
                            "message": "" if imported_videos else "批量导入视频失败",
                            "data": {
                                "videos": imported_videos,
                                "failed_items": failed_import_items,
                            },
                        },
                    )()
                if not import_result.success:
                    failed_count += len(pending_video_imports)
                    failed_items.append(
                        {"lookup": "-", "reason": import_result.message or "批量导入视频失败"}
                    )
                else:
                    imported_map = {
                        str(item.get("id") or ""): item
                        for item in ((import_result.data or {}).get("videos") or [])
                    }
                    for video_data, resolved_platform, cover_url in pending_video_imports:
                        video_id_key = str(video_data.get("id") or "")
                        if video_id_key not in imported_map:
                            failed_count += 1
                            failed_items.append(
                                {"lookup": video_data.get("code") or video_id_key, "reason": "保存视频失败"}
                            )
                            continue
                        imported_ids.append(video_id_key)
                        imported_count += 1
                        schedule_video_asset_cache(
                            video_id=video_id_key,
                            source="local",
                            cover_url=cover_url,
                            preview_video=video_data.get("preview_video", ""),
                            thumbnail_images=video_data.get("thumbnail_images", []),
                            allow_cover=True,
                            allow_preview_video=platform_allows_preview_video_download(
                                platform=resolved_platform,
                                video_id=video_id_key,
                            ),
                            video_service=video_service,
                        )

            if preview_dirty and preview_storage:
                if not preview_storage.write_document(preview_db_data):
                    return {"success": False, "error": "写入视频预览库失败"}

            if imported_ids:
                source_key = "preview" if task.target == "recommendation" else "local"
                recent_result = video_service.apply_recent_import_tags(imported_ids, source=source_key, clear_previous=True)
                if not recent_result.success:
                    app_logger.warning(f"更新视频最近导入标签失败: {recent_result.message}")

            if imported_count == 0 and task.import_type == "by_id":
                if skipped_count > 0:
                    return {"success": False, "error": "视频已存在"}
                return {"success": False, "error": failed_items[0]["reason"] if failed_items else "视频导入失败"}

            if imported_count == 0 and failed_count > 0 and skipped_count == 0:
                return {"success": False, "error": failed_items[0]["reason"] if failed_items else "视频导入失败"}

            if task.import_type != "by_id":
                task.title = f"批量视频导入 ({imported_count}/{total_items})"

            return {
                "success": True,
                "imported_count": imported_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
                "failed_items": failed_items,
                "content_type": "video",
                "title": task.title,
            }
        except Exception as e:
            error_logger.error(f"执行视频导入失败: {e}")
            return {"success": False, "error": str(e)}

    def _execute_platform_list_import(self, task: ImportTask) -> Dict:
        """执行平台清单导入（异步任务包装）"""
        try:
            from application.list_app_service import ListAppService

            extra = task.extra_data or {}
            platform_list_id = str(extra.get("platform_list_id") or task.comic_id or "").strip()
            platform_list_name = str(extra.get("platform_list_name") or task.keyword or "").strip()
            source = str(extra.get("source") or "local").strip().lower() or "local"
            platform = str(task.platform or "").strip()

            if not platform or not platform_list_id:
                return {"success": False, "error": "缺少平台清单参数"}

            task.title = f"清单导入: {platform_list_name or platform_list_id}"
            task.message = "正在拉取并导入平台清单..."
            task.progress = 10
            self._save_tasks()

            list_service = ListAppService()
            result = list_service.import_platform_list(
                platform_str=platform,
                platform_list_id=platform_list_id,
                platform_list_name=platform_list_name,
                source=source,
            )
            if not result.success:
                return {"success": False, "error": result.message or "清单导入失败"}

            data = result.data or {}
            return {
                "success": True,
                "imported_count": int(data.get("imported_count", 0) or 0),
                "skipped_count": int(data.get("skipped_count", 0) or 0),
                "failed_count": int(data.get("failed_count", 0) or 0),
                "list_id": data.get("list_id"),
                "content_type": self._normalize_content_type(task.content_type, platform=task.platform),
                "title": task.title,
            }
        except Exception as e:
            error_logger.error(f"执行平台清单导入失败: {e}")
            return {"success": False, "error": str(e)}
    
    def _convert_to_standard_format(self, albums: List[Dict], existing_tags: List[Dict], platform) -> Dict:
        """将平台数据转换为系统标准格式"""
        from datetime import datetime
        from core.utils import get_preview_pages, normalize_total_page
        
        tag_name_to_id = {}
        existing_tag_ids = set()
        max_tag_num = 0
        
        for tag in existing_tags:
            if self._normalize_tag_content_type(tag) != "comic":
                continue
            tag_name_to_id[tag["name"]] = tag["id"]
            existing_tag_ids.add(tag["id"])
            if tag["id"].startswith("tag_"):
                try:
                    num = int(tag["id"][4:])
                    max_tag_num = max(max_tag_num, num)
                except ValueError:
                    pass
        
        new_tags = []
        comics = []
        
        # 使用 PlatformService 获取预览图片 URL
        from protocol.platform_service import get_platform_service
        platform_service = get_platform_service()
        
        for album in albums:
            comic_tag_ids = []
            seen_tags = set()
            
            for tag_name in album.get("tags", []):
                if tag_name in seen_tags:
                    continue
                seen_tags.add(tag_name)
                
                if tag_name not in tag_name_to_id:
                    max_tag_num += 1
                    new_id = f"tag_{max_tag_num:03d}"
                    
                    while new_id in existing_tag_ids:
                        max_tag_num += 1
                        new_id = f"tag_{max_tag_num:03d}"
                    
                    tag_name_to_id[tag_name] = new_id
                    existing_tag_ids.add(new_id)
                    new_tags.append({
                        "id": new_id,
                        "name": tag_name,
                        "content_type": "comic",
                        "create_time": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                    })
                
                comic_tag_ids.append(tag_name_to_id[tag_name])
            
            album_id = str(album.get("album_id", ""))
            cover_url = album.get("cover_url", "")
            local_cover_path = self._download_cover(album_id, cover_url, platform)
            
            comic = {
                "id": self._build_comic_host_id(platform, album_id),
                "title": album.get("title", ""),
                "title_jp": album.get("title_jp", ""),
                "author": album.get("author", ""),
                "desc": album.get("desc", ""),
                "cover_path": local_cover_path if local_cover_path else cover_url,
                "total_page": normalize_total_page(album.get("pages", 0)),
                "current_page": 1,
                "score": None,
                "tag_ids": comic_tag_ids,
                "list_ids": [],
                "create_time": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "last_read_time": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "is_deleted": False,
                "preview_image_urls": [],
                "preview_pages": []
            }
            
            # 使用 PlatformService 获取预览图片 URL
            try:
                total_page = normalize_total_page(comic.get('total_page', 0))
                preview_pages = get_preview_pages(total_page)
                
                # 获取预览图片 URL
                preview_urls = platform_service.get_preview_image_urls(platform, album_id, preview_pages)
                
                # 存储预览图片 URL 和页码
                comic['preview_image_urls'] = preview_urls
                comic['preview_pages'] = preview_pages
                
                from infrastructure.logger import app_logger
                app_logger.info(f"获取推荐页预览图片成功: {album_id}, 共 {len(preview_urls)} 张")
            except Exception as e:
                from infrastructure.logger import error_logger
                error_logger.error(f"获取推荐页预览图片失败 {album_id}: {e}")
                comic['preview_image_urls'] = []
                comic['preview_pages'] = []
            
            comics.append(comic)
        
        return {
            "comics": comics,
            "tags": new_tags
        }
    
    def _download_cover(self, album_id: str, cover_url: str, platform) -> str:
        """下载封面图片并保存到本地
        
        使用 PlatformService 统一处理不同平台的封面下载
        """
        import os
        from protocol.platform_service import get_platform_service
        
        if not album_id:
            return ""
        
        try:
            cover_dir = self._resolve_comic_cover_dir(platform)
            os.makedirs(cover_dir, exist_ok=True)
            cover_path = os.path.join(cover_dir, f"{album_id}.jpg")
            host_prefix = self._resolve_comic_host_prefix(platform)
            static_cover_path = f"/static/cover/{host_prefix}/{album_id}.jpg" if host_prefix else f"/static/cover/{album_id}.jpg"
            
            # 已有本地封面，直接返回
            if os.path.exists(cover_path):
                return static_cover_path
            
            # 使用 PlatformService 下载封面
            platform_service = get_platform_service()
            detail, success = platform_service.download_cover(
                platform,
                album_id,
                save_path=cover_path,
                show_progress=False
            )
            
            if success and os.path.exists(cover_path):
                app_logger.info(f"封面下载成功: {album_id} -> {static_cover_path}")
                return static_cover_path
            else:
                error_logger.warning(f"封面下载失败: {album_id}")
                return ""
            
        except Exception as e:
            error_logger.error(f"下载封面失败 {album_id}: {e}")
            return ""

    @staticmethod
    def _normalize_tag_content_type(tag: Dict[str, Any]) -> str:
        value = str((tag or {}).get("content_type", "comic") or "").strip().lower()
        return value or "comic"

    def _ensure_comic_recent_import_tag_id(self, tag_db_data: Dict[str, Any]) -> Optional[str]:
        from datetime import datetime

        tags = tag_db_data.setdefault("tags", [])
        if not isinstance(tags, list):
            tags = []
            tag_db_data["tags"] = tags

        configured = next(
            (
                tag for tag in tags
                if isinstance(tag, dict)
                and str(tag.get("id", "")).strip() == self.COMIC_RECENT_IMPORT_TAG_ID
            ),
            None,
        )
        if configured and self._normalize_tag_content_type(configured) == "comic":
            if str(configured.get("name", "")).strip() != self.COMIC_RECENT_IMPORT_TAG_NAME:
                configured["name"] = self.COMIC_RECENT_IMPORT_TAG_NAME
            configured["content_type"] = "comic"
            return self.COMIC_RECENT_IMPORT_TAG_ID

        for tag in tags:
            if not isinstance(tag, dict):
                continue
            if self._normalize_tag_content_type(tag) != "comic":
                continue
            if str(tag.get("name", "")).strip() == self.COMIC_RECENT_IMPORT_TAG_NAME:
                tag_id = str(tag.get("id", "")).strip()
                if tag_id:
                    return tag_id

        new_tag_id = self.COMIC_RECENT_IMPORT_TAG_ID
        existing_ids = {
            str(tag.get("id", "")).strip()
            for tag in tags
            if isinstance(tag, dict)
        }
        if new_tag_id in existing_ids:
            suffix = 1
            while f"{new_tag_id}_{suffix}" in existing_ids:
                suffix += 1
            new_tag_id = f"{new_tag_id}_{suffix}"

        tags.append(
            {
                "id": new_tag_id,
                "name": self.COMIC_RECENT_IMPORT_TAG_NAME,
                "content_type": "comic",
                "create_time": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            }
        )
        app_logger.info(f"创建漫画系统标签: {self.COMIC_RECENT_IMPORT_TAG_NAME} ({new_tag_id})")
        return new_tag_id
    
    def _save_to_database(self, converted_data: Dict, target: str) -> int:
        """保存到数据库"""
        from core.constants import TAGS_JSON_FILE
        from core.utils import normalize_total_page
        
        if target == 'home':
            json_file = JSON_FILE
            comics_key = 'comics'
            total_key = 'total_comics'
        else:
            json_file = RECOMMENDATION_JSON_FILE
            comics_key = 'recommendations'
            total_key = 'total_recommendations'
        
        storage = JsonDocumentRepository(json_file, comics_key, total_key)
        db_data = storage.read_document()
        
        # 保存漫画/推荐漫画数据
        new_comics = converted_data.get('comics', [])
        existing_ids = {c['id'] for c in db_data.get(comics_key, [])}
        actual_new_comics = [comic for comic in new_comics if comic['id'] not in existing_ids]
        
        # 处理tag保存到独立的标签数据库
        tag_storage = JsonDocumentRepository(TAGS_JSON_FILE, "tags", "total_tags")
        tag_db_data = tag_storage.read_document()

        recent_import_tag_id = ""
        if actual_new_comics:
            recent_import_tag_id = self._ensure_comic_recent_import_tag_id(tag_db_data) or ""

            # 清除旧漫画的最近导入tag
            if recent_import_tag_id:
                for comic in db_data.get(comics_key, []):
                    if recent_import_tag_id in comic.get('tag_ids', []):
                        comic['tag_ids'].remove(recent_import_tag_id)
                app_logger.info(f"清除旧漫画的'{self.COMIC_RECENT_IMPORT_TAG_NAME}'标签")
        
        # 添加新漫画并设置最近导入tag
        from infrastructure.persistence.progress_maintenance import finalize_pending_delete_for_id

        progress_source = "local" if target == "home" else "preview"
        for comic in actual_new_comics:
            if not finalize_pending_delete_for_id(progress_source, str(comic.get("id") or "")):
                raise RuntimeError("清理待删除阅读进度失败，已阻止重新创建同 ID 内容")
            comic['total_page'] = normalize_total_page(comic.get('total_page', 0))
            if recent_import_tag_id and recent_import_tag_id not in comic.get('tag_ids', []):
                comic.setdefault('tag_ids', []).append(recent_import_tag_id)
            
            db_data.setdefault(comics_key, []).append(comic)
            existing_ids.add(comic['id'])
        
        if actual_new_comics and recent_import_tag_id:
            app_logger.info(f"为 {len(actual_new_comics)} 个新漫画添加'{self.COMIC_RECENT_IMPORT_TAG_NAME}'标签")
        
        # 保存新tag到主数据库
        new_tags = converted_data.get('tags', [])
        existing_tag_ids = {t['id'] for t in tag_db_data.get('tags', [])}
        for tag in new_tags:
            if tag['id'] not in existing_tag_ids:
                tag_db_data.setdefault('tags', []).append(tag)
                existing_tag_ids.add(tag['id'])
        
        # 更新tag_last_updated
        tag_db_data['last_updated'] = time.strftime("%Y-%m-%d")
        tag_storage.write_document(tag_db_data)
        
        # 更新漫画/推荐漫画数据
        db_data[total_key] = len(db_data.get(comics_key, []))
        db_data['last_updated'] = time.strftime("%Y-%m-%d")
        
        storage.write_document(db_data)
        return len(actual_new_comics)
    
    def create_task(
        self,
        platform: str,
        import_type: str,
        target: str,
        comic_id: Optional[str] = None,
        keyword: Optional[str] = None,
        comic_ids: Optional[List[str]] = None,
        content_type: str = "comic",
        extra_data: Optional[Dict[str, Any]] = None
    ) -> str:
        """创建新任务"""
        task_id = str(uuid.uuid4())[:8]
        
        task = ImportTask(
            task_id=task_id,
            status=TaskStatus.PENDING,
            platform=platform,
            import_type=import_type,
            target=target,
            comic_id=comic_id,
            keyword=keyword,
            comic_ids=comic_ids,
            title="等待导入...",
            progress=0,
            total_pages=0,
            downloaded_pages=0,
            message="等待处理...",
            create_time=time.strftime("%Y-%m-%dT%H:%M:%S"),
            start_time=None,
            complete_time=None,
            error_msg=None,
            result=None,
            content_type=self._normalize_content_type(content_type, platform=platform),
            extra_data=extra_data or {},
            cancel_requested=False,
        )
        
        with self._task_lock:
            self._tasks[task_id] = task
        
        self._save_tasks()
        app_logger.info(f"创建任务: {task_id}")
        
        return task_id

    def create_batch_task(
        self,
        *,
        task_type: str,
        content_type: str,
        item_ids: List[str],
        title: str,
        platform: str = "LOCAL",
        extra_data: Optional[Dict[str, Any]] = None,
    ) -> str:
        normalized_ids = [str(item or "").strip() for item in (item_ids or []) if str(item or "").strip()]
        if not normalized_ids:
            raise ValueError("缺少待处理内容")

        task_id = str(uuid.uuid4())[:8]
        task = ImportTask(
            task_id=task_id,
            status=TaskStatus.PENDING,
            platform=str(platform or "LOCAL").strip().upper() or "LOCAL",
            import_type=str(task_type or "").strip(),
            target="local",
            comic_id=None,
            keyword=None,
            comic_ids=normalized_ids,
            title=str(title or "").strip() or "后台任务",
            progress=0,
            total_pages=len(normalized_ids),
            downloaded_pages=0,
            message="等待处理...",
            create_time=time.strftime("%Y-%m-%dT%H:%M:%S"),
            start_time=None,
            complete_time=None,
            error_msg=None,
            result=None,
            content_type=self._normalize_content_type(content_type, platform=platform),
            extra_data=extra_data or {},
            cancel_requested=False,
        )

        with self._task_lock:
            self._tasks[task_id] = task

        self._save_tasks()
        app_logger.info(f"创建批量任务: {task_id}, type={task_type}, content_type={content_type}, count={len(normalized_ids)}")
        return task_id
    
    def get_task(self, task_id: str) -> Optional[ImportTask]:
        """获取任务信息"""
        return self._tasks.get(task_id)
    
    def get_all_tasks(self, limit: int = 50) -> List[ImportTask]:
        """获取所有任务（按时间倒序）"""
        tasks = sorted(
            self._tasks.values(),
            key=lambda t: t.create_time,
            reverse=True
        )
        return tasks[:limit]
    
    def get_active_tasks(self) -> List[ImportTask]:
        """获取进行中的任务"""
        return [
            task for task in self._tasks.values()
            if task.status in (TaskStatus.PENDING, TaskStatus.PROCESSING)
        ]
    
    def cancel_task(self, task_id: str) -> bool:
        """取消任务"""
        task = self._tasks.get(task_id)
        if not task:
            return False

        if task.status == TaskStatus.PENDING:
            task.status = TaskStatus.CANCELLED
            task.message = "已取消"
            task.complete_time = time.strftime("%Y-%m-%dT%H:%M:%S")
            task.cancel_requested = False
            self._save_tasks()
            return True

        if task.status == TaskStatus.PROCESSING:
            task.cancel_requested = True
            task.message = "正在取消..."
            self._save_tasks()
            return True

        return False
    
    def delete_task(self, task_id: str) -> bool:
        """删除任务"""
        if task_id in self._tasks:
            with self._task_lock:
                del self._tasks[task_id]
            self._save_tasks()
            return True
        return False
    
    def clear_completed_tasks(self, keep_count: int = 20) -> int:
        """清理已完成的任务，保留最近N个"""
        with self._task_lock:
            completed_tasks = [
                (tid, t) for tid, t in self._tasks.items()
                if t.status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)
            ]
            
            # 按完成时间排序
            completed_tasks.sort(key=lambda x: x[1].complete_time or '', reverse=True)
            
            # 删除旧任务
            deleted_count = 0
            for tid, _ in completed_tasks[keep_count:]:
                del self._tasks[tid]
                deleted_count += 1
            
            if deleted_count > 0:
                self._save_tasks()
            
            return deleted_count


# 全局任务管理器实例
task_manager = TaskManager()
