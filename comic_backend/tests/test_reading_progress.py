from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import infrastructure.backup_manager as backup_manager_module
from application import library_maintenance as maintenance
from application.media_selection import matching_ids
from application.progress_compat import apply_progress_merge, preview_progress_merge
from application.reading_progress_service import update_comic_progress
from application.sync_directional_service import DirectionalSyncService
from core import storage_layout as layout
from infrastructure.backup_manager import TieredBackupManager
from infrastructure.persistence.catalog_index import CatalogIndex
from infrastructure.persistence.catalog_index.builder import rebuild_index
from infrastructure.persistence.catalog_index.connection import catalog_index_connection
from infrastructure.persistence.catalog_index.page_count import (
    get_page_count_resolver,
    invalidate_page_count_cache,
)
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.reading_progress import (
    ReadingProgressStore,
    close_progress_connections,
    default_progress_db_path,
    degraded_reason,
    get_default_progress_store,
)
from infrastructure.persistence.progress_maintenance import (
    pending_records,
    reconcile_progress_maintenance,
    record_clamp_pending,
    record_delete_pending,
)
from infrastructure.persistence.repositories.comic_repository_impl import ComicJsonRepository
from infrastructure.persistence.repositories.recommendation_repository_impl import (
    RecommendationJsonRepository,
)


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    original = layout.get_current_space_mode()
    monkeypatch.setattr(layout, "_NORMAL_DATA_DIR", str(tmp_path / "normal"))
    monkeypatch.setattr(layout, "_PRIVATE_DATA_DIR", str(tmp_path / "private"))
    layout.set_current_space_mode("normal")
    JsonStorage._locks.clear()
    close_progress_connections()
    invalidate_page_count_cache()
    yield
    close_progress_connections()
    JsonStorage._locks.clear()
    invalidate_page_count_cache()
    layout.set_current_space_mode(original)


def _save(relative_name: str, payload: dict) -> Path:
    path = Path(layout.get_meta_dir()) / relative_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _comic(comic_id: str, **extra) -> dict:
    payload = {
        "id": comic_id,
        "title": f"Comic {comic_id}",
        "author": "Tester",
        "total_page": 10,
        "current_page": 1,
        "last_read_time": "2020-01-01T00:00:00",
        "is_deleted": False,
        "tag_ids": [],
        "list_ids": [],
        "create_time": "2020-01-01T00:00:00",
    }
    payload.update(extra)
    return payload


def _seed_comic_documents(rows: list[dict], recommendation_rows: list[dict] | None = None) -> None:
    _save("comics_database.json", {"comics": rows, "total_comics": len(rows)})
    rec_rows = recommendation_rows or []
    _save(
        "recommendations_database.json",
        {"recommendations": rec_rows, "total_recommendations": len(rec_rows)},
    )
    _save("videos_database.json", {"videos": []})
    _save("video_recommendations_database.json", {"video_recommendations": []})
    _save("tags_database.json", {"tags": []})


def test_progress_store_updates_only_changed_rows_and_ignores_repeated_retry():
    store = ReadingProgressStore()
    first = store.update_progress("local", "COMIC_A", 3, "2026-01-01T10:00:00")
    assert first["changed"] is True
    assert first["revision"] == 1
    assert store.get_progress("local", "COMIC_A") == (3, "2026-01-01T10:00:00")

    repeated = store.update_progress("local", "COMIC_A", 3, "2026-01-01T10:00:00")
    assert repeated["changed"] is False
    assert repeated["revision"] == 1

    same_page_new_time = store.update_progress("local", "COMIC_A", 3, "2026-01-01T10:01:00")
    assert same_page_new_time["changed"] is True
    assert same_page_new_time["revision"] == 2

    backwards = store.update_progress("local", "COMIC_A", 2, "2026-01-01T10:02:00")
    assert backwards["changed"] is True
    assert store.get_progress("local", "COMIC_A") == (2, "2026-01-01T10:02:00")

    assert store.get_progress("preview", "COMIC_A") is None


def test_progress_store_isolated_between_spaces_and_deletes_invalidate_revision():
    store = ReadingProgressStore()
    store.update_progress("local", "COMIC_A", 4, "2026-01-01T10:00:00")
    assert store.delete_progress("local", "COMIC_A") is True
    assert store.get_progress("local", "COMIC_A") is None
    assert store.revision("local") == 2

    store.update_progress("local", "COMIC_A", 4, "2026-01-01T10:00:00")
    layout.set_current_space_mode("private")
    private_store = ReadingProgressStore()
    assert private_store.get_progress("local", "COMIC_A") is None
    private_store.update_progress("local", "COMIC_A", 8, "2026-01-01T11:00:00")
    assert private_store.get_progress("local", "COMIC_A") == (8, "2026-01-01T11:00:00")
    layout.set_current_space_mode("normal")
    assert store.get_progress("local", "COMIC_A") == (4, "2026-01-01T10:00:00")


def test_progress_write_does_not_touch_metadata_json_or_prewrite_backup():
    comics_path = _save("comics_database.json", {"comics": [_comic("COMIC_A")], "total_comics": 1})
    before_bytes = comics_path.read_bytes()
    before_mtime_ns = comics_path.stat().st_mtime_ns

    outcome = update_comic_progress("local", "COMIC_A", 7)
    assert outcome.ok is True
    assert outcome.current_page == 7
    assert comics_path.read_bytes() == before_bytes
    assert comics_path.stat().st_mtime_ns == before_mtime_ns
    assert not (Path(layout.get_meta_dir()) / "comics_database.json.bkp").exists()

    repo = ComicJsonRepository()
    loaded = repo.get_by_id("COMIC_A")
    assert loaded is not None
    assert loaded.current_page == 7

    loaded.title = "Updated Title"
    assert repo.save(loaded) is True
    document = json.loads(comics_path.read_text(encoding="utf-8"))
    saved = document["comics"][0]
    assert saved["title"] == "Updated Title"
    assert saved["current_page"] == 1
    assert saved["last_read_time"] == "2020-01-01T00:00:00"
    assert get_default_progress_store().get_progress("local", "COMIC_A")[0] == 7


def test_progress_validation_rejects_missing_and_out_of_range_without_writing():
    _save("comics_database.json", {"comics": [_comic("COMIC_A", total_page=5)], "total_comics": 1})

    assert update_comic_progress("local", "UNKNOWN", 2).ok is False
    assert update_comic_progress("local", "COMIC_A", 0).ok is False
    assert update_comic_progress("local", "COMIC_A", 6).ok is False
    assert not Path(default_progress_db_path()).exists()

    assert update_comic_progress("local", "COMIC_A", 5).ok is True
    assert get_default_progress_store().get_progress("local", "COMIC_A")[0] == 5


def test_repository_reads_preview_progress_and_save_preserves_json_baseline():
    _save("comics_database.json", {"comics": [], "total_comics": 0})
    _save(
        "recommendations_database.json",
        {"recommendations": [_comic("REC_A")], "total_recommendations": 1},
    )
    store = get_default_progress_store()
    store.update_progress("preview", "REC_A", 6, "2026-01-01T12:00:00")

    repo = RecommendationJsonRepository()
    loaded = repo.get_by_id("REC_A")
    assert loaded is not None
    assert loaded.current_page == 6
    loaded.title = "Preview Title"
    assert repo.save(loaded) is True
    document = json.loads(
        (Path(layout.get_meta_dir()) / "recommendations_database.json").read_text(encoding="utf-8")
    )
    assert document["recommendations"][0]["current_page"] == 1
    assert document["recommendations"][0]["last_read_time"] == "2020-01-01T00:00:00"


def _build_catalog_index(rows: list[dict], recommendation_rows: list[dict] | None = None) -> None:
    _seed_comic_documents(rows, recommendation_rows)
    with catalog_index_connection() as conn:
        rebuild_index(conn)


def test_catalog_index_filter_sort_and_payload_use_effective_progress_without_rebuild():
    _build_catalog_index([_comic("A"), _comic("B")])
    store = get_default_progress_store()
    store.update_progress("local", "A", 3, "2024-01-01T00:00:00")
    store.update_progress("local", "B", 1, "2023-01-01T00:00:00")

    latest = CatalogIndex().query_local_items(
        media_type="comic",
        source="local",
        sort_type="access_time",
        sort_order="desc",
        page=1,
        page_size=10,
    )
    assert latest is not None
    assert latest.rebuilt is False
    assert [item["id"] for item in latest.items] == ["A", "B"]
    assert latest.items[0]["current_page"] == 3
    assert latest.items[0]["last_read_time"] == "2024-01-01T00:00:00"

    unread = CatalogIndex().query_local_items(
        media_type="comic",
        source="local",
        unread_only=True,
        page=1,
        page_size=10,
    )
    assert unread is not None
    assert [item["id"] for item in unread.items] == ["B"]

    store.update_progress("local", "A", 4, "2025-01-01T00:00:00")
    refreshed = CatalogIndex().query_local_items(
        media_type="comic",
        source="local",
        sort_type="access_time",
        sort_order="desc",
        page=1,
        page_size=10,
    )
    assert refreshed is not None
    assert refreshed.rebuilt is False
    assert refreshed.items[0]["current_page"] == 4
    assert refreshed.items[0]["last_read_time"] == "2025-01-01T00:00:00"


def test_smart_selection_matches_with_index_enabled_and_disabled(monkeypatch):
    _build_catalog_index([_comic("A"), _comic("B")])
    store = get_default_progress_store()
    store.update_progress("local", "A", 3, "2026-01-01T10:00:00")
    store.update_progress("local", "B", 1, "2026-01-01T10:00:00")

    monkeypatch.setenv("CATALOG_INDEX_ENABLED", "1")
    indexed = matching_ids("comic", "local", {"unreadOnly": True})
    monkeypatch.setenv("CATALOG_INDEX_ENABLED", "0")
    fallback = matching_ids("comic", "local", {"unreadOnly": True})
    assert indexed == {"B"}
    assert fallback == {"B"}


def test_page_count_resolver_uses_fresh_index_without_reading_whole_json(monkeypatch):
    _build_catalog_index([_comic("A", total_page=12)])
    resolver = get_page_count_resolver()
    resolver.invalidate()
    monkeypatch.setattr(
        resolver,
        "_load_map",
        lambda source: (_ for _ in ()).throw(AssertionError("不应解析全量 JSON")),
    )
    assert resolver.resolve("local", "A") == 12
    outcome = update_comic_progress("local", "A", 8)
    assert outcome.ok is True
    assert get_default_progress_store().get_progress("local", "A")[0] == 8


def test_sync_dataset_export_merges_effective_progress():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    get_default_progress_store().update_progress("local", "A", 5, "2026-01-01T10:00:00")
    service = object.__new__(DirectionalSyncService)
    rows = service._read_dataset(
        {"file": comics_path, "root_key": "comics", "count_key": "total_comics", "kind": "list"}
    )
    assert rows[0]["current_page"] == 5
    assert rows[0]["current_unit"] == 5
    assert rows[0]["last_read_time"] == "2026-01-01T10:00:00"
    assert json.loads(comics_path.read_text(encoding="utf-8"))["comics"][0]["current_page"] == 1


def test_library_snapshot_merges_effective_progress_and_restore_replaces_it():
    _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    _save("recommendations_database.json", {"recommendations": [], "total_recommendations": 0})
    _save("videos_database.json", {"videos": []})
    _save("video_recommendations_database.json", {"video_recommendations": []})
    _save("tags_database.json", {"tags": []})
    _save("lists_database.json", {"lists": []})
    _save("authors_database.json", {"authors": []})
    _save("actors_database.json", {"actors": []})
    _save("reading_history_database.json", {"history": {"comic": [], "video": []}})
    _save("history_positions_database.json", {"items": []})
    _save("smart_lists_database.json", {"schema": 1, "items": []})

    store = get_default_progress_store()
    store.update_progress("local", "A", 4, "2026-01-01T10:00:00")
    key = maintenance.create_snapshot()["id"]
    with zipfile.ZipFile(maintenance.snapshot_path(key)) as archive:
        assert set(archive.namelist()) == set(maintenance.FILES) | {"manifest.json"}
        snapshot_doc = json.loads(archive.read("comics_database.json"))
        assert snapshot_doc["comics"][0]["current_page"] == 4

    store.update_progress("local", "A", 7, "2026-01-01T11:00:00")
    safety = maintenance.restore_snapshot(key)
    assert safety["reason"] == "before_restore"
    loaded = ComicJsonRepository().get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 4
    assert store.get_progress("local", "A") is None
    assert maintenance.snapshots()[0]["reason"] == "before_restore"


def test_permanent_delete_clears_progress_and_reimport_does_not_inherit():
    _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    store = get_default_progress_store()
    store.update_progress("local", "A", 6, "2026-01-01T10:00:00")
    repo = ComicJsonRepository()
    assert repo.delete("A") is True
    assert store.get_progress("local", "A") is None

    restored = repo.save(
        __import__("domain.comic.entity", fromlist=["Comic"]).Comic.from_dict(_comic("A", current_page=1))
    )
    assert restored is True
    loaded = repo.get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 1


def _manifest_counts(manager: TieredBackupManager) -> tuple[int, int, int]:
    return tuple(len(manager._iter_manifests(tier)) for tier in (1, 2, 3))


def _backup_file_counts(manager: TieredBackupManager) -> tuple[int, int, int]:
    return tuple(len(manager._get_tier_files(tier)) for tier in (1, 2, 3))


def test_backup_skips_unchanged_content_and_persists_baseline_across_restart():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    assert _manifest_counts(manager) == (1, 1, 1)
    assert _backup_file_counts(manager) == (1, 1, 1)
    files_before = sorted(path.name for path in manager.backup_dir.rglob("*") if path.is_file())
    before_mtime = comics_path.stat().st_mtime_ns
    state = manager._load_state()
    tier1_success = state["tiers"]["1"]["last_success"]

    # A restarted manager must reuse persisted state and create nothing.
    restarted = TieredBackupManager(str(comics_path))
    restarted.perform_backup(force=True)
    assert _manifest_counts(restarted) == (1, 1, 1)
    assert _backup_file_counts(restarted) == (1, 1, 1)
    assert sorted(path.name for path in restarted.backup_dir.rglob("*") if path.is_file()) == files_before
    assert restarted._load_state()["tiers"]["1"]["last_success"] == tier1_success
    assert comics_path.stat().st_mtime_ns == before_mtime


def test_backup_touch_same_content_does_not_create_new_metadata_copy():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    before_files = _backup_file_counts(manager)

    original = comics_path.read_bytes()
    comics_path.write_bytes(original)
    manager.perform_backup(force=True)
    assert _backup_file_counts(manager) == before_files
    assert _manifest_counts(manager) == (1, 1, 1)


def test_progress_only_change_adds_progress_snapshot_not_metadata_copy_and_restores_pair():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    metadata_files_before = _backup_file_counts(manager)

    store = get_default_progress_store()
    store.update_progress("local", "A", 3, "2026-01-01T10:00:00")
    manager.perform_backup(force=True)
    assert _backup_file_counts(manager) == metadata_files_before
    assert _manifest_counts(manager) == (2, 2, 2)
    progress_files = list((manager.backup_dir / "progress").rglob("*.json"))
    assert len(progress_files) == 1

    store.update_progress("local", "A", 9, "2026-01-01T11:00:00")
    assert manager.restore_from_tier(1) is True
    assert store.get_progress("local", "A") == (3, "2026-01-01T10:00:00")
    assert manager.restore_from_tier(2) is True
    assert store.get_progress("local", "A") == (3, "2026-01-01T10:00:00")


def test_empty_progress_snapshot_is_restored_as_empty_not_old_override():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)

    store = get_default_progress_store()
    store.update_progress("local", "A", 7, "2026-01-01T10:00:00")
    assert manager.restore_from_tier(1) is True
    assert store.get_progress("local", "A") is None
    loaded = ComicJsonRepository().get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 1


def test_backup_rotation_keeps_three_versions_and_protects_referenced_metadata(monkeypatch):
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    tick = [10_000_000_000_000]
    monkeypatch.setattr(backup_manager_module.time, "time_ns", lambda: tick.__setitem__(0, tick[0] + 1) or tick[0])
    for index in range(5):
        _save("comics_database.json", {"comics": [_comic("A", title=f"Version {index}")], "total_comics": 1})
        manager.perform_backup(force=True)
    assert _manifest_counts(manager) == (3, 3, 3)
    assert _backup_file_counts(manager) == (3, 3, 3)


def test_tier_two_promotes_pending_tier_one_version_even_when_tier_one_is_not_due():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    manager.TIER1_INTERVAL = 0
    manager.TIER2_INTERVAL = 10**9
    manager.TIER3_INTERVAL = 10**9
    _save("comics_database.json", {"comics": [_comic("A", title="New Title")], "total_comics": 1})
    manager.perform_backup()
    assert _manifest_counts(manager)[0] == 2
    assert _manifest_counts(manager)[1] == 1

    manager.TIER1_INTERVAL = 10**9
    manager.TIER2_INTERVAL = 0
    manager.perform_backup()
    assert _manifest_counts(manager)[0] == 2
    assert _manifest_counts(manager)[1] == 2


def test_legacy_tier_file_restore_uses_pages_from_the_backup_document():
    _save("comics_database.json", {"comics": [_comic("A", current_page=8)], "total_comics": 1})
    manager = TieredBackupManager(str(Path(layout.get_meta_dir()) / "comics_database.json"))
    legacy_file = manager.backup_dir / f"{manager.base_name}_tier1_20250101_120000.bkp"
    legacy_file.write_text(
        json.dumps({"comics": [_comic("A", current_page=8)], "total_comics": 1}, ensure_ascii=False),
        encoding="utf-8",
    )
    # Simulate an upgrade that has not yet written recovery manifests.
    assert manager.restore_from_tier(1) is True
    stored = get_default_progress_store().get_progress("local", "A")
    assert stored is not None
    assert stored[0] == 8


def test_total_page_decrease_clamps_progress_and_clears_journal():
    _save("comics_database.json", {"comics": [_comic("A", total_page=10)], "total_comics": 1})
    store = get_default_progress_store()
    store.update_progress("local", "A", 8, "2026-01-01T10:00:00")
    repo = ComicJsonRepository()
    loaded = repo.get_by_id("A")
    assert loaded is not None
    loaded.total_page = 5
    assert repo.save(loaded) is True
    assert store.get_progress("local", "A")[0] == 5
    assert pending_records() == []
    assert not (Path(layout.get_meta_dir()) / "progress_maintenance.json").exists()


def test_restart_reconcile_completes_delete_when_json_already_removed():
    _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    store = get_default_progress_store()
    store.update_progress("local", "A", 6, "2026-01-01T10:00:00")
    record_delete_pending("local", "A", store.get_progress("local", "A"))
    _save("comics_database.json", {"comics": [], "total_comics": 0})

    summary = reconcile_progress_maintenance()
    assert summary["completed"] == 1
    assert summary["remaining"] == 0
    assert store.get_progress("local", "A") is None
    assert pending_records() == []


def test_restart_reconcile_discards_delete_when_json_still_contains_content():
    _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    store = get_default_progress_store()
    store.update_progress("local", "A", 6, "2026-01-01T10:00:00")
    record_delete_pending("local", "A", store.get_progress("local", "A"))

    summary = reconcile_progress_maintenance()
    assert summary["discarded"] == 1
    assert store.get_progress("local", "A")[0] == 6
    assert pending_records() == []


def test_recreate_after_delete_finalizes_pending_progress_cleanup():
    _save("comics_database.json", {"comics": [], "total_comics": 0})
    store = get_default_progress_store()
    store.update_progress("local", "A", 6, "2026-01-01T10:00:00")
    record_delete_pending("local", "A", store.get_progress("local", "A"))

    repo = ComicJsonRepository()
    from domain.comic import Comic

    assert repo.save(Comic.from_dict(_comic("A", current_page=1))) is True
    assert store.get_progress("local", "A") is None
    loaded = repo.get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 1
    assert pending_records() == []


def test_restart_reconcile_clamps_page_for_matching_json_total():
    _save("comics_database.json", {"comics": [_comic("A", total_page=5)], "total_comics": 1})
    store = get_default_progress_store()
    store.update_progress("local", "A", 9, "2026-01-01T10:00:00")
    record_clamp_pending("local", "A", (9, "2026-01-01T10:00:00"), 5)

    summary = reconcile_progress_maintenance()
    assert summary["completed"] == 1
    assert store.get_progress("local", "A")[0] == 5
    assert pending_records() == []


def test_downgrade_export_merges_progress_and_archives_stale_database():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    _save("recommendations_database.json", {"recommendations": [], "total_recommendations": 0})
    store = get_default_progress_store()
    store.update_progress("local", "A", 5, "2026-01-01T10:00:00")

    preview = preview_progress_merge()
    assert preview["changed_items"]["local"] == 1
    assert preview["progress_rows"]["local"] == 1
    assert preview["applied"] is False
    assert json.loads(comics_path.read_text(encoding="utf-8"))["comics"][0]["current_page"] == 1

    result = apply_progress_merge()
    assert result["applied"] is True
    assert result["verified"] is True
    assert result["db_backed_up"] is True
    assert result["progress_db_archived"] is True
    assert not Path(default_progress_db_path()).exists()
    backed_up = Path(result["backup_dir"])
    assert (backed_up / "comics_database.json").exists()
    assert (backed_up / "reading_progress.db").exists()

    document = json.loads(comics_path.read_text(encoding="utf-8"))
    assert document["comics"][0]["current_page"] == 5
    assert document["comics"][0]["last_read_time"] == "2026-01-01T10:00:00"

    loaded = ComicJsonRepository().get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 5
    assert update_comic_progress("local", "A", 6).ok is True
    assert ComicJsonRepository().get_by_id("A").current_page == 6


def test_inprocess_write_marks_source_for_digest_check_on_coarse_filesystem(monkeypatch):
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    original_stat = comics_path.stat()

    store = JsonStorage("comics_database.json")
    document = store.read()
    document["comics"][0]["title"] = "Comic X"
    assert store.write(document) is True
    os.utime(comics_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    monkeypatch.setattr(
        backup_manager_module,
        "_file_signature",
        lambda path: {"size": 1, "mtime_ns": 2, "ino": 0, "ctime_ns": 0},
    )
    manager.TIER1_INTERVAL = 0
    manager.TIER2_INTERVAL = 10**9
    manager.TIER3_INTERVAL = 10**9
    manager.perform_backup()
    assert _backup_file_counts(manager)[0] == 2
    assert _manifest_counts(manager)[0] == 2


def test_backup_aborts_when_metadata_changes_during_copy(monkeypatch):
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    monkeypatch.setattr(backup_manager_module, "_sha256_file", lambda path: "0" * 64)
    manager.perform_backup(force=True)
    assert manager._iter_manifests(1) == []
    assert manager._iter_manifests(2) == []
    assert manager._iter_manifests(3) == []
    assert not any(manager.backup_dir.glob("*.bkp"))
    assert json.loads(comics_path.read_text(encoding="utf-8"))["comics"][0]["id"] == "A"


def test_backup_managers_are_isolated_per_space_and_source():
    normal_path = _save("comics_database.json", {"comics": [_comic("A", title="Normal")], "total_comics": 1})
    normal_manager = TieredBackupManager(str(normal_path))
    normal_manager.perform_backup(force=True)
    normal_digest = normal_manager._load_state()["source"]["digest"]

    layout.set_current_space_mode("private")
    private_path = _save("comics_database.json", {"comics": [_comic("A", title="Private")], "total_comics": 1})
    private_manager = TieredBackupManager(str(private_path))
    private_manager.perform_backup(force=True)
    assert normal_manager.backup_dir != private_manager.backup_dir
    assert normal_manager._load_state()["source"]["digest"] == normal_digest
    assert private_manager.progress_db_path != normal_manager.progress_db_path

    store = get_default_progress_store()
    store.update_progress("local", "A", 4, "2026-01-01T10:00:00")
    private_manager.perform_backup(force=True)
    assert _manifest_counts(private_manager) == (2, 2, 2)
    assert _manifest_counts(normal_manager) == (1, 1, 1)
    layout.set_current_space_mode("normal")
    assert get_default_progress_store().get_progress("local", "A") is None


def test_corrupt_progress_db_degrades_reads_blocks_writes_and_backup():
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    db_path = Path(default_progress_db_path())
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_bytes(b"not a sqlite database")
    close_progress_connections()

    assert get_default_progress_store().get_progress("local", "A") is None
    assert degraded_reason() is not None

    outcome = update_comic_progress("local", "A", 2)
    assert outcome.ok is False
    assert json.loads(comics_path.read_text(encoding="utf-8"))["comics"][0]["current_page"] == 1
    loaded = ComicJsonRepository().get_by_id("A")
    assert loaded is not None
    assert loaded.current_page == 1

    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    assert manager._iter_manifests(1) == []
    assert db_path.read_bytes() == b"not a sqlite database"


def test_backup_metadata_persists_file_signature_and_digest(monkeypatch):
    comics_path = _save("comics_database.json", {"comics": [_comic("A")], "total_comics": 1})
    manager = TieredBackupManager(str(comics_path))
    manager.perform_backup(force=True)
    state = manager._load_state()
    assert state["source"]["digest"]
    assert state["source"]["signature"]["size"] == comics_path.stat().st_size
    # The source state is persisted on disk, not only in memory.
    persisted = json.loads(manager.state_file.read_text(encoding="utf-8"))
    assert persisted["source"]["digest"] == state["source"]["digest"]
