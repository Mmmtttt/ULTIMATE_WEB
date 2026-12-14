import { ref, shallowRef, watch } from 'vue'
import { showFailToast } from 'vant'
import request from '@/api/request'

// List/tag summaries omit history and some relations. Match by source as well as ID.
export function useRuleMatches(mode) {
  const rules = ref({})
  const draftRules = ref({})
  const keys = shallowRef(null)
  watch([mode, rules], async ([type, applied], old, onCleanup) => {
    if (!Object.keys(applied).length) {
      keys.value = null
      return
    }
    let stale = false
    onCleanup(() => { stale = true })
    keys.value = new Set()
    try {
      const { data } = await request.post('/v1/ui-state/matching-ids', { mode: type, rules: applied })
      if (!stale) keys.value = new Set(Object.entries(data).flatMap(([source, ids]) => ids.map(id => source + ':' + id)))
    } catch {
      if (!stale) showFailToast('筛选失败，请重新应用筛选')
    }
  }, { flush: 'sync' })
  function matchesRules(item) {
    const source = ['preview', 'recommendation'].includes(item.source) ? 'preview' : 'local'
    return !keys.value || keys.value.has(source + ':' + item.id)
  }
  return { rules, draftRules, matchesRules }
}
