const SMART_LIST_SCOPE_PREFIX = 'smart_lists'

export function buildSmartListScope(spaceMode = 'private') {
  const normalizedMode = String(spaceMode || '').trim().toLowerCase() === 'normal'
    ? 'normal'
    : 'private'
  return `${SMART_LIST_SCOPE_PREFIX}_${normalizedMode}`
}
