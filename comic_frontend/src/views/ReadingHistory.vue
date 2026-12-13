<template>
  <div class="history-page desktop-page-shell">
    <van-nav-bar title="阅读记录" left-text="返回" left-arrow @click-left="$router.back()" />

    <section class="history-hero">
      <div>
        <p class="eyebrow">{{ isVideoMode ? 'Video History' : 'Comic History' }}</p>
        <h1>阅读记录</h1>
        <p class="subtitle">最近访问保留 30 条，也可继续上次进度或管理书签。</p>
      </div>
      <ModeSwitch class="history-mode-switch" />
    </section>

    <section class="history-panel">
      <van-tabs v-model:active="activeTab" animated class="history-tabs">
        <van-tab title="最近访问" />
        <van-tab :title="isVideoMode ? '继续播放' : '继续阅读'" />
        <van-tab title="书签" />
      </van-tabs>

      <div class="panel-header">
        <div>
          <h2>{{ sectionTitle }}</h2>
          <span>{{ visibleItems.length }}{{ activeTab === 0 ? ' / 30' : '' }}</span>
        </div>
        <van-button size="small" round plain icon="replay" :loading="busy" @click="reload">刷新</van-button>
      </div>

      <div v-if="activeTab !== 0" class="source-filters" aria-label="筛选来源">
        <button
          v-for="option in sourceOptions"
          :key="option.value"
          type="button"
          class="filter-chip"
          :class="{ active: selectedSource === option.value }"
          @click="selectedSource = option.value"
        >{{ option.label }}</button>
      </div>

      <div v-if="busy && visibleItems.length === 0" class="loading-state">
        <van-loading size="24px">加载记录...</van-loading>
      </div>
      <van-empty v-else-if="visibleItems.length === 0" class="history-empty" image="search" :description="emptyText" />

      <div v-else class="history-grid" :class="{ 'video-mode': isVideoMode }">
        <article v-for="item in visibleItems" :key="itemKey(item)" class="history-card">
          <button type="button" class="card-main" @click="openItem(item)">
            <div class="cover-wrap">
              <img :src="getCoverUrl(item)" :alt="item.title || item.content_id || item.id" loading="lazy" />
              <span class="source-badge" :class="item.source">{{ item.source === 'preview' ? '预览' : '本地' }}</span>
            </div>
            <div class="card-body">
              <h3>{{ item.title || item.content_id || item.id }}</h3>
              <p v-if="activeTab === 0" class="meta-line">{{ isVideoMode ? (item.code || primaryActors(item) || '视频') : (item.author || '未知作者') }}</p>
              <p v-else class="position-line">{{ positionLabel(item) }}</p>
              <div v-if="activeTab === 1" class="progress-track" :aria-label="`进度 ${progressPercent(item)}%`">
                <span :style="{ width: `${progressPercent(item)}%` }" />
              </div>
              <p v-if="activeTab === 2 && item.note" class="note-preview">{{ item.note }}</p>
              <div class="card-footer">
                <span v-if="activeTab === 0 && item.score" class="score">{{ item.score }} 分</span>
                <span>{{ formatVisitedAt(item.visited_at || item.updated_at) }}</span>
              </div>
            </div>
          </button>
          <div v-if="activeTab !== 0" class="card-actions">
            <van-button v-if="activeTab === 1" size="mini" plain @click="openItem(item)">继续{{ isVideoMode ? '播放' : '阅读' }}</van-button>
            <van-button v-if="activeTab === 2" size="mini" plain @click="editBookmark(item)">编辑备注</van-button>
            <van-button size="mini" plain type="danger" @click="removeItem(item)">{{ activeTab === 1 ? '移除记录' : '删除书签' }}</van-button>
          </div>
        </article>
      </div>
    </section>

    <van-dialog v-model:show="noteDialogVisible" title="编辑书签备注" show-cancel-button :before-close="beforeSaveNote">
      <van-field v-model="editingNote" type="textarea" rows="3" maxlength="500" show-word-limit placeholder="写下这处书签的备注" />
    </van-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { showToast } from 'vant'
import ModeSwitch from '@/components/common/ModeSwitch.vue'
import { useHistoryStore, useModeStore } from '@/stores'
import { buildCoverUrl } from '@/api/image'
import { historyApi } from '@/api/history'

const router = useRouter()
const modeStore = useModeStore()
const historyStore = useHistoryStore()
const activeTab = ref(0)
const positions = ref([])
const busy = ref(false)
const reloadSequence = ref(0)
const selectedSource = ref('all')
const noteDialogVisible = ref(false)
const editingNote = ref('')
const editingBookmark = ref(null)

const isVideoMode = computed(() => modeStore.isVideoMode)
const contentType = computed(() => isVideoMode.value ? 'video' : 'comic')
const modeLabel = computed(() => isVideoMode.value ? '视频' : '漫画')
const recentItems = computed(() => isVideoMode.value ? historyStore.videoItems : historyStore.comicItems)
const sourceOptions = [
  { value: 'all', label: '全部来源' },
  { value: 'local', label: '本地' },
  { value: 'preview', label: '预览' }
]
const visibleItems = computed(() => {
  const kind = activeTab.value === 1 ? 'resume' : 'bookmark'
  const items = activeTab.value === 0
    ? recentItems.value
    : positions.value.filter(item => item.content_type === contentType.value && item.kind === kind)
  if (activeTab.value === 0 || selectedSource.value === 'all') return items
  return items.filter(item => item.source === selectedSource.value)
})
const sectionTitle = computed(() => activeTab.value === 0 ? `${modeLabel.value}记录` : activeTab.value === 1 ? `继续${modeLabel.value === '视频' ? '播放' : '阅读'}` : `${modeLabel.value}书签`)
const emptyText = computed(() => activeTab.value === 0 ? `还没有${modeLabel.value}访问记录` : activeTab.value === 1 ? `还没有待继续的${modeLabel.value}记录` : `还没有${modeLabel.value}书签`)

function primaryActors(item) {
  return Array.isArray(item?.actors) ? item.actors.slice(0, 2).join(' / ') : ''
}

function getCoverUrl(item) {
  return buildCoverUrl(item.cover_path || item)
}

function formatVisitedAt(value) {
  const raw = String(value || '').trim()
  if (!raw) return '刚刚访问'
  const normalized = raw.replace('T', ' ')
  return normalized.length > 16 ? normalized.slice(0, 16) : normalized
}

function itemKey(item) {
  return `${item.kind || 'recent'}-${item.content_type || contentType.value}-${item.source}-${item.content_id || item.id}-${item.part || 0}-${item.position || 0}`
}

function positionLabel(item) {
  if (item.content_type === 'comic') {
    const chapter = item.chapter ? `${item.chapter} · ` : ''
    return `${chapter}第 ${Math.max(1, Number(item.position) || 1)} 页${item.total ? ` / ${item.total} 页` : ''}`
  }
  const seconds = Math.max(0, Number(item.position) || 0)
  const longForm = seconds >= 3600 || Number(item.total) >= 3600
  const time = formatDuration(seconds, longForm)
  return `${item.part ? `第 ${Number(item.part) + 1} 段 · ` : ''}${time}${item.total ? ` / ${formatDuration(item.total, longForm)}` : ''}`
}

function formatDuration(value, longForm = false) {
  const seconds = Math.max(0, Number(value) || 0)
  if (longForm) {
    const hours = Math.floor(seconds / 3600)
    const minutes = Math.floor((seconds % 3600) / 60)
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
  }
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
}

function progressPercent(item) {
  const total = Number(item.total) || 0
  if (total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((Number(item.position || 0) / total) * 100)))
}

function openItem(item) {
  const id = item.content_id || item.id
  if (!id) return
  const video = (item.content_type || contentType.value) === 'video'
  const source = item.source === 'preview' ? 'preview' : 'local'
  const isPosition = item.kind === 'resume' || item.kind === 'bookmark'
  const name = video
    ? (source === 'preview' ? 'VideoRecommendationDetail' : 'VideoDetail')
    : isPosition
      ? (source === 'preview' ? 'RecommendationReader' : 'ComicReader')
      : (source === 'preview' ? 'RecommendationDetail' : 'ComicDetail')
  const query = isPosition
    ? (video ? { t: String(item.position || 0), part: String(item.part || 0), play: '1' } : { page: String(Math.max(1, Number(item.position) || 1)) })
    : {}
  router.push({ name, params: { id }, query })
}

async function reload() {
  const requestId = ++reloadSequence.value
  const requestedContentType = contentType.value
  const requestedTab = activeTab.value
  busy.value = true
  try {
    if (requestedTab === 0) {
      await historyStore.fetchHistory(requestedContentType)
    } else {
      const kind = requestedTab === 1 ? 'resume' : 'bookmark'
      const response = await historyApi.positions({ content_type: requestedContentType, kind })
      if (requestId !== reloadSequence.value) return
      if (response?.code === 200) {
        const incoming = response.data?.items || []
        positions.value = [
          ...positions.value.filter(item => item.content_type !== requestedContentType || item.kind !== kind),
          ...incoming
        ]
      }
    }
  } catch {
    if (requestId === reloadSequence.value) showToast('记录加载失败，请稍后重试')
  } finally {
    if (requestId === reloadSequence.value) busy.value = false
  }
}

async function removeItem(item) {
  const payload = { kind: item.kind, content_type: item.content_type, source: item.source, content_id: String(item.content_id), position: Number(item.position) || 0, total: Number(item.total) || 0, part: Number(item.part) || 0, ...(item.note !== undefined ? { note: item.note } : {}) }
  try {
    const response = await historyApi.removePosition(payload)
    if (response?.code === 200) {
      positions.value = positions.value.filter(entry => itemKey(entry) !== itemKey(item))
      showToast(item.kind === 'resume' ? '已移除续看记录' : '已删除书签')
    } else showToast('操作失败，请稍后重试')
  } catch {
    showToast('操作失败，请稍后重试')
  }
}

function editBookmark(item) {
  editingBookmark.value = item
  editingNote.value = item.note || ''
  noteDialogVisible.value = true
}

async function beforeSaveNote(action) {
  if (action !== 'confirm') return true
  const item = editingBookmark.value
  if (!item) return true
  const payload = { kind: 'bookmark', content_type: item.content_type, source: item.source, content_id: String(item.content_id), position: Number(item.position) || 0, total: Number(item.total) || 0, part: Number(item.part) || 0, ...(item.chapter !== undefined ? { chapter: item.chapter } : {}), note: editingNote.value.trim() }
  try {
    const response = await historyApi.savePosition(payload)
    if (response?.code === 200) {
      const saved = response.data
      positions.value = positions.value.map(entry => itemKey(entry) === itemKey(item) ? { ...entry, ...payload, ...(saved || {}) } : entry)
      return true
    }
  } catch {
    // Keep the dialog open so the note can be retried.
  }
  showToast('备注保存失败，请稍后重试')
  return false
}

onMounted(reload)
watch([contentType, activeTab], (next, previous) => {
  if (next[0] !== previous[0]) selectedSource.value = 'all'
  reload()
})
</script>

<style scoped>
.history-page { padding: 14px 16px 24px; }
.history-page :deep(.van-nav-bar) { margin-bottom: 12px; }
.history-hero { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: clamp(16px, 3vw, 26px); border: 1px solid var(--border-soft); border-radius: 24px; background: radial-gradient(circle at 12% 18%, rgba(80, 134, 255, .18), transparent 32%), linear-gradient(135deg, var(--surface-2), var(--surface-1)); box-shadow: var(--shadow-sm); }
.eyebrow { margin: 0 0 6px; color: var(--brand-600); font-size: 12px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.history-hero h1, .panel-header h2, .history-card h3 { margin: 0; }
.history-hero h1 { color: var(--text-primary); font-size: clamp(24px, 4vw, 34px); line-height: 1.15; }
.subtitle { margin: 8px 0 0; color: var(--text-secondary); font-size: 14px; line-height: 1.6; }
.history-mode-switch { flex: 0 0 auto; }
.history-panel { margin-top: 16px; padding: clamp(12px, 2vw, 18px); border: 1px solid var(--border-soft); border-radius: 22px; background: var(--surface-2); box-shadow: var(--shadow-xs); }
.history-tabs { margin: -4px 0 14px; }
.history-tabs :deep(.van-tabs__wrap) { border-bottom: 1px solid var(--border-soft); }
.panel-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.panel-header h2 { color: var(--text-primary); font-size: 18px; }
.panel-header span { display: inline-block; margin-top: 4px; color: var(--text-tertiary); font-size: 12px; }
.source-filters { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 14px; }
.filter-chip { padding: 6px 12px; border: 1px solid var(--border-soft); border-radius: 999px; background: var(--surface-1); color: var(--text-secondary); font: inherit; font-size: 12px; cursor: pointer; }
.filter-chip.active { border-color: var(--brand-600); background: color-mix(in srgb, var(--brand-600) 10%, var(--surface-1)); color: var(--brand-600); }
.loading-state, .history-empty { padding: 46px 0; }
.history-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 14px; }
.history-grid.video-mode { grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); }
.history-card { overflow: hidden; border: 1px solid var(--border-soft); border-radius: 18px; background: var(--surface-1); box-shadow: var(--shadow-xs); transition: transform .18s ease, box-shadow .18s ease, border-color .18s ease; }
.history-card:hover { border-color: rgba(80, 134, 255, .45); box-shadow: var(--shadow-sm); transform: translateY(-2px); }
.card-main { display: block; width: 100%; padding: 0; border: 0; background: transparent; color: inherit; text-align: left; cursor: pointer; }
.cover-wrap { position: relative; aspect-ratio: 3 / 4; background: var(--surface-3, rgba(148, 163, 184, .12)); }
.video-mode .cover-wrap { aspect-ratio: 16 / 10; }
.cover-wrap img { display: block; width: 100%; height: 100%; object-fit: cover; }
.source-badge { position: absolute; top: 8px; left: 8px; padding: 3px 8px; border-radius: 999px; background: rgba(15, 23, 42, .66); color: #fff; font-size: 11px; backdrop-filter: blur(8px); }
.source-badge.preview { background: rgba(37, 99, 235, .78); }
.card-body { padding: 10px 11px 8px; }
.history-card h3 { min-height: 38px; color: var(--text-primary); font-size: 14px; line-height: 1.35; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.meta-line, .position-line, .note-preview { margin: 7px 0 0; min-height: 18px; color: var(--text-secondary); font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.progress-track { height: 4px; margin-top: 10px; overflow: hidden; border-radius: 999px; background: var(--surface-3, rgba(148, 163, 184, .2)); }
.progress-track span { display: block; height: 100%; border-radius: inherit; background: var(--brand-600); }
.note-preview { color: var(--text-tertiary); }
.card-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 9px; color: var(--text-tertiary); font-size: 11px; }
.score { color: var(--brand-600); font-weight: 700; }
.card-actions { display: flex; justify-content: flex-end; gap: 8px; padding: 2px 10px 10px; }
@media (max-width: 640px) {
  .history-page { padding: 10px 10px 18px; }
  .history-hero { align-items: flex-start; flex-direction: column; border-radius: 20px; }
  .history-grid, .history-grid.video-mode { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .card-actions { flex-wrap: wrap; }
}
</style>
