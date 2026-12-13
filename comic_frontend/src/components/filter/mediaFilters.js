// One boundary between AdvancedFilter's view model and library/feed query parameters.
export function mediaFilters(query = {}) {
  return {
    includeTags: [...(query.include_tag_ids || query.include_tags || [])],
    excludeTags: [...(query.exclude_tag_ids || query.exclude_tags || [])],
    selectedAuthors: [...(query.authors || [])],
    selectedListIds: [...(query.list_ids || (query.list_id ? [query.list_id] : []))],
    minScore: Number(query.min_score) || 0,
    unreadOnly: Boolean(query.unread_only)
  }
}

export function mediaFilterQuery(filters, allowUnread = true) {
  const query = {}
  if (filters.includeTags.length) query.include_tag_ids = [...filters.includeTags]
  if (filters.excludeTags.length) query.exclude_tag_ids = [...filters.excludeTags]
  if (filters.selectedAuthors.length) query.authors = [...filters.selectedAuthors]
  if (filters.selectedListIds.length) query.list_ids = [...filters.selectedListIds]
  if (Number(filters.minScore) > 0) query.min_score = Number(filters.minScore)
  if (allowUnread && filters.unreadOnly) query.unread_only = 1
  return query
}

export function mediaFilterLists(lists, mode) {
  return lists.filter(list => list.content_type === mode).map(list => ({
    ...list,
    item_count: list.item_ids?.length ?? list[mode + '_count'] ?? 0
  }))
}
