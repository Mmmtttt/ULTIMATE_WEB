<template>
  <section class="video-position-panel">
    <header class="position-heading">
      <strong>续看与时间点</strong>
      <span v-if="resumePosition" class="resume-action" @click="$emit('jump', resumePosition)">
        续看 {{ formatTime(resumePosition.position) }}<template v-if="resumePosition.part"> · 第 {{ resumePosition.part + 1 }} 段</template>
      </span>
    </header>
    <div class="bookmark-create">
      <input v-model="note" maxlength="200" placeholder="为当前时间点添加备注（可选）" @keyup.enter="add" />
      <button type="button" :disabled="!canAdd" @click="add">添加书签</button>
    </div>
    <div v-if="bookmarks.length" class="bookmark-list">
      <div v-for="item in bookmarks" :key="`${item.part}:${item.position}`" class="bookmark-row">
        <button type="button" class="bookmark-jump" @click="$emit('jump', item)">
          <span class="bookmark-time">{{ formatTime(item.position) }}<template v-if="item.part"> · 第 {{ item.part + 1 }} 段</template></span>
          <span class="bookmark-note">{{ item.note || '书签' }}</span>
        </button>
        <button type="button" class="bookmark-delete" aria-label="删除书签" @click="$emit('remove', item)">删除</button>
      </div>
    </div>
    <p v-else class="bookmark-empty">还没有书签。播放到想记下的位置后添加即可。</p>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  bookmarks: { type: Array, default: () => [] },
  resumePosition: { type: Object, default: null },
  currentTime: { type: Number, default: 0 },
  playing: { type: Boolean, default: false }
})
const emit = defineEmits(['add', 'jump', 'remove'])
const note = ref('')
const canAdd = computed(() => props.playing && Number.isFinite(props.currentTime))

function formatTime(value) {
  const seconds = Math.max(0, Math.floor(Number(value) || 0))
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const remainder = seconds % 60
  return hours
    ? `${hours}:${String(minutes).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`
    : `${minutes}:${String(remainder).padStart(2, '0')}`
}

function add() {
  if (!canAdd.value) return
  emit('add', note.value)
  note.value = ''
}
</script>

<style scoped>
.video-position-panel {
  margin-top: 12px;
  padding: 14px;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--surface-2);
}
.position-heading, .bookmark-row, .bookmark-create {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.position-heading { margin-bottom: 10px; color: var(--text-primary); }
.resume-action { color: var(--text-link, #2468b4); cursor: pointer; font-size: 13px; }
.bookmark-create input {
  flex: 1;
  min-width: 0;
  padding: 9px 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--surface-1);
  color: var(--text-primary);
}
.bookmark-create button, .bookmark-delete {
  border: 0;
  background: transparent;
  color: var(--text-link, #2468b4);
  cursor: pointer;
  white-space: nowrap;
}
.bookmark-create button:disabled { opacity: .45; cursor: not-allowed; }
.bookmark-list { max-height: 260px; margin-top: 8px; overflow-y: auto; overscroll-behavior: contain; }
.bookmark-row { padding: 8px 0; border-top: 1px solid var(--border-soft); }
.bookmark-jump {
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 10px;
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--text-primary);
  text-align: left;
  cursor: pointer;
}
.bookmark-time { flex: 0 0 auto; font-variant-numeric: tabular-nums; font-weight: 700; }
.bookmark-note { overflow: hidden; color: var(--text-secondary); text-overflow: ellipsis; white-space: nowrap; }
.bookmark-empty { margin: 10px 0 0; color: var(--text-secondary); font-size: 13px; }
</style>
