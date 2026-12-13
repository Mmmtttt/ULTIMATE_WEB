import { computed, getCurrentInstance, onBeforeUnmount, ref, unref, watch } from 'vue'
import { showFailToast, showSuccessToast } from 'vant'
import { historyApi } from '@/api/history'

const REPORT_INTERVAL_MS = 10000

export function useVideoPositions(options) {
  const bookmarks = ref([])
  const resumePosition = ref(null)
  const pendingSeek = ref(null)
  const identity = computed(() => ({
    contentId: String(unref(options.contentId) || ''),
    source: unref(options.source) === 'preview' ? 'preview' : 'local',
    enabled: unref(options.enabled) !== false
  }))
  let lastReportedAt = 0
  let reportTimer = null
  let activePart = 0
  let switchingPart = false
  let playbackEnded = false
  let hasPlayed = false
  let activePlaybackIdentity = null
  let writeQueue = Promise.resolve()
  let loadedIdentity = ''
  let loadingIdentity = ''
  let loadPromise = null
  const api = options.api || historyApi

  function enqueueWrite(operation) {
    writeQueue = writeQueue.then(operation, operation)
    return writeQueue
  }

  const basePayload = (kind, position, total, part, note, owner = identity.value) => ({
    kind,
    content_type: 'video',
    source: owner.source,
    content_id: owner.contentId,
    position: Math.max(0, Number(position) || 0),
    total: Math.max(0, Number(total) || 0),
    part: Math.max(0, Number(part) || 0),
    ...(note ? { note: String(note) } : {})
  })

  function load({ force = false } = {}) {
    const { contentId, source } = identity.value
    const key = `${contentId}:${source}`
    if (!contentId || !identity.value.enabled) return Promise.resolve(false)
    if (loadingIdentity === key && loadPromise) return loadPromise
    if (!force && loadedIdentity === key) return Promise.resolve(true)

    loadingIdentity = key
    loadPromise = Promise.all([
      api.positions({ content_type: 'video', source, content_id: contentId, kind: 'bookmark' }),
      api.positions({ content_type: 'video', source, content_id: contentId, kind: 'resume' })
    ]).then(([bookmarkRes, resumeRes]) => {
      if (`${identity.value.contentId}:${identity.value.source}` === key) {
        bookmarks.value = bookmarkRes.data?.items || []
        resumePosition.value = resumeRes.data?.items?.[0] || null
        loadedIdentity = key
      }
      return true
    }).catch((error) => {
      console.warn('加载视频时间点失败:', error)
      return false
    }).finally(() => {
      if (loadingIdentity === key) {
        loadingIdentity = ''
        loadPromise = null
      }
    })
    return loadPromise
  }

  function waitForLoad(timeoutMs = 400) {
    const request = load()
    let timeoutId
    return Promise.race([
      request,
      new Promise((resolve) => { timeoutId = setTimeout(resolve, timeoutMs) })
    ]).finally(() => clearTimeout(timeoutId))
  }

  async function addBookmark(note = '') {
    const player = unref(options.player)
    if (!player || !identity.value.contentId || !identity.value.enabled) return
    const payload = basePayload('bookmark', Math.floor(player.currentTime), player.duration, activePart, note.trim())
    try {
      const result = await api.savePosition(payload)
      if (result?.code !== 200) throw new Error('书签保存失败')
      ;(options.onSuccess || showSuccessToast)('书签已添加')
      await load({ force: true })
    } catch (error) {
      ;(options.onFailure || showFailToast)('添加书签失败')
    }
  }

  async function removeBookmark(item) {
    try {
      const result = await api.removePosition(basePayload('bookmark', item.position, item.total, item.part))
      if (result?.code !== 200) throw new Error('书签删除失败')
      bookmarks.value = bookmarks.value.filter((entry) => entry !== item)
    } catch (error) {
      ;(options.onFailure || showFailToast)('删除书签失败')
    }
  }

  async function reportProgress(force = false) {
    const player = unref(options.player)
    if (!activePlaybackIdentity || !activePlaybackIdentity.enabled || !player || !hasPlayed || switchingPart || playbackEnded || (!force && player.paused) || !Number.isFinite(player.duration) || player.duration <= 0) return
    if (player.ended || (player.currentTime >= player.duration - 0.25 && player.paused)) return
    const now = Date.now()
    if (!force && now - lastReportedAt < REPORT_INTERVAL_MS) return
    lastReportedAt = now
    const payload = basePayload('resume', player.currentTime, player.duration, activePart, '', activePlaybackIdentity)
    try {
      await enqueueWrite(async () => {
        if (playbackEnded || switchingPart) return
        const result = await api.savePosition(payload)
        if (result?.code !== 200) throw new Error('续看进度保存失败')
        resumePosition.value = result.data || payload
      })
    } catch (error) {
      console.warn('上报视频续看进度失败:', error)
    }
  }

  function onTimeUpdate() {
    if (reportTimer) return
    reportTimer = setTimeout(() => {
      reportTimer = null
      reportProgress()
    }, 500)
  }

  async function onEnded({ preserveCurrent = false } = {}) {
    const player = unref(options.player)
    const canPreserve = preserveCurrent && hasPlayed && activePlaybackIdentity?.enabled
      && Number.isFinite(player?.duration) && player.duration > 0
    playbackEnded = true
    switchingPart = false
    hasPlayed = false
    if (reportTimer) clearTimeout(reportTimer)
    reportTimer = null
    const owner = activePlaybackIdentity
    if (!owner?.contentId || !owner.enabled) return
    const endedPart = canPreserve
      ? basePayload('resume', player.currentTime, player.duration, activePart, '', owner)
      : null
    try {
      await enqueueWrite(async () => {
        if (endedPart) {
          const result = await api.savePosition(endedPart)
          if (result?.code !== 200) throw new Error('分段续看进度保存失败')
          resumePosition.value = result.data || endedPart
          return
        }
        const result = await api.removePosition({
          kind: 'resume', content_type: 'video', source: owner.source, content_id: owner.contentId, completed: true
        })
        if (result?.code !== 200) throw new Error('续看记录清理失败')
        resumePosition.value = null
      })
    } catch (error) {
      console.warn('清除已看完的视频续看记录失败:', error)
    }
  }

  function seekWhenReady(player = unref(options.player)) {
    if (!player || pendingSeek.value == null || !Number.isFinite(player.duration)) return false
    const target = pendingSeek.value
    player.currentTime = Math.max(0, Math.min(target, player.duration || target))
    pendingSeek.value = null
    return true
  }

  function setPendingSeek(seconds) {
    const value = Number(seconds)
    if (Number.isFinite(value) && value >= 0) pendingSeek.value = value
  }

  function beginPartSwitch() {
    switchingPart = true
    if (reportTimer) clearTimeout(reportTimer)
    reportTimer = null
  }

  function activatePart(part = unref(options.part)) {
    activePart = Math.max(0, Math.floor(Number(part) || 0))
    switchingPart = false
    playbackEnded = false
    hasPlayed = false
    lastReportedAt = 0
  }

  function markPlaying(part = unref(options.part)) {
    if (playbackEnded || switchingPart) lastReportedAt = 0
    activePart = Math.max(0, Math.floor(Number(part) || 0))
    activePlaybackIdentity = { ...identity.value }
    switchingPart = false
    playbackEnded = false
    hasPlayed = true
  }

  function flushProgress() {
    if (reportTimer) clearTimeout(reportTimer)
    reportTimer = null
    return reportProgress(true)
  }

  const stopIdentityWatch = watch(
    () => `${identity.value.contentId}:${identity.value.source}:${identity.value.enabled}`,
    () => {
      if (identity.value.enabled) void load()
      else {
        bookmarks.value = []
        resumePosition.value = null
        loadedIdentity = ''
      }
    },
    { immediate: true }
  )
  function dispose({ flush = true } = {}) {
    stopIdentityWatch()
    return flush ? flushProgress() : Promise.resolve()
  }

  if (getCurrentInstance()) onBeforeUnmount(() => { void dispose() })

  return {
    bookmarks,
    resumePosition,
    pendingSeek,
    load,
    waitForLoad,
    addBookmark,
    removeBookmark,
    reportProgress,
    markPlaying,
    flushProgress,
    dispose,
    onTimeUpdate,
    onEnded,
    seekWhenReady,
    setPendingSeek,
    beginPartSwitch,
    activatePart
  }
}

// Both detail pages use 1-based episode numbers, while saved positions use 0-based parts.
export function useDetailPlayback({ contentId, source, enabled, player, episodeIndex, episodes, loadPlayUrls, playEpisode }) {
  const mainVideoTime = ref(0)
  const mainVideoReady = ref(false)
  const mainVideoHasPlayed = ref(false)
  const videoPart = computed(() => Math.max(0, (episodeIndex() || 1) - 1))
  const videoPositions = useVideoPositions({ contentId, source, enabled, player, part: videoPart })

  function beginPartSwitch() {
    videoPositions.beginPartSwitch()
    mainVideoReady.value = false
    mainVideoTime.value = 0
  }

  function onMainVideoPlaying() {
    mainVideoReady.value = true
    mainVideoHasPlayed.value = true
    videoPositions.markPlaying(videoPart.value)
    videoPositions.reportProgress()
  }

  function onMainVideoTimeUpdate() {
    mainVideoTime.value = player.value?.currentTime || 0
    videoPositions.onTimeUpdate()
  }

  function onMainVideoPause() {
    mainVideoTime.value = player.value?.currentTime || 0
    videoPositions.reportProgress(true)
  }

  function onMainVideoMetadata() {
    if (!player.value) return
    videoPositions.activatePart(videoPart.value)
    videoPositions.seekWhenReady()
    mainVideoTime.value = player.value.currentTime || 0
    mainVideoReady.value = true
  }

  function onMainVideoEnded() {
    const hasNext = episodes().some(episode => Number(episode.index) > episodeIndex())
    videoPositions.onEnded({ preserveCurrent: hasNext })
  }

  async function jumpToVideoPosition(item) {
    const index = Number(item.part || 0) + 1
    videoPositions.setPendingSeek(item.position)
    if (!player.value) return loadPlayUrls({ episodeIndex: index })
    if (index !== videoPart.value + 1) {
      const episode = episodes().find(entry => entry.index === index)
      return episode ? playEpisode(episode) : loadPlayUrls({ episodeIndex: index })
    }
    if (videoPositions.seekWhenReady() && player.value.paused) {
      await player.value.play().catch(() => {})
    }
  }

  async function startDefaultPlayback() {
    await videoPositions.waitForLoad()
    const saved = videoPositions.resumePosition.value
    if (!saved) return loadPlayUrls()
    videoPositions.setPendingSeek(saved.position)
    return loadPlayUrls({ episodeIndex: Number(saved.part || 0) + 1 })
  }

  async function startRoutePlayback(query) {
    const hasTime = query.t != null && query.t !== '' && Number.isFinite(Number(query.t))
    const hasPart = query.part != null && Number.isInteger(Number(query.part)) && Number(query.part) >= 0
    if (!hasTime && !hasPart) {
      if (query.play === '1' || query.autoplay === '1') await startDefaultPlayback()
      return
    }
    if (hasTime) videoPositions.setPendingSeek(Number(query.t))
    await loadPlayUrls(hasPart ? { episodeIndex: Number(query.part) + 1 } : {})
  }

  return {
    mainVideoTime, mainVideoReady, mainVideoHasPlayed, videoPositions,
    beginPartSwitch, onMainVideoPlaying, onMainVideoTimeUpdate, onMainVideoPause,
    onMainVideoMetadata, onMainVideoEnded, jumpToVideoPosition, startDefaultPlayback, startRoutePlayback
  }
}
