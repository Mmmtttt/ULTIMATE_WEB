// One boundary between AdvancedFilter's view model and library/feed query parameters.
export function mediaFilters(query = {}) {
  return {
    rules: typeof query.rules === 'string' ? JSON.parse(query.rules) : { ...query.rules },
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
  if (Object.keys(filters.rules || {}).length) query.rules = JSON.stringify(filters.rules)
  if (filters.includeTags.length) query.include_tag_ids = [...filters.includeTags]
  if (filters.excludeTags.length) query.exclude_tag_ids = [...filters.excludeTags]
  if (filters.selectedAuthors.length) query.authors = [...filters.selectedAuthors]
  if (filters.selectedListIds.length) query.list_ids = [...filters.selectedListIds]
  if (Number(filters.minScore) > 0) query.min_score = Number(filters.minScore)
  if (allowUnread && filters.unreadOnly) query.unread_only = 1
  return query
}

export function ruleLabels(rules = {}, tags = [], lists = []) {
  const names = { anyTags: '任一标签', allAuthors: '全部创作者', excludeAuthors: '排除创作者',
    allLists: '全部清单', excludeLists: '排除清单', minPages: '最少页数', maxPages: '最多页数',
    addedDays: '近几天导入', staleDays: '未访问天数' }
  const states = { unread: '未开始', ongoing: '进行中', finished: '已完成', yes: '有书签', no: '无书签' }
  return Object.entries(rules).map(([key, value]) => {
    const options = key === 'anyTags' ? tags : lists
    const label = Array.isArray(value) ? value.map(id =>
      key.endsWith('Authors') ? id : options.find(x => x.id === id)?.name || id
    ).join('、') : value
    return { id: 'rule-' + key, type: 'rules', value: key,
      label: (key === 'bookmark' || key === 'status') ? states[value] : names[key] + '：' + label }
  })
}

export function mediaFilterLists(lists, mode) {
  return lists.filter(list => list.content_type === mode).map(list => ({
    ...list,
    item_count: list.item_ids?.length ?? list[mode + '_count'] ?? 0
  }))
}
