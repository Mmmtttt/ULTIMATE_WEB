<template>
  <div class="advanced-filter">
    <div class="filter-header">
      <span class="filter-title">高级筛选</span>
      <button v-if="hasSelection" class="btn-clear" @click="handleClear">
        清除
      </button>
    </div>

    <div v-if="hasSelection" class="selected-items">
      <div v-if="rulesSummary.length" class="items-list">
        <button v-for="rule in rulesSummary" :key="rule.id" class="selected-badge primary"
          @click="setRule(rule.value, null)">{{ rule.label }} ×</button>
      </div>
      <div v-if="selectedIncludeTags.length" class="selected-section">
        <span class="section-label">标签-全部:</span>
        <div class="items-list">
          <span
            v-for="tag in selectedIncludeTags"
            :key="tag.id"
            class="selected-badge success"
          >
            {{ tag.name }}
            <span class="close-btn" @click="removeIncludeTag(tag.id)">×</span>
          </span>
        </div>
      </div>

      <div v-if="selectedExcludeTags.length" class="selected-section">
        <span class="section-label">标签-排除:</span>
        <div class="items-list">
          <span
            v-for="tag in selectedExcludeTags"
            :key="tag.id"
            class="selected-badge danger"
          >
            {{ tag.name }}
            <span class="close-btn" @click="removeExcludeTag(tag.id)">×</span>
          </span>
        </div>
      </div>

      <div v-if="selectedAuthors.length" class="selected-section">
        <span class="section-label">{{ isVideoMode ? '演员' : '作者' }}-任一:</span>
        <div class="items-list">
          <span
            v-for="author in selectedAuthors"
            :key="author"
            class="selected-badge primary"
          >
            {{ author }}
            <span class="close-btn" @click="removeAuthor(author)">×</span>
          </span>
        </div>
      </div>

      <div v-if="selectedLists.length" class="selected-section">
        <span class="section-label">清单-任一: </span>
        <div class="items-list">
          <span
            v-for="list in selectedLists"
            :key="list.id"
            class="selected-badge warning"
          >
            {{ list.name }}
            <span class="close-btn" @click="removeList(list.id)">×</span>
          </span>
        </div>
      </div>

      <div v-if="normalizedMinScore > 0" class="selected-section">
        <span class="section-label">最低评分:</span>
        <div class="items-list">
          <span class="selected-badge info">
            {{ normalizedMinScore }}
            <span class="close-btn" @click="removeMinScore">×</span>
          </span>
        </div>
      </div>

      <div v-if="unreadOnly" class="selected-section">
        <span class="section-label">阅读状态:</span>
        <div class="items-list">
          <span class="selected-badge danger">
            仅未读
            <span class="close-btn" @click="removeUnreadOnly">×</span>
          </span>
        </div>
      </div>
    </div>

    <div class="filter-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.id"
        class="tab-btn"
        :class="{ active: activeTab === tab.id }"
        @click="activeTab = tab.id"
      >
        {{ tab.name }}
      </button>
    </div>

    <div class="filter-content">
      <div v-if="groups[activeTab]" class="rule-switch">
        <button v-for="(choice, i) in groups[activeTab]" :key="choice"
          :aria-pressed="choice === operation[activeTab]" @click="operation[activeTab] = choice">
          {{ ['全部满足', '任一满足', '排除'][i] }}
        </button>
      </div>
      <div v-show="activeTab === 'tags'" class="tag-panel">
        <div class="search-box">
          <input
            v-model="tagSearch"
            type="text"
            placeholder="搜索标签..."
            class="search-input"
          />
        </div>
        <div class="tags-grid">
          <span
            v-for="tag in filteredSortedTags"
            :key="tag.id"
            class="tag-item"
            :class="relationClass(tag.id, 'tags') || getTagType(tag.id)"
            @click="choose(tag.id)"
          >
            {{ tag.name }}
            <span v-if="showTagCount" class="count">({{ tag[tagCountKey] }})</span>
          </span>
        </div>
        <div v-if="filteredSortedTags.length === 0" class="empty-search-state">
          没有匹配的标签
        </div>
        <div v-if="operation.tags === 'includeTags'" class="filter-hint">
          <span class="hint-text">💡 单击添加，再次单击排除，第三次取消</span>
        </div>
      </div>

      <div v-show="activeTab === 'authors'" class="author-panel">
        <div class="search-box">
          <input
            v-model="authorSearch"
            type="text"
            :placeholder="isVideoMode ? '搜索演员...' : '搜索作者...'"
            class="search-input"
          />
        </div>
        <div class="authors-grid">
          <span
            v-for="author in filteredAuthors"
            :key="author"
            class="author-item"
            :class="relationClass(author, 'authors')"
            @click="choose(author)"
          >
            {{ author }}
          </span>
        </div>
      </div>

      <div v-show="activeTab === 'lists'" class="list-panel">
        <div class="lists-grid">
          <span
            v-for="list in lists"
            :key="list.id"
            class="list-item"
            :class="relationClass(list.id, 'lists')"
            @click="choose(list.id)"
          >
            {{ list.name }}
            <span class="count">({{ list.item_count }})</span>
          </span>
        </div>
      </div>

      <div v-show="activeTab === 'score'" class="score-panel">
        <div class="score-row">
          <span class="score-label">最低评分</span>
          <van-stepper
            :model-value="normalizedMinScore"
            :min="minScoreMin"
            :max="minScoreMax"
            :step="minScoreStep"
            @update:model-value="updateMinScore"
          />
        </div>
        <div class="score-hint">只显示评分不低于该值的内容</div>
      </div>

      <div v-show="activeTab === 'unread'" class="unread-panel">
        <span class="score-label">{{ isVideoMode ? '观看状态' : '阅读状态' }}</span>
        <div class="rule-switch">
          <button v-for="(label, value) in { unread: isVideoMode ? '未看' : '未读', ongoing: '进行中', finished: '已完成' }"
            :key="value" :aria-pressed="(unreadOnly ? 'unread' : rules.status) === value"
            @click="selectStatus(value)">{{ label }}</button>
        </div>
        <span class="score-label">书签</span>
        <div class="rule-switch">
          <button v-for="(label, value) in { yes: '有书签', no: '无书签' }" :key="value"
            :aria-pressed="rules.bookmark === value" @click="setRule('bookmark', rules.bookmark === value ? null : value)">
            {{ label }}
          </button>
        </div>
        <div v-if="!isVideoMode" class="range-row">
          <span>页数</span>
          <input aria-label="最少页数" placeholder="不限" type="number" min="1" :value="rules.minPages" @input="numberRule('minPages', $event)">
          至
          <input aria-label="最多页数" placeholder="不限" type="number" min="1" :value="rules.maxPages" @input="numberRule('maxPages', $event)">
        </div>
        <div v-if="rules.minPages > rules.maxPages" class="score-hint">最少页数不能大于最多页数</div>
        <label v-for="(label, key) in { addedDays: '最近导入', staleDays: '至少未访问' }" :key="key" class="range-row">
          <span>{{ label }}</span>
          <input type="number" min="1" placeholder="不限" :value="rules[key]" @input="numberRule(key, $event)">天
        </label>
      </div>
      <slot v-if="activeTab === 'extra'" name="extra" />
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch } from 'vue'

import { ruleLabels } from './mediaFilters'

const rules = defineModel('rules', { type: Object, default: () => ({}) })
const rulesSummary = computed(() => ruleLabels(rules.value, props.tags, props.lists))
const groups = {
  tags: ['includeTags', 'anyTags', 'excludeTags'],
  authors: ['allAuthors', 'selectedAuthors', 'excludeAuthors'],
  lists: ['allLists', 'selectedListIds', 'excludeLists']
}
const operation = ref({ tags: 'includeTags', authors: 'selectedAuthors', lists: 'selectedListIds' })

function setRule(key, value) {
  const next = { ...rules.value }
  if (value && (!Array.isArray(value) || value.length)) next[key] = value
  else delete next[key]
  rules.value = next
}

function numberRule(key, event) {
  setRule(key, Math.max(0, Math.trunc(Number(event.target.value))))
}

function selectStatus(value) {
  const old = props.unreadOnly ? 'unread' : rules.value.status
  updateUnreadOnly(false)
  setRule('status', old === value ? null : value)
}

function relationClass(id, tab) {
  const index = groups[tab].findIndex(key => (props[key] || rules.value[key])?.includes(id))
  if (index < 0) return ''
  if (tab === 'tags' && index !== 1) return getTagType(id)
  return index === 2 ? 'rule-excluded' : index === 0 ? 'rule-required' : 'rule-any'
}

function choose(id) {
  const tab = activeTab.value
  const choice = operation.value[tab]
  if (choice === 'includeTags' && !rules.value.anyTags?.includes(id)) return toggleTag(id)
  const next = { ...rules.value }
  for (const key of groups[tab]) {
    const old = props[key] || next[key] || []
    if (key !== choice && !old.includes(id)) continue
    const values = key === choice && !old.includes(id) ? [...old, id] : old.filter(x => x !== id)
    if (props[key]) emit('update:' + key, values)
    else if (values.length) next[key] = values
    else delete next[key]
  }
  rules.value = next
}

const props = defineProps({
  extraTab: String,
  extraActive: Boolean,
  tags: {
    type: Array,
    default: () => []
  },
  authors: {
    type: Array,
    default: () => []
  },
  lists: {
    type: Array,
    default: () => []
  },
  includeTags: {
    type: Array,
    default: () => []
  },
  excludeTags: {
    type: Array,
    default: () => []
  },
  selectedAuthors: {
    type: Array,
    default: () => []
  },
  selectedListIds: {
    type: Array,
    default: () => []
  },
  minScore: {
    type: Number,
    default: 0
  },
  minScoreMin: {
    type: Number,
    default: 0
  },
  minScoreMax: {
    type: Number,
    default: 10
  },
  minScoreStep: {
    type: Number,
    default: 0.5
  },
  unreadOnly: {
    type: Boolean,
    default: false
  },
  showTagCount: {
    type: Boolean,
    default: true
  },
  isVideoMode: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits([
  'clear',
  'update:includeTags',
  'update:excludeTags',
  'update:selectedAuthors',
  'update:selectedListIds',
  'update:minScore',
  'update:unreadOnly',
  'change'
])

const activeTab = ref('tags')
const tagSearch = ref('')
const authorSearch = ref('')


const tabs = computed(() => {
  const baseTabs = [
    { id: 'tags', name: '标签' },
    { id: 'authors', name: props.isVideoMode ? '演员' : '作者' },
    { id: 'lists', name: '清单' },
    { id: 'score', name: '最低评分' }
  ]
  baseTabs.push({ id: 'unread', name: '状态与范围' })
  if (props.extraTab) baseTabs.push({ id: 'extra', name: props.extraTab })
  return baseTabs
})

watch(tabs, (value) => {
  const hasActive = value.some(tab => tab.id === activeTab.value)
  if (!hasActive) {
    activeTab.value = 'tags'
  }
})

const hasSelection = computed(() => {
  return (
    rulesSummary.value.length ||
    props.extraActive ||
    props.includeTags.length > 0 ||
    props.excludeTags.length > 0 ||
    props.selectedAuthors.length > 0 ||
    props.selectedListIds.length > 0 ||
    normalizedMinScore.value > 0 ||
    props.unreadOnly
  )
})

const normalizedMinScore = computed(() => normalizeMinScoreValue(props.minScore))

const tagCountKey = computed(() => {
  return props.isVideoMode ? 'video_count' : 'comic_count'
})

function isRecentImportTag(tag) {
  const tagId = String(tag?.id || '').toLowerCase()
  const tagName = String(tag?.name || '').trim()
  return tagName === '最近导入' || tagId === 'tag_recent_import' || tagId === 'tag_video_recent_import'
}

const sortedTags = computed(() => {
  return [...props.tags].sort((a, b) => {
    const recentA = isRecentImportTag(a) ? 1 : 0
    const recentB = isRecentImportTag(b) ? 1 : 0
    if (recentA !== recentB) {
      return recentB - recentA
    }

    const countA = a[tagCountKey.value] || 0
    const countB = b[tagCountKey.value] || 0
    if (countA !== countB) {
      return countB - countA
    }

    return String(a?.name || '').localeCompare(String(b?.name || ''), 'zh-CN')
  })
})

const filteredSortedTags = computed(() => {
  const keyword = String(tagSearch.value || '').trim().toLowerCase()
  if (!keyword) {
    return sortedTags.value
  }
  return sortedTags.value.filter((tag) => {
    const name = String(tag?.name || '').toLowerCase()
    const id = String(tag?.id || '').toLowerCase()
    return name.includes(keyword) || id.includes(keyword)
  })
})

const selectedIncludeTags = computed(() => {
  return props.includeTags
    .map(id => props.tags.find(tag => tag.id === id))
    .filter(Boolean)
})

const selectedExcludeTags = computed(() => {
  return props.excludeTags
    .map(id => props.tags.find(tag => tag.id === id))
    .filter(Boolean)
})

const selectedLists = computed(() => {
  return props.selectedListIds
    .map(id => props.lists.find(list => list.id === id))
    .filter(Boolean)
})

const filteredAuthors = computed(() => {
  if (!authorSearch.value) return props.authors
  return props.authors.filter(author =>
    author.toLowerCase().includes(authorSearch.value.toLowerCase())
  )
})

function isIncludeTag(tagId) {
  return props.includeTags.includes(tagId)
}

function isExcludeTag(tagId) {
  return props.excludeTags.includes(tagId)
}

function getTagType(tagId) {
  if (isIncludeTag(tagId)) return 'success'
  if (isExcludeTag(tagId)) return 'danger'
  return ''
}

function toggleTag(tagId) {
  let newIncludeTags = [...props.includeTags]
  let newExcludeTags = [...props.excludeTags]

  if (isIncludeTag(tagId)) {
    newIncludeTags = newIncludeTags.filter(id => id !== tagId)
    newExcludeTags.push(tagId)
  } else if (isExcludeTag(tagId)) {
    newExcludeTags = newExcludeTags.filter(id => id !== tagId)
  } else {
    newIncludeTags.push(tagId)
  }

  emit('update:includeTags', newIncludeTags)
  emit('update:excludeTags', newExcludeTags)
  emitChange(newIncludeTags, newExcludeTags)
}

function removeIncludeTag(tagId) {
  const newIncludeTags = props.includeTags.filter(id => id !== tagId)
  emit('update:includeTags', newIncludeTags)
  emitChange(newIncludeTags, props.excludeTags)
}

function removeExcludeTag(tagId) {
  const newExcludeTags = props.excludeTags.filter(id => id !== tagId)
  emit('update:excludeTags', newExcludeTags)
  emitChange(props.includeTags, newExcludeTags)
}

function removeAuthor(author) {
  const newAuthors = props.selectedAuthors.filter(a => a !== author)
  emit('update:selectedAuthors', newAuthors)
  emitChange(props.includeTags, props.excludeTags, newAuthors)
}

function removeList(listId) {
  const newListIds = props.selectedListIds.filter(id => id !== listId)
  emit('update:selectedListIds', newListIds)
  emitChange(props.includeTags, props.excludeTags, props.selectedAuthors, newListIds)
}

function normalizeMinScoreValue(value) {
  const score = Number(value)
  if (!Number.isFinite(score) || score <= 0) {
    return 0
  }
  return score
}

function updateMinScore(value) {
  const nextScore = normalizeMinScoreValue(value)
  emit('update:minScore', nextScore)
  emitChange(props.includeTags, props.excludeTags, props.selectedAuthors, props.selectedListIds, nextScore)
}

function removeMinScore() {
  emit('update:minScore', 0)
  emitChange(props.includeTags, props.excludeTags, props.selectedAuthors, props.selectedListIds, 0)
}

function updateUnreadOnly(value) {
  const unreadOnly = Boolean(value)
  emit('update:unreadOnly', unreadOnly)
  emitChange(props.includeTags, props.excludeTags, props.selectedAuthors, props.selectedListIds, props.minScore, unreadOnly)
}

function removeUnreadOnly() {
  emit('update:unreadOnly', false)
  emitChange(props.includeTags, props.excludeTags, props.selectedAuthors, props.selectedListIds, props.minScore, false)
}

function emitChange(
  includeTags,
  excludeTags,
  authors = props.selectedAuthors,
  listIds = props.selectedListIds,
  minScore = props.minScore,
  unreadOnly = props.unreadOnly
) {
  emit('change', {
    includeTags,
    excludeTags,
    authors,
    listIds,
    minScore: normalizeMinScoreValue(minScore),
    unreadOnly: Boolean(unreadOnly)
  })
}

function handleClear() {
  rules.value = {}
  emit('clear')
  emit('update:includeTags', [])
  emit('update:excludeTags', [])
  emit('update:selectedAuthors', [])
  emit('update:selectedListIds', [])
  emit('update:minScore', 0)
  emit('update:unreadOnly', false)
  emit('change', {
    includeTags: [],
    excludeTags: [],
    authors: [],
    listIds: [],
    minScore: 0,
    unreadOnly: false
  })
}
</script>

<style scoped>
.rule-switch, .range-row { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--text-secondary); }
.rule-switch { padding: 4px; background: var(--surface-3); border-radius: 12px; }
.filter-content > .rule-switch { margin-bottom: 12px; }
.rule-switch button, .range-row input { flex: 1; min-width: 0; min-height: 36px; border-radius: 9px; border: 1px solid transparent; color: inherit; background: transparent; }
.rule-switch button { cursor: pointer; padding: 4px; }
.rule-switch button[aria-pressed=true], .range-row input { border-color: var(--border-soft); background: var(--surface-1); color: var(--brand-500); }
.range-row input { padding: 0 10px; }
.range-row span { min-width: 5em; }
.filter-content .rule-required { color: #12966e; border-color: currentColor; }
.filter-content .rule-excluded { color: #e25365; border-color: currentColor; }
.filter-content .rule-any { color: var(--brand-500); border-color: currentColor; }
button.selected-badge { border: 0; cursor: pointer; overflow-wrap: anywhere; white-space: normal; }

.advanced-filter {
  background: var(--surface-2);
  border-radius: 12px;
  padding: 16px;
  border: 1px solid var(--border-soft);
  box-shadow: 0 8px 20px rgba(2, 8, 18, 0.32);
}

.filter-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.filter-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-strong);
}

.btn-clear {
  padding: 4px 12px;
  border: 1px solid var(--border-soft);
  border-radius: 6px;
  background: var(--surface-3);
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.2s;
}

.btn-clear:hover {
  background: var(--action-hover-bg);
  color: var(--text-primary);
}

.selected-items {
  margin-bottom: 16px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--border-soft);
}

.selected-section {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 10px;
}

.selected-section:last-child {
  margin-bottom: 0;
}

.section-label {
  font-size: 13px;
  color: var(--text-tertiary);
  white-space: nowrap;
  padding-top: 4px;
}

.items-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  flex: 1;
}

.selected-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 16px;
  font-size: 13px;
  background: var(--surface-3);
  color: var(--text-primary);
}

.selected-badge.success {
  background: rgba(89, 160, 255, 0.18);
  color: #8fc3ff;
}

.selected-badge.danger {
  background: rgba(222, 91, 109, 0.2);
  color: #ff4d4f;
}

.selected-badge.primary {
  background: rgba(82, 196, 26, 0.2);
  color: #52c41a;
}

.selected-badge.warning {
  background: rgba(250, 173, 20, 0.22);
  color: #faad14;
}

.selected-badge.info {
  background: rgba(82, 196, 26, 0.2);
  color: #52c41a;
}

.close-btn {
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
}

.filter-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border-soft);
  padding-bottom: 12px;
}

.tab-btn {
  white-space: nowrap;
  padding: 6px 16px;
  border: 1px solid var(--border-soft);
  border-radius: 20px;
  background: var(--surface-3);
  color: var(--text-secondary);
  font-size: 14px;
  cursor: pointer;
  transition: all 0.2s;
}

.tab-btn:hover {
  background: var(--action-hover-bg);
}

@media (max-width: 560px) {
  .filter-tabs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
  .tab-btn { font-size: 13px; padding: 8px 2px; }
}

.tab-btn.active {
  border-color: var(--brand-500);
  background: var(--brand-500);
  color: #fff;
}

.filter-content {
  min-height: 200px;
}

.tag-panel,
.author-panel,
.list-panel,
.score-panel,
.unread-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.score-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}

.score-label {
  font-size: 14px;
  color: var(--text-primary);
}

.score-hint {
  font-size: 12px;
  color: var(--text-tertiary);
}

.tags-grid,
.authors-grid,
.lists-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 280px;
  overflow-y: auto;
}

.tag-item,
.author-item,
.list-item {
  padding: 6px 14px;
  border-radius: 16px;
  font-size: 13px;
  cursor: pointer;
  background: var(--surface-3);
  color: var(--text-primary);
  transition: all 0.2s;
}

.tag-item:hover,
.author-item:hover,
.list-item:hover {
  background: var(--action-hover-bg);
}

.tag-item.success {
  background: rgba(89, 160, 255, 0.18);
  color: #8fc3ff;
}

.tag-item.danger {
  background: rgba(222, 91, 109, 0.2);
  color: #ff4d4f;
}

.author-item.selected,
.list-item.selected {
  border-color: var(--brand-500);
  background: var(--brand-500);
  color: #fff;
}

.count {
  font-size: 11px;
  color: var(--text-tertiary);
  margin-left: 4px;
}

.search-box {
  margin-bottom: 8px;
}

.search-input {
  width: 100%;
  padding: 8px 12px;
  border: 1px solid var(--border-soft);
  background: var(--surface-3);
  color: var(--text-primary);
  border-radius: 8px;
  font-size: 14px;
  outline: none;
  transition: all 0.2s;
}

.search-input:focus {
  border-color: var(--brand-500);
  box-shadow: 0 0 0 2px rgba(89, 160, 255, 0.2);
}

.filter-hint {
  padding-top: 12px;
  border-top: 1px solid var(--border-soft);
}

.empty-search-state {
  padding: 8px 0 2px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.hint-text {
  font-size: 12px;
  color: var(--text-tertiary);
}

.tags-grid::-webkit-scrollbar,
.authors-grid::-webkit-scrollbar,
.lists-grid::-webkit-scrollbar {
  width: 4px;
}

.tags-grid::-webkit-scrollbar-track,
.authors-grid::-webkit-scrollbar-track,
.lists-grid::-webkit-scrollbar-track {
  background: transparent;
}

.tags-grid::-webkit-scrollbar-thumb,
.authors-grid::-webkit-scrollbar-thumb,
.lists-grid::-webkit-scrollbar-thumb {
  background: rgba(122, 148, 205, 0.4);
  border-radius: 2px;
}

@media (max-width: 768px) {
  .advanced-filter {
    padding: 12px;
  }
}
</style>
