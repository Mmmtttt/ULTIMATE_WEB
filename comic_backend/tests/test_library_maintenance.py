import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from application import library_maintenance as maintenance
from application.list_query_support import filter_media_items
from application.media_rules import parse_rules
from application.media_selection import matching_ids
from application.smart_lists import smart_lists
from application.sync_directional_service import DirectionalSyncService
from core import storage_layout as layout
from infrastructure.persistence.catalog_index import CatalogIndex
from infrastructure.persistence.json_storage import JsonStorage


def test_snapshot_write_failure_rolls_back(tmp_path, monkeypatch):
    path = save("comics", {"comics": [{"id": "a"}]})
    smart_lists("save", rule())
    key = maintenance.create_snapshot()["id"]
    save("comics", {"comics": [{"id": "new"}]})
    smart_lists("save", rule("B"))
    store = JsonStorage("smart_lists_database.json")
    monkeypatch.setattr(store, "_write_unlocked", lambda doc: False)
    with pytest.raises(OSError):
        maintenance.restore_snapshot(key)
    assert json.loads(path.read_text(encoding="utf-8"))["comics"] == [{"id": "new"}]
    assert maintenance.snapshots()[0]["reason"] == "before_restore"


def test_health_does_not_touch_external_media(tmp_path):
    external = tmp_path / "outside.cbz"
    external.write_bytes(b"original")
    save("comics", {"comics": [dict(id="LOCAL1", storage_mode="soft_ref", import_source=str(external))]})
    assert maintenance.inspect_library()["counts"] == {}
    key = maintenance.create_snapshot()["id"]
    maintenance.restore_snapshot(key)
    assert external.read_bytes() == b"original"



@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    original = layout.get_current_space_mode()
    monkeypatch.setattr(layout, "_NORMAL_DATA_DIR", str(tmp_path / "normal"))
    monkeypatch.setattr(layout, "_PRIVATE_DATA_DIR", str(tmp_path / "private"))
    layout.set_current_space_mode("normal")
    yield
    layout.set_current_space_mode(original)


def save(key, doc):
    path = Path(layout.get_meta_dir()) / (key + "_database.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def rule(name="A"):
    return dict(name=name, contentType="comic", source="library", state={"rules": {"minPages": 5}})


def test_migrate_all_clients_once_and_isolate_space():
    shared = {**rule(), "id": "legacy"}
    save("ui_state", {"clients": {
        "a": {"scopes": {"smart_lists_normal": {"items": [shared]},
                         "smart_lists_private": {"items": [dict(shared, id="other")]}}},
        "b": {"scopes": {"smart_lists_normal": {"items": [shared, dict(shared, id="two")]}}}
    }})
    one, two = smart_lists()
    assert [one["id"], two["id"]] == ["legacy", "two"]
    smart_lists("save", dict(one, name="renamed"))
    with pytest.raises(ValueError):
        smart_lists("delete", one)
    assert [x["name"] for x in smart_lists("delete", two)] == ["renamed"]
    layout.set_current_space_mode("private")
    assert smart_lists() == []
    smart_lists("save", rule("hidden"))
    layout.set_current_space_mode("normal")
    assert [x["name"] for x in smart_lists()] == ["renamed"]


@pytest.mark.parametrize("rules", [
    {"allAuthors": ["Alice", "Bob"]}, {"excludeAuthors": ["Bob"]},
    {"allLists": ["a", "b"]}, {"excludeLists": ["a"]},
    {"status": "ongoing"}, {"status": "unread"}, {"bookmark": "yes"},
    {"bookmark": "no"}, {"anyTags": ["t", "x"]},
])
def test_video_rules_index_matches_full_query(rules):
    rows = [dict(id="v1", actors=["Alice", "Bob"], list_ids=["a", "b"], tag_ids=["t"]),
            dict(id="v2", actors=["Alice"], list_ids=["b"], tag_ids=[])]
    save("videos", {"videos": rows})
    save("history_positions", {"items": [
        dict(content_type="video", content_id="v1", source="local", kind=kind)
        for kind in ("bookmark", "resume")
    ]})
    expected = filter_media_items(rows, rules=rules, media_type="video")
    assert len(expected) == 1
    result = CatalogIndex().query_local_items(media_type="video", page=1, page_size=1, rules=rules)
    assert result.total == 1
    assert result.items[0]["id"] == expected[0]["id"]
    assert matching_ids("video", "local", {"rules": rules}) == {expected[0]["id"]}


def test_page_ranges_sources_time_and_bad_rules():
    rows = [dict(id="a", current_page=5, total_page=5, create_time="2020-01-01"),
            dict(id="b", current_page=3, total_page=6)]
    save("comics", {"comics": rows})
    save("recommendations", {"recommendations": rows})
    save("history_positions", {"items": [dict(content_type="comic", content_id="a", source="local", kind="bookmark")]})
    state = {"rules": {"maxPages": 5, "minPages": 5, "status": "finished", "bookmark": "yes"}}
    assert matching_ids("comic", "local", state) == {"a"}
    assert matching_ids("comic", "preview", state) == set()
    assert matching_ids("comic", "local", {"rules": {"addedDays": 1}}) == set()
    for invalid in ({"minPages": 4, "maxPages": 2}, {"anyTags": "a"}, {"minMinutes": 1}, {"status": "bad"}):
        with pytest.raises(ValueError):
            parse_rules(invalid)


def test_smart_list_sync_only_materializes_matching_content(monkeypatch):
    rows = [dict(id="c", total_page=6, tag_ids=[], list_ids=["other"]), dict(id="short", total_page=1)]
    save("comics", {"comics": rows})
    item = smart_lists("save", rule())[0]
    service = DirectionalSyncService()
    monkeypatch.setattr(service, "_collect_list_scope_asset_paths", lambda _: [])
    key = "smart:" + item["id"]
    assert any(row["id"] == key and row["comic_count"] == 1 for row in service.list_scope_options())
    bundle = service._build_list_scope_transfer_bundle(key, {})
    assert bundle["scope"]["source_content_count"] == 1
    assert bundle["datasets"]["comics"][0]["list_ids"] == [key]
    assert "_smart" not in bundle["datasets"]["lists"][0]


def test_snapshot_restore_with_rollback_copy_and_isolation(tmp_path):
    save("comics", {"comics": [{"id": "a", "total_page": 8}]})
    save("history_positions", {"items": [{"content_id": "a", "kind": "bookmark"}]})
    save("ui_state", {"clients": {}})
    smart_lists("save", rule())
    key = maintenance.create_snapshot()["id"]
    with zipfile.ZipFile(maintenance.snapshot_path(key)) as archive:
        assert set(archive.namelist()) == set(maintenance.FILES) | {"manifest.json"}
        assert "ui_state_database.json" not in archive.namelist()
    save("comics", {"comics": [{"id": "b"}]})
    smart_lists("save", rule("B"))
    safety = maintenance.restore_snapshot(key)
    assert matching_ids("comic", "local", {}) == {"a"}
    assert len(smart_lists()) == 1
    assert safety["reason"] == "before_restore"
    maintenance.restore_snapshot(safety["id"])
    assert matching_ids("comic", "local", {}) == {"b"}
    assert len(smart_lists()) == 2
    layout.set_current_space_mode("private")
    assert maintenance.snapshots() == []
    for bad in [key, "../normal", "", "x" * 32]:
        with pytest.raises(ValueError):
            maintenance.restore_snapshot(bad)


def test_refuse_invalid_archive_before_writes():
    path = save("comics", {"comics": [{"id": "a"}]})
    key = maintenance.create_snapshot()["id"]
    with zipfile.ZipFile(maintenance.snapshot_path(key), "a") as archive:
        archive.writestr("../outside.json", "{}")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        maintenance.restore_snapshot(key)
    assert path.read_bytes() == before


def test_health_readonly_with_broken_references_and_missing_assets():
    path = save("comics", {"comics": [dict(id="LOCAL_FAILED", tag_ids=["t"], list_ids=["bad"])]})
    save("tags", {"tags": [dict(id="t", content_type="video")]})
    save("history_positions", {"items": [dict(content_id="missing", source="preview", content_type="comic")]})
    save("recommendations", {"recommendations": [dict(id="online")]})
    before = path.read_bytes()
    report = maintenance.inspect_library()
    assert report["checked"] == 2
    assert report["counts"] == {"漫画目录缺失": 1, "标签引用异常": 1, "清单引用异常": 1, "书签或进度已失效": 1}
    assert path.read_bytes() == before
