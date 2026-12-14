"""Optional criteria shared by indexed, full-library and feed queries."""
import json
import math
import time
from datetime import datetime

from application.list_query_support import extract_item_authors, read_value
from infrastructure.persistence.json_storage import JsonStorage


RELATIONS = {
    "anyTags": ("catalog_tag", "tag_id", "any"),
    "allAuthors": ("catalog_author", "name", "all"),
    "excludeAuthors": ("catalog_author", "name", "none"),
    "allLists": ("catalog_list", "list_id", "all"),
    "excludeLists": ("catalog_list", "list_id", "none"),
}
NUMBERS = ("minPages", "maxPages", "addedDays", "staleDays")
OPTIONS = {"status": ("unread", "ongoing", "finished"), "bookmark": ("yes", "no")}


def parse_rules(value):
    if not value:
        return {}
    raw = json.loads(value) if isinstance(value, str) else value
    if not isinstance(raw, dict):
        raise ValueError("筛选条件格式错误")
    rules = {}
    for key, val in raw.items():
        if val in (None, "", []):
            continue
        if key in RELATIONS:
            if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
                raise ValueError("筛选选项格式错误")
            rules[key] = list(dict.fromkeys(val))
        elif key in NUMBERS:
            number = float(val)
            if not math.isfinite(number) or number <= 0:
                raise ValueError("筛选范围需要正数")
            rules[key] = number
        elif val in OPTIONS.get(key, ()):
            rules[key] = val
        else:
            raise ValueError("未知筛选条件")
    if rules.get("minPages", 0) > rules.get("maxPages", math.inf):
        raise ValueError("范围下限不能高于上限")
    return rules


def _timestamp(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


class MediaRules:
    def __init__(self, rules, media_type, source):
        self.rules = parse_rules(rules)
        self.video = media_type == "video"
        self.now = time.time()
        self.relations = {k: set(self.rules[k]) for k in RELATIONS if k in self.rules}
        self.bookmarks = set()
        self.status = {}
        if "bookmark" in self.rules or (self.video and "status" in self.rules):
            for row in JsonStorage("history_positions_database.json").read().get("items", []):
                if row.get("source") != source or row.get("content_type") != media_type:
                    continue
                key = row.get("content_id")
                if row.get("kind") == "bookmark":
                    self.bookmarks.add(key)
                elif row.get("kind") in ("resume", "completed"):
                    self.status[key] = "finished" if row["kind"] == "completed" else "ongoing"

    def scalars(self, key, total, current, created, accessed):
        rules = self.rules
        if "bookmark" in rules and (key in self.bookmarks) != (rules["bookmark"] == "yes"):
            return False
        total, current = int(total or 0), int(current or 1)
        if "status" in rules:
            state = self.status.get(key, "unread") if self.video else (
                "unread" if current <= 1 else "finished" if total and current >= total else "ongoing"
            )
            if rules["status"] != state:
                return False
        if not self.video and ("minPages" in rules or "maxPages" in rules):
            if not rules.get("minPages", 1) <= total <= rules.get("maxPages", math.inf):
                return False
        if "addedDays" in rules and (_timestamp(created) or 0) < self.now - rules["addedDays"] * 86400:
            return False
        if "staleDays" in rules and (_timestamp(accessed) or 0) > self.now - rules["staleDays"] * 86400:
            return False
        return True

    def matches(self, item):
        for key, expected in self.relations.items():
            _, column, op = RELATIONS[key]
            actual = (extract_item_authors(item) if column == "name"
                      else read_value(item, column + "s") or [])
            if op == "all" and not expected.issubset(actual):
                return False
            if op != "all" and expected.isdisjoint(actual) == (op == "any"):
                return False
        return self.scalars(read_value(item, "id", "content_id"), read_value(item, "total_page", "total_units"),
                            read_value(item, "current_page", "current_unit"), read_value(item, "create_time"),
                            read_value(item, "last_read_time", "last_access_time"))

    def sql(self, conn, params):
        clauses = []
        for key, values in self.relations.items():
            table, column, op = RELATIONS[key]
            marks = ",".join("?" for _ in values)
            subquery = f"SELECT item_key FROM {table} WHERE {column} IN ({marks})"
            params.extend(sorted(values))
            if op == "all":
                subquery += f" GROUP BY item_key HAVING COUNT(DISTINCT {column}) = ?"
                params.append(len(values))
            clauses.append(f"i.item_key {'NOT IN' if op == 'none' else 'IN'} ({subquery})")
        if not self.video and "minPages" in self.rules:
            clauses.append("i.total_units >= ?")
            params.append(self.rules["minPages"])
        if not self.video and "maxPages" in self.rules:
            clauses.append("i.total_units BETWEEN 1 AND ?")
            params.append(self.rules["maxPages"])
        if self.rules.keys() & {"status", "bookmark", "staleDays", "addedDays"}:
            conn.create_function("matches_media", 5, self.scalars)
            clauses.append("matches_media(i.item_id,i.total_units,i.current_unit,i.create_time,i.last_access_time)")
        return " AND ".join(clauses) or "1"
