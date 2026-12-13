<template>
  <section class="video-position-panel">
    <div class="position-heading">
      <button
        type="button"
        class="position-toggle"
        :aria-expanded="expanded"
        aria-controls="video-bookmark-content"
        @click="expanded = !expanded"
      >
        <span class="heading-copy">
          <strong>精彩瞬间</strong>
          <span class="bookmark-count">{{ bookmarks.length }} 个书签</span>
        </span>
        <span class="toggle-arrow" aria-hidden="true"></span>
      </button>
      <div class="heading-actions">
        <button
          v-if="resumePosition"
          type="button"
          class="resume-action"
          @click="$emit('jump', resumePosition)"
        >
          续看 {{ formatTime(resumePosition.position) }}<template v-if="resumePosition.part != null"> · 第 {{ resumePosition.part + 1 }} 段</template>
        </button>
        <button v-if="canAdd" type="button" class="quick-add" @click="add">
          <span aria-hidden="true">＋</span> 记下 {{ formatTime(currentTime) }}
        </button>
      </div>
    </div>

    <div v-show="expanded" id="video-bookmark-content" class="bookmark-content">
      <div class="bookmark-create">
        <input
          v-model="note"
          maxlength="200"
          aria-label="书签备注"
          placeholder="为当前时间点添加备注（可选）"
          @keyup.enter="add"
        />
        <button type="button" :disabled="!canAdd" @click="add">添加书签</button>
      </div>
      <div v-if="bookmarks.length" class="bookmark-list">
        <div v-for="item in bookmarks" :key="`${item.part}:${item.position}`" class="bookmark-row">
          <button type="button" class="bookmark-jump" @click="$emit('jump', item)">
            <span class="bookmark-time">{{ formatTime(item.position) }}<template v-if="item.part != null"> · 第 {{ item.part + 1 }} 段</template></span>
            <span class="bookmark-note">{{ item.note || '书签' }}</span>
          </button>
          <button type="button" class="bookmark-delete" aria-label="删除书签" @click="$emit('remove', item)">删除</button>
        </div>
      </div>
      <p v-else class="bookmark-empty">还没有书签。播放到想记下的位置后添加即可。</p>
    </div>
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
const expanded = ref(false)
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
  // Both add entry points share the note field so quick capture can include an optional remark.
  const value = note.value
  emit('add', value)
  note.value = ''
}
</script>

<style scoped>
.video-position-panel {
  margin-top: 12px;
  overflow: hidden;
  border: 1px solid var(--border-soft);
  border-radius: 14px;
  background: var(--surface-2);
}
.position-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 58px;
  padding: 10px 14px;
}
.position-toggle {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  padding: 3px 0;
  border: 0;
  background: transparent;
  color: var(--text-primary);
  text-align: left;
  cursor: pointer;
}
.heading-copy { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; }
.bookmark-count { color: var(--text-secondary); font-size: 12px; font-weight: 500; }
.toggle-arrow {
  width: 8px;
  height: 8px;
  flex: 0 0 auto;
  border-right: 2px solid currentColor;
  border-bottom: 2px solid currentColor;
  transform: rotate(45deg) translateY(-2px);
  transition: transform 160ms ease;
}
.position-toggle[aria-expanded="true"] .toggle-arrow { transform: rotate(225deg) translate(-2px, -1px); }
.position-toggle:focus-visible, .heading-actions button:focus-visible, .bookmark-content button:focus-visible,
.bookmark-content input:focus-visible { outline: 2px solid var(--text-link, #2468b4); outline-offset: 3px; }
.heading-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.heading-actions button {
  min-height: 34px;
  padding: 6px 10px;
  border: 1px solid var(--border-soft);
  border-radius: 9px;
  background: var(--surface-1);
  color: var(--text-link, #2468b4);
  cursor: pointer;
  white-space: nowrap;
  font-size: 13px;
}
.heading-actions .quick-add { border-color: transparent; background: var(--text-link, #2468b4); color: #fff; }
.bookmark-content { padding: 0 14px 12px; animation: reveal-content 160ms ease-out; }
.bookmark-create { display: flex; align-items: center; gap: 9px; }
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
.bookmark-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 9px 0; border-top: 1px solid var(--border-soft); }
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
@keyframes reveal-content { from { opacity: 0; transform: translateY(-3px); } to { opacity: 1; transform: translateY(0); } }
@media (max-width: 560px) {
  .position-heading { align-items: flex-start; flex-direction: column; gap: 8px; padding: 12px; }
  .position-toggle { width: 100%; justify-content: space-between; }
  .heading-actions { width: 100%; justify-content: flex-start; flex-wrap: wrap; }
  .bookmark-content { padding: 0 12px 12px; }
  .bookmark-create { align-items: stretch; flex-direction: column; }
  .bookmark-create button { align-self: flex-end; min-height: 36px; }
  .bookmark-row { align-items: flex-start; }
  .bookmark-jump { flex-direction: column; gap: 3px; }
}
@media (prefers-reduced-motion: reduce) { .toggle-arrow, .bookmark-content { animation: none; transition: none; } }
</style>
