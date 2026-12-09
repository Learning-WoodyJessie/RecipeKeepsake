// The Try again decision after a failed save: the same recording is sent again while the
// server does not have it, in any capture mode, and a saved one is never sent twice.
// The pure decision is tested directly, and the page's own startRecording and Try again
// handler are executed too (sliced from the page source, browser faked) — the lifecycle
// around them is where the last duplicate-send regression hid.
// Run with: node --experimental-strip-types --test tests/retry-recording.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { retryAction } from '../lib/retryRecording.ts'
import { newClientRequestId } from '../lib/captureJobs.ts'

const root = path.dirname(fileURLToPath(import.meta.url))
const capture = readFileSync(path.join(root, '../app/(app)/capture/page.tsx'), 'utf8')

// A JSX-free slice of the page's own source as a callable, with the TypeScript
// annotations stripped (the way recording-health.test.mjs runs lib code) and the free
// identifiers bound to the given fakes.
function pageCode(from, to, fakes) {
  const at = capture.indexOf(from)
  const src = capture.slice(at, capture.indexOf(to, at))
    .replace(/\(blob: Blob\)/g, '(blob)')
    .replace(/\): Promise<boolean> \{/g, ') {')
    .replace(/ as Error/g, '')
    .replace(/catch \(e: unknown\)/g, 'catch (e)')
  return new Function(...Object.keys(fakes), `return ${src}`)(...Object.values(fakes))
}

// The page's own Try again click handler, run against fakes the same way.
function pressTryAgain(fakes) {
  const at = capture.indexOf('// Try again resends the recording')
  const body = capture.slice(capture.indexOf('const blob = blobRef.current', at), capture.indexOf('}} style', at))
  return new Function(...Object.keys(fakes), body)(...Object.values(fakes))
}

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

test('after a saved take, a new take that cannot start leaves Try again sending nothing', async () => {
  // The state a saved take leaves behind once Back returns to the start screen: the
  // server has the recording, and its blob is still on the page.
  const blobRef = { current: new Blob(['the saved take']) }
  const savedRef = { current: true }
  const uploadIdRef = { current: null }
  let stage = 'idle'
  const startRecording = pageCode('async function startRecording', 'function stopRecording', {
    setError: () => {},
    setStage: (s) => { stage = s },
    uploadIdRef, savedRef, blobRef,
    navigator: { userAgent: 'node-test', mediaDevices: { getUserMedia: async () => null } },
  })

  await startRecording()                        // the microphone refuses
  assert.equal(stage, 'error')

  let clickStage = null
  const sent = []
  pressTryAgain({
    blobRef, savedRef, retryAction,
    setError: () => {},
    setStage: (s) => { clickStage = s },
    sendForSave: (recording) => { sent.push(recording) },
  })

  assert.equal(clickStage, 'idle')              // the start screen, not a resend
  assert.equal(sent.length, 0)                  // the saved recording is never sent again
})

test('failed background uploads resend the same recording under the same key on every Try again', async () => {
  const blob = new Blob(['the recording'], { type: 'audio/webm' })
  const blobRef = { current: blob }
  const savedRef = { current: false }
  const uploadIdRef = { current: null }
  const extRef = { current: '.webm' }
  let stage = null
  const uploads = []
  const api = {
    captureJobs: { create: async (form) => {
      uploads.push({ audio: form.get('audio'), key: form.get('client_request_id') })
      throw new Error('network down')
    } },
    capture: { process: async () => { throw new Error('a background retry must not run the original flow') } },
  }
  const tryBackgroundCapture = pageCode('async function tryBackgroundCapture', 'async function processAudio', {
    captureJobsEnabled: async () => true,
    api, uploadIdRef, savedRef, extRef,
    language: 'auto', narrator: '',
    setError: () => {}, setStage: (s) => { stage = s }, setBgJobId: () => {},
    newClientRequestId,
  })
  const processAudio = pageCode('async function processAudio', 'async function saveAudioDirect', {
    tryBackgroundCapture,
  })

  await processAudio(blob)                      // the first attempt fails
  assert.equal(stage, 'error')

  const press = () => {
    let sent
    pressTryAgain({
      blobRef, savedRef, retryAction,
      setError: () => {},
      setStage: (s) => { stage = s },
      sendForSave: (b) => { sent = processAudio(b) },
    })
    return sent
  }
  await press()                                 // Try again: the same upload, the same key
  await press()                                 // pressed twice: still the same key

  assert.equal(uploads.length, 3)
  assert.equal(stage, 'error')
  for (const u of uploads) assert.ok(typeof u.key === 'string' && u.key.length > 0, 'every upload carries a request id')
  assert.equal(new Set(uploads.map((u) => u.key)).size, 1, 'the same idempotency key every time')
  const bytes = await Promise.all(uploads.map((u) => u.audio.arrayBuffer()))
  for (const buf of bytes.slice(1)) assert.ok(Buffer.from(bytes[0]).equals(Buffer.from(buf)), 'the same recording bytes every time')
})
