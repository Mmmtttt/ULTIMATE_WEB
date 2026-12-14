<template>
  <div class="maintenance">
    <header>
      <div>
        <strong>媒体库健康检查</strong>
        <p>检查本地文件、标签、清单和书签引用。只读，不修复或删除文件。</p>
      </div>
      <van-button size="small" round type="primary" :loading="report.state === 'running'" @click="check(true)">开始检查</van-button>
    </header>
    <div v-if="report.state === 'done'" class="report">
      <strong>已检查 {{ report.checked }} 部 · {{ totalIssues ? totalIssues + ' 项待核实' : '未发现异常' }}</strong>
      <div v-for="(count, label) in report.counts" :key="label">{{ label }} · {{ count }}</div>
      <details v-if="totalIssues">
        <summary>查看明细（前 {{ report.samples.length }} 项）</summary>
        <p v-for="(sample, i) in report.samples" :key="i">{{ sample.issue }} · {{ sample.label }}</p>
      </details>
    </div>
    <p v-else-if="report.state === 'error'">检查失败，请查看服务日志。</p>

    <header>
      <div>
        <strong>元数据备份</strong>
        <p>仅当前空间的媒体信息、分类、订阅、历史和书签。不含媒体原件、密码和系统配置。</p>
      </div>
      <van-button size="small" round type="primary" :loading="busy" @click="create">立即备份</van-button>
    </header>
    <p v-if="failed">备份列表加载失败。<button @click="refresh">重试</button></p>
    <p v-else-if="!snapshots.length">还没有备份。可下载存档，恢复仅支持服务器上的备份。</p>
    <section v-for="item in snapshots" :key="item.id">
      <div>
        <strong>{{ new Date(item.created).toLocaleString() }}</strong>
        <p>{{ item.reason === 'manual' ? '手动备份' : '恢复前自动备份' }} · {{ Math.ceil(item.bytes / 1024) }} KB</p>
        <p>漫画 {{ item.counts.comics + item.counts.recommendations }} · 视频 {{ item.counts.videos + item.counts.video_recommendations }} · 智能清单 {{ item.counts.smart_lists }}</p>
      </div>
      <div class="actions">
        <van-button size="small" round :disabled="busy" @click="download(item)">下载</van-button>
        <van-button size="small" round plain type="primary" :disabled="busy" @click="restore(item)">恢复</van-button>
        <van-button size="small" round plain type="danger" :disabled="busy" @click="remove(item)">删除</van-button>
      </div>
    </section>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { showConfirmDialog, showFailToast, showSuccessToast } from 'vant'
import request from '@/api/request'
import { triggerBlobDownload } from '@/runtime/browser'

const endpoint = '/v1/backup/library/snapshots'
const health = '/v1/backup/library/health'
const snapshots = ref([])
const failed = ref(false)
const report = ref({})
const busy = ref(false)
const totalIssues = computed(() => Object.values(report.value.counts || {}).reduce((a, b) => a + b, 0))
let timer
let disposed = false

async function check(start = false) {
  clearTimeout(timer)
  try {
    if (start) report.value = { state: 'running' }
    report.value = (await (start ? request.post(health) : request.get(health))).data
    if (report.value.state === 'running' && !disposed) timer = setTimeout(check, 1500)
  } catch {
    report.value = { state: 'error' }
  }
}

async function refresh() {
  try {
    snapshots.value = (await request.get(endpoint)).data
    failed.value = false
  } catch { failed.value = true }
}

async function operate(action) {
  if (busy.value) return
  busy.value = true
  try {
    await action()
    await refresh()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') showFailToast(error.message || '备份操作失败')
  } finally { busy.value = false }
}

function create() {
  operate(async () => {
    await request.post(endpoint, {}, { timeout: 180000 })
    showSuccessToast('已备份当前空间')
  })
}

function download(item) {
  operate(async () => {
    const result = await request.get(endpoint + '/' + item.id, { responseType: 'blob', timeout: 180000 })
    if (result.data.type.includes('json')) throw new Error('备份不存在')
    triggerBlobDownload(result.data, 'library-' + item.id + '.zip')
  })
}

function restore(item) {
  operate(async () => {
    await showConfirmDialog({
      title: '恢复当前空间的元数据？',
      message: '将覆盖为 ' + new Date(item.created).toLocaleString() + ' 的记录。请先结束导入、同步等写入任务。恢复前会自动备份，不改变媒体文件。',
      confirmButtonText: '确认恢复'
    })
    await request.post(endpoint + '/' + item.id, { confirm: item.id }, { timeout: 180000 })
    window.location.reload()
  })
}

function remove(item) {
  operate(async () => {
    await showConfirmDialog({ title: '删除这份备份？', message: '删除后无法恢复，不会影响当前媒体库。' })
    await request.delete(endpoint + '/' + item.id)
  })
}

onMounted(() => { refresh(); check() })
onBeforeUnmount(() => { disposed = true; clearTimeout(timer) })
</script>

<style scoped>
.maintenance { display: grid; gap: 16px; font-size: 14px; color: var(--text-primary); }
header, section, .actions { display: flex; gap: 10px; align-items: center; justify-content: space-between; }
header > button { flex: none; }
header + header, .report + header, section { border-top: 1px solid var(--border-soft); padding-top: 16px; }
section { flex-wrap: wrap; }
p, .report { color: var(--text-secondary); font-size: 12px; line-height: 1.7; margin: 4px 0 0; overflow-wrap: anywhere; }
.report { padding: 12px; border-radius: 12px; background: var(--surface-2); }
.report strong { color: var(--text-primary); }
summary { color: var(--brand-500); cursor: pointer; padding: 6px 0; }
details { max-height: 240px; overflow-y: auto; }
</style>
