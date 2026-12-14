<template>
  <div class="list-manage desktop-page-shell manage-page-shell">
    <van-nav-bar
      title="清单管理"
      left-text="返回"
      left-arrow
      @click-left="$router.back()"
    >
      <template #right>
        <div class="nav-right">
          <van-button size="mini" plain type="primary" round class="nav-action-btn" @click="showImportDialog = true">
            导入
          </van-button>
          <van-button size="mini" type="primary" round class="nav-action-btn" @click="showCreateDialog = true">
            新建
          </van-button>
        </div>
      </template>
    </van-nav-bar>
    
    <van-loading v-if="loading" class="loading-center" />
    
    <van-empty v-else-if="lists.length === 0 && smartLists.length === 0" description="暂无清单" />
    
    <van-cell-group v-if="!loading && lists.length > 0" inset class="list-group">
      <van-swipe-cell v-for="list in lists" :key="list.id">
        <van-cell
          :title="list.name"
          :label="list.desc || '暂无描述'"
          is-link
          @click="goToDetail(list.id)"
        >
          <template #value>
            <div class="list-counts">
              <van-button
                v-if="list.platform"
                size="mini"
                type="success"
                plain
                round
                class="sync-btn-inline"
                @click.stop="syncList(list)"
              >
                同步
              </van-button>
              <span v-if="list.content_type === 'comic'" class="count-pill">漫画 {{ list.comic_count }}</span>
              <span v-if="list.content_type === 'video'" class="count-pill">视频 {{ list.video_count }}</span>
              <template v-if="isDesktop && !list.is_default">
                <van-button
                  size="mini"
                  type="primary"
                  plain
                  round
                  class="sync-btn-inline"
                  @click.stop="openEditDialog(list)"
                >
                  编辑
                </van-button>
                <van-button
                  size="mini"
                  type="danger"
                  plain
                  round
                  class="sync-btn-inline"
                  @click.stop="confirmDelete(list)"
                >
                  删除
                </van-button>
              </template>
            </div>
          </template>
          <template #icon>
            <div class="list-icon-wrap">
              <van-icon v-if="list.is_default" name="star" color="#ffd21e" size="16" class="list-icon" />
              <van-icon v-else name="list-switch" size="16" class="list-icon" />
            </div>
          </template>
        </van-cell>
        <template #right v-if="!list.is_default && !isDesktop">
          <van-button square type="primary" text="编辑" class="edit-btn" @click="openEditDialog(list)" />
          <van-button square type="danger" text="删除" @click="confirmDelete(list)" />
        </template>
      </van-swipe-cell>
    </van-cell-group>

    <section v-if="!loading && smartLists.length > 0" class="smart-list-section">
      <div class="smart-list-heading">
        <strong>智能清单</strong>
        <span>按规则实时匹配</span>
      </div>
      <van-cell-group inset class="list-group">
        <van-cell
          v-for="item in smartLists"
          :key="item.id"
          :title="item.name"
          :label="`${item.source === 'preview' ? '预览库' : '本地库'} · ${item.contentType === 'video' ? '视频' : '漫画'} · 自动匹配最新数据`"
          is-link
          class="smart-row"
          @click="openSmartList(item)"
        >
          <template #value>
            <van-button size="mini" type="primary" plain round @click.stop="playSmartList(item)">随机</van-button>
            <van-button size="mini" plain round @click.stop="openSmartList(item, true)">编辑</van-button>
            <van-button size="mini" type="danger" plain round @click.stop="confirmDeleteSmartList(item)">
              删除
            </van-button>
          </template>
          <template #icon>
            <div class="list-icon-wrap"><van-icon name="bookmark-o" size="16" class="list-icon" /></div>
          </template>
        </van-cell>
      </van-cell-group>
    </section>
    
    <van-popup v-model:show="showCreateDialog" round position="center" teleport="body">
      <div class="dialog-content">
        <h3>新建清单</h3>
        <van-field v-model="newListName" label="清单名称" placeholder="请输入清单名称" />
        <van-field v-model="newListDesc" label="清单描述" placeholder="请输入清单描述（可选）" />
        <div class="dialog-buttons">
          <van-button @click="showCreateDialog = false">取消</van-button>
          <van-button type="primary" @click="createList" :loading="creating">确定</van-button>
        </div>
      </div>
    </van-popup>
    
    <van-popup v-model:show="showEditDialog" round position="center" teleport="body">
      <div class="dialog-content">
        <h3>编辑清单</h3>
        <van-field v-model="editListName" label="清单名称" placeholder="请输入清单名称" />
        <van-field v-model="editListDesc" label="清单描述" placeholder="请输入清单描述（可选）" />
        <div class="dialog-buttons">
          <van-button @click="showEditDialog = false">取消</van-button>
          <van-button type="primary" @click="updateList" :loading="updating">确定</van-button>
        </div>
      </div>
    </van-popup>
    
    <van-popup v-model:show="showImportDialog" round position="bottom" :style="{ height: '80%' }">
      <div class="import-dialog">
        <div class="import-header">
          <h3>导入清单</h3>
          <van-icon name="cross" size="20" @click="showImportDialog = false" />
        </div>
        
        <div class="import-content">
          <div class="import-step" v-if="currentStep === 1">
            <h4>选择平台</h4>
            <van-radio-group v-model="selectedPlatform">
              <van-cell-group inset>
                <van-cell v-for="platform in availablePlatforms" :key="platform.value" :title="platform.label" clickable @click="selectedPlatform = platform.value">
                  <template #right-icon>
                    <van-radio :name="platform.value" />
                  </template>
                </van-cell>
              </van-cell-group>
            </van-radio-group>
            <div class="step-buttons">
              <van-button type="primary" block @click="goToStep2" :disabled="!selectedPlatform">下一步</van-button>
            </div>
          </div>
          
          <div class="import-step" v-if="currentStep === 2">
            <div class="step-header">
              <van-icon name="arrow-left" size="20" @click="currentStep = 1" />
              <h4>选择导入方式</h4>
            </div>
            <van-radio-group v-model="importMethod">
              <van-cell-group inset>
                <van-cell title="通过清单编号导入" clickable @click="importMethod = 'id'">
                  <template #right-icon>
                    <van-radio name="id" />
                  </template>
                </van-cell>
                <van-cell title="从我的清单导入" clickable @click="importMethod = 'mylist'">
                  <template #right-icon>
                    <van-radio name="mylist" />
                  </template>
                </van-cell>
              </van-cell-group>
            </van-radio-group>
            
            <div v-if="importMethod === 'id'" class="input-section">
              <van-field v-model="listIdInput" label="清单编号" placeholder="请输入清单编号" />
            </div>
            
            <div v-if="importMethod === 'mylist'" class="list-section">
              <van-loading v-if="loadingPlatformLists" class="loading-small" />
              <van-empty v-else-if="platformLists.length === 0" description="暂无清单" />
              <van-cell-group v-else inset>
                <van-cell 
                  v-for="list in platformLists" 
                  :key="list.list_id"
                  :title="list.list_name"
                  :label="`${list.video_count} 部影片`"
                  clickable
                  :is-link="true"
                  :class="{ 'selected': selectedPlatformList?.list_id === list.list_id }"
                  @click="selectPlatformList(list)"
                >
                  <template #icon>
                    <van-icon 
                      v-if="selectedPlatformList?.list_id === list.list_id" 
                      name="success" 
                      color="#07c160" 
                    />
                  </template>
                </van-cell>
              </van-cell-group>
            </div>
            
            <div class="step-buttons">
              <van-button type="primary" block @click="goToStep3" :disabled="!canGoStep3">下一步</van-button>
            </div>
          </div>
          
          <div class="import-step" v-if="currentStep === 3">
            <div class="step-header">
              <van-icon name="arrow-left" size="20" @click="currentStep = 2" />
              <h4>确认导入</h4>
            </div>
            
            <div class="confirm-section">
              <van-cell-group inset>
                <van-cell title="平台" :value="getPlatformLabel(selectedPlatform)" />
                <van-cell title="清单" :value="selectedPlatformList?.list_name || listIdInput" />
                <van-cell title="内容数量" :value="selectedPlatformList?.video_count || '未知'" />
                <van-cell title="目标清单" :value="getTargetListName()" />
                <van-cell title="导入位置" value="预览库（固定）" />
              </van-cell-group>
            </div>
            
            <div class="step-buttons">
              <van-button type="primary" block @click="doImport" :loading="importing">开始导入</van-button>
            </div>
          </div>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<script setup>
import { ref, onMounted, computed, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useListStore, useModeStore, useImportTaskStore, useAuthStore } from '@/stores'
import { showConfirmDialog, showSuccessToast, showFailToast } from 'vant'
import listApi from '@/api/list'
import { fetchProtocolPlatformOptions } from '@/utils'
import { deleteSmartList, loadSmartLists } from '@/utils/smartLists'
import { useDevice } from '@/composables/useDevice'

const router = useRouter()
const listStore = useListStore()
const modeStore = useModeStore()
const importTaskStore = useImportTaskStore()
const authStore = useAuthStore()
const { isDesktop } = useDevice()

const loading = ref(false)
const creating = ref(false)
const updating = ref(false)
const showCreateDialog = ref(false)
const showEditDialog = ref(false)
const newListName = ref('')
const newListDesc = ref('')
const editListName = ref('')
const editListDesc = ref('')
const editingListId = ref('')

const lists = ref([])
const smartLists = ref([])


const currentContentType = computed(() => modeStore.isVideoMode ? 'video' : 'comic')

const showImportDialog = ref(false)
const currentStep = ref(1)
const selectedPlatform = ref('')
const importMethod = ref('')
const listIdInput = ref('')
const platformLists = ref([])
const loadingPlatformLists = ref(false)
const selectedPlatformList = ref(null)
const importing = ref(false)
const syncing = ref(false)
const availablePlatforms = ref([])

const canGoStep3 = computed(() => {
  if (importMethod.value === 'id') {
    return listIdInput.value.trim() !== ''
  } else if (importMethod.value === 'mylist') {
    return selectedPlatformList.value !== null
  }
  return false
})

async function loadAvailablePlatforms() {
  try {
    const options = await fetchProtocolPlatformOptions({
      mediaType: currentContentType.value
    })
    availablePlatforms.value = options
      .filter((item) => {
        const capabilities = new Set(item.capabilities || [])
        const virtualLists = Array.isArray(item.plugin?.collections?.virtual_lists)
          ? item.plugin.collections.virtual_lists
          : []
        return (
          capabilities.has('collection.list') ||
          capabilities.has('collection.detail') ||
          capabilities.has('collection.favorites') ||
          capabilities.has('collection.favorites_basic') ||
          virtualLists.length > 0
        )
      })
      .map((item) => ({
        label: item.label,
        value: String(item.platform || '').trim().toUpperCase()
      }))
  } catch (error) {
    availablePlatforms.value = []
    console.error('加载平台列表失败', error)
  }

  if (!availablePlatforms.value.some(item => item.value === selectedPlatform.value)) {
    selectedPlatform.value = availablePlatforms.value[0]?.value || ''
  }
}

async function loadLists() {
  loading.value = true
  await listStore.fetchLists(currentContentType.value)
  lists.value = listStore.lists
  console.log('清单列表数据:', lists.value)
  loading.value = false
}

async function loadSavedSmartLists() {
  try {
    smartLists.value = await loadSmartLists()
  } catch (error) {
    smartLists.value = []
    showFailToast('加载智能清单失败')
  }
}

function openSmartList(item, edit = false) {
  modeStore.setMode(item.contentType === 'video' ? 'video' : 'comic')
  router.push({
    name: item.source === 'preview' ? 'Preview' : 'Library',
    query: { smartListId: item.id, edit: edit ? '1' : undefined },
  })
}

function playSmartList(item) {
  modeStore.setMode(item.contentType)
  router.push({ path: '/random-feed', query: { smartListId: item.id } })
}

async function confirmDeleteSmartList(item) {
  try {
    await showConfirmDialog({
      title: '删除智能清单',
      message: `确定删除「${item.name}」吗？不会影响普通清单或其中的内容。`,
    })
    smartLists.value = await deleteSmartList(item)
    showSuccessToast('智能清单已删除')
  } catch (error) {
    if (error) return
  }
}

function goToDetail(listId) {
  router.push(`/list/${listId}`)
}

function openEditDialog(list) {
  editingListId.value = list.id
  editListName.value = list.name
  editListDesc.value = list.desc || ''
  showEditDialog.value = true
}

async function createList() {
  if (!newListName.value.trim()) {
    showFailToast('请输入清单名称')
    return
  }
  
  creating.value = true
  const result = await listStore.createList(newListName.value.trim(), newListDesc.value.trim(), currentContentType.value)
  creating.value = false
  
  if (result) {
    showCreateDialog.value = false
    newListName.value = ''
    newListDesc.value = ''
    await loadLists()
  }
}

async function updateList() {
  if (!editListName.value.trim()) {
    showFailToast('请输入清单名称')
    return
  }
  
  updating.value = true
  const result = await listStore.updateList(
    editingListId.value,
    editListName.value.trim(),
    editListDesc.value.trim(),
    currentContentType.value
  )
  updating.value = false
  
  if (result) {
    showEditDialog.value = false
    await loadLists()
  }
}

async function confirmDelete(list) {
  showConfirmDialog({
    title: '删除清单',
    message: `确定要删除清单「${list.name}」吗？清单内的内容不会被删除。`,
  })
    .then(async () => {
      const result = await listStore.deleteList(list.id, currentContentType.value)
      if (result) {
        await loadLists()
      }
    })
    .catch(() => {})
}

function getPlatformLabel(platform) {
  const p = availablePlatforms.value.find(p => p.value === platform)
  return p ? p.label : platform
}

function getTargetListName() {
  const baseName = selectedPlatformList.value?.list_name || listIdInput.value
  if (currentContentType.value === 'comic' && selectedPlatform.value) {
    return `远程跟踪：${selectedPlatform.value}${baseName}`
  }
  return `远程跟踪：${baseName}`
}

watch(showImportDialog, (val) => {
  if (val) {
    resetImportDialog()
  }
})

watch(importMethod, async (val) => {
  if (val === 'mylist') {
    await loadPlatformLists()
  }
})

function resetImportDialog() {
  currentStep.value = 1
  selectedPlatform.value = availablePlatforms.value[0]?.value || ''
  importMethod.value = ''
  listIdInput.value = ''
  platformLists.value = []
  selectedPlatformList.value = null
}

async function loadPlatformLists() {
  if (!selectedPlatform.value) return
  
  loadingPlatformLists.value = true
  try {
    const res = await listApi.getPlatformUserLists(selectedPlatform.value)
    if (res.code === 200) {
      platformLists.value = res.data.lists || []
    } else {
      showFailToast(res.msg || '获取清单失败')
    }
  } catch (e) {
    showFailToast('获取清单失败')
  } finally {
    loadingPlatformLists.value = false
  }
}

function selectPlatformList(list) {
  selectedPlatformList.value = list
}

function goToStep2() {
  if (!selectedPlatform.value) return
  currentStep.value = 2
}

function goToStep3() {
  if (!canGoStep3.value) return
  
  if (importMethod.value === 'id' && !selectedPlatformList.value) {
    selectedPlatformList.value = {
      list_id: listIdInput.value.trim(),
      list_name: listIdInput.value.trim()
    }
  }
  
  currentStep.value = 3
}

async function doImport() {
  if (!selectedPlatformList.value) {
    showFailToast('请选择清单')
    return
  }
  
  importing.value = true
  try {
    const created = await importTaskStore.createImportTask({
      import_type: 'by_platform_list',
      target: 'recommendation',
      content_type: currentContentType.value,
      platform: selectedPlatform.value,
      platform_list_id: selectedPlatformList.value.list_id,
      platform_list_name: selectedPlatformList.value.list_name,
      source: 'preview'
    })

    if (created) {
      showSuccessToast('任务已创建')
      showImportDialog.value = false
    } else {
      showFailToast('创建导入任务失败')
    }
  } catch (e) {
    showFailToast('导入失败')
  } finally {
    importing.value = false
  }
}

async function syncList(list) {
  try {
    await showConfirmDialog({
      title: '同步清单',
      message: `确定要同步清单"${list.name}"吗？\n\n将从网络侧获取最新内容，新增的内容将被导入到本地。`
    })
  } catch {
    return
  }
  
  syncing.value = true
  try {
    const res = await listApi.syncPlatformList(list.id)
    
    if (res.code === 200) {
      const data = res.data
      let message = res.msg || '同步成功'
      if (data && data.imported_count !== undefined) {
        message = `同步成功，新增 ${data.imported_count} 个，跳过 ${data.skipped_count} 个`
      }
      showSuccessToast(message)
      await loadLists()
    } else {
      showFailToast(res.msg || '同步失败')
    }
  } catch (e) {
    console.error(e)
    showFailToast('同步失败')
  } finally {
    syncing.value = false
  }
}

onMounted(() => {
  loadLists()
  loadSavedSmartLists()
  loadAvailablePlatforms()
})

watch(currentContentType, () => {
  loadAvailablePlatforms()
})

watch(() => authStore.mode, () => {
  loadSavedSmartLists()
})
</script>

<style scoped>
.list-manage {
  min-height: 95vh;
  min-height: 95dvh;
  background: transparent;
  padding-bottom: 18px;
}

.loading-center {
  display: flex;
  justify-content: center;
  padding-top: 100px;
}

.list-group {
  margin: 12px;
  overflow: hidden;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.smart-row :deep(.van-cell__value) { flex: none; display: flex; align-items: center; gap: 6px; }
.smart-row :deep(.van-cell__title) { overflow-wrap: anywhere; }
@media (max-width: 560px) {
  .smart-row { flex-wrap: wrap; }
  .smart-row :deep(.van-cell__value) { width: 100%; margin-top: 8px; justify-content: flex-end; }
  .smart-row :deep(.van-button) { min-height: 32px; padding: 0 14px; }
}

.smart-list-section {
  margin-top: 20px;
}

.smart-list-heading {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin: 0 16px 8px;
  color: var(--text-primary);
}

.smart-list-heading span {
  color: var(--text-secondary);
  font-size: 12px;
}

.list-group :deep(.van-cell) {
  background: transparent;
  min-height: 76px;
}

.list-icon {
  color: var(--text-secondary);
}

.list-icon-wrap {
  display: flex;
  align-items: center;
  margin-right: 8px;
}

.list-counts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
  max-width: min(54vw, 520px);
}

.count-pill {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  background: rgba(89, 160, 255, 0.12);
  color: var(--brand-700);
  font-size: 12px;
  font-weight: 600;
}

.sync-btn-inline {
  box-shadow: none;
}

.edit-btn,
.sync-btn {
  width: 60px;
}

.nav-right {
  display: flex;
  gap: 8px;
  align-items: center;
}

.nav-action-btn {
  min-width: 52px;
}

.dialog-content {
  width: min(92vw, 360px);
  padding: 20px;
}

.dialog-content h3 {
  text-align: center;
  margin-bottom: 20px;
}

.dialog-buttons {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 20px;
}

.import-dialog {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--popup-bg);
}

.import-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px;
  background: var(--surface-2);
  border-bottom: 1px solid var(--border-soft);
}

.import-header h3 {
  margin: 0;
  font-size: 18px;
}

.import-content {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
}

.import-step h4 {
  margin-top: 0;
  margin-bottom: 16px;
  font-size: 16px;
}

.step-header {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
}

.step-header h4 {
  margin: 0;
}

.step-header .van-icon {
  cursor: pointer;
}

.input-section,
.list-section {
  margin-top: 16px;
  margin-bottom: 16px;
}

.loading-small {
  display: flex;
  justify-content: center;
  padding: 20px;
}

.confirm-section {
  margin-bottom: 20px;
}

.section-title {
  font-size: 14px;
  color: var(--text-secondary);
  margin: 20px 0 12px;
  padding-left: 12px;
}

.step-buttons {
  margin-top: 24px;
}

.list-section .selected {
  background: rgba(0, 168, 117, 0.12);
}

.list-section .selected .van-cell__title {
  color: var(--success-500);
  font-weight: 500;
}

@media (max-width: 767px) {
  .list-group {
    margin-inline: 10px;
    border-radius: 16px;
  }

  .list-group :deep(.van-cell) {
    align-items: flex-start;
  }

  .list-counts {
    max-width: 100%;
    gap: 6px;
  }

  .count-pill {
    padding: 4px 8px;
    font-size: 11px;
  }

  .nav-right {
    gap: 6px;
  }

  .nav-action-btn {
    min-width: 48px;
  }
}
</style>
