from __future__ import annotations

import random
import sys
import time
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[4] / "comic_backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def test_random_feed_service_does_not_build_candidates_on_startup(monkeypatch):
    from application.random_feed_service import RandomFeedService

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("random feed candidates should be built lazily")

    monkeypatch.setattr(RandomFeedService, "_build_candidates", fail_if_called)

    service = RandomFeedService()

    assert service.list_strategies()
    assert service.get_startup_session_id("comic") is None
    assert service.get_startup_session_id("video") is None


def test_local_comic_random_feed_samples_page_without_prebuilt_page_list():
    from application.random_feed_service import FeedWorkCandidate, RandomFeedService

    service = RandomFeedService()
    candidate = FeedWorkCandidate(
        mode="comic",
        source="local",
        content_id="COMIC_LAZY_PAGE",
        title="Lazy Page Comic",
        author="Tester",
        score=8.0,
        total_units=12,
        current_unit=1,
        page_numbers=[],
    )

    pages = {
        service._materialize_item(candidate, random.Random(seed))["page_num"]
        for seed in range(30)
    }

    assert pages
    assert all(1 <= page <= 12 for page in pages)


def test_random_feed_local_comics_prefer_catalog_index(monkeypatch):
    from application.random_feed_service import RandomFeedService
    from infrastructure.persistence.catalog_index import CatalogIndex

    monkeypatch.setattr(
        CatalogIndex,
        "load_feed_candidates",
        lambda _self, *, media_type, source="local": [
            {
                "id": "COMIC_FROM_INDEX",
                "title": "Indexed Comic",
                "creator": "Index Author",
                "score": 9.5,
                "tag_ids": ["tag_index"],
                "total_units": 20,
                "current_unit": 3,
            }
        ],
    )

    service = RandomFeedService()
    service._comic_repo.get_all = lambda: (_ for _ in ()).throw(AssertionError("JSON fallback should not run"))
    service._recommendation_repo.get_all = lambda: []

    candidates = service._build_comic_candidates()

    assert len(candidates) == 1
    assert candidates[0].content_id == "COMIC_FROM_INDEX"
    assert candidates[0].author == "Index Author"
    assert candidates[0].tag_ids == ["tag_index"]


def test_random_feed_filters_tags_lists_unread_and_hidden_ids(monkeypatch):
    from application.random_feed_service import FeedWorkCandidate, RandomFeedService

    service = RandomFeedService()
    candidates = [
        FeedWorkCandidate("comic", "local", "one", "One", "", 8, ["action", "drama"], 20, 1),
        FeedWorkCandidate("comic", "local", "two", "Two", "", 9, ["action"], 20, 2),
        FeedWorkCandidate("comic", "preview", "three", "Three", "", 7, ["action", "drama"], 20, 1),
    ]
    monkeypatch.setattr(
        service,
        "_load_list_membership",
        lambda _mode, _ids: {("local", "one"): {"reading"}, ("preview", "three"): {"reading"}},
    )

    result = service._filter_candidates(
        candidates,
        "comic",
        {
            "list_id": "reading",
            "include_tags": ["action", "drama"],
            "exclude_tags": ["blocked"],
            "unread_only": True,
            "hidden_ids": ["three"],
        },
    )

    assert [candidate.content_id for candidate in result] == ["one"]


def test_random_feed_recent_dedup_rotates_and_never_empties_small_pool():
    from application.random_feed_service import FeedSession, FeedWorkCandidate, PureRandomWeightStrategy, RandomFeedService

    service = RandomFeedService()
    candidates = [
        FeedWorkCandidate("comic", "local", "one", "One", "", 8, total_units=12),
        FeedWorkCandidate("comic", "local", "two", "Two", "", 8, total_units=12),
    ]
    session = FeedSession("s", "comic", "pure_random_v1", 3, time.time(), 0, candidates, random.Random(3))
    service._sessions["s"] = session
    service.register_strategy("pure_random_v1", PureRandomWeightStrategy)

    first_batch = service.next_items("s", 2)["items"]
    second_batch = service.next_items("s", 2)["items"]

    assert len(first_batch) == len(second_batch) == 2
    assert len({item["content_id"] for item in first_batch}) == 2
    assert len({item["content_id"] for item in second_batch}) == 2
    assert first_batch[-1]["content_id"] != second_batch[0]["content_id"]
    assert isinstance(session.recent_keys, set)


def test_video_unread_filter_uses_resume_and_legacy_progress(monkeypatch):
    from application.random_feed_service import FeedWorkCandidate, RandomFeedService

    service = RandomFeedService()
    candidates = [
        FeedWorkCandidate("video", "local", "resumed", "Resumed", "", 5, current_unit=1),
        FeedWorkCandidate("video", "local", "untracked", "Untracked", "", 5, current_unit=99),
        FeedWorkCandidate("video", "preview", "resumed", "Preview copy", "", 5, current_unit=1),
        FeedWorkCandidate("video", "local", "flagged", "Flagged read", "", 5, current_unit=1, already_read=True),
    ]
    monkeypatch.setattr(service, "_load_list_membership", lambda _mode, _ids: {})
    monkeypatch.setattr(service, "_load_video_resume_keys", lambda: {("local", "resumed")})

    result = service._filter_candidates(
        candidates,
        "video",
        {"unread_only": True},
    )

    assert [(candidate.source, candidate.content_id) for candidate in result] == [
        ("preview", "resumed"),
    ]


def test_video_resume_lookup_queries_both_sources(monkeypatch):
    from application import history_position_app_service
    from application.random_feed_service import RandomFeedService

    calls = []

    class FakeHistoryService:
        def watched_video_keys(self):
            calls.append("watched_video_keys")
            return {("local", "local-id"), ("preview", "preview-id")}

        def list_positions(self, *_args, **_kwargs):
            raise AssertionError("random feed should use the batch resume-key lookup")

    monkeypatch.setattr(history_position_app_service, "HistoryPositionAppService", FakeHistoryService)

    keys = RandomFeedService()._load_video_resume_keys()

    assert calls == ["watched_video_keys"]
    assert keys == {("local", "local-id"), ("preview", "preview-id")}


def test_preview_comic_total_pages_covers_highest_cached_page(monkeypatch):
    from types import SimpleNamespace

    from application.random_feed_service import RandomFeedService
    from infrastructure.persistence.catalog_index import CatalogIndex
    from infrastructure.recommendation_cache_manager import recommendation_cache_manager

    monkeypatch.setattr(CatalogIndex, "load_feed_candidates", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(recommendation_cache_manager, "is_cached", lambda _recommendation_id: True)
    monkeypatch.setattr(
        recommendation_cache_manager,
        "get_cached_pages",
        lambda _recommendation_id: [2, 8],
    )
    service = RandomFeedService()
    service._recommendation_repo.get_all = lambda: [SimpleNamespace(
        is_deleted=False,
        id="CA_GAPPED",
        title="Gapped cache",
        author="",
        score=8,
        tag_ids=[],
        total_page=0,
        current_page=1,
    )]

    candidates = service._build_comic_candidates()

    assert len(candidates) == 1
    assert candidates[0].page_numbers == [2, 8]
    assert candidates[0].total_units == 8


def test_favorite_membership_uses_index_media_type_source_and_payload_id(monkeypatch):
    from application.random_feed_service import RandomFeedService
    from infrastructure.persistence.catalog_index import CatalogIndex

    monkeypatch.setattr(
        CatalogIndex,
        "load_list_members",
        lambda _self, _list_id: [
            {"media_type": "video", "source": "local", "payload": {"id": "same"}},
            {"media_type": "comic", "source": "local", "payload": {"id": "same"}},
            {"media_type": "comic", "source": "preview", "payload": {"id": "preview-id"}},
            {"media_type": "comic", "source": "preview", "payload": {"content_id": "wrong-key"}},
        ],
    )
    service = RandomFeedService()

    membership = service._load_list_membership("comic", {"list_favorites_comic"})

    assert membership == {
        ("local", "same"): {"list_favorites_comic"},
        ("preview", "preview-id"): {"list_favorites_comic"},
    }


def test_random_feed_item_metadata_and_preview_adjacent_pages():
    from application.random_feed_service import FeedWorkCandidate, RandomFeedService

    service = RandomFeedService()
    candidate = FeedWorkCandidate(
        mode="comic",
        source="preview",
        content_id="CA_META",
        title="Preview",
        author="",
        score=8,
        total_units=50,
        page_numbers=list(range(1, 51, 2)),
        list_ids=["list_favorites_comic"],
    )

    item = service._materialize_item(candidate, random.Random(2))

    assert item["is_favorite"] is True
    assert item["total_pages"] == 50
    assert item["page_num"] not in item["adjacent_pages"]
    assert len(item["adjacent_pages"]) <= 20


def test_clips_mode_allows_local_video_without_images(monkeypatch, tmp_path):
    from application.random_feed_service import RandomFeedService
    from domain.video import Video

    service = RandomFeedService()
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(b"local media")
    local = Video(id="VIDEO_NO_COVER", display={"local_episodes": [
        {"source_path": str(tmp_path / "missing.mp4")}, {"source_path": str(movie)}
    ]})
    remote = Video(id="REMOTE", local_video_path="https://example.invalid/movie.mp4")
    monkeypatch.setattr(service._video_repo, "get_all", lambda: [local, remote])
    monkeypatch.setattr(service._video_recommendation_repo, "get_all", lambda: [])

    assert service._build_video_candidates() == []
    def fail_preview():
        raise AssertionError("clips must not scan preview records")

    monkeypatch.setattr(service._video_recommendation_repo, "get_all", fail_preview)
    monkeypatch.setattr(service, "_extract_video_local_images", lambda video: ["poster"] if video is remote else [])
    candidates = service._build_video_candidates(allow_clips=True)
    assert len(candidates) == 1
    item = service._materialize_item(candidates[0], random.Random(1))
    assert item["content_id"] == "VIDEO_NO_COVER" and item["image_url"] == ""
    assert item["clip_episode"] == 2


def test_shared_filter_matches_actors_score_and_any_selected_list(monkeypatch):
    from application.random_feed_service import RandomFeedService, FeedWorkCandidate

    service = RandomFeedService()
    candidates = [
        FeedWorkCandidate("video", "local", "v1", "One", "A", 9, ["a", "b"], actors=["Actor"]),
        FeedWorkCandidate("video", "local", "v2", "Two", "B", 6, ["a", "b"]),
        FeedWorkCandidate("video", "preview", "v3", "Three", "B", 8, ["a", "b"]),
    ]
    monkeypatch.setattr(service, "_build_candidates", lambda *_: candidates)
    monkeypatch.setattr(service, "_load_list_membership", lambda *_: {
        ("local", "v1"): {"x"}, ("local", "v2"): {"y"}, ("preview", "v3"): {"y"}
    })
    session = service.create_session("video", filters={
        "authors": ["Actor", "B"], "min_score": 8, "include_tag_ids": ["a", "b"], "list_ids": ["x", "y"]
    })
    assert session["available_authors"] == ["A", "Actor", "B"]
    items = service.next_items(session["session_id"], 2)["items"]
    assert {item["content_id"] for item in items} == {"v1", "v3"}
