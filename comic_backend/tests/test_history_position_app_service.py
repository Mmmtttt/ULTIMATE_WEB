from application.history_position_app_service import HistoryPositionAppService
from core import storage_layout
from infrastructure.persistence import json_storage as json_storage_module
from infrastructure.persistence.json_storage import JsonStorage


class FakeStorage:
    def __init__(self):
        self.data = {"items": []}
        self.read_count = 0

    def read(self):
        self.read_count += 1
        return self.data

    def atomic_update(self, update):
        result = update(self.data)
        if result is None:
            return False
        self.data = result
        return True


class FakeContent:
    def __init__(self, title, deleted=False):
        self.title = title
        self.deleted = deleted

    def to_dict(self):
        return {"title": self.title, "cover_path": "/cover.jpg", "is_deleted": self.deleted}


class FakeRepository:
    def __init__(self, items):
        self.items = items

    def get_by_id(self, content_id):
        return self.items.get(content_id)


class CountingRepository(FakeRepository):
    def __init__(self, items):
        super().__init__(items)
        self.read_count = 0

    def get_by_id(self, content_id):
        self.read_count += 1
        return super().get_by_id(content_id)


def build_service(storage=None, local=None, preview=None):
    storage = storage or FakeStorage()
    local = local or {"c1": FakeContent("Local comic")}
    preview = preview or {"c1": FakeContent("Preview comic")}
    service = HistoryPositionAppService(
        storage=storage,
        comic_repository=FakeRepository(local),
        recommendation_repository=FakeRepository(preview),
        video_repository=FakeRepository({"v1": FakeContent("Local video")}),
        video_recommendation_repository=FakeRepository({}),
    )
    return service, storage


def payload(**overrides):
    value = {
        "kind": "resume",
        "content_type": "comic",
        "source": "local",
        "content_id": "c1",
        "position": 4,
        "total": 12,
        "part": 0,
    }
    value.update(overrides)
    return value


def test_resume_saves_overwrite_and_are_separate_by_source():
    service, storage = build_service()
    assert service.save_position(payload()).success
    assert service.save_position(payload(position=8)).success
    assert service.save_position(payload(source="preview")).success

    result = service.list_positions("comic", "resume")
    assert len(result.data["items"]) == 2
    local = service.list_positions("comic", "resume", "local").data["items"]
    assert local[0]["position"] == 8
    assert local[0]["title"] == "Local comic"
    assert len(storage.data["items"]) == 2


def test_bookmarks_are_keyed_by_part_and_position_and_delete_exactly():
    service, storage = build_service()
    first = payload(kind="bookmark", content_type="video", content_id="v1", position=4, part=0)
    second = payload(kind="bookmark", content_type="video", content_id="v1", position=4, part=1)
    assert service.save_position(first).success
    assert service.save_position(second).success
    assert len(storage.data["items"]) == 2

    assert service.remove_position(first).success
    remaining = service.list_positions("video", "bookmark").data["items"]
    assert len(remaining) == 1
    assert remaining[0]["part"] == 1


def test_video_bookmark_at_zero_seconds_can_be_removed():
    service, storage = build_service()
    zero_bookmark = payload(kind="bookmark", content_type="video", content_id="v1", position=0, total=120)
    assert service.save_position(zero_bookmark).success
    assert service.remove_position(zero_bookmark).success
    assert storage.data["items"] == []


def test_saving_duplicate_bookmark_without_note_keeps_existing_note():
    service, storage = build_service()
    bookmark = payload(kind="bookmark", note="keep me")
    assert service.save_position(bookmark).success
    assert service.save_position({key: value for key, value in bookmark.items() if key != "note"}).success
    assert storage.data["items"][0]["note"] == "keep me"


def test_chapter_is_saved_and_returned_without_directory_lookup():
    service, storage = build_service()
    chapter_payload = payload(chapter="第十二章：新篇")

    saved = service.save_position(chapter_payload)
    listed = service.list_positions("comic", "resume").data["items"]

    assert saved.success
    assert saved.data["chapter"] == "第十二章：新篇"
    assert storage.data["items"][0]["chapter"] == "第十二章：新篇"
    assert listed[0]["chapter"] == "第十二章：新篇"


def test_note_is_limited_to_500_characters():
    service, _ = build_service()

    assert service.save_position(payload(note="x" * 500)).success
    assert not service.save_position(payload(content_id="c1", note="x" * 501)).success


def test_rejects_missing_or_deleted_content_and_filters_stale_items():
    service, storage = build_service(local={"gone": FakeContent("Gone", deleted=True)})
    assert not service.save_position(payload(content_id="missing")).success
    assert not service.save_position(payload(content_id="gone")).success
    storage.data["items"].append({**payload(content_id="missing"), "updated_at": "2026-01-01"})
    assert service.list_positions("comic", "resume").data["items"] == []


def test_validates_comic_page_ranges_and_video_position_values():
    service, _ = build_service()
    assert not service.save_position(payload(position=0)).success
    assert not service.save_position(payload(position=13)).success
    assert not service.save_position(payload(kind="bookmark", position=2.5)).success


def test_list_without_source_or_content_id_returns_all_and_reads_each_content_once():
    storage = FakeStorage()
    storage.data["items"] = [
        {**payload(kind="bookmark", position=2), "updated_at": "2026-01-02"},
        {**payload(kind="bookmark", position=3), "updated_at": "2026-01-01"},
    ]
    repository = CountingRepository({"c1": FakeContent("Comic")})
    service = HistoryPositionAppService(
        storage=storage,
        comic_repository=repository,
        recommendation_repository=FakeRepository({}),
        video_repository=FakeRepository({}),
        video_recommendation_repository=FakeRepository({}),
    )

    result = service.list_positions("comic", "bookmark")

    assert result.success
    assert len(result.data["items"]) == 2
    assert repository.read_count == 1


def test_json_storage_uses_separate_paths_and_locks_per_space(monkeypatch):
    current_space = [storage_layout.SPACE_MODE_NORMAL]
    directories = {
        storage_layout.SPACE_MODE_NORMAL: "D:/normal/meta_data",
        storage_layout.SPACE_MODE_PRIVATE: "D:/private/meta_data",
    }
    monkeypatch.setattr(storage_layout, "get_current_space_mode", lambda: current_space[0])
    monkeypatch.setattr(json_storage_module, "get_meta_dir", lambda: directories[current_space[0]])
    storage = JsonStorage("history_positions_database.json")

    normal_path = storage.json_file
    normal_lock = storage._get_lock()
    current_space[0] = storage_layout.SPACE_MODE_PRIVATE
    private_path = storage.json_file
    private_lock = storage._get_lock()

    assert normal_path != private_path
    assert normal_lock is not private_lock


def test_finished_video_leaves_resume_but_not_unwatched_filter():
    service, storage = build_service()
    video = payload(content_type="video", content_id="v1")
    assert service.save_position(video).success
    assert service.remove_position({**video, "completed": True}).success
    assert service.list_positions("video", "resume").data["items"] == []
    assert service.watched_video_keys() == {("local", "v1")}
    assert service.save_position(video).success
    assert len(storage.data["items"]) == 1
    assert service.remove_position(video).success
    assert service.watched_video_keys() == set()


def test_video_resume_keys_read_storage_once_without_content_lookups():
    storage = FakeStorage()
    storage.data["items"] = [
        {**payload(kind="resume", content_type="video", content_id="v1"), "source": "local"},
        {**payload(kind="resume", content_type="video", content_id="v2"), "source": "preview"},
        {**payload(kind="bookmark", content_type="video", content_id="v3"), "source": "local"},
        {**payload(kind="resume", content_type="comic", content_id="c1"), "source": "local"},
    ]
    local_video_repo = CountingRepository({})
    preview_video_repo = CountingRepository({})
    service = HistoryPositionAppService(
        storage=storage,
        comic_repository=FakeRepository({}),
        recommendation_repository=FakeRepository({}),
        video_repository=local_video_repo,
        video_recommendation_repository=preview_video_repo,
    )

    keys = service.watched_video_keys()

    assert keys == {("local", "v1"), ("preview", "v2")}
    assert storage.read_count == 1
    assert local_video_repo.read_count == 0
    assert preview_video_repo.read_count == 0
