from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from typing import Tuple

from PIL import Image, ImageOps, UnidentifiedImageError

from core.storage_layout import get_cache_root_dir, get_data_dir
from infrastructure.logger import app_logger


DEFAULT_WIDTH = 240
ALLOWED_WIDTHS = (120, 160, 240, 320, 360, 480, 640)
RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
_locks = [threading.Lock() for _ in range(32)]


class BookmarkThumbnailError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def build_bookmark_thumbnail(
    *, source: str, content_id: str, position: int, width=DEFAULT_WIDTH
) -> Tuple[str, bool]:
    if (source not in {"local", "preview"} or not str(content_id or "").strip() or position < 1
            or content_id in {".", ".."} or any(c in content_id for c in ("/", "\\", "\x00"))):
        raise BookmarkThumbnailError(400, "invalid bookmark thumbnail parameters")

    source_path = _resolve_page_path(source, content_id, position)
    safe_width = _normalize_width(width)
    if not source_path and source == "local":
        return _softref_thumbnail(content_id, position, safe_width)
    if not source_path or not os.path.isfile(source_path):
        raise BookmarkThumbnailError(404, "bookmark page not found")

    source_path = os.path.realpath(source_path)
    data_root = os.path.realpath(get_data_dir())
    if not _is_within(source_path, data_root):
        raise BookmarkThumbnailError(404, "bookmark page not found")

    try:
        source_stat = os.stat(source_path)
    except OSError:
        raise BookmarkThumbnailError(404, "bookmark page not found")

    # Including the active data root in the key keeps private and normal spaces isolated.
    digest = hashlib.sha256(
        f"{data_root}|{source_path}|{source_stat.st_mtime_ns}|{source_stat.st_size}|{safe_width}".encode("utf-8")
    ).hexdigest()
    return _cached_thumbnail(source_path, safe_width, digest)


def _softref_thumbnail(content_id, position, width):
    # Only the reader can resolve external files and password-protected archive members.
    from application.softref_reader_protocol import get_softref_reader

    reader = get_softref_reader("comic")
    try:
        if not reader or not reader.is_soft_ref_content(content_id):
            raise BookmarkThumbnailError(404, "bookmark page not found")
        stream, _ = reader.get_image_stream(content_id, position)
    except Exception as exc:
        raise BookmarkThumbnailError(404, "bookmark page unavailable") from exc
    with stream:
        digest = hashlib.sha256(stream.getbuffer()).hexdigest()
        return _cached_thumbnail(stream, width, digest)


def _cached_thumbnail(source_path, safe_width, digest):
    target_dir = os.path.join(get_cache_root_dir(), "bookmark_thumbnails", str(safe_width))
    target_path = os.path.join(target_dir, f"{digest}.jpg")
    if os.path.isfile(target_path):
        return target_path, False

    lock = _locks[int(digest[:2], 16) % len(_locks)]
    with lock:
        if os.path.isfile(target_path):
            return target_path, False
        os.makedirs(target_dir, exist_ok=True)
        _write_thumbnail(source_path, target_path, safe_width)
    return target_path, True


def _resolve_page_path(source: str, content_id: str, position: int) -> str:
    try:
        if source == "local":
            from utils.file_parser import file_parser

            pages = file_parser.parse_comic_images(content_id)
            return pages[position - 1] if 1 <= position <= len(pages) else ""

        from infrastructure.recommendation_cache_manager import recommendation_cache_manager

        return recommendation_cache_manager.get_cached_page_path(content_id, position) or ""
    except Exception as exc:
        app_logger.debug(f"书签页缩略图解析跳过: source={source}, content_id={content_id}, error={exc}")
        return ""


def _normalize_width(width) -> int:
    try:
        requested = int(width)
    except (TypeError, ValueError):
        requested = DEFAULT_WIDTH
    if requested <= 0:
        requested = DEFAULT_WIDTH
    return min(ALLOWED_WIDTHS, key=lambda allowed: abs(allowed - requested))


def _write_thumbnail(source_path, target_path: str, width: int) -> None:
    handle = tempfile.NamedTemporaryFile(
        prefix=".bookmark-thumb-", suffix=".tmp", dir=os.path.dirname(target_path), delete=False
    )
    temp_path = handle.name
    handle.close()
    try:
        with Image.open(source_path) as source_image:
            image = ImageOps.exif_transpose(source_image)
            image.thumbnail((width, width * 4), RESAMPLE_LANCZOS)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image.save(temp_path, "JPEG", quality=80, optimize=True, progressive=True)
        os.replace(temp_path, target_path)
    except UnidentifiedImageError:
        raise BookmarkThumbnailError(415, "unsupported bookmark page image")
    except OSError:
        raise BookmarkThumbnailError(500, "thumbnail generation failed")
    finally:
        _remove_temp(temp_path)


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(root), os.path.realpath(path)]) == os.path.realpath(root)
    except (OSError, ValueError):
        return False


def _remove_temp(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
