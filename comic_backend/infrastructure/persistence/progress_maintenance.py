"""Small retry journal for cross-file comic progress maintenance.

Deleting a work, clamping a page after a page-count correction, or restoring a
snapshot touches both the metadata JSON and the progress SQLite database.  A
journal of the few unfinished operations lets startup finish or discard them
after an abrupt exit, without writing anything on the normal page-turn path.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.reading_progress import (
    PROGRESS_DB_FILE_NAME,
    PROGRESS_SOURCES,
    ReadingProgressStore,
    validate_source,
)


JOURNAL_FILE_NAME = "progress_maintenance.json"
JOURNAL_SCHEMA = 1

_METADATA_FILES = {
    "local": "comics_database.json",
    "preview": "recommendations_database.json",
}
_DATA_KEYS = {
    "local": "comics",
    "preview": "recommendations",
}

_LOCKS: Dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for_path(path: str) -> threading.RLock:
    normalized = os.path.normcase(os.path.abspath(path))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(normalized, threading.RLock())


def _meta_dir(meta_dir: Optional[str] = None) -> str:
    if meta_dir is None:
        from core.storage_layout import get_meta_dir

        meta_dir = get_meta_dir()
    return str(meta_dir)


def _journal_path(meta_dir: Optional[str] = None) -> str:
    return os.path.join(_meta_dir(meta_dir), JOURNAL_FILE_NAME)


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(directory, f".{os.path.basename(path)}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(temp, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2, sort_keys=True)
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


def _load_journal(meta_dir: Optional[str] = None) -> Dict[str, Any]:
    path = _journal_path(meta_dir)
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            if isinstance(payload, dict) and payload.get("schema") == JOURNAL_SCHEMA:
                records = payload.get("records")
                return {"schema": JOURNAL_SCHEMA, "records": records if isinstance(records, list) else []}
    except Exception as exc:
        error_logger.warning(f"读取进度维护记录失败: {exc}")
    return {"schema": JOURNAL_SCHEMA, "records": []}


def _save_journal(journal: Dict[str, Any], meta_dir: Optional[str] = None) -> None:
    records = journal.get("records") or []
    if not records:
        path = _journal_path(meta_dir)
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass
        return
    _atomic_write_json(_journal_path(meta_dir), {"schema": JOURNAL_SCHEMA, "records": records})


def pending_records(meta_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    with _lock_for_path(_journal_path(meta_dir)):
        return list(_load_journal(meta_dir).get("records") or [])


def _add_record(meta_dir: Optional[str], record: Dict[str, Any]) -> str:
    path = _journal_path(meta_dir)
    with _lock_for_path(path):
        journal = _load_journal(meta_dir)
        journal.setdefault("records", []).append(record)
        _save_journal(journal, meta_dir)
    return str(record["id"])


def _remove_records(record_ids: List[str], meta_dir: Optional[str] = None) -> None:
    if not record_ids:
        return
    path = _journal_path(meta_dir)
    with _lock_for_path(path):
        journal = _load_journal(meta_dir)
        wanted = {str(item) for item in record_ids if str(item)}
        journal["records"] = [
            record for record in journal.get("records", [])
            if str(record.get("id") or "") not in wanted
        ]
        _save_journal(journal, meta_dir)


def record_delete_pending(
    source: str,
    content_id: str,
    old_progress: Optional[tuple],
    meta_dir: Optional[str] = None,
) -> Optional[str]:
    normalized = validate_source(source)
    if not content_id or not old_progress:
        return None
    page, read_time = old_progress
    record = {
        "id": uuid.uuid4().hex,
        "operation": "delete_progress",
        "source": normalized,
        "content_id": str(content_id),
        "old_current_page": int(page),
        "old_last_read_time": str(read_time or ""),
        "stage": "pending",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    return _add_record(meta_dir, record)


def record_clamp_pending(
    source: str,
    content_id: str,
    old_progress: Optional[tuple],
    expected_total_page: int,
    meta_dir: Optional[str] = None,
) -> Optional[str]:
    normalized = validate_source(source)
    if not content_id or not old_progress:
        return None
    try:
        page = int(old_progress[0])
        expected = int(expected_total_page)
    except (TypeError, ValueError):
        return None
    if expected <= 0 or page <= expected:
        return None
    record = {
        "id": uuid.uuid4().hex,
        "operation": "clamp_progress",
        "source": normalized,
        "content_id": str(content_id),
        "old_current_page": page,
        "old_last_read_time": str(old_progress[1] or ""),
        "expected_total_page": expected,
        "stage": "pending",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    return _add_record(meta_dir, record)


def finalize_delete_record(record_id: Optional[str], meta_dir: Optional[str] = None) -> None:
    if record_id:
        _remove_records([record_id], meta_dir)


def finalize_clamp_record(record_id: Optional[str], meta_dir: Optional[str] = None) -> None:
    if record_id:
        _remove_records([record_id], meta_dir)


def discard_records(record_ids: List[str], meta_dir: Optional[str] = None) -> None:
    _remove_records(record_ids, meta_dir)


def _read_raw_document(source: str, meta_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    file_name = _METADATA_FILES.get(source)
    if not file_name:
        return None
    path = os.path.join(_meta_dir(meta_dir), file_name)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fp:
        payload = json.load(fp)
    return payload if isinstance(payload, dict) else None


def _document_has_content(source: str, document: Optional[Dict[str, Any]], content_id: str) -> bool:
    if document is None:
        # Missing/unreadable metadata is not proof that the deletion happened.
        return True
    data_key = _DATA_KEYS.get(source)
    rows = document.get(data_key) if isinstance(document, dict) else None
    if not isinstance(rows, list):
        return True
    return any(isinstance(row, dict) and str(row.get("id") or "") == content_id for row in rows)


def _document_total_page(source: str, document: Optional[Dict[str, Any]], content_id: str) -> Optional[int]:
    if document is None:
        return None
    data_key = _DATA_KEYS.get(source)
    rows = document.get(data_key) if isinstance(document, dict) else None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict) or str(row.get("id") or "") != content_id:
            continue
        try:
            return int(row.get("total_page", row.get("total_units", 0)) or 0)
        except (TypeError, ValueError):
            return 0
    return None


def finalize_pending_delete_for_id(
    source: str,
    content_id: str,
    meta_dir: Optional[str] = None,
) -> bool:
    """Finish pending progress cleanup before a deleted id may be recreated."""
    normalized = validate_source(source)
    path = _journal_path(meta_dir)
    with _lock_for_path(path):
        journal = _load_journal(meta_dir)
        matching = [
            record for record in journal.get("records", [])
            if record.get("operation") == "delete_progress"
            and record.get("source") == normalized
            and str(record.get("content_id") or "") == str(content_id)
        ]
        if not matching:
            return True
        store = ReadingProgressStore(os.path.join(_meta_dir(meta_dir), PROGRESS_DB_FILE_NAME))
        try:
            store.delete_progress(normalized, content_id)
        except Exception as exc:
            error_logger.error(f"完成待删除进度清理失败: {content_id}, {exc}")
            return False
        wanted = {str(record.get("id") or "") for record in matching}
        journal["records"] = [
            record for record in journal.get("records", [])
            if str(record.get("id") or "") not in wanted
        ]
        _save_journal(journal, meta_dir)
        return True


def reconcile_progress_maintenance(meta_dir: Optional[str] = None) -> Dict[str, int]:
    """Finish or discard unfinished delete/clamp operations after startup."""
    target_meta_dir = _meta_dir(meta_dir)
    path = _journal_path(target_meta_dir)
    summary = {"completed": 0, "discarded": 0, "remaining": 0}
    with _lock_for_path(path):
        journal = _load_journal(target_meta_dir)
        records = journal.get("records", [])
        if not records:
            return summary
        store = ReadingProgressStore(os.path.join(target_meta_dir, PROGRESS_DB_FILE_NAME))
        remaining: List[Dict[str, Any]] = []
        for record in records:
            operation = str(record.get("operation") or "")
            source = str(record.get("source") or "")
            content_id = str(record.get("content_id") or "")
            try:
                if source not in PROGRESS_SOURCES:
                    summary["discarded"] += 1
                    continue
                document = _read_raw_document(source, target_meta_dir)
                if operation == "delete_progress":
                    if _document_has_content(source, document, content_id):
                        # The metadata deletion never happened; keep the row.
                        summary["discarded"] += 1
                        continue
                    try:
                        store.delete_progress(source, content_id)
                    except Exception as exc:
                        error_logger.warning(f"启动清理进度失败，稍后重试: {content_id}, {exc}")
                        remaining.append(record)
                        continue
                    summary["completed"] += 1
                elif operation == "clamp_progress":
                    expected = int(record.get("expected_total_page") or 0)
                    actual = _document_total_page(source, document, content_id)
                    if actual != expected or expected <= 0:
                        summary["discarded"] += 1
                        continue
                    try:
                        store.clamp_progress(source, content_id, expected)
                    except Exception as exc:
                        error_logger.warning(f"启动修正进度页码失败，稍后重试: {content_id}, {exc}")
                        remaining.append(record)
                        continue
                    summary["completed"] += 1
                else:
                    summary["discarded"] += 1
            except Exception as exc:
                error_logger.warning(f"处理进度维护记录失败: {record.get('id')}, {exc}")
                remaining.append(record)
        journal["records"] = remaining
        _save_journal(journal, target_meta_dir)
        summary["remaining"] = len(remaining)
        if summary["completed"] or summary["discarded"]:
            app_logger.info(
                "进度维护记录启动处理完成: "
                f"completed={summary['completed']}, discarded={summary['discarded']}, "
                f"remaining={summary['remaining']}"
            )
    return summary


__all__ = [
    "JOURNAL_FILE_NAME",
    "discard_records",
    "finalize_clamp_record",
    "finalize_delete_record",
    "finalize_pending_delete_for_id",
    "pending_records",
    "reconcile_progress_maintenance",
    "record_clamp_pending",
    "record_delete_pending",
]
