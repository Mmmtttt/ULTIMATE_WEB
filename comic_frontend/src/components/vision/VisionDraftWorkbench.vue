<template>
  <div class="vision-workbench">
      <header class="vision-workbench-head">
        <div class="vision-workbench-title">
          <h2>待确认识别结果</h2>
          <p>共 {{ totalCount }} 本 · 每页 {{ pageSize }} 本</p>
        </div>
      </header>

      <div class="vision-workbench-toolbar">
        <van-checkbox
          :model-value="allSelected"
          shape="square"
          @update:model-value="toggleSelectAll"
        >
          全选漫画
        </van-checkbox>
        <span class="vision-selected-count">已选 {{ selectedCount }} 本</span>
        <div class="vision-workbench-actions">
          <van-button
            size="small"
            type="primary"
            round
            :loading="busy"
            :disabled="!selectedCount || busy || Boolean(busyItemId)"
            @click="applySelected"
          >
            批量写回（{{ selectedCount }}）
          </van-button>
          <van-button
            size="small"
            plain
            round
            :loading="busy"
            :disabled="!selectedCount || busy || Boolean(busyItemId)"
            @click="clearSelected"
          >
            批量清除
          </van-button>
          <van-button
            size="small"
            plain
            round
            :loading="loading"
            :disabled="busy || Boolean(busyItemId)"
            @click="loadDrafts"
          >
            刷新
          </van-button>
        </div>
      </div>

      <div class="vision-workbench-body">
        <div v-if="loading" class="vision-workbench-empty">正在读取识别结果…</div>
        <div v-else-if="!items.length" class="vision-workbench-empty">当前没有待确认的识别结果</div>
        <template v-else>
          <div v-if="totalPages > 1" class="vision-pager vision-pager-top">
            <van-button
              size="small"
              plain
              round
              :disabled="currentPage <= 1"
              @click="goPage(currentPage - 1)"
            >
              上一页
            </van-button>
            <span>第 {{ currentPage }} / {{ totalPages }} 页</span>
            <van-button
              size="small"
              plain
              round
              :disabled="currentPage >= totalPages"
              @click="goPage(currentPage + 1)"
            >
              下一页
            </van-button>
          </div>
          <article
            v-for="item in pageItems"
            :key="item.comic_id"
            class="vision-review-card"
          >
            <div class="vision-review-head">
              <van-checkbox v-model="item.selected" shape="square" />
              <button
                type="button"
                class="vision-review-cover"
                :aria-label="`查看 ${item.title} 封面大图`"
                @click="previewDraftCover(item)"
              >
                <img
                  v-if="draftCoverUrl(item) && !item.coverFailed"
                  :src="draftCoverUrl(item)"
                  :alt="item.title"
                  loading="lazy"
                  @error="item.coverFailed = true"
                />
                <div v-else class="vision-cover-fallback">
                  <van-icon name="photo-o" size="20" />
                </div>
                <span
                  v-if="draftCoverUrl(item) && !item.coverFailed"
                  class="vision-cover-zoom"
                >
                  <van-icon name="eye-o" size="12" />
                </span>
              </button>
              <div class="vision-review-title">
                <strong>{{ item.title }}</strong>
                <span>{{ item.comic_id }} · {{ item.model || '未记录模型' }} · {{ item.sampled_count }} 页</span>
              </div>
              <div class="vision-review-actions">
                <van-button
                  size="mini"
                  plain
                  round
                  icon="eye-o"
                  :disabled="item.comic_exists === false"
                  @click="openComic(item)"
                >
                  看原漫画
                </van-button>
                <van-button
                  size="mini"
                  type="primary"
                  round
                  :loading="busyItemId === item.comic_id"
                  :disabled="busy"
                  @click="applyItem(item)"
                >
                  写回
                </van-button>
                <van-button
                  size="mini"
                  plain
                  round
                  :loading="busyItemId === item.comic_id"
                  :disabled="busy"
                  @click="clearItem(item)"
                >
                  清除
                </van-button>
              </div>
            </div>

            <div class="vision-edit-grid">
              <van-field
                v-model="item.vibe"
                type="textarea"
                label="气质梗概"
                placeholder="手动调整 vibe"
                :autosize="{ minHeight: 84, maxHeight: 220 }"
              />
              <van-field
                v-model="item.catalog"
                type="textarea"
                label="收录速览"
                placeholder="手动调整 catalog"
                :autosize="{ minHeight: 84, maxHeight: 220 }"
              />
            </div>

            <section class="vision-tag-section">
              <div class="vision-tag-head">
                <strong>AI 标签草稿</strong>
                <span>已选 {{ countSelected(item.aiTags) }} / {{ item.aiTags.length }}</span>
              </div>
              <div v-if="item.aiTags.length" class="vision-tag-list">
                <button
                  v-for="tag in item.aiTags"
                  :key="tag.key"
                  type="button"
                  class="vision-tag-chip"
                  :class="{ selected: tag.selected }"
                  :aria-pressed="tag.selected"
                  @click="toggleAiTag(item, tag)"
                >
                  {{ tag.name }}
                  <small v-if="tag.kind">{{ tag.kind }}</small>
                </button>
              </div>
              <p v-else class="vision-tag-empty">模型没有生成标签</p>
            </section>

            <section class="vision-tag-section">
              <div class="vision-tag-head">
                <strong>当前已有标签</strong>
                <span>已选 {{ countSelected(item.existingTags) }} / {{ item.existingTags.length }}</span>
              </div>
              <div v-if="item.existingTags.length" class="vision-tag-list">
                <button
                  v-for="tag in item.existingTags"
                  :key="tag.key"
                  type="button"
                  class="vision-tag-chip"
                  :class="{ selected: tag.selected }"
                  :aria-pressed="tag.selected"
                  @click="toggleExistingTag(item, tag)"
                >
                  {{ tag.name }}
                  <small v-if="tag.kind">{{ tag.kind }}</small>
                </button>
              </div>
              <p v-else class="vision-tag-empty">当前漫画没有已有标签</p>
            </section>

            <p class="vision-review-hint">
              写回时只保存上方选中的标签；未选中的已有标签会从这本漫画中移除。
            </p>
          </article>

          <div v-if="totalPages > 1" class="vision-pager">
            <van-button
              size="small"
              plain
              round
              :disabled="currentPage <= 1"
              @click="goPage(currentPage - 1)"
            >
              上一页
            </van-button>
            <span>第 {{ currentPage }} / {{ totalPages }} 页</span>
            <van-button
              size="small"
              plain
              round
              :disabled="currentPage >= totalPages"
              @click="goPage(currentPage + 1)"
            >
              下一页
            </van-button>
          </div>
        </template>
      </div>
    </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { showConfirmDialog, showFailToast, showImagePreview, showSuccessToast } from 'vant'
import { useRouter } from 'vue-router'
import { semanticApi } from '@/api/semantic'
import { getCoverUrl } from '@/utils'

const props = defineProps({
  refreshKey: {
    type: [String, Number],
    default: 0,
  },
})
const emit = defineEmits(['changed'])
const router = useRouter()

const PAGE_SIZE = 20
const pageSize = PAGE_SIZE

const items = ref([])
const loading = ref(false)
const busy = ref(false)
const busyItemId = ref('')
const currentPage = ref(1)

const totalCount = computed(() => items.value.length)
const totalPages = computed(() => Math.max(1, Math.ceil(totalCount.value / pageSize)))
const pageItems = computed(() => {
  const start = (currentPage.value - 1) * pageSize
  return items.value.slice(start, start + pageSize)
})
const selectedCount = computed(() => items.value.filter(item => item.selected).length)
const allSelected = computed(() => totalCount.value > 0 && selectedCount.value === totalCount.value)

function normalizeDraft(raw) {
  const source = raw?.draft || {}
  const aiTags = (Array.isArray(source.tags) ? source.tags : [])
    .map((tag, index) => {
      if (typeof tag === 'string') {
        return { key: `ai-${index}-${tag}`, name: String(tag).trim(), kind: '', selected: true }
      }
      return {
        key: `ai-${index}-${tag?.name || ''}`,
        name: String(tag?.name || '').trim(),
        kind: String(tag?.kind || '').trim(),
        selected: true,
      }
    })
    .filter(tag => tag.name)
  const existingTags = (Array.isArray(raw?.existing_tags) ? raw.existing_tags : [])
    .map((tag, index) => ({
      key: `existing-${tag?.id || index}`,
      id: String(tag?.id || ''),
      name: String(tag?.name || '').trim(),
      kind: String(tag?.kind || '').trim(),
      selected: true,
    }))
    .filter(tag => tag.id || tag.name)

  return {
    comic_id: String(raw?.comic_id || ''),
    title: String(raw?.current_title || raw?.title || raw?.comic_id || ''),
    model: String(raw?.model || ''),
    sampled_count: Number(raw?.sampled_count || 0),
    cover_path: String(raw?.cover_path || ''),
    coverFailed: false,
    comic_exists: raw?.comic_exists !== false,
    vibe: String(source.vibe || ''),
    catalog: String(source.catalog || ''),
    aiTags,
    existingTags,
    selected: false,
  }
}

function draftCoverUrl(item) {
  return getCoverUrl(item?.cover_path || '')
}

function previewDraftCover(item) {
  const url = draftCoverUrl(item)
  if (!url || item?.coverFailed) {
    showFailToast('这本漫画没有可预览的封面')
    return
  }
  showImagePreview({
    images: [url],
    startPosition: 0,
    closeable: true,
    showIndex: false,
    doubleScale: true,
    maxZoom: 4,
    teleport: 'body',
  })
}

function openComic(item) {
  if (!item?.comic_id) return
  if (item.comic_exists === false) {
    showFailToast('原漫画已不存在')
    return
  }
  router.push({ name: 'ComicDetail', params: { id: item.comic_id } })
}

async function loadDrafts() {
  loading.value = true
  try {
    const previousPage = currentPage.value
    const res = await semanticApi.listDrafts()
    if (res?.code !== 200) {
      showFailToast(res?.msg || '读取识别结果失败')
      return
    }
    items.value = (res.data?.drafts || []).map(normalizeDraft)
    currentPage.value = Math.min(
      Math.max(1, previousPage),
      Math.max(1, Math.ceil(items.value.length / pageSize)),
    )
  } catch {
    showFailToast('读取识别结果失败')
  } finally {
    loading.value = false
  }
}

function goPage(page) {
  currentPage.value = Math.min(Math.max(1, page), totalPages.value)
}

function toggleSelectAll(value) {
  const selected = Boolean(value)
  items.value.forEach(item => {
    item.selected = selected
  })
}

function countSelected(tags) {
  return (tags || []).filter(tag => tag.selected).length
}

function normalizeTagName(name) {
  return String(name || '').trim().toLowerCase()
}

function toggleAiTag(item, tag) {
  const next = !tag.selected
  tag.selected = next
  const name = normalizeTagName(tag.name)
  if (!name) return
  item.existingTags.forEach(existing => {
    if (normalizeTagName(existing.name) === name) existing.selected = next
  })
}

function toggleExistingTag(item, tag) {
  const next = !tag.selected
  tag.selected = next
  const name = normalizeTagName(tag.name)
  if (!name) return
  item.aiTags.forEach(ai => {
    if (normalizeTagName(ai.name) === name) ai.selected = next
  })
}

function buildAccept(item) {
  const tags = [
    ...item.aiTags
      .filter(tag => tag.selected)
      .map(tag => ({ name: tag.name, kind: tag.kind || '题材' })),
    ...item.existingTags
      .filter(tag => tag.selected)
      .map(tag => ({ id: tag.id, name: tag.name, kind: tag.kind || '题材' })),
  ]
  return {
    vibe_text: item.vibe,
    catalog_text: item.catalog,
    tags,
    replace_tags: true,
  }
}

function removeItems(ids) {
  if (!ids?.size) return
  items.value = items.value.filter(item => !ids.has(item.comic_id))
  if (currentPage.value > totalPages.value) {
    currentPage.value = totalPages.value
  }
}

async function confirmAction(message, title) {
  try {
    await showConfirmDialog({
      title,
      message,
      confirmButtonText: '确定',
      cancelButtonText: '取消',
    })
    return true
  } catch {
    return false
  }
}

async function applyItem(item) {
  if (busy.value || busyItemId.value) return
  busyItemId.value = item.comic_id
  try {
    const res = await semanticApi.applyDraft(item.comic_id, buildAccept(item))
    if (res?.code !== 200) {
      showFailToast(res?.msg || '写回失败')
      return
    }
    removeItems(new Set([item.comic_id]))
    emit('changed')
    showSuccessToast('已写回漫画元数据')
  } catch {
    showFailToast('写回失败')
  } finally {
    busyItemId.value = ''
  }
}

async function clearItem(item) {
  if (busy.value || busyItemId.value) return
  const ok = await confirmAction('清除后这条识别结果将无法恢复。', '清除识别结果')
  if (!ok) return
  busyItemId.value = item.comic_id
  try {
    const res = await semanticApi.deleteDraft(item.comic_id)
    if (res?.code !== 200) {
      showFailToast(res?.msg || '清除失败')
      return
    }
    removeItems(new Set([item.comic_id]))
    emit('changed')
    showSuccessToast('已清除识别结果')
  } catch {
    showFailToast('清除失败')
  } finally {
    busyItemId.value = ''
  }
}

async function applySelected() {
  const selected = items.value.filter(item => item.selected)
  if (!selected.length || busy.value || busyItemId.value) return
  const ok = await confirmAction(
    `将写回 ${selected.length} 本漫画。未选中的已有标签会从这些漫画中移除。`,
    '批量写回识别结果',
  )
  if (!ok) return
  busy.value = true
  try {
    const res = await semanticApi.applyDraftsBatch(
      selected.map(item => ({ comic_id: item.comic_id, accept: buildAccept(item) })),
    )
    if (res?.code !== 200) {
      showFailToast(res?.msg || '批量写回失败')
      return
    }
    const result = res.data || {}
    removeItems(new Set(result.applied_ids || []))
    emit('changed')
    if (result.failed) {
      showFailToast(res.msg || `已写回 ${result.applied || 0} 本，失败 ${result.failed} 本`)
    } else {
      showSuccessToast(res.msg || `已写回 ${result.applied || 0} 本`)
    }
  } catch {
    showFailToast('批量写回失败')
  } finally {
    busy.value = false
  }
}

async function clearSelected() {
  const selectedIds = items.value.filter(item => item.selected).map(item => item.comic_id)
  if (!selectedIds.length || busy.value || busyItemId.value) return
  const ok = await confirmAction(
    `将清除 ${selectedIds.length} 条识别结果，清除后无法恢复。`,
    '批量清除识别结果',
  )
  if (!ok) return
  busy.value = true
  try {
    const res = await semanticApi.clearDraftsBatch(selectedIds)
    if (res?.code !== 200) {
      showFailToast(res?.msg || '批量清除失败')
      return
    }
    const result = res.data || {}
    removeItems(new Set(result.removed_ids || []))
    emit('changed')
    showSuccessToast(res.msg || `已清除 ${result.removed || 0} 个草稿`)
  } catch {
    showFailToast('批量清除失败')
  } finally {
    busy.value = false
  }
}

watch(
  () => props.refreshKey,
  () => {
    loadDrafts()
  },
)

watch(totalPages, value => {
  if (currentPage.value > value) currentPage.value = value
})

onMounted(loadDrafts)
</script>

<style scoped>
.vision-workbench {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
  border-radius: 20px;
  background:
    radial-gradient(circle at top right, rgba(138, 111, 82, 0.12), transparent 34%),
    var(--surface-card, var(--surface, #fff));
  color: var(--text-strong);
}

.vision-workbench-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 20px 14px;
  border-bottom: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
}

.vision-workbench-title h2 {
  margin: 3px 0 3px;
  font-size: 16px;
  font-weight: 600;
}

.vision-workbench-title p {
  margin: 0;
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.vision-workbench-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border-soft, rgba(0, 0, 0, 0.06));
  background: var(--surface-card, #fff);
  background: color-mix(in srgb, var(--surface-card, #fff) 88%, transparent);
}

.vision-selected-count {
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.vision-workbench-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
}

.vision-workbench-body {
  padding: 16px 20px 22px;
}

.vision-workbench-empty {
  padding: 64px 16px;
  color: var(--text-tertiary);
  text-align: center;
  font-size: 13.5px;
}

.vision-review-card {
  padding: 14px 16px 12px;
  margin: 0 0 14px;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
  border-radius: 16px;
  background: var(--surface-muted, rgba(0, 0, 0, 0.02));
}

.vision-review-head {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
}

.vision-review-cover {
  position: relative;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 88px;
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
  border-radius: 10px;
  background: var(--surface-card, #fff);
  cursor: pointer;
  transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease;
}

.vision-review-cover:hover {
  transform: translateY(-1px);
  border-color: var(--brand-500, #8a6f52);
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.10);
}

.vision-review-cover:active {
  transform: scale(0.98);
}

.vision-cover-zoom {
  position: absolute;
  right: 4px;
  bottom: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 21px;
  height: 21px;
  border-radius: 6px;
  color: #fff;
  background: rgba(0, 0, 0, 0.55);
  pointer-events: none;
}

.vision-review-cover img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.vision-cover-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  color: var(--text-tertiary);
  background: var(--surface-muted, rgba(0, 0, 0, 0.03));
}

.vision-review-title {
  flex: 1;
  min-width: 0;
}

.vision-review-title strong {
  display: block;
  overflow: hidden;
  color: var(--text-strong);
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.45;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vision-review-title span {
  display: block;
  margin-top: 3px;
  overflow: hidden;
  color: var(--text-tertiary);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vision-review-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 6px;
}

.vision-edit-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.vision-edit-grid :deep(.van-field) {
  padding: 8px 10px;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
  border-radius: 12px;
  background: var(--surface-card, #fff);
}

.vision-edit-grid :deep(.van-field__label) {
  width: 64px;
  color: var(--text-tertiary);
  font-size: 12px;
}

.vision-edit-grid :deep(.van-field__control) {
  color: var(--text-strong);
  font-size: 13px;
  line-height: 1.65;
}

.vision-tag-section {
  margin-top: 12px;
}

.vision-tag-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 7px;
}

.vision-tag-head strong {
  color: var(--text-strong);
  font-size: 12.5px;
  font-weight: 600;
}

.vision-tag-head span {
  color: var(--text-tertiary);
  font-size: 11.5px;
}

.vision-tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}

.vision-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 6px 10px;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.12));
  border-radius: 999px;
  background: transparent;
  color: var(--text-secondary, var(--text-strong));
  font: inherit;
  font-size: 12.5px;
  line-height: 1.25;
  cursor: pointer;
  transition:
    background 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease,
    transform 0.16s ease;
}

.vision-tag-chip:hover {
  border-color: var(--brand-500, #8a6f52);
}

.vision-tag-chip:active {
  transform: scale(0.97);
}

.vision-tag-chip.selected {
  border-color: var(--brand-600, #8a6f52);
  background: var(--brand-soft, rgba(138, 111, 82, 0.14));
  color: var(--brand-700, #6f5437);
  font-weight: 600;
}

.vision-tag-chip.selected::before {
  content: '✓';
  font-size: 11px;
}

.vision-tag-chip small {
  color: var(--text-tertiary);
  font-size: 10.5px;
  font-weight: 400;
}

.vision-tag-chip.selected small {
  color: inherit;
  opacity: 0.72;
}

.vision-tag-empty {
  margin: 0;
  color: var(--text-tertiary);
  font-size: 12px;
}

.vision-review-hint {
  margin: 12px 0 0;
  color: var(--text-tertiary);
  font-size: 11.5px;
  line-height: 1.6;
}

.vision-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  padding: 6px 0 4px;
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.vision-pager-top {
  padding-top: 0;
  padding-bottom: 12px;
}

@media (max-width: 720px) {
  .vision-workbench-head,
  .vision-workbench-toolbar,
  .vision-workbench-body {
    padding-right: 14px;
    padding-left: 14px;
  }

  .vision-workbench-actions {
    width: 100%;
    margin-left: 0;
  }

  .vision-edit-grid {
    grid-template-columns: 1fr;
  }

  .vision-review-head {
    flex-wrap: wrap;
  }

  .vision-review-actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
