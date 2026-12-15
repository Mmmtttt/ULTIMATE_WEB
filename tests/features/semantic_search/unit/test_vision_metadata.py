from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


BACKEND_ROOT = Path(__file__).resolve().parents[4] / "comic_backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def test_sample_page_indexes_keeps_gap_under_limit():
    from application.vision_metadata_service import sample_page_indexes

    assert sample_page_indexes(0) == []
    # 页数少 → 间隔小
    assert sample_page_indexes(20) == [0, 2, 4, 6, 8, 10, 12, 14, 16, 18]
    # 页数多 → 间隔涨到上限 8，但不会超过
    pages = sample_page_indexes(100)
    assert pages[1] - pages[0] == 8
    big = sample_page_indexes(371)
    assert big[1] - big[0] <= 8
    assert len(big) <= 48


def test_sample_page_indexes_respects_lower_gap_setting():
    from application.vision_metadata_service import sample_page_indexes

    pages = sample_page_indexes(120, max_gap=4)
    assert pages[1] - pages[0] <= 4


def test_parse_draft_text_tolerates_code_fence_and_chatter():
    from application.vision_metadata_service import parse_draft_text

    raw = "好的，结果如下：\n```json\n" + json.dumps(
        {
            "title": "某本书",
            "vibe": "气质梗概",
            "catalog": "篇名速览",
            "tags": [{"name": "女仆", "kind": "人物"}, {"name": "女仆", "kind": "人物"}, "双胞胎"],
        },
        ensure_ascii=False,
    ) + "\n```\n以上。"
    parsed = parse_draft_text(raw)
    assert parsed["title"] == "某本书"
    assert parsed["vibe"] == "气质梗概"
    assert [tag["name"] for tag in parsed["tags"]] == ["女仆", "双胞胎"]
    assert parsed["tags"][1]["kind"] == "题材"


def test_parse_draft_text_rejects_non_json():
    from application.vision_metadata_service import VisionDraftParseError, parse_draft_text

    with pytest.raises(VisionDraftParseError) as exc_info:
        parse_draft_text("我无法识别这些图片")
    assert exc_info.value.error_type == "no_json"
    assert exc_info.value.raw_output == "我无法识别这些图片"


def test_parse_draft_text_keeps_raw_output_for_invalid_json():
    from application.vision_metadata_service import VisionDraftParseError, parse_draft_text

    raw = '模型返回：{"vibe": "半截", "catalog": "没写完",}'
    with pytest.raises(VisionDraftParseError) as exc_info:
        parse_draft_text(raw)
    assert exc_info.value.error_type == "invalid_json"
    assert exc_info.value.raw_output == raw
    assert "第 1 行" in str(exc_info.value)


class _FakeConfigRepo:
    def __init__(self, vision_config=None):
        from domain.config.entity import UserConfig, VisionConfig

        self._config = UserConfig()
        self._config.vision_config = vision_config or VisionConfig()

    def get(self):
        return self._config

    def save(self, config):
        self._config = config
        return True


class _FakeComicRepo:
    def __init__(self, comic):
        self.comic = comic
        self.saved = None

    def get_by_id(self, comic_id):
        return self.comic if str(comic_id) == str(self.comic.id) else None

    def save(self, comic):
        self.comic = comic
        self.saved = comic
        return True


class _FakeTagRepo:
    def __init__(self):
        self.tags = {}

    def get_all(self, content_type=None):
        return list(self.tags.values())

    def create(self, name, content_type=None):
        from domain.tag.entity import Tag

        tag = Tag(id=f"t{len(self.tags) + 1}", name=name)
        self.tags[tag.id] = tag
        return tag

    def save(self, tag):
        self.tags[tag.id] = tag
        return True


@pytest.fixture()
def draft_service(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    comic = Comic(id="c1", title="原始书名", vibe="", catalog="")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_FakeComicRepo(comic),
        tag_repo=_FakeTagRepo(),
    )
    return service


def test_apply_draft_writes_vibe_catalog_and_tags(draft_service):
    service = draft_service
    service._write_drafts({
        "c1": {
            "comic_id": "c1",
            "title": "模型给的书名",
            "status": "ready",
            "draft": {
                "vibe": "双胞胎女仆的甜腻日常",
                "catalog": "楓與鈴2；女仆的一天",
                "tags": [{"name": "女仆", "kind": "人物"}, {"name": "双胞胎", "kind": "人物"}],
            },
        }
    })

    result = service.apply_draft("c1", {})
    assert result["vibe"] == "双胞胎女仆的甜腻日常"
    assert result["applied_tags"] == 2

    comic = service._comic_repo.comic
    assert comic.vibe == "双胞胎女仆的甜腻日常"
    assert comic.catalog == "楓與鈴2；女仆的一天"
    assert set(comic.tag_ids) == {"t1", "t2"}
    assert service.get_draft("c1") is None
    assert {tag.kind for tag in service._tag_repo.get_all()} == {"人物"}


def test_apply_draft_can_skip_fields(draft_service):
    service = draft_service
    service._write_drafts({
        "c1": {
            "comic_id": "c1",
            "status": "ready",
            "draft": {"vibe": "v", "catalog": "c", "tags": []},
        }
    })
    service.apply_draft("c1", {"vibe": False, "catalog": True})
    comic = service._comic_repo.comic
    assert comic.vibe == ""
    assert comic.catalog == "c"


def test_list_drafts_includes_current_comic_tags_for_review(draft_service):
    service = draft_service
    comic = service._comic_repo.comic
    existing = service._tag_repo.create("女仆")
    existing.kind = "人物"
    service._tag_repo.save(existing)
    comic.tag_ids = [existing.id]
    comic.cover_path = "/static/cover/c1.jpg"
    service._write_drafts({
        "c1": {
            "comic_id": "c1",
            "status": "ready",
            "draft": {
                "vibe": "v",
                "catalog": "c",
                "tags": [{"name": "女仆", "kind": "人物"}, {"name": "新标签", "kind": "场景"}],
            },
        }
    })

    item = service.list_drafts(enrich=True)[0]
    assert item["existing_tags"] == [{"id": existing.id, "name": "女仆", "kind": "人物"}]
    assert item["comic_exists"] is True
    assert item["current_title"] == "原始书名"
    assert item["cover_path"] == "/static/cover/c1.jpg"
    assert len(item["draft"]["tags"]) == 2


def test_apply_draft_replaces_tags_with_selected_existing_and_ai_tags(draft_service):
    service = draft_service
    comic = service._comic_repo.comic
    old_one = service._tag_repo.create("旧标签一")
    old_two = service._tag_repo.create("旧标签二")
    comic.tag_ids = [old_one.id, old_two.id]
    service._write_drafts({
        "c1": {
            "comic_id": "c1",
            "status": "ready",
            "draft": {
                "vibe": "ai vibe",
                "catalog": "ai catalog",
                "tags": [{"name": "新标签", "kind": "场景"}, {"name": "未选标签", "kind": "题材"}],
            },
        }
    })

    result = service.apply_draft(
        "c1",
        {
            "vibe_text": "",
            "catalog_text": "人工编辑的速览",
            "tags": [{"id": old_one.id}, {"name": "新标签", "kind": "场景"}],
            "replace_tags": True,
        },
    )
    assert result["vibe"] == ""
    assert result["catalog"] == "人工编辑的速览"
    assert result["applied_tags"] == 2
    assert comic.vibe == ""
    assert comic.catalog == "人工编辑的速览"
    names = {tag.name for tag in service._tag_repo.get_all() if tag.id in comic.tag_ids}
    assert names == {"旧标签一", "新标签"}
    assert old_two.id not in comic.tag_ids
    assert service.get_draft("c1") is None


def test_apply_draft_without_replace_keeps_existing_tags(draft_service):
    service = draft_service
    comic = service._comic_repo.comic
    existing = service._tag_repo.create("旧标签")
    comic.tag_ids = [existing.id]
    service._write_drafts({
        "c1": {
            "comic_id": "c1",
            "status": "ready",
            "draft": {"vibe": "v", "catalog": "c", "tags": [{"name": "新标签"}]},
        }
    })

    service.apply_draft("c1", {})
    names = {tag.name for tag in service._tag_repo.get_all() if tag.id in comic.tag_ids}
    assert names == {"旧标签", "新标签"}


def test_apply_drafts_batch_and_delete_drafts(draft_service):
    service = draft_service
    service._write_drafts({
        "c1": {"comic_id": "c1", "status": "ready", "draft": {"vibe": "v", "catalog": "c", "tags": []}},
        "c2": {"comic_id": "c2", "status": "ready", "draft": {"vibe": "v2", "catalog": "c2", "tags": []}},
    })

    result = service.apply_drafts([
        {"comic_id": "c1", "accept": {"vibe_text": "manual", "catalog_text": "catalog", "tags": [], "replace_tags": True}},
        {"comic_id": "missing", "accept": {}},
    ])
    assert result["applied"] == 1
    assert result["failed"] == 1
    assert result["applied_ids"] == ["c1"]
    assert service.get_draft("c1") is None
    assert service.get_draft("c2") is not None

    cleared = service.delete_drafts(["c2", "not-found"])
    assert cleared["removed"] == 1
    assert cleared["removed_ids"] == ["c2"]
    assert cleared["missing_ids"] == ["not-found"]
    assert service.get_draft("c2") is None


def test_vision_result_storage_keeps_large_sets_without_truncation(draft_service):
    service = draft_service
    service._write_drafts({
        f"c{i}": {
            "comic_id": f"c{i}",
            "status": "ready",
            "draft": {"vibe": f"v{i}", "catalog": f"cat{i}", "tags": []},
        }
        for i in range(150)
    })
    assert len(service.list_drafts()) == 150

    service._write_failures({
        f"f{i}": {
            "comic_id": f"f{i}",
            "title": f"失败 {i}",
            "error": "模型返回里没有 JSON 对象",
            "at": f"2026-01-01T00:{i % 60:02d}:00",
        }
        for i in range(150)
    })
    assert len(service.list_failures()) == 150


def test_delete_failures_batch_removes_only_selected(draft_service):
    service = draft_service
    service._write_failures({
        "f1": {"comic_id": "f1", "title": "失败一", "error": "错误一", "at": "2026-01-01T00:00:01"},
        "f2": {"comic_id": "f2", "title": "失败二", "error": "错误二", "at": "2026-01-01T00:00:02"},
    })

    cleared = service.delete_failures(["f1", "not-found"])
    assert cleared["removed"] == 1
    assert cleared["removed_ids"] == ["f1"]
    assert cleared["missing_ids"] == ["not-found"]
    remaining = {item["comic_id"] for item in service.list_failures()}
    assert remaining == {"f2"}


def test_vision_batch_routes_forward_selected_items_and_ids(monkeypatch):
    from flask import Flask

    import api.v1.semantic_search as semantic_api_module

    captured = {}

    class _FakeVisionService:
        def apply_drafts(self, items):
            captured["items"] = items
            return {"applied": 1, "failed": 0, "applied_ids": ["c1"], "results": []}

        def delete_drafts(self, comic_ids):
            captured["comic_ids"] = comic_ids
            return {"removed": 1, "removed_ids": ["c1"], "missing_ids": []}

        def delete_failures(self, comic_ids):
            captured["failure_comic_ids"] = comic_ids
            return {"removed": 1, "removed_ids": ["f1"], "missing_ids": []}

        def save_vision_profile(self, payload):
            captured["profile_payload"] = payload
            return {
                "profiles": [{"id": "p1", "name": payload.get("name", ""), "config": {}}],
                "active_profile_id": "p1",
                "vision_config": {},
            }

        def activate_vision_profile(self, profile_id):
            captured["activate_profile_id"] = profile_id
            return {"profiles": [], "active_profile_id": profile_id, "vision_config": {}}

        def delete_vision_profile(self, profile_id):
            captured["delete_profile_id"] = profile_id
            return {"profiles": [], "active_profile_id": "", "vision_config": {}}

    class _FakeSemanticService:
        def start_rebuild(self, build_embeddings=True):
            captured["build_embeddings"] = build_embeddings
            return {"running": True}

    monkeypatch.setattr(semantic_api_module, "get_vision_metadata_service", lambda: _FakeVisionService())
    monkeypatch.setattr(semantic_api_module, "get_semantic_search_service", lambda: _FakeSemanticService())

    import werkzeug

    monkeypatch.setattr(werkzeug, "__version__", "test", raising=False)

    app = Flask(__name__)
    app.register_blueprint(semantic_api_module.semantic_search_bp, url_prefix="/api/v1/semantic-search")
    client = app.test_client()

    items = [
        {
            "comic_id": "c1",
            "accept": {
                "vibe_text": "",
                "catalog_text": "手工速览",
                "tags": [{"id": "t1", "name": "女仆"}, {"name": "新标签", "kind": "场景"}],
                "replace_tags": True,
            },
        }
    ]
    apply_response = client.post(
        "/api/v1/semantic-search/vision/apply-selected",
        json={"items": items},
    )
    assert apply_response.status_code == 200
    apply_payload = apply_response.get_json()
    assert apply_payload["code"] == 200
    assert captured["items"] == items
    assert captured["build_embeddings"] is True

    clear_response = client.post(
        "/api/v1/semantic-search/vision/clear-selected",
        json={"comic_ids": ["c1"]},
    )
    assert clear_response.status_code == 200
    clear_payload = clear_response.get_json()
    assert clear_payload["code"] == 200
    assert captured["comic_ids"] == ["c1"]

    clear_failures_response = client.post(
        "/api/v1/semantic-search/vision/failures/clear-selected",
        json={"comic_ids": ["f1"]},
    )
    assert clear_failures_response.status_code == 200
    clear_failures_payload = clear_failures_response.get_json()
    assert clear_failures_payload["code"] == 200
    assert captured["failure_comic_ids"] == ["f1"]

    profile_payload = {"name": "主力", "config": {"model": "m"}}
    save_profile_response = client.post(
        "/api/v1/semantic-search/vision/profiles",
        json=profile_payload,
    )
    assert save_profile_response.status_code == 200
    assert save_profile_response.get_json()["code"] == 200
    assert captured["profile_payload"] == profile_payload

    activate_profile_response = client.post(
        "/api/v1/semantic-search/vision/profiles/p1/activate",
    )
    assert activate_profile_response.status_code == 200
    assert activate_profile_response.get_json()["code"] == 200
    assert captured["activate_profile_id"] == "p1"

    delete_profile_response = client.delete(
        "/api/v1/semantic-search/vision/profiles/p1",
    )
    assert delete_profile_response.status_code == 200
    assert delete_profile_response.get_json()["code"] == 200
    assert captured["delete_profile_id"] == "p1"


def test_vision_status_reports_configuration(draft_service):
    status = draft_service.status()
    assert status["configured"] is False
    assert status["draft_count"] == 0
    assert status["max_gap"] == 8


def test_config_api_masks_api_key():
    from api.v1.config import _mask_vision_config

    payload = _mask_vision_config({
        "vision_config": {
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-1234567890abcdef",
            "model": "qwen-vl-max",
        },
        "vision_profiles": [
            {
                "id": "p1",
                "name": "主力",
                "config": {
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-profile-secret",
                    "model": "qwen-vl-max",
                },
            }
        ],
    })
    vision = payload["vision_config"]
    assert vision["api_key"] != "sk-1234567890abcdef"
    assert "*" in vision["api_key"]
    assert vision["has_api_key"] is True
    assert vision["ready"] is True

    profile = payload["vision_profiles"][0]
    assert profile["id"] == "p1"
    assert profile["config"]["api_key"] != "sk-profile-secret"
    assert "*" in profile["config"]["api_key"]
    assert profile["config"]["has_api_key"] is True
    assert profile["config"]["ready"] is True


def test_vision_config_validation():
    from domain.config.entity import VisionConfig

    config = VisionConfig()
    assert config.update(max_gap=9) is False
    assert config.update(max_gap=6) is True
    assert config.max_gap == 6

    config.update(base_url="https://api.example.com/v1", api_key="sk-key", model="m")
    assert config.ready is True

    # 前端回传掩码 → 保留原 key
    config.update(api_key="sk-1******cdef")
    assert config.api_key == "sk-key"


def test_vision_profile_crud_preserves_keys_and_current_config(draft_service):
    from domain.config.entity import VisionConfig

    service = draft_service
    service._config_repo._config.vision_config = VisionConfig(
        base_url="https://a.example/v1",
        api_key="sk-a",
        model="model-a",
        max_gap=5,
        context_enabled=False,
    )

    saved_a = service.save_vision_profile({
        "name": "主力 A",
        "config": {
            "base_url": "https://a.example/v1",
            "api_key": "sk-a",
            "model": "model-a",
            "max_gap": 5,
            "context_enabled": False,
        },
    })
    profile_a = saved_a["profiles"][0]
    id_a = profile_a["id"]
    assert saved_a["active_profile_id"] == id_a
    assert saved_a["vision_config"]["model"] == "model-a"
    assert saved_a["vision_config"]["api_key"] != "sk-a"
    assert "*" in saved_a["vision_config"]["api_key"]

    saved_b = service.save_vision_profile({
        "name": "便宜 B",
        "config": {
            "base_url": "https://b.example/v1",
            "api_key": "sk-b",
            "model": "model-b",
            "max_gap": 4,
            "max_images": 20,
            "context_enabled": True,
        },
    })
    id_b = saved_b["active_profile_id"]
    assert id_b != id_a

    activated = service.activate_vision_profile(id_a)
    assert activated["active_profile_id"] == id_a
    current = service.get_config()
    assert current.base_url == "https://a.example/v1"
    assert current.api_key == "sk-a"
    assert current.model == "model-a"

    updated = service.save_vision_profile({
        "id": id_a,
        "name": "主力 A",
        "config": {"model": "model-a2"},
    })
    assert updated["active_profile_id"] == id_a
    current = service.get_config()
    assert current.api_key == "sk-a"
    assert current.model == "model-a2"
    assert current.max_gap == 5

    with pytest.raises(ValueError, match="同名"):
        service.save_vision_profile({
            "name": "便宜 B",
            "config": {"base_url": "https://c.example/v1", "api_key": "sk-c", "model": "model-c"},
        })

    listed = service.list_vision_profiles()
    assert all("*" in item["config"]["api_key"] for item in listed["profiles"])
    assert "sk-a" not in listed["profiles"][0]["config"]["api_key"]

    deleted_b = service.delete_vision_profile(id_b)
    assert deleted_b["active_profile_id"] == id_a
    deleted_a = service.delete_vision_profile(id_a)
    assert deleted_a["active_profile_id"] == ""
    assert deleted_a["profiles"] == []
    assert service.get_config().model == "model-a2"


def test_vision_client_posts_openai_compatible_payload(tmp_path):
    """起一个本地假接口，验证请求形状（system 上下文、Bearer、image_url、data URI）与响应解析。"""
    import base64
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    captured = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            captured["path"] = self.path
            captured["auth"] = self.headers.get("Authorization")
            captured["body"] = body
            content = json.dumps({
                "vibe": "梗概",
                "catalog": "速览",
                "tags": [{"name": "女仆", "kind": "人物"}],
            }, ensure_ascii=False)
            response = json.dumps({
                "choices": [{"message": {"content": content}}],
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):  # 静音
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    image_path = tmp_path / "1.jpg"
    image_path.write_bytes(b"\xff\xd8\xff\xd9")  # 最小 jpg 头

    try:
        from infrastructure.vision import call_vision_model

        text = call_vision_model(
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="sk-test",
            model="fake-vl",
            prompt="请输出 JSON",
            image_paths=[str(image_path)],
            timeout_seconds=10,
            system_prompt="我是上下文文件",
        )
    finally:
        server.shutdown()

    assert captured["path"] == "/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test"
    body = captured["body"]
    assert body["model"] == "fake-vl"
    messages = body["messages"]
    assert messages[0] == {"role": "system", "content": "我是上下文文件"}
    content = messages[1]["content"]
    assert content[0]["type"] == "text"
    assert "【硬性底线】" in content[0]["text"]
    data_url = content[1]["image_url"]["url"]
    assert data_url.startswith("data:image/jpeg;base64,")
    base64.b64decode(data_url.split(",", 1)[1])

    parsed = parse_draft_text_for_test(text)
    assert parsed["vibe"] == "梗概"


def test_vision_client_without_system_prompt_keeps_single_message(tmp_path):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    captured = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            captured["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            payload = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    image_path = tmp_path / "1.jpg"
    image_path.write_bytes(b"\xff\xd8\xff\xd9")
    try:
        from infrastructure.vision import call_vision_model

        call_vision_model(
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="k",
            model="m",
            prompt="p",
            image_paths=[str(image_path)],
            timeout_seconds=10,
        )
    finally:
        server.shutdown()

    assert [m["role"] for m in captured["body"]["messages"]] == ["user"]


def test_vision_providers_presets_are_usable():
    from application.vision_providers import list_vision_providers

    providers = list_vision_providers()
    assert len(providers) >= 8
    ids = {provider["id"] for provider in providers}
    assert {"openai", "siliconflow", "dashscope", "zhipu", "ollama", "deepseek"} <= ids

    for provider in providers:
        assert provider["base_url"].startswith("http")
        assert provider["models"]
        assert isinstance(provider["vision"], bool)

    deepseek = next(p for p in providers if p["id"] == "deepseek")
    assert deepseek["vision"] is True  # deepseek-flash 已支持图像理解
    assert "deepseek-flash" in deepseek["models"]


def test_fetch_models_reads_provider_model_list(tmp_path, monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            payload = json.dumps({
                "data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}, {"id": "deepseek-flash"}]
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    import application.vision_metadata_service as module
    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_FakeComicRepo(None),
        tag_repo=_FakeTagRepo(),
    )
    try:
        result = service.fetch_models(base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-test")
    finally:
        server.shutdown()

    assert seen["path"] == "/v1/models"
    assert seen["auth"] == "Bearer sk-test"
    assert result["live"] is True
    assert result["models"] == ["deepseek-flash", "deepseek-v4-pro"]


def test_fetch_models_falls_back_to_preset_when_unauthorized(tmp_path, monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            payload = json.dumps({"error": {"message": "invalid key"}}).encode()
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    import application.vision_metadata_service as module
    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_FakeComicRepo(None),
        tag_repo=_FakeTagRepo(),
    )
    try:
        result = service.fetch_models(base_url=f"http://127.0.0.1:{port}/v1", api_key="bad")
    finally:
        server.shutdown()

    assert result["live"] is False
    assert result["error"]
    assert result["models"] == result["preset_models"]


def test_context_file_is_loaded_from_project(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.config.entity import VisionConfig

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(config_repo=_FakeConfigRepo(), comic_repo=_FakeComicRepo(None), tag_repo=_FakeTagRepo())

    context = service.load_context_text()
    assert context["exists"] is True
    assert context["chars"] > 1000
    assert "prompt" in context["path"].lower()

    custom = tmp_path / "custom_context.md"
    custom.write_text("自定义上下文", encoding="utf-8")
    config = VisionConfig(prompt_file=str(custom))
    custom_context = service.load_context_text(config)
    assert custom_context["text"] == "自定义上下文"

    disabled = service.load_context_text(VisionConfig(context_enabled=False))
    assert disabled["text"] == ""


def test_blocked_response_is_rejected():
    from application.vision_metadata_service import parse_draft_text

    with pytest.raises(ValueError) as exc_info:
        parse_draft_text('{"blocked": true, "reason": "疑似未成年角色"}')
    assert "疑似未成年角色" in str(exc_info.value)


class _BatchComicRepo:
    def __init__(self, comics):
        self.comics = comics

    def get_all(self):
        return list(self.comics)

    def get_by_id(self, comic_id):
        return next((c for c in self.comics if str(c.id) == str(comic_id)), None)

    def save(self, comic):
        return True


def test_list_missing_comics_skips_filled_ones(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    comics = [
        Comic(id="c1", title="空的", total_units=10),
        Comic(id="c2", title="已填", total_units=5, vibe="有梗概", catalog="有速览"),
        Comic(id="c3", title="只填了梗概", total_units=3, vibe="有梗概"),
        Comic(id="c4", title="已删除", total_units=2, is_deleted=True),
    ]
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo(comics),
        tag_repo=_FakeTagRepo(),
    )

    missing = service.list_missing_comics()
    # 先排「连梗概都没有」的，再按页数从少到多
    assert [item["comic_id"] for item in missing] == ["c1", "c3"]
    assert missing[0]["missing_vibe"] is True and missing[0]["missing_catalog"] is True
    assert missing[1]["missing_vibe"] is False and missing[1]["missing_catalog"] is True


def test_list_missing_comics_skips_pending_drafts_and_failures(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo([
            Comic(id="c1", title="有待确认草稿", total_units=1),
            Comic(id="c2", title="有失败记录", total_units=2),
            Comic(id="c3", title="全新缺失", total_units=3),
        ]),
        tag_repo=_FakeTagRepo(),
    )
    service._write_drafts({
        "c1": {"comic_id": "c1", "status": "ready", "draft": {"vibe": "v", "catalog": "c", "tags": []}}
    })
    service._write_failures({
        "c2": {"comic_id": "c2", "title": "有失败记录", "error": "模型返回里没有 JSON 对象", "at": "2026-01-01T00:00:00"}
    })

    assert [item["comic_id"] for item in service.list_missing_comics()] == ["c3"]

    with_pending = service.list_missing_comics(include_pending=True)
    assert {item["comic_id"] for item in with_pending} == {"c1", "c2", "c3"}

    explicit_all = service.list_missing_comics(only_missing=False)
    assert {item["comic_id"] for item in explicit_all} == {"c1", "c2", "c3"}


def test_start_batch_queues_and_writes_drafts(tmp_path, monkeypatch):
    import time

    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.setattr(module, "BATCH_DELAY_SECONDS", 0)
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)

    comics = [Comic(id="c1", title="一", total_units=8), Comic(id="c2", title="二", total_units=4)]
    from domain.config.entity import VisionConfig

    config = VisionConfig(base_url="https://example.com/v1", api_key="sk-key", model="fake-vl")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(config),
        comic_repo=_BatchComicRepo(comics),
        tag_repo=_FakeTagRepo(),
    )

    def fake_build_draft(comic_id, cfg, state):
        state["pages"] = [1]
        return {
            "comic_id": comic_id,
            "title": f"草稿-{comic_id}",
            "status": "ready",
            "draft": {"vibe": "梗概", "catalog": "速览", "tags": []},
        }

    monkeypatch.setattr(service, "_build_draft", fake_build_draft)

    state = service.start_batch(only_missing=True)
    assert state["running"] is True
    assert state["total"] == 2

    deadline = time.time() + 5
    while time.time() < deadline and service.batch_state()["running"]:
        time.sleep(0.05)

    final = service.batch_state()
    assert final["running"] is False
    assert final["done"] == 2
    assert final["failed"] == 0
    assert service.get_draft("c1")["draft"]["vibe"] == "梗概"


def test_start_batch_selected_failures_includes_existing_failure(tmp_path, monkeypatch):
    import time

    import application.vision_metadata_service as module
    from domain.comic import Comic
    from domain.config.entity import VisionConfig

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.setattr(module, "BATCH_DELAY_SECONDS", 0)
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)

    config = VisionConfig(base_url="https://example.com/v1", api_key="sk-key", model="fake-vl")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(config),
        comic_repo=_BatchComicRepo([
            Comic(id="c1", title="失败待重试", total_units=3),
            Comic(id="c2", title="未选择", total_units=2),
        ]),
        tag_repo=_FakeTagRepo(),
    )
    service.record_failure("c1", "模型返回里没有 JSON 对象", error_type="no_json", raw_output="不是 JSON")
    assert len(service.list_failures()) == 1

    def fake_build_draft(comic_id, cfg, state):
        state["pages"] = [1]
        return {
            "comic_id": comic_id,
            "title": "重试成功",
            "status": "ready",
            "draft": {"vibe": "v", "catalog": "c", "tags": []},
        }

    monkeypatch.setattr(service, "_build_draft", fake_build_draft)

    state = service.start_batch(comic_ids=["c1"])
    assert state["running"] is True
    assert state["total"] == 1
    assert [item["comic_id"] for item in state["items"]] == ["c1"]

    deadline = time.time() + 5
    while time.time() < deadline and service.batch_state()["running"]:
        time.sleep(0.05)

    assert service.get_draft("c1") is not None
    assert service.get_draft("c2") is None
    assert service.list_failures() == []


def test_start_batch_requires_vision_config(tmp_path, monkeypatch):
    import application.vision_metadata_service as module

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo([]),
        tag_repo=_FakeTagRepo(),
    )
    with pytest.raises(ValueError):
        service.start_batch()


def test_start_batch_rejects_mobile_core(monkeypatch):
    import application.vision_metadata_service as module

    monkeypatch.setenv("BACKEND_RUNTIME_PROFILE", "mobile_core")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo([]),
        tag_repo=_FakeTagRepo(),
    )
    with pytest.raises(ValueError):
        service.start_batch()


def test_prompt_includes_safety_rule():
    """底线规则在传输层强制追加，不依赖上层 prompt。"""
    from infrastructure.vision.openai_client import SAFETY_RULE, apply_safety_rule

    assert "未成年" in SAFETY_RULE
    assert "blocked" in SAFETY_RULE

    merged = apply_safety_rule("普通任务提示词")
    assert merged.startswith("普通任务提示词")
    assert "【硬性底线】" in merged
    # 幂等：已经带过就不再重复追加
    assert apply_safety_rule(merged) == merged


def test_usage_is_parsed_from_provider_response(tmp_path):
    """DeepSeek 与 OpenAI 两种用量字段都要能读出缓存命中数。"""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            payload = json.dumps({
                "choices": [{"message": {"content": '{"vibe": "v"}'}}],
                "usage": {
                    "prompt_tokens": 30000,
                    "completion_tokens": 400,
                    "total_tokens": 30400,
                    "prompt_cache_hit_tokens": 28000,
                },
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    image_path = tmp_path / "1.jpg"
    image_path.write_bytes(b"\xff\xd8\xff\xd9")
    try:
        from infrastructure.vision import call_vision_model_ex

        result = call_vision_model_ex(
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="k",
            model="deepseek-flash",
            prompt="p",
            image_paths=[str(image_path)],
            timeout_seconds=10,
            system_prompt="ctx",
        )
    finally:
        server.shutdown()

    assert result["text"] == '{"vibe": "v"}'
    assert result["usage"]["prompt_tokens"] == 30000
    assert result["usage"]["cached_tokens"] == 28000


def test_batch_accumulates_usage(tmp_path, monkeypatch):
    import time

    import application.vision_metadata_service as module
    from domain.comic import Comic
    from domain.config.entity import VisionConfig

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.setattr(module, "BATCH_DELAY_SECONDS", 0)
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)

    config = VisionConfig(base_url="https://example.com/v1", api_key="sk-key", model="fake-vl")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(config),
        comic_repo=_BatchComicRepo([Comic(id="c1", title="一", total_units=5)]),
        tag_repo=_FakeTagRepo(),
    )
    monkeypatch.setattr(
        service,
        "_build_draft",
        lambda comic_id, cfg, state: {
            "comic_id": comic_id,
            "draft": {"vibe": "v", "catalog": "c", "tags": []},
            "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "cached_tokens": 900},
        },
    )

    service.start_batch()
    deadline = time.time() + 5
    while time.time() < deadline and service.batch_state()["running"]:
        time.sleep(0.05)

    usage = service.batch_state()["usage"]
    assert usage["prompt_tokens"] == 1000
    assert usage["cached_tokens"] == 900


def parse_draft_text_for_test(text):
    from application.vision_metadata_service import parse_draft_text

    return parse_draft_text(text)


def test_failure_is_recorded_listed_and_cleared(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo([
            Comic(id="c1", title="某本", cover_path="/static/cover/c1.jpg", total_units=5)
        ]),
        tag_repo=_FakeTagRepo(),
    )

    service.record_failure(
        "c1",
        "接口返回 401: invalid key",
        raw_output="模型原始返回",
    )
    failures = service.list_failures(enrich=True)
    assert len(failures) == 1
    assert failures[0]["comic_id"] == "c1"
    assert failures[0]["title"] == "某本"
    assert failures[0]["cover_path"] == "/static/cover/c1.jpg"
    assert failures[0]["error_type"] == "api_error"
    assert failures[0]["error_label"] == "模型接口错误"
    assert failures[0]["raw_output"] == "模型原始返回"
    assert "401" in failures[0]["error"]

    assert service.clear_failure("c1") is True
    assert service.list_failures() == []
    assert service.clear_failure("c1") is False


def test_list_failures_enriches_legacy_record_with_cover_and_label(tmp_path, monkeypatch):
    import application.vision_metadata_service as module
    from domain.comic import Comic

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(),
        comic_repo=_BatchComicRepo([
            Comic(id="c1", title="某本", cover_path="/static/cover/c1.jpg", total_units=5)
        ]),
        tag_repo=_FakeTagRepo(),
    )
    service._write_failures({
        "c1": {
            "comic_id": "c1",
            "title": "旧记录标题",
            "error": "模型返回里没有 JSON 对象",
            "at": "2026-01-01T00:00:00",
        }
    })

    failure = service.list_failures(enrich=True)[0]
    assert failure["error_type"] == "no_json"
    assert failure["error_label"] == "输出里没有 JSON 对象"
    assert failure["title"] == "某本"
    assert failure["cover_path"] == "/static/cover/c1.jpg"


def test_batch_failure_keeps_reason(tmp_path, monkeypatch):
    import time

    import application.vision_metadata_service as module
    from domain.comic import Comic
    from domain.config.entity import VisionConfig

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.setattr(module, "BATCH_DELAY_SECONDS", 0)
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)

    config = VisionConfig(base_url="https://example.com/v1", api_key="sk-key", model="fake-vl")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(config),
        comic_repo=_BatchComicRepo([Comic(id="c1", title="会失败的", total_units=3)]),
        tag_repo=_FakeTagRepo(),
    )

    def boom(comic_id, cfg, state):
        raise RuntimeError("模型返回里没有 JSON 对象")

    monkeypatch.setattr(service, "_build_draft", boom)

    service.start_batch()
    deadline = time.time() + 5
    while time.time() < deadline and service.batch_state()["running"]:
        time.sleep(0.05)

    state = service.batch_state()
    assert state["failed"] == 1
    assert "JSON" in state["items"][0]["error"]
    failures = service.list_failures()
    assert len(failures) == 1
    assert "JSON" in failures[0]["error"]


def test_batch_parse_failure_stores_raw_output_and_type(tmp_path, monkeypatch):
    import time

    import application.vision_metadata_service as module
    from domain.comic import Comic
    from domain.config.entity import VisionConfig

    monkeypatch.setattr(module, "get_meta_dir", lambda mode=None: str(tmp_path))
    monkeypatch.setattr(module, "BATCH_DELAY_SECONDS", 0)
    monkeypatch.delenv("BACKEND_RUNTIME_PROFILE", raising=False)

    raw = "我完全没按 JSON 返回，这是模型的整段原始文字。"
    config = VisionConfig(base_url="https://example.com/v1", api_key="sk-key", model="fake-vl")
    service = module.VisionMetadataService(
        config_repo=_FakeConfigRepo(config),
        comic_repo=_BatchComicRepo([
            Comic(id="c1", title="格式失败", cover_path="/static/cover/c1.jpg", total_units=3)
        ]),
        tag_repo=_FakeTagRepo(),
    )

    def boom(comic_id, cfg, state):
        raise module.VisionDraftParseError(
            "模型返回里没有 JSON 对象",
            error_type="no_json",
            raw_output=raw,
        )

    monkeypatch.setattr(service, "_build_draft", boom)

    service.start_batch()
    deadline = time.time() + 5
    while time.time() < deadline and service.batch_state()["running"]:
        time.sleep(0.05)

    item = service.batch_state()["items"][0]
    assert item["error_type"] == "no_json"
    assert "raw_output" not in item
    failure = service.list_failures(enrich=True)[0]
    assert failure["error_type"] == "no_json"
    assert failure["error_label"] == "输出里没有 JSON 对象"
    assert failure["raw_output"] == raw
    assert failure["cover_path"] == "/static/cover/c1.jpg"
