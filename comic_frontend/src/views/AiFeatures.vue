<template>
  <div class="ai-page desktop-page-shell">
    <van-nav-bar title="AI 功能" left-text="返回" left-arrow @click-left="$router.back()">
      <template #right>
        <van-button
          v-if="semanticSupported"
          size="small"
          plain
          :loading="refreshingAi"
          @click="refreshAiPage"
        >
          刷新
        </van-button>
      </template>
    </van-nav-bar>

    <div v-if="!semanticSupported" class="ai-unsupported">
      <span class="ai-unsupported-icon"><van-icon name="bulb-o" size="26" /></span>
      <strong>当前平台不支持 AI 功能</strong>
      <p>语义检索与识图补全仅在桌面端可用。</p>
    </div>

    <template v-else>
      <header class="ai-hero">
        <span class="ai-hero-icon"><van-icon name="bulb-o" size="22" /></span>
        <div class="ai-hero-copy">
          <span class="section-kicker">AI WORKSPACE</span>
          <h1>检索与识图</h1>
          <p>检索方式、识图补全与结果确认集中在这里；识别成功和失败的结果都可以直接查看。</p>
        </div>
      </header>

      <section class="settings-section">
        <div class="section-heading">
          <div>
            <span class="section-kicker">SEARCH ENGINE</span>
            <h2>检索方式</h2>
          </div>
          <span class="section-note">桌面端可选</span>
        </div>
        <van-cell-group inset class="config-group settings-card">
          <van-cell
            title="语义检索"
            label="开启后本地库搜关键词改用语义索引排序；关闭时保持默认的索引查询方式"
          >
            <template #right-icon>
              <van-switch
                :model-value="searchEngine === 'semantic'"
                :loading="savingSearchEngine"
                @update:model-value="updateSearchEngine"
              />
            </template>
          </van-cell>
          <div v-if="searchEngine === 'semantic'" class="semantic-panel">
            <div class="semantic-line">
              <span>索引状态</span>
              <strong>{{ semanticIndexLabel }}</strong>
            </div>
            <div class="semantic-line">
              <span>已入库</span>
              <strong>{{ semanticIndex.doc_count || 0 }} 本</strong>
            </div>
            <div class="semantic-line">
              <span>梗概 / 速览覆盖</span>
              <strong>{{ semanticIndex.vibe_covered || 0 }} / {{ semanticIndex.catalog_covered || 0 }}</strong>
            </div>
            <div class="semantic-line">
              <span>标签词表</span>
              <strong>{{ semanticIndex.tag_vocabulary || 0 }} 条（含同义词）</strong>
            </div>
            <div class="semantic-line">
              <span>向量召回</span>
              <strong>{{ semanticVectorLabel }}</strong>
            </div>
            <div class="semantic-line">
              <span>关键词索引</span>
              <strong>{{ semanticKeywordLabel }}</strong>
            </div>
            <p class="semantic-note">{{ semanticHint }}</p>
            <van-button
              size="small"
              type="primary"
              round
              plain
              :loading="rebuildingSemantic || semanticRebuildingState"
              :disabled="semanticRebuildingState"
              @click="rebuildSemanticIndex"
            >
              重建语义索引
            </van-button>
          </div>
        </van-cell-group>
      </section>

      <section class="settings-section">
        <div class="section-heading">
          <div>
            <span class="section-kicker">VISION PIPELINE</span>
            <h2>识图补全</h2>
          </div>
          <span class="section-note">{{ visionSummary }}</span>
        </div>

        <div class="ai-vision-stack">
          <div class="vision-profile-card">
            <div class="vision-profile-head">
              <div>
                <span class="vision-field-label">常用配置</span>
                <p class="vision-profile-note">多套 Base URL / API Key / 模型 / 采样设置，切换后立即载入当前表单。</p>
              </div>
              <div class="vision-profile-actions">
                <van-button
                  size="mini"
                  plain
                  round
                  :loading="savingVisionProfile"
                  :disabled="savingVision || activatingVisionProfile || deletingVisionProfile"
                  @click="openVisionProfileDialog"
                >
                  另存为常用配置
                </van-button>
                <van-button
                  v-if="visionActiveProfileId"
                  size="mini"
                  plain
                  round
                  :loading="deletingVisionProfile"
                  :disabled="savingVision || activatingVisionProfile || savingVisionProfile"
                  @click="deleteActiveVisionProfile"
                >
                  删除当前
                </van-button>
              </div>
            </div>
            <div class="vision-profile-select-row">
              <select
                class="vision-select vision-profile-select"
                :value="visionActiveProfileId"
                :disabled="activatingVisionProfile || savingVisionProfile || deletingVisionProfile || !visionProfiles.length"
                @change="activateVisionProfile"
              >
                <option value="">{{ visionProfiles.length ? '选择常用配置' : '还没有常用配置' }}</option>
                <option v-for="profile in visionProfiles" :key="profile.id" :value="profile.id">
                  {{ profile.name }}{{ profile.config?.model ? ' · ' + profile.config.model : '' }}{{ profile.config?.ready ? '' : '（未就绪）' }}
                </option>
              </select>
              <span v-if="visionActiveProfileName" class="vision-profile-active">
                当前：{{ visionActiveProfileName }}
              </span>
            </div>
            <p v-if="visionActiveProfileId" class="vision-profile-note">
              修改这些设置后点击“保存识图配置”，会同步更新当前常用配置；想保留旧配置可点“另存为常用配置”。
            </p>
            <p v-else class="vision-profile-note">
              还没有选中常用配置。填好下面的模型后，点“另存为常用配置”即可保存第一套。
            </p>
          </div>

          <details class="config-disclosure">
            <summary class="config-disclosure-summary">
              <span class="disclosure-icon"><van-icon name="photograph" size="17" /></span>
              <span class="disclosure-copy">
                <strong>识图模型配置</strong>
                <small>{{ visionSummary }}</small>
              </span>
              <van-icon name="arrow" size="16" class="disclosure-chevron" />
            </summary>
            <div class="disclosure-body">
              <p class="disclosure-note">
                读封面与目录页 → 模型写气质梗概 / 收录速览 / 标签 → 生成待确认草稿；确认后才写回漫画。
              </p>
              <div class="vision-field">
                <span class="vision-field-label">服务商预设</span>
                <select class="vision-select" :value="visionProviderId" @change="applyVisionProvider">
                  <option value="">自定义 / 手动填写</option>
                  <option v-for="provider in visionProviders" :key="provider.id" :value="provider.id">
                    {{ provider.name }}{{ provider.vision ? '' : '（不支持图片输入）' }}
                  </option>
                </select>
              </div>
              <p v-if="visionProvider?.note" class="vision-provider-note">{{ visionProvider.note }}</p>
              <div v-if="visionProvider" class="vision-endpoint">
                <span>接口地址</span>
                <code>{{ visionForm.base_url }}</code>
              </div>
              <van-field
                v-else
                v-model="visionForm.base_url"
                label="Base URL"
                placeholder="https://api.example.com/v1"
              />
              <van-field
                v-model="visionForm.api_key"
                type="password"
                label="API Key"
                :placeholder="visionKeyPlaceholder"
                autocomplete="off"
                @blur="refreshVisionModels"
              />
              <div class="vision-field">
                <span class="vision-field-label">模型</span>
                <select v-if="visionModelOptions.length" v-model="visionForm.model" class="vision-select">
                  <option v-for="model in visionModelOptions" :key="model" :value="model">{{ model }}</option>
                </select>
                <van-field v-else v-model="visionForm.model" placeholder="例如 Qwen/Qwen2.5-VL-72B-Instruct" />
                <van-button
                  size="mini"
                  plain
                  round
                  :loading="loadingVisionModels"
                  @click="refreshVisionModels"
                >
                  刷新
                </van-button>
              </div>
              <p v-if="visionModelHint" class="vision-provider-note">{{ visionModelHint }}</p>
              <van-field v-model.number="visionForm.max_gap" type="digit" label="采样间隔上限" placeholder="1-8 页" />
              <van-field v-model.number="visionForm.max_images" type="digit" label="单本最多图片" placeholder="1-96 张" />
              <div class="vision-context">
                <div class="vision-context-copy">
                  <span class="vision-field-label">识图前附带的上下文文件</span>
                  <code class="vision-context-path">{{ visionContextLabel }}</code>
                </div>
                <van-switch
                  :model-value="visionForm.context_enabled"
                  size="20px"
                  @update:model-value="val => { visionForm.context_enabled = !!val }"
                />
              </div>
              <p class="vision-provider-note">
                文件内容会作为 system 消息先于图片发送；改文件即刻生效，保存配置后重新生成草稿即可。
              </p>
              <div class="inline-actions single">
                <van-button
                  type="primary"
                  block
                  round
                  :loading="savingVision"
                  :disabled="savingVisionProfile || activatingVisionProfile || deletingVisionProfile"
                  @click="saveVisionConfig"
                >
                  保存识图配置
                </van-button>
              </div>
            </div>
          </details>

          <div class="vision-batch-card">
            <div class="vision-batch-head">
              <strong>批量任务</strong>
              <span>{{ visionBatchSummary }}</span>
            </div>
            <div v-if="visionBatch.total" class="vision-batch-bar">
              <i :style="{ width: visionBatchPercent + '%' }"></i>
            </div>
            <p v-if="visionBatchUsage" class="vision-provider-note">{{ visionBatchUsage }}</p>
            <div class="vision-batch-actions">
              <van-button
                size="mini"
                type="primary"
                round
                :loading="Boolean(visionBatch.running)"
                :disabled="Boolean(visionBatch.running) || !visionMissingCount"
                @click="startVisionBatchAll"
              >
                批量补全缺失（{{ visionMissingCount }} 本）
              </van-button>
              <van-button
                v-if="visionBatch.running"
                size="mini"
                plain
                round
                @click="stopVisionBatchRun"
              >
                停止
              </van-button>
            </div>
            <p class="vision-provider-note">
              逐本排队跑识图，结果进入下方待确认区；跑完不会自动写回。已有待确认草稿或失败记录的漫画会自动跳过，避免覆盖结果。
            </p>
          </div>
        </div>
      </section>

      <section class="settings-section">
        <div class="section-heading">
          <div>
            <span class="section-kicker">REVIEW QUEUE</span>
            <h2>识图结果</h2>
          </div>
          <span class="section-note">{{ visionDrafts.length }} 本待确认 · {{ visionFailures.length }} 本失败</span>
        </div>

        <details v-if="visionFailures.length" class="vision-failures" open>
          <summary class="vision-failures-summary">
            <span class="vision-failures-title">
              <strong>识图失败</strong>
              <span>{{ visionFailures.length }} 本 · 失败类型与 AI 原始输出见下</span>
            </span>
            <van-icon name="arrow" class="vision-failures-chevron" />
          </summary>
          <div class="vision-failures-body">
            <div class="vision-failure-toolbar">
              <van-checkbox
                :model-value="failureAllSelected"
                shape="square"
                @update:model-value="toggleAllFailures"
              >
                全选失败任务
              </van-checkbox>
              <span class="vision-selected-count">已选 {{ failureSelectedCount }} 本</span>
              <div class="vision-failure-toolbar-actions">
                <van-button
                  size="mini"
                  type="primary"
                  round
                  :loading="startingFailureBatch"
                  :disabled="!failureSelectedCount || clearingFailures || startingFailureBatch || Boolean(retryingVisionId) || Boolean(visionBatch.running)"
                  @click="retrySelectedFailures"
                >
                  批量重试（{{ failureSelectedCount }}）
                </van-button>
                <van-button
                  size="mini"
                  plain
                  round
                  :loading="clearingFailures"
                  :disabled="!failureSelectedCount || clearingFailures || startingFailureBatch || Boolean(retryingVisionId) || Boolean(visionBatch.running)"
                  @click="clearSelectedFailures"
                >
                  批量清除（{{ failureSelectedCount }}）
                </van-button>
              </div>
            </div>

            <div v-if="failurePageCount > 1" class="vision-pager failure-pager-top">
              <van-button
                size="small"
                plain
                round
                :disabled="failurePage <= 1"
                @click="goFailurePage(failurePage - 1)"
              >
                上一页
              </van-button>
              <span>第 {{ failurePage }} / {{ failurePageCount }} 页</span>
              <van-button
                size="small"
                plain
                round
                :disabled="failurePage >= failurePageCount"
                @click="goFailurePage(failurePage + 1)"
              >
                下一页
              </van-button>
            </div>

            <article
              v-for="failure in failurePageItems"
              :key="failure.comic_id"
              class="vision-failure-card"
              :class="{ selected: failure.selected }"
            >
              <van-checkbox
                v-model="failure.selected"
                shape="square"
                class="vision-failure-check"
              />
              <button
                type="button"
                class="vision-failure-cover"
                :aria-label="`查看 ${failure.title || failure.comic_id} 封面大图`"
                @click="previewFailureCover(failure)"
              >
                <img
                  v-if="failureCoverUrl(failure) && !failure.coverFailed"
                  :src="failureCoverUrl(failure)"
                  :alt="failure.title || failure.comic_id"
                  loading="lazy"
                  @error="failure.coverFailed = true"
                />
                <div v-else class="vision-failure-cover-fallback">
                  <van-icon name="photo-o" size="18" />
                </div>
                <span
                  v-if="failureCoverUrl(failure) && !failure.coverFailed"
                  class="vision-failure-cover-zoom"
                >
                  <van-icon name="eye-o" size="11" />
                </span>
              </button>
              <div class="vision-failure-main">
                <div class="vision-failure-head">
                  <div class="vision-failure-title">
                    <strong>{{ failure.title || failure.comic_id }}</strong>
                    <span>{{ failure.comic_id }}</span>
                  </div>
                  <div class="vision-failure-meta">
                    <span class="vision-failure-type">{{ failure.error_label || '识图失败' }}</span>
                    <time v-if="failure.at">{{ formatFailureTime(failure.at) }}</time>
                  </div>
                </div>
                <p class="vision-failure-error">{{ failure.error || '未知错误' }}</p>
                <p
                  v-if="isParseFailure(failure) && !failure.raw_output"
                  class="vision-failure-raw-missing"
                >
                  这条历史失败记录没有保存 AI 原始输出；重试后如果再次失败，会在这里附上完整输出。
                </p>
                <details
                  v-if="failure.raw_output"
                  class="vision-failure-raw"
                  :open="isRawOutputOpen(failure)"
                >
                  <summary>AI 原始输出（{{ failure.raw_output.length }} 字）</summary>
                  <pre>{{ failure.raw_output }}</pre>
                </details>
                <div class="vision-failure-actions">
                  <van-button
                    size="mini"
                    plain
                    round
                    icon="eye-o"
                    :disabled="failure.comic_exists === false"
                    @click="openFailureComic(failure)"
                  >
                    看原漫画
                  </van-button>
                  <van-button
                    size="mini"
                    type="primary"
                    round
                    :loading="retryingVisionId === failure.comic_id"
                    :disabled="Boolean(retryingVisionId) || clearingFailures || startingFailureBatch || Boolean(visionBatch.running)"
                    @click="retryVisionDraft(failure)"
                  >
                    重试
                  </van-button>
                  <van-button
                    size="mini"
                    plain
                    round
                    :disabled="Boolean(retryingVisionId) || clearingFailures || startingFailureBatch || Boolean(visionBatch.running)"
                    @click="clearVisionFailure(failure)"
                  >
                    清除
                  </van-button>
                </div>
              </div>
            </article>

            <div v-if="failurePageCount > 1" class="vision-pager failure-pager-bottom">
              <van-button
                size="small"
                plain
                round
                :disabled="failurePage <= 1"
                @click="goFailurePage(failurePage - 1)"
              >
                上一页
              </van-button>
              <span>第 {{ failurePage }} / {{ failurePageCount }} 页</span>
              <van-button
                size="small"
                plain
                round
                :disabled="failurePage >= failurePageCount"
                @click="goFailurePage(failurePage + 1)"
              >
                下一页
              </van-button>
            </div>
          </div>
        </details>

        <VisionDraftWorkbench
          :refresh-key="visionReviewRefreshKey"
          @changed="handleVisionWorkbenchChanged"
        />
      </section>

      <van-dialog
        v-model:show="visionProfileDialogOpen"
        title="保存为常用配置"
        show-cancel-button
        confirm-button-text="保存"
        :before-close="beforeSaveVisionProfile"
      >
        <div class="vision-profile-dialog-body">
          <van-field
            v-model="visionProfileDraftName"
            label="配置名称"
            placeholder="例如：主力模型 / 便宜模型"
            maxlength="80"
            show-word-limit
            autocomplete="off"
          />
          <p class="vision-profile-note">
            会保存当前 Base URL、API Key、模型、采样设置和上下文开关。
          </p>
        </div>
      </van-dialog>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { showConfirmDialog, showFailToast, showImagePreview, showSuccessToast } from 'vant'
import { useRouter } from 'vue-router'

import { configApi } from '@/api/config'
import { semanticApi } from '@/api/semantic'
import VisionDraftWorkbench from '@/components/vision/VisionDraftWorkbench.vue'
import { useRuntimeStore } from '@/stores'
import { getCoverUrl } from '@/utils'

const runtimeStore = useRuntimeStore()
const router = useRouter()

const semanticSupported = computed(() => !runtimeStore.isMobileCore)

// ---------- 检索方式 ----------
const searchEngine = ref('catalog')
const semanticStatus = ref({})
const savingSearchEngine = ref(false)
const rebuildingSemantic = ref(false)

const semanticIndex = computed(() => semanticStatus.value?.index || {})
const semanticRebuildingState = computed(() => Boolean(semanticStatus.value?.rebuild?.running))
const semanticIndexLabel = computed(() => {
  if (semanticRebuildingState.value) return '构建中…'
  if (!semanticIndex.value.indexed) return '尚未建立'
  if (semanticIndex.value.stale) return '已过期（下次搜索自动重建）'
  return `已就绪 · ${String(semanticIndex.value.built_at || '').replace('T', ' ')}`
})
const semanticVectorLabel = computed(() => {
  if (!semanticIndex.value.embedder_available) return '不可用'
  if (!semanticIndex.value.vector_enabled) return `模型就绪（${semanticIndex.value.embed_dim || 0} 维）· 待重建`
  return `已启用 · ${semanticIndex.value.embed_dim || 0} 维`
})
const semanticKeywordLabel = computed(() => (
  semanticIndex.value.search_index === 'fts5_trigram_like' ? 'FTS5 trigram' : 'LIKE 扫描'
))
const semanticHint = computed(() => {
  if (!semanticIndex.value.embedder_available) {
    return '未安装 fastembed：语义检索目前只有「标签 + 关键词」两路。需要向量召回时安装 comic_backend/requirements-semantic.txt 后重建索引。'
  }
  if (!semanticIndex.value.vector_enabled) {
    return '向量模型可用，点一次「重建语义索引」即可启用向量召回。'
  }
  const total = Number(semanticIndex.value.doc_count || 0)
  const covered = Number(semanticIndex.value.vibe_covered || 0)
  if (total > 0 && covered < total) {
    return `标签、关键词、向量三路按 RRF 融合。还有 ${total - covered} 本没有气质梗概（vibe），这几本的向量只从标题与标签里取信息。`
  }
  return '标签、关键词、向量三路结果按 RRF 融合排序；未建索引时自动回落到原来的关键词匹配。'
})

async function refreshSemanticStatus() {
  if (!semanticSupported.value) return
  try {
    const res = await semanticApi.getStatus()
    if (res?.code === 200) {
      semanticStatus.value = res.data || {}
    }
  } catch {
    semanticStatus.value = {}
  }
}

async function loadSemanticState() {
  if (!semanticSupported.value) return
  try {
    const res = await configApi.get()
    if (res?.code === 200 && res.data) {
      searchEngine.value = String(res.data.search_engine || 'catalog').toLowerCase()
    }
  } catch {
    searchEngine.value = 'catalog'
  }
  await refreshSemanticStatus()
}

async function updateSearchEngine(value) {
  const next = value ? 'semantic' : 'catalog'
  savingSearchEngine.value = true
  try {
    const res = await configApi.update({ search_engine: next })
    if (res?.code === 200) {
      searchEngine.value = next
      showSuccessToast(next === 'semantic' ? '已切换到语义检索' : '已切回默认检索')
      await refreshSemanticStatus()
    } else {
      showFailToast(res?.msg || '切换检索方式失败')
    }
  } catch {
    showFailToast('切换检索方式失败')
  } finally {
    savingSearchEngine.value = false
  }
}

async function rebuildSemanticIndex() {
  rebuildingSemantic.value = true
  try {
    const res = await semanticApi.rebuild(true)
    if (res?.code !== 200) {
      showFailToast(res?.msg || '重建语义索引失败')
      return
    }
    const deadline = Date.now() + 10 * 60 * 1000
    let finished = false
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 1500))
      await refreshSemanticStatus()
      const rebuildState = semanticStatus.value?.rebuild || {}
      if (!rebuildState.running) {
        finished = true
        if (rebuildState.error) {
          showFailToast(`重建失败：${rebuildState.error}`)
        } else {
          showSuccessToast('语义索引已重建')
        }
        break
      }
    }
    if (!finished) {
      showFailToast('重建仍在后台进行，可稍后回到本页查看状态')
    }
  } catch {
    showFailToast('重建语义索引失败')
  } finally {
    rebuildingSemantic.value = false
  }
}

// ---------- 识图补全 ----------
const visionForm = ref({ base_url: '', model: '', api_key: '', max_gap: 8, max_images: 48, context_enabled: true })
const visionStatus = ref({})
const visionDrafts = ref([])
const savingVision = ref(false)
const visionProviders = ref([])
const visionProviderId = ref('')
const visionProfiles = ref([])
const visionActiveProfileId = ref('')
const activatingVisionProfile = ref(false)
const savingVisionProfile = ref(false)
const deletingVisionProfile = ref(false)
const visionProfileDialogOpen = ref(false)
const visionProfileDraftName = ref('')
const visionLiveModels = ref([])
const loadingVisionModels = ref(false)
const visionModelHint = ref('')
const visionMissing = ref([])
const visionFailures = ref([])
const visionBatch = ref({ running: false, total: 0, done: 0, failed: 0, current: '', error: '', items: [] })
const visionReviewRefreshKey = ref(0)
const retryingVisionId = ref('')
const refreshingAi = ref(false)
const clearingFailures = ref(false)
const startingFailureBatch = ref(false)
const FAILURE_PAGE_SIZE = 20
const failurePageSize = FAILURE_PAGE_SIZE
const failurePage = ref(1)
let visionBatchTimer = null

const visionMissingCount = computed(() => visionMissing.value.length)
const failurePageCount = computed(() => (
  Math.max(1, Math.ceil(visionFailures.value.length / failurePageSize))
))
const failurePageItems = computed(() => {
  const start = (failurePage.value - 1) * failurePageSize
  return visionFailures.value.slice(start, start + failurePageSize)
})
const failureSelectedCount = computed(() => (
  visionFailures.value.filter(item => item.selected).length
))
const failureAllSelected = computed(() => (
  visionFailures.value.length > 0 && failureSelectedCount.value === visionFailures.value.length
))
const visionBatchPercent = computed(() => {
  const total = Number(visionBatch.value?.total || 0)
  if (!total) return 0
  const finished = Number(visionBatch.value?.done || 0) + Number(visionBatch.value?.failed || 0)
  return Math.min(100, Math.round((finished / total) * 100))
})
const visionBatchSummary = computed(() => {
  const batch = visionBatch.value || {}
  if (!batch.total) return '暂无需要补全的漫画'
  if (batch.running) {
    return `进行中 ${(batch.done || 0) + (batch.failed || 0)}/${batch.total}${batch.current ? ' · ' + batch.current : ''}`
  }
  const failed = Number(batch.failed || 0)
  return `已完成 ${batch.done || 0}/${batch.total}${failed ? ` · 失败 ${failed}` : ''}`
})
const visionBatchUsage = computed(() => {
  const usage = visionBatch.value?.usage || {}
  const promptTokens = Number(usage.prompt_tokens || 0)
  if (!promptTokens) return ''
  const cached = Number(usage.cached_tokens || 0)
  const percent = Math.round((cached / promptTokens) * 100)
  return `输入 ${promptTokens} tokens · 缓存命中 ${percent}%（${cached}）`
})

const visionProvider = computed(() => visionProviders.value.find(item => item.id === visionProviderId.value) || null)
const visionModelOptions = computed(() => {
  const source = visionLiveModels.value.length
    ? visionLiveModels.value
    : ((visionProvider.value?.models) || [])
  const models = [...source]
  const current = String(visionForm.value.model || '').trim()
  if (current && !models.includes(current)) {
    models.unshift(current)
  }
  return models
})
const visionContext = computed(() => visionStatus.value?.context || {})
const visionContextLabel = computed(() => {
  const ctx = visionContext.value
  if (!ctx.path) return '未找到内置上下文文件'
  if (!ctx.exists) return `文件缺失：${ctx.path}`
  return `${ctx.chars || 0} 字 · ${ctx.path}`
})

const visionSummary = computed(() => (
  visionStatus.value?.configured ? `已配置 · ${visionStatus.value.model}` : '未配置'
))
const visionKeyPlaceholder = computed(() => (
  visionStatus.value?.configured ? '已保存；留空表示不修改' : 'sk-...'
))
const activeVisionProfile = computed(() => (
  visionProfiles.value.find(item => item.id === visionActiveProfileId.value) || null
))
const activeVisionProfileName = computed(() => activeVisionProfile.value?.name || '')

function applyVisionProvider(event) {
  const id = typeof event === 'string' ? event : event?.target?.value
  visionProviderId.value = id || ''
  visionLiveModels.value = []
  visionModelHint.value = ''
  const provider = visionProviders.value.find(item => item.id === visionProviderId.value)
  if (!provider) return
  visionForm.value.base_url = provider.base_url
  visionForm.value.model = (provider.models || [])[0] || ''
  if (visionForm.value.api_key || visionStatus.value?.configured) {
    refreshVisionModels()
  }
}

async function refreshVisionModels() {
  if (!semanticSupported.value || loadingVisionModels.value) return
  loadingVisionModels.value = true
  visionModelHint.value = ''
  try {
    const res = await semanticApi.fetchVisionModels({
      base_url: visionForm.value.base_url,
      api_key: visionForm.value.api_key,
    })
    if (res?.code === 200) {
      const data = res.data || {}
      visionLiveModels.value = data.models || []
      if (data.live) {
        visionModelHint.value = `已从接口拉取 ${visionLiveModels.value.length} 个模型`
        if (!visionForm.value.model && visionLiveModels.value.length) {
          visionForm.value.model = visionLiveModels.value[0]
        }
      } else {
        visionModelHint.value = data.error ? `拉取失败：${data.error}（显示预设模型）` : '显示预设模型'
      }
    } else {
      visionModelHint.value = res?.msg || '拉取模型列表失败'
    }
  } catch {
    visionModelHint.value = '拉取模型列表失败'
  } finally {
    loadingVisionModels.value = false
  }
}

function failureCoverUrl(failure) {
  return getCoverUrl(failure?.cover_path || '')
}

function previewFailureCover(failure) {
  const url = failureCoverUrl(failure)
  if (!url || failure?.coverFailed) {
    showFailToast('这本漫画没有可预览的封面')
    return
  }
  showImagePreview({
    images: [url],
    startPosition: 0,
    closeable: true,
    showIndex: false,
    doubleScale: true,
    maxZoom: 4,
    teleport: 'body',
  })
}

function openFailureComic(failure) {
  if (!failure?.comic_id) return
  if (failure.comic_exists === false) {
    showFailToast('原漫画已不存在')
    return
  }
  router.push({ name: 'ComicDetail', params: { id: failure.comic_id } })
}

function formatFailureTime(value) {
  return String(value || '').replace('T', ' ')
}

function isRawOutputOpen(failure) {
  return Boolean(failure?.raw_output)
}

function isParseFailure(failure) {
  return ['no_json', 'invalid_json', 'not_json_object', 'empty_payload', 'model_blocked'].includes(
    String(failure?.error_type || ''),
  )
}

function goFailurePage(page) {
  failurePage.value = Math.min(Math.max(1, page), failurePageCount.value)
}

function clampFailurePage() {
  failurePage.value = Math.min(
    Math.max(1, failurePage.value),
    Math.max(1, Math.ceil(visionFailures.value.length / failurePageSize)),
  )
}

function toggleAllFailures(value) {
  const selected = Boolean(value)
  visionFailures.value.forEach(item => {
    item.selected = selected
  })
}

function currentVisionConfigPayload() {
  const payload = {
    base_url: visionForm.value.base_url,
    model: visionForm.value.model,
    max_gap: visionForm.value.max_gap,
    max_images: visionForm.value.max_images,
    context_enabled: visionForm.value.context_enabled,
  }
  if (String(visionForm.value.api_key || '').trim()) {
    payload.api_key = visionForm.value.api_key
  }
  return payload
}

function applyVisionConfigPayload(vision = {}) {
  visionForm.value = {
    base_url: vision.base_url || '',
    model: vision.model || '',
    api_key: '',
    max_gap: vision.max_gap || 8,
    max_images: vision.max_images || 48,
    context_enabled: vision.context_enabled !== false,
  }
  const matched = visionProviders.value.find(item => item.base_url === visionForm.value.base_url)
  visionProviderId.value = matched?.id || ''
}

function applyVisionStatusConfig(vision = {}) {
  if (!vision) return
  const ready = Boolean(vision.ready ?? (vision.has_api_key && vision.base_url && vision.model))
  visionStatus.value = {
    ...visionStatus.value,
    configured: ready,
    model: vision.model || '',
    base_url: vision.base_url || '',
    max_gap: vision.max_gap || 8,
    max_images: vision.max_images || 48,
  }
}

function applyVisionProfilesResponse(data = {}) {
  if (Array.isArray(data.profiles)) {
    visionProfiles.value = data.profiles
  }
  if (data.active_profile_id !== undefined) {
    const activeId = String(data.active_profile_id || '')
    visionActiveProfileId.value = visionProfiles.value.some(item => item.id === activeId) ? activeId : ''
  }
  if (data.vision_config) {
    applyVisionConfigPayload(data.vision_config)
    applyVisionStatusConfig(data.vision_config)
  }
}

async function loadVisionConfig() {
  if (!semanticSupported.value) return
  try {
    const res = await configApi.get()
    if (res?.code !== 200 || !res.data) return
    const data = res.data
    visionProfiles.value = Array.isArray(data.vision_profiles) ? data.vision_profiles : []
    let activeId = String(data.vision_profile_id || '')
    if (activeId && !visionProfiles.value.some(item => item.id === activeId)) {
      activeId = ''
    }
    visionActiveProfileId.value = activeId
    applyVisionConfigPayload(data.vision_config || {})
    applyVisionStatusConfig(data.vision_config || {})
    visionLiveModels.value = []
    visionModelHint.value = ''
  } catch {
    // 读取失败时保留表单原值
  }
}

async function loadVisionState() {
  if (!semanticSupported.value) return
  await loadVisionConfig()
  try {
    const res = await semanticApi.listDrafts()
    if (res?.code === 200) {
      visionDrafts.value = res.data?.drafts || []
      visionFailures.value = (res.data?.failures || []).map(item => ({
        ...item,
        selected: false,
        coverFailed: false,
      }))
      visionStatus.value = res.data?.status || {}
      clampFailurePage()
    }
  } catch {
    visionDrafts.value = []
    visionFailures.value = []
    clampFailurePage()
  }
}

async function retryVisionDraft(failure) {
  const comicId = failure?.comic_id
  if (
    !comicId
    || retryingVisionId.value
    || clearingFailures.value
    || startingFailureBatch.value
    || Boolean(visionBatch.value.running)
  ) return
  retryingVisionId.value = comicId
  try {
    const started = await semanticApi.createDraft(comicId)
    if (started?.code !== 200) {
      showFailToast(started?.msg || '重试失败')
      return
    }
    showSuccessToast('已重新开始识图')
    const deadline = Date.now() + 5 * 60 * 1000
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 3000))
      const res = await semanticApi.getDraft(comicId)
      const data = res?.data || {}
      if (data.draft) {
        showSuccessToast('草稿已生成')
        break
      }
      const state = data.state || {}
      if (!state.running && data.failure) {
        showFailToast(`仍然失败：${data.failure.error}`)
        break
      }
    }
    await Promise.all([loadVisionState(), loadVisionMissing(), refreshSemanticStatus()])
    visionReviewRefreshKey.value += 1
  } catch {
    showFailToast('重试失败')
  } finally {
    retryingVisionId.value = ''
  }
}

async function clearVisionFailure(failure) {
  if (
    !failure?.comic_id
    || clearingFailures.value
    || retryingVisionId.value
    || startingFailureBatch.value
    || Boolean(visionBatch.value.running)
  ) return
  try {
    const res = await semanticApi.clearVisionFailure(failure.comic_id)
    if (res?.code === 200) {
      visionFailures.value = visionFailures.value.filter(item => item.comic_id !== failure.comic_id)
      clampFailurePage()
    } else {
      showFailToast(res?.msg || '清除失败')
    }
  } catch {
    showFailToast('清除失败')
  }
}

async function clearSelectedFailures() {
  const selected = visionFailures.value.filter(item => item.selected)
  if (
    !selected.length
    || clearingFailures.value
    || retryingVisionId.value
    || startingFailureBatch.value
    || Boolean(visionBatch.value.running)
  ) return
  try {
    await showConfirmDialog({
      title: '批量清除失败记录',
      message: `将清除 ${selected.length} 条失败记录，清除后无法恢复。`,
      confirmButtonText: '确定',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  clearingFailures.value = true
  try {
    const res = await semanticApi.clearVisionFailuresBatch(selected.map(item => item.comic_id))
    if (res?.code !== 200) {
      showFailToast(res?.msg || '批量清除失败')
      return
    }
    const result = res.data || {}
    const removed = new Set([...(result.removed_ids || []), ...(result.missing_ids || [])])
    if (removed.size) {
      visionFailures.value = visionFailures.value.filter(item => !removed.has(item.comic_id))
    } else {
      await loadVisionState()
    }
    clampFailurePage()
    showSuccessToast(res.msg || `已清除 ${result.removed || 0} 条失败记录`)
  } catch {
    showFailToast('批量清除失败')
  } finally {
    clearingFailures.value = false
  }
}

async function retrySelectedFailures() {
  const selected = visionFailures.value.filter(item => item.selected)
  if (
    !selected.length
    || clearingFailures.value
    || retryingVisionId.value
    || startingFailureBatch.value
    || Boolean(visionBatch.value.running)
  ) return
  try {
    await showConfirmDialog({
      title: '批量重试失败任务',
      message: `将按顺序重试选中的 ${selected.length} 本失败任务，期间会占用模型接口额度。`,
      confirmButtonText: '开始重试',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  startingFailureBatch.value = true
  try {
    const res = await semanticApi.startVisionBatch({
      only_missing: false,
      comic_ids: selected.map(item => item.comic_id),
    })
    if (res?.code !== 200) {
      showFailToast(res?.msg || '启动批量重试失败')
      return
    }
    visionBatch.value = res.data || visionBatch.value
    if (visionBatch.value?.running) {
      showSuccessToast(`已开始重试 ${visionBatch.value.total} 本失败任务`)
      startVisionBatchPolling()
    } else {
      showFailToast(res?.msg || '没有可重试的失败任务')
    }
  } catch {
    showFailToast('启动批量重试失败')
  } finally {
    startingFailureBatch.value = false
  }
}

async function loadVisionProviders() {
  if (!semanticSupported.value) return
  try {
    const res = await semanticApi.getVisionProviders()
    if (res?.code === 200) {
      visionProviders.value = res.data?.providers || []
      if (res.data?.context) {
        visionStatus.value = { ...visionStatus.value, context: res.data.context }
      }
    }
  } catch {
    visionProviders.value = []
  }
}

async function loadVisionMissing() {
  if (!semanticSupported.value) return
  try {
    const res = await semanticApi.listVisionMissing(true)
    if (res?.code === 200) {
      visionMissing.value = res.data?.items || []
    }
  } catch {
    visionMissing.value = []
  }
}

async function loadVisionBatch() {
  if (!semanticSupported.value) return
  try {
    const res = await semanticApi.getVisionBatch()
    if (res?.code === 200) {
      visionBatch.value = res.data || visionBatch.value
      if (visionBatch.value?.running) {
        startVisionBatchPolling()
      }
    }
  } catch {
    // 忽略
  }
}

function startVisionBatchPolling() {
  if (visionBatchTimer) return
  visionBatchTimer = setInterval(async () => {
    try {
      const res = await semanticApi.getVisionBatch()
      if (res?.code === 200) {
        visionBatch.value = res.data || visionBatch.value
      }
      if (!visionBatch.value?.running) {
        stopVisionBatchPolling()
        await Promise.all([loadVisionState(), loadVisionMissing(), refreshSemanticStatus()])
        visionReviewRefreshKey.value += 1
      }
    } catch {
      // 单次失败不打断轮询
    }
  }, 3000)
}

function stopVisionBatchPolling() {
  if (visionBatchTimer) {
    clearInterval(visionBatchTimer)
    visionBatchTimer = null
  }
}

async function startVisionBatchAll() {
  try {
    const res = await semanticApi.startVisionBatch({ only_missing: true })
    if (res?.code === 200) {
      visionBatch.value = res.data || visionBatch.value
      if (visionBatch.value?.running) {
        showSuccessToast(`已开始批量补全 ${visionBatch.value.total} 本`)
        startVisionBatchPolling()
      } else {
        showFailToast(res?.msg || '没有需要补全的漫画')
      }
    } else {
      showFailToast(res?.msg || '启动批量补全失败')
    }
  } catch {
    showFailToast('启动批量补全失败')
  }
}

async function stopVisionBatchRun() {
  try {
    const res = await semanticApi.stopVisionBatch()
    if (res?.code === 200) {
      showSuccessToast('已请求停止，当前这本跑完就停')
    }
  } catch {
    showFailToast('停止失败')
  }
}

function openVisionProfileDialog() {
  const baseName = activeVisionProfileName.value
  visionProfileDraftName.value = baseName ? `${baseName} 副本`.slice(0, 80) : ''
  visionProfileDialogOpen.value = true
}

async function beforeSaveVisionProfile(action) {
  if (action !== 'confirm') return true
  const name = String(visionProfileDraftName.value || '').trim()
  if (!name) {
    showFailToast('请输入常用配置名称')
    return false
  }
  if (savingVisionProfile.value) return false
  savingVisionProfile.value = true
  try {
    const res = await semanticApi.saveVisionProfile({
      name,
      config: currentVisionConfigPayload(),
    })
    if (res?.code !== 200) {
      showFailToast(res?.msg || '保存常用配置失败')
      return false
    }
    applyVisionProfilesResponse(res.data || {})
    visionLiveModels.value = []
    visionModelHint.value = ''
    showSuccessToast(res.msg || '常用配置已保存')
    refreshVisionModels()
    return true
  } catch {
    showFailToast('保存常用配置失败')
    return false
  } finally {
    savingVisionProfile.value = false
  }
}

async function activateVisionProfile(event) {
  const target = event?.target || null
  const previous = visionActiveProfileId.value
  const profileId = String(target?.value || '').trim()
  if (!profileId || profileId === previous || activatingVisionProfile.value) {
    if (target && !profileId) target.value = previous
    return
  }
  activatingVisionProfile.value = true
  try {
    const res = await semanticApi.activateVisionProfile(profileId)
    if (res?.code !== 200) {
      showFailToast(res?.msg || '切换常用配置失败')
      if (target) target.value = previous
      return
    }
    applyVisionProfilesResponse(res.data || {})
    visionLiveModels.value = []
    visionModelHint.value = ''
    showSuccessToast(res.msg || '已切换常用配置')
  } catch {
    showFailToast('切换常用配置失败')
    if (target) target.value = previous
  } finally {
    activatingVisionProfile.value = false
  }
}

async function deleteActiveVisionProfile() {
  if (!visionActiveProfileId.value || deletingVisionProfile.value) return
  const name = activeVisionProfileName.value || visionActiveProfileId.value
  try {
    await showConfirmDialog({
      title: '删除常用配置',
      message: `将删除常用配置「${name}」。当前正在使用的 Base URL / API Key / 模型不会被清空。`,
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  deletingVisionProfile.value = true
  try {
    const res = await semanticApi.deleteVisionProfile(visionActiveProfileId.value)
    if (res?.code !== 200) {
      showFailToast(res?.msg || '删除常用配置失败')
      return
    }
    applyVisionProfilesResponse(res.data || {})
    showSuccessToast(res.msg || '已删除常用配置')
  } catch {
    showFailToast('删除常用配置失败')
  } finally {
    deletingVisionProfile.value = false
  }
}

async function saveVisionConfig() {
  savingVision.value = true
  try {
    const payload = currentVisionConfigPayload()
    const active = activeVisionProfile.value
    const res = active
      ? await semanticApi.saveVisionProfile({
        id: active.id,
        name: active.name,
        config: payload,
      })
      : await configApi.update({ vision_config: payload })
    if (res?.code === 200) {
      applyVisionProfilesResponse(res.data || {})
      visionLiveModels.value = []
      visionModelHint.value = ''
      showSuccessToast(active ? '已保存并更新当前常用配置' : '识图配置已保存')
      await refreshVisionModels()
    } else {
      showFailToast(res?.msg || '保存识图配置失败')
    }
  } catch {
    showFailToast('保存识图配置失败')
  } finally {
    savingVision.value = false
  }
}

async function handleVisionWorkbenchChanged() {
  await Promise.all([loadVisionState(), loadVisionMissing(), refreshSemanticStatus()])
}

async function refreshAiPage() {
  if (refreshingAi.value || !semanticSupported.value) return
  refreshingAi.value = true
  try {
    await loadVisionProviders()
    await Promise.all([
      loadSemanticState(),
      loadVisionState(),
      loadVisionMissing(),
      loadVisionBatch(),
    ])
    visionReviewRefreshKey.value += 1
  } finally {
    refreshingAi.value = false
  }
}

watch(failurePageCount, value => {
  if (failurePage.value > value) failurePage.value = value
})

onMounted(async () => {
  try {
    await runtimeStore.fetchRuntime()
  } catch {
    // 读取失败按桌面端处理：后端若确实不支持会在接口层拒绝
  }
  if (!semanticSupported.value) return
  await loadVisionProviders()
  await Promise.all([
    loadSemanticState(),
    loadVisionState(),
    loadVisionMissing(),
    loadVisionBatch(),
  ])
})

onUnmounted(() => {
  stopVisionBatchPolling()
})
</script>

<style scoped>
.ai-page {
  width: min(100%, 1180px);
  min-height: 95vh;
  min-height: 95dvh;
  margin: 0 auto;
  padding: 0 var(--page-gutter) calc(32px + env(safe-area-inset-bottom, 0px));
  background: transparent;
}

.ai-unsupported {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  margin: 48px auto;
  padding: 32px 20px;
  max-width: 480px;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  color: var(--text-tertiary);
  text-align: center;
}

.ai-unsupported-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: 16px;
  color: var(--brand-600);
  background: var(--brand-soft, rgba(89, 160, 255, 0.08));
}

.ai-unsupported strong {
  color: var(--text-strong);
  font-size: 15px;
}

.ai-unsupported p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
}

.ai-hero {
  display: flex;
  align-items: center;
  gap: 16px;
  margin: 6px 0 24px;
  padding: 18px 20px;
  border: 1px solid var(--border-soft);
  border-radius: 20px;
  background:
    radial-gradient(circle at top right, rgba(138, 111, 82, 0.14), transparent 38%),
    var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.ai-hero-icon {
  display: inline-flex;
  flex: 0 0 46px;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  border: 1px solid rgba(138, 111, 82, 0.22);
  border-radius: 14px;
  color: var(--brand-600);
  background: var(--brand-soft, rgba(138, 111, 82, 0.12));
}

.ai-hero-copy {
  min-width: 0;
}

.ai-hero-copy h1 {
  margin: 3px 0 4px;
  color: var(--text-strong);
  font-size: 22px;
  line-height: 1.2;
  letter-spacing: -0.02em;
}

.ai-hero-copy p {
  margin: 0;
  color: var(--text-tertiary);
  font-size: 12.5px;
  line-height: 1.6;
}

.settings-section {
  margin: 0 0 24px;
}

.section-heading {
  display: flex;
  align-items: end;
  justify-content: space-between;
  gap: 16px;
  margin: 0 4px 10px;
}

.section-heading h2 {
  margin: 3px 0 0;
  color: var(--text-strong);
  font-size: 18px;
  line-height: 1.2;
  letter-spacing: -0.02em;
}

.section-kicker {
  display: block;
  color: var(--brand-600);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.12em;
}

.section-note {
  padding-bottom: 2px;
  color: var(--text-tertiary);
  font-size: 12px;
  white-space: nowrap;
}

.config-group {
  margin: 0;
  overflow: hidden;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.config-group :deep(.van-cell),
.config-group :deep(.van-field) {
  background: transparent;
}

.settings-card :deep(.van-cell) {
  min-height: 58px;
  padding: 12px 16px;
}

.settings-card :deep(.van-cell__title) {
  min-width: 0;
}

.settings-card :deep(.van-cell__value) {
  flex: 0 0 auto;
}

.settings-card :deep(.van-cell__label) {
  max-width: 700px;
  margin-top: 4px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.semantic-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 4px 16px 16px;
}

.semantic-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  padding: 7px 0;
  border-top: 1px solid var(--border-soft, rgba(0, 0, 0, 0.06));
  color: var(--text-tertiary);
  font-size: 13px;
}

.semantic-line strong {
  color: var(--text-strong);
  font-size: 13px;
  font-weight: 500;
  text-align: right;
  word-break: break-word;
}

.semantic-note {
  margin: 2px 0 6px;
  color: var(--text-tertiary);
  font-size: 12.5px;
  line-height: 1.6;
}

.ai-vision-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.vision-profile-card {
  padding: 14px 16px;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.vision-profile-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.vision-profile-note {
  margin: 4px 0 0;
  color: var(--text-tertiary);
  font-size: 12px;
  line-height: 1.6;
}

.vision-profile-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
}

.vision-profile-select-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
}

.vision-profile-select {
  flex: 1;
  min-width: 0;
}

.vision-profile-active {
  flex: 0 0 auto;
  color: var(--text-tertiary);
  font-size: 12px;
  white-space: nowrap;
}

.vision-profile-dialog-body {
  padding: 4px 0 10px;
}

.vision-profile-dialog-body .van-field {
  padding-left: 16px;
  padding-right: 16px;
}

.vision-profile-dialog-body .vision-profile-note {
  margin: 0;
  padding: 6px 16px 0;
}

.vision-batch-card {
  padding: 14px 16px 4px;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.vision-batch-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  color: var(--text-strong);
  font-size: 13.5px;
}

.vision-batch-head span {
  color: var(--text-tertiary);
  font-size: 12px;
  text-align: right;
}

.vision-batch-bar {
  height: 4px;
  margin: 8px 0 10px;
  border-radius: 999px;
  background: var(--border-soft, rgba(0, 0, 0, 0.08));
  overflow: hidden;
}

.vision-batch-bar i {
  display: block;
  height: 100%;
  background: var(--brand-600, #8a6f52);
  transition: width 0.3s ease;
}

.vision-batch-actions {
  display: flex;
  gap: 8px;
}

.vision-batch-card .vision-provider-note {
  margin: 10px 0 10px;
}

.vision-field {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
}

.vision-field-label {
  flex: 0 0 auto;
  color: var(--text-strong);
  font-size: 14px;
}

.vision-select {
  flex: 1;
  min-width: 0;
  padding: 7px 10px;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.1));
  border-radius: 10px;
  background: var(--surface-muted, rgba(0, 0, 0, 0.02));
  color: var(--text-strong);
  font-size: 13px;
}

.vision-provider-note {
  margin: 0 16px 10px;
  color: var(--text-tertiary);
  font-size: 12px;
  line-height: 1.6;
}

.vision-endpoint {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 16px;
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.vision-endpoint code {
  color: var(--text-strong);
  font-size: 12px;
  word-break: break-all;
  text-align: right;
}

.vision-context {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px 6px;
}

.vision-context-copy {
  min-width: 0;
}

.vision-context-path {
  display: block;
  margin-top: 4px;
  color: var(--text-tertiary);
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-all;
}

.config-disclosure {
  margin: 0;
  overflow: hidden;
  border: 1px solid var(--border-soft);
  border-radius: 18px;
  background: var(--surface-2);
  box-shadow: var(--shadow-sm);
}

.config-disclosure-summary {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 70px;
  padding: 12px 16px;
  cursor: pointer;
  list-style: none;
  transition: background var(--motion-fast) var(--ease-standard);
}

.config-disclosure-summary::-webkit-details-marker {
  display: none;
}

.config-disclosure-summary:hover {
  background: var(--brand-soft, rgba(89, 160, 255, 0.08));
}

.disclosure-icon {
  display: inline-flex;
  flex: 0 0 34px;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid rgba(89, 160, 255, 0.24);
  border-radius: 11px;
  color: var(--brand-600);
  background: var(--brand-soft, rgba(89, 160, 255, 0.1));
}

.disclosure-copy {
  display: grid;
  min-width: 0;
  flex: 1;
  gap: 4px;
}

.disclosure-copy strong {
  overflow: hidden;
  color: var(--text-primary);
  font-size: 14px;
  font-weight: 700;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.disclosure-copy small {
  overflow: hidden;
  color: var(--text-tertiary);
  font-size: 12px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.disclosure-chevron {
  flex: 0 0 auto;
  color: var(--text-tertiary);
  transition: transform var(--motion-base) var(--ease-standard);
}

details[open] .disclosure-chevron {
  transform: rotate(90deg);
  color: var(--brand-600);
}

.disclosure-body {
  border-top: 1px solid var(--border-soft);
  padding: 4px 0 2px;
}

.disclosure-note {
  margin: 10px 16px 4px;
  color: var(--text-tertiary);
  font-size: 12px;
  line-height: 1.6;
}

.disclosure-body :deep(.van-field) {
  background: transparent;
}

.inline-actions {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
  padding: 10px 16px 16px;
}

.inline-actions.single {
  grid-template-columns: 1fr;
}

.vision-failures {
  margin-bottom: 14px;
  overflow: hidden;
  border: 1px solid rgba(180, 84, 63, 0.22);
  border-radius: 18px;
  background: rgba(180, 84, 63, 0.035);
}

.vision-failures-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  cursor: pointer;
  list-style: none;
  transition: background var(--motion-fast) var(--ease-standard);
}

.vision-failures-summary::-webkit-details-marker {
  display: none;
}

.vision-failures-summary:hover {
  background: rgba(180, 84, 63, 0.04);
}

.vision-failures-summary .vision-failures-title {
  flex: 1;
  margin-bottom: 0;
}

.vision-failures-chevron {
  flex: 0 0 auto;
  color: var(--text-tertiary);
  transition: transform var(--motion-base) var(--ease-standard);
}

.vision-failures[open] .vision-failures-chevron {
  transform: rotate(90deg);
  color: #9a4a37;
}

.vision-failures-body {
  padding: 0 16px 4px;
  border-top: 1px solid rgba(180, 84, 63, 0.14);
}

.vision-failure-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 12px 0 10px;
}

.vision-failure-toolbar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
}

.vision-selected-count {
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.vision-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  padding: 4px 0;
  color: var(--text-tertiary);
  font-size: 12.5px;
}

.failure-pager-top {
  padding-top: 0;
  padding-bottom: 10px;
}

.failure-pager-bottom {
  padding-top: 10px;
}

.vision-failures-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 4px;
  color: var(--text-strong);
  font-size: 13.5px;
}

.vision-failures-title span {
  color: var(--text-tertiary);
  font-size: 12px;
  text-align: right;
}

.vision-failure-card {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 0;
  border-top: 1px solid rgba(180, 84, 63, 0.14);
}

.vision-failure-card.selected {
  background: rgba(180, 84, 63, 0.055);
}

.vision-failure-check {
  flex: 0 0 auto;
  margin-top: 2px;
}

.vision-failure-cover {
  position: relative;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 58px;
  height: 80px;
  padding: 0;
  overflow: hidden;
  border: 1px solid rgba(180, 84, 63, 0.18);
  border-radius: 9px;
  background: var(--surface-card, #fff);
  cursor: pointer;
  transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease;
}

.vision-failure-cover:hover {
  transform: translateY(-1px);
  border-color: rgba(180, 84, 63, 0.42);
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.10);
}

.vision-failure-cover:active {
  transform: scale(0.98);
}

.vision-failure-cover-zoom {
  position: absolute;
  right: 3px;
  bottom: 3px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 19px;
  height: 19px;
  border-radius: 6px;
  color: #fff;
  background: rgba(0, 0, 0, 0.55);
  pointer-events: none;
}

.vision-failure-cover img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.vision-failure-cover-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  color: var(--text-tertiary);
  background: var(--surface-muted, rgba(0, 0, 0, 0.03));
}

.vision-failure-main {
  flex: 1;
  min-width: 0;
}

.vision-failure-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.vision-failure-title {
  min-width: 0;
}

.vision-failure-title strong {
  display: block;
  overflow: hidden;
  color: var(--text-strong);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vision-failure-title span {
  display: block;
  margin-top: 2px;
  overflow: hidden;
  color: var(--text-tertiary);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.vision-failure-meta {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
}

.vision-failure-type {
  padding: 2px 8px;
  border-radius: 999px;
  color: #9a4a37;
  background: rgba(180, 84, 63, 0.1);
  font-size: 11px;
  font-weight: 600;
}

.vision-failure-meta time {
  color: var(--text-tertiary);
  font-size: 11px;
}

.vision-failure-error {
  margin: 8px 0 0;
  color: #9a4a37;
  font-size: 12.5px;
  line-height: 1.65;
  word-break: break-word;
}

.vision-failure-raw-missing {
  margin: 8px 0 0;
  color: var(--text-tertiary);
  font-size: 11.5px;
  line-height: 1.6;
}

.vision-failure-raw {
  margin-top: 10px;
  border: 1px solid var(--border-soft, rgba(0, 0, 0, 0.08));
  border-radius: 10px;
  background: var(--surface-card, #fff);
  overflow: hidden;
}

.vision-failure-raw summary {
  padding: 8px 10px;
  color: var(--text-secondary, var(--text-strong));
  font-size: 12px;
  cursor: pointer;
}

.vision-failure-raw pre {
  max-height: 280px;
  margin: 0;
  padding: 0 10px 10px;
  overflow: auto;
  color: var(--text-strong);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.vision-failure-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

@media (min-width: 1024px) {
  .ai-page {
    padding-inline: 24px;
  }
}

@media (max-width: 767px) {
  .ai-page {
    padding-inline: 10px;
  }

  .ai-hero {
    align-items: flex-start;
    padding: 14px 16px;
  }

  .section-heading {
    margin-inline: 2px;
  }

  .section-heading h2 {
    font-size: 17px;
  }

  .section-note,
  .vision-failures-title span {
    font-size: 11px;
  }

  .config-group,
  .config-disclosure,
  .vision-batch-card,
  .vision-failures {
    border-radius: 16px;
  }

  .vision-failure-card {
    gap: 10px;
  }

  .vision-failure-head {
    flex-direction: column;
    gap: 6px;
  }

  .vision-failure-meta {
    flex-direction: row;
    align-items: center;
  }

  .vision-profile-head {
    flex-wrap: wrap;
  }

  .vision-profile-actions {
    width: 100%;
  }

  .vision-profile-select-row {
    flex-wrap: wrap;
  }

  .vision-profile-active {
    width: 100%;
  }
}
</style>
