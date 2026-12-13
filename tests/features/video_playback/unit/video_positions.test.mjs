import assert from 'node:assert/strict'
import test, { after } from 'node:test'
import { createRequire } from 'node:module'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from '../../../../comic_frontend/node_modules/vite/dist/node/index.js'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../')
const require = createRequire(resolve(root, 'comic_frontend/package.json'))
const { ref } = require('vue')
const vite = await createServer({
  root: resolve(root, 'comic_frontend'),
  cacheDir: resolve(root, 'tests/.runtime/video-positions-vite'),
  optimizeDeps: { noDiscovery: true, include: [] },
  configFile: false,
  appType: 'custom',
  logLevel: 'silent',
  resolve: { alias: { '@': resolve(root, 'comic_frontend/src') } },
  server: { middlewareMode: true, hmr: false, watch: null }
})
const { useVideoPositions } = await vite.ssrLoadModule('/src/composables/useVideoPositions.js')
after(() => vite.close())

function makePositions({ apiOverrides = {}, contentId = 'VID-1' } = {}) {
  const calls = []
  const player = { currentTime: 0, duration: 120, paused: true, ended: false }
  const api = {
    positions(params) {
      calls.push({ method: 'GET', payload: params })
      return Promise.resolve({ code: 200, data: { items: [] } })
    },
    savePosition(payload) {
      calls.push({ method: 'POST', payload: { ...payload } })
      return Promise.resolve({ code: 200, data: payload })
    },
    removePosition(payload) {
      calls.push({ method: 'DELETE', payload: { ...payload } })
      return Promise.resolve({ code: 200, data: { ok: true } })
    },
    ...apiOverrides
  }
  const state = useVideoPositions({
    api,
    contentId,
    source: 'local',
    player,
    part: 0,
    onSuccess() {},
    onFailure() {}
  })
  return { state, calls, player }
}

test('reuses the first positions request while route playback asks for history', async (t) => {
  const pending = []
  const calls = []
  const { state } = makePositions({
    apiOverrides: {
      positions: (params) => {
        calls.push({ method: 'GET', payload: params })
        return new Promise((resolveRequest) => pending.push(resolveRequest))
      }
    }
  })
  t.after(() => state.dispose({ flush: false }))

  assert.equal(calls.length, 2)
  const sharedLoad = state.load()
  assert.equal(calls.length, 2)
  pending[0]({ code: 200, data: { items: [] } })
  pending[1]({ code: 200, data: { items: [] } })
  await sharedLoad
  await state.load()
  assert.equal(calls.length, 2)
})

test('preserves a finished non-final episode with its valid duration', async (t) => {
  const { state, calls, player } = makePositions()
  t.after(() => state.dispose({ flush: false }))
  await state.load()

  state.activatePart(0)
  state.markPlaying(0)
  player.paused = false
  player.currentTime = 119.9
  player.ended = true
  player.paused = true
  await state.onEnded({ preserveCurrent: true })
  const endedSegment = calls.find((call) => call.method === 'POST')?.payload
  assert.equal(endedSegment.part, 0)
  assert.equal(endedSegment.position, 119.9)
  assert.equal(endedSegment.total, 120)

  player.duration = 86
  player.currentTime = 0
  player.ended = false
  player.paused = false
  state.activatePart(1)
  state.markPlaying(1)
  await state.reportProgress()
  const resume = calls.filter((call) => call.method === 'POST').at(-1)?.payload
  assert.equal(resume.part, 1)
  assert.equal(resume.position, 0)
  assert.equal(resume.total, 86)
})

test('restarting a completed segment saves progress again, but an unplayed source does not', async (t) => {
  const { state, calls, player } = makePositions()
  t.after(() => state.dispose({ flush: false }))
  await state.load()

  state.activatePart(0)
  await state.flushProgress()
  assert.equal(calls.some((call) => call.method === 'POST'), false)

  player.paused = false
  state.markPlaying(0)
  player.currentTime = 120
  player.ended = true
  player.paused = true
  await state.onEnded()
  assert.equal(calls.find(call => call.method === 'DELETE').payload.completed, true)
  player.ended = false
  player.paused = false
  player.currentTime = 3
  state.markPlaying(0)
  await state.reportProgress()

  const saves = calls.filter((call) => call.method === 'POST')
  assert.equal(saves.length, 1)
  assert.equal(saves[0].payload.position, 3)
})

test('flushes the last played position on exit and rounds bookmark seconds down', async (t) => {
  const { state, calls, player } = makePositions()
  await state.load()

  player.paused = false
  state.markPlaying(0)
  player.paused = true
  player.currentTime = 17.6
  await state.dispose()
  t.after(() => state.dispose({ flush: false }))
  const resume = calls.find((call) => call.method === 'POST')?.payload
  assert.equal(resume.position, 17.6)

  const bookmarkState = makePositions()
  t.after(() => bookmarkState.state.dispose({ flush: false }))
  await bookmarkState.state.load()
  bookmarkState.player.currentTime = 44.9
  await bookmarkState.state.addBookmark('test point')
  const bookmark = bookmarkState.calls.find((call) => call.method === 'POST')?.payload
  assert.equal(bookmark.position, 44)
})

test('does not show success when a bookmark save returns a non-200 code', async (t) => {
  let successCount = 0
  let failureCount = 0
  const player = { currentTime: 3.8, duration: 60, paused: true, ended: false }
  const state = useVideoPositions({
    api: {
      positions: async () => ({ code: 200, data: { items: [] } }),
      savePosition: async () => ({ code: 500 }),
      removePosition: async () => ({ code: 200 })
    },
    contentId: 'VID-2', source: 'local', player, part: 0,
    onSuccess() { successCount += 1 },
    onFailure() { failureCount += 1 }
  })
  t.after(() => state.dispose({ flush: false }))
  await state.addBookmark('not saved')
  assert.equal(successCount, 0)
  assert.equal(failureCount, 1)
})

test('flushes with the content identity captured at the real playing event', async (t) => {
  const contentId = ref('OLD-VIDEO')
  const calls = []
  const player = { currentTime: 0, duration: 120, paused: true, ended: false }
  const state = useVideoPositions({
    api: {
      positions: async () => ({ code: 200, data: { items: [] } }),
      savePosition: async (payload) => {
        calls.push({ method: 'POST', payload: { ...payload } })
        return { code: 200, data: { item: payload } }
      },
      removePosition: async () => ({ code: 200 })
    },
    contentId,
    source: 'local',
    player,
    part: 0,
    onSuccess() {},
    onFailure() {}
  })
  t.after(() => state.dispose({ flush: false }))

  state.markPlaying(0)
  contentId.value = 'NEXT-VIDEO'
  player.currentTime = 22
  player.paused = true
  await state.flushProgress()
  assert.equal(calls.find((call) => call.method === 'POST')?.payload.content_id, 'OLD-VIDEO')
})

test('disabled third-party detail skips all history reads and writes', async (t) => {
  const calls = []
  const player = { currentTime: 10, duration: 60, paused: false, ended: false }
  const state = useVideoPositions({
    api: {
      positions: async (payload) => {
        calls.push({ method: 'GET', payload })
        return { code: 200, data: { items: [] } }
      },
      savePosition: async (payload) => {
        calls.push({ method: 'POST', payload })
        return { code: 200 }
      },
      removePosition: async (payload) => {
        calls.push({ method: 'DELETE', payload })
        return { code: 200 }
      }
    },
    contentId: 'THIRD-PARTY',
    source: 'preview',
    enabled: false,
    player,
    part: 0,
    onSuccess() {},
    onFailure() {}
  })
  t.after(() => state.dispose({ flush: false }))

  await state.load()
  state.markPlaying(0)
  await state.reportProgress(true)
  await state.addBookmark('not tracked')
  await state.onEnded()
  assert.equal(calls.length, 0)
})
