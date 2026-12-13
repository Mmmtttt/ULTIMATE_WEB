<template>
  <van-popup :show="true" round teleport="body" class="feed-options" @click-overlay="emit('close')">
    <header><strong>{{ filtering ? '筛选随机流' : '加入清单' }}</strong>
      <button aria-label="关闭" @click="emit('close')"><van-icon name="cross" /></button>
    </header>
    <van-loading v-if="loading" />
    <div v-else class="options-body">
      <template v-if="filtering">
        <h4>推荐偏好</h4>
        <div class="chips">
          <button v-for="(name, value) in preferences" :key="value"
            :aria-pressed="draft.preference === value" @click="draft.preference = value">{{ name }}</button>
          <button :aria-pressed="draft.unread_only" @click="draft.unread_only = !draft.unread_only">仅未读</button>
        </div>
        <h4>限定清单</h4>
        <div class="chips">
          <button :aria-pressed="!draft.list_id" @click="draft.list_id = ''">不限</button>
          <button v-for="list in lists" :key="list.id" :aria-pressed="draft.list_id === list.id"
            @click="draft.list_id = list.id">{{ list.name }}</button>
        </div>
        <h4>标签 <small>点一次包含，再点排除，第三次取消</small></h4>
        <input v-model.trim="keyword" type="search" placeholder="搜索标签" />
        <div class="chips tags">
          <button v-for="tag in matches" :key="tag.id" :class="{ excluded: draft.exclude_tags.includes(tag.id) }"
            :aria-pressed="draft.include_tags.includes(tag.id)" @click="cycle(tag.id)">
            {{ draft.include_tags.includes(tag.id) ? '＋' : draft.exclude_tags.includes(tag.id) ? '－' : '' }}{{ tag.name }}
          </button>
        </div>
        <small v-if="draft.hidden_ids.length">已隐藏 {{ draft.hidden_ids.length }} 部作品，重置可恢复</small>
      </template>
      <template v-else>
        <p v-if="!lists.length">请先在管理页创建清单</p>
        <button v-for="list in lists" :key="list.id" class="list-entry" :disabled="saving" @click="add(list)">
          {{ list.name }}<van-icon name="plus" />
        </button>
      </template>
    </div>
    <footer v-if="filtering">
      <van-button round @click="draft = initial({}); keyword = ''">重置</van-button>
      <van-button round type="primary" @click="emit('apply', { ...draft, clips: !!filters.clips })">应用筛选</van-button>
    </footer>
  </van-popup>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { showFailToast, showSuccessToast } from 'vant'
import { listApi } from '@/api/list'
import { tagApi } from '@/api/tag'

const props = defineProps({ panel: String, mode: String, filters: Object, item: Object })
const emit = defineEmits(['close', 'apply'])
const filtering = props.panel === 'filter'
const preferences = { random: '随机', score: '高分优先', stale: '久未访问' }
const lists = ref([])
const tags = ref([])
const saving = ref(false)
const loading = ref(true)
const keyword = ref('')
const initial = f => ({
  preference: f.preference || 'random', list_id: f.list_id || '', unread_only: !!f.unread_only,
  include_tags: [...(f.include_tags || [])], exclude_tags: [...(f.exclude_tags || [])],
  hidden_ids: [...(f.hidden_ids || [])]
})
const draft = ref(initial(props.filters))
const matches = computed(() => tags.value.filter(t => t.name.toLowerCase().includes(keyword.value.toLowerCase())))
function cycle(id) {
  const { include_tags: includes, exclude_tags: excludes } = draft.value
  if (includes.includes(id)) {
    includes.splice(includes.indexOf(id), 1)
    excludes.push(id)
  } else if (excludes.includes(id)) excludes.splice(excludes.indexOf(id), 1)
  else includes.push(id)
}

onMounted(async () => {
  try {
    const [result, labels] = await Promise.all([listApi.getListAll(props.mode), filtering && tagApi.list(props.mode)])
    if (result.code !== 200 || (filtering && labels.code !== 200)) throw new Error('清单或标签加载失败')
    lists.value = result.data.filter(l => (!l.content_type || l.content_type === props.mode) && (filtering || !l.is_default))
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
header, footer, .list-entry { display:flex; align-items:center; justify-content:space-between; gap:12px; }
header { font-size:18px; }
.options-body { overflow-y:auto; margin:12px 0; }
h4 { margin:12px 0 8px; font-size:14px; }
small { font-weight:400; color:var(--text-secondary); }
.chips { display:flex; gap:6px; flex-wrap:wrap; }
button, input { font:inherit; color:inherit; border:0; background:var(--surface-2); border-radius:12px; padding:9px 11px; }
button { cursor:pointer; }
.chips button { font-size:13px; }
button[aria-pressed=true] { background:#2465dd; color:white; }
button.excluded { background:#ffe5e7; color:#b32440; }
input, .list-entry { width:100%; margin-bottom:8px; }
.tags { max-height:24vh; overflow-y:auto; }
footer .van-button { flex:1; }
</style>
