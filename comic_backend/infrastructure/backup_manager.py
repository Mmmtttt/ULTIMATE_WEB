"""
三级定时备份管理器
- 备份一：每10分钟备份一次（写入前数据库的内容）
- 备份二：每小时备份一次（写入备份一的内容）
- 备份三：每天备份一次（写入备份二的内容）

推荐页和主页的备份完全独立

优化：
- 只有内容真正变化时才复制主 JSON；只修改时间或重写相同字节不会产生新版本。
- 持久化文件签名、内容摘要和上次成功时间，重启后不会重复复制。
- 每个层级使用恢复点清单，清单指向主 JSON 版本和漫画进度快照版本；
  只翻页时只新增紧凑的进度快照与清单，不再复制整份漫画元数据。
- 按生成顺序轮转，并保护仍被恢复点引用的文件。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.constants import (
    BACKUP_SUFFIX,
    JSON_FILE,
    LISTS_JSON_FILE,
    RECOMMENDATION_JSON_FILE,
    TAGS_JSON_FILE,
    VIDEO_JSON_FILE,
    VIDEO_RECOMMENDATION_JSON_FILE,
)
from infrastructure.logger import app_logger, error_logger
from infrastructure.persistence.reading_progress import (
    ReadingProgressStore,
    progress_db_path_for_metadata_file,
)


STATE_SCHEMA = 1
MANIFEST_SCHEMA = 1
PROGRESS_SNAPSHOT_SCHEMA = 1
_CHUNK_SIZE = 1024 * 1024

# Which progress source belongs to which comic metadata document.
_PROGRESS_SOURCE_BY_BASE = {
    "comics_database": "local",
    "recommendations_database": "preview",
}

_PROGRESS_DATA_KEYS = {
    "local": "comics",
    "preview": "recommendations",
}


class _SourceChangedError(RuntimeError):
    pass


_PENDING_SOURCE_CHECKS: set[str] = set()
_PENDING_SOURCE_LOCK = threading.Lock()


def mark_backup_source_changed(path: str) -> None:
    """Let an in-process metadata write force a digest check even on coarse fs."""
    normalized = os.path.normcase(os.path.abspath(str(path)))
    with _PENDING_SOURCE_LOCK:
        _PENDING_SOURCE_CHECKS.add(normalized)


def _consume_backup_source_changed(path: str) -> bool:
    normalized = os.path.normcase(os.path.abspath(str(path)))
    with _PENDING_SOURCE_LOCK:
        if normalized in _PENDING_SOURCE_CHECKS:
            _PENDING_SOURCE_CHECKS.discard(normalized)
            return True
        return False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _file_signature(path: str) -> Optional[Dict[str, int]]:
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return None
    return {
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "ino": int(getattr(stat, "st_ino", 0) or 0),
        "ctime_ns": int(getattr(stat, "ctime_ns", 0) or 0),
    }


def _db_profile(path: str) -> Dict[str, Any]:
    return {
        "db": _file_signature(path),
        "wal": _file_signature(path + "-wal"),
    }


def _atomic_write_bytes(path: str, data: bytes) -> None:
    target = os.path.abspath(path)
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(directory, f".{os.path.basename(target)}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(temp, "wb") as fp:
            fp.write(data)
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


def _atomic_write_json(path: str, payload: Any) -> None:
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    _atomic_write_bytes(path, data)


def _unique_created_path(directory: Path, stem: str, suffix: str, created_ns: int) -> Path:
    candidate = directory / f"{stem}_{created_ns}{suffix}"
    if not candidate.exists():
        return candidate
    for index in range(1, 10000):
        candidate = directory / f"{stem}_{created_ns}_{index}{suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"无法生成唯一备份文件名: {directory / stem}")


def _parse_created_ns_from_name(name: str) -> int:
    """Extract the creation timestamp embedded in backup filenames.

    Legacy names only contain ``YYYYMMDD_HHMMSS``; those are interpreted as
    second precision so they sort before newer nanosecond names.
    """
    stem = str(name or "").rsplit(".", 1)[0]
    parts = stem.split("_")
    # New names end with a nanosecond value.
    if parts and parts[-1].isdigit() and len(parts[-1]) >= 12:
        return int(parts[-1])
    # Legacy names use ..._YYYYMMDD_HHMMSS.bkp as the last two groups.
    if len(parts) >= 2:
        date_part, time_part = parts[-2], parts[-1]
        if (
            len(date_part) == 8
            and date_part.isdigit()
            and len(time_part) == 6
            and time_part.isdigit()
        ):
            try:
                dt = datetime.strptime(f"{date_part}_{time_part}", "%Y%m%d_%H%M%S")
                return int(dt.timestamp() * 1_000_000_000)
            except ValueError:
                pass
    return 0


class TieredBackupManager:
    MAX_TIER1_BACKUPS = 3
    MAX_TIER2_BACKUPS = 3
    MAX_TIER3_BACKUPS = 3

    def __init__(
        self,
        json_file: str,
        max_tier1: int = None,
        max_tier2: int = None,
        max_tier3: int = None,
    ):
        self.json_file = os.path.abspath(str(json_file))
        self.base_name = Path(self.json_file).stem
        self.backup_dir = Path(self.json_file).parent / "backup" / self.base_name
        self.recovery_dir = self.backup_dir / "recovery"
        self.progress_dir = self.backup_dir / "progress"
        self.safety_dir = self.backup_dir / "safety"
        self.state_file = self.backup_dir / f"{self.base_name}_backup_state.json"
        self.progress_db_path = progress_db_path_for_metadata_file(self.json_file)
        self.progress_source = _PROGRESS_SOURCE_BY_BASE.get(self.base_name)

        self.MAX_TIER1_BACKUPS = max_tier1 or 3
        self.MAX_TIER2_BACKUPS = max_tier2 or 3
        self.MAX_TIER3_BACKUPS = max_tier3 or 3

        self.tier1_time_file = self.backup_dir / f"{self.base_name}_tier1.time"
        self.tier2_time_file = self.backup_dir / f"{self.base_name}_tier2.time"
        self.tier3_time_file = self.backup_dir / f"{self.base_name}_tier3.time"

        self.TIER1_INTERVAL = 10 * 60
        self.TIER2_INTERVAL = 60 * 60
        self.TIER3_INTERVAL = 24 * 60 * 60

        self.recovery_dir.mkdir(parents=True, exist_ok=True)
        self.progress_dir.mkdir(parents=True, exist_ok=True)

        self._timer = None
        self._running = False
        self._lock = threading.RLock()
        self._state: Optional[Dict[str, Any]] = None

        app_logger.info(
            f"[BackupManager] 初始化完成: {self.base_name}, "
            f"备份策略: Tier1={self.MAX_TIER1_BACKUPS}, "
            f"Tier2={self.MAX_TIER2_BACKUPS}, Tier3={self.MAX_TIER3_BACKUPS}"
        )

    # ---- state -------------------------------------------------------------
    def _empty_state(self) -> Dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "source": {},
            "progress_sources": {},
            "tiers": {},
        }

    def _load_state(self) -> Dict[str, Any]:
        if self._state is not None:
            return self._state
        state = self._empty_state()
        try:
            if self.state_file.exists():
                loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("schema") == STATE_SCHEMA:
                    state["source"] = loaded.get("source") or {}
                    state["progress_sources"] = loaded.get("progress_sources") or {}
                    state["tiers"] = loaded.get("tiers") or {}
        except Exception as exc:
            error_logger.warning(f"[BackupManager] 读取备份状态失败，将重新比对: {exc}")
        self._state = state
        return state

    def _save_state(self) -> None:
        state = self._load_state()
        _atomic_write_json(str(self.state_file), state)

    def _legacy_last_success(self, tier: int) -> float:
        time_file = self._tier_time_file(tier)
        try:
            if time_file.exists():
                return float(time_file.read_text(encoding="utf-8").strip())
        except Exception:
            pass
        return 0.0

    def _tier_time_file(self, tier: int) -> Path:
        return {
            1: self.tier1_time_file,
            2: self.tier2_time_file,
            3: self.tier3_time_file,
        }[tier]

    def _set_backup_time(self, tier: int, timestamp: float) -> None:
        try:
            self._tier_time_file(tier).write_text(str(timestamp), encoding="utf-8")
        except Exception as exc:
            error_logger.error(f"[BackupManager] 写入备份时间失败: {exc}")

    def _tier_max(self, tier: int) -> int:
        return {
            1: self.MAX_TIER1_BACKUPS,
            2: self.MAX_TIER2_BACKUPS,
            3: self.MAX_TIER3_BACKUPS,
        }[tier]

    def _tier_interval(self, tier: int) -> int:
        return {
            1: self.TIER1_INTERVAL,
            2: self.TIER2_INTERVAL,
            3: self.TIER3_INTERVAL,
        }[tier]

    # ---- legacy tier files --------------------------------------------------
    def _get_tier_files(self, tier: int) -> List[Path]:
        pattern = f"{self.base_name}_tier{tier}_*.bkp"
        files = list(self.backup_dir.glob(pattern))

        def sort_key(path: Path) -> Tuple[int, int, str]:
            created_ns = _parse_created_ns_from_name(path.name)
            try:
                fallback = int(path.stat().st_mtime_ns)
            except OSError:
                fallback = 0
            return (created_ns or fallback, fallback, path.name)

        return sorted(files, key=sort_key)

    def _get_next_backup_name(self, tier: int) -> Path:
        created_ns = time.time_ns()
        return _unique_created_path(
            self.backup_dir,
            f"{self.base_name}_tier{tier}_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            ".bkp",
            created_ns,
        )

    # ---- legacy bootstrap ---------------------------------------------------
    def _ensure_legacy_state(self, state: Dict[str, Any]) -> bool:
        """Seed tier state from pre-upgrade .bkp files without copying data."""
        changed = False
        for tier in (1, 2, 3):
            key = str(tier)
            tier_state = state["tiers"].get(key)
            if tier_state and tier_state.get("latest_manifest"):
                manifest = self._read_manifest_file(
                    self.recovery_dir / str(tier_state["latest_manifest"])
                )
                if manifest is not None:
                    continue
            if tier_state and (tier_state.get("components") or {}).get("metadata"):
                metadata = (tier_state["components"].get("metadata") or {})
                if metadata.get("file") and (self.backup_dir / metadata["file"]).is_file():
                    continue
            files = self._get_tier_files(tier)
            last_success = self._legacy_last_success(tier)
            if files:
                latest = files[-1]
                try:
                    digest = _sha256_file(str(latest))
                    size = latest.stat().st_size
                except OSError:
                    continue
                components = {
                    "metadata": {
                        "digest": digest,
                        "file": latest.name,
                        "size": int(size),
                    },
                    "progress": None,
                }
                state["tiers"][key] = {
                    "last_success": last_success,
                    "latest_manifest": "",
                    "components": components,
                }
                changed = True
            elif last_success:
                state["tiers"][key] = {
                    "last_success": last_success,
                    "latest_manifest": "",
                    "components": None,
                }
                changed = True
        return changed

    # ---- manifests ----------------------------------------------------------
    def _manifest_dir(self, tier: int) -> Path:
        return self.recovery_dir / f"tier{tier}"

    def _read_manifest_file(self, path: Path) -> Optional[Dict[str, Any]]:
        try:
            if not path.is_file():
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("schema") != MANIFEST_SCHEMA:
                return None
            return payload
        except Exception as exc:
            error_logger.warning(f"[BackupManager] 读取恢复点清单失败: {path}, {exc}")
            return None

    def _iter_manifests(self, tier: int) -> List[Dict[str, Any]]:
        directory = self._manifest_dir(tier)
        if not directory.is_dir():
            return []
        manifests: List[Dict[str, Any]] = []
        for path in directory.glob("*.json"):
            payload = self._read_manifest_file(path)
            if payload is None:
                continue
            if payload.get("base_name") != self.base_name or int(payload.get("tier") or 0) != tier:
                continue
            payload["_path"] = str(path)
            manifests.append(payload)
        manifests.sort(key=lambda item: (int(item.get("created_ns") or 0), str(item.get("id") or "")))
        return manifests

    def _latest_manifest(self, tier: int) -> Optional[Dict[str, Any]]:
        state = self._load_state()
        tier_state = state["tiers"].get(str(tier)) or {}
        pointer = str(tier_state.get("latest_manifest") or "")
        if pointer:
            manifest = self._read_manifest_file(self._manifest_dir(tier) / pointer)
            if manifest is not None:
                manifest["_path"] = str(self._manifest_dir(tier) / pointer)
                return manifest
        # Recover from a crash between manifest publication and state save.
        manifests = self._iter_manifests(tier)
        return manifests[-1] if manifests else None

    def _component_files_exist(self, components: Optional[Dict[str, Any]]) -> bool:
        if not components:
            return False
        metadata = components.get("metadata") or {}
        metadata_file = metadata.get("file")
        if not metadata_file or not (self.backup_dir / metadata_file).is_file():
            return False
        progress = components.get("progress")
        if isinstance(progress, dict):
            for component in progress.values():
                if not isinstance(component, dict):
                    return False
                if component.get("exists"):
                    file_name = component.get("file")
                    if not file_name or not (self.backup_dir / file_name).is_file():
                        return False
        return True

    def _tier_latest_components(self, tier: int) -> Optional[Dict[str, Any]]:
        manifest = self._latest_manifest(tier)
        if manifest is not None:
            components = manifest.get("components")
            if self._component_files_exist(components):
                return components
            return None
        state = self._load_state()
        tier_state = state["tiers"].get(str(tier)) or {}
        components = tier_state.get("components")
        if self._component_files_exist(components):
            return components
        return None

    def _component_files_exist_deep(self, components: Optional[Dict[str, Any]]) -> bool:
        return self._component_files_exist(components)

    # ---- metadata blobs -----------------------------------------------------
    def _find_metadata_file(self, tier: int, digest: str, state: Dict[str, Any]) -> Optional[Path]:
        cache = state.setdefault("metadata_files", {})
        tier_cache = cache.setdefault(str(tier), {})
        cached_name = tier_cache.get(digest)
        if cached_name:
            candidate = self.backup_dir / cached_name
            if candidate.is_file():
                return candidate
            tier_cache.pop(digest, None)
        for candidate in reversed(self._get_tier_files(tier)):
            known_digest = next((d for d, name in tier_cache.items() if name == candidate.name), None)
            if known_digest and known_digest != digest:
                continue
            if known_digest == digest:
                return candidate
            try:
                actual_digest = _sha256_file(str(candidate))
            except OSError:
                continue
            tier_cache[actual_digest] = candidate.name
            if actual_digest == digest:
                return candidate
        return None

    def _publish_metadata_file(
        self,
        tier: int,
        source_path: str,
        expected_digest: str,
        state: Dict[str, Any],
    ) -> Path:
        existing = self._find_metadata_file(tier, expected_digest, state)
        if existing is not None:
            return existing
        source_stat_before = _file_signature(source_path)
        if source_stat_before is None:
            raise _SourceChangedError(f"元数据文件不存在: {source_path}")
        target = self._get_next_backup_name(tier)
        temp = target.with_name(f".{target.name}.tmp")
        digest = hashlib.sha256()
        try:
            with open(source_path, "rb") as source_fp, open(temp, "wb") as target_fp:
                while True:
                    chunk = source_fp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    digest.update(chunk)
                    target_fp.write(chunk)
                target_fp.flush()
                try:
                    os.fsync(target_fp.fileno())
                except OSError:
                    pass
            source_stat_after = _file_signature(source_path)
            if source_stat_after != source_stat_before:
                raise _SourceChangedError(f"备份期间源文件发生变化: {source_path}")
            if digest.hexdigest() != expected_digest:
                raise _SourceChangedError(f"备份副本摘要不匹配: {source_path}")
            os.replace(temp, target)
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass
        state.setdefault("metadata_files", {}).setdefault(str(tier), {})[expected_digest] = target.name
        return target

    def _current_metadata_component(
        self,
        state: Dict[str, Any],
        *,
        force: bool,
    ) -> Optional[Dict[str, Any]]:
        signature = _file_signature(self.json_file)
        if signature is None:
            return None
        pending_check = _consume_backup_source_changed(self.json_file)
        cached = state.get("source") or {}
        digest = str(cached.get("digest") or "")
        if not force and not pending_check and digest and cached.get("signature") == signature:
            return {
                "digest": digest,
                "size": int(signature["size"]),
            }
        digest = _sha256_file(self.json_file)
        if _file_signature(self.json_file) != signature:
            raise _SourceChangedError(f"计算摘要期间源文件发生变化: {self.json_file}")
        state["source"] = {"signature": signature, "digest": digest}
        return {"digest": digest, "size": int(signature["size"])}

    # ---- progress snapshots -------------------------------------------------
    def _progress_component_key(self, component: Optional[Dict[str, Any]]) -> Optional[Tuple[Any, ...]]:
        if not isinstance(component, dict):
            return None
        if not component.get("exists"):
            return (False,)
        return (True, str(component.get("digest") or ""))

    def _write_progress_snapshot(
        self,
        source: str,
        snapshot: Dict[str, Any],
        state: Dict[str, Any],
    ) -> Dict[str, Any]:
        exists = bool(snapshot.get("exists"))
        revision = int(snapshot.get("revision") or 0)
        rows = snapshot.get("rows") or []
        if not exists:
            component = {
                "exists": False,
                "revision": 0,
                "rows": 0,
                "digest": "",
                "file": "",
            }
        else:
            # Revision is scheduling metadata, not part of the restore payload.
            # Keeping it out of the content-addressed bytes lets a revision
            # bump that leaves the same rows reuse the existing snapshot file.
            payload = {
                "schema": PROGRESS_SNAPSHOT_SCHEMA,
                "source": source,
                "rows": rows,
            }
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
            digest = _sha256_bytes(data)
            directory = self.progress_dir / source
            target = directory / f"{digest}.json"
            if not target.is_file() or _sha256_file(str(target)) != digest:
                _atomic_write_bytes(str(target), data)
            component = {
                "exists": True,
                "revision": revision,
                "rows": len(rows),
                "digest": digest,
                "file": os.path.relpath(str(target), str(self.backup_dir)).replace("\\", "/"),
            }
        state.setdefault("progress_sources", {})[source] = {
            **(state.get("progress_sources", {}).get(source) or {}),
            **component,
        }
        return component

    def _read_progress_snapshot_file(self, component: Dict[str, Any]) -> List[Dict[str, Any]]:
        file_name = str(component.get("file") or "")
        path = self.backup_dir / file_name
        data = path.read_bytes()
        if _sha256_bytes(data) != str(component.get("digest") or ""):
            raise ValueError(f"进度快照校验失败: {file_name}")
        payload = json.loads(data.decode("utf-8"))
        if payload.get("schema") != PROGRESS_SNAPSHOT_SCHEMA:
            raise ValueError(f"不支持的进度快照版本: {file_name}")
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise ValueError(f"进度快照格式错误: {file_name}")
        return rows

    def _current_progress_components(
        self,
        state: Dict[str, Any],
        *,
        force: bool,
    ) -> Optional[Dict[str, Dict[str, Any]]]:
        source = self.progress_source
        if not source:
            return None
        store = ReadingProgressStore(self.progress_db_path)
        components: Dict[str, Dict[str, Any]] = {}
        db_profile = _db_profile(self.progress_db_path)
        db_exists = os.path.exists(self.progress_db_path)
        cache = state.get("progress_sources", {}).get(source)
        reuse = (
            not force
            and isinstance(cache, dict)
            and bool(cache.get("exists")) == db_exists
            and cache.get("db_profile") == db_profile
            and self._progress_snapshot_available(cache)
        )
        revision = 0
        if db_exists:
            # A single revision read detects committed changes without scanning
            # all works.  Corruption raises here and aborts the tier-1 point.
            revision = store.revision(source)
        if reuse and db_exists and int(cache.get("revision") or 0) != revision:
            reuse = False
        if reuse:
            component = {
                "exists": bool(cache.get("exists")),
                "revision": int(cache.get("revision") or 0),
                "rows": int(cache.get("rows") or 0),
                "digest": str(cache.get("digest") or ""),
                "file": str(cache.get("file") or ""),
            }
        else:
            if db_exists:
                snapshot = store.snapshot_source(source)
            else:
                snapshot = {"source": source, "revision": 0, "rows": [], "exists": False}
            component = self._write_progress_snapshot(source, snapshot, state)
            state["progress_sources"][source] = {**component, "db_profile": db_profile}
        components[source] = component
        # Keep the profile cache for the next cycle even when the component was reused.
        state["progress_sources"][source] = {
            **state.get("progress_sources", {}).get(source, {}),
            "db_profile": db_profile,
        }
        return components

    def _progress_snapshot_available(self, cache: Dict[str, Any]) -> bool:
        if not cache.get("exists"):
            return True
        file_name = str(cache.get("file") or "")
        return bool(file_name) and (self.backup_dir / file_name).is_file()

    # ---- comparison / publication ------------------------------------------
    def _components_equal(
        self,
        left: Optional[Dict[str, Any]],
        right: Optional[Dict[str, Any]],
        progress_source: Optional[str],
    ) -> bool:
        if not isinstance(left, dict) or not isinstance(right, dict):
            return False
        left_meta = left.get("metadata") or {}
        right_meta = right.get("metadata") or {}
        if left_meta.get("digest") != right_meta.get("digest"):
            return False
        if progress_source:
            left_progress = left.get("progress")
            right_progress = right.get("progress")
            if left_progress is None or right_progress is None:
                return left_progress is right_progress
            return self._progress_component_key(left_progress.get(progress_source)) == self._progress_component_key(
                right_progress.get(progress_source)
            )
        return (left.get("progress") is None) == (right.get("progress") is None)

    def _tier_components_for_point(
        self,
        tier: int,
        state: Dict[str, Any],
        current_metadata: Dict[str, Any],
        current_progress: Optional[Dict[str, Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        if tier == 1:
            metadata_digest = str(current_metadata.get("digest") or "")
            metadata_file = self._find_metadata_file(1, metadata_digest, state)
            if metadata_file is None:
                metadata_file = self._publish_metadata_file(1, self.json_file, metadata_digest, state)
            return {
                "metadata": {
                    "digest": metadata_digest,
                    "file": metadata_file.name,
                    "size": int(metadata_file.stat().st_size),
                },
                "progress": current_progress,
            }
        upstream = self._tier_latest_components(tier - 1)
        if upstream is None:
            return None
        upstream_meta = upstream.get("metadata") or {}
        metadata_digest = str(upstream_meta.get("digest") or "")
        metadata_file = self._find_metadata_file(tier, metadata_digest, state)
        if metadata_file is None:
            source_file = self.backup_dir / str(upstream_meta.get("file") or "")
            if not source_file.is_file():
                return None
            metadata_file = self._publish_metadata_file(tier, str(source_file), metadata_digest, state)
        return {
            "metadata": {
                "digest": metadata_digest,
                "file": metadata_file.name,
                "size": int(metadata_file.stat().st_size),
            },
            "progress": upstream.get("progress"),
        }

    def _publish_recovery_point(
        self,
        tier: int,
        components: Dict[str, Any],
        state: Dict[str, Any],
        now: float,
    ) -> Dict[str, Any]:
        created_ns = time.time_ns()
        directory = self._manifest_dir(tier)
        directory.mkdir(parents=True, exist_ok=True)
        path = _unique_created_path(
            directory,
            f"{self.base_name}_tier{tier}",
            ".json",
            created_ns,
        )
        manifest = {
            "schema": MANIFEST_SCHEMA,
            "id": path.stem,
            "tier": tier,
            "base_name": self.base_name,
            "created_ns": created_ns,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "components": components,
        }
        _atomic_write_json(str(path), manifest)
        state["tiers"][str(tier)] = {
            "last_success": now,
            "latest_manifest": path.name,
            "components": components,
        }
        self._set_backup_time(tier, now)
        manifest["_path"] = str(path)
        return manifest

    # ---- rotation / GC ------------------------------------------------------
    def _referenced_files(self) -> Tuple[set[str], set[str]]:
        metadata_files: set[str] = set()
        progress_files: set[str] = set()
        for tier in (1, 2, 3):
            for manifest in self._iter_manifests(tier):
                components = manifest.get("components") or {}
                metadata = components.get("metadata") or {}
                if metadata.get("file"):
                    metadata_files.add(str(metadata["file"]))
                progress = components.get("progress")
                if isinstance(progress, dict):
                    for component in progress.values():
                        if isinstance(component, dict) and component.get("file"):
                            progress_files.add(str(component["file"]).replace("\\", "/"))
        return metadata_files, progress_files

    def _rotate_backups(self, tier: int, max_backups: int) -> None:
        files = self._get_tier_files(tier)
        if len(files) <= max_backups:
            return
        metadata_refs, _progress_refs = self._referenced_files()
        removable = [path for path in files if path.name not in metadata_refs]
        while len(files) > max_backups and removable:
            oldest = removable.pop(0)
            files.remove(oldest)
            try:
                oldest.unlink()
                app_logger.info(f"[BackupManager] 删除过期备份: {oldest}")
            except Exception as exc:
                error_logger.error(f"[BackupManager] 删除过期备份失败: {exc}")

    def _prune_manifests(self) -> None:
        for tier in (1, 2, 3):
            manifests = self._iter_manifests(tier)
            if len(manifests) <= 3:
                continue
            for manifest in manifests[:-3]:
                try:
                    os.remove(manifest["_path"])
                except OSError as exc:
                    error_logger.warning(f"[BackupManager] 删除旧恢复点失败: {manifest.get('_path')}, {exc}")
        self._rotate_backups(1, self.MAX_TIER1_BACKUPS)
        self._rotate_backups(2, self.MAX_TIER2_BACKUPS)
        self._rotate_backups(3, self.MAX_TIER3_BACKUPS)
        self._gc_unreferenced_blobs()

    def _gc_unreferenced_blobs(self) -> None:
        _metadata_refs, progress_refs = self._referenced_files()
        progress_root = self.progress_dir
        if not progress_root.is_dir():
            return
        for path in progress_root.rglob("*.json"):
            relative = os.path.relpath(str(path), str(self.backup_dir)).replace("\\", "/")
            if relative in progress_refs:
                continue
            try:
                path.unlink()
            except OSError as exc:
                error_logger.warning(f"[BackupManager] 清理旧进度快照失败: {path}, {exc}")

    # ---- scheduled backup ---------------------------------------------------
    def _is_due(self, tier: int, now: float, force: bool) -> bool:
        if force:
            return True
        if self._tier_latest_components(tier) is None:
            return True
        last_success = self._last_success(tier)
        return (now - last_success) >= self._tier_interval(tier)

    def _last_success(self, tier: int) -> float:
        state = self._load_state()
        tier_state = state["tiers"].get(str(tier)) or {}
        value = tier_state.get("last_success")
        if value:
            return float(value)
        return self._legacy_last_success(tier)

    def perform_backup(self, force: bool = False) -> None:
        """
        执行三级备份。``force`` 用于手动触发：忽略等待间隔并重新核对真实内容，
        但内容相同仍复用已有版本。
        """
        with self._lock:
            try:
                state = self._load_state()
                state_before = copy.deepcopy(state)
                self._ensure_legacy_state(state)
                now = time.time()
                due = {tier: self._is_due(tier, now, force) for tier in (1, 2, 3)}
                if not any(due.values()):
                    if state != state_before:
                        self._save_state()
                    return
                if _file_signature(self.json_file) is None:
                    app_logger.warning(f"[BackupManager] 源文件不存在: {self.json_file}")
                    if state != state_before:
                        self._save_state()
                    return

                current_metadata = self._current_metadata_component(state, force=force)
                if current_metadata is None:
                    if state != state_before:
                        self._save_state()
                    return
                current_progress = None
                if due.get(1):
                    current_progress = self._current_progress_components(state, force=force)

                for tier in (1, 2, 3):
                    if not due.get(tier):
                        continue
                    previous = self._tier_latest_components(tier)
                    target = self._tier_components_for_point(
                        tier,
                        state,
                        current_metadata,
                        current_progress,
                    )
                    if target is None:
                        continue
                    if previous is not None and self._components_equal(
                        previous,
                        target,
                        self.progress_source,
                    ):
                        continue
                    self._publish_recovery_point(tier, target, state, now)
                    app_logger.info(f"[BackupManager] Tier {tier} 恢复点发布完成: {self.base_name}")

                if state != state_before:
                    self._prune_manifests()
                    self._save_state()
                elif force:
                    # Manual checks that find no change still keep the existing
                    # version and do not advance the scheduled success time.
                    pass
            except _SourceChangedError as exc:
                error_logger.warning(f"[BackupManager] 备份期间源文件不稳定，下轮重试: {exc}")
            except Exception as exc:
                error_logger.error(f"[BackupManager] 备份失败: {exc}")

    # ---- timer --------------------------------------------------------------
    def start(self):
        if self._running:
            return
        self._running = True
        self._schedule_backup()
        app_logger.info(f"[BackupManager] 定时备份已启动: {self.base_name}")

    def stop(self):
        self._running = False
        if self._timer:
            self._timer.cancel()
        app_logger.info(f"[BackupManager] 定时备份已停止: {self.base_name}")

    def _schedule_backup(self):
        if not self._running:
            return
        self.perform_backup()
        self._timer = threading.Timer(60, self._schedule_backup)
        self._timer.daemon = True
        self._timer.start()

    # ---- restore ------------------------------------------------------------
    def _tier_versions(self, tier: int) -> List[Tuple[str, Path, int]]:
        manifests = self._iter_manifests(tier)
        referenced = set()
        points: List[Tuple[str, Path, int]] = []
        for manifest in manifests:
            metadata = (manifest.get("components") or {}).get("metadata") or {}
            if metadata.get("file"):
                referenced.add(str(metadata["file"]))
            points.append(("manifest", Path(manifest["_path"]), int(manifest.get("created_ns") or 0)))
        for path in self._get_tier_files(tier):
            if path.name in referenced:
                continue
            created_ns = _parse_created_ns_from_name(path.name)
            if not created_ns:
                try:
                    created_ns = int(path.stat().st_mtime_ns)
                except OSError:
                    created_ns = 0
            points.append(("legacy", path, created_ns))
        points.sort(key=lambda item: (item[2], str(item[1])))
        return points

    @staticmethod
    def _filter_progress_rows_for_document(
        source: str,
        document: Any,
        rows: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Restrict restored rows to paired metadata items and valid pages."""
        if not isinstance(document, dict):
            raise ValueError("元数据文件格式错误")
        data_key = _PROGRESS_DATA_KEYS.get(source)
        if not data_key:
            return []
        items = document.get(data_key)
        if not isinstance(items, list):
            raise ValueError("元数据文件缺少内容列表")
        totals: Dict[str, int] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            content_id = str(item.get("id") or "")
            if not content_id:
                continue
            try:
                total = int(item.get("total_page", item.get("total_units", 0)) or 0)
            except (TypeError, ValueError):
                total = 0
            totals[content_id] = total
        filtered: List[Dict[str, Any]] = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            content_id = str(row.get("id") or "")
            if not content_id or content_id in seen or content_id not in totals:
                continue
            seen.add(content_id)
            try:
                page = int(row.get("current_page", 1) or 1)
            except (TypeError, ValueError):
                page = 1
            page = max(1, page)
            total = totals.get(content_id, 0)
            if total > 0:
                page = min(page, total)
            filtered.append(
                {
                    "id": content_id,
                    "current_page": page,
                    "last_read_time": str(row.get("last_read_time") or ""),
                }
            )
        return filtered

    @staticmethod
    def _progress_rows_from_document(source: str, document: Any) -> List[Dict[str, Any]]:
        if not isinstance(document, dict):
            raise ValueError("元数据文件格式错误")
        data_key = _PROGRESS_DATA_KEYS.get(source)
        if not data_key:
            return []
        items = document.get(data_key)
        if not isinstance(items, list):
            raise ValueError("元数据文件缺少内容列表")
        rows: List[Dict[str, Any]] = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            content_id = str(item.get("id") or "")
            if not content_id or content_id in seen:
                continue
            seen.add(content_id)
            try:
                page = int(item.get("current_page", item.get("current_unit", 1)) or 1)
            except (TypeError, ValueError):
                page = 1
            try:
                total_page = int(item.get("total_page", item.get("total_units", 0)) or 0)
            except (TypeError, ValueError):
                total_page = 0
            if page < 1:
                page = 1
            if total_page > 0:
                page = min(page, total_page)
            read_time = str(item.get("last_read_time", item.get("last_access_time", "")) or "")
            rows.append({"id": content_id, "current_page": page, "last_read_time": read_time})
        return rows

    def _restore_manifest_progress_rows(self, manifest: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        source = self.progress_source
        if not source:
            return None
        progress = (manifest.get("components") or {}).get("progress")
        metadata = (manifest.get("components") or {}).get("metadata") or {}
        if progress is None:
            metadata_path = self.backup_dir / str(metadata.get("file") or "")
            document = json.loads(metadata_path.read_text(encoding="utf-8"))
            return self._progress_rows_from_document(source, document)
        component = progress.get(source)
        if not isinstance(component, dict):
            return []
        if not component.get("exists"):
            return []
        return self._read_progress_snapshot_file(component)

    def _write_progress_safety(
        self,
        source: Optional[str],
        snapshot: Optional[Dict[str, Any]],
    ) -> Optional[Path]:
        if not source or snapshot is None:
            return None
        self.safety_dir.mkdir(parents=True, exist_ok=True)
        path = _unique_created_path(
            self.safety_dir,
            f"{self.base_name}_{source}_before_restore",
            ".json",
            time.time_ns(),
        )
        _atomic_write_json(str(path), snapshot)
        return path

    def _progress_rows_from_snapshot(self, source: str) -> Dict[str, Any]:
        store = ReadingProgressStore(self.progress_db_path)
        return store.snapshot_source(source)

    def _replace_json_file_atomic(self, data: bytes) -> None:
        _atomic_write_bytes(self.json_file, data)

    def restore_from_tier(
        self,
        tier: int,
        version_index: int = -1,
        *,
        source: Optional[str] = None,
    ) -> bool:
        del source
        with self._lock:
            points = self._tier_versions(tier)
            if not points:
                error_logger.error(f"[BackupManager] Tier {tier} 没有备份文件")
                return False
            if version_index < 0 or version_index >= len(points):
                kind, path, _created = points[-1]
            else:
                kind, path, _created = points[version_index]
            try:
                if kind == "manifest":
                    manifest = self._read_manifest_file(path)
                    if manifest is None:
                        raise ValueError("恢复点清单无效")
                    components = manifest.get("components") or {}
                    metadata = components.get("metadata") or {}
                    metadata_path = self.backup_dir / str(metadata.get("file") or "")
                    metadata_bytes = metadata_path.read_bytes()
                    if _sha256_bytes(metadata_bytes) != str(metadata.get("digest") or ""):
                        raise ValueError("主元数据备份校验失败")
                    progress_rows = self._restore_manifest_progress_rows(manifest)
                else:
                    metadata_bytes = path.read_bytes()
                    document = json.loads(metadata_bytes.decode("utf-8"))
                    progress_rows = None
                    if self.progress_source:
                        progress_rows = self._progress_rows_from_document(self.progress_source, document)
                if self.progress_source and progress_rows is not None:
                    document = json.loads(metadata_bytes.decode("utf-8"))
                    progress_rows = self._filter_progress_rows_for_document(
                        self.progress_source,
                        document,
                        progress_rows,
                    )
                return self._apply_restore(metadata_bytes, progress_rows)
            except Exception as exc:
                error_logger.error(f"[BackupManager] 恢复失败: {exc}")
                return False

    def _apply_restore(
        self,
        metadata_bytes: bytes,
        progress_rows: Optional[List[Dict[str, Any]]],
    ) -> bool:
        from infrastructure.persistence.json_storage import JsonStorage

        lock = JsonStorage.lock_for_path(self.json_file)
        with lock:
            json_existed = os.path.exists(self.json_file)
            previous_json = open(self.json_file, "rb").read() if json_existed else None
            store = ReadingProgressStore(self.progress_db_path) if self.progress_source else None
            progress_before = None
            safety_path = None
            if store is not None:
                progress_before = store.snapshot_source(self.progress_source)
                safety_path = self._write_progress_safety(self.progress_source, progress_before)
            try:
                if json_existed:
                    try:
                        shutil.copy2(self.json_file, self.json_file + ".restore_backup")
                    except OSError:
                        pass
                self._replace_json_file_atomic(metadata_bytes)
                if store is not None:
                    rows = progress_rows if progress_rows is not None else []
                    store.replace_source(self.progress_source, rows)
            except Exception:
                try:
                    if previous_json is None:
                        if os.path.exists(self.json_file):
                            os.remove(self.json_file)
                    else:
                        self._replace_json_file_atomic(previous_json)
                except Exception:
                    error_logger.exception("[BackupManager] 回滚主数据文件失败")
                if store is not None and progress_before is not None:
                    try:
                        store.replace_source(self.progress_source, progress_before.get("rows") or [])
                    except Exception:
                        error_logger.exception("[BackupManager] 回滚进度失败")
                raise
            # Restored content must be re-examined on the next scheduled check.
            state = self._load_state()
            state["source"] = {}
            state["progress_sources"] = {}
            try:
                self._save_state()
            except Exception:
                error_logger.warning("[BackupManager] 保存恢复后状态失败")
            try:
                from infrastructure.persistence.progress_maintenance import reconcile_progress_maintenance

                reconcile_progress_maintenance()
            except Exception:
                error_logger.warning("[BackupManager] 恢复后处理进度维护记录失败")
            self._refresh_index_after_restore()
            if safety_path is not None:
                app_logger.info(f"[BackupManager] 恢复前进度安全快照: {safety_path}")
            app_logger.info(f"[BackupManager] 从 Tier 恢复成功: {self.base_name}")
            return True

    def _refresh_index_after_restore(self) -> None:
        try:
            from core.storage_layout import get_meta_dir

            meta_dir = os.path.abspath(get_meta_dir())
            if os.path.normcase(meta_dir) != os.path.normcase(os.path.dirname(self.json_file)):
                return
            from infrastructure.persistence.catalog_index import CatalogIndex
            from infrastructure.persistence.catalog_index.page_count import invalidate_page_count_cache

            invalidate_page_count_cache(meta_dir)
            if CatalogIndex.enabled():
                CatalogIndex().rebuild()
        except Exception as exc:
            error_logger.warning(f"[BackupManager] 恢复后刷新目录索引失败: {exc}")

    # ---- info ---------------------------------------------------------------
    def get_backup_info(self) -> dict:
        def tier_info(tier: int, max_backups: int) -> dict:
            files = self._get_tier_files(tier)
            manifests = self._iter_manifests(tier)
            return {
                "count": len(files),
                "max_backups": max_backups,
                "files": [
                    {
                        "name": f.name,
                        "size": f.stat().st_size,
                        "modified": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    for f in files
                ],
                "recovery_count": len(manifests),
                "recovery_points": [
                    {
                        "name": os.path.basename(m.get("_path") or ""),
                        "created": m.get("created_at", ""),
                        "metadata_file": ((m.get("components") or {}).get("metadata") or {}).get("file", ""),
                        "has_progress": isinstance((m.get("components") or {}).get("progress"), dict),
                    }
                    for m in manifests
                ],
            }

        return {
            "database": self.base_name,
            "tier1": tier_info(1, self.MAX_TIER1_BACKUPS),
            "tier2": tier_info(2, self.MAX_TIER2_BACKUPS),
            "tier3": tier_info(3, self.MAX_TIER3_BACKUPS),
            "progress_backed_up": bool(self.progress_source),
            "progress_db": self.progress_db_path if self.progress_source else "",
        }


class BackupManagerFactory:
    """备份管理器工厂 - 管理所有数据库的备份"""

    _instance = None
    _managers: Dict[str, TieredBackupManager] = {}
    _lock = threading.RLock()

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def get_manager(self, json_file: str) -> TieredBackupManager:
        key = os.path.abspath(str(json_file))
        with self._lock:
            if key not in self._managers:
                self._managers[key] = TieredBackupManager(key)
            return self._managers[key]

    def start_all(self):
        for path in (
            JSON_FILE,
            RECOMMENDATION_JSON_FILE,
            VIDEO_JSON_FILE,
            VIDEO_RECOMMENDATION_JSON_FILE,
            TAGS_JSON_FILE,
            LISTS_JSON_FILE,
        ):
            self.get_manager(path).start()
        app_logger.info("[BackupManagerFactory] 所有备份管理器已启动")

    def stop_all(self):
        with self._lock:
            managers = list(self._managers.values())
        for manager in managers:
            manager.stop()
        app_logger.info("[BackupManagerFactory] 所有备份管理器已停止")

    def get_all_info(self) -> dict:
        with self._lock:
            managers = list(self._managers.items())
        return {json_file: manager.get_backup_info() for json_file, manager in managers}


# 全局工厂实例
backup_factory = BackupManagerFactory()


def init_backup_system():
    backup_factory.start_all()


def shutdown_backup_system():
    backup_factory.stop_all()
