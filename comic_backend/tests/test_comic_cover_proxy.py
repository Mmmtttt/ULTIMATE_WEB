from types import SimpleNamespace
import sys
from pathlib import Path

from flask import Flask
import werkzeug

if not hasattr(werkzeug, "__version__"):
    werkzeug.__version__ = "test"

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from api.v1 import comic


def _build_app():
    app = Flask(__name__)
    app.register_blueprint(comic.comic_bp, url_prefix="/api/v1/comic")
    return app


def _gateway_with_cover_profile():
    manifest = SimpleNamespace(
        resource_policy={
            "assets": {
                "cover": {
                    "request_profiles": [
                        {
                            "match_hosts": ["covers.example"],
                            "path_prefixes": ["/media/albums/"],
                            "referer": "https://source.example/",
                            "frontend_proxy": True,
                        }
                    ]
                }
            }
        }
    )
    return SimpleNamespace(list_manifests=lambda **_kwargs: [manifest])


def test_comic_cover_proxy_forwards_manifest_referer(monkeypatch):
    monkeypatch.setattr(comic, "get_protocol_gateway", _gateway_with_cover_profile)
    captured = {}
    upstream = SimpleNamespace(
        status_code=200,
        headers={"Content-Type": "image/jpeg"},
        iter_content=lambda chunk_size: iter([b"image-bytes"]),
        close=lambda: None,
    )

    def fake_request(method, url, **kwargs):
        captured.update(method=method, url=url, **kwargs)
        return upstream

    monkeypatch.setattr(comic.requests, "request", fake_request)
    response = _build_app().test_client().get(
        "/api/v1/comic/third-party/cover-proxy"
        "?url=https%3A%2F%2Fcovers.example%2Fmedia%2Falbums%2F1416016.jpg"
    )

    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert response.data == b"image-bytes"
    assert captured["headers"]["Referer"] == "https://source.example/"
    assert captured["stream"] is True


def test_comic_cover_proxy_rejects_unlisted_hosts(monkeypatch):
    monkeypatch.setattr(comic, "get_protocol_gateway", _gateway_with_cover_profile)

    response = _build_app().test_client().get(
        "/api/v1/comic/third-party/cover-proxy"
        "?url=https%3A%2F%2Fexample.org%2Fmedia%2Falbums%2F1416016.jpg"
    )

    assert response.status_code == 400
