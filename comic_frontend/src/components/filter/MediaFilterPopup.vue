<template>
  <van-popup
    v-model:show="show"
    :position="isDesktop ? 'center' : 'bottom'"
    round
    :style="isDesktop ? { width: 'min(700px, 94vw)', height: '85vh' } : { height: '80%' }"
  >
    <div class="filter-panel">
      <van-nav-bar title="高级筛选" left-text="关闭" @click-left="show = false">
        <template #right>
          <van-button type="primary" size="small" :disabled="loading" @click="emit('apply', filters)">确定</van-button>
        </template>
      </van-nav-bar>
      <van-loading v-if="loading" class="loading" />
      <AdvancedFilter
        v-else
        v-model:include-tags="filters.includeTags"
        v-model:exclude-tags="filters.excludeTags"
        v-model:selected-authors="filters.selectedAuthors"
        v-model:selected-list-ids="filters.selectedListIds"
        v-model:min-score="filters.minScore"
        v-model:unread-only="filters.unreadOnly"
        :tags="tags"
        :authors="authors"
        :lists="lists"
        :is-video-mode="isVideoMode"
        :allow-video-unread="allowVideoUnread"
        :extra-tab="extraTab"
        :extra-active="extraActive"
        @clear="emit('clear')"
      >
        <template #extra><slot name="extra" /></template>
      </AdvancedFilter>
      <div v-if="$slots.footer" class="filter-panel__footer"><slot name="footer" :draft="filters" /></div>
    </div>
  </van-popup>
</template>

<script setup>
import { ref, watch } from 'vue'
import { useDevice } from '@/composables/useDevice'
import AdvancedFilter from './AdvancedFilter.vue'

const show = defineModel('show', { type: Boolean, required: true })
const props = defineProps({
  applied: { type: Object, required: true },
  tags: Array,
  authors: Array,
  lists: Array,
  isVideoMode: Boolean,
  allowVideoUnread: Boolean,
  loading: Boolean,
  extraTab: String,
  extraActive: Boolean
})
const emit = defineEmits(['apply', 'clear'])
const { isDesktop } = useDevice()
const filters = ref({})
watch(show, open => {
  if (!open) return
  // Background refreshes must never read unsaved edits from the popup.
  filters.value = Object.fromEntries(Object.entries(props.applied).map(([key, value]) =>
    [key, Array.isArray(value) ? [...value] : value]
  ))
}, { immediate: true })
</script>

<style scoped>
.filter-panel { height: 100%; display: flex; flex-direction: column; }
.filter-panel :deep(.advanced-filter) { flex: 1; min-height: 0; overflow-y: auto; }
.filter-panel__footer {
  flex: 0 0 auto;
  padding: 10px 16px calc(10px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--border-soft);
  background: var(--surface-1);
}
.filter-panel :deep(.van-nav-bar) { border-radius: 14px 14px 0 0; }
.loading { margin: auto; }
</style>
