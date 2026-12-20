"""Exercise the actual five plugin checkouts when present, without publishing to GitHub."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from scripts import package_unified, publish_gist_extensions as publisher


ROOT = Path(__file__).resolve().parents[1]
API = "/api/v1/comic/third-party"


def _app():
    from flask import Flask
    from api.v1.comic import comic_bp

    app = Flask(__name__)
    app.config.update(TESTING=True, SPACE_MODE="normal")
    app.register_blueprint(comic_bp, url_prefix="/api/v1/comic")
    return app


def _test_client():
    from werkzeug.test import Client

    app = _app()
    return Client(app, app.response_class)


def test_publish_binding_and_file_allowlist(tmp_path, monkeypatch):
    spec = {"id": "comic.demo", "directory": "demo", "files": ["lib/a.py"]}
    monkeypatch.setitem(publisher.PLUGINS, "demo", spec)
    directory = tmp_path / "demo"
    (directory / "lib").mkdir(parents=True)
    manifest = {"plugin": {"id": spec["id"], "version": "1.0", "entrypoint": "./ultimate_provider.py:Provider"}}
    (directory / publisher.MANIFEST).write_text(json.dumps(manifest))
    (directory / "ultimate_provider.py").write_text("class Provider: pass")
    (directory / "lib/a.py").write_text("X = 1")
    (directory / "lib/local.py").write_text("SECRET = 1")
    (directory / "cookies.json").write_text("{}")
    files = publisher.build_files("demo", tmp_path)
    assert files == publisher.build_files("demo", tmp_path)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(files[publisher.BUNDLE]["content"]))) as archive:
        assert set(archive.namelist()) == {publisher.MANIFEST, "ultimate_provider.py", "lib/a.py"}
    calls = []
    result = {"public": False, "id": "deadbeef", "html_url": "https://gist.github.com/u/deadbeef", "files": files}

    def github(method, gist_id="", body=None):
        calls.append(method)
        if method == "POST":
            assert body["public"] is False
        else:
            assert gist_id == result["id"]
        return result

    monkeypatch.setattr(publisher, "github", github)
    publisher.publish("demo", files, tmp_path)
    publisher.publish("demo", files, tmp_path)
    assert calls == ["POST", "GET", "PATCH"]
    result["public"] = True
    with pytest.raises(ValueError, match="公开"):
        publisher.publish("demo", files, tmp_path)
    result["public"] = False
    result["files"] = _release(files, "2.0")
    result["files"][publisher.MANIFEST]["content"] = '{"plugin":{"id":"other"}}'
    with pytest.raises(ValueError, match="不匹配"):
        publisher.publish("demo", files, tmp_path)
    assert calls[-2:] == ["GET", "GET"]


def _release(files, version):
    manifest = json.loads(files[publisher.MANIFEST]["content"])
    manifest.pop("bundle_sha256")
    manifest["plugin"]["version"] = version
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(files[publisher.BUNDLE]["content"]))) as src:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in src.namelist():
                if name != publisher.MANIFEST:
                    dst.writestr(name, src.read(name))
            dst.writestr(publisher.MANIFEST, json.dumps(manifest))
            dst.writestr("release.txt", version)
    manifest["bundle_sha256"] = hashlib.sha256(output.getvalue()).hexdigest()
    return {
        publisher.MANIFEST: {"content": json.dumps(manifest)},
        publisher.BUNDLE: {"content": base64.b64encode(output.getvalue()).decode()},
    }


def _install(work):
    from unittest.mock import patch

    documents = {}

    def transport(request, **kwargs):
        method = request.get_method()
        assert request.full_url.startswith("https://api.github.com/gists")
        gist_id = request.full_url.split("/")[-1]
        if method == "GET":
            return io.BytesIO(json.dumps(documents[gist_id]).encode())
        assert request.get_header("Authorization") == "Bearer test-only"
        body = json.loads(request.data)
        if method == "POST":
            assert body["public"] is False
            gist_id = f"{len(documents)+1:032x}"
        else:
            assert method == "PATCH" and gist_id in documents
        documents[gist_id] = {
            "id": gist_id, "public": False, "files": body["files"],
            "html_url": f"https://gist.github.com/test/{gist_id}",
        }
        return io.BytesIO(json.dumps(documents[gist_id]).encode())

    client = _test_client()
    os.environ["ULTIMATE_GIST_TOKEN"] = "test-only"
    with patch("urllib.request.urlopen", transport):
        for key, spec in publisher.PLUGINS.items():
            files = publisher.build_files(key)
            output = work / key
            output.mkdir()
            link = publisher.publish(key, files, output)
            response = client.post(API + "/extensions/install-github", json={"url": link + "/" + key}).get_json()
            assert response["code"] == 200, (key, response)
            result = response["data"]
            assert result["plugin_id"] == spec["id"] and result["requires_restart"]
            directory = work / "plugins" / result["directory"]
            assert not (directory / "cookies.json").exists()
            assert not (directory / "config.json").exists()
            assert not (directory / "third_party_config.json").exists()
            for path in spec["files"]:
                assert (directory / path).read_bytes() == (publisher.ROOT / spec["directory"] / path).read_bytes()
            assert (directory / publisher.MANIFEST).is_file()
            assert not (directory / publisher.BUNDLE).exists()
            assert publisher.publish(key, _release(files, "9.8.7"), output) == link
            updated = client.post(API + "/extensions/" + spec["id"] + "/reinstall").get_json()
            assert updated["code"] == 200, (key, updated)
            assert updated["data"]["source"] == result["source"]
            assert (directory / "release.txt").read_text() == "9.8.7"
            print("install + update:", key)


def _restart(work, keys):
    from protocol.provider_manager import ProviderManager
    from protocol.registry import PluginRegistry

    registry = PluginRegistry(search_root=str(work / "plugins"))
    manager = ProviderManager(registry)
    for key in keys:
        plugin_id = publisher.PLUGINS[key]["id"]
        manifest = registry.get_manifest(plugin_id)
        assert Path(manifest.path).parent == work / "plugins" / plugin_id
        assert manifest.raw["plugin"]["version"] == "9.8.7"
        provider = manager.get_provider(plugin_id)
        assert callable(provider.execute)
        assert isinstance(provider.normalize_config({}), dict)
        print("loaded:", plugin_id)
    client = _test_client()
    result = client.get(API + "/config").get_json()
    assert result["code"] == 200, result
    rows = result["data"]["extensions"]["installed"]
    assert {row["plugin_id"] for row in rows if row["source"]["type"] == "gist" and
            row["version"] == "9.8.7"} == {spec["id"] for spec in publisher.PLUGINS.values()}


def _browser_roundtrip(action):
    from threading import Thread
    from unittest.mock import patch
    from flask import send_from_directory
    from werkzeug.serving import make_server

    dist = Path(os.environ["GIST_TEST_WEB_DIST"]).resolve(strict=True)
    app = _app()

    @app.get("/api/v1/auth/status")
    def status():
        return {"code": 200, "data": {"enabled": False, "authenticated": True, "mode": "normal"}}

    @app.get("/<path:filename>")
    def web(filename):
        return send_from_directory(dist, filename if filename.startswith("assets/") else "index.html")

    docs = {}
    for i, key in enumerate(publisher.PLUGINS, start=1):
        files = publisher.build_files(key)
        docs[f"{i:032x}"] = {"public": False, "files": files if action == "ui-install" else _release(files, "9.8.7")}
    server = make_server("127.0.0.1", 0, app)
    with patch("protocol.extension_service._fetch_gist_document", docs.__getitem__):
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(["node", str(ROOT / "tests/tools/gist_extension_browser.cjs"), action,
                            f"http://127.0.0.1:{server.server_port}"], check=True, timeout=100)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


@pytest.mark.parametrize("profile", ["external", "android"])
def test_real_extension_round_trip(tmp_path, profile):
    missing = [spec["directory"] for spec in publisher.PLUGINS.values()
               if not (publisher.ROOT / spec["directory"] / publisher.MANIFEST).exists()]
    if missing:
        pytest.skip("Optional external checkouts absent: " + ", ".join(missing))
    server = tmp_path / "server.json"
    server.write_text(json.dumps({"storage": {"data_dir": str(tmp_path / "data")}}), encoding="utf-8")
    config = tmp_path / "third_party_config.json"
    config.write_text('{"adapters": {}, "extension_sources": {}}', encoding="utf-8")
    pool = tmp_path / "pool.json"
    if profile == "android":
        cfg = json.loads((ROOT / "build/packagers.json").read_text(encoding="utf-8"))["packagers"]["android"]
        entries = package_unified.collect_android_pip_install_entries(cfg, tmp_path)
        requirements = [item for entry in entries for item in entry if not item.startswith("-")]
    else:
        requirements = package_unified.load_resident_dependency_requirements({}, "external")
    pool.write_text(json.dumps({"requirements": requirements}), encoding="utf-8")
    env = dict(os.environ, SERVER_CONFIG_PATH=str(server), THIRD_PARTY_CONFIG_PATH=str(config),
               BACKEND_RUNTIME_PROFILE=profile, BACKEND_ENABLE_THIRD_PARTY="1",
               ULTIMATE_PLUGIN_DEP_MANIFEST=str(pool), ULTIMATE_PLUGIN_ROOTS_ONLY="1",
               ULTIMATE_USER_PLUGIN_ROOT=str(tmp_path / "plugins"), ULTIMATE_PLUGIN_ROOTS=str(tmp_path / "plugins"),
               PYTHONPATH=os.pathsep.join([str(ROOT / "comic_backend"), str(ROOT)]), PYTHONUTF8="1")
    actions = ["install", "restart", "reverse"]
    if profile == "external" and os.environ.get("GIST_TEST_WEB_DIST"):
        env["GIST_TEST_WEB_DIST"] = str(Path(os.environ["GIST_TEST_WEB_DIST"]).resolve())
        actions = ["ui-install", "ui-update", "restart", "reverse"]
    for action in actions:
        subprocess.run([sys.executable, __file__, action], cwd=tmp_path, env=env, check=True, timeout=120)


if __name__ == "__main__":
    if sys.argv[1] == "install":
        _install(Path.cwd())
    elif sys.argv[1].startswith("ui-"):
        _browser_roundtrip(sys.argv[1])
    else:
        keys = list(publisher.PLUGINS)
        _restart(Path.cwd(), keys if sys.argv[1] == "restart" else reversed(keys))
