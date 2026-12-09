// The Try again decision after a failed save: the same recording is sent again while the
// server does not have it, in any capture mode, and a saved one is never sent twice.
// Kept as a plain function so it can be tested without a browser.
// Run with: node --experimental-strip-types --test tests/retry-recording.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { retryAction } from '../lib/retryRecording.ts'

test('a failed save in Their voice mode resends the recording', () => {
  assert.equal(retryAction({ hasRecording: true, saved: false }), 'resend')
})

test('a failed save in Their recipe mode with background capture off resends the recording', () => {
  // The decision is mode-agnostic on purpose: whatever the save that failed was, an
  // unsaved recording is worth another try.
  assert.equal(retryAction({ hasRecording: true, saved: false }), 'resend')
})

test('a recording the server already has is never sent a second time', () => {
  assert.equal(retryAction({ hasRecording: true, saved: true }), 'start-over')
})

test('with nothing recorded, Try again starts over instead of crashing', () => {
  assert.equal(retryAction({ hasRecording: false, saved: false }), 'start-over')
  assert.equal(retryAction({ hasRecording: false, saved: true }), 'start-over')
})

test('pressing Try again again decides the same while the save keeps failing', () => {
  const state = { hasRecording: true, saved: false }
  assert.equal(retryAction(state), 'resend')
  assert.equal(retryAction(state), 'resend')   // same key: the page keeps the upload id across retries
})
