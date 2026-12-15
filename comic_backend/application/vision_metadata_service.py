from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from core.enums import ContentType
from core.runtime_profile import is_mobile_core_profile
from core.storage_layout import get_meta_dir
from domain.comic import ComicRepository
from domain.config import ConfigRepository
from domain.config.entity import VisionConfig, masked_vision_config_payload
from domain.tag import TagRepository
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.repositories import (
    ComicJsonRepository,
    ConfigJsonRepository,
    TagJsonRepository,
)
from infrastructure.vision import (
    VisionClientError,
    call_vision_model_ex,
    fetch_model_ids,
)
from application.vision_providers import list_vision_providers

DRAFT_FILE_NAME = "semantic_vision_drafts.json"
FAILURE_FILE_NAME = "semantic_vision_failures.json"
CONTEXT_FILE_RELATIVE = os.path.join("prompts", "semantic_vision_context.md")
CONTEXT_TEXT_LIMIT = 120_000  # 上下文文件上限，避免误把超大文件塞进请求

DEFAULT_PROMPT = """你是一个成人漫画图书馆的编目助手。下面依次给你一本书的封面、目录页与均匀抽取的内页。
请只输出一个 JSON 对象，不要任何解释、不要 Markdown 代码块，格式如下：
{
  "title": "书名（尽量用作品原名，保留作者与社团信息）",
  "vibe": "整本的气质梗概，80~150 字。写整体的调性、题材走向、人物关系与情节特点，不要罗列篇名",
  "catalog": "收录速览：把目录里的篇名按顺序写成一段，用中文分号分隔，每篇可跟半句内容提示",
  "tags": [
    {"name": "标签名（中文，优先用业界通用说法）", "kind": "人物|关系|场景|玩法|题材"}
  ]
}
要求：
1. vibe 写给检索用的语义向量看，catalog 写给关键词搜索看，两者不要互相重复。
2. tags 给 20~40 个，覆盖人物、关系、场景、玩法、题材；同一概念只出现一次。
3. 看不清的篇名不要编造，可以省略。"""

_TAG_NAME_LIMIT = 40
BATCH_DELAY_SECONDS = 0.8

ERROR_TYPE_LABELS = {
    "empty_response": "模型没有返回内容",
    "no_json": "输出里没有 JSON 对象",
    "invalid_json": "JSON 格式错误",
    "not_json_object": "JSON 顶层不是对象",
    "empty_payload": "JSON 缺少可用字段",
    "model_blocked": "模型拒绝生成",
    "no_images": "没有可读取的图片页",
    "comic_missing": "漫画不存在",
    "api_error": "模型接口错误",
    "network_error": "请求模型失败",
    "image_read_error": "读取图片失败",
    "invalid_response": "模型接口返回异常",
    "unknown": "识图失败",
}


class VisionDraftParseError(ValueError):
    """AI 输出无法解析时保留原始返回，供失败卡片直接展示。"""

    def __init__(self, message: str, *, error_type: str = "unknown", raw_output: str = "") -> None:
        super().__init__(message)
        self.error_type = str(error_type or "unknown")
        self.raw_output = str(raw_output or "")


def classify_vision_error(error: Any) -> str:
    """把不同来源的错误归类，供失败卡片显示更细的失败类型。"""
    if isinstance(error, VisionDraftParseError) and getattr(error, "error_type", ""):
        return str(error.error_type)
    message = str(error or "").strip()
    if not message:
        return "unknown"
    if "没有返回内容" in message:
        return "empty_response"
    if "没有任何可用字段" in message:
        return "empty_payload"
    if "没有 JSON 对象" in message:
        return "no_json"
    if "不是 JSON 对象" in message:
        return "not_json_object"
    if "JSON 格式无效" in message or "JSONDecodeError" in message or "Expecting" in message:
        return "invalid_json"
    if "模型未生成描述" in message or "内容受限" in message:
        return "model_blocked"
    if "没有找到可读取的图片页" in message or "没有可发送的图片" in message:
        return "no_images"
    if "漫画不存在" in message:
        return "comic_missing"
    if "读取图片失败" in message:
        return "image_read_error"
    if "接口返回" in message or "choices" in message:
        return "api_error" if "接口返回 " in message else "invalid_response"
    if "请求失败" in message:
        return "network_error"
    return "unknown"


def _error_label(error_type: str) -> str:
    return ERROR_TYPE_LABELS.get(str(error_type or ""), ERROR_TYPE_LABELS["unknown"])


def _write_json_atomic(path: str, payload: Any) -> None:
    """原子写 JSON：先写同目录临时文件，再替换目标，避免并发读/异常退出读到半截文件。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=f".{os.path.basename(path)}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = fp.name
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp_path, path)
                tmp_path = ""
                break
            except PermissionError:
                if attempt >= 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def sample_page_indexes(
    total_pages: int,
    *,
    max_gap: int = 8,
    max_images: int = 48,
    target_samples: int = 12,
) -> List[int]:
    """按「页数越多间隔越大、间隔不超过 max_gap」的规则抽样（返回 0 基下标）。"""
    total = int(total_pages or 0)
    if total <= 0:
        return []
    gap_limit = max(1, min(8, int(max_gap or 8)))
    target = max(1, int(target_samples or 12))
    gap = max(1, min(gap_limit, math.ceil(total / target)))
    while gap < total and math.ceil(total / gap) > max(1, int(max_images or 48)):
        gap += 1
    return list(range(0, total, gap))


def parse_draft_text(text: str) -> Dict[str, Any]:
    """从模型输出里抠出 JSON（容忍 ```json 包裹与前后废话）。

    解析失败时保留完整原始输出：失败卡片会直接展示，方便定位是模型返回了
    自然语言、半截 JSON，还是 JSON 结构不符合约定。
    """
    raw_original = str(text or "")
    raw = raw_original.strip()
    if not raw:
        raise VisionDraftParseError("模型没有返回内容", error_type="empty_response", raw_output="")
    fenced = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fenced:
        raw = fenced.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise VisionDraftParseError("模型返回里没有 JSON 对象", error_type="no_json", raw_output=raw_original)
    try:
        payload = json.loads(raw[start:end + 1])
    except json.JSONDecodeError as exc:
        raise VisionDraftParseError(
            f"模型返回的 JSON 格式无效：{exc.msg}（第 {exc.lineno} 行第 {exc.colno} 列）",
            error_type="invalid_json",
            raw_output=raw_original,
        ) from exc
    if not isinstance(payload, dict):
        raise VisionDraftParseError("模型返回的不是 JSON 对象", error_type="not_json_object", raw_output=raw_original)
    if payload.get("blocked"):
        raise VisionDraftParseError(
            f"模型未生成描述：{payload.get('reason') or '内容受限'}",
            error_type="model_blocked",
            raw_output=raw_original,
        )

    tags: List[Dict[str, str]] = []
    seen = set()
    for item in payload.get("tags") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            kind = str(item.get("kind") or "题材").strip() or "题材"
        else:
            name, kind = str(item or "").strip(), "题材"
        if not name or name in seen:
            continue
        seen.add(name)
        tags.append({"name": name, "kind": kind})
        if len(tags) >= _TAG_NAME_LIMIT:
            break

    result = {
        "title": str(payload.get("title") or "").strip(),
        "vibe": str(payload.get("vibe") or "").strip(),
        "catalog": str(payload.get("catalog") or "").strip(),
        "tags": tags,
    }
    if not any((result["title"], result["vibe"], result["catalog"], result["tags"])):
        raise VisionDraftParseError(
            "模型返回的 JSON 没有任何可用字段",
            error_type="empty_payload",
            raw_output=raw_original,
        )
    return result


class VisionMetadataService:
    """识图补全：读封面/目录页 → 调多模态模型 → 产出 vibe/catalog/tags 草稿 → 人工确认后写回。"""

    def __init__(
        self,
        config_repo: Optional[ConfigRepository] = None,
        comic_repo: Optional[ComicRepository] = None,
        tag_repo: Optional[TagRepository] = None,
    ) -> None:
        self._config_repo = config_repo or ConfigJsonRepository()
        self._comic_repo = comic_repo or ComicJsonRepository()
        self._tag_repo = tag_repo or TagJsonRepository()
        self._lock = threading.RLock()
        self._running: Dict[str, Dict[str, Any]] = {}
        self._batch_stop = threading.Event()
        self._batch_state: Dict[str, Any] = {
            "running": False,
            "total": 0,
            "done": 0,
            "failed": 0,
            "current": "",
            "started_at": "",
            "finished_at": "",
            "error": "",
            "items": [],
        }

    # ---------- 配置 ----------
    def get_config(self) -> VisionConfig:
        try:
            return self._config_repo.get().vision_config or VisionConfig()
        except Exception:
            return VisionConfig()

    # ---------- 识图常用配置 ----------
    @staticmethod
    def _masked_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
        raw_config = profile.get("config") if isinstance(profile.get("config"), dict) else {}
        return {
            "id": str(profile.get("id") or ""),
            "name": str(profile.get("name") or ""),
            "config": masked_vision_config_payload(raw_config),
        }

    def _profiles_payload(self, config: Any, *, include_current: bool = False) -> Dict[str, Any]:
        profiles = list(getattr(config, "vision_profiles", []) or [])
        active_id = str(getattr(config, "vision_profile_id", "") or "")
        if active_id and not any(str(profile.get("id") or "") == active_id for profile in profiles):
            active_id = ""
        payload: Dict[str, Any] = {
            "profiles": [self._masked_profile(profile) for profile in profiles],
            "active_profile_id": active_id,
        }
        if include_current:
            current = getattr(config, "vision_config", None) or VisionConfig()
            payload["vision_config"] = masked_vision_config_payload(current.to_dict())
        return payload

    def list_vision_profiles(self) -> Dict[str, Any]:
        config = self._config_repo.get()
        return self._profiles_payload(config, include_current=True)

    def save_vision_profile(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = dict(payload or {})
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("缺少常用配置名称")
        if len(name) > 80:
            raise ValueError("常用配置名称不能超过 80 个字符")
        profile_id = str(data.get("id") or "").strip()
        incoming = data.get("config")
        if not isinstance(incoming, dict):
            incoming = {
                key: value
                for key, value in data.items()
                if key not in {"id", "name", "config"}
            }
        incoming = dict(incoming or {})

        with self._lock:
            config = self._config_repo.get()
            profiles = [
                dict(profile)
                for profile in (getattr(config, "vision_profiles", []) or [])
                if isinstance(profile, dict)
            ]
            existing_index = -1
            if profile_id:
                existing_index = next(
                    (
                        index
                        for index, profile in enumerate(profiles)
                        if str(profile.get("id") or "") == profile_id
                    ),
                    -1,
                )
                if existing_index < 0:
                    raise ValueError("常用配置不存在")
            for index, profile in enumerate(profiles):
                if index == existing_index:
                    continue
                if str(profile.get("name") or "").strip().lower() == name.lower():
                    raise ValueError("已存在同名常用配置")

            existing = profiles[existing_index] if existing_index >= 0 else None
            if existing is not None:
                base = VisionConfig.from_dict(existing.get("config") or {})
            else:
                current = getattr(config, "vision_config", None) or VisionConfig()
                base = VisionConfig.from_dict(current.to_dict())

            fallback_key = base.api_key
            incoming_key = str(incoming.get("api_key") or "").strip()
            if not incoming_key or "*" in incoming_key:
                incoming["api_key"] = fallback_key
            if not base.update(**incoming):
                raise ValueError("常用配置参数验证失败")

            profile = {
                "id": profile_id or uuid.uuid4().hex[:12],
                "name": name,
                "config": base.to_dict(),
            }
            if existing_index >= 0:
                profiles[existing_index] = profile
            else:
                profiles.append(profile)
            config.vision_profiles = profiles
            config.vision_profile_id = profile["id"]
            config.vision_config = base
            if not self._config_repo.save(config):
                raise ValueError("保存常用配置失败")
            return self._profiles_payload(config, include_current=True)

    def activate_vision_profile(self, profile_id: str) -> Dict[str, Any]:
        profile_id = str(profile_id or "").strip()
        if not profile_id:
            raise ValueError("缺少常用配置 ID")
        with self._lock:
            config = self._config_repo.get()
            profiles = list(getattr(config, "vision_profiles", []) or [])
            profile = next(
                (item for item in profiles if str(item.get("id") or "") == profile_id),
                None,
            )
            if profile is None:
                raise ValueError("常用配置不存在")
            config.vision_config = VisionConfig.from_dict(profile.get("config") or {})
            config.vision_profile_id = profile_id
            if not self._config_repo.save(config):
                raise ValueError("切换常用配置失败")
            return self._profiles_payload(config, include_current=True)

    def delete_vision_profile(self, profile_id: str) -> Dict[str, Any]:
        profile_id = str(profile_id or "").strip()
        if not profile_id:
            raise ValueError("缺少常用配置 ID")
        with self._lock:
            config = self._config_repo.get()
            profiles = list(getattr(config, "vision_profiles", []) or [])
            remaining = [
                item for item in profiles if str(item.get("id") or "") != profile_id
            ]
            if len(remaining) == len(profiles):
                raise ValueError("常用配置不存在")
            config.vision_profiles = remaining
            if str(getattr(config, "vision_profile_id", "") or "") == profile_id:
                config.vision_profile_id = ""
            if not self._config_repo.save(config):
                raise ValueError("删除常用配置失败")
            return self._profiles_payload(config, include_current=True)

    @staticmethod
    def default_context_path() -> str:
        """项目内置的识图上下文文件（prompts/semantic_vision_context.md）。"""
        bases: List[str] = []
        try:
            import sys

            meipass = getattr(sys, "_MEIPASS", "") or ""
            if meipass:
                bases.append(str(meipass))  # PyInstaller onefile 解包目录
            from core.config_paths import BACKEND_ROOT, PROJECT_ROOT

            bases.extend([BACKEND_ROOT, os.path.join(PROJECT_ROOT, "comic_backend"), PROJECT_ROOT])
        except Exception:
            pass
        bases.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
        for base in bases:
            candidate = os.path.join(base, CONTEXT_FILE_RELATIVE)
            if os.path.exists(candidate):
                return os.path.abspath(candidate)
        return os.path.abspath(os.path.join(bases[-1], CONTEXT_FILE_RELATIVE))

    def resolve_context_file(self, config: Optional[VisionConfig] = None) -> str:
        config = config or self.get_config()
        custom = str(getattr(config, "prompt_file", "") or "").strip()
        return os.path.abspath(os.path.expanduser(custom)) if custom else self.default_context_path()

    def load_context_text(self, config: Optional[VisionConfig] = None) -> Dict[str, Any]:
        """读取要随识图请求一起发给模型的上下文文件。"""
        config = config or self.get_config()
        path = self.resolve_context_file(config)
        enabled = bool(getattr(config, "context_enabled", True))
        info = {"enabled": enabled, "path": path, "exists": os.path.exists(path), "chars": 0, "error": ""}
        if not enabled:
            return {**info, "text": ""}
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fp:
                text = fp.read(CONTEXT_TEXT_LIMIT)
            info["chars"] = len(text)
            return {**info, "text": text}
        except OSError as exc:
            info["error"] = str(exc)
            return {**info, "text": ""}

    @staticmethod
    def platform_supported() -> bool:
        return not is_mobile_core_profile()

    # ---------- 模型列表 ----------
    def fetch_models(self, base_url: str = "", api_key: str = "") -> Dict[str, Any]:
        """用当前（或临时传入的）Key 拉取服务商模型列表；失败时退回预设模型名。"""
        config = self.get_config()
        url = str(base_url or config.base_url or "").strip()
        key = str(api_key or "").strip()
        if not key or "*" in key:
            key = str(config.api_key or "").strip()

        preset = next(
            (item for item in list_vision_providers() if item["base_url"].rstrip("/") == url.rstrip("/")),
            None,
        )
        preset_models = list((preset or {}).get("models") or [])
        payload: Dict[str, Any] = {
            "base_url": url,
            "models": preset_models,
            "preset_models": preset_models,
            "live": False,
            "error": "",
        }
        if not url or not key:
            payload["error"] = "缺少 Base URL 或 API Key"
            return payload

        try:
            models = fetch_model_ids(base_url=url, api_key=key)
        except VisionClientError as exc:
            payload["error"] = str(exc)
            return payload

        if models:
            payload["models"] = models
            payload["live"] = True
        else:
            payload["error"] = "接口返回的模型列表为空"
        return payload

    def status(self) -> Dict[str, Any]:
        config = self.get_config()
        drafts = self._read_drafts()
        context = self.load_context_text(config)
        return {
            "supported": self.platform_supported(),
            "configured": config.ready,
            "model": config.model,
            "base_url": config.base_url,
            "max_gap": config.max_gap,
            "max_images": config.max_images,
            "draft_count": len(drafts),
            "failure_count": len(self._read_failures()),
            "running": [comic_id for comic_id, state in self._running.items() if state.get("running")],
            "context": {
                "enabled": context["enabled"],
                "path": context["path"],
                "exists": context["exists"],
                "chars": context["chars"],
                "error": context["error"],
            },
            "providers": list_vision_providers(),
        }

    # ---------- 草稿存储 ----------
    def _draft_path(self) -> str:
        meta_dir = get_meta_dir()
        os.makedirs(meta_dir, exist_ok=True)
        return os.path.join(meta_dir, DRAFT_FILE_NAME)

    def _read_drafts(self) -> Dict[str, Dict[str, Any]]:
        path = self._draft_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            return payload if isinstance(payload, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_drafts(self, drafts: Dict[str, Dict[str, Any]]) -> None:
        _write_json_atomic(self._draft_path(), drafts)

    def _tag_map(self) -> Dict[str, Any]:
        try:
            tags = self._tag_repo.get_all(ContentType.COMIC) or []
        except Exception as exc:
            error_logger.warning(f"读取漫画标签词表失败: {exc}")
            tags = []
        return {str(getattr(tag, "id", "")): tag for tag in tags if getattr(tag, "id", "")}

    def _existing_tag_payloads(self, comic: Any, tag_map: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        tag_map = tag_map if tag_map is not None else self._tag_map()
        payloads: List[Dict[str, Any]] = []
        for tag_id in getattr(comic, "tag_ids", []) or []:
            tag = tag_map.get(str(tag_id))
            if tag is None:
                continue
            payloads.append({
                "id": str(getattr(tag, "id", "") or ""),
                "name": str(getattr(tag, "name", "") or ""),
                "kind": str(getattr(tag, "kind", "") or ""),
            })
        return payloads

    def _enrich_draft(self, draft: Dict[str, Any], comic: Any, tag_map: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(draft or {})
        payload["existing_tags"] = self._existing_tag_payloads(comic, tag_map) if comic is not None else []
        payload["comic_exists"] = comic is not None
        if comic is not None:
            payload["current_title"] = str(getattr(comic, "title", "") or payload.get("current_title") or "")
            payload["cover_path"] = str(getattr(comic, "cover_path", "") or "")
            payload["existing_vibe"] = str(getattr(comic, "vibe", "") or "")
            payload["existing_catalog"] = str(getattr(comic, "catalog", "") or "")
        return payload

    def _load_draft_comics(self, comic_ids: Sequence[str]) -> Dict[str, Any]:
        ids = [str(item) for item in comic_ids if str(item or "").strip()]
        if not ids:
            return {}
        comics: Dict[str, Any] = {}
        if hasattr(self._comic_repo, "get_many_by_ids"):
            try:
                for comic in self._comic_repo.get_many_by_ids(ids) or []:
                    comic_id = str(getattr(comic, "id", "") or "")
                    if comic_id:
                        comics[comic_id] = comic
            except Exception as exc:
                error_logger.warning(f"批量读取识图草稿对应漫画失败: {exc}")
        for comic_id in ids:
            if comic_id in comics:
                continue
            try:
                comic = self._comic_repo.get_by_id(comic_id)
            except Exception:
                comic = None
            if comic is not None:
                comics[comic_id] = comic
        return comics

    def list_drafts(self, *, enrich: bool = False) -> List[Dict[str, Any]]:
        drafts = self._read_drafts()
        items = list(drafts.values())
        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        if not enrich or not items:
            return items
        comics = self._load_draft_comics([str(item.get("comic_id") or "") for item in items])
        tag_map = self._tag_map()
        return [
            self._enrich_draft(item, comics.get(str(item.get("comic_id") or "")), tag_map)
            for item in items
        ]

    def get_draft(self, comic_id: str, *, enrich: bool = False) -> Optional[Dict[str, Any]]:
        draft = self._read_drafts().get(str(comic_id))
        if draft is None or not enrich:
            return draft
        comic = None
        try:
            comic = self._comic_repo.get_by_id(str(comic_id))
        except Exception:
            comic = None
        return self._enrich_draft(draft, comic, self._tag_map())

    def delete_draft(self, comic_id: str) -> bool:
        with self._lock:
            drafts = self._read_drafts()
            if str(comic_id) not in drafts:
                return False
            drafts.pop(str(comic_id), None)
            self._write_drafts(drafts)
            return True

    # ---------- 失败记录 ----------
    def _failure_path(self) -> str:
        meta_dir = get_meta_dir()
        os.makedirs(meta_dir, exist_ok=True)
        return os.path.join(meta_dir, FAILURE_FILE_NAME)

    def _read_failures(self) -> Dict[str, Dict[str, Any]]:
        path = self._failure_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as fp:
                payload = json.load(fp)
            return payload if isinstance(payload, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_failures(self, payload: Dict[str, Dict[str, Any]]) -> None:
        try:
            _write_json_atomic(self._failure_path(), payload)
        except OSError as exc:
            error_logger.warning(f"写入识图失败记录失败: {exc}")

    def record_failure(
        self,
        comic_id: str,
        error: str,
        *,
        error_type: str = "",
        raw_output: str = "",
    ) -> None:
        comic_id = str(comic_id or "").strip()
        if not comic_id:
            return
        title = comic_id
        cover_path = ""
        try:
            comic = self._comic_repo.get_by_id(comic_id)
            if comic is not None:
                title = str(comic.title or comic_id)
                cover_path = str(getattr(comic, "cover_path", "") or "")
        except Exception:
            pass
        error_text = str(error or "未知错误")
        resolved_type = str(error_type or "").strip() or classify_vision_error(error_text)
        with self._lock:
            failures = self._read_failures()
            failures[comic_id] = {
                "comic_id": comic_id,
                "title": title,
                "cover_path": cover_path,
                "error": error_text,
                "error_type": resolved_type,
                "error_label": _error_label(resolved_type),
                "raw_output": str(raw_output or ""),
                "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._write_failures(failures)

    def clear_failure(self, comic_id: str) -> bool:
        with self._lock:
            failures = self._read_failures()
            if str(comic_id) not in failures:
                return False
            failures.pop(str(comic_id), None)
            self._write_failures(failures)
            return True

    def list_failures(self, *, enrich: bool = False) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for raw in self._read_failures().values():
            item = dict(raw or {})
            if not item.get("error_type"):
                item["error_type"] = classify_vision_error(item.get("error"))
            if not item.get("error_label"):
                item["error_label"] = _error_label(item["error_type"])
            items.append(item)
        items.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
        if not enrich or not items:
            return items
        comics = self._load_draft_comics([str(item.get("comic_id") or "") for item in items])
        for item in items:
            comic = comics.get(str(item.get("comic_id") or ""))
            item["comic_exists"] = comic is not None
            if comic is not None:
                item["title"] = str(getattr(comic, "title", "") or item.get("title") or "")
                item["cover_path"] = str(getattr(comic, "cover_path", "") or item.get("cover_path") or "")
        return items

    # ---------- 生成草稿 ----------
    def start_draft(self, comic_id: str) -> Dict[str, Any]:
        comic_id = str(comic_id or "").strip()
        if not comic_id:
            raise ValueError("缺少 comic_id")
        if not self.platform_supported():
            raise ValueError("当前平台不支持识图补全（仅桌面端可用）")
        config = self.get_config()
        if not config.ready:
            raise ValueError("尚未配置识图模型（Base URL / API Key / 模型名）")
        if self._running.get(comic_id, {}).get("running"):
            return dict(self._running[comic_id])

        state = {"running": True, "started_at": time.time(), "error": "", "pages": []}
        self._running[comic_id] = state
        space_mode = self._current_space_mode()

        def _worker() -> None:
            if space_mode is not None:
                try:
                    from core.storage_layout import set_current_space_mode

                    set_current_space_mode(space_mode)
                except Exception:
                    pass
            try:
                draft = self._build_draft(comic_id, config, state)
                with self._lock:
                    drafts = self._read_drafts()
                    drafts[comic_id] = draft
                    self._write_drafts(drafts)
                self.clear_failure(comic_id)
                state.update({"running": False, "error": ""})
                app_logger.info(f"识图补全草稿已生成: {comic_id}")
            except Exception as exc:  # pragma: no cover - 后台线程
                error_logger.warning(f"识图补全失败: {comic_id} {exc}")
                error_type = getattr(exc, "error_type", "") or classify_vision_error(exc)
                raw_output = getattr(exc, "raw_output", "")
                state.update({"running": False, "error": str(exc)})
                self.record_failure(
                    comic_id,
                    str(exc),
                    error_type=error_type,
                    raw_output=raw_output,
                )
            finally:
                self._running.pop(comic_id, None)

        threading.Thread(target=_worker, name=f"vision-draft-{comic_id}", daemon=True).start()
        return dict(state)

    def draft_state(self, comic_id: str) -> Dict[str, Any]:
        return dict(self._running.get(str(comic_id), {}))

    # ---------- 批量补全 ----------
    def list_missing_comics(
        self,
        *,
        only_missing: bool = True,
        include_pending: bool = False,
    ) -> List[Dict[str, Any]]:
        """列出缺梗概/缺速览的漫画（默认只要 vibe 或 catalog 为空的本）。

        已有待确认草稿或失败记录的漫画默认不进入批量队列，避免批量补全自动覆盖
        这些结果；需要强制重新排队时显式传 include_pending=True。
        """
        try:
            comics = self._comic_repo.get_all() or []
        except Exception as exc:
            error_logger.warning(f"读取漫画列表失败: {exc}")
            return []

        drafts = self._read_drafts()
        failures = self._read_failures()
        items: List[Dict[str, Any]] = []
        for comic in comics:
            if getattr(comic, "is_deleted", False):
                continue
            vibe = str(getattr(comic, "vibe", "") or "").strip()
            catalog = str(getattr(comic, "catalog", "") or "").strip()
            if only_missing and vibe and catalog:
                continue
            comic_id = str(comic.id)
            has_draft = comic_id in drafts
            has_failure = comic_id in failures
            if only_missing and not include_pending and (has_draft or has_failure):
                continue
            items.append({
                "comic_id": comic_id,
                "title": str(comic.title or comic.id),
                "cover_path": str(getattr(comic, "cover_path", "") or ""),
                "total_page": int(getattr(comic, "total_units", 0) or 0),
                "has_draft": has_draft,
                "has_failure": has_failure,
                "missing_vibe": not vibe,
                "missing_catalog": not catalog,
            })
        items.sort(key=lambda item: (not item["missing_vibe"], item["total_page"]))
        return items

    def batch_state(self) -> Dict[str, Any]:
        return dict(self._batch_state)

    def stop_batch(self) -> Dict[str, Any]:
        if self._batch_state.get("running"):
            self._batch_stop.set()
            self._batch_state["error"] = "已请求停止"
        return dict(self._batch_state)

    def start_batch(
        self,
        *,
        only_missing: bool = True,
        limit: int = 0,
        comic_ids: Optional[Sequence[str]] = None,
        include_pending: bool = False,
    ) -> Dict[str, Any]:
        if not self.platform_supported():
            raise ValueError("当前平台不支持识图补全（仅桌面端可用）")
        config = self.get_config()
        if not config.ready:
            raise ValueError("尚未配置识图模型（Base URL / API Key / 模型名）")
        if self._batch_state.get("running"):
            return dict(self._batch_state)

        if comic_ids:
            wanted = {str(item).strip() for item in comic_ids if str(item).strip()}
            queue = [item for item in self.list_missing_comics(only_missing=False) if item["comic_id"] in wanted]
        else:
            queue = self.list_missing_comics(
                only_missing=only_missing,
                include_pending=include_pending,
            )
        limit = int(limit or 0)
        if limit > 0:
            queue = queue[:limit]

        self._batch_stop.clear()
        self._batch_state = {
            "running": bool(queue),
            "total": len(queue),
            "done": 0,
            "failed": 0,
            "current": "",
            "started_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "finished_at": "" if queue else datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "error": "" if queue else "没有需要补全的漫画",
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0},
            "items": [
                {
                    "comic_id": item["comic_id"],
                    "title": item["title"],
                    "cover_path": item.get("cover_path", ""),
                    "status": "queued",
                    "error": "",
                }
                for item in queue
            ],
        }
        if not queue:
            return dict(self._batch_state)

        threading.Thread(
            target=self._batch_worker,
            args=(queue, config, self._current_space_mode()),
            name="vision-batch",
            daemon=True,
        ).start()
        return dict(self._batch_state)

    @staticmethod
    def _current_space_mode():
        try:
            from core.storage_layout import get_current_space_mode

            return get_current_space_mode()
        except Exception:
            return None

    def _batch_worker(self, queue: List[Dict[str, Any]], config: VisionConfig, space_mode=None) -> None:
        if space_mode is not None:
            try:
                from core.storage_layout import set_current_space_mode

                set_current_space_mode(space_mode)
            except Exception:
                pass

        for index, entry in enumerate(queue):
            if self._batch_stop.is_set():
                for rest in queue[index:]:
                    self._mark_batch_item(rest["comic_id"], "cancelled", "")
                break
            comic_id = entry["comic_id"]
            self._batch_state["current"] = entry["title"]
            self._mark_batch_item(comic_id, "running", "")
            try:
                state: Dict[str, Any] = {"pages": []}
                draft = self._build_draft(comic_id, config, state)
                with self._lock:
                    drafts = self._read_drafts()
                    drafts[comic_id] = draft
                    self._write_drafts(drafts)
                self._batch_state["done"] = int(self._batch_state.get("done", 0)) + 1
                self._accumulate_usage(draft.get("usage") or {})
                self.clear_failure(comic_id)
                self._mark_batch_item(comic_id, "ready", "")
            except Exception as exc:
                error_logger.warning(f"批量识图补全失败: {comic_id} {exc}")
                self._batch_state["failed"] = int(self._batch_state.get("failed", 0)) + 1
                error_type = getattr(exc, "error_type", "") or classify_vision_error(exc)
                raw_output = getattr(exc, "raw_output", "")
                self.record_failure(
                    comic_id,
                    str(exc),
                    error_type=error_type,
                    raw_output=raw_output,
                )
                self._mark_batch_item(
                    comic_id,
                    "failed",
                    str(exc),
                    error_type=error_type,
                )
            time.sleep(BATCH_DELAY_SECONDS)

        self._batch_state["running"] = False
        self._batch_state["current"] = ""
        self._batch_state["finished_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        app_logger.info(
            f"批量识图补全结束: 成功 {self._batch_state.get('done', 0)} / "
            f"失败 {self._batch_state.get('failed', 0)} / 共 {self._batch_state.get('total', 0)}"
        )

    def _accumulate_usage(self, usage: Dict[str, Any]) -> None:
        bucket = self._batch_state.setdefault(
            "usage", {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
        )
        for key in ("prompt_tokens", "completion_tokens", "cached_tokens"):
            try:
                bucket[key] = int(bucket.get(key, 0)) + int(usage.get(key) or 0)
            except (TypeError, ValueError):
                continue

    def _mark_batch_item(
        self,
        comic_id: str,
        status: str,
        error: str,
        *,
        error_type: str = "",
    ) -> None:
        for item in self._batch_state.get("items", []):
            if item["comic_id"] == comic_id:
                item["status"] = status
                item["error"] = error
                item["error_type"] = error_type
                break

    def _build_draft(self, comic_id: str, config: VisionConfig, state: Dict[str, Any]) -> Dict[str, Any]:
        from utils.file_parser import file_parser  # 避免循环依赖，放到函数内

        comic = self._comic_repo.get_by_id(comic_id)
        if comic is None:
            raise ValueError("漫画不存在")

        image_paths = file_parser.parse_comic_images(comic_id) or []
        if not image_paths:
            raise ValueError("没有找到可读取的图片页")
        indexes = sample_page_indexes(
            len(image_paths),
            max_gap=config.max_gap,
            max_images=config.max_images,
        )
        selected = [image_paths[index] for index in indexes if 0 <= index < len(image_paths)]
        state["pages"] = [index + 1 for index in indexes]

        prompt = f"{config.prompt.strip() or DEFAULT_PROMPT}"
        context = self.load_context_text(config)
        response = call_vision_model_ex(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            prompt=prompt,
            system_prompt=context.get("text", ""),
            image_paths=selected,
            timeout_seconds=config.timeout_seconds,
        )
        text = response.get("text", "")
        usage = response.get("usage") or {}
        parsed = parse_draft_text(text)
        now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        return {
            "comic_id": comic_id,
            "title": parsed.get("title") or comic.title,
            "current_title": comic.title,
            "status": "ready",
            "draft": {
                "vibe": parsed.get("vibe", ""),
                "catalog": parsed.get("catalog", ""),
                "tags": parsed.get("tags", []),
            },
            "model": config.model,
            "usage": usage,
            "context": {
                "used": bool(context.get("text")),
                "path": context.get("path", ""),
                "chars": context.get("chars", 0),
            },
            "total_pages": len(image_paths),
            "sampled_pages": [index + 1 for index in indexes],
            "sampled_count": len(selected),
            "created_at": now,
        }

    # ---------- 应用草稿 ----------
    def apply_draft(self, comic_id: str, accept: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        comic_id = str(comic_id or "").strip()
        draft = self.get_draft(comic_id)
        if draft is None:
            raise ValueError("没有待确认的草稿")

        source = draft.get("draft") or {}
        accept = accept or {}
        comic = self._comic_repo.get_by_id(comic_id)
        if comic is None:
            raise ValueError("漫画不存在")

        updates: Dict[str, Any] = {}
        if accept.get("vibe", True):
            if "vibe_text" in accept:
                updates["vibe"] = str(accept.get("vibe_text") or "")
            else:
                updates["vibe"] = str(source.get("vibe") or "")
        if accept.get("catalog", True):
            if "catalog_text" in accept:
                updates["catalog"] = str(accept.get("catalog_text") or "")
            else:
                updates["catalog"] = str(source.get("catalog") or "")

        replace_tags = bool(accept.get("replace_tags", False))
        tag_payloads = accept.get("tags")
        if tag_payloads is None:
            if replace_tags:
                # 新界面未传 tags 时不要静默清空；按“当前标签 + AI 标签”处理。
                tag_payloads = self._existing_tag_payloads(comic) + list(source.get("tags") or [])
            else:
                tag_payloads = source.get("tags") or []

        comic.update_meta(updates)
        tag_ids = self._resolve_tag_ids(tag_payloads)
        if replace_tags:
            comic.tag_ids = list(tag_ids)
        elif tag_ids:
            comic.add_tags(tag_ids)
        if not self._comic_repo.save(comic):
            raise ValueError("保存漫画失败")

        self.delete_draft(comic_id)
        app_logger.info(
            f"识图补全已写回: {comic_id}（梗概 {'有' if updates.get('vibe') else '无'} / "
            f"速览 {'有' if updates.get('catalog') else '无'} / 标签 {len(tag_ids)}）"
        )
        return {
            "comic_id": comic_id,
            "vibe": updates.get("vibe", ""),
            "catalog": updates.get("catalog", ""),
            "tag_ids": tag_ids,
            "applied_tags": len(tag_ids),
            "replace_tags": replace_tags,
        }

    def apply_drafts(self, items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """批量写回多本漫画；逐项返回结果，避免一本失败拖垮整批。"""
        if not isinstance(items, (list, tuple)) or not items:
            raise ValueError("缺少待写回的识别结果")
        results: List[Dict[str, Any]] = []
        applied_ids: List[str] = []
        for raw in items:
            item = dict(raw or {}) if isinstance(raw, dict) else {}
            comic_id = str(item.get("comic_id") or "").strip()
            if not comic_id:
                results.append({"comic_id": "", "success": False, "error": "缺少 comic_id"})
                continue
            accept = item.get("accept")
            if not isinstance(accept, dict):
                accept = {key: value for key, value in item.items() if key not in {"comic_id", "accept"}}
            try:
                payload = self.apply_draft(comic_id, accept)
                applied_ids.append(comic_id)
                results.append({"comic_id": comic_id, "success": True, "data": payload})
            except Exception as exc:
                error_logger.warning(f"批量写回识图草稿失败: {comic_id} {exc}")
                results.append({"comic_id": comic_id, "success": False, "error": str(exc)})
        app_logger.info(
            f"批量写回识图草稿完成: 成功 {len(applied_ids)} / 失败 {len(results) - len(applied_ids)}"
        )
        return {
            "applied": len(applied_ids),
            "failed": len(results) - len(applied_ids),
            "applied_ids": applied_ids,
            "results": results,
        }

    def delete_drafts(self, comic_ids: Sequence[str]) -> Dict[str, Any]:
        ids = [str(item or "").strip() for item in comic_ids or [] if str(item or "").strip()]
        if not ids:
            raise ValueError("缺少要清除的漫画 ID")
        with self._lock:
            drafts = self._read_drafts()
            removed: List[str] = []
            missing: List[str] = []
            for comic_id in ids:
                if comic_id in drafts:
                    drafts.pop(comic_id, None)
                    removed.append(comic_id)
                else:
                    missing.append(comic_id)
            if removed:
                self._write_drafts(drafts)
            return {"removed": len(removed), "removed_ids": removed, "missing_ids": missing}

    def delete_failures(self, comic_ids: Sequence[str]) -> Dict[str, Any]:
        ids = [str(item or "").strip() for item in comic_ids or [] if str(item or "").strip()]
        if not ids:
            raise ValueError("缺少要清除的漫画 ID")
        with self._lock:
            failures = self._read_failures()
            removed: List[str] = []
            missing: List[str] = []
            for comic_id in ids:
                if comic_id in failures:
                    failures.pop(comic_id, None)
                    removed.append(comic_id)
                else:
                    missing.append(comic_id)
            if removed:
                self._write_failures(failures)
            return {"removed": len(removed), "removed_ids": removed, "missing_ids": missing}

    def _resolve_tag_ids(self, payloads: Sequence[Any]) -> List[str]:
        tags = self._tag_repo.get_all(ContentType.COMIC) or []
        by_name = {tag.name.strip().lower(): tag for tag in tags if getattr(tag, "name", "").strip()}
        by_id = {str(tag.id): tag for tag in tags if getattr(tag, "id", "")}
        resolved: List[str] = []
        for item in payloads or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                kind = str(item.get("kind") or "题材").strip() or "题材"
                requested_id = str(item.get("id") or "").strip()
            else:
                name, kind, requested_id = str(item or "").strip(), "题材", ""
            tag = by_id.get(requested_id) if requested_id else None
            if tag is None and name:
                tag = by_name.get(name.lower())
            if tag is None:
                if not name:
                    continue
                tag = self._tag_repo.create(name, ContentType.COMIC)
                if tag is None:
                    continue
                if kind and getattr(tag, "kind", "") != kind:
                    try:
                        tag.kind = kind
                        self._tag_repo.save(tag)
                    except Exception:
                        pass
                by_name[name.lower()] = tag
                if getattr(tag, "id", ""):
                    by_id[str(tag.id)] = tag
            if tag is not None and tag.id and tag.id not in resolved:
                resolved.append(tag.id)
        return resolved


_vision_metadata_service: Optional[VisionMetadataService] = None


def get_vision_metadata_service() -> VisionMetadataService:
    global _vision_metadata_service
    if _vision_metadata_service is None:
        _vision_metadata_service = VisionMetadataService()
    return _vision_metadata_service
