from __future__ import annotations

import io
import os

import pytest
from flask import Flask
from PIL import Image
import werkzeug

from application import bookmark_thumbnail as service
from api.v1 import performance


def _make_page(path, size=(1000, 1600), color="red"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return str(path)


def test_builds_and_reuses_aspect_preserving_thumbnail(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    cache_root = data_root / "cache"
    page = _make_page(str(data_root / "comic" / "p1.jpg"))
    monkeypatch.setattr(service, "get_data_dir", lambda: str(data_root))
    monkeypatch.setattr(service, "get_cache_root_dir", lambda: str(cache_root))
    monkeypatch.setattr(service, "_resolve_page_path", lambda *_args: page)

    path, generated = service.build_bookmark_thumbnail(
        source="local", content_id="comic-1", position=1, width=240
    )
    assert generated is True
    with Image.open(path) as image:
        assert image.size == (240, 384)

    second_path, generated = service.build_bookmark_thumbnail(
        source="local", content_id="comic-1", position=1, width=240
    )
    assert second_path == path
    assert generated is False


def test_source_file_change_invalidates_cached_thumbnail(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    page = _make_page(str(data_root / "comic" / "p1.jpg"))
    monkeypatch.setattr(service, "get_data_dir", lambda: str(data_root))
    monkeypatch.setattr(service, "get_cache_root_dir", lambda: str(data_root / "cache"))
    monkeypatch.setattr(service, "_resolve_page_path", lambda *_args: page)
    first, _ = service.build_bookmark_thumbnail(source="preview", content_id="c", position=1)

    Image.new("RGB", (1000, 1600), "blue").save(page)
    os.utime(page, ns=(os.stat(page).st_atime_ns, os.stat(page).st_mtime_ns + 2_000_000_000))
    second, generated = service.build_bookmark_thumbnail(
        source="preview", content_id="c", position=1
    )
    assert generated is True
    assert first != second


def test_rejects_path_outside_active_data_space(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    outside = _make_page(str(tmp_path / "outside.jpg"))
    monkeypatch.setattr(service, "get_data_dir", lambda: str(data_root))
    monkeypatch.setattr(service, "get_cache_root_dir", lambda: str(data_root / "cache"))
    monkeypatch.setattr(service, "_resolve_page_path", lambda *_args: outside)

    with pytest.raises(service.BookmarkThumbnailError) as error:
        service.build_bookmark_thumbnail(source="local", content_id="c", position=1)
    assert error.value.status_code == 404


def test_softref_thumbnail_uses_authorized_reader_and_caches_only_thumbnail(tmp_path, monkeypatch):
    from application import softref_reader_protocol

    source = io.BytesIO()
    Image.new("RGB", (500, 800), "blue").save(source, "PNG")

    class Reader:
        def is_soft_ref_content(self, content_id):
            return content_id == "linked"

        def get_image_stream(self, content_id, position):
            assert (content_id, position) == ("linked", 3)
            return io.BytesIO(source.getvalue()), "image/png"

    monkeypatch.setattr(softref_reader_protocol, "get_softref_reader", lambda _: Reader())
    monkeypatch.setattr(service, "_resolve_page_path", lambda *_: "")
    monkeypatch.setattr(service, "get_cache_root_dir", lambda: str(tmp_path))
    path, created = service.build_bookmark_thumbnail(source="local", content_id="linked", position=3)
    assert created
    with Image.open(path) as image:
        assert image.size == (240, 384)
    assert service.build_bookmark_thumbnail(source="local", content_id="linked", position=3) == (path, False)


def test_missing_page_returns_not_found(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    monkeypatch.setattr(service, "get_data_dir", lambda: str(data_root))
    monkeypatch.setattr(service, "get_cache_root_dir", lambda: str(data_root / "cache"))
    monkeypatch.setattr(service, "_resolve_page_path", lambda *_args: "")

    with pytest.raises(service.BookmarkThumbnailError) as error:
        service.build_bookmark_thumbnail(source="preview", content_id="c", position=2)
    assert error.value.status_code == 404


def test_invalid_source_or_position_is_rejected():
    with pytest.raises(service.BookmarkThumbnailError) as error:
        service.build_bookmark_thumbnail(source="remote", content_id="c", position=1)
    assert error.value.status_code == 400


def test_performance_route_serves_thumbnail_and_maps_not_found(tmp_path, monkeypatch):
    monkeypatch.setattr(werkzeug, "__version__", "test", raising=False)
    app = Flask(__name__)
    app.register_blueprint(performance.performance_bp, url_prefix="/api/v1/performance")
    thumbnail = _make_page(str(tmp_path / "thumbnail.jpg"), size=(24, 32))
    monkeypatch.setattr(
        performance,
        "build_bookmark_thumbnail",
        lambda **_kwargs: (thumbnail, True),
    )

    response = app.test_client().get(
        "/api/v1/performance/bookmark-thumbnail?source=local&content_id=book-1&position=3&w=160"
    )
    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert response.headers["X-Bookmark-Thumbnail-Cache"] == "miss"

    def missing_page(**_kwargs):
        raise service.BookmarkThumbnailError(404, "bookmark page not found")

    monkeypatch.setattr(performance, "build_bookmark_thumbnail", missing_page)
    missing = app.test_client().get(
        "/api/v1/performance/bookmark-thumbnail?source=preview&content_id=book-1&position=999"
    )
    assert missing.status_code == 404
