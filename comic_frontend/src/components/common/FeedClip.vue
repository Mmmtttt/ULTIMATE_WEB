<template>
  <video ref="player" class="clip" :class="{ ready }" :style="imageStyle"
    playsinline :muted="muted || soundBlocked" preload="metadata" @loadedmetadata="seekClip" @seeked="begin"
    @playing="playing = true" @pause="playing = false" @timeupdate="track"
    @ended="repeat" @error="fail" />
  <div class="clip-tools" @click.stop @touchstart.stop @touchmove.stop @mousedown.stop>
    <span v-if="error">{{ error }}</span>
    <span v-else-if="!ready">正在定位片段…</span>
    <template v-else>
      <button @click="toggle" :aria-label="playing ? '暂停片段' : '播放片段'"><van-icon :name="playing ? 'pause' : 'play'" /></button>
      <button @click="toggleSound">{{ soundBlocked ? '点击开声' : muted ? '静音' : '有声' }}</button>
      <button @click="shuffle">换一段</button>
      <span>{{ clock(state.position) }} / {{ clock(state.total) }}</span>
    </template>
  </div>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { localPlaybackUrl } from '@/utils/localVideo'

const props = defineProps({ item: Object, imageStyle: Object })
const emit = defineEmits(['position'])
const player = ref(null)
const ready = ref(false)
const playing = ref(false)
const muted = defineModel('muted', { type: Boolean, required: true })
const error = ref('')
const soundBlocked = ref(false)
const state = ref({})
let generation = 0
let timeout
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
  player.value?.pause()
  emit('position', null)
}

async function play() {
  if (disposed || error.value || document.hidden) return
  const el = player.value
  const current = generation
  try {
    await el.play()
  } catch (e) {
    if (disposed || current !== generation || e.name === 'AbortError') return
    if (e.name !== 'NotAllowedError') return fail()
    if (!el.muted) {
      soundBlocked.value = true
      el.muted = true
      return play()
    }
    playing.value = false
  }
}

function toggleSound() {
  const next = !(muted.value || soundBlocked.value)
  soundBlocked.value = false
  muted.value = next
  player.value.muted = next
  if (!next && playing.value) play()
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

function visibility() {
  if (document.hidden) {
    resumeOnVisible = playing.value
    player.value?.pause()
  } else if (resumeOnVisible) play()
}

function loadClip() {
  generation++
  clearTimeout(timeout)
  player.value.pause()
  ready.value = playing.value = soundBlocked.value = false
  seeking = resumeOnVisible = false
  error.value = ''
  state.value = { ...props.item.clip }
  const { content_id, source, clip_episode } = props.item
  if (source !== 'local' || !Number.isInteger(clip_episode) || clip_episode < 1) return fail()
  state.value.part = clip_episode - 1
  timeout = setTimeout(fail, 20000)
  player.value.muted = muted.value
  player.value.src = localPlaybackUrl(`/api/v1/video/local-stream/${encodeURIComponent(content_id)}?episode=${clip_episode}`)
}

watch(() => props.item, loadClip, { flush: 'post' })
onMounted(() => {
  document.addEventListener('visibilitychange', visibility)
  loadClip()
})

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timeout)
  document.removeEventListener('visibilitychange', visibility)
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
