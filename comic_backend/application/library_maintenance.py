"""Metadata snapshots and explicitly requested, read-only library diagnostics."""
import copy
import json
import os
import re
import threading
import uuid
import zipfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from application.media_selection import DATASETS
from application.persisted_content_metadata import resolve_data_relative_path
from application.smart_lists import smart_lists
from core import storage_layout as layout
from core.host_platform_fallback import infer_existing_host_comic_dir
from infrastructure.logger import error_logger
from infrastructure.persistence.catalog_index import CatalogIndex
from infrastructure.persistence.catalog_index.page_count import invalidate_page_count_cache
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.reading_progress import get_default_progress_store

ROOTS = {name: name for name in (*DATASETS.values(), "tags", "lists", "authors", "actors")}
ROOTS.update(reading_history="history", history_positions="items", smart_lists="items")
FILES = {name + "_database.json": root for name, root in ROOTS.items()}
_LOCK = threading.RLock()
_SCANS = {}


def _folder():
    folder = Path(layout.get_meta_dir()) / "library_snapshots"
    if folder.is_symlink() or folder.resolve().parent != folder.parent.resolve():
        raise ValueError("备份目录无效")
    return folder


def snapshot_path(key):
    if not re.fullmatch("[a-f0-9]{32}", str(key)):
        raise ValueError("备份编号无效")
    path = _folder() / (key + ".zip")
    if path.is_symlink() or not path.is_file():
        raise ValueError("备份不存在")
    return path


def _validate(name, doc):
    rows = doc.get(FILES[name]) if isinstance(doc, dict) else None
    if name == "reading_history_database.json":
        valid = isinstance(rows, dict) and all(isinstance(rows.get(key), list) for key in ("comic", "video"))
    else:
        valid = isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
    if not valid or (name == "smart_lists_database.json" and doc.get("schema") != 1):
        raise ValueError("数据结构异常：" + name)
    return doc


@contextmanager
def _catalog():
    smart_lists()  # Migrate before the first snapshot, not after restoring it.
    with ExitStack() as stack:
        stores = {name: JsonStorage(name) for name in FILES}
        for store in stores.values():
            stack.enter_context(store._get_lock())
        docs = {}
        for name, store in stores.items():
            doc = store._read_unlocked()
            if name == "history_positions_database.json":
                doc.setdefault("items", [])
            docs[name] = _validate(name, doc)
        yield stores, docs


_PROGRESS_DOCUMENTS = (
    ("comics_database.json", "comics", "local"),
    ("recommendations_database.json", "recommendations", "preview"),
)


def _merge_documents_with_progress(docs, progress_snapshots):
    """Return a deep copy with effective progress written into comic documents.

    Snapshots keep the original ZIP file set; progress is carried by merged
    copies of the two comic JSON documents.  The raw documents stay untouched.
    """
    merged = copy.deepcopy(docs)
    for file_name, data_key, source in _PROGRESS_DOCUMENTS:
        document = merged.get(file_name)
        if not isinstance(document, dict):
            continue
        rows = (((progress_snapshots or {}).get(source) or {}).get("rows")) or []
        progress_by_id = {
            str(row.get("id") or ""): row
            for row in rows
            if isinstance(row, dict)
        }
        items = document.get(data_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            progress = progress_by_id.get(str(item.get("id") or ""))
            if not progress:
                continue
            page = int(progress.get("current_page", 1))
            read_time = str(progress.get("last_read_time") or "")
            item["current_page"] = page
            item["current_unit"] = page
            item["last_read_time"] = read_time
            item["last_access_time"] = read_time
    return merged


@contextmanager
def _catalog_with_progress():
    # Hold JSON locks while reading progress so a page-turn commit cannot slip
    # between the two halves of the snapshot.
    with _catalog() as (stores, raw_docs):
        progress_snapshots = get_default_progress_store().snapshot_sources()
        merged_docs = _merge_documents_with_progress(raw_docs, progress_snapshots)
        yield stores, raw_docs, progress_snapshots, merged_docs


def _write_snapshot(docs, reason):
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    info = {"id": uuid.uuid4().hex, "space": layout.get_current_space_mode(), "schema": 1,
            "created": datetime.now(timezone.utc).isoformat(), "reason": reason,
            "counts": {name: len(docs[name + "_database.json"][root]) for name, root in ROOTS.items()
                       if name != "reading_history"}}
    target = folder / (info["id"] + ".zip")
    temp = target.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(temp, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as archive:
            archive.writestr("manifest.json", json.dumps(info))
            for name, doc in docs.items():
                archive.writestr(name, json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()
    return info


def _read_catalog():
    # Release file locks before compressing a manual snapshot.
    with _catalog_with_progress() as (_, _raw_docs, _progress_snapshots, docs):
        return docs


def create_snapshot():
    with _LOCK:
        docs = _read_catalog()
        return _write_snapshot(docs, "manual")


def _manifest(archive, key):
    info = json.loads(archive.read("manifest.json"))
    if (info.get("schema") != 1 or info.get("id") != key or info.get("space") != layout.get_current_space_mode()
            or sorted(archive.namelist()) != sorted([*FILES, "manifest.json"])):
        raise ValueError("不兼容的备份")
    return info


def snapshots():
    items = []
    for path in _folder().glob("*.zip"):
        try:
            with zipfile.ZipFile(snapshot_path(path.stem)) as archive:
                items.append(dict(_manifest(archive, path.stem), bytes=path.stat().st_size))
        except (ValueError, KeyError, OSError, zipfile.BadZipFile):
            continue
    return sorted(items, key=lambda item: item["created"], reverse=True)


def restore_snapshot(key):
    with _LOCK:
        with zipfile.ZipFile(snapshot_path(key)) as archive:
            _manifest(archive, key)
            incoming = {name: _validate(name, json.loads(archive.read(name))) for name in FILES}
        with _catalog_with_progress() as (stores, raw_before, progress_before, merged_before):
            safety = _write_snapshot(merged_before, "before_restore")
            progress_store = get_default_progress_store()
            changed = []
            changed_sources = []
            try:
                for name, doc in incoming.items():
                    source_for_file = next(
                        (source for file_name, _root, source in _PROGRESS_DOCUMENTS if file_name == name),
                        None,
                    )
                    if source_for_file is not None:
                        needs_write = doc != raw_before[name] or doc != merged_before[name]
                    else:
                        needs_write = doc != raw_before[name]
                    if not needs_write:
                        continue
                    if not stores[name]._write_unlocked(doc):
                        raise OSError("写入失败")
                    changed.append(name)
                    if source_for_file is not None:
                        before_rows = (((progress_before or {}).get(source_for_file) or {}).get("rows")) or []
                        if before_rows:
                            progress_store.replace_source(source_for_file, [])
                            changed_sources.append((source_for_file, before_rows))
                if CatalogIndex.enabled():
                    CatalogIndex().rebuild()
            except Exception:
                for source, before_rows in reversed(changed_sources):
                    try:
                        progress_store.replace_source(source, before_rows)
                    except Exception:
                        error_logger.exception("回滚进度失败，请使用恢复前备份 %s", safety["id"])
                for name in reversed(changed):
                    try:
                        stores[name]._write_unlocked(raw_before[name])
                    except Exception:
                        error_logger.exception("回滚失败，请使用恢复前备份 %s", safety["id"])
                raise
        invalidate_page_count_cache()
        try:
            from infrastructure.persistence.progress_maintenance import reconcile_progress_maintenance

            reconcile_progress_maintenance()
        except Exception as exc:
            error_logger.warning(f"恢复后处理进度维护记录失败: {exc}")
        _SCANS.pop(layout.get_meta_dir(), None)
        return safety


def inspect_library():
    docs = {}
    samples = []
    counts = {}
    checked = 0

    def report(issue, label):
        counts[issue] = counts.get(issue, 0) + 1
        if len(samples) < 100:
            samples.append({"issue": issue, "label": str(label)[:120]})

    for name, root in FILES.items():
        store = JsonStorage(name)
        if not os.path.exists(store.json_file):
            continue
        try:
            with store._get_lock():
                doc = _validate(name, store._read_unlocked())
                docs[name.split("_database.")[0]] = doc[root]
        except (OSError, ValueError):
            report("元数据异常", name)
    refs = {table: {row.get("id"): row.get("content_type", "comic") for row in docs.get(table, [])}
            for table in ("tags", "lists")}
    live = set()
    comic_service = video_service = None
    for (mode, source), dataset in DATASETS.items():
        for row in docs.get(dataset, []):
            if row.get("is_deleted"):
                continue
            checked += 1
            key = str(row.get("id") or "")
            label = key + " · " + str(row.get("title", ""))
            identity = (mode, source, key)
            if not key or identity in live:
                report("编号缺失或重复", label)
            live.add(identity)
            for table, field, title in (("tags", "tag_ids", "标签"), ("lists", "list_ids", "清单")):
                ids = row.get(field) or []
                if len(set(ids)) != len(ids) or any(refs[table].get(x) != mode for x in ids):
                    report(title + "引用异常", label)
            if source != "local":
                continue
            try:
                if mode == "comic" and row.get("storage_mode") == "soft_ref":
                    from application.comic_app_service import ComicAppService
                    from domain.comic.entity import Comic
                    if comic_service is None:
                        comic_service = ComicAppService()
                    path, _ = comic_service._resolve_comic_storage_path(Comic.from_dict(row))
                    if not path or not os.path.exists(path):
                        report("漫画软引用失效", label)
                elif mode == "comic":
                    path = resolve_data_relative_path(row.get("storage_path_relative") or "")
                    if not path or not os.path.isdir(path):
                        path = infer_existing_host_comic_dir(key, row, comic_root=layout.get_comic_dir(),
                                                             local_root=layout.get_local_pictures_dir())
                    if not path or not os.path.isdir(path):
                        report("漫画目录缺失", label)
                    else:
                        with os.scandir(path) as entries:
                            if next(entries, None) is None:
                                report("漫画目录为空", label)
                elif row.get("local_video_path") or row.get("local_source_path") or row.get("storage_path_relative"):
                    from application.video_app_service import VideoAppService
                    from domain.video.entity import Video
                    if video_service is None:
                        video_service = VideoAppService()
                    if not video_service.resolve_local_file_for_video(Video.from_dict(row)):
                        report("视频文件缺失", label)
            except (OSError, ValueError, TypeError):
                report("文件无法访问", label)
    for item in docs.get("history_positions", []):
        if (item.get("content_type"), item.get("source"), item.get("content_id")) not in live:
            report("书签或进度已失效", item.get("content_id"))
    for item in docs.get("smart_lists", []):
        state = item.get("state", {})
        rules = state.get("rules", {})
        for table, ids in (("tags", [*state.get("includeTags", []), *state.get("excludeTags", []), *rules.get("anyTags", [])]),
                           ("lists", [*state.get("selectedListIds", []), *rules.get("allLists", []), *rules.get("excludeLists", [])])):
            if any(refs[table].get(x) != item.get("contentType") for x in ids):
                report("智能清单条件失效", item.get("name"))
                break
    return {"state": "done", "checked": checked, "counts": counts, "samples": samples}


def scan(start=False):
    key, space = layout.get_meta_dir(), layout.get_current_space_mode()

    def run():
        layout.set_current_space_mode(space)
        try:
            _SCANS[key] = inspect_library()
        except Exception:
            error_logger.exception("媒体库检查失败")
            _SCANS[key] = {"state": "error"}

    with _LOCK:
        if start and _SCANS.get(key, {}).get("state") != "running":
            _SCANS[key] = {"state": "running"}
            threading.Thread(target=run, daemon=True).start()
        return _SCANS.get(key, {"state": "idle"})
