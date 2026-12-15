"""Lightweight page-count lookups for the progress write hot path.

Updating a reading position must not parse the whole comic catalog.  The
resolver first tries a fresh, read-only catalog-index row; otherwise it builds
a small ``id -> total_page`` map once per JSON file version and reuses it until
the file identity/size/mtime changes.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from infrastructure.logger import app_logger, error_logger

from . import builder as catalog_builder


_INDEX_FILE_NAME = "catalog_index.db"
_SOURCE_DOCUMENTS = {
    "local": ("comics_database.json", "comics", "comic_local"),
    "preview": ("recommendations_database.json", "recommendations", "comic_preview"),
}


def _index_enabled() -> bool:
    value = str(os.environ.get("CATALOG_INDEX_ENABLED", "1")).strip().lower()
    return value not in {"0", "false", "no", "off"}


def _stat_signature(path: str) -> Optional[Tuple[int, int, int, int]]:
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return None
    return (
        int(stat.st_size),
        int(stat.st_mtime_ns),
        int(getattr(stat, "st_ino", 0) or 0),
        int(getattr(stat, "st_ctime_ns", 0) or 0),
    )


class ContentPageCountResolver:
    def __init__(self) -> None:
        self._map_cache: Dict[str, Tuple[Optional[Tuple[int, ...]], Dict[str, int]]] = {}
        self._load_locks: Dict[str, threading.Lock] = {}
        self._cache_lock = threading.Lock()

    # ---- catalog index fast path -------------------------------------------
    def _index_total_page(self, source: str, content_id: str) -> Optional[int]:
        if not _index_enabled():
            return None
        file_name, _data_key, logical_name = _SOURCE_DOCUMENTS[source]
        meta_dir = catalog_builder.get_meta_dir()
        index_path = os.path.join(meta_dir, _INDEX_FILE_NAME)
        document_path = os.path.join(meta_dir, file_name)
        if not os.path.exists(index_path):
            return None
        try:
            uri = "file:" + urllib.parse.quote(os.path.abspath(index_path).replace("\\", "/")) + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1)
            try:
                conn.row_factory = sqlite3.Row
                meta = conn.execute(
                    "SELECT size_bytes, mtime_ns FROM catalog_index_meta WHERE logical_name = ?",
                    (logical_name,),
                ).fetchone()
                if meta is None:
                    return None
                current_stat = _stat_signature(document_path)
                if current_stat is None:
                    current_size, current_mtime = 0, 0
                else:
                    current_size, current_mtime = current_stat[0], current_stat[1]
                if int(meta["size_bytes"]) != current_size or int(meta["mtime_ns"]) != current_mtime:
                    return None
                row = conn.execute(
                    "SELECT total_units FROM catalog_item WHERE item_key = ?",
                    (f"comic:{source}:{content_id}",),
                ).fetchone()
                if row is None:
                    return None
                return int(row["total_units"] or 0)
            finally:
                conn.close()
        except Exception as exc:  # fall back to the JSON map
            app_logger.debug(f"[page-count] catalog index lookup failed, using JSON: {exc}")
            return None

    # ---- JSON fallback ------------------------------------------------------
    def _load_map(self, source: str) -> Dict[str, int]:
        file_name, data_key, _logical_name = _SOURCE_DOCUMENTS[source]
        meta_dir = catalog_builder.get_meta_dir()
        document_path = os.path.abspath(os.path.join(meta_dir, file_name))
        signature = _stat_signature(document_path)
        with self._cache_lock:
            cached = self._map_cache.get(document_path)
            if cached is not None and cached[0] == signature:
                return cached[1]
            lock = self._load_locks.setdefault(document_path, threading.Lock())
        with lock:
            signature = _stat_signature(document_path)
            with self._cache_lock:
                cached = self._map_cache.get(document_path)
                if cached is not None and cached[0] == signature:
                    return cached[1]
            mapping: Dict[str, int] = {}
            if signature is not None:
                try:
                    with open(document_path, "r", encoding="utf-8") as fp:
                        payload = json.load(fp)
                    rows = payload.get(data_key) if isinstance(payload, dict) else None
                    for raw in rows or []:
                        if not isinstance(raw, dict):
                            continue
                        item_id = str(raw.get("id") or "")
                        if not item_id:
                            continue
                        try:
                            total = int(raw.get("total_page", raw.get("total_units", 0)) or 0)
                        except (TypeError, ValueError):
                            total = 0
                        mapping[item_id] = max(0, total)
                except json.JSONDecodeError as exc:
                    error_logger.warning(f"[page-count] metadata JSON invalid: {document_path}, {exc}")
                except OSError as exc:
                    error_logger.warning(f"[page-count] failed to read metadata: {document_path}, {exc}")
            with self._cache_lock:
                self._map_cache[document_path] = (signature, mapping)
            return mapping

    # ---- public API ---------------------------------------------------------
    def resolve(self, source: str, content_id: str) -> Optional[int]:
        source = str(source or "").strip().lower()
        if source not in _SOURCE_DOCUMENTS:
            return None
        content_id = str(content_id or "")
        if not content_id:
            return None
        indexed = self._index_total_page(source, content_id)
        if indexed is not None:
            return indexed
        return self._load_map(source).get(content_id)

    def invalidate(self, meta_dir: Optional[str] = None) -> None:
        if meta_dir is None:
            with self._cache_lock:
                self._map_cache.clear()
            return
        normalized = os.path.abspath(meta_dir)
        with self._cache_lock:
            for path in list(self._map_cache):
                if os.path.dirname(path) == normalized:
                    self._map_cache.pop(path, None)


_DEFAULT_RESOLVER = ContentPageCountResolver()


def get_page_count_resolver() -> ContentPageCountResolver:
    return _DEFAULT_RESOLVER


def resolve_content_total_page(source: str, content_id: str) -> Optional[int]:
    return _DEFAULT_RESOLVER.resolve(source, content_id)


def invalidate_page_count_cache(meta_dir: Optional[str] = None) -> None:
    _DEFAULT_RESOLVER.invalidate(meta_dir)


__all__ = [
    "ContentPageCountResolver",
    "get_page_count_resolver",
    "invalidate_page_count_cache",
    "resolve_content_total_page",
]
