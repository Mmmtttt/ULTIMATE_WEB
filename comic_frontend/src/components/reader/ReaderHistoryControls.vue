<template>
  <div class="reader-history-controls">
    <div v-if="visible && enabled" class="history-actions">
      <van-button size="small" @click="saveCurrentBookmark">收藏本页</van-button>
      <van-button size="small" @click="openBookmarkList">本书书签</van-button>
    </div>

    <van-popup
      v-model:show="showBookmarkPanel"
      round
      position="bottom"
      :teleport="teleportTarget || undefined"
      class="bookmark-panel"
    >
      <div class="bookmark-panel-header">
        <strong>本书书签</strong>
        <van-icon name="cross" @click="showBookmarkPanel = false" />
      </div>
      <div v-if="bookmarkLoading" class="bookmark-empty">正在加载...</div>
      <div v-else-if="bookmarks.length === 0" class="bookmark-empty">还没有书签</div>
      <div v-else class="bookmark-list">
        <div v-for="bookmark in bookmarks" :key="`${bookmark.part || 0}-${bookmark.position}`" class="bookmark-item">
          <button class="bookmark-jump" @click="jumpToBookmark(bookmark)">
            <span>第 {{ bookmark.position }} 页</span>
            <small>{{ bookmark.note || '无备注' }}</small>
          </button>
          <van-button size="mini" @click="editBookmark(bookmark)">备注</van-button>
          <van-button size="mini" type="danger" plain @click="deleteBookmark(bookmark)">删除</van-button>
        </div>
      </div>
    </van-popup>

    <van-popup
      v-model:show="showNoteEditor"
      round
      position="center"
      :teleport="teleportTarget || undefined"
      class="bookmark-note-editor"
    >
      <div class="note-editor-content">
        <strong>书签备注</strong>
        <textarea v-model="bookmarkNote" maxlength="500" placeholder="写点备注（可选）" />
        <div class="note-editor-actions">
          <van-button size="small" @click="showNoteEditor = false">取消</van-button>
          <van-button size="small" type="primary" @click="saveBookmarkNote">保存</van-button>
        </div>
      </div>
    </van-popup>

    <van-popup
      v-model:show="showDeleteConfirm"
      round
      position="center"
      :teleport="teleportTarget || undefined"
      class="bookmark-note-editor"
    >
      <div class="note-editor-content">
        <strong>删除书签</strong>
        <span>确定删除第 {{ deletingBookmark?.position }} 页的书签吗？</span>
        <div class="note-editor-actions">
          <van-button size="small" @click="showDeleteConfirm = false">取消</van-button>
          <van-button size="small" type="danger" @click="confirmDeleteBookmark">删除</van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<script setup>
import { onBeforeUnmount, ref, watch } from 'vue'
import { showToast } from 'vant'
import { historyApi } from '@/api/history'

const props = defineProps({
  contentId: { type: [String, Number], required: true },
  source: { type: String, required: true },
  page: { type: Number, required: true },
  total: { type: Number, required: true },
  chapter: { type: String, default: '' },
  enabled: { type: Boolean, default: true },
  visible: { type: Boolean, default: true },
  teleportTarget: { type: Object, default: null }
})

const emit = defineEmits(['jump'])
const showBookmarkPanel = ref(false)
const showNoteEditor = ref(false)
const showDeleteConfirm = ref(false)
const bookmarkLoading = ref(false)
const bookmarks = ref([])
const bookmarkNote = ref('')
const editingBookmark = ref(null)
const deletingBookmark = ref(null)
let resumeTimer = null
let pendingResumePayload = null
let resumeWriteQueue = Promise.resolve()

const makePayload = (kind, position, note, chapter = props.chapter) => ({
  kind,
  content_type: 'comic',
  source: props.source,
  content_id: String(props.contentId),
  position,
  total: props.total,
  part: 0,
  chapter,
  ...(note !== undefined ? { note } : {})
})

const queueResumePayload = (payload) => {
  resumeWriteQueue = resumeWriteQueue.catch(() => {}).then(async () => {
    try {
      const response = payload.position === 0
        ? await historyApi.removePosition(payload)
        : await historyApi.savePosition(payload)
      if (response?.code !== 200) console.error('续看位置接口返回失败:', response)
    } catch (err) {
      console.error('保存续看位置失败:', err)
    }
  })
  return resumeWriteQueue
}

const recordResume = (page) => {
  if (!props.enabled || !props.contentId || props.total <= 0) return
  if (resumeTimer) clearTimeout(resumeTimer)
  const finished = page >= props.total
  pendingResumePayload = makePayload('resume', finished ? 0 : Math.max(1, Math.trunc(page)))
  resumeTimer = setTimeout(() => {
    resumeTimer = null
    flushResume()
  }, 1400)
}

const flushResume = () => {
  if (resumeTimer) {
    clearTimeout(resumeTimer)
    resumeTimer = null
  }
  if (!pendingResumePayload) return Promise.resolve()
  const payload = pendingResumePayload
  pendingResumePayload = null
  return queueResumePayload(payload)
}

const responseItems = (response) => {
  if (response?.code !== 200) throw new Error('书签接口返回失败')
  return Array.isArray(response?.data?.items) ? response.data.items : []
}

const openBookmarkList = async () => {
  const contentId = String(props.contentId)
  const source = props.source
  showBookmarkPanel.value = true
  bookmarkLoading.value = true
  try {
    const response = await historyApi.positions({ content_type: 'comic', source, content_id: contentId, kind: 'bookmark' })
    if (String(props.contentId) !== contentId || props.source !== source) return
    bookmarks.value = responseItems(response)
  } catch (err) {
    if (String(props.contentId) === contentId && props.source === source) showToast('加载书签失败')
  } finally {
    if (String(props.contentId) === contentId && props.source === source) bookmarkLoading.value = false
  }
}

const saveCurrentBookmark = async () => {
  const contentId = String(props.contentId)
  const payload = makePayload('bookmark', Math.max(1, Math.trunc(props.page)))
  try {
    const response = await historyApi.savePosition(payload)
    if (response?.code !== 200) throw new Error('保存书签失败')
    if (String(props.contentId) !== contentId) return
    showToast('已收藏当前页')
    if (showBookmarkPanel.value) await openBookmarkList()
  } catch (err) {
    if (String(props.contentId) === contentId) showToast('保存书签失败')
  }
}

const jumpToBookmark = (bookmark) => {
  showBookmarkPanel.value = false
  emit('jump', Math.max(1, Math.trunc(Number(bookmark.position) || 1)))
}

const editBookmark = (bookmark) => {
  editingBookmark.value = bookmark
  bookmarkNote.value = bookmark.note || ''
  showNoteEditor.value = true
}

const saveBookmarkNote = async () => {
  const bookmark = editingBookmark.value
  if (!bookmark) return
  const contentId = String(props.contentId)
  const payload = makePayload('bookmark', Number(bookmark.position), bookmarkNote.value.trim(), bookmark.chapter || '')
  try {
    const response = await historyApi.savePosition(payload)
    if (response?.code !== 200) throw new Error('保存备注失败')
    if (String(props.contentId) !== contentId) return
    showNoteEditor.value = false
    await openBookmarkList()
    showToast('备注已保存')
  } catch (err) {
    if (String(props.contentId) === contentId) showToast('保存备注失败')
  }
}

const deleteBookmark = (bookmark) => {
  deletingBookmark.value = bookmark
  showDeleteConfirm.value = true
}

const confirmDeleteBookmark = async () => {
  const bookmark = deletingBookmark.value
  if (!bookmark) return
  const contentId = String(props.contentId)
  try {
    const response = await historyApi.removePosition(makePayload('bookmark', Number(bookmark.position)))
    if (response?.code !== 200) throw new Error('删除书签失败')
    if (String(props.contentId) !== contentId) return
    showDeleteConfirm.value = false
    bookmarks.value = bookmarks.value.filter(item =>
      !(Number(item.position) === Number(bookmark.position) && Number(item.part || 0) === Number(bookmark.part || 0))
    )
    showToast('书签已删除')
  } catch (err) {
    if (String(props.contentId) === contentId) showToast('删除书签失败')
  }
}

defineExpose({ recordResume, flushResume })
watch(() => [props.contentId, props.source], () => {
  void flushResume()
  bookmarks.value = []
  showBookmarkPanel.value = false
  showNoteEditor.value = false
  showDeleteConfirm.value = false
})
onBeforeUnmount(() => { void flushResume() })
</script>

<style scoped>
.history-actions,
.bookmark-panel-header,
.bookmark-item,
.note-editor-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.history-actions { justify-content: center; }
.bookmark-panel { max-height: 70vh; padding: 18px 16px calc(18px + env(safe-area-inset-bottom)); box-sizing: border-box; }
.bookmark-panel-header { justify-content: space-between; margin-bottom: 14px; }
.bookmark-panel-header .van-icon { padding: 8px; }
.bookmark-empty { padding: 28px 0; color: #888; text-align: center; }
.bookmark-list { max-height: 52vh; overflow: auto; }
.bookmark-item { padding: 9px 0; border-bottom: 1px solid #eee; }
.bookmark-jump { flex: 1; min-width: 0; border: 0; background: none; text-align: left; color: #222; }
.bookmark-jump span, .bookmark-jump small { display: block; }
.bookmark-jump small { overflow: hidden; color: #888; text-overflow: ellipsis; white-space: nowrap; }
.bookmark-note-editor { width: min(88vw, 420px); padding: 18px; box-sizing: border-box; }
.note-editor-content { display: grid; gap: 12px; }
.note-editor-content textarea { min-height: 100px; padding: 10px; border: 1px solid #ddd; border-radius: 8px; resize: vertical; }
.note-editor-actions { justify-content: flex-end; }

@media (max-width: 768px) {
  .history-actions { gap: 6px; }
}
</style>
