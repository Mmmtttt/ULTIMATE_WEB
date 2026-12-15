import request from './request'

export const semanticApi = {
  // 语义检索状态：平台是否支持、索引是否建好、向量模型是否可用
  getStatus() {
    return request.get('/v1/semantic-search/status')
  },

  // 重建语义索引（桌面端可用；首次带向量构建可能需要下载模型）
  rebuild(buildEmbeddings = true) {
    return request.post('/v1/semantic-search/rebuild', { build_embeddings: Boolean(buildEmbeddings) })
  },

  // 直接查询语义索引（调试/命中来源用）
  search(params = {}) {
    return request.get('/v1/semantic-search/search', { params })
  },

  // ---------- 识图补全（VLM 生成 vibe / catalog / tags 草稿） ----------
  getVisionStatus() {
    return request.get('/v1/semantic-search/vision/status')
  },

  getVisionProviders() {
    return request.get('/v1/semantic-search/vision/providers')
  },

  listVisionProfiles() {
    return request.get('/v1/semantic-search/vision/profiles')
  },

  saveVisionProfile(payload = {}) {
    return request.post('/v1/semantic-search/vision/profiles', payload)
  },

  activateVisionProfile(profileId) {
    return request.post(`/v1/semantic-search/vision/profiles/${profileId}/activate`)
  },

  deleteVisionProfile(profileId) {
    return request.delete(`/v1/semantic-search/vision/profiles/${profileId}`)
  },

  // 用已保存（或刚填的）Key 拉取服务商模型列表
  fetchVisionModels(payload = {}) {
    return request.post('/v1/semantic-search/vision/models', payload)
  },

  // 批量补全：对缺梗概/速览的漫画排队跑识图
  listVisionMissing(onlyMissing = true) {
    return request.get('/v1/semantic-search/vision/missing', { params: { only_missing: onlyMissing ? 1 : 0 } })
  },

  startVisionBatch(payload = {}) {
    return request.post('/v1/semantic-search/vision/batch', payload)
  },

  getVisionBatch() {
    return request.get('/v1/semantic-search/vision/batch')
  },

  stopVisionBatch() {
    return request.post('/v1/semantic-search/vision/batch/stop')
  },

  listDrafts() {
    return request.get('/v1/semantic-search/vision/drafts')
  },

  getDraft(comicId) {
    return request.get('/v1/semantic-search/vision/drafts', { params: { comic_id: comicId } })
  },

  listVisionFailures() {
    return request.get('/v1/semantic-search/vision/failures')
  },

  clearVisionFailure(comicId) {
    return request.delete(`/v1/semantic-search/vision/failures/${comicId}`)
  },

  clearVisionFailuresBatch(comicIds = []) {
    return request.post(
      '/v1/semantic-search/vision/failures/clear-selected',
      { comic_ids: comicIds },
      { timeout: 60000 },
    )
  },

  createDraft(comicId) {
    return request.post('/v1/semantic-search/vision/drafts', { comic_id: comicId })
  },

  applyDraft(comicId, accept = {}) {
    return request.post(`/v1/semantic-search/vision/drafts/${comicId}/apply`, accept)
  },

  applyDraftsBatch(items = []) {
    return request.post('/v1/semantic-search/vision/apply-selected', { items }, { timeout: 180000 })
  },

  clearDraftsBatch(comicIds = []) {
    return request.post('/v1/semantic-search/vision/clear-selected', { comic_ids: comicIds }, { timeout: 60000 })
  },

  deleteDraft(comicId) {
    return request.delete(`/v1/semantic-search/vision/drafts/${comicId}`)
  }
}

export default semanticApi
