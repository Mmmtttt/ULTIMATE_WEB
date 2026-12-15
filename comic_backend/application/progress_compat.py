"""Internal downgrade helper: merge SQLite progress into compatible JSON.

New versions keep page/time in ``reading_progress.db``.  An older version only
reads the JSON documents, so before downgrading the service an operator can
preview and then apply the merged documents, back up the original files and
archive the progress database.  The archived database must stay isolated so a
later upgrade does not resurrect stale override rows.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Tuple

from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.catalog_index.page_count import invalidate_page_count_cache
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.reading_progress import (
    PROGRESS_DB_FILE_NAME,
    checkpoint_progress_db,
    close_progress_connections,
    default_progress_db_path,
    get_default_progress_store,
)


_DOCUMENTS = (
    ("comics_database.json", "comics", "local"),
    ("recommendations_database.json", "recommendations", "preview"),
)


def _current_meta_dir() -> str:
    from core.storage_layout import get_meta_dir

    return os.path.abspath(get_meta_dir())


def _merge_document(document: Dict[str, Any], data_key: str, rows: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], int]:
    merged = copy.deepcopy(document)
    progress_by_id = {
        str(row.get("id") or ""): row
        for row in rows
        if isinstance(row, dict)
    }
    items = merged.get(data_key)
    changed = 0
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            progress = progress_by_id.get(str(item.get("id") or ""))
            if not progress:
                continue
            page = int(progress.get("current_page", 1))
            try:
                total_page = int(item.get("total_page", item.get("total_units", 0)) or 0)
            except (TypeError, ValueError):
                total_page = 0
            if total_page > 0:
                page = min(max(1, page), total_page)
            read_time = str(progress.get("last_read_time") or "")
            old_page = int(item.get("current_page", item.get("current_unit", 1)) or 1)
            old_time = str(item.get("last_read_time", item.get("last_access_time", "")) or "")
            if old_page == page and old_time == read_time:
                continue
            item["current_page"] = page
            item["current_unit"] = page
            item["last_read_time"] = read_time
            item["last_access_time"] = read_time
            changed += 1
    return merged, changed


def _atomic_write_bytes(path: str, data: bytes) -> None:
    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    temp = os.path.join(directory, f".{os.path.basename(target)}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(temp, "wb") as fp:
            fp.write(data)
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


@contextmanager
def _planned() -> Iterator[Dict[str, Any]]:
    locks: List[Any] = []
    raw_documents: Dict[str, Dict[str, Any]] = {}
    stores: Dict[str, JsonStorage] = {}
    try:
        for file_name, _data_key, _source in _DOCUMENTS:
            store = JsonStorage(file_name)
            stores[file_name] = store
            lock = store._get_lock()
            lock.acquire()
            locks.append(lock)
            raw_documents[file_name] = store._read_unlocked()
        progress_snapshots = get_default_progress_store().snapshot_sources()
        merged_documents: Dict[str, Dict[str, Any]] = {}
        changes: Dict[str, int] = {}
        for file_name, data_key, source in _DOCUMENTS:
            rows = (((progress_snapshots or {}).get(source) or {}).get("rows")) or []
            merged, changed = _merge_document(raw_documents[file_name], data_key, rows)
            merged_documents[file_name] = merged
            changes[source] = changed
        yield {
            "meta_dir": _current_meta_dir(),
            "raw_documents": raw_documents,
            "merged_documents": merged_documents,
            "progress_snapshots": progress_snapshots,
            "changes": changes,
        }
    finally:
        for lock in reversed(locks):
            try:
                lock.release()
            except RuntimeError:
                pass


def preview_progress_merge() -> Dict[str, Any]:
    with _planned() as plan:
        return {
            "space_meta_dir": plan["meta_dir"],
            "changed_items": plan["changes"],
            "progress_rows": {
                source: len((snapshot or {}).get("rows") or [])
                for source, snapshot in (plan["progress_snapshots"] or {}).items()
            },
            "progress_db_exists": os.path.exists(default_progress_db_path()),
            "applied": False,
        }


def apply_progress_merge() -> Dict[str, Any]:
    """Write effective progress into JSON and isolate the old progress DB."""
    with _planned() as plan:
        meta_dir = plan["meta_dir"]
        raw_documents = plan["raw_documents"]
        merged_documents = plan["merged_documents"]
        progress_snapshots = plan["progress_snapshots"]
        db_path = os.path.join(meta_dir, PROGRESS_DB_FILE_NAME)
        stamp = f"{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns()}"
        backup_dir = os.path.join(meta_dir, f"progress_downgrade_{stamp}")
        os.makedirs(backup_dir, exist_ok=True)
        original_json_bytes = {
            file_name: json.dumps(document, ensure_ascii=False).encode("utf-8")
            for file_name, document in raw_documents.items()
        }
        try:
            for file_name, data in original_json_bytes.items():
                _atomic_write_bytes(os.path.join(backup_dir, file_name), data)
            journal_path = os.path.join(meta_dir, "progress_maintenance.json")
            if os.path.exists(journal_path):
                try:
                    shutil.move(journal_path, os.path.join(backup_dir, "progress_maintenance.json.archived"))
                except OSError as exc:
                    error_logger.warning(f"归档进度维护记录失败: {journal_path}, {exc}")
            db_backed_up = False
            if os.path.exists(db_path):
                destination = os.path.join(backup_dir, PROGRESS_DB_FILE_NAME)
                source_conn = sqlite3.connect(db_path, timeout=5)
                target_conn = sqlite3.connect(destination, timeout=5)
                try:
                    source_conn.backup(target_conn)
                    db_backed_up = True
                finally:
                    target_conn.close()
                    source_conn.close()
            for file_name, _data_key, _source in _DOCUMENTS:
                data = json.dumps(merged_documents[file_name], ensure_ascii=False, indent=2).encode("utf-8")
                _atomic_write_bytes(os.path.join(meta_dir, file_name), data)
            # The JSON now carries the effective state.  The old override
            # database must not become authoritative again after an upgrade.
            if os.path.exists(db_path):
                checkpoint_progress_db(db_path, truncate=True)
                close_progress_connections(meta_dir)
                for suffix in ("", "-wal", "-shm"):
                    source_path = db_path + suffix
                    if not os.path.exists(source_path):
                        continue
                    target_path = os.path.join(backup_dir, os.path.basename(source_path) + ".archived")
                    try:
                        shutil.move(source_path, target_path)
                    except OSError as exc:
                        error_logger.warning(f"归档旧进度文件失败: {source_path}, {exc}")
            invalidate_page_count_cache(meta_dir)
            if os.path.exists(db_path):
                # Could not move the database; leave it in place but make the
                # downgrade explicit in logs instead of claiming success.
                error_logger.error(f"降级导出后进度数据库仍然存在: {db_path}")
            else:
                try:
                    from infrastructure.persistence.catalog_index import CatalogIndex

                    if CatalogIndex.enabled():
                        CatalogIndex().rebuild()
                except Exception as exc:
                    error_logger.warning(f"降级导出后重建目录索引失败: {exc}")
            verified = all(
                len(merged_documents[file_name].get(data_key) or [])
                == len(raw_documents[file_name].get(data_key) or [])
                for file_name, data_key, _source in _DOCUMENTS
            )
            app_logger.info(
                f"阅读进度已合并导出到兼容 JSON: {meta_dir}, backup={backup_dir}, "
                f"changes={plan['changes']}, db_backed_up={db_backed_up}"
            )
            return {
                "space_meta_dir": meta_dir,
                "backup_dir": backup_dir,
                "changed_items": plan["changes"],
                "progress_rows": {
                    source: len((snapshot or {}).get("rows") or [])
                    for source, snapshot in (progress_snapshots or {}).items()
                },
                "db_backed_up": db_backed_up,
                "progress_db_archived": not os.path.exists(db_path),
                "verified": verified,
                "applied": True,
            }
        except Exception:
            for file_name, data in original_json_bytes.items():
                try:
                    _atomic_write_bytes(os.path.join(meta_dir, file_name), data)
                except Exception:
                    error_logger.exception(f"回滚降级导出 JSON 失败: {file_name}")
            raise


def preview_and_apply(apply: bool = False) -> Dict[str, Any]:
    if not apply:
        return preview_progress_merge()
    return apply_progress_merge()


__all__ = ["apply_progress_merge", "preview_and_apply", "preview_progress_merge"]
