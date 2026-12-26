<template>
  <div class="random-feed-page">
    <BookmarkWall v-if="wallVisited && !isVideoMode" v-show="wall" :active="wall">
      <div class="feed-switch">
        <button aria-pressed="false" @click="switchWall(false)">随机浏览</button>
        <button aria-pressed="true">书签墙</button>
      </div>
    </BookmarkWall>
    <div class="feed-view" :class="{ 'behind-wall': wall }" :inert="wall">
    <section v-show="controlsVisible || !items.length" class="feed-toolbar">
      <div v-if="isVideoMode" class="feed-switch">
        <button v-for="(label, i) in ['缩略图', '短片']" :key="label" :aria-pressed="clips === !!i"
          :disabled="refreshing" @click="clips !== !!i && handleRefresh({ ...filters, clips: !!i })">{{ label }}</button>
      </div>
      <div v-else class="feed-switch">
        <button aria-pressed="true">随机浏览</button>
        <button aria-pressed="false" :disabled="refreshing" @click="switchWall(true)">书签墙</button>
      </div>
      <div class="feed-toolbar-actions">
        <van-button size="small" round icon="filter-o" @click="panel = 'filter'">筛选</van-button>
        <van-button size="small" round icon="replay" data-testid="random-feed-refresh" :loading="refreshing"
          @click="handleRefresh()">刷新</van-button>
        <van-button v-show="controlItem" size="small" round type="primary" data-testid="random-feed-detail"
          @click.stop="goToDetail(controlItem)">详情</van-button>
      </div>
    </section>
    <FeedOptions v-if="panel" :panel="panel" :mode="modeKey" :filters="filters" :item="controlItem" :authors="modeState.authors"
      @close="panel = ''" @apply="handleRefresh" />

    <van-action-sheet v-model:show="more" teleport="body" close-on-click-action cancel-text="取消"
      :actions="[{ name: '不感兴趣', subname: '本次随机流不再推荐这部作品' }]" @select="hideWork(controlItem)" />

    <section v-show="controlsVisible" class="feed-status">
      <span v-if="currentItem">第 {{ activeIndex + 1 }} 项 / 无限序列</span>
      <span v-else>等待加载随机内容…</span>
      <span class="mode-chip">{{ isVideoMode ? '视频模式' : '漫画模式' }}</span>
    </section>

    <section
      ref="feedScroller"
      class="feed-scroller"
      data-testid="random-feed-scroller"
      :aria-busy="refreshing || loading"
      :inert="refreshing"
      @scroll.passive="handleScroll"
    >
      <article
        v-for="(item, index) in items"
        :key="`${modeState.sessionId}-${item.content_id}-${item.source}-${index}`"
        class="feed-card"
        data-testid="random-feed-card"
      >
        <div
          class="feed-image-shell"
          :id="clips ? 'clip-slot-' + index : undefined"
          @click="handleImageTap(index, $event)"
          @wheel="handleWheel($event, index)"
          @touchstart="handleTouchStart($event, index)"
          @touchmove="handleTouchMove($event, index)"
          @touchend="handleTouchEnd($event, index)"
          @touchcancel="handleTouchEnd($event, index)"
          @mousedown.prevent="startMouseDrag($event, index)"
        >
          <img v-if="item.image_url"
            class="feed-image"
            draggable="false"
            :src="toDisplayUrl(item.image_url)"
            :alt="item.title || item.content_id"
            :style="getImageStyle(index)"
            loading="lazy"
          />
          <div v-if="index === activeIndex && !controlsVisible" class="feed-image-tap-hint">
            轻触显示操作
          </div>
        </div>

        <div v-if="isOverlayVisible(index)" class="feed-overlay">
          <div class="feed-meta-row">
            <span class="feed-source">{{ item.source === 'preview' ? '预览库' : '本地库' }}</span>
            <span v-if="item.page_num" class="feed-page">页码 {{ item.page_num }}</span>
          </div>
          <h2 class="feed-item-title">{{ item.title || item.content_id }}</h2>
          <p class="feed-item-author">{{ item.author || '未知作者' }}</p>
          <div class="quick-actions">
            <FeedBookmarkToggle v-if="!wall && !navigatingAway && (!isVideoMode || (clips && item.clip))" :item="item" />
            <button @click="favorite(item)" :disabled="favoriteBusy" :aria-pressed="!!item.is_favorite" :class="{ starred: item.is_favorite }">
              <van-icon :name="item.is_favorite ? 'star' : 'star-o'" />{{ item.is_favorite ? '已收藏' : '收藏' }}
            </button>
            <button @click="panel = 'list'"><van-icon name="plus" />清单</button>
            <button @click="more = true"><van-icon name="ellipsis" />更多</button>
          </div>
          <div class="feed-open">
            <div v-if="!isVideoMode" class="page-steps">
              <button :disabled="!hasPage(item, -1)" @click="stepPage(item, -1)" aria-label="上一页"><van-icon name="arrow-left" /></button>
              <button :disabled="!hasPage(item, 1)" @click="stepPage(item, 1)" aria-label="下一页"><van-icon name="arrow" /></button>
            </div>
            <van-button round size="small" data-testid="random-feed-card-detail" @click.stop="goToDetail(item)">查看详情</van-button>
            <van-button round size="small" type="primary" @click.stop="openWork(item)">
              {{ !isVideoMode ? '从此页阅读' : clips && item.clip ? '从这里播放' : '播放原片' }}
            </van-button>
          </div>
        </div>
      </article>

      <!-- Keep the user-activated media element when moving between cards. -->
      <Teleport v-if="clips && currentItem && !navigatingAway" defer :to="'#clip-slot-' + activeIndex">
        <FeedClip v-model:muted="modeState.clipMuted" :item="currentItem"
          :image-style="getImageStyle(activeIndex)" @position="currentItem.clip = $event" />
      </Teleport>

      <div v-if="loadingMore" class="tail-loading">
        <van-loading size="20px" />
        <span>继续加载随机内容…</span>
      </div>
      <div v-else-if="!items.length && loading" class="tail-loading">
        <van-loading size="20px" />
        <span>初始化随机序列…</span>
      </div>
      <div v-else-if="!items.length || errorText" class="tail-error">
        {{ errorText || (clips ? '没有符合条件的本地正片，可切换至缩略图' : '没有符合条件的内容，请调整筛选') }}
        <button v-if="!items.length" @click="handleRefresh({ clips })">重置筛选</button>
      </div>
    </section>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { showFailToast, showToast } from 'vant'
import FeedClip from '@/components/common/FeedClip.vue'
import FeedOptions from '@/components/common/FeedOptions.vue'
import FeedBookmarkToggle from '@/components/common/FeedBookmarkToggle.vue'
import BookmarkWall from '@/components/common/BookmarkWall.vue'
import { listApi } from '@/api/list'
import { imageApi } from '@/api'
import { useModeStore, useRandomFeedStore } from '@/stores'
import { addDocumentListener, addWindowListener, removeDocumentListener, removeWindowListener } from '@/runtime/browser'
import { toBackendUrl } from '@/utils/url'

import { loadSmartLists } from '@/utils/smartLists'
import { mediaFilterQuery } from '@/components/filter/mediaFilters'

const router = useRouter()
const modeStore = useModeStore()
const randomFeedStore = useRandomFeedStore()
const VIEW_STATE_KEY = 'random_feed_view_state_v1'

defineOptions({
  name: 'RandomFeed'
})

const feedScroller = ref(null)
const activeIndex = ref(0)
const refreshing = ref(false)
const panel = ref('')
const more = ref(false)
const wall = ref(false)
const wallVisited = ref(false)
const favoriteBusy = ref(false)
const controlsVisible = ref(false)
const controlIndex = ref(0)
const restoringViewState = ref(false)
const suppressScrollSync = ref(false)
const navigatingAway = ref(false)
const layoutAnchorIndex = ref(null)
const preloadCache = new Set()
let releaseScrollSyncRaf = 0
let touchSnapTimer = null

const zoomState = reactive({
  scale: 1,
  x: 0,
  y: 0,
  mouseDragging: false,
  mouseStartX: 0,
  mouseStartY: 0,
  startX: 0,
  startY: 0,
  touchDragging: false,
  pinchDistance: 0
})

const isVideoMode = computed(() => modeStore.isVideoMode)
const modeKey = computed(() => (isVideoMode.value ? 'video' : 'comic'))
const modeState = computed(() => randomFeedStore.getState(modeKey.value))
const filters = computed(() => modeState.value.filters)
const clips = computed(() => isVideoMode.value && Boolean(filters.value.clips))
const items = computed(() => modeState.value.items || [])
const loading = computed(() => modeState.value.loading)
const loadingMore = computed(() => modeState.value.loadingMore)
const errorText = computed(() => modeState.value.error || '')
const currentItem = computed(() => items.value[activeIndex.value] || null)
const controlItem = computed(() => items.value[controlIndex.value] || currentItem.value || null)

function resetZoom() {
  zoomState.scale = 1
  zoomState.x = 0
  zoomState.y = 0
  zoomState.mouseDragging = false
  zoomState.touchDragging = false
  zoomState.pinchDistance = 0
}

function clampZoom(scale) {
  return Math.max(1, Math.min(5, Number(scale || 1)))
}

function clampIndex(index) {
  if (!items.value.length) return 0
  return Math.max(0, Math.min(items.value.length - 1, Number(index) || 0))
}

function getZoomViewportRect() {
  const scroller = feedScroller.value
  if (!scroller || typeof scroller.getBoundingClientRect !== 'function') return null
  const rect = scroller.getBoundingClientRect()
  const width = Math.max(1, Number(scroller.clientWidth) || Math.round(rect.width) || 1)
  const height = Math.max(1, getCardHeight() || Math.round(rect.height) || 1)
  return {
    left: rect.left,
    top: rect.top,
    width,
    height
  }
}

function clampPan(nextX, nextY, scale = zoomState.scale) {
  if (!Number.isFinite(scale) || scale <= 1) {
    return { x: 0, y: 0 }
  }
  const viewport = getZoomViewportRect()
  if (!viewport) {
    return {
      x: Number.isFinite(nextX) ? nextX : 0,
      y: Number.isFinite(nextY) ? nextY : 0
    }
  }
  const maxX = Math.max(0, (viewport.width * (scale - 1)) / 2)
  const maxY = Math.max(0, (viewport.height * (scale - 1)) / 2)
  const safeX = Number.isFinite(nextX) ? nextX : 0
  const safeY = Number.isFinite(nextY) ? nextY : 0
  return {
    x: Math.max(-maxX, Math.min(maxX, safeX)),
    y: Math.max(-maxY, Math.min(maxY, safeY))
  }
}

function applyPan(nextX, nextY, scale = zoomState.scale) {
  const clamped = clampPan(nextX, nextY, scale)
  zoomState.x = clamped.x
  zoomState.y = clamped.y
}

function zoomAtClientPoint(nextScaleRaw, clientX, clientY) {
  const prevScale = Number(zoomState.scale) || 1
  const nextScale = clampZoom(nextScaleRaw)

  if (!Number.isFinite(prevScale) || prevScale <= 0) {
    zoomState.scale = nextScale
    if (nextScale <= 1) {
      applyPan(0, 0, 1)
    } else {
      applyPan(zoomState.x, zoomState.y, nextScale)
    }
    return
  }

  if (Math.abs(nextScale - prevScale) < 0.0001) return

  if (nextScale <= 1) {
    zoomState.scale = 1
    applyPan(0, 0, 1)
    return
  }

  const viewport = getZoomViewportRect()
  if (!viewport) {
    zoomState.scale = nextScale
    applyPan(zoomState.x, zoomState.y, nextScale)
    return
  }

  const originX = viewport.width / 2
  const originY = viewport.height / 2
  const fallbackClientX = viewport.left + originX
  const fallbackClientY = viewport.top + originY
  const safeClientX = Number.isFinite(clientX) ? clientX : fallbackClientX
  const safeClientY = Number.isFinite(clientY) ? clientY : fallbackClientY
  const localX = Math.max(0, Math.min(viewport.width, safeClientX - viewport.left))
  const localY = Math.max(0, Math.min(viewport.height, safeClientY - viewport.top))
  const anchorX = localX - originX
  const anchorY = localY - originY
  const ratio = nextScale / prevScale
  const nextX = anchorX - (anchorX - zoomState.x) * ratio
  const nextY = anchorY - (anchorY - zoomState.y) * ratio

  zoomState.scale = nextScale
  applyPan(nextX, nextY, nextScale)
}

function readViewState() {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.sessionStorage.getItem(VIEW_STATE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    return parsed
  } catch (_error) {
    return null
  }
}

function hasStoredViewStateForMode(targetMode = modeKey.value) {
  const state = readViewState()
  if (!state) return false
  return String(state.mode || '') === String(targetMode || '')
}

function saveViewState() {
  if (typeof window === 'undefined') return
  const scroller = feedScroller.value
  if (!scroller) return
  if (restoringViewState.value) return
  try {
    const payload = {
      mode: modeKey.value,
      activeIndex: activeIndex.value,
      controlIndex: controlIndex.value,
      controlsVisible: controlsVisible.value,
      updatedAt: Date.now()
    }
    window.sessionStorage.setItem(VIEW_STATE_KEY, JSON.stringify(payload))
  } catch (_error) {
    // ignore storage failure
  }
}

async function applyStoredViewState() {
  const state = readViewState()
  if (!state || String(state.mode || '') !== modeKey.value) {
    return false
  }
  if (!items.value.length) {
    return false
  }

  const nextActive = Math.max(0, Math.min(items.value.length - 1, Number(state.activeIndex) || 0))
  const nextControl = Math.max(0, Math.min(items.value.length - 1, Number(state.controlIndex) || nextActive))

  activeIndex.value = nextActive
  controlIndex.value = nextControl
  controlsVisible.value = Boolean(state.controlsVisible)

  await nextTick()
  // 工具栏、地址栏或屏幕方向可能已变，按条目而不是旧像素位置恢复。
  alignScrollerToIndex(nextActive)
  return true
}

function toDisplayUrl(rawUrl) {
  const text = String(rawUrl || '').trim()
  if (!text) return ''
  if (
    text.startsWith('http://') ||
    text.startsWith('data:') ||
    text.startsWith('blob:')
  ) {
    return text.startsWith('http://') ? toBackendUrl(text) : text
  }
  if (text.startsWith('https://')) {
    return toBackendUrl(text)
  }
  if (text.startsWith('/')) {
    return toBackendUrl(text)
  }
  return toBackendUrl(`/${text}`)
}

function getImageStyle(index) {
  if (index !== activeIndex.value) {
    return {
      transform: 'translate3d(0, 0, 0) scale(1)'
    }
  }
  return {
    transform: `translate3d(${zoomState.x}px, ${zoomState.y}px, 0) scale(${zoomState.scale})`,
    cursor: zoomState.scale > 1 && (zoomState.mouseDragging || zoomState.touchDragging) ? 'grabbing' : zoomState.scale > 1 ? 'grab' : 'default'
  }
}

function getCardHeight() {
  const scroller = feedScroller.value
  if (!scroller) return 0
  return Math.max(1, scroller.getBoundingClientRect().height)
}

function alignScrollerToIndex(index) {
  const scroller = feedScroller.value
  if (wall.value || !scroller || !items.value.length) return
  const cardHeight = getCardHeight()
  if (!Number.isFinite(cardHeight) || cardHeight <= 0) return
  const targetTop = clampIndex(index) * cardHeight
  const maxTop = Math.max(0, scroller.scrollHeight - scroller.clientHeight)
  const nextTop = Math.min(maxTop, Math.max(0, targetTop))
  if (Math.abs(scroller.scrollTop - nextTop) > 1) {
    scroller.scrollTop = nextTop
  }
}

function scheduleReleaseScrollSync() {
  if (releaseScrollSyncRaf && typeof window !== 'undefined') {
    window.cancelAnimationFrame(releaseScrollSyncRaf)
  }
  if (typeof window === 'undefined') {
    suppressScrollSync.value = false
    return
  }
  releaseScrollSyncRaf = window.requestAnimationFrame(() => {
    suppressScrollSync.value = false
    releaseScrollSyncRaf = 0
    if (!navigatingAway.value && !restoringViewState.value && !refreshing.value) updateActiveIndexByScroll()
  })
}

function updateActiveIndexByScroll() {
  if (wall.value) return
  const scroller = feedScroller.value
  if (!scroller || !items.value.length) return
  const cardHeight = getCardHeight()
  const next = Math.round(scroller.scrollTop / cardHeight)
  const clamped = Math.max(0, Math.min(items.value.length - 1, next))
  if (clamped !== activeIndex.value) {
    activeIndex.value = clamped
  }
}

async function ensureRandomData() {
  try {
    await randomFeedStore.ensureSession(modeKey.value)
    if (!items.value.length) {
      await loadMore()
    }
  } catch (error) {
    showFailToast(error?.message || '初始化随机流失败')
  }
}

async function loadMore(mode = modeKey.value) {
  try {
    await randomFeedStore.loadMore(mode, 18)
  } catch (error) {
    showFailToast(error?.message || '加载随机流失败')
  }
}

function preloadAround(index) {
  if (!items.value.length) return
  const upper = Math.min(items.value.length - 1, index + 4)
  const lower = Math.max(0, index)
  for (let cursor = lower; cursor <= upper; cursor += 1) {
    const item = items.value[cursor]
    if (!item?.image_url) continue
    const resolved = toDisplayUrl(item.image_url)
    if (!resolved || preloadCache.has(resolved)) continue
    preloadCache.add(resolved)
    imageApi.preload(resolved).catch(() => {})
  }
}

async function handleRefresh(nextFilters = filters.value) {
  if (refreshing.value) return
  panel.value = ''
  const mode = modeKey.value
  refreshing.value = true
  try {
    await randomFeedStore.refreshSequence(mode, nextFilters)
    if (mode === modeKey.value) {
      preloadCache.clear()
      controlIndex.value = 0
      activeIndex.value = 0
      resetZoom()
    }
    await loadMore(mode)
    if (mode !== modeKey.value) return
    controlsVisible.value = false
    await nextTick()
    if (feedScroller.value) {
      feedScroller.value.scrollTop = 0
    }
  } catch (error) {
    showFailToast(error?.message || '刷新序列失败')
  } finally {
    refreshing.value = false
  }
}

function hasPage(item, delta) {
  const page = item.page_num + delta
  if (item.source === 'preview') return item.adjacent_pages?.includes(page)
  return page > 0 && page <= item.total_pages
}

function stepPage(item, delta) {
  if (!hasPage(item, delta)) return
  if (item.adjacent_pages && !item.adjacent_pages.includes(item.page_num)) {
    item.adjacent_pages.push(item.page_num)
  }
  item.page_num += delta
  item.image_url = item.image_url.replace(/page_num=\d+/, 'page_num=' + item.page_num)
  resetZoom()
}

async function favorite(item) {
  if (favoriteBusy.value) return
  favoriteBusy.value = true
  try {
    const toggle = isVideoMode.value ? listApi.toggleFavoriteVideo : listApi.toggleFavorite
    const result = await toggle(item.content_id, item.source)
    if (result.code !== 200) throw new Error(result.msg)
    randomFeedStore.setFavorite(item, result.data.is_favorited)
    showToast(result.data.is_favorited ? '已收藏' : '已取消收藏')
  } catch (e) { showFailToast(e.message || '收藏失败') }
  finally { favoriteBusy.value = false }
}

async function switchWall(show) {
  cancelTouchSnap()
  panel.value = ''
  wallVisited.value = true
  wall.value = show
  if (!show) {
    controlsVisible.value = true
    suppressScrollSync.value = true
    await handleResize()
  }
}

function hideWork(item) {
  const hidden = new Set(filters.value.hidden_ids || [])
  hidden.add(item.content_id)
  handleRefresh({ ...filters.value, hidden_ids: [...hidden] })
  showToast('本次随机流不再推荐，可在筛选中重置')
}

function openWork(item) {
  if (isVideoMode.value) {
    const clip = clips.value && item.clip
    goToDetail(item, clip ? { play: '1', t: clip.position, part: clip.part } : { play: '1' })
    return
  }
  saveViewState()
  router.push({
    name: item.source === 'preview' ? 'RecommendationReader' : 'ComicReader',
    params: { id: item.content_id }, query: { page: item.page_num }
  })
}

function goToDetail(item = currentItem.value, query = {}) {
  const target = item || currentItem.value
  if (!target?.detail_route_name || !target?.detail_id) {
    showFailToast('当前推荐项暂不支持跳转详情')
    return
  }
  saveViewState()
  navigatingAway.value = true
  router.push({
    name: target.detail_route_name,
    params: { id: target.detail_id }, query
  })
}

function handleScroll() {
  if (wall.value || navigatingAway.value) return
  if (suppressScrollSync.value) return
  if (touchSnapTimer !== null) scheduleTouchSnap()
  updateActiveIndexByScroll()
  saveViewState()
}

let lastTap = null
let dragged = false
function handleImageTap(index, event) {
  if (dragged) {
    dragged = false
    return
  }
  const now = Date.now()
  if (lastTap && lastTap.index === index && now - lastTap.time < 320 &&
    Math.hypot(lastTap.x - event.clientX, lastTap.y - event.clientY) < 36) {
    lastTap = null
    toggleZoom(event, index)
  } else {
    lastTap = { index, time: now, x: event.clientX, y: event.clientY }
  }
  if (index !== activeIndex.value) {
    const shouldToggleControls = controlsVisible.value !== true
    if (shouldToggleControls) {
      suppressScrollSync.value = true
      layoutAnchorIndex.value = index
    }
    activeIndex.value = index
    controlIndex.value = index
    controlsVisible.value = true
    return
  }
  controlIndex.value = index
  layoutAnchorIndex.value = index
  suppressScrollSync.value = true
  controlsVisible.value = !controlsVisible.value
}

function isOverlayVisible(index) {
  return controlsVisible.value && index === activeIndex.value
}

function toggleZoom(event, index) {
  if (index !== activeIndex.value) return
  if (zoomState.scale <= 1) {
    zoomAtClientPoint(2, event?.clientX, event?.clientY)
  } else {
    resetZoom()
  }
}

function handleWheel(event, index) {
  if (index !== activeIndex.value) return

  if (!event.ctrlKey && zoomState.scale <= 1) {
    return
  }
  event.preventDefault()

  if (event.ctrlKey) {
    const factor = event.deltaY > 0 ? 0.9 : 1.1
    zoomAtClientPoint(zoomState.scale * factor, event.clientX, event.clientY)
    return
  }

  if (zoomState.scale > 1) {
    applyPan(zoomState.x - event.deltaX, zoomState.y - event.deltaY)
  }
}

function startMouseDrag(event, index) {
  dragged = false
  if (index !== activeIndex.value || zoomState.scale <= 1) return
  zoomState.mouseDragging = true
  zoomState.mouseStartX = event.clientX
  zoomState.mouseStartY = event.clientY
  zoomState.startX = zoomState.x
  zoomState.startY = zoomState.y
}

function onMouseMove(event) {
  if (!zoomState.mouseDragging) return
  if (Math.hypot(event.clientX - zoomState.mouseStartX, event.clientY - zoomState.mouseStartY) > 5) {
    dragged = true
    lastTap = null
  }
  applyPan(
    zoomState.startX + (event.clientX - zoomState.mouseStartX),
    zoomState.startY + (event.clientY - zoomState.mouseStartY)
  )
}

function stopMouseDrag() {
  zoomState.mouseDragging = false
}

function getTouchDistance(touchA, touchB) {
  return Math.hypot(touchB.clientX - touchA.clientX, touchB.clientY - touchA.clientY)
}

function handleTouchStart(event, index) {
  cancelTouchSnap()
  if (index !== activeIndex.value) return
  if (event.touches.length === 2) {
    zoomState.pinchDistance = getTouchDistance(event.touches[0], event.touches[1])
    zoomState.touchDragging = false
    return
  }
  if (event.touches.length === 1 && zoomState.scale > 1) {
    zoomState.touchDragging = true
    zoomState.mouseStartX = event.touches[0].clientX
    zoomState.mouseStartY = event.touches[0].clientY
    zoomState.startX = zoomState.x
    zoomState.startY = zoomState.y
  }
}

function handleTouchMove(event, index) {
  if (index !== activeIndex.value) return

  if (event.touches.length === 2) {
    event.preventDefault()
    const nextDistance = getTouchDistance(event.touches[0], event.touches[1])
    if (zoomState.pinchDistance > 0) {
      const ratio = nextDistance / zoomState.pinchDistance
      const centerX = (event.touches[0].clientX + event.touches[1].clientX) / 2
      const centerY = (event.touches[0].clientY + event.touches[1].clientY) / 2
      zoomAtClientPoint(zoomState.scale * ratio, centerX, centerY)
    }
    zoomState.pinchDistance = nextDistance
    return
  }

  if (event.touches.length === 1 && zoomState.touchDragging && zoomState.scale > 1) {
    event.preventDefault()
    const touch = event.touches[0]
    applyPan(
      zoomState.startX + (touch.clientX - zoomState.mouseStartX),
      zoomState.startY + (touch.clientY - zoomState.mouseStartY)
    )
  }
}

function cancelTouchSnap() {
  clearTimeout(touchSnapTimer)
  touchSnapTimer = null
}

// 部分快速滑动在松手后没有完成原生吸附。等惯性滚动停止再校正。
function scheduleTouchSnap() {
  cancelTouchSnap()
  touchSnapTimer = setTimeout(() => {
    touchSnapTimer = null
    if (navigatingAway.value || suppressScrollSync.value || zoomState.scale > 1) return
    updateActiveIndexByScroll()
    alignScrollerToIndex(activeIndex.value)
  }, 180)
}

function handleTouchEnd(event) {
  if (zoomState.scale <= 1) {
    resetZoom()
    if (!event.touches.length) scheduleTouchSnap()
    return
  }
  zoomState.touchDragging = false
  zoomState.pinchDistance = 0
}

async function handleResize() {
  if (navigatingAway.value) return
  const anchorIndex = clampIndex(activeIndex.value)
  suppressScrollSync.value = true
  await nextTick()
  if (zoomState.scale > 1) applyPan(zoomState.x, zoomState.y)
  activeIndex.value = anchorIndex
  controlIndex.value = anchorIndex
  alignScrollerToIndex(anchorIndex)
  scheduleReleaseScrollSync()
}

watch(modeKey, async () => {
  wall.value = false
  wallVisited.value = false
  more.value = false
  panel.value = ''
  const shouldRestore = hasStoredViewStateForMode(modeKey.value)
  restoringViewState.value = true
  activeIndex.value = 0
  controlIndex.value = 0
  controlsVisible.value = false
  resetZoom()
  preloadCache.clear()
  await ensureRandomData()
  await nextTick()
  if (feedScroller.value && !shouldRestore) {
    feedScroller.value.scrollTop = 0
  }
  if (shouldRestore) {
    await applyStoredViewState()
  }
  restoringViewState.value = false
})

watch(
  () => activeIndex.value,
  async (index, previous) => {
    if (index !== previous && !restoringViewState.value) {
      controlIndex.value = index
      const keepVisibleDuringProgrammaticAlign = controlsVisible.value && suppressScrollSync.value
      if (!keepVisibleDuringProgrammaticAlign) {
        controlsVisible.value = false
      }
      resetZoom()
    }
    preloadAround(index)
    if (!refreshing.value && index >= items.value.length - 4) {
      await loadMore()
    }
    if (!navigatingAway.value) {
      saveViewState()
    }
  }
)

watch(
  () => items.value.length,
  (length) => {
    if (!length) return
    if (activeIndex.value >= length) {
      activeIndex.value = length - 1
    }
    preloadAround(activeIndex.value)
  }
)

let applyingSmartFeed = false
async function applySmartFeed() {
  const id = router.currentRoute.value.query.smartListId
  if (applyingSmartFeed) return true
  if (!id || router.currentRoute.value.path !== '/random-feed') return false
  applyingSmartFeed = true
  wall.value = false
  await router.replace({ query: { ...router.currentRoute.value.query, smartListId: undefined } })
  try {
    const item = (await loadSmartLists()).find(entry => entry.id === id && entry.contentType === modeKey.value)
    if (!item) throw new Error('智能清单已变更')
    await handleRefresh({
      ...mediaFilterQuery(item.state),
      keyword: item.state.searchKeyword,
      source: item.source === 'preview' ? 'preview' : 'local',
      smartName: item.name
    })
  } catch (error) {
    showFailToast(error.message)
  } finally { applyingSmartFeed = false }
  return true
}

onMounted(async () => {
  addWindowListener('resize', handleResize)
  addDocumentListener('mousemove', onMouseMove)
  addDocumentListener('mouseup', stopMouseDrag)
  restoringViewState.value = true
  const smart = await applySmartFeed()
  if (!smart) await ensureRandomData()
  await nextTick()
  if (!smart && hasStoredViewStateForMode(modeKey.value)) {
    await applyStoredViewState()
  }
  restoringViewState.value = false
})

onBeforeRouteLeave(() => {
  more.value = false
  panel.value = ''
  cancelTouchSnap()
  saveViewState()
  navigatingAway.value = true
})

onUnmounted(() => {
  cancelTouchSnap()
  if (releaseScrollSyncRaf && typeof window !== 'undefined') {
    window.cancelAnimationFrame(releaseScrollSyncRaf)
    releaseScrollSyncRaf = 0
  }
  removeWindowListener('resize', handleResize)
  removeDocumentListener('mousemove', onMouseMove)
  removeDocumentListener('mouseup', stopMouseDrag)
})

onActivated(async () => {
  navigatingAway.value = false
  if (await applySmartFeed()) return
  await nextTick()
  if (hasStoredViewStateForMode(modeKey.value)) {
    await applyStoredViewState()
  }
  restoringViewState.value = false
})

watch(
  () => controlsVisible.value,
  async () => {
    await nextTick()
    if (restoringViewState.value) return
    if (zoomState.scale > 1) applyPan(zoomState.x, zoomState.y)
    const anchorIndex = clampIndex(layoutAnchorIndex.value ?? activeIndex.value)
    suppressScrollSync.value = true
    activeIndex.value = anchorIndex
    controlIndex.value = anchorIndex
    alignScrollerToIndex(anchorIndex)
    layoutAnchorIndex.value = null
    scheduleReleaseScrollSync()
    saveViewState()
  }
)
</script>

<style scoped>
.random-feed-page { position:relative; }
.random-feed-page, .feed-view {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
  overflow: hidden;
}

/* Keep the snap container at its original height when viewing the wall. */
.feed-view.behind-wall {
  position:absolute;
  inset:0;
  visibility:hidden;
  pointer-events:none;
}

.feed-toolbar {
  display:flex;
  justify-content:space-between;
  align-items:center;
  flex-wrap:wrap;
  gap:6px;
  padding:8px 12px;
}
.feed-switch { display:flex; padding:3px; background:var(--surface-2); border-radius:20px; }
.feed-switch button { padding:6px 10px; border:none; border-radius:18px; font-size:13px; color:var(--text-secondary); background:none; cursor:pointer; }
.feed-switch button[aria-pressed=true] { color:white; background:#2365dc; }
.feed-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.feed-status {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 12px 6px;
  font-size: 11px;
  color: var(--text-secondary);
}

.mode-chip {
  border: 1px solid var(--border-soft);
  border-radius: 999px;
  padding: 2px 10px;
  color: var(--text-secondary);
  background: var(--surface-2);
}

.feed-scroller {
  flex: 1 1 0px;
  min-height: 0;
  overflow-y: auto;
  overflow-anchor: none;
  scroll-snap-type: y mandatory;
  border-radius: 0;
}

.feed-card {
  position: relative;
  height: 100%;
  min-height: 0;
  scroll-snap-align: start;
  border-radius: 0;
  overflow: hidden;
  background:
    radial-gradient(circle at 20% 20%, rgba(25, 137, 250, 0.2), transparent 50%),
    radial-gradient(circle at 80% 80%, rgba(255, 159, 0, 0.18), transparent 45%),
    var(--surface-1);
  box-shadow: none;
}

.feed-image-shell {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  cursor: pointer;
}

.feed-image-tap-hint {
  position: absolute;
  right: 14px;
  bottom: 14px;
  padding: 5px 10px;
  border-radius: 999px;
  font-size: 11px;
  color: #f5f7fa;
  background: rgba(12, 24, 42, 0.68);
  border: 1px solid rgba(255, 255, 255, 0.28);
  pointer-events: none;
}

.feed-image {
  width: 100%;
  height: 100%;
  object-fit: contain;
  transform-origin: center center;
  transition: transform 0.16s ease;
  will-change: transform;
  user-select: none;
}

.feed-overlay {
  position: absolute;
  pointer-events: none;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 32px max(14px, calc(50% - 280px)) 14px;
  background: linear-gradient(180deg, rgba(2, 8, 18, 0) 0%, rgba(2, 8, 18, 0.86) 46%, rgba(2, 8, 18, 0.96) 100%);
  color: #f3f5f8;
}

.feed-meta-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  opacity: 0.95;
}

.feed-source,
.feed-page {
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px;
  padding: 2px 8px;
}

.feed-item-title, .feed-item-author { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.feed-item-title {
  margin: 10px 0 4px;
  font-size: 17px;
  line-height: 1.3;
  color: #fff;
  word-break: break-word;
}

.feed-item-author {
  margin: 0;
  font-size: 13px;
  opacity: 0.9;
}

.quick-actions, .feed-open, .page-steps {
  display:flex; align-items:center; gap:8px; margin-top:10px;
}
.quick-actions { justify-content:space-between; }
.quick-actions button, .page-steps button, .feed-open .van-button { pointer-events:auto; }
.quick-actions button, .page-steps button {
  display:flex; justify-content:center; align-items:center; gap:6px;
  color:white; background:#ffffff12; border:1px solid #ffffff16; border-radius:22px;
  cursor:pointer; padding:0 10px; min-height:38px; font-size:13px;
}
.quick-actions button { flex:1; }
.quick-actions :deep(.van-icon), .page-steps i { font-size:19px; }
.quick-actions .starred i { color:#ffcf69; }
.quick-actions button:disabled, .page-steps button:disabled { opacity:0.45; }
.page-steps { margin-top:0; gap:4px; }
.page-steps button { min-width:38px; padding:0; }
.feed-open .van-button { flex:1; min-height:38px; padding:0 6px; }
@media (hover:hover) {
  .quick-actions button:hover, .page-steps button:hover { background:#ffffff29; }
}
@media (max-width:760px) and (min-height:690px) {
  .feed-overlay { padding:48px 14px 14px; background:linear-gradient(transparent,#07101ec9 45%,#07101ef2); }
  .feed-item-title, .feed-item-author, .feed-meta-row { margin-right:60px; }
  .quick-actions {
    position:absolute; bottom:68px; right:8px; flex-direction:column; gap:6px;
  }
  .quick-actions button {
    width:52px; min-height:56px; padding:4px 0; flex-direction:column; gap:3px;
    border:0; border-radius:16px; font-size:11px; background:#0712228f;
    text-shadow:0 1px 3px #0008; backdrop-filter:blur(8px);
  }
  .quick-actions :deep(.van-icon) { font-size:25px; }
}
@media (max-width:470px) {
  .feed-toolbar { flex-wrap:nowrap; padding:7px 8px; }
  .feed-toolbar-actions { gap:4px; }
  .feed-toolbar-actions .van-button { padding:0 8px; }
  .feed-switch button { padding:7px 8px; }
}
.feed-image { z-index:0; }
.feed-image-shell :deep(video), .feed-image-shell :deep(.clip-tools), .feed-image-tap-hint { z-index:1; }
.feed-overlay { z-index:2; }
.tail-error button { border:none; color:var(--brand-600); background:transparent; cursor:pointer; }
.tail-loading,
.tail-error {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 12px;
  color: var(--text-secondary);
  font-size: 12px;
}

.tail-error {
  color: var(--danger-500, #f56c6c);
}

@media (max-width: 380px) {
  .feed-toolbar { padding:6px; }
  .feed-toolbar-actions { gap:2px; }
  .feed-switch button { padding:6px; }
  .feed-toolbar-actions .van-button { padding:0 6px; }
  .feed-toolbar-actions :deep(.van-icon) { display:none; }
  .quick-actions button { gap:2px; padding-inline:3px; white-space:nowrap; }
}
@media (max-height: 500px) {
  .feed-status, .feed-meta-row, .feed-item-author { display:none; }
  .feed-overlay { padding-top:10px; padding-bottom:6px; }
  .feed-item-title, .quick-actions, .feed-open { margin-top:2px; }
}
@media (max-width: 1023px) {
  .feed-card {
    scroll-snap-stop: always;
  }
}
</style>
