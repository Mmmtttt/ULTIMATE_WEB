import assert from 'node:assert/strict'
import test from 'node:test'
import { buildSmartListScope } from '../../../../comic_frontend/src/utils/smartListScope.js'

test('smart list state uses separate scopes for normal and private spaces', () => {
  assert.equal(buildSmartListScope('normal'), 'smart_lists_normal')
  assert.equal(buildSmartListScope('private'), 'smart_lists_private')
  assert.notEqual(buildSmartListScope('normal'), buildSmartListScope('private'))
})

test('unknown space mode is isolated into the private scope', () => {
  assert.equal(buildSmartListScope(''), 'smart_lists_private')
  assert.equal(buildSmartListScope('unexpected'), 'smart_lists_private')
})
