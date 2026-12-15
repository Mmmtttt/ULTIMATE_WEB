"""Shared validation and write path for comic reading progress."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Optional

from core.constants import JSON_FILE, RECOMMENDATION_JSON_FILE
from core.utils import get_current_time
from infrastructure.persistence.catalog_index.page_count import resolve_content_total_page
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.reading_progress import (
    get_default_progress_store,
    validate_source,
)


_METADATA_FILES = {
    "local": JSON_FILE,
    "preview": RECOMMENDATION_JSON_FILE,
}


@contextmanager
def progress_write_lock(source: str) -> Iterator[None]:
    """Serialize progress validation/commit with metadata writers.

    The lock is the same path-based lock the JSON repositories use.  This keeps
    a permanent delete from removing metadata between the existence check and
    the progress commit without holding any SQLite transaction while busy work
    is done.
    """
    normalized = validate_source(source)
    with JsonStorage(_METADATA_FILES[normalized])._get_lock():
        yield


@dataclass
class ProgressUpdateOutcome:
    ok: bool
    message: str = ""
    changed: bool = False
    current_page: Optional[int] = None
    revision: int = 0


def update_comic_progress(
    source: str,
    content_id: str,
    current_page,
) -> ProgressUpdateOutcome:
    normalized = validate_source(source)
    content_id = str(content_id or "")
    if not content_id:
        return ProgressUpdateOutcome(False, "漫画不存在" if normalized == "local" else "推荐漫画不存在")

    with progress_write_lock(normalized):
        total_page = resolve_content_total_page(normalized, content_id)
        if total_page is None:
            return ProgressUpdateOutcome(
                False,
                "漫画不存在" if normalized == "local" else "推荐漫画不存在",
            )
        try:
            page = int(current_page)
        except (TypeError, ValueError):
            return ProgressUpdateOutcome(False, "保存进度失败")
        if normalized == "preview" and total_page <= 0:
            return ProgressUpdateOutcome(False, "页数信息无效，请先下载缓存后重试")
        if page < 1 or page > total_page:
            if normalized == "preview":
                return ProgressUpdateOutcome(False, f"页码超出范围: 1-{total_page}")
            return ProgressUpdateOutcome(False, "页码超出范围")

        try:
            result = get_default_progress_store().update_progress(
                normalized,
                content_id,
                page,
                get_current_time(),
            )
        except Exception as exc:
            # The API contract reports a business error, but nothing is written
            # and the previous committed position remains authoritative.
            return ProgressUpdateOutcome(False, "保存进度失败", revision=0)
        return ProgressUpdateOutcome(
            True,
            changed=bool(result.get("changed")),
            current_page=int(result.get("current_page", page)),
            revision=int(result.get("revision", 0)),
        )


__all__ = [
    "ProgressUpdateOutcome",
    "progress_write_lock",
    "update_comic_progress",
]
