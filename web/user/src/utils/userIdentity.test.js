import test from 'node:test'
import assert from 'node:assert/strict'

import { getUserDisplayName } from './userIdentity.js'

test('prefers the user display name', () => {
  assert.equal(getUserDisplayName({ username: 'wonder6294', display_name: 'Wonder Land' }), 'Wonder Land')
})

test('falls back to username for a missing or blank display name', () => {
  assert.equal(getUserDisplayName({ username: 'admin' }), 'admin')
  assert.equal(getUserDisplayName({ username: 'admin', display_name: '   ' }), 'admin')
})
