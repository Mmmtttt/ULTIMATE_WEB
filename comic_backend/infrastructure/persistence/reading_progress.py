"""Authoritative reading progress storage.

The comic metadata JSON files stay the source for titles, page counts and all
other slow-changing fields.  Page number / last-read time live in a small
per-space SQLite database so that flipping a page never rewrites a catalog
JSON document.

Design notes:
* the database path is captured when a store is created; callers running in
  background threads must not rely on the thread-local space mode,
* readers never create a database, only an actual progress write does,
* writes use short, explicit transactions and bump a per-source revision in the
  same transaction as the row change,
* SQLite connections are owned by a per-path holder guarded by a re-entrant
  lock.  Re-using connections avoids repeatedly closing the last WAL connection
  (which would checkpoint on every save).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

PROGRESS_DB_FILE_NAME = "reading_progress.db"
PROGRESS_SOURCES: Tuple[str, ...] = ("local", "preview")
SCHEMA_VERSION = 1
DEFAULT_BUSY_TIMEOUT_MS = 5000


class ReadingProgressError(Exception):
    """Base error for the reading-progress store."""


class ReadingProgressUnavailable(ReadingProgressError):
    """The progress database exists but cannot be read or written safely."""


def validate_source(source: Any) -> str:
    normalized = str(source or "").strip().lower()
    if normalized not in PROGRESS_SOURCES:
        raise ValueError(f"unsupported progress source: {source!r}")
    return normalized


def default_progress_db_path(meta_dir: Optional[str] = None) -> str:
    if meta_dir is None:
        from core.storage_layout import get_meta_dir

        meta_dir = get_meta_dir()
    return os.path.join(str(meta_dir), PROGRESS_DB_FILE_NAME)


def progress_db_path_for_metadata_file(metadata_file: str) -> str:
    """Derive the progress database path from a metadata JSON path.

    Backup timers operate on captured absolute paths and must not consult the
    thread-local space mode, so deriving from the JSON file's directory keeps
    the manager bound to the space it was created for.
    """
    return os.path.join(os.path.dirname(os.path.abspath(str(metadata_file))), PROGRESS_DB_FILE_NAME)


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _is_network_path(path: str) -> bool:
    try:
        if os.name != "nt":
            return False
        absolute = os.path.abspath(path)
        if absolute.startswith("\\\\"):
            return True
        drive, _rest = os.path.splitdrive(absolute)
        if not drive:
            return False
        import ctypes

        drive_type = ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\")
        return int(drive_type) == 4  # DRIVE_REMOTE
    except Exception:
        return False


def _requested_journal_mode(path: str) -> str:
    override = str(os.environ.get("READING_PROGRESS_JOURNAL_MODE", "") or "").strip().upper()
    if override in {"WAL", "DELETE", "TRUNCATE", "PERSIST", "MEMORY"}:
        return override
    if _is_network_path(path):
        # WAL relies on shared-memory locking; avoid it on SMB/NFS paths.
        return "DELETE"
    return "WAL"


def _requested_synchronous() -> str:
    override = str(os.environ.get("READING_PROGRESS_SYNCHRONOUS", "") or "").strip().upper()
    if override in {"FULL", "EXTRA", "NORMAL", "OFF"}:
        return override
    return "FULL"


class _ConnectionHolder:
    __slots__ = ("path", "lock", "conn")

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(
            path,
            timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute(f"PRAGMA busy_timeout={DEFAULT_BUSY_TIMEOUT_MS}")
            self.conn.execute(f"PRAGMA synchronous={_requested_synchronous()}")
            if _is_network_path(path):
                # Existing WAL databases moved to SMB/NFS must not keep WAL
                # semantics just because they were created on a local disk.
                self.conn.execute(f"PRAGMA journal_mode={_requested_journal_mode(path)}")
        except sqlite3.Error:
            pass

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


_HOLDERS: Dict[str, _ConnectionHolder] = {}
_HOLDERS_LOCK = threading.Lock()
_DEGRADED: Dict[str, str] = {}


def _get_holder(path: str, *, create: bool) -> Optional[_ConnectionHolder]:
    absolute = os.path.abspath(path)
    holder = _HOLDERS.get(absolute)
    if holder is not None:
        return holder
    with _HOLDERS_LOCK:
        holder = _HOLDERS.get(absolute)
        if holder is not None:
            return holder
        if not create and not os.path.exists(absolute):
            return None
        created_dir = False
        if create:
            parent = os.path.dirname(absolute)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
                created_dir = True
        try:
            holder = _ConnectionHolder(absolute)
        except sqlite3.Error as exc:
            if created_dir:
                try:
                    os.rmdir(os.path.dirname(absolute))
                except OSError:
                    pass
            raise ReadingProgressUnavailable(f"无法打开进度数据库: {absolute}") from exc
        _HOLDERS[absolute] = holder
        return holder


def close_progress_connections(meta_dir: Optional[str] = None) -> int:
    """Close cached connections, optionally only for one meta directory.

    Used before moving data directories or after tests switch data paths.
    """
    target_path = os.path.abspath(default_progress_db_path(meta_dir)) if meta_dir else None
    closed = 0
    with _HOLDERS_LOCK:
        for path in list(_HOLDERS):
            if target_path is not None and os.path.normcase(path) != os.path.normcase(target_path):
                continue
            holder = _HOLDERS.pop(path)
            with holder.lock:
                holder.close()
            closed += 1
    if target_path is not None:
        _DEGRADED.pop(target_path, None)
    else:
        _DEGRADED.clear()
    return closed


def checkpoint_progress_db(db_path: str, *, truncate: bool = False) -> bool:
    """Best-effort WAL checkpoint used before data-directory migration."""
    absolute = os.path.abspath(str(db_path))
    if not os.path.exists(absolute):
        return True
    holder = _get_holder(absolute, create=False)
    if holder is None:
        return True
    try:
        with holder.lock:
            mode = "TRUNCATE" if truncate else "PASSIVE"
            holder.conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
        return True
    except sqlite3.Error:
        return False


def mark_degraded(path: str, reason: str) -> None:
    _DEGRADED[os.path.abspath(path)] = str(reason)


def degraded_reason(meta_dir: Optional[str] = None) -> Optional[str]:
    return _DEGRADED.get(os.path.abspath(default_progress_db_path(meta_dir)))


class ReadingProgressStore:
    """Transactional access to one space's reading-progress database."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = os.path.abspath(str(db_path)) if db_path else default_progress_db_path()

    # ---- connection / schema -------------------------------------------------
    def _ensure_schema(self, holder: _ConnectionHolder) -> None:
        conn = holder.conn
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.Error as exc:
            raise ReadingProgressUnavailable(f"无法读取进度数据库版本: {self.db_path}") from exc
        if version > SCHEMA_VERSION:
            raise ReadingProgressUnavailable(
                f"进度数据库版本过新: {version} > {SCHEMA_VERSION}"
            )
        if version == SCHEMA_VERSION:
            return
        try:
            journal_mode = _requested_journal_mode(self.db_path)
            conn.execute(f"PRAGMA journal_mode={journal_mode}")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS comic_progress (
                    source         TEXT NOT NULL CHECK (source IN ('local', 'preview')),
                    content_id     TEXT NOT NULL,
                    current_page   INTEGER NOT NULL CHECK (current_page >= 1),
                    last_read_time TEXT NOT NULL,
                    PRIMARY KEY (source, content_id)
                ) WITHOUT ROWID
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS progress_revision (
                    source   TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO progress_revision(source, revision) VALUES ('local', 0)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO progress_revision(source, revision) VALUES ('preview', 0)"
            )
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise ReadingProgressUnavailable(f"初始化进度数据库失败: {self.db_path}") from exc

    @contextmanager
    def _connection(self, *, create: bool, initialize: bool) -> Iterator[_ConnectionHolder]:
        holder = _get_holder(self.db_path, create=create)
        if holder is None:
            raise ReadingProgressUnavailable("进度数据库不存在")
        with holder.lock:
            if initialize:
                self._ensure_schema(holder)
            try:
                yield holder
            except sqlite3.Error as exc:
                raise ReadingProgressUnavailable(f"进度数据库操作失败: {exc}") from exc

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        holder = _get_holder(self.db_path, create=True)
        if holder is None:
            raise ReadingProgressUnavailable("无法创建进度数据库")
        with holder.lock:
            self._ensure_schema(holder)
            conn = holder.conn
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise ReadingProgressUnavailable(f"进度数据库写入失败: {exc}") from exc
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    # ---- reads --------------------------------------------------------------
    def get_progress(self, source: str, content_id: str) -> Optional[Tuple[int, str]]:
        source = validate_source(source)
        content_id = str(content_id or "")
        if not content_id:
            return None
        if not os.path.exists(self.db_path):
            return None
        holder = _get_holder(self.db_path, create=False)
        if holder is None:
            return None
        try:
            with holder.lock:
                row = holder.conn.execute(
                    "SELECT current_page, last_read_time FROM comic_progress "
                    "WHERE source = ? AND content_id = ?",
                    (source, content_id),
                ).fetchone()
            _DEGRADED.pop(self.db_path, None)
            if row is None:
                return None
            return int(row["current_page"]), str(row["last_read_time"] or "")
        except sqlite3.Error as exc:
            mark_degraded(self.db_path, f"读取进度失败: {exc}")
            return None

    def get_many(self, source: str, content_ids: Iterable[Any]) -> Dict[str, Tuple[int, str]]:
        source = validate_source(source)
        ids = [str(item) for item in (content_ids or []) if str(item)]
        if not ids or not os.path.exists(self.db_path):
            return {}
        holder = _get_holder(self.db_path, create=False)
        if holder is None:
            return {}
        result: Dict[str, Tuple[int, str]] = {}
        try:
            with holder.lock:
                conn = holder.conn
                started_transaction = False
                try:
                    if not conn.in_transaction:
                        conn.execute("BEGIN")
                        started_transaction = True
                    chunk_size = 500
                    for start in range(0, len(ids), chunk_size):
                        chunk = ids[start:start + chunk_size]
                        placeholders = ",".join("?" for _ in chunk)
                        rows = conn.execute(
                            "SELECT content_id, current_page, last_read_time FROM comic_progress "
                            f"WHERE source = ? AND content_id IN ({placeholders})",
                            [source, *chunk],
                        ).fetchall()
                        for row in rows:
                            result[str(row["content_id"])] = (
                                int(row["current_page"]),
                                str(row["last_read_time"] or ""),
                            )
                    if started_transaction:
                        conn.execute("COMMIT")
                except sqlite3.Error:
                    if started_transaction:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                    raise
            _DEGRADED.pop(self.db_path, None)
        except sqlite3.Error as exc:
            mark_degraded(self.db_path, f"批量读取进度失败: {exc}")
            return {}
        return result

    def get_all(self, source: str) -> Dict[str, Tuple[int, str]]:
        source = validate_source(source)
        if not os.path.exists(self.db_path):
            return {}
        holder = _get_holder(self.db_path, create=False)
        if holder is None:
            return {}
        try:
            with holder.lock:
                rows = holder.conn.execute(
                    "SELECT content_id, current_page, last_read_time FROM comic_progress WHERE source = ?",
                    (source,),
                ).fetchall()
            _DEGRADED.pop(self.db_path, None)
            return {
                str(row["content_id"]): (int(row["current_page"]), str(row["last_read_time"] or ""))
                for row in rows
            }
        except sqlite3.Error as exc:
            mark_degraded(self.db_path, f"读取进度失败: {exc}")
            return {}

    def revision(self, source: str) -> int:
        source = validate_source(source)
        if not os.path.exists(self.db_path):
            return 0
        with self._connection(create=False, initialize=False) as holder:
            row = holder.conn.execute(
                "SELECT revision FROM progress_revision WHERE source = ?", (source,)
            ).fetchone()
            return int(row["revision"]) if row else 0

    def snapshot_source(self, source: str) -> Dict[str, Any]:
        source = validate_source(source)
        if not os.path.exists(self.db_path):
            return {"source": source, "revision": 0, "rows": [], "exists": False}
        with self._connection(create=False, initialize=False) as holder:
            conn = holder.conn
            try:
                conn.execute("BEGIN")
                rev_row = conn.execute(
                    "SELECT revision FROM progress_revision WHERE source = ?", (source,)
                ).fetchone()
                rows = conn.execute(
                    "SELECT content_id, current_page, last_read_time FROM comic_progress "
                    "WHERE source = ? ORDER BY content_id",
                    (source,),
                ).fetchall()
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise ReadingProgressUnavailable(f"导出进度失败: {exc}") from exc
        return {
            "source": source,
            "revision": int(rev_row["revision"]) if rev_row else 0,
            "rows": [
                {
                    "id": str(row["content_id"]),
                    "current_page": int(row["current_page"]),
                    "last_read_time": str(row["last_read_time"] or ""),
                }
                for row in rows
            ],
            "exists": True,
        }

    def snapshot_sources(self, sources: Sequence[str] = PROGRESS_SOURCES) -> Dict[str, Dict[str, Any]]:
        """Read several sources from one consistent transaction."""
        normalized_sources = [validate_source(source) for source in sources]
        if not os.path.exists(self.db_path):
            return {
                source: {"source": source, "revision": 0, "rows": [], "exists": False}
                for source in normalized_sources
            }
        with self._connection(create=False, initialize=False) as holder:
            conn = holder.conn
            try:
                conn.execute("BEGIN")
                result: Dict[str, Dict[str, Any]] = {}
                for source in normalized_sources:
                    rev_row = conn.execute(
                        "SELECT revision FROM progress_revision WHERE source = ?", (source,)
                    ).fetchone()
                    rows = conn.execute(
                        "SELECT content_id, current_page, last_read_time FROM comic_progress "
                        "WHERE source = ? ORDER BY content_id",
                        (source,),
                    ).fetchall()
                    result[source] = {
                        "source": source,
                        "revision": int(rev_row["revision"]) if rev_row else 0,
                        "rows": [
                            {
                                "id": str(row["content_id"]),
                                "current_page": int(row["current_page"]),
                                "last_read_time": str(row["last_read_time"] or ""),
                            }
                            for row in rows
                        ],
                        "exists": True,
                    }
                conn.execute("COMMIT")
                return result
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise ReadingProgressUnavailable(f"导出进度失败: {exc}") from exc

    # ---- writes -------------------------------------------------------------
    def update_progress(
        self,
        source: str,
        content_id: str,
        current_page: Any,
        last_read_time: Optional[str] = None,
    ) -> Dict[str, Any]:
        source = validate_source(source)
        content_id = str(content_id or "")
        if not content_id:
            raise ValueError("content_id is required")
        page = int(current_page)
        if page < 1:
            raise ValueError("current_page must be >= 1")
        read_time = str(last_read_time) if last_read_time is not None else _now_iso()

        with self._write_transaction() as conn:
            existing = conn.execute(
                "SELECT current_page, last_read_time FROM comic_progress "
                "WHERE source = ? AND content_id = ?",
                (source, content_id),
            ).fetchone()
            if existing is not None and int(existing["current_page"]) == page and str(
                existing["last_read_time"] or ""
            ) == read_time:
                rev_row = conn.execute(
                    "SELECT revision FROM progress_revision WHERE source = ?", (source,)
                ).fetchone()
                return {
                    "changed": False,
                    "revision": int(rev_row["revision"]) if rev_row else 0,
                    "current_page": page,
                    "last_read_time": read_time,
                }
            conn.execute(
                "INSERT INTO comic_progress(source, content_id, current_page, last_read_time) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(source, content_id) DO UPDATE SET "
                "current_page = excluded.current_page, last_read_time = excluded.last_read_time",
                (source, content_id, page, read_time),
            )
            conn.execute(
                "UPDATE progress_revision SET revision = revision + 1 WHERE source = ?",
                (source,),
            )
            rev_row = conn.execute(
                "SELECT revision FROM progress_revision WHERE source = ?", (source,)
            ).fetchone()
            return {
                "changed": True,
                "revision": int(rev_row["revision"]) if rev_row else 0,
                "current_page": page,
                "last_read_time": read_time,
            }

    def clamp_progress(self, source: str, content_id: str, total_page: Any) -> bool:
        """Clamp one stored page after a page-count correction."""
        source = validate_source(source)
        try:
            total = int(total_page)
        except (TypeError, ValueError):
            return False
        if total <= 0 or not os.path.exists(self.db_path):
            return False
        with self._write_transaction() as conn:
            row = conn.execute(
                "SELECT current_page FROM comic_progress WHERE source = ? AND content_id = ?",
                (source, str(content_id)),
            ).fetchone()
            if row is None:
                return False
            page = int(row["current_page"])
            if page <= total:
                return False
            conn.execute(
                "UPDATE comic_progress SET current_page = ? WHERE source = ? AND content_id = ?",
                (total, source, str(content_id)),
            )
            conn.execute(
                "UPDATE progress_revision SET revision = revision + 1 WHERE source = ?",
                (source,),
            )
            return True

    def delete_progress(self, source: str, content_id: str) -> bool:
        source = validate_source(source)
        content_id = str(content_id or "")
        if not content_id or not os.path.exists(self.db_path):
            return False
        with self._write_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM comic_progress WHERE source = ? AND content_id = ?",
                (source, content_id),
            )
            if cursor.rowcount > 0:
                conn.execute(
                    "UPDATE progress_revision SET revision = revision + 1 WHERE source = ?",
                    (source,),
                )
                return True
            return False

    def delete_many(self, source: str, content_ids: Iterable[Any]) -> int:
        source = validate_source(source)
        ids = [str(item) for item in (content_ids or []) if str(item)]
        if not ids or not os.path.exists(self.db_path):
            return 0
        deleted = 0
        with self._write_transaction() as conn:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                cursor = conn.execute(
                    f"DELETE FROM comic_progress WHERE source = ? AND content_id IN ({placeholders})",
                    [source, *chunk],
                )
                deleted += max(0, int(cursor.rowcount or 0))
            if deleted:
                conn.execute(
                    "UPDATE progress_revision SET revision = revision + 1 WHERE source = ?",
                    (source,),
                )
        return deleted

    @staticmethod
    def _normalize_rows(rows: Iterable[Any]) -> List[Tuple[str, int, str]]:
        normalized: List[Tuple[str, int, str]] = []
        seen = set()
        for raw in rows or []:
            if isinstance(raw, dict):
                content_id = str(raw.get("id", raw.get("content_id", "")) or "")
                page = raw.get("current_page", raw.get("current_unit"))
                read_time = raw.get("last_read_time", raw.get("last_access_time", ""))
            else:
                content_id, page, read_time = raw
                content_id = str(content_id or "")
            if not content_id:
                raise ValueError("progress row is missing an id")
            page = int(page)
            if page < 1:
                raise ValueError("progress row has an invalid page")
            if content_id in seen:
                raise ValueError("duplicate progress row id")
            seen.add(content_id)
            normalized.append((content_id, page, str(read_time or "")))
        return normalized

    def _source_rows(self, conn: sqlite3.Connection, source: str) -> List[Tuple[str, int, str]]:
        rows = conn.execute(
            "SELECT content_id, current_page, last_read_time FROM comic_progress "
            "WHERE source = ? ORDER BY content_id",
            (source,),
        ).fetchall()
        return [(str(row["content_id"]), int(row["current_page"]), str(row["last_read_time"] or "")) for row in rows]

    def replace_source(self, source: str, rows: Iterable[Any]) -> bool:
        """Atomically replace one source, used by restore and migration."""
        source = validate_source(source)
        normalized = sorted(self._normalize_rows(rows))
        with self._write_transaction() as conn:
            before = self._source_rows(conn, source)
            if before == normalized:
                return False
            conn.execute("DELETE FROM comic_progress WHERE source = ?", (source,))
            conn.executemany(
                "INSERT INTO comic_progress(source, content_id, current_page, last_read_time) "
                "VALUES (?, ?, ?, ?)",
                [(source, content_id, page, read_time) for content_id, page, read_time in normalized],
            )
            conn.execute(
                "UPDATE progress_revision SET revision = revision + 1 WHERE source = ?",
                (source,),
            )
            return True

    def clear_source(self, source: str) -> bool:
        return self.replace_source(source, [])


def get_default_progress_store() -> ReadingProgressStore:
    return ReadingProgressStore()


# ---- helper used by repository / query layers ---------------------------------
def apply_effective_progress(
    items: Iterable[Any],
    source: str,
    store: Optional[ReadingProgressStore] = None,
    *,
    id_getter=None,
) -> int:
    """Overlay effective progress onto entity objects or dicts in place.

    Returns the number of objects that actually changed.  A degraded database
    leaves the original values intact and records the reason for diagnostics.
    """
    normalized_source = validate_source(source)
    objects: List[Any] = []
    ids: List[str] = []
    for item in items or []:
        if item is None:
            continue
        if isinstance(item, dict):
            item_id = item.get("id", item.get("content_id"))
        else:
            item_id = getattr(item, "id", None)
        if id_getter is not None:
            item_id = id_getter(item)
        item_id = str(item_id or "")
        if not item_id:
            continue
        objects.append(item)
        ids.append(item_id)
    if not objects:
        return 0
    active_store = store or get_default_progress_store()
    values = active_store.get_many(normalized_source, ids)
    if not values:
        return 0
    changed = 0
    for item, item_id in zip(objects, ids):
        progress = values.get(item_id)
        if progress is None:
            continue
        page, read_time = progress
        if isinstance(item, dict):
            before = (item.get("current_page", item.get("current_unit")), item.get("last_read_time", item.get("last_access_time")))
            item["current_page"] = page
            item["current_unit"] = page
            item["last_read_time"] = read_time
            item["last_access_time"] = read_time
            after = (page, read_time)
        else:
            before = (getattr(item, "current_unit", None), getattr(item, "last_access_time", None))
            try:
                item.current_unit = page
                item.last_access_time = read_time
            except Exception:
                continue
            after = (page, read_time)
        if before != after:
            changed += 1
    return changed


# Keep sqlite3 imported for type checkers and downstream monkeypatching.
__all__ = [
    "PROGRESS_DB_FILE_NAME",
    "PROGRESS_SOURCES",
    "SCHEMA_VERSION",
    "ReadingProgressError",
    "ReadingProgressUnavailable",
    "ReadingProgressStore",
    "apply_effective_progress",
    "checkpoint_progress_db",
    "close_progress_connections",
    "default_progress_db_path",
    "degraded_reason",
    "get_default_progress_store",
    "mark_degraded",
    "progress_db_path_for_metadata_file",
    "validate_source",
]
