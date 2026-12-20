from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple


def _runtime_profile() -> str:
    return str(os.environ.get("BACKEND_RUNTIME_PROFILE") or "").strip().lower()


def _install_root(create: bool = True) -> Path:
    raw = str(os.environ.get("ULTIMATE_USER_PLUGIN_ROOT") or "").strip()
    if not raw:
        roots = str(os.environ.get("ULTIMATE_PLUGIN_ROOTS") or os.environ.get("BACKEND_PLUGIN_ROOTS") or "").split(os.pathsep)
        raw = next((item for item in roots if str(item or "").strip()), "")
    if not raw:
        raw = os.path.abspath(os.path.join(os.getcwd(), "plugins"))
    root = Path(raw).expanduser().resolve()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _dependency_manifest_path() -> Path | None:
    raw = str(os.environ.get("ULTIMATE_PLUGIN_DEP_MANIFEST") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        if path.is_file():
            return path
    return None


def _requirement_name(requirement: str) -> str:
    text = str(requirement or "").strip()
    if not text or text.startswith("-"):
        return ""
    return re.split(r"\s*(?:\[|==|>=|<=|~=|!=|>|<|=|;)\s*", text, maxsplit=1)[0].strip().lower().replace("_", "-")


def _manifest_requirements(payload: Dict[str, Any]) -> List[str]:
    packaging = dict(payload.get("packaging") or {})
    platform_key = "android" if _runtime_profile() == "android" else "external"
    section = dict(packaging.get(platform_key) or {})
    if section.get("pip_requirements"):
        return [str(item or "").strip() for item in section.get("pip_requirements") or [] if str(item or "").strip()]
    if platform_key == "external":
        pyinstaller = dict(packaging.get("pyinstaller") or {})
        return [str(item or "").strip() for item in pyinstaller.get("pip_requirements") or [] if str(item or "").strip()]
    return []


def _load_dependency_pool_names() -> set[str] | None:
    manifest_path = _dependency_manifest_path()
    if manifest_path is None:
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    names = payload.get("requirement_names")
    if isinstance(names, list):
        return {str(item or "").strip().lower().replace("_", "-") for item in names if str(item or "").strip()}
    return {_requirement_name(item) for item in payload.get("requirements") or [] if _requirement_name(item)}


def _validate_dependency_pool(payload: Dict[str, Any]) -> None:
    required = {_requirement_name(item) for item in _manifest_requirements(payload)}
    required = {item for item in required if item}
    if not required:
        return
    available = _load_dependency_pool_names()
    if available is None:
        raise ValueError("扩展依赖池清单不可用，请确认安装包为最新 external 构建并重启应用")
    missing = sorted(required - available)
    if missing:
        raise ValueError("扩展依赖未被当前安装包预置: " + ", ".join(missing))


def _validate_platform(payload: Dict[str, Any]) -> None:
    if _runtime_profile() != "android":
        return
    android_packaging = dict((dict(payload.get("packaging") or {})).get("android") or {})
    enabled = str(android_packaging.get("enabled") or "").strip().lower()
    if enabled not in {"1", "true", "yes", "on", "enabled"}:
        raise ValueError("该扩展未声明支持 Android")


def _safe_member_name(name: str) -> str:
    normalized = str(name or "").replace("\\", "/")
    if not normalized or normalized.startswith("/") or normalized.startswith("../") or "/../" in normalized:
        raise ValueError(f"扩展包包含不安全路径: {name}")
    return normalized


def _safe_extract(zip_path: Path, target_dir: Path, *, gist_bundle: bool = False) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        if gist_bundle and (len(archive.infolist()) > 2048 or
                            sum(entry.file_size for entry in archive.infolist()) > _GIST_TOTAL_MAX_BYTES):
            raise ValueError("Gist 解压后文件数或体积超过上限")
        seen = set()
        for info in archive.infolist():
            member_name = _safe_member_name(info.filename)
            if gist_bundle:
                parts = member_name.rstrip("/").split("/")
                if (info.filename != member_name or ":" in member_name or
                        any(not part or part.endswith((" ", ".")) for part in parts) or
                        member_name.casefold() in seen or info.flag_bits & 1 or
                        (info.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError(f"Gist 扩展包包含不安全路径或重复文件: {info.filename}")
                seen.add(member_name.casefold())
            if not member_name or member_name.endswith("/"):
                continue
            target_path = (target_dir / member_name).resolve()
            if target_dir.resolve() not in target_path.parents:
                raise ValueError(f"扩展包包含越界路径: {info.filename}")
        archive.extractall(target_dir)


def _parse_github_repo_url(url: str) -> Tuple[str, str, str]:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != "github.com":
        raise ValueError("只支持 GitHub 仓库链接或 Gist 链接")
    parts = [urllib.parse.unquote(item) for item in parsed.path.strip("/").split("/") if item]
    if len(parts) < 2:
        raise ValueError("GitHub 链接缺少 owner/repo")
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    ref = ""
    if len(parts) >= 4 and parts[2] == "tree":
        ref = "/".join(parts[3:])
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        raise ValueError("GitHub 仓库名称不合法")
    return owner, repo, ref


def _download_url_to_file(url: str, target_path: Path) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ULTIMATE_WEB-PluginInstaller/1.0",
            "Accept": "application/zip,application/octet-stream,*/*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            target_path.write_bytes(response.read())
    except urllib.error.HTTPError as exc:
        raise ValueError(f"GitHub 下载失败: HTTP {exc.code}") from exc
    except Exception as exc:
        raise ValueError(f"GitHub 下载失败: {exc}") from exc


def _resolve_github_default_branch(owner: str, repo: str) -> str:
    api_url = f"https://api.github.com/repos/{owner}/{repo}"
    request = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "ULTIMATE_WEB-PluginInstaller/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
        branch = str(payload.get("default_branch") or "").strip()
        return branch or "main"
    except Exception:
        return "main"


# ---------- Gist 扩展源（Secret Gist 匿名可读，无需 token） ----------

_INSTALLER_USER_AGENT = "ULTIMATE_WEB-PluginInstaller/1.0"
_GIST_API_ACCEPT = "application/vnd.github+json"
_GIST_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{8,}$")
_GIST_FILE_MAX_BYTES = 5 * 1024 * 1024
_GIST_TOTAL_MAX_BYTES = 20 * 1024 * 1024
_GIST_BUNDLE = "extension.zip.base64"
_INSTALL_LOCK = threading.Lock()


def _normalize_extension_url(value: str) -> str:
    """允许用户省略协议头粘贴 gist.github.com/... 。"""
    text = str(value or "").strip()
    if text and "://" not in text and text.lower().startswith("gist.github.com"):
        return "https://" + text
    return text


def _is_gist_url(value: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(_normalize_extension_url(value))
    except Exception:
        return False
    return parsed.scheme in {"http", "https"} and parsed.netloc.lower() == "gist.github.com"


def _parse_gist_url(value: str) -> str:
    """接受 gist.github.com/{user}/{id}、带 /raw 后缀的链接或裸 gist id，返回 gist id。"""
    text = _normalize_extension_url(value)
    if not text:
        raise ValueError("缺少 Gist 链接")
    if _GIST_ID_PATTERN.fullmatch(text):
        return text.lower()
    if not _is_gist_url(text):
        raise ValueError("只支持 https://gist.github.com/{user}/{id} 形式的 Gist 链接")
    parsed = urllib.parse.urlparse(text)
    parts = [urllib.parse.unquote(item) for item in parsed.path.strip("/").split("/") if item]
    # 形如 /{user}/{id}/raw/{revision}/{file} 时，第二个路径段才是 gist id；
    # /raw/ 后面的 revision 也是十六进制，不能从后往前扫。
    candidates: List[str] = []
    if len(parts) >= 2:
        candidates.append(parts[1])
    if parts:
        candidates.append(parts[0])
    for part in candidates:
        candidate = part[:-5] if part.lower().endswith(".json") else part
        # git 克隆链接形如 /{user}/{id}.git，与 .json 一样是后缀噪声，必须剥掉
        if candidate.lower().endswith(".git"):
            candidate = candidate[:-4]
        if _GIST_ID_PATTERN.fullmatch(candidate):
            return candidate.lower()
    raise ValueError("Gist 链接里没有找到 gist id")


def _open_json_url(url: str, *, accept: str, timeout: int, error_label: str) -> Dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _INSTALLER_USER_AGENT, "Accept": accept},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise ValueError(f"{error_label}不存在或不可访问") from exc
        raise ValueError(f"{error_label}获取失败: HTTP {exc.code}") from exc
    except Exception as exc:
        raise ValueError(f"{error_label}获取失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{error_label}返回格式不正确")
    return payload


def _download_bytes(url: str, *, limit: int, error_label: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _INSTALLER_USER_AGENT, "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            data = response.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"{error_label}获取失败: HTTP {exc.code}") from exc
    except Exception as exc:
        raise ValueError(f"{error_label}获取失败: {exc}") from exc
    if len(data) > limit:
        raise ValueError(f"{error_label}超过单个文件体积上限")
    return data


def _fetch_gist_document(gist_id: str) -> Dict[str, Any]:
    api_url = f"https://api.github.com/gists/{urllib.parse.quote(gist_id, safe='')}"
    return _open_json_url(api_url, accept=_GIST_API_ACCEPT, timeout=20, error_label="Gist ")


def _write_gist_files(document: Dict[str, Any], target_dir: Path) -> List[str]:
    """把 gist 文件平铺写入目录（gist 没有目录结构，文件名只取 basename）。"""
    files = document.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Gist 里没有文件")
    target_dir.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    total_bytes = 0
    for raw_name, entry in files.items():
        name = Path(_safe_member_name(str(raw_name or "").strip())).name
        if not name:
            continue
        data = b""
        if isinstance(entry, dict):
            if not entry.get("truncated") and isinstance(entry.get("content"), str):
                data = str(entry.get("content") or "").encode("utf-8")
            elif str(entry.get("raw_url") or "").strip():
                data = _download_bytes(
                    str(entry.get("raw_url") or "").strip(),
                    limit=_GIST_FILE_MAX_BYTES,
                    error_label=f"Gist 文件 {name} ",
                )
        if len(data) > _GIST_FILE_MAX_BYTES:
            raise ValueError(f"Gist 文件 {name} 超过单个文件体积上限")
        if not data:
            continue
        total_bytes += len(data)
        if total_bytes > _GIST_TOTAL_MAX_BYTES:
            raise ValueError("Gist 扩展包体积超过上限")
        (target_dir / name).write_bytes(data)
        written.append(name)
    if not written:
        raise ValueError("Gist 中没有可写入的扩展文件")
    return written


def _unpack_gist_bundle(work_dir: Path, temp_dir: Path) -> Path:
    manifest = work_dir / "ultimate-plugin.json"
    if not manifest.is_file():
        raise ValueError("Gist 压缩包缺少 ultimate-plugin.json")
    outer = json.loads(manifest.read_text(encoding="utf-8"))
    try:
        data = base64.b64decode(b"".join((work_dir / _GIST_BUNDLE).read_bytes().split()), validate=True)
    except binascii.Error as exc:
        raise ValueError("Gist 扩展包 Base64 无效") from exc
    if not isinstance(outer, dict) or outer.pop("bundle_sha256", "") != hashlib.sha256(data).hexdigest():
        raise ValueError("Gist 扩展包校验失败，请检查是否完整")
    archive = temp_dir / "bundle.zip"
    archive.write_bytes(data)
    extracted = temp_dir / "unpacked"
    try:
        _safe_extract(archive, extracted, gist_bundle=True)
    except (zipfile.BadZipFile, NotImplementedError) as exc:
        raise ValueError("Gist 扩展包 ZIP 无效") from exc
    inner = extracted / "ultimate-plugin.json"
    if not inner.is_file() or json.loads(inner.read_text(encoding="utf-8")) != outer:
        raise ValueError("Gist 内外扩展清单不一致")
    if not isinstance(outer.get("plugin"), dict):
        raise ValueError("Gist 扩展包插件清单无效")
    entry = str(outer["plugin"].get("entrypoint") or "")
    module, _, name = entry.partition(":")
    path = (extracted / module).resolve()
    if not name or extracted not in path.parents or not path.is_file():
        raise ValueError("Gist 扩展包缺少有效入口文件")
    return extracted


def install_extension_from_gist(url: str, *, expected_id: str = "", require_bundle: bool = False) -> Dict[str, Any]:
    """从 GitHub Gist（含 Secret Gist）安装扩展。匿名读取，不需要 token。"""
    gist_id = _parse_gist_url(url)
    document = _fetch_gist_document(gist_id)
    if document.get("truncated"):
        raise ValueError("Gist 文件列表不完整")
    root = _install_root(create=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".gist-", dir=str(root))).resolve()
    try:
        work_dir = temp_dir / "extension"
        written = _write_gist_files(document, work_dir)
        manifest = work_dir / "ultimate-plugin.json"
        if _GIST_BUNDLE in written:
            work_dir = _unpack_gist_bundle(work_dir, temp_dir)
        elif require_bundle or _GIST_BUNDLE in document["files"]:
            raise ValueError("Gist 缺少扩展压缩包")
        elif manifest.is_file() and "bundle_sha256" in json.loads(manifest.read_text(encoding="utf-8")):
            raise ValueError("Gist 缺少扩展压缩包")
        source = {
            "type": "gist",
            "url": str(url or "").strip(),
            "gist_id": gist_id,
            "files": written,
            "secret": not bool(document.get("public", False)),
        }
        return _install_extension_from_directory(work_dir, expected_id=expected_id, source=source)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _plugin_id(payload: Dict[str, Any]) -> str:
    return str((dict(payload.get("plugin") or {})).get("id") or "").strip()


def _safe_dir_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip()).strip("._-")
    return name or "plugin"


def _config_path() -> Path:
    from core.constants import THIRD_PARTY_CONFIG_PATH

    return Path(THIRD_PARTY_CONFIG_PATH).expanduser().resolve()


def _load_config_document(*, strict: bool = False) -> Dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return {"default_adapter": "", "adapters": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("第三方配置格式错误")
        return payload
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError("无法读取第三方配置，已取消扩展安装") from exc
        return {"default_adapter": "", "adapters": {}}


def _save_config_document(payload: Dict[str, Any]) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _load_extension_sources() -> Dict[str, Dict[str, Any]]:
    sources = (_load_config_document().get("extension_sources") or {})
    if not isinstance(sources, dict):
        return {}
    return {
        str(plugin_id or "").strip(): dict(source or {})
        for plugin_id, source in sources.items()
        if str(plugin_id or "").strip() and isinstance(source, dict)
    }


def _save_extension_source(plugin_id: str, source: Dict[str, Any]) -> None:
    normalized_plugin_id = str(plugin_id or "").strip()
    if not normalized_plugin_id:
        return
    payload = _load_config_document(strict=True)
    sources = payload.get("extension_sources")
    if not isinstance(sources, dict):
        sources = {}
        payload["extension_sources"] = sources
    sources[normalized_plugin_id] = dict(source or {})
    _save_config_document(payload)


def _package_roots(extract_dir: Path) -> List[Path]:
    children = [item for item in extract_dir.iterdir() if item.name != "__MACOSX"]
    if len(children) == 1 and children[0].is_dir():
        return [extract_dir, children[0]]
    return [extract_dir]


def _select_manifest(extract_dir: Path, manifests: List[Path]) -> Path:
    for root in _package_roots(extract_dir):
        manifest_path = root / "ultimate-plugin.json"
        if manifest_path in manifests:
            return manifest_path
    if len(manifests) == 1:
        return manifests[0]
    paths = ", ".join(str(path.relative_to(extract_dir)).replace("\\", "/") for path in manifests)
    raise ValueError("扩展包必须明确一个根 ultimate-plugin.json；发现多个: " + paths)


def _disable_nested_manifests(source_dir: Path, manifest_path: Path) -> List[str]:
    ignored: List[str] = []
    for nested_manifest in sorted(source_dir.rglob("ultimate-plugin.json")):
        if nested_manifest == manifest_path:
            continue
        ignored.append(str(nested_manifest.relative_to(source_dir)).replace("\\", "/"))
        nested_manifest.unlink()
    return ignored


def list_extensions() -> Dict[str, Any]:
    root = _install_root(create=False)
    installed: List[Dict[str, Any]] = []
    sources = _load_extension_sources()
    installed_ids = set()
    if not root.is_dir():
        return {
            "install_root": str(root),
            "installed": installed,
            "saved_sources": [
                {"plugin_id": plugin_id, **source, "installed": False}
                for plugin_id, source in sorted(sources.items())
            ],
            "requires_restart": True,
        }
    for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir():
            continue
        manifest_path = next(iter(sorted(child.rglob("ultimate-plugin.json"))), None)
        if manifest_path is None:
            continue
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        plugin = dict(payload.get("plugin") or {})
        plugin_id = str(plugin.get("id") or "").strip()
        if plugin_id:
            installed_ids.add(plugin_id)
        installed.append(
            {
                "plugin_id": plugin_id,
                "name": str(plugin.get("name") or plugin.get("id") or child.name).strip(),
                "version": str(plugin.get("version") or "").strip(),
                "directory": child.name,
                "source": sources.get(plugin_id) or {},
            }
        )
    return {
        "install_root": str(root),
        "installed": installed,
        "saved_sources": [
            {"plugin_id": plugin_id, **source, "installed": plugin_id in installed_ids}
            for plugin_id, source in sorted(sources.items())
        ],
        "requires_restart": True,
    }


def _install_extension_from_directory(source_root: Path, *, expected_id: str = "", source=None) -> Dict[str, Any]:
    """把已解包/已落盘的目录安装成扩展（zip、GitHub 仓库、Gist 共用同一套校验）。"""
    root = _install_root(create=True)
    source_root = Path(source_root)
    manifests = sorted(source_root.rglob("ultimate-plugin.json"))
    if not manifests:
        raise ValueError("扩展包缺少 ultimate-plugin.json")
    manifest_path = _select_manifest(source_root, manifests)
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    plugin_id = _plugin_id(payload)
    if not plugin_id:
        raise ValueError("扩展 manifest 缺少 plugin.id")
    if expected_id and plugin_id != expected_id:
        raise ValueError(f"更新扩展 ID 不匹配: 预期 {expected_id}，实际 {plugin_id}")
    _validate_platform(payload)
    _validate_dependency_pool(payload)

    source_dir = manifest_path.parent.resolve()
    ignored_manifests = _disable_nested_manifests(source_dir, manifest_path)
    target_dir = root / _safe_dir_name(plugin_id)
    with _INSTALL_LOCK:
        _replace_extension(source_dir, target_dir, source_root.parent / "previous", plugin_id, source)
    return {
        **({"source": source} if source else {}),
        "plugin_id": plugin_id,
        "directory": target_dir.name,
        "ignored_manifests": ignored_manifests,
        "requires_restart": True,
        "message": "扩展更新成功，重启后生效" if expected_id else "扩展安装成功，重启后生效",
    }


def _replace_extension(source_dir: Path, target_dir: Path, backup: Path, plugin_id: str, source) -> None:
    if target_dir.resolve() != target_dir:
        raise ValueError("扩展安装目录越界")
    # All staging directories live on the install volume. Keep the previous
    # version until both the code and the saved update source are committed.
    if target_dir.exists():
        old_manifest = target_dir / "ultimate-plugin.json"
        if old_manifest.is_file() and _plugin_id(json.loads(old_manifest.read_text(encoding="utf-8"))) != plugin_id:
            raise ValueError("扩展安装目录已被其他插件占用")
        target_dir.rename(backup)
    installed = False
    try:
        source_dir.rename(target_dir)
        installed = True
        if source:
            _save_extension_source(plugin_id, source)
    except Exception:
        if installed:
            target_dir.rename(source_dir)
        if backup.exists():
            backup.rename(target_dir)
        raise


def _install_extension_zip_path(zip_path: Path, *, expected_id: str = "", source=None) -> Dict[str, Any]:
    root = _install_root(create=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".install-", dir=str(root))).resolve()
    try:
        extract_dir = temp_dir / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract(zip_path, extract_dir)
        return _install_extension_from_directory(extract_dir, expected_id=expected_id, source=source)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def install_extension_zip(file_storage) -> Dict[str, Any]:
    filename = str(getattr(file_storage, "filename", "") or "").strip()
    if not filename.lower().endswith(".zip"):
        raise ValueError("只支持安装 .zip 扩展包")

    root = _install_root(create=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".upload-", dir=str(root))).resolve()
    try:
        zip_path = temp_dir / "package.zip"
        file_storage.save(str(zip_path))
        return _install_extension_zip_path(zip_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def install_extension_from_github(url: str, *, expected_id: str = "") -> Dict[str, Any]:
    # Gist 链接复用同一入口：前端与 /extensions/install-github 接口无需区分来源
    if _is_gist_url(url):
        return install_extension_from_gist(url, expected_id=expected_id)
    owner, repo, ref = _parse_github_repo_url(url)
    resolved_ref = ref or _resolve_github_default_branch(owner, repo)
    archive_url = f"https://codeload.github.com/{owner}/{repo}/zip/{urllib.parse.quote(resolved_ref, safe='/')}"
    root = _install_root(create=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".github-", dir=str(root))).resolve()
    try:
        zip_path = temp_dir / "repo.zip"
        _download_url_to_file(archive_url, zip_path)
        source = {
            "type": "github",
            "url": str(url or "").strip(),
            "owner": owner,
            "repo": repo,
            "ref": resolved_ref,
        }
        return _install_extension_zip_path(zip_path, expected_id=expected_id, source=source)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def reinstall_saved_extension(plugin_id: str) -> Dict[str, Any]:
    normalized_plugin_id = str(plugin_id or "").strip()
    source = _load_extension_sources().get(normalized_plugin_id) or {}
    url = str(source.get("url") or "").strip()
    source_type = str(source.get("type") or "").strip().lower()
    if source_type == "gist" or _is_gist_url(url):
        if not url:
            raise ValueError("该扩展没有已保存的 Gist 安装链接")
        return install_extension_from_gist(
            url, expected_id=normalized_plugin_id, require_bundle=_GIST_BUNDLE in (source.get("files") or [])
        )
    if source_type != "github" or not url:
        raise ValueError("该扩展没有已保存的 GitHub 安装链接")
    return install_extension_from_github(url, expected_id=normalized_plugin_id)


def delete_extension(plugin_id: str) -> Dict[str, Any]:
    normalized_plugin_id = str(plugin_id or "").strip()
    if not normalized_plugin_id:
        raise ValueError("缺少扩展 plugin_id")
    root = _install_root(create=True)
    target_dir = (root / _safe_dir_name(normalized_plugin_id)).resolve()
    if root not in target_dir.parents:
        raise ValueError("扩展安装目录越界")
    with _INSTALL_LOCK:
        if target_dir.exists():
            shutil.rmtree(target_dir)
    return {
        "plugin_id": normalized_plugin_id,
        "deleted": True,
        "requires_restart": True,
        "message": "扩展代码已删除，配置已保留，重启后生效",
    }
