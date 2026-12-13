<template>
  <video ref="player" class="clip" :class="{ ready }" :style="imageStyle"
    playsinline muted preload="metadata" @loadedmetadata="seekClip" @seeked="begin"
    @playing="playing = true" @pause="playing = false" @timeupdate="track"
    @ended="repeat" @error="fail" />
  <div class="clip-tools" @click.stop @touchstart.stop @touchmove.stop @mousedown.stop>
    <span v-if="error">{{ error }}</span>
    <span v-else-if="!ready">正在定位片段…</span>
    <template v-else>
      <button @click="toggle" :aria-label="playing ? '暂停片段' : '播放片段'"><van-icon :name="playing ? 'pause' : 'play'" /></button>
      <button @click="toggleSound">{{ muted ? '静音' : '有声' }}</button>
      <button @click="shuffle">换一段</button>
      <span>{{ clock(state.position) }} / {{ clock(state.total) }}</span>
    </template>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { videoApi } from '@/api/video'
import { resolvePlayProviderGroups } from '@/utils/videoPlaybackModel'
import { toBackendUrl } from '@/utils/url'

const props = defineProps({ item: Object, imageStyle: Object })
const emit = defineEmits(['position'])
const player = ref(null)
const ready = ref(false)
const playing = ref(false)
const muted = ref(true)
const error = ref('')
const state = ref({ ...props.item.clip })
const request = new AbortController()
let hls, timeout
let disposed = false
let seeking = false
let resumeOnVisible = false

function clock(seconds) {
  const s = Math.floor(seconds || 0)
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .slice(s >= 3600 ? 0 : 1).map(n => String(n).padStart(2, '0')).join(':')
}

function fail() {
  if (disposed || error.value) return
  clearTimeout(timeout)
  ready.value = false
  error.value = '片段不可用，可查看详情或上滑'
  request.abort()
  player.value?.pause()
  hls?.destroy()
  hls = null
  emit('position', null)
}

function play() {
  if (!disposed && !error.value && !document.hidden) {
    player.value.play().catch(e => {
      if (e.name !== 'NotAllowedError' && e.name !== 'AbortError') fail()
    })
  }
}

function begin() {
  if (!seeking || disposed || error.value) return
  // Some sources silently restart at zero when byte-range seeking isn't supported.
  if (Math.abs(player.value.currentTime - state.value.position) > 1) return fail()
  clearTimeout(timeout)
  seeking = false
  ready.value = true
  track()
  play()
}

function seekClip() {
  const el = player.value
  if (!el || error.value || disposed) return
  const total = el.duration
  if (!Number.isFinite(total) || total <= 0) return fail()
  const range = Math.max(0, total - 30)
  const start = state.value.start ?? Math.floor(range * (0.05 + Math.random() * 0.9))
  const position = state.value.position ?? start
  state.value = { part: state.value.part, total, start, position }
  seeking = true
  try {
    el.currentTime = Math.min(total, position)
  } catch { return fail() }
  if (!el.seeking) begin()
}

function repeat() {
  const el = player.value
  if (!el || !ready.value || seeking) return
  state.value.position = state.value.start
  timeout = setTimeout(fail, 20000)
  seekClip()
}

function track() {
  const el = player.value
  if (!el || !ready.value || seeking || disposed) return
  if (el.currentTime >= state.value.start + 30) return repeat()
  state.value.position = el.currentTime
  emit('position', { ...state.value })
}

function shuffle() {
  state.value = { part: state.value.part }
  ready.value = false
  emit('position', null)
  player.value.pause()
  timeout = setTimeout(fail, 20000)
  seekClip()
}

function toggle() {
  if (playing.value) player.value.pause()
  else play()
}

function toggleSound() {
  muted.value = !muted.value
  player.value.muted = muted.value
}

function visibility() {
  if (document.hidden) {
    resumeOnVisible = playing.value
    player.value?.pause()
  } else if (resumeOnVisible) play()
}

onMounted(async () => {
  document.addEventListener('visibilitychange', visibility)
  timeout = setTimeout(fail, 20000)
  try {
    const item = props.item
    const getUrls = item.source === 'preview' ? videoApi.getRecommendationPlayUrls : videoApi.getPlayUrls
    const result = await getUrls(item.content_id, {}, request.signal)
    if (disposed || error.value) return
    const { providerGroups, defaultProviderKey } = resolvePlayProviderGroups(result.data)
    const groups = providerGroups.filter(g => g.available_sources.length)
    const group = groups.find(g => g.key === defaultProviderKey) || groups[0]
    if (!group) return fail()
    const sources = group.available_sources
    const episodic = group.selection_mode === 'episodes'
    const source = episodic
      ? sources.find(s => s.episode_index === state.value.part + 1) || sources[Math.floor(Math.random() * sources.length)]
      : sources[0]
    state.value.part = episodic ? source.episode_index - 1 : 0
    const stream = source.streams[0]
    let path = stream.proxy_url || stream.url
    if (!path) return fail()
    if (/^\/proxy(2\?|\/)/.test(path)) path = '/api/v1/video' + path
    if (path.startsWith('/v1/')) path = '/api' + path
    const url = toBackendUrl(path)
    const el = player.value
    el.muted = true
    if (/m3u8|hls/i.test(stream.type + url) && !el.canPlayType('application/vnd.apple.mpegurl')) {
      const { default: Hls } = await import('hls.js')
      if (disposed || error.value) return
      if (!Hls.isSupported()) return fail()
      hls = new Hls({ maxBufferLength: 15, maxMaxBufferLength: 30, xhrSetup(xhr, requestUrl) {
        if (new URL(requestUrl, location.href).origin !== new URL(toBackendUrl('/api/'), location.href).origin) return
        xhr.withCredentials = true
        const token = window.__ULTIMATE_NORMAL_AUTH_TOKEN
        if (token) xhr.setRequestHeader('X-Ultimate-Normal-Token', token)
      } })
      hls.on(Hls.Events.ERROR, (_, data) => { if (data.fatal) fail() })
      hls.loadSource(url)
      hls.attachMedia(el)
    } else {
      el.src = url
    }
  } catch { fail() }
})

onBeforeUnmount(() => {
  disposed = true
  request.abort()
  clearTimeout(timeout)
  document.removeEventListener('visibilitychange', visibility)
  hls?.destroy()
  const el = player.value
  el?.pause()
  el?.removeAttribute('src')
  el?.load()
})
</script>

<style scoped>
.clip { position:absolute; inset:0; width:100%; height:100%; object-fit:contain; opacity:0; pointer-events:none; background:#080c14; }
.clip.ready { opacity:1; }
.clip-tools { position:absolute; top:12px; left:50%; transform:translateX(-50%); display:flex; align-items:center; max-width:98%; white-space:nowrap; border-radius:24px; background:#0a1326c9; color:white; font-size:12px; padding:0 10px; }
.clip-tools span { padding:10px 4px; font-variant-numeric:tabular-nums; }
.clip-tools button { min-height:40px; padding:0 9px; background:none; color:inherit; border:0; cursor:pointer; }
</style>
