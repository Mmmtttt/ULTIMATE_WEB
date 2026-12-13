from flask import Flask

from api.v1.history import history_bp
import api.v1.history as history_module
from application.history_position_app_service import HistoryPositionAppService
from infrastructure.common.result import ServiceResult


class FakeStorage:
    def __init__(self, entries):
        self.data = {"items": entries}
        self.read_count = 0

    def read(self):
        self.read_count += 1
        return self.data


class FakeRepository:
    def __init__(self, items):
        self.items = items
        self.batch_reads = 0

    def get_many_by_ids(self, content_ids):
        self.batch_reads += 1
        return [self.items[item_id] for item_id in content_ids if item_id in self.items]


def bookmark(content_id, source="local", **extra):
    return {
        "kind": "bookmark", "content_type": "comic", "source": source,
        "content_id": content_id, "position": extra.pop("position", 3),
        "part": 0, "updated_at": extra.pop("updated_at", "2026-01-01T00:00:00"), **extra,
    }


def make_service(entries, local_items, preview_items):
    storage = FakeStorage(entries)
    local = FakeRepository(local_items)
    preview = FakeRepository(preview_items)
    service = HistoryPositionAppService(
        storage=storage,
        comic_repository=local,
        recommendation_repository=preview,
        video_repository=FakeRepository({}),
        video_recommendation_repository=FakeRepository({}),
    )
    return service, storage, local, preview


def test_bookmark_wall_merges_sources_drops_deleted_and_keeps_missing_cache():
    entries = [
        bookmark("local-1", updated_at="2026-01-03", note="memo"),
        bookmark("preview-1", "preview", updated_at="2026-01-02"),
        bookmark("deleted", updated_at="2026-01-04"),
        bookmark("cache-miss", updated_at="2026-01-01"),
        bookmark("removed", updated_at="2026-01-05"),
        {**bookmark("video-entry"), "content_type": "video"},
        {**bookmark("resume-entry"), "kind": "resume"},
    ]
    service, storage, local, preview = make_service(
        entries,
        {
            "local-1": {"id": "local-1", "title": "Local", "author": "A", "tag_ids": ["t1"]},
            "deleted": {"id": "deleted", "title": "Deleted", "is_deleted": True},
            "cache-miss": {"id": "cache-miss", "title": "Missing page"},
        },
        {"preview-1": {"id": "preview-1", "title": "Preview", "creator": "B"}},
    )

    result = service.list_bookmark_wall({"page": 1, "page_size": 24, "order": "latest"})

    assert result.success
    data = result.data
    assert data["total"] == 3
    assert [item["content_id"] for item in data["items"]] == ["local-1", "preview-1", "cache-miss"]
    assert data["items"][0]["note"] == "memo"
    assert data["items"][2]["title"] == "Missing page"
    assert data["available_authors"] == ["A", "B"]
    assert storage.read_count == 1
    assert local.batch_reads == preview.batch_reads == 1


def test_bookmark_wall_applies_shared_filters_and_reports_pagination():
    entries = [bookmark(f"c{i}", updated_at=f"2026-01-0{i}") for i in range(1, 4)]
    local_items = {
        "c1": {"id": "c1", "title": "One", "author": "A", "score": 7, "tag_ids": ["include"],
               "list_ids": ["list"], "current_page": 1},
        "c2": {"id": "c2", "title": "Two", "author": "B", "score": 9, "tag_ids": ["include", "exclude"],
               "list_ids": ["list"], "current_page": 1},
        "c3": {"id": "c3", "title": "Three", "author": "A", "score": 8, "tag_ids": ["include"],
               "list_ids": ["list"], "current_page": 4},
    }
    service, _, _, _ = make_service(entries, local_items, {})

    result = service.list_bookmark_wall({
        "page": 1, "page_size": 1, "order": "oldest",
        "filters": {"include_tag_ids": ["include"], "exclude_tag_ids": ["exclude"],
                    "authors": ["A"], "list_ids": ["list"], "min_score": 7, "unread_only": True},
    })

    assert result.success
    assert result.data["total"] == 1
    assert result.data["items"][0]["content_id"] == "c1"
    assert result.data["has_more"] is False
    assert result.data["available_authors"] == ["A", "B"]


def test_random_bookmark_wall_order_is_stable_across_pages_and_seeded():
    entries = [bookmark(f"c{i}", updated_at=f"2026-01-{i:02d}") for i in range(1, 8)]
    local_items = {f"c{i}": {"id": f"c{i}", "title": str(i)} for i in range(1, 8)}
    service, _, _, _ = make_service(entries, local_items, {})

    def all_ids(seed):
        first = service.list_bookmark_wall({"page": 1, "page_size": 3, "order": "random", "seed": seed}).data
        second = service.list_bookmark_wall({"page": 2, "page_size": 3, "order": "random", "seed": seed}).data
        third = service.list_bookmark_wall({"page": 3, "page_size": 3, "order": "random", "seed": seed}).data
        assert first["has_more"] and second["has_more"] and not third["has_more"]
        return [item["content_id"] for result in (first, second, third) for item in result["items"]]

    assert all_ids("same-seed") == all_ids("same-seed")
    assert all_ids("same-seed") != all_ids("other-seed")


def test_bookmark_wall_rejects_unknown_order():
    service, _, _, _ = make_service([], {}, {})
    result = service.list_bookmark_wall({"order": "invalid"})
    assert not result.success


def test_bookmark_wall_api_returns_standard_envelope(monkeypatch):
    class FakePositionService:
        def list_bookmark_wall(self, payload):
            assert payload == {"page": 1, "page_size": 24, "order": "latest", "filters": {}}
            return ServiceResult.ok({"items": [], "total": 0, "has_more": False, "available_authors": []})

    monkeypatch.setattr(history_module, "position_service", FakePositionService())
    app = Flask(__name__)
    app.register_blueprint(history_bp, url_prefix="/api/v1/history")

    response = app.test_client().post("/api/v1/history/bookmark-wall", json={
        "page": 1, "page_size": 24, "order": "latest", "filters": {},
    })

    assert response.status_code == 200
    assert response.get_json() == {
        "code": 200, "msg": "成功",
        "data": {"items": [], "total": 0, "has_more": False, "available_authors": []},
    }
