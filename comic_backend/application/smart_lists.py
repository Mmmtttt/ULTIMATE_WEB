import math
import uuid
from datetime import datetime, timezone

from application.media_rules import parse_rules
from core.storage_layout import get_current_space_mode
from infrastructure.persistence.json_storage import JsonStorage


def _normalize(item):
    if not isinstance(item, dict) or not isinstance(item.get("state"), dict):
        raise ValueError("清单规则无效")
    name = str(item.get("name") or "").strip()
    if not name or len(name) > 40:
        raise ValueError("清单名称需要 1 至 40 个字")
    if item.get("source") not in ("library", "preview") or item.get("contentType") not in ("comic", "video"):
        raise ValueError("清单来源或类型无效")
    state = item["state"]
    score = float(state.get("minScore") or 0)
    if not math.isfinite(score) or not 0 <= score <= 10:
        raise ValueError("最低评分无效")
    clean = {"searchKeyword": str(state.get("searchKeyword") or ""), "minScore": score,
             "unreadOnly": bool(state.get("unreadOnly")), "rules": parse_rules(state.get("rules"))}
    if state.get("sortField"):
        clean.update(sortField=str(state["sortField"]), sortOrder="asc" if state.get("sortOrder") == "asc" else "desc")
    for key in ("includeTags", "excludeTags", "selectedAuthors", "selectedListIds"):
        values = state.get(key, [])
        if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
            raise ValueError("清单选项无效")
        clean[key] = list(dict.fromkeys(values))
    return {"name": name, "state": clean, "source": item["source"], "contentType": item["contentType"]}


def _legacy_items():
    legacy = JsonStorage("ui_state_database.json")
    with legacy._get_lock():
        clients = legacy._read_unlocked().get("clients", {})
    scope = "smart_lists_" + get_current_space_mode()
    result = {}
    for client in clients.values():
        bucket = client.get("scopes", {}).get(scope, {})
        for item in bucket.get("items") or []:
            try:
                clean = _normalize(item)
                key = str(item.get("id") or "")
                if key:
                    result[key] = dict(clean, id=key, revision=1, createdAt=item.get("createdAt", ""))
            except (ValueError, TypeError):
                continue
    return list(result.values())


def smart_lists(action="read", item=None):
    store = JsonStorage("smart_lists_database.json")
    with store._get_lock():
        doc = store._read_unlocked()
        migrated = doc.get("schema") != 1
        if migrated:
            doc = {"schema": 1, "items": _legacy_items()}
        items = doc["items"]
        if action != "read":
            if not isinstance(item, dict):
                raise ValueError("缺少清单")
            key = item.get("id")
            current = next((x for x in items if x["id"] == key), None)
            if key and (not current or item.get("revision") != current["revision"]):
                raise ValueError("清单已变更，请刷新后重试")
            if action == "delete" and current:
                items.remove(current)
            elif action == "save":
                saved = _normalize(item)
                if current:
                    current.update(saved, revision=current["revision"] + 1)
                else:
                    items.append(dict(saved, id=uuid.uuid4().hex, revision=1,
                                      createdAt=datetime.now(timezone.utc).isoformat()))
            else:
                raise ValueError("操作无效")
        if (migrated or action != "read") and not store._write_unlocked(doc):
            raise OSError("保存智能清单失败")
        return items
