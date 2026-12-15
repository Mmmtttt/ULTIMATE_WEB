"""Resolve dynamic selections without downloading entire catalogs to the client."""
from application.list_query_support import filter_media_items, matches_keyword
from infrastructure.persistence.catalog_index import CatalogIndex
from infrastructure.persistence.json_storage import JsonStorage
from infrastructure.persistence.reading_progress import apply_effective_progress


DATASETS = {("comic", "local"): "comics", ("comic", "preview"): "recommendations",
            ("video", "local"): "videos", ("video", "preview"): "video_recommendations"}


def matching_ids(mode, source, state):
    dataset = DATASETS[mode, source]
    keyword = state.get("searchKeyword", "")
    semantic = None
    if keyword and (mode, source) == ("comic", "local"):
        from application.comic_app_service import ComicAppService
        semantic = ComicAppService()._semantic_ranked_ids(keyword)
        if semantic is not None:
            keyword = ""
    conditions = dict(include_tags=state.get("includeTags"), exclude_tags=state.get("excludeTags"),
                      authors=state.get("selectedAuthors"), list_ids=state.get("selectedListIds"),
                      min_score=state.get("minScore") or None, unread_only=state.get("unreadOnly", False),
                      rules=state.get("rules"))
    result = CatalogIndex().query_matching_items(media_type=mode, source=source, keyword=keyword, ids_only=True, **conditions)
    if result is not None:
        return {row["id"] for row in result.items if semantic is None or row["id"] in semantic}
    rows = JsonStorage(dataset + "_database.json").read().get(dataset, [])
    if mode == "comic":
        apply_effective_progress(rows, source)
    rows = filter_media_items(rows, media_type=mode, source=source, **conditions)
    if keyword:
        tags = JsonStorage("tags_database.json").read().get("tags", [])
        names = {t["id"]: t["name"] for t in tags}
        rows = [row for row in rows if matches_keyword(row, keyword, tag_map=names)]
    return {row["id"] for row in rows if semantic is None or row["id"] in semantic}


def smart_selection(item):
    mode = item["contentType"]
    source = "local" if item["source"] == "library" else "preview"
    return DATASETS[mode, source], matching_ids(mode, source, item["state"])
