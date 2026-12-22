<template>
  <section class="bookmark-wall">
    <header class="wall-header">
      <slot />
      <div class="wall-actions">
        <button type="button" aria-label="书签排序" @click="sorting = true">
          {{ orderName }}<van-icon name="arrow-down" />
        </button>
        <button type="button" aria-label="筛选书签" :class="{ active: filtered }" @click="filtering = true">
          <van-icon name="filter-o" />
        </button>
        <button type="button" aria-label="刷新书签墙" :disabled="loading" @click="reset">
          <van-icon name="replay" />
        </button>
      </div>
    </header>
    <div ref="scroller" class="wall-scroll" @scroll.passive="rememberScroll">
      <div class="wall-summary">
        <span>共 {{ total }} 个书签</span>
        <button v-if="filtered" @click="apply({})">清除筛选</button>
      </div>
      <div class="wall-grid">
        <article v-for="item in items" :key="keyOf(item)" class="wall-cell">
          <div :ref="observeCard" class="wall-card">
            <button type="button" class="wall-picture" :aria-label="'放大 ' + item.title + ' 第 ' + item.position + ' 页'"
              :disabled="missing.has(keyOf(item))" @click="preview = item">
              <img v-if="!missing.has(keyOf(item))" :src="imageUrl(item)" :alt="item.title" loading="lazy"
                decoding="async" @load="$event.target.classList.add('loaded')" @error="handleImageError(item)" />
              <span v-else class="wall-missing"><van-icon name="photo-fail" />暂无页面缓存</span>
              <span class="wall-page"><van-icon name="like" />第 {{ item.position }} 页</span>
            </button>
            <button type="button" class="wall-caption" :title="item.title" @click="read(item)">
              <strong>{{ item.title || item.content_id }}</strong>
              <span>{{ item.source === 'preview' ? '预览库' : '本地库' }} · {{ item.note || '从此页阅读' }}</span>
              <van-icon name="arrow" />
            </button>
          </div>
        </article>
      </div>
      <footer ref="tail" class="wall-tail">
        <van-loading v-if="loading" size="22px" />
        <button v-else-if="error" @click="load">加载失败，点击重试</button>
        <van-empty v-else-if="!items.length" :description="filtered ? '没有匹配的书签' : '在漫画页面点亮爱心，喜欢的画面就会出现在这里'" />
        <button v-else-if="hasMore" @click="load">加载更多</button>
        <span v-else>已显示全部书签</span>
      </footer>
    </div>
    <van-action-sheet v-model:show="sorting" :actions="orders" title="书签排序" close-on-click-action
      teleport="body" @select="selectOrder" />
    <FeedOptions v-if="filtering" wall panel="filter" mode="comic" :filters="filters" :authors="authors"
      @close="filtering = false" @apply="apply" />
    <van-image-preview v-if="preview" v-model:show="previewVisible" :images="[original(preview)]" closeable
      :show-index="false" teleport="body" @close="preview = null">
      <template #cover>
        <van-button type="primary" round class="wall-read" @click.stop="read(preview)">
          从第 {{ preview.position }} 页阅读
        </van-button>
      </template>
    </van-image-preview>
  </section>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { historyApi, comicBookmarkRevision } from '@/api/history'
import { toBackendUrl } from '@/utils/url'
import FeedOptions from './FeedOptions.vue'

const props = defineProps({ active: Boolean })
let revision = comicBookmarkRevision.value
const router = useRouter()
const scroller = ref(null)
const tail = ref(null)
const items = ref([])
const total = ref(0)
const authors = ref([])
const missing = ref(new Set())
const originalFallbacks = ref(new Set())
const preview = ref(null)
const previewVisible = computed({
  get: () => Boolean(preview.value),
  set: visible => { if (!visible) preview.value = null }
})
const sorting = ref(false)
const filtering = ref(false)
const filters = ref({})
const filtered = computed(() => Object.keys(filters.value).length > 0)
const orders = [
  { name: '最新添加', value: 'latest' },
  { name: '最早添加', value: 'oldest' },
  { name: '随机排列', value: 'random' }
]
const order = ref('latest')
const orderName = computed(() => orders.find(option => option.value === order.value).name)
const loading = ref(false)
const error = ref(false)
const hasMore = ref(true)
let page = 0
let seed = ''
let scrollTop = 0
let controller
let observer
let visible = true

// Resize only the outer grid span. The observed inner card retains its natural height.
const measure = new ResizeObserver(entries => {
  for (const { target } of entries) {
    if (target.offsetHeight && target.parentElement) {
      target.parentElement.style.gridRowEnd = 'span ' + Math.ceil((target.offsetHeight + 12) / 8)
    }
  }
})
function observeCard(el) { if (el) measure.observe(el) }
function keyOf(item) { return [item.source, item.content_id, item.position].join(':') }
function thumbnail(item) {
  const query = new URLSearchParams({ source: item.source, content_id: item.content_id, position: item.position, w: 480 })
  return toBackendUrl('/api/v1/performance/bookmark-thumbnail?' + query)
}
function original(item) {
  const path = item.source === 'preview' ? 'recommendation/cache/image?recommendation_id=' : 'comic/image?comic_id='
  return toBackendUrl('/api/v1/' + path + encodeURIComponent(item.content_id) + '&page_num=' + item.position)
}
function imageUrl(item) {
  const key = keyOf(item)
  return originalFallbacks.value.has(key) ? original(item) : thumbnail(item)
}
function handleImageError(item) {
  const key = keyOf(item)
  if (!originalFallbacks.value.has(key)) {
    originalFallbacks.value = new Set(originalFallbacks.value).add(key)
    return
  }
  missing.value = new Set(missing.value).add(key)
}
function read(item) {
  preview.value = null
  router.push({
    name: item.source === 'preview' ? 'RecommendationReader' : 'ComicReader',
    params: { id: item.content_id }, query: { page: item.position }
  })
}

async function load() {
  if (!visible || !props.active || loading.value || !hasMore.value) return
  const request = new AbortController()
  controller = request
  loading.value = true
  error.value = false
  try {
    const result = await historyApi.bookmarkWall({
      page: page + 1, page_size: 24, order: order.value, seed, filters: filters.value
    }, request.signal)
    if (request.signal.aborted) return
    if (result.code !== 200) throw new Error(result.msg)
    const data = result.data
    if (!page) authors.value = data.available_authors || []
    const loadedKeys = new Set(items.value.map(keyOf))
    items.value.push(...data.items.filter(item => !loadedKeys.has(keyOf(item))))
    total.value = data.total
    page++
    hasMore.value = Boolean(data.has_more && data.items.length)
  } catch {
    if (!request.signal.aborted) error.value = true
  } finally {
    if (!request.signal.aborted) {
      loading.value = false
      await nextTick()
      if (scroller.value?.clientHeight && !error.value && scroller.value.scrollHeight <= scroller.value.clientHeight) load()
    }
  }
}
function reset() {
  revision = comicBookmarkRevision.value
  controller?.abort()
  loading.value = false
  page = 0
  seed = Math.random().toString(36).slice(2)
  scrollTop = scroller.value.scrollTop = 0
  measure.disconnect()
  items.value = []
  total.value = 0
  missing.value = new Set()
  originalFallbacks.value = new Set()
  hasMore.value = true
  load()
}
function apply(query) {
  filtering.value = false
  filters.value = query
  reset()
}
function selectOrder(option) {
  order.value = option.value
  reset()
}
function rememberScroll() {
  if (visible && props.active && scroller.value.clientHeight) scrollTop = scroller.value.scrollTop
}
function restore() {
  if (!props.active || !visible || !scroller.value) return
  if (revision !== comicBookmarkRevision.value) return reset()
  scroller.value.scrollTop = scrollTop
}
onMounted(() => {
  observer = new IntersectionObserver(entries => {
    // Resetting the grid briefly brings the old sentinel into view.
    const el = scroller.value
    if (!el || !entries[entries.length - 1].isIntersecting || error.value) return
    if (tail.value.getBoundingClientRect().top <= el.getBoundingClientRect().bottom + 300) load()
  }, { root: scroller.value, rootMargin: '300px' })
  observer.observe(tail.value)
  reset()
})
watch([() => props.active, comicBookmarkRevision], ([active]) => {
  if (active) nextTick(restore)
  else preview.value = null
})
onDeactivated(() => {
  visible = false
  preview.value = null
  sorting.value = filtering.value = false
})
onActivated(() => { visible = true; nextTick(restore) })
onBeforeUnmount(() => {
  controller?.abort()
  observer?.disconnect()
  measure.disconnect()
})
</script>

<style scoped>
.bookmark-wall { display:flex; flex-direction:column; min-height:0; height:100%; color:var(--text-primary); }
.wall-header, .wall-summary, .wall-actions, .wall-actions button, .wall-page {
  display:flex; align-items:center;
}
.wall-header, .wall-summary { justify-content:space-between; }
.wall-header { padding:8px 12px; gap:4px; }
.wall-actions { gap:4px; }
button:where(:not(.van-button)) { color:inherit; padding:0; border:0; cursor:pointer; background:none; font:inherit; }
.wall-actions button { min-height:36px; justify-content:center; gap:4px; padding:0 9px; border-radius:18px; font-size:13px; }
.wall-actions button:hover, .wall-actions .active { color:var(--brand-600); background:var(--action-hover-bg); }
.wall-actions button:not(:first-child) { font-size:18px; }
.wall-scroll { overflow-y:auto; flex:1; min-height:0; padding:0 14px; overscroll-behavior:contain; }
.wall-summary { color:var(--text-secondary); font-size:12px; margin:4px 0 12px; }
.wall-summary button, .wall-tail button { color:var(--brand-600); }
.wall-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(210px,1fr)); grid-auto-rows:8px; column-gap:14px; }
.wall-cell { grid-row-end:span 42; min-width:0; }
.wall-card { background:var(--surface-1); border-radius:14px; overflow:hidden; box-shadow:0 3px 14px #1428530e; border:1px solid var(--border-soft); }
.wall-picture { display:block; width:100%; position:relative; background:var(--surface-2); }
.wall-picture img { width:100%; display:block; aspect-ratio:3/4; }
.wall-picture img.loaded { aspect-ratio:auto; }
.wall-picture:disabled { cursor:default; }
.wall-missing { display:flex; aspect-ratio:3/4; flex-direction:column; align-items:center; justify-content:center; gap:8px; font-size:13px; color:var(--text-secondary); }
.wall-missing i { font-size:26px; }
.wall-page { position:absolute; bottom:8px; left:8px; gap:5px; padding:5px 9px; font-size:11px; border-radius:15px; background:#101726c9; color:white; }
.wall-page i { color:#ff6a80; }
.wall-caption { width:100%; padding:10px 28px 11px 12px; display:block; text-align:left; position:relative; }
.wall-caption strong, .wall-caption span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; display:block; font-size:14px; }
.wall-caption span { color:var(--text-secondary); font-size:12px; margin-top:4px; }
.wall-caption i { position:absolute; right:10px; top:40%; font-size:14px; color:var(--text-secondary); }
.wall-caption:hover { color:var(--brand-600); }
.wall-tail { text-align:center; font-size:13px; color:var(--text-secondary); padding:16px 0 30px; }
.wall-read { position:fixed; left:50%; transform:translateX(-50%); bottom:calc(22px + env(safe-area-inset-bottom)); min-width:160px; }
@media (max-width:600px) {
  .wall-grid { grid-template-columns:repeat(2,minmax(0,1fr)); column-gap:10px; }
  .wall-header { padding:8px; }
  .wall-actions { gap:0; }
  .wall-actions button { padding:0 7px; }
  .wall-scroll { padding:0 10px; }
}
</style>
