import { uiStateApi } from '@/api'
import { buildSmartListScope } from './smartListScope'

export { buildSmartListScope } from './smartListScope'

export async function loadSmartLists(spaceMode, clientId) {
  const response = await uiStateApi.get(buildSmartListScope(spaceMode), clientId)
  const items = response?.data?.state?.items
  return Array.isArray(items) ? items : []
}

export async function saveSmartList(spaceMode, clientId, item) {
  const scope = buildSmartListScope(spaceMode)
  const items = await loadSmartLists(spaceMode, clientId)
  const normalizedItem = {
    ...item,
    id: String(item?.id || '').trim() || createSmartListId(),
    name: String(item?.name || '').trim(),
    createdAt: item?.createdAt || new Date().toISOString(),
  }
  if (!normalizedItem.name) throw new Error('智能清单名称不能为空')
  const nextItems = [...items, normalizedItem]
  await uiStateApi.save(scope, { version: 1, items: nextItems }, clientId)
  return normalizedItem
}

export async function deleteSmartList(spaceMode, clientId, smartListId) {
  const scope = buildSmartListScope(spaceMode)
  const items = await loadSmartLists(spaceMode, clientId)
  const nextItems = items.filter((item) => String(item?.id) !== String(smartListId))
  await uiStateApi.save(scope, { version: 1, items: nextItems }, clientId)
  return nextItems
}

function createSmartListId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `smart-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}
