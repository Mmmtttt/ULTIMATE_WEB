import struct

from flask import Flask
from werkzeug.test import Client

from api.v1 import video
from application.mp4_compat import ipad_mp4_changes


def box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def movie(tag=b"hev1", types=(32, 33, 34), complete=False):
    arrays = b"".join(struct.pack(">BHHBB", kind | (128 if complete else 0),
                                  1, 2, kind << 1, 1) for kind in types)
    config = bytes([1]) + bytes(21) + bytes([len(types)]) + arrays
    entry = box(tag, bytes(78) + box(b"hvcC", config))
    data = box(b"stsd", struct.pack(">II", 0, 1) + entry)
    for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        data = box(kind, data)
    return struct.pack(">I4sQ", 1, b"mdat", 20) + b"hev1" + data


def test_ipad_stream_overlay_preserves_size_ranges_and_original(tmp_path, monkeypatch):
    path = tmp_path / "video.mp4"
    raw = movie()
    path.write_bytes(raw)
    expected = movie(b"hvc1", complete=True)
    monkeypatch.setattr(video.video_service, "resolve_local_video_file_path", lambda *a, **kw: str(path))
    monkeypatch.setattr(video, "LOCAL_VIDEO_STREAM_CHUNK_SIZE", 3)
    app = Flask(__name__)
    app.register_blueprint(video.video_bp)
    client = Client(app)
    url = "/local-stream/abc?episode=1"
    assert client.get(url).data == raw
    url += "&compat=hvc1"
    assert client.get(url).data == expected
    assert client.head(url).content_length == len(raw)
    for pos in [0, 16, raw.rindex(b"hev1") + 1, len(raw) - 2]:
        response = client.get(url, headers={"Range": f"bytes={pos}-{pos+1}"})
        assert response.status_code == 206
        assert response.headers["Content-Range"] == f"bytes {pos}-{pos+1}/{len(raw)}"
        assert response.data == expected[pos:pos+2]
    assert path.read_bytes() == raw


def test_skip_other_codecs_missing_parameters_and_invalid_boxes(tmp_path):
    for index, raw in enumerate([movie(b"avc1"), movie(b"hvc1"), movie(types=(32, 33)),
                                 movie()[:-1], b"invalid hev1"]):
        path = tmp_path / f"{index}.mp4"
        path.write_bytes(raw)
        assert not ipad_mp4_changes(path)
