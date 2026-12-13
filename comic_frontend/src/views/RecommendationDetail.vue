<template>
  <div class="recommendation-detail desktop-page-shell">
    <van-nav-bar title="推荐漫画详情" left-text="返回" left-arrow @click-left="$router.back()">
      <template #right>
        <van-icon
          :name="isFavorited ? 'star' : 'star-o'"
          class="nav-icon"
          :class="{ active: isFavorited }"
          @click="handleToggleFavorite"
          :title="isFavorited ? '取消收藏' : '收藏'"
        />
        <van-icon
          name="ellipsis"
          class="nav-icon"
          @click="showActionSheet = true"
          title="更多操作"
        />
      </template>
    </van-nav-bar>

    <van-loading v-if="isLoading" type="spinner" color="#1989fa" />

    <div v-else-if="!recommendation" class="empty">
      <van-empty description="推荐漫画不存在" />
    </div>

    <div v-else class="detail-content">
      <div class="cover-section">
        <div class="cover-wrapper">
          <van-image
            :src="recommendationCoverUrl"
            fit="cover"
            class="cover"
            lazy-load
            @click="startReading"
          />
          <van-tag
            type="primary"
            size="small"
            class="source-tag"
          >预览库</van-tag>
        </div>
        <div class="info">
          <van-icon name="edit" class="info-edit-btn" @click="openEdit" title="编辑信息" />
          <h1 class="title">{{ recommendation.title }}</h1>
          <div class="author-row">
            <p class="author" v-if="recommendation.author">
              <span class="author-link" @click="filterByAuthor(recommendation.author)">{{ recommendation.author }}</span>
            </p>
            <p class="author" v-else>未知作者</p>
            <van-button 
              v-if="recommendation.author && !isSubscribed" 
              size="mini" 
              type="primary" 
              plain
              @click="subscribeAuthor"
              :loading="subscribing"
            >
              订阅作者
            </van-button>
            <van-tag v-else-if="recommendation.author && isSubscribed" type="success" size="medium">
              已订阅
            </van-tag>
          </div>

          <div class="stats">
            <span class="stat-item">ID: {{ recommendation.id }}</span>
            <span class="stat-item">总页数: {{ recommendation.total_page }}</span>
            <span class="stat-item">进度: {{ recommendation.current_page }}/{{ recommendation.total_page }}</span>
            <span class="stat-item">{{ progressPercent }}%</span>
          </div>

          <div class="score-section">
            <div class="score-display">
              <div class="score-summary">
                <span class="score-label">评分</span>
                <van-icon name="star" class="score-star" />
              </div>
            </div>
            <div class="score-rate-wrap">
              <van-rate
                v-model="scoreValue"
                :count="12"
                allow-half
                @change="handleScoreChange"
                class="score-rate"
              />
            </div>
          </div>
        </div>
      </div>

      <div class="tags-section">
        <h2 class="section-title">标签</h2>
        <div class="tags-container">
          <van-tag
            v-for="tag in recommendation.tags"
            :key="tag.id"
            size="medium"
            type="primary"
            plain
            class="tag"
            :closeable="showTagRemove"
            @click="filterByTag(tag.id)"
            @close="handleRemoveTag(tag)"
          >
            {{ tag.name }}
          </van-tag>
          <van-tag
            size="medium"
            type="primary"
            class="tag tag-add"
            @click="openAddTagPopup"
          >
            <van-icon name="plus" size="12" />
          </van-tag>
          <van-tag
            v-if="recommendation.tags && recommendation.tags.length > 0"
            size="medium"
            type="danger"
            :plain="!showTagRemove"
            class="tag tag-remove"
            @click="showTagRemove = !showTagRemove"
          >
            <van-icon name="minus" size="12" />
          </van-tag>
          <van-tag
            v-if="!recommendation.tags || recommendation.tags.length === 0"
            size="medium"
            type="default"
          >
            暂无标签
          </van-tag>
        </div>
      </div>

      <div class="desc-section" v-if="recommendation.desc">
        <h2 class="section-title">简介</h2>
        <p class="desc">{{ recommendation.desc }}</p>
      </div>

      <div class="preview-section" v-if="recommendation.preview_image_urls && recommendation.preview_image_urls.length > 0">
        <h2 class="section-title">内容预览</h2>
        <div class="preview-grid">
          <div
            v-for="(url, index) in recommendation.preview_image_urls"
            :key="index"
            class="preview-item"
            @click="previewImage(index)"
          >
            <img
              :src="resolvePreviewUrl(url)"
              class="preview-image"
            />
            <span class="preview-page">第{{ recommendation.preview_pages[index] }}页</span>
          </div>
        </div>
      </div>

      <!-- 图片预览 -->
      <van-image-preview
        v-model:show="showPreview"
        :images="previewImages"
        :start-position="previewIndex"
        :closeable="true"
        close-icon="close"
        @change="onPreviewChange"
      />

      <div class="action-section">
        <van-button type="primary" size="large" @click="startReading" class="read-button">
          {{ recommendation.current_page > 1 ? '继续阅读' : '开始阅读' }}
        </van-button>
        <div class="detail-action-strip">
          <van-button
            size="small"
            type="warning"
            :icon="isFavorited ? 'star' : 'star-o'"
            :loading="favoriteLoading"
            @click="handleToggleFavorite"
          >
            {{ isFavorited ? '已收藏' : '收藏' }}
          </van-button>
          <van-button size="small" type="primary" icon="records-o" @click="openListManager">
            加入清单
          </van-button>
          <van-button size="small" type="danger" icon="delete-o" @click="handleMoveToTrash">
            删除
          </van-button>
        </div>
      </div>
    </div>

    <van-action-sheet
      v-model:show="showActionSheet"
      :actions="actions"
      @select="onActionSelect"
    />

    <van-popup
      v-model:show="showEditPopup"
      position="bottom"
      round
      :style="{ height: '60%' }"
    >
      <div class="edit-popup">
        <van-nav-bar title="编辑漫画信息">
          <template #right>
            <van-button type="primary" size="small" @click="saveEdit">保存</van-button>
          </template>
        </van-nav-bar>

        <van-cell-group inset>
          <van-field v-model="editForm.title" label="标题" placeholder="请输入标题" />
          <van-field v-model="editForm.author" label="作者" placeholder="请输入作者" />
          <van-field
            v-model="editForm.desc"
            label="简介"
            type="textarea"
            rows="3"
            placeholder="请输入简介"
          />
        </van-cell-group>
      </div>
    </van-popup>

    <van-popup
      v-model:show="showTagPopup"
      position="bottom"
      round
      :style="{ height: '60%' }"
    >
      <div class="tag-popup">
        <van-nav-bar title="绑定标签">
          <template #right>
            <van-button type="primary" size="small" @click="saveTags">保存</van-button>
          </template>
        </van-nav-bar>

        <div class="tag-select-list">
          <van-checkbox-group v-model="selectedTagIds">
            <van-cell-group inset>
              <van-cell
                v-for="tag in allTags"
                :key="tag.id"
                clickable
                @click="toggleTag(tag.id)"
              >
                <template #title>
                  <span>{{ tag.name }}</span>
                  <span class="tag-count">({{ tag.comic_count || 0 }})</span>
                </template>
                <template #right-icon>
                  <van-checkbox :name="tag.id" />
                </template>
              </van-cell>
            </van-cell-group>
          </van-checkbox-group>
        </div>
      </div>
    </van-popup>

    <van-popup
      v-model:show="showListPopup"
      position="bottom"
      round
      :style="{ height: '50%' }"
    >
      <div class="list-popup">
        <van-nav-bar title="管理清单" left-text="取消" @click-left="showListPopup = false" />

        <van-checkbox-group v-model="selectedListIds">
          <van-cell-group inset>
            <van-cell
              v-for="list in customLists"
              :key="list.id"
              clickable
              @click="toggleListItem(list.id)"
            >
              <template #title>
                <span>{{ list.name }}</span>
                <span class="list-count">({{ list.comic_count || 0 }})</span>
              </template>
              <template #right-icon>
                <van-checkbox :name="list.id" />
              </template>
            </van-cell>
          </van-cell-group>
        </van-checkbox-group>

        <div class="list-action">
          <van-button type="primary" block @click="addToLists">保存</van-button>
        </div>
      </div>
    </van-popup>

    <!-- 添加标签弹窗 -->
    <van-popup v-model:show="showAddTag" round position="bottom" :style="{ height: '50%' }">
      <div class="edit-popup">
        <van-nav-bar title="添加标签" left-text="取消" @click-left="showAddTag = false" />
        <div class="tag-add-content">
          <van-search
            v-model="newTagName"
            shape="round"
            placeholder="搜索已有标签，或输入新标签"
            clearable
            @search="handleAddTag"
          />
          <div v-if="filteredAddTagOptions.length > 0" class="tag-option-list">
            <button
              v-for="tag in filteredAddTagOptions"
              :key="tag.id"
              type="button"
              class="tag-option"
              @click="bindExistingTag(tag)"
            >
              <span class="tag-option-name">{{ tag.name }}</span>
              <span class="tag-option-count">{{ tag.comic_count || 0 }} 项</span>
            </button>
          </div>
          <div v-else class="tag-option-empty">
            {{ newTagName.trim() ? '没有匹配的已有标签，可直接新建。' : '输入关键词后会实时显示可选标签。' }}
          </div>
          <van-button type="primary" block :loading="tagAdding" @click="handleAddTag" style="margin-top:12px">
            添加
          </van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<script setup>
import { ref, onMounted, computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useRecommendationStore, useTagStore, useListStore } from '@/stores'
import { authorApi, historyApi } from '@/api'
import { tagApi } from '@/api/tag'
import { showSuccessToast, showFailToast, showConfirmDialog } from 'vant'
import { applyListMembershipChanges, buildListChangeMessage, getCoverUrl } from '@/utils'

const route = useRoute()
const router = useRouter()
const recommendationStore = useRecommendationStore()
const tagStore = useTagStore()
const listStore = useListStore()

// ============ State ============
const recommendation = ref(null)
const isLoading = ref(true)
const showActionSheet = ref(false)
const showTagPopup = ref(false)
const showListPopup = ref(false)
const showPreview = ref(false)
const previewIndex = ref(0)
const allTags = ref([])
const selectedTagIds = ref([])
const selectedListIds = ref([])
const scoreValue = ref(6)
const favoriteLoading = ref(false)
const isSubscribed = ref(false)
const subscribing = ref(false)
const showAddTag = ref(false)
const showTagRemove = ref(false)
const newTagName = ref('')
const tagAdding = ref(false)
const updateLoading = ref(false)
const migratingToLocal = ref(false)
const repairCoverLoading = ref(false)

const showEditPopup = ref(false)

const editForm = ref({
  title: '',
  author: '',
  desc: ''
})

const actions = computed(() => [
  { name: '检查更新', value: 'check_update', loading: updateLoading.value },
  { name: '修复封面', value: 'repair_cover', loading: repairCoverLoading.value },
  { name: '导入本地库', value: 'migrate_to_local', loading: migratingToLocal.value },
  { name: '移入回收站', value: 'trash', color: '#ee0a24' }
])

// ============ Computed ============
const recommendationId = computed(() => route.params.id)

const progressPercent = computed(() => {
  if (!recommendation.value || !recommendation.value.total_page || recommendation.value.total_page === 0) return 0
  return Math.round((recommendation.value.current_page / recommendation.value.total_page) * 100)
})

const previewImages = computed(() => {
  if (!recommendation.value || !recommendation.value.preview_image_urls) return []
  return recommendation.value.preview_image_urls.map(url => getCoverUrl(url))
})

const recommendationCoverUrl = computed(() => {
  if (!recommendation.value) return ''
  return getCoverUrl(recommendation.value.cover_url || recommendation.value.cover_path)
})

const isFavorited = computed(() => {
  return listStore.isFavorited(recommendation.value)
})

const customLists = computed(() => listStore.lists || [])
const currentTagIdSet = computed(() => {
  const ids = [
    ...(recommendation.value?.tag_ids || []),
    ...((recommendation.value?.tags || []).map(tag => tag?.id))
  ]
  return new Set(ids.filter(Boolean).map(id => String(id)))
})

const filteredAddTagOptions = computed(() => {
  const keyword = newTagName.value.trim().toLowerCase()
  return allTags.value
    .filter(tag => tag?.id && !currentTagIdSet.value.has(String(tag.id)))
    .filter(tag => {
      if (!keyword) return true
      return String(tag.name || '').toLowerCase().includes(keyword)
    })
    .slice(0, 32)
})

const exactExistingAddTag = computed(() => {
  const keyword = newTagName.value.trim().toLowerCase()
  if (!keyword) return null
  return allTags.value.find(tag => {
    return tag?.id &&
      !currentTagIdSet.value.has(String(tag.id)) &&
      String(tag.name || '').trim().toLowerCase() === keyword
  }) || null
})

// ============ Methods ============

/**
 * 获取推荐漫画详情
 */
async function checkSubscriptionStatus() {
  if (!recommendation.value?.author) return
  
  try {
    const response = await authorApi.getList()
    if (response.code === 200) {
      isSubscribed.value = response.data.some(
        author => author.name.toLowerCase() === recommendation.value.author.toLowerCase()
      )
    }
  } catch (error) {
    console.error('检查订阅状态失败:', error)
  }
}

async function subscribeAuthor() {
  if (!recommendation.value?.author || subscribing.value) return
  
  subscribing.value = true
  try {
    const response = await authorApi.subscribe(recommendation.value.author)
    if (response.code === 200) {
      isSubscribed.value = true
      showSuccessToast('订阅成功')
    } else {
      showFailToast(response.msg || '订阅失败')
    }
  } catch (error) {
    console.error('订阅作者失败:', error)
    showFailToast('订阅失败')
  } finally {
    subscribing.value = false
  }
}

async function fetchDetail() {
  const id = recommendationId.value
  isLoading.value = true

  try {
    const detail = await recommendationStore.fetchRecommendationDetail(id)
    if (detail) {
      recommendation.value = detail
      recordReadingHistory(detail)
      scoreValue.value = detail.score || 6
      selectedTagIds.value = detail.tag_ids || []
      await checkSubscriptionStatus()
    }
  } catch (error) {
    console.error('获取推荐漫画详情失败:', error)
  } finally {
    isLoading.value = false
  }
}

function recordReadingHistory(detail) {
  const contentId = detail?.id || recommendationId.value
  if (!contentId) return
  historyApi.recordVisit({
    contentType: 'comic',
    contentId,
    source: 'preview'
  }).catch((error) => {
    console.warn('写入预览漫画阅读记录失败:', error)
  })
}

/**
 * 获取所有标签
 */
async function fetchAllTags() {
  try {
    const tags = await tagStore.fetchTags()
    if (tags) {
      allTags.value = tags
    }
  } catch (error) {
    console.error('获取标签列表失败:', error)
  }
}

/**
 * 开始阅读
 */
function startReading() {
  router.push(`/recommendation-reader/${recommendation.value.id}`)
}

/**
 * 预览图片
 */
function previewImage(index) {
  previewIndex.value = index
  showPreview.value = true
}

function resolvePreviewUrl(url) {
  return getCoverUrl(url)
}

/**
 * 预览图片变化
 */
function onPreviewChange(index) {
  previewIndex.value = index
}

/**
 * 根据标签筛选
 */
function filterByTag(tagId) {
  router.push({ name: 'Preview', query: { tagId: tagId } })
}

function filterByAuthor(author) {
  router.push({ name: 'Preview', query: { author: author } })
}

/**
 * 评分变化
 */
async function handleScoreChange(value) {
  try {
    const success = await recommendationStore.updateScore(recommendation.value.id, value)
    if (success) {
      recommendation.value.score = value
      showSuccessToast('评分保存成功')
    } else {
      showFailToast('评分保存失败')
    }
  } catch (error) {
    console.error('保存评分失败:', error)
    showFailToast('评分保存失败')
  }
}

/**
 * 操作菜单选择
 */
function openEdit() {
  editForm.value = {
    title: recommendation.value.title || '',
    author: recommendation.value.author || '',
    desc: recommendation.value.desc || ''
  }
  showEditPopup.value = true
}

function onActionSelect(action) {
  showActionSheet.value = false
  if (action.value === 'check_update') {
    handleCheckAndDownloadUpdate()
  } else if (action.value === 'repair_cover') {
    handleRepairCover()
  } else if (action.value === 'migrate_to_local') {
    handleMigrateToLocal()
  } else if (action.value === 'trash') {
    handleMoveToTrash()
  }
}

async function handleRepairCover() {
  if (!recommendation.value?.id || repairCoverLoading.value) return

  try {
    await showConfirmDialog({
      title: '修复封面',
      message: '将只修复当前预览漫画的封面，可能会联网重新下载封面，是否继续？'
    })
  } catch (error) {
    if (error === 'cancel') return
    showFailToast(error?.message || '修复封面失败')
    return
  }

  repairCoverLoading.value = true
  try {
    const response = await recommendationStore.repairCover(recommendation.value.id)
    if (response.code !== 200) {
      showFailToast(response.msg || '修复封面失败')
      return
    }
    await fetchDetail()
    showSuccessToast(response.msg || '封面修复完成')
  } catch (error) {
    console.error('修复封面失败:', error)
    showFailToast(error?.message || '修复封面失败')
  } finally {
    repairCoverLoading.value = false
  }
}

function openListManager() {
  selectedListIds.value = [...(recommendation.value?.list_ids || [])]
  showListPopup.value = true
}

async function openAddTagPopup() {
  newTagName.value = ''
  if (allTags.value.length === 0) {
    await fetchAllTags()
  }
  showAddTag.value = true
}

async function saveEdit() {
  try {
    const response = await recommendationStore.editRecommendation(recommendation.value.id, editForm.value)
    if (response.code === 200) {
      recommendation.value.title = editForm.value.title
      recommendation.value.author = editForm.value.author
      recommendation.value.desc = editForm.value.desc
      showEditPopup.value = false
      showSuccessToast('保存成功')
    } else {
      showFailToast(response.msg || '保存失败')
    }
  } catch (error) {
    console.error('保存失败:', error)
    showFailToast('保存失败')
  }
}

async function handleMoveToTrash() {
  if (!recommendation.value) return
  
  try {
    await showConfirmDialog({
      title: '确认操作',
      message: '确定将此漫画移入回收站吗？'
    })
    
    const res = await recommendationStore.moveToTrash(recommendation.value.id)
    if (res.code === 200) {
      showSuccessToast('已移入回收站')
      router.back()
    } else {
      showFailToast(res.msg || '操作失败')
    }
  } catch (e) {
    if (e !== 'cancel') {
      showFailToast('操作失败')
    }
  }
}

async function handleCheckAndDownloadUpdate() {
  if (!recommendation.value || updateLoading.value) return

  updateLoading.value = true
  try {
    const checkResponse = await recommendationStore.checkUpdate(recommendation.value.id)
    const checkData = checkResponse?.data || {}

    if (!checkData.can_update) {
      showFailToast(checkData.reason || '当前平台暂不支持在线更新')
      return
    }

    const localPages = checkData.cached_page_count || checkData.db_total_page || 0
    const remotePages = checkData.remote_total_page || localPages
    if (!checkData.has_update) {
      showSuccessToast(`暂无更新（当前 ${localPages} 页 / 远程 ${remotePages} 页）`)
      return
    }

    await showConfirmDialog({
      title: '发现更新',
      message: checkData.update_reason === 'missing_cached_pages'
        ? `当前预览缓存不完整，已缓存 ${localPages}/${checkData.expected_cached_page_count || remotePages} 页，是否立即继续补齐？`
        : `检测到远程页数 ${remotePages} 大于当前 ${localPages}，是否立即下载更新到预览缓存？`
    })

    const downloadResponse = await recommendationStore.downloadUpdate(recommendation.value.id)
    if (downloadResponse.code !== 200) {
      showFailToast(downloadResponse.msg || '下载更新失败')
      return
    }

    recommendationStore.clearCache('detail', recommendation.value.id)
    recommendationStore.clearCache('list')
    await fetchDetail()

    const latestPages = downloadResponse?.data?.cached_page_count ?? recommendation.value?.total_page ?? 0
    showSuccessToast(`更新完成，当前缓存 ${latestPages} 页`)
  } catch (error) {
    if (error === 'cancel') return
    console.error('检查更新失败:', error)
    showFailToast(error?.message || '检查更新失败')
  } finally {
    updateLoading.value = false
  }
}

async function handleMigrateToLocal() {
  if (!recommendation.value || migratingToLocal.value) return

  migratingToLocal.value = true
  try {
    const res = await recommendationStore.migrateToLocal([recommendation.value.id])
    if (res.code === 200) {
      showSuccessToast(res.msg || res.data?.message || '导入任务已创建')
    } else {
      showFailToast(res.msg || '创建导入任务失败')
    }
  } catch (error) {
    console.error('导入本地库失败:', error)
    showFailToast(error?.message || '创建导入任务失败')
  } finally {
    migratingToLocal.value = false
  }
}

/**
 * 切换标签选择
 */
function toggleTag(tagId) {
  const index = selectedTagIds.value.indexOf(tagId)
  if (index > -1) {
    selectedTagIds.value.splice(index, 1)
  } else {
    selectedTagIds.value.push(tagId)
  }
}

/**
 * 保存标签
 */
async function saveTags() {
  try {
    const success = await recommendationStore.bindTags(recommendation.value.id, selectedTagIds.value)
    if (success) {
      recommendationStore.clearCache('detail', recommendation.value.id)
      await fetchDetail()
      showTagPopup.value = false
      showSuccessToast('标签绑定成功')
    } else {
      showFailToast('标签绑定失败')
    }
  } catch (error) {
    console.error('标签绑定失败:', error)
    showFailToast('标签绑定失败')
  }
}

/**
 * 切换收藏状态
 */
async function handleToggleFavorite() {
  favoriteLoading.value = true
  try {
    const result = await listStore.toggleFavorite(recommendation.value.id, 'preview')
    if (result !== null) {
      const FAVORITES_LIST_ID = 'list_favorites_comic'
      if (result) {
        if (!recommendation.value.list_ids) {
          recommendation.value.list_ids = []
        }
        if (!recommendation.value.list_ids.includes(FAVORITES_LIST_ID)) {
          recommendation.value.list_ids.push(FAVORITES_LIST_ID)
        }
      } else {
        if (recommendation.value.list_ids) {
          recommendation.value.list_ids = recommendation.value.list_ids.filter(id => id !== FAVORITES_LIST_ID)
        }
      }
      recommendationStore.clearCache('detail', recommendation.value.id)
    }
  } finally {
    favoriteLoading.value = false
  }
}

/**
 * 切换清单项
 */
function toggleListItem(listId) {
  const index = selectedListIds.value.indexOf(listId)
  if (index > -1) {
    selectedListIds.value.splice(index, 1)
  } else {
    selectedListIds.value.push(listId)
  }
}

/**
 * 添加到清单
 */
async function addToLists() {
  if (selectedListIds.value.length === 0 && (!recommendation.value.list_ids || recommendation.value.list_ids.length === 0)) {
    showFailToast('请选择清单')
    return
  }

  try {
    const { addCount, removeCount, unchanged } = await applyListMembershipChanges({
      listStore,
      contentType: 'comic',
      selectedListIds: selectedListIds.value,
      currentListIds: recommendation.value.list_ids || [],
      itemId: recommendation.value.id,
      source: 'preview'
    })

    if (addCount > 0 || removeCount > 0) {
      showListPopup.value = false
      selectedListIds.value = []
      recommendationStore.clearCache('detail', recommendation.value.id)
      await fetchDetail()
      await listStore.fetchLists('comic')

      showSuccessToast(buildListChangeMessage(addCount, removeCount))
    } else if (unchanged) {
      showSuccessToast('清单无变化')
      showListPopup.value = false
    }
  } catch (error) {
    console.error('addToLists error:', error)
    showFailToast('操作失败')
  }
}

async function handleAddTag() {
  const name = newTagName.value.trim()
  if (!name) { showFailToast('请输入标签名称'); return }
  if ((recommendation.value?.tags || []).some(tag => String(tag.name || '').trim().toLowerCase() === name.toLowerCase())) {
    showFailToast('标签已存在')
    return
  }
  const existing = exactExistingAddTag.value
  if (existing) {
    await bindExistingTag(existing)
    return
  }
  tagAdding.value = true
  try {
    const res = await tagApi.add(name, 'comic')
    const tagId = res.data?.tag_id || res.data?.id
    if (res.code === 200 && tagId) {
      await tagApi.batchAddTags([{ id: recommendation.value.id, source: 'recommendation' }], [tagId])
      await fetchDetail()
      await fetchAllTags()
      newTagName.value = ''
      showAddTag.value = false
      showSuccessToast('标签已添加')
    } else {
      showFailToast('添加失败')
    }
  } catch (e) {
    showFailToast('添加失败')
  } finally {
    tagAdding.value = false
  }
}

async function bindExistingTag(tag) {
  if (!tag?.id || currentTagIdSet.value.has(String(tag.id))) return
  tagAdding.value = true
  try {
    await tagApi.batchAddTags([{ id: recommendation.value.id, source: 'recommendation' }], [tag.id])
    await fetchDetail()
    newTagName.value = ''
    showAddTag.value = false
    showSuccessToast('标签已添加')
  } catch (e) {
    showFailToast('添加失败')
  } finally {
    tagAdding.value = false
  }
}

async function handleRemoveTag(tag) {
  try {
    await showConfirmDialog({ title: '移除标签', message: `确定移除「${tag.name}」吗？` })
  } catch { return }
  try {
    const comicData = [{ id: recommendation.value.id, source: 'recommendation' }]
    await tagApi.batchRemoveTags(comicData, [tag.id])
    await fetchDetail()
    showSuccessToast('标签已移除')
  } catch (e) {
    showFailToast('移除失败')
  }
}

// ============ Lifecycle ============
onMounted(async () => {
  await fetchDetail()
  await fetchAllTags()
  await listStore.fetchLists('comic')
})

watch(() => route.params.id, async (newId) => {
  await fetchDetail()
})

watch(showListPopup, async (val) => {
  if (val) {
    await listStore.fetchLists('comic')
    if (recommendation.value) {
      selectedListIds.value = [...(recommendation.value.list_ids || [])]
    }
  }
})
</script>

<style scoped>
.recommendation-detail {
  padding-bottom: 20px;
  background: transparent;
}

.nav-icon {
  font-size: 20px;
  margin-left: 12px;
  color: var(--text-secondary);
  cursor: pointer;
}

.nav-icon.active {
  color: #f5a21e;
}

.tag-add {
  cursor: pointer;
  opacity: 0.7;
}

.tag-add:hover {
  opacity: 1;
}

.tag-add-content {
  padding: 16px;
}

.tag-add-content :deep(.van-search) {
  padding: 0;
  background: transparent;
}

.tag-add-content :deep(.van-search__content) {
  background: var(--surface-1);
  border: 1px solid var(--border-soft);
}

.tag-option-list {
  display: grid;
  gap: 8px;
  margin-top: 12px;
  max-height: 260px;
  overflow-y: auto;
}

.tag-option {
  appearance: none;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--surface-1);
  color: var(--text-primary);
  padding: 10px 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font: inherit;
  cursor: pointer;
  text-align: left;
}

.tag-option-name {
  font-weight: 700;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tag-option-count,
.tag-option-empty {
  color: var(--text-tertiary);
  font-size: 12px;
}

.tag-option-empty {
  padding: 16px 2px 4px;
  text-align: center;
}

.empty {
  padding: 40px 0;
}

.detail-content {
  background: var(--surface-2);
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  overflow: hidden;
  box-shadow: 0 16px 30px rgba(2, 8, 18, 0.38);
}

.cover-section {
  display: flex;
  padding: 16px;
  gap: 16px;
  background: linear-gradient(125deg, #2f74ff 0%, #1c49ad 65%, #12316f 100%);
  color: #fff;
}

.cover {
  width: 120px;
  height: 160px;
  border-radius: 8px;
  overflow: hidden;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3);
  flex-shrink: 0;
  cursor: pointer;
}

.cover-wrapper {
  position: relative;
  width: 120px;
  flex-shrink: 0;
}

.source-tag {
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 2;
}

.info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  position: relative;
}

.info-edit-btn {
  position: absolute;
  top: 0;
  right: 0;
  font-size: 18px;
  color: rgba(255, 255, 255, 0.75);
  cursor: pointer;
  padding: 4px;
  z-index: 1;
  transition: color var(--motion-fast) var(--ease-standard);
}

.info-edit-btn:hover {
  color: #fff;
}

.title {
  margin: 0 0 8px 0;
  font-size: 18px;
  font-weight: 600;
  line-height: 1.3;
  padding-right: 34px;
}

.author-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.author {
  margin: 0;
  font-size: 14px;
  opacity: 0.9;
}

.author-link {
  color: #d7e8ff;
  cursor: pointer;
  transition: opacity var(--motion-fast) var(--ease-standard);
}

.author-link:hover {
  opacity: 0.86;
}

.stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}

.stat-item {
  font-size: 12px;
  background: rgba(255, 255, 255, 0.18);
  border: 1px solid rgba(255, 255, 255, 0.24);
  padding: 4px 8px;
  border-radius: 999px;
}

.detail-action-strip {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
  margin: 14px auto 0;
}

.detail-action-strip :deep(.van-button) {
  min-width: 112px;
  border: 0;
  border-radius: 999px;
  box-shadow: 0 10px 20px rgba(17, 27, 45, 0.12);
}

.score-section {
  margin-top: auto;
  background: rgba(255, 255, 255, 0.12);
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 12px;
  padding: 10px 12px;
}

.score-display {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}

.score-label {
  font-size: 14px;
  color: rgba(255, 255, 255, 0.9);
}

.score-star {
  color: #ffd36a;
  font-size: 15px;
}

.score-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 58px;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  background: linear-gradient(135deg, #ffc657 0%, #f78a1d 70%);
  color: #fff;
  font-size: 13px;
  font-weight: 700;
  box-shadow: 0 6px 12px rgba(245, 154, 34, 0.34);
}

.score-chip.is-empty {
  background: rgba(255, 255, 255, 0.24);
  color: rgba(255, 255, 255, 0.88);
  box-shadow: none;
}

.score-rate {
  margin: 8px 0;
}

.tags-section,
.desc-section,
.preview-section {
  padding: 16px;
  border-bottom: 1px solid rgba(73, 98, 146, 0.15);
}

.section-title {
  margin: 0 0 12px 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-strong);
}

.tags-container {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.tag {
  cursor: pointer;
}

.desc {
  margin: 0;
  font-size: 14px;
  line-height: 1.6;
  color: var(--text-secondary);
  white-space: pre-wrap;
}

.preview-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 8px;
}

@media (min-width: 480px) {
  .preview-grid {
    grid-template-columns: repeat(3, 1fr);
  }
}

@media (min-width: 768px) {
  .preview-grid {
    grid-template-columns: repeat(4, 1fr);
  }
}

@media (min-width: 1200px) {
  .preview-grid {
    grid-template-columns: repeat(5, 1fr);
  }
}

.preview-item {
  position: relative;
  cursor: pointer;
  border-radius: 10px;
  overflow: hidden;
  background: linear-gradient(145deg, #15243f 0%, #203659 100%);
}

.preview-image {
  width: 100%;
  height: auto;
  display: block;
}

.preview-page {
  position: absolute;
  bottom: 8px;
  left: 8px;
  background: rgba(16, 29, 57, 0.76);
  border: 1px solid rgba(255, 255, 255, 0.22);
  color: #fff;
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 999px;
}

.action-section {
  padding: 16px;
  text-align: center;
}

.action-buttons {
  display: flex;
  justify-content: center;
  gap: 10px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.action-buttons .van-button {
  min-width: 80px;
}

.read-button {
  width: 100%;
}

.tag-popup,
.list-popup {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.tag-select-list {
  flex: 1;
  overflow-y: auto;
}

.tag-count,
.list-count {
  margin-left: 4px;
  color: var(--text-tertiary);
  font-size: 12px;
}

.list-action {
  padding: 12px 16px;
  border-top: 1px solid var(--border-soft);
}

@media (max-width: 767px) {
  .recommendation-detail {
    padding-bottom: 70px;
  }

  .detail-content {
    border-radius: 16px;
  }

  .cover-section {
    padding: 14px;
    gap: 12px;
  }

  .cover {
    width: 110px;
    height: 148px;
  }

  .cover-wrapper {
    width: 110px;
  }

  .score-section {
    padding: 8px 10px;
  }

  .detail-action-strip {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    width: 100%;
    gap: 8px;
  }

  .detail-action-strip :deep(.van-button) {
    width: 100%;
    min-width: 0;
    padding-inline: 6px;
  }
}

@media (min-width: 1024px) {
  .recommendation-detail {
    padding: 16px;
  }

  .detail-content {
    max-width: 1180px;
    margin: 0 auto;
  }
}
</style>
