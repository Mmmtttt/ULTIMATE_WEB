"""Check only local full-video sources; never fall back to a remote provider."""

from __future__ import annotations

import os

from application.video_app_service import VideoAppService
from domain.video import Video


def local_clip_episodes(video: Video, service: VideoAppService | None = None) -> list[int]:
    """Keep original episode numbers, even when files in the middle have disappeared."""
    service = service or VideoAppService()
    display = video.display if isinstance(video.display, dict) else {}
    episodes = display.get("local_episodes")
    paths = (
        (service._extract_local_episode_path(video, episode) for episode in episodes)
        if isinstance(episodes, list) and episodes
        else [service.resolve_local_file_for_video(video)]
    )
    result = []
    for index, path in enumerate(paths, 1):
        if not path or not service._is_video_file_path(path):
            continue
        try:
            with open(path, "rb") as file:
                if os.fstat(file.fileno()).st_size > 0:
                    result.append(index)
        except OSError:
            continue
    return result
