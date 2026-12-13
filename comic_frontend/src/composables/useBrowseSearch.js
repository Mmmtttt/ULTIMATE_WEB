import { onBeforeUnmount, ref } from 'vue'

// Programmatic restoration must not schedule a search or replace newer user input.
export function useBrowseSearch({ resetPage, refresh, persist }) {
  const searchKeyword = ref('')
  let revision = 0
  let restoring = false
  let timer

  function beginRestore() {
    clearTimeout(timer)
    restoring = true
    const initial = ++revision
    return {
      restoreKeyword(keyword) {
        if (initial !== revision) return false
        searchKeyword.value = String(keyword || '').trim()
        return true
      },
      async loadRestored(force) {
        // The initial list query already includes any edits made while awaiting UI state.
        restoring = false
        const current = revision
        await refresh(force, { includeAvailableAuthors: true })
        if (initial !== current && current === revision) await persist()
      }
    }
  }

  function updateSearch(keyword) {
    const current = ++revision
    searchKeyword.value = keyword
    resetPage()
    clearTimeout(timer)
    if (restoring) return
    timer = setTimeout(async () => {
      try {
        await refresh()
        if (current === revision) await persist()
      } catch {
        // The library stores report request failures.
      }
    }, 260)
  }

  onBeforeUnmount(() => {
    revision++
    clearTimeout(timer)
  })
  return { searchKeyword, beginRestore, updateSearch }
}
