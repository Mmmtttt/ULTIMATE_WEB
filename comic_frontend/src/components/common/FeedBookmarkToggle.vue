<template>
  <button type="button" class="bookmark-toggle" :aria-pressed="!!saved" :disabled="pending"
    :title="saved ? '取消书签' : '添加书签'" @click="toggle">
    <van-icon :name="saved ? 'like' : 'like-o'" />
    <span>{{ saved ? '已标记' : '书签' }}</span>
  </button>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { showConfirmDialog, showFailToast, showToast } from 'vant'
import { historyApi } from '@/api/history'

const props = defineProps({ item: { type: Object, required: true } })
const pending = ref(false)
const entries = ref(null)
const pinned = ref(null)
const identity = computed(() => ({
  kind: 'bookmark', content_type: props.item.mode, source: props.item.source, content_id: props.item.content_id
}))
const point = computed(() => {
  const clip = props.item.clip
  return {
    ...identity.value, part: clip?.part ?? 0,
    position: clip ? Math.floor(clip.position) : props.item.page_num,
    total: clip ? Math.ceil(clip.total) : props.item.total_pages
  }
})
const saved = computed(() => pinned.value || entries.value?.find(entry =>
  (entry.part ?? 0) === point.value.part && entry.position === point.value.position
))

// A playing clip advances every few milliseconds. Keep the heart tied to the
// actual second saved, not to whichever second happens to be on screen next.
watch(() => props.item.clip?.start, () => { pinned.value = null })

async function lookup() {
  const result = await historyApi.positions(identity.value)
  if (result.code !== 200) throw new Error(result.msg)
  entries.value = result.data.items
  const clip = props.item.clip
  const mark = props.item.clipBookmark
  if (clip && mark?.start === clip.start) {
    pinned.value = entries.value.find(entry => entry.part === clip.part && entry.position === mark.position)
  }
}

pending.value = true
lookup().catch(() => showFailToast('书签读取失败，点击重试')).finally(() => { pending.value = false })

async function toggle() {
  if (pending.value) return
  pending.value = true
  const target = point.value
  const start = props.item.clip?.start
  const existing = saved.value
  try {
    if (!entries.value) return await lookup()
    if (existing?.note && !await showConfirmDialog({
      title: '取消书签？', message: '此书签包含备注，取消后备注也会删除。', confirmButtonText: '删除'
    }).then(() => true, () => false)) return
    const result = existing ? await historyApi.removePosition(existing) : await historyApi.savePosition(target)
    if (result.code !== 200) throw new Error(result.msg)
    if (existing) {
      entries.value = entries.value.filter(entry => entry !== existing)
      pinned.value = null
      if (props.item.clip) props.item.clipBookmark = null
    } else {
      entries.value.push(target)
      if (props.item.clip && props.item.clip.start === start) {
        pinned.value = target
        props.item.clipBookmark = { start, position: target.position }
      }
    }
    showToast(existing ? '已取消书签' : '已保存到书签')
  } catch (error) {
    showFailToast(error.message || '更新书签失败')
  } finally {
    pending.value = false
  }
}
</script>

<style scoped>
.bookmark-toggle[aria-pressed="true"] .van-icon { color: #ff4967; }
@media (prefers-reduced-motion: no-preference) {
  .bookmark-toggle[aria-pressed="true"] .van-icon { animation: mark .24s ease-out; }
}
@keyframes mark { 50% { transform: scale(1.25); } }
</style>
