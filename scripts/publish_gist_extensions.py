"""Build local extension packages; only --publish contacts GitHub."""
from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import getpass
import sys
import urllib.error
import urllib.request
import zipfile


HERE = Path(__file__).resolve().parent
PLUGINS = json.loads((HERE / "gist_extensions.json").read_text(encoding="utf-8"))
ROOT = HERE.parent / "comic_backend" / "third_party"
OUTPUT = Path.home() / ".ultimate-web" / "gist-extensions"
MANIFEST = "ultimate-plugin.json"
BUNDLE = "extension.zip.base64"
_TOKEN = ""


def resolve_token(*, prompt: bool) -> str:
    token = os.environ.get("ULTIMATE_GIST_TOKEN", "").strip()
    if token:
        return token
    try:
        token = subprocess.run(
            ["gh", "auth", "token"], check=True, capture_output=True,
            text=True, timeout=10,
        ).stdout.strip()
    except (FileNotFoundError, subprocess.SubprocessError):
        pass
    if token:
        return token
    if prompt and sys.stdin.isatty():
        print("请粘贴具有 Gists 写入权限的 GitHub Token（输入不会显示）。")
        return getpass.getpass("GitHub Token: ").strip()
    raise ValueError(
        "无法获取 GitHub Token。安装并登录 GitHub CLI，或设置 ULTIMATE_GIST_TOKEN；"
        "Token 需要 Gists 写入权限。"
    )


def build_files(key: str, root: Path = ROOT) -> dict:
    spec = PLUGINS[key]
    directory = (root / spec["directory"]).resolve(strict=True)
    paths = {name: name for name in [MANIFEST, "ultimate_provider.py", *spec["files"]]}
    paths.update(spec.get("templates", {}))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, relative in sorted(paths.items()):
            path = directory / relative
            if path.resolve(strict=True) != path or directory not in path.parents:
                raise ValueError(f"不允许打包链接或越界文件: {relative}")
            data = path.read_bytes()
            if name == MANIFEST:
                manifest = json.loads(data.decode("utf-8"))
                plugin = manifest["plugin"]
                if plugin["id"] != spec["id"] or not plugin.get("version") or "bundle_sha256" in manifest:
                    raise ValueError(f"{key} 清单 ID、版本或格式不正确")
            if name.endswith(".py"):
                compile(data, name, "exec")
            if name == "config.py":
                login = [ast.literal_eval(node.value) for node in ast.parse(data).body
                         if isinstance(node, ast.Assign) and
                         any(isinstance(t, ast.Name) and t.id == "LOGIN" for t in node.targets)]
                if login != [{"username": "", "password": ""}]:
                    raise ValueError("仅允许发布登录信息为空的配置模板")
            # Fixed timestamps keep builds reproducible. Never walk the working tree.
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
        if sum(info.file_size for info in archive.infolist()) > 20 * 1024 * 1024:
            raise ValueError("解压后超过 20 MiB")
    data = buffer.getvalue()
    encoded = base64.b64encode(data).decode("ascii")
    if len(encoded) > 5 * 1024 * 1024:
        raise ValueError("编码后超过 5 MiB")
    manifest["bundle_sha256"] = hashlib.sha256(data).hexdigest()
    return {
        MANIFEST: {"content": json.dumps(manifest, ensure_ascii=False, indent=2)},
        BUNDLE: {"content": encoded},
    }


def github(method: str, gist_id: str = "", body=None) -> dict:
    token = _TOKEN or resolve_token(prompt=False)
    if not token:
        raise ValueError("请先运行 gh auth login，或通过 ULTIMATE_GIST_TOKEN 提供 Gists 写权限令牌")
    url = "https://api.github.com/gists" + (f"/{gist_id}" if gist_id else "")
    request = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "Accept": "application/vnd.github+json", "User-Agent": "Ultimate-Gist-Publisher"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"GitHub {method} 失败: HTTP {exc.code}") from exc


def publish(key: str, files: dict, directory: Path, *, create=False, gist_id="") -> str:
    binding = directory / "gist-id"
    saved = binding.read_text(encoding="ascii").strip() if binding.exists() else ""
    if saved and gist_id and saved != gist_id:
        raise ValueError(f"{key} 已绑定其他 Gist，拒绝覆盖")
    gist_id = gist_id or saved
    if gist_id:
        if not re.fullmatch(r"[0-9a-fA-F]{8,}", gist_id):
            raise ValueError("无效的 Gist ID")
        old = github("GET", gist_id)
        if old.get("public") is not False:
            raise ValueError("拒绝向公开 Gist 发布")
        previous = old.get("files", {})
        if set(previous) != {MANIFEST, BUNDLE}:
            raise ValueError("目标不是独立的压缩包 Gist")
        if json.loads(previous[MANIFEST]["content"])["plugin"]["id"] != PLUGINS[key]["id"]:
            raise ValueError("目标 Gist 的插件 ID 不匹配")
        result = github("PATCH", gist_id, {"files": files})
    else:
        result = github("POST", body={"description": PLUGINS[key]["id"], "public": False, "files": files})
    if result.get("public") is not False or not result.get("id"):
        raise ValueError("未能确认 Secret Gist 发布结果")
    binding.write_text(result["id"], encoding="ascii")
    return result["html_url"].rstrip("/") + f"/{key}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", choices=[*PLUGINS, "all"])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--publish", action="store_true", help="自动创建或更新 Secret Gist，并输出安装链接")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--create", action="store_true", help="兼容旧命令；--publish 现在会自动创建")
    mode.add_argument("--gist-id", default="", help="重新绑定已有的压缩包 Gist（仅单插件）")
    args = parser.parse_args()
    if (args.create or args.gist_id) and not args.publish:
        parser.error("--create / --gist-id 需要 --publish")
    if args.gist_id and args.plugin == "all":
        parser.error("--gist-id 只能用于单个插件")
    global _TOKEN
    if args.publish:
        _TOKEN = resolve_token(prompt=True)
    keys = PLUGINS if args.plugin == "all" else [args.plugin]
    builds = {key: build_files(key, args.root) for key in keys}
    for key, files in builds.items():
        directory = args.output / key
        directory.mkdir(parents=True, exist_ok=True)
        for filename, entry in files.items():
            (directory / filename).write_bytes(entry["content"].encode("utf-8"))
        # A regular ZIP also works with clients predating the Gist bundle format.
        package = directory / "extension.zip"
        package.write_bytes(base64.b64decode(files[BUNDLE]["content"]))
        print(f"{key}: {package} ({package.stat().st_size} bytes)")
        if args.publish:
            link = publish(key, files, directory, gist_id=args.gist_id)
            print(f"{key} 安装链接: {link}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, SyntaxError) as error:
        raise SystemExit(str(error)) from error
