import { ref } from 'vue'
import request from './request'

export const comicBookmarkRevision = ref(0)

async function mutatePosition(payload, operation) {
  const result = await operation
  if (result.code === 200 && payload.kind === 'bookmark' && payload.content_type === 'comic') {
    comicBookmarkRevision.value++
  }
  return result
}

export const historyApi = {
  bookmarkWall(query, signal) {
    return request.post('/v1/history/bookmark-wall', query, { signal })
  },

  positions(params = {}) {
    return request.get('/v1/history/positions', { params })
  },

  savePosition(payload) {
    return mutatePosition(payload, request.post('/v1/history/positions', payload))
  },

  removePosition(payload) {
    return mutatePosition(payload, request.delete('/v1/history/positions', { data: payload }))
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
