<template>
  <MediaFilterPopup
    v-if="filtering"
    :show="true"
    :applied="applied"
    :tags="tags"
    :authors="authors"
    :lists="lists"
    :loading="loading"
    :is-video-mode="mode === 'video'"
    :extra-tab="wall ? '' : '推荐偏好'"
    :extra-active="preference !== 'random' || hiddenIds.length > 0"
    @update:show="!$event && emit('close')"
    @clear="resetPreferences"
    @apply="apply"
  >
    <template v-if="scope.smartName" #footer>
      <van-cell :title="'智能清单 · ' + scope.smartName" value="取消限定" clickable @click="scope = {}" />
    </template>
    <template #extra>
      <div class="preferences">
        <button v-for="(name, value) in preferences" :key="value" type="button"
          :aria-pressed="preference === value" @click="preference = value">
          {{ name }}<van-icon v-if="preference === value" name="success" />
        </button>
        <button v-if="hiddenIds.length" type="button" @click="hiddenIds = []">
          恢复已隐藏的 {{ hiddenIds.length }} 部作品
        </button>
      </div>
    </template>
  </MediaFilterPopup>
  <van-popup v-else :show="true" round teleport="body" class="feed-options" @click-overlay="emit('close')">
    <header><strong>加入清单</strong>
      <button aria-label="关闭" @click="emit('close')"><van-icon name="cross" /></button>
    </header>
    <van-loading v-if="loading" />
    <div v-else class="options-body">
      <p v-if="!lists.length">请先在管理页创建清单</p>
      <button v-for="list in lists" :key="list.id" class="list-entry" :disabled="saving" @click="add(list)">
        {{ list.name }}<van-icon name="plus" />
      </button>
    </div>
  </van-popup>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { showFailToast, showSuccessToast } from 'vant'
import { listApi } from '@/api/list'
import { tagApi } from '@/api/tag'
import MediaFilterPopup from '@/components/filter/MediaFilterPopup.vue'
import { mediaFilters, mediaFilterQuery, mediaFilterLists } from '@/components/filter/mediaFilters'

const props = defineProps({ panel: String, mode: String, filters: Object, item: Object, authors: Array, wall: Boolean })
const emit = defineEmits(['close', 'apply'])
const filtering = props.panel === 'filter'
const preferences = { random: '随机', score: '高分优先', stale: '久未访问' }
const lists = ref([])
const tags = ref([])
const saving = ref(false)
const loading = ref(true)
const applied = mediaFilters(props.filters)
const scope = ref(props.filters.smartName ? {
  source: props.filters.source, keyword: props.filters.keyword, smartName: props.filters.smartName
} : {})
const preference = ref(props.filters.preference || 'random')
const hiddenIds = ref([...(props.filters.hidden_ids || [])])

function resetPreferences() {
  scope.value = {}
  preference.value = 'random'
  hiddenIds.value = []
}

function apply(draft) {
  if (props.wall) return emit('apply', mediaFilterQuery(draft))
  emit('apply', {
    ...scope.value,
    ...mediaFilterQuery(draft),
    preference: preference.value,
    hidden_ids: hiddenIds.value,
    clips: Boolean(props.filters.clips)
  })
}

onMounted(async () => {
  try {
    const [result, labels] = await Promise.all([listApi.getListAll(props.mode), filtering && tagApi.list(props.mode)])
    if (result.code !== 200 || (filtering && labels.code !== 200)) throw new Error('清单或标签加载失败')
    lists.value = mediaFilterLists(result.data, props.mode).filter(l => filtering || !l.is_default)
    tags.value = labels?.data || []
  } catch (e) { showFailToast(e.message) }
  finally { loading.value = false }
})

async function add(list) {
  saving.value = true
  try {
    const bind = props.mode === 'comic' ? listApi.bindComics : listApi.bindVideos
    const res = await bind(list.id, [props.item.content_id], props.item.source)
    if (res.code !== 200) throw new Error(res.msg)
    showSuccessToast('已加入清单')
    emit('close')
  } catch (e) { showFailToast(e.message) }
  finally { saving.value = false }
}
</script>

<style scoped>
.feed-options { width:min(92vw, 460px); max-height:82vh; max-height:82dvh; display:flex; flex-direction:column; padding:18px; color:var(--text-primary); background:var(--surface-1); }
header, .list-entry, .preferences button { display:flex; align-items:center; justify-content:space-between; gap:12px; }
header { font-size:18px; }
.options-body { overflow-y:auto; margin:12px 0; }
button { font:inherit; color:inherit; border:1px solid var(--border-soft); background:var(--surface-2); border-radius:12px; padding:10px 12px; cursor:pointer; }
.preferences { display:grid; gap:8px; font-size:14px; }
.preferences button[aria-pressed=true] { border-color:var(--brand-500); color:var(--brand-600); background:var(--action-hover-bg); }
.list-entry { width:100%; margin-bottom:8px; }
</style>
