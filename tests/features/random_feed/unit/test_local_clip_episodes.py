from __future__ import annotations

import os
import sys
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[4] / "comic_backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _video(video_id: str, **fields):
    from domain.video import Video

    return Video(id=video_id, **fields)


def test_returns_readable_episode_indices_for_multiple_local_episodes(tmp_path):
    from application.feed_local_video import local_clip_episodes

    first = tmp_path / "episode-1.mkv"
    missing = tmp_path / "episode-2.mp4"
    third = tmp_path / "episode-3.mp4"
    first.write_bytes(b"first")
    third.write_bytes(b"third")
    video = _video(
        "multi",
        display={
            "local_episodes": [
                {"source_path": str(first)},
                {"source_path": str(missing)},
                {"source_path": str(third)},
            ]
        },
    )

    assert local_clip_episodes(video) == [1, 3]


def test_resolves_soft_reference_episode(tmp_path):
    from application.feed_local_video import local_clip_episodes

    original = tmp_path / "outside" / "movie.mp4"
    original.parent.mkdir()
    original.write_bytes(b"movie")
    link = tmp_path / "library" / "movie.mp4"
    link.parent.mkdir()
    try:
        os.symlink(original, link)
    except (OSError, NotImplementedError) as exc:
        import pytest

        pytest.skip(f"symlink is not available: {exc}")

    video = _video(
        "soft-link",
        display={"local_episodes": [{"source_path": str(link)}]},
    )

    assert local_clip_episodes(video) == [1]


def test_discovers_migrated_video_from_stored_relative_path(tmp_path, monkeypatch):
    from application import feed_local_video

    source = tmp_path / "migrated" / "source.mkv"
    source.parent.mkdir()
    source.write_bytes(b"migrated")
    monkeypatch.setattr(
        "application.video_app_service.resolve_data_relative_path",
        lambda relative: str(source) if relative == "migrated/source.mkv" else "",
    )
    video = _video(
        "migrated",
        storage_path_relative="migrated/source.mkv",
        storage_path_kind="local_file",
    )

    assert feed_local_video.local_clip_episodes(video) == [1]


def test_rejects_non_video_and_unreadable_episode_entries(tmp_path, monkeypatch):
    from application import feed_local_video

    image = tmp_path / "cover.jpg"
    image.write_bytes(b"not a video")
    video_file = tmp_path / "episode.mp4"
    video_file.write_bytes(b"video")
    video = _video(
        "invalid",
        display={
            "local_episodes": [
                {"source_path": str(image)},
                {"source_path": str(video_file)},
            ]
        },
    )
    original_open = open

    def guarded_open(path, *args, **kwargs):
        if os.fspath(path) == str(video_file):
            raise PermissionError("unreadable")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded_open)

    assert feed_local_video.local_clip_episodes(video) == []


def test_does_not_load_video_library_for_candidate_lookup(tmp_path, monkeypatch):
    from application.feed_local_video import local_clip_episodes

    episode = tmp_path / "episode.mp4"
    episode.write_bytes(b"video")
    video = _video(
        "one-candidate",
        display={"local_episodes": [{"source_path": str(episode)}]},
    )

    def fail_get_all(*_args, **_kwargs):
        raise AssertionError("candidate resolution must not read the full library")

    from infrastructure.persistence.repositories.video_repository_impl import VideoJsonRepository

    monkeypatch.setattr(VideoJsonRepository, "get_all", fail_get_all)

    assert local_clip_episodes(video) == [1]
