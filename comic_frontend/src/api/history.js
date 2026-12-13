import request from './request'

export const historyApi = {
  positions(params = {}) {
    return request.get('/v1/history/positions', { params })
  },

  savePosition(payload) {
    return request.post('/v1/history/positions', payload)
  },

  removePosition(payload) {
    return request.delete('/v1/history/positions', { data: payload })
  },

  list(contentType = 'comic') {
    return request.get('/v1/history/list', { params: { content_type: contentType } })
  },

  recordVisit({ contentType, contentId, id, source = 'local' }) {
    return request.post('/v1/history/visit', {
      content_type: contentType,
      content_id: contentId || id,
      source
    })
  }
}

export default historyApi
