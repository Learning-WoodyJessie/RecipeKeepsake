// Capture a Memory page — aligned to Echoes of Home product mockup.
// Two-column: main (hero label, narrator chips, record card, OR, upload rows, privacy)
// Right: Tips for a great memory panel.

'use client'

import { useState, useRef, useEffect, Suspense } from 'react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import NarratorChip from '@/components/NarratorChip'
import ReviewWizard from '@/components/ReviewWizard'
import SingleScreenReview from '@/components/SingleScreenReview'
import { api } from '@/lib/api'
import { looksSilent, averageKbps } from '@/lib/recordingHealth'
import BackgroundCaptureStatus from '@/components/BackgroundCaptureStatus'
import { newClientRequestId } from '@/lib/captureJobs'
import { retryAction } from '@/lib/retryRecording'
import { captureJobsEnabled } from '@/lib/useCaptureJobs'
import { exampleFor } from '@/lib/memoryExamples'

type Stage = 'idle' | 'recording' | 'processing' | 'preview' | 'review' | 'direct-review' | 'background' | 'error'

const TIPS_RECIPE = [
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z"/><path d="M19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8"/></svg>,
    title: 'Ask what makes the recipe special',
    desc: 'Capture the stories behind the dish.',
  },
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20.84 4.61a5.5 5.5 0 00-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 00-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 000-7.78z"/></svg>,
    title: 'Ask for their tips and secrets',
    desc: 'Those little details make it priceless.',
  },
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>,
    title: 'Let them talk naturally',
    desc: 'The more they share, the better!',
  },
]

const TIPS_AUDIO = [
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>,
    title: 'Just press record',
    desc: 'You can add a title and details after. Just capture the moment.',
  },
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z"/><path d="M19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8"/></svg>,
    title: 'Find a quiet moment',
    desc: 'A still room brings out the beauty in the voice.',
  },
  {
    icon: <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 12v8a2 2 0 002 2h12a2 2 0 002-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/></svg>,
    title: 'Share it after saving',
    desc: 'One tap to send via WhatsApp to the whole family.',
  },
]

const MEMORY_TYPES = [
  { value: 'song',    label: 'Song',    emoji: '🎵' },
  { value: 'story',   label: 'Story',   emoji: '📖' },
  { value: 'fable',   label: 'Fable',   emoji: '✨' },
  { value: 'wisdom',  label: 'Wisdom',  emoji: '🙏' },
  { value: 'poem',    label: 'Poem',    emoji: '🖊️' },
  { value: 'other',   label: 'Other',   emoji: '•' },
] as const

function TipsPanel({ mode }: { mode: 'ai' | 'direct' }) {
  const tips = mode === 'direct' ? TIPS_AUDIO : TIPS_RECIPE
  return (
    <aside>
      <div style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 18, padding: '1.35rem 1.25rem', boxShadow: '0 4px 16px rgba(45,27,14,0.05)' }}>
        <h3 style={{ fontFamily: 'var(--serif)', fontWeight: 700, fontSize: '1rem', color: 'var(--text)', marginBottom: '1.15rem', display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
          <span aria-hidden>💡</span> {mode === 'direct' ? 'Tips for a great recording' : 'Tips for a great memory'}
        </h3>
        {tips.map((tip) => (
          <div key={tip.title} style={{ display: 'flex', gap: '0.75rem', marginBottom: '1.1rem' }}>
            {/* Flat, no circle — informational only, not an action like the
                Record/Upload CTAs, so it shouldn't borrow their affordance. */}
            <div style={{ width: 38, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--text2)', flexShrink: 0 }}>
              {tip.icon}
            </div>
            <div>
              <p style={{ fontWeight: 700, fontSize: '0.85rem', color: 'var(--text)', marginBottom: 3 }}>{tip.title}</p>
              <p style={{ fontSize: '0.78rem', color: 'var(--muted)', lineHeight: 1.5 }}>{tip.desc}</p>
            </div>
          </div>
        ))}
      </div>
    </aside>
  )
}

// Waveform decoration (static, decorative — used at idle, before recording starts)
function WaveformDecoration() {
  const bars = [3, 5, 8, 6, 10, 7, 4, 9, 6, 8, 5, 7, 10, 6, 4, 8, 5, 9, 6, 7, 4, 6, 9, 7, 5]
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 2, height: 28, opacity: 0.45 }}>
      {bars.map((h, i) => (
        <div key={i} style={{ width: 2.5, height: h * 2.5, borderRadius: 2, background: 'var(--border2)' }} />
      ))}
    </div>
  )
}

// Live, audio-reactive waveform — real mic amplitude via Web Audio API,
// not decoration. Used only while actually recording.
function LiveWaveform({ levels }: { levels: number[] }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 2, height: 28 }}>
      {levels.map((h, i) => (
        <div
          key={i}
          style={{
            width: 2.5,
            height: Math.max(3, h * 28),
            borderRadius: 2,
            background: '#DC2626',
            transition: 'height 0.08s ease',
          }}
        />
      ))}
    </div>
  )
}

function pickMimeType(): { mimeType: string; ext: string } {
  const candidates = [
    { mimeType: 'audio/webm;codecs=opus', ext: '.webm' },
    { mimeType: 'audio/webm', ext: '.webm' },
    { mimeType: 'audio/ogg;codecs=opus', ext: '.ogg' },
    { mimeType: 'audio/mp4', ext: '.mp4' },
  ]
  const supported = candidates.find(c => MediaRecorder.isTypeSupported(c.mimeType))
  return supported ?? { mimeType: '', ext: '.webm' }
}

function CapturePageInner() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const [mode, setMode] = useState<'ai' | 'direct'>('ai')
  const [stage, setStage] = useState<Stage>('idle')
  // Deep-linked from "Our People" (e.g. /capture?narrator=Grandma) so adding
  // someone there flows straight into recording for them, no re-selecting
  // the chip you just effectively chose by clicking "Record a memory".
  useEffect(() => {
    if (searchParams.get('mode') === 'direct') setMode('direct')
  }, [searchParams])
  const [narrator, setNarrator] = useState(searchParams.get('narrator') ?? '')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [memoryType, setMemoryType] = useState<string>('song')
  const language = 'auto'
  const [duration, setDuration] = useState(0)
  const [draft, setDraft] = useState<any>(null)
  const [audioFile, setAudioFile] = useState<File | null>(null)
  const [directReview, setDirectReview] = useState<{ token: string; transcriptRaw: string; transcriptEnglish: string } | null>(null)
  const [error, setError] = useState('')
  const [levels, setLevels] = useState<number[]>(Array(20).fill(0.1))
  const mrRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const extRef = useRef<string>('.webm')
  const audioCtxRef = useRef<AudioContext | null>(null)
  const analyserStreamRef = useRef<MediaStream | null>(null)
  const rafRef = useRef<number | null>(null)
  const blobRef = useRef<Blob | null>(null)
  // Background capture: the id of the job being watched, and the idempotency key for the upload in flight
  // (kept across retries so a lost response can never create, or charge for, a second job).
  const [bgJobId, setBgJobId] = useState<string | null>(null)
  const uploadIdRef = useRef<string | null>(null)
  // Whether the server already has the recording in blobRef (a saved memory, an uploaded
  // job, or a draft in review). A saved recording is never sent again: that would
  // duplicate it. The flag is only ever reset together with the blob it describes.
  const savedRef = useRef(false)
  const previewUrlRef = useRef<string | null>(null)
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)
  const audioPreviewRef = useRef<HTMLAudioElement | null>(null)
  const [previewPlaying, setPreviewPlaying] = useState(false)
  const [micLabel, setMicLabel] = useState('')
  const [silentTake, setSilentTake] = useState(false)

  const fmt = (s: number) => `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`

  function startLevelMeter(stream: MediaStream) {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
    const ctx = new AudioCtx()
    audioCtxRef.current = ctx
    // Clone the stream so the AudioContext analyser doesn't share tracks with
    // MediaRecorder. On Android/Windows Chrome, createMediaStreamSource on a
    // shared stream causes MediaRecorder to capture empty audio frames.
    const analyserStream = stream.clone()
    analyserStreamRef.current = analyserStream
    const source = ctx.createMediaStreamSource(analyserStream)
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 64
    source.connect(analyser)
    const data = new Uint8Array(analyser.frequencyBinCount)
    const barCount = 20
    const tick = () => {
      analyser.getByteFrequencyData(data)
      const step = Math.floor(data.length / barCount)
      const bars = Array.from({ length: barCount }, (_, i) => {
        const v = data[i * step] ?? 0
        return Math.max(0.06, v / 255)
      })
      setLevels(bars)
      rafRef.current = requestAnimationFrame(tick)
    }
    tick()
  }

  function stopLevelMeter(): Promise<void> {
    if (rafRef.current) cancelAnimationFrame(rafRef.current)
    rafRef.current = null
    // Await the close so iOS releases the audio session lock before the next
    // audio element (on the memory detail page) tries to acquire it.
    const closePromise = audioCtxRef.current?.close().catch(() => {}) ?? Promise.resolve()
    audioCtxRef.current = null
    analyserStreamRef.current?.getTracks().forEach(t => t.stop())
    analyserStreamRef.current = null
    setLevels(Array(20).fill(0.1))
    return closePromise
  }

  // Safety net if the user navigates away mid-recording or mid-preview.
  // Stops all mic tracks and awaits AudioContext.close() so iOS releases the
  // audio session lock before the next page's <audio> element tries to acquire it.
  useEffect(() => {
    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current)
      streamRef.current?.getTracks().forEach(t => t.stop())
      streamRef.current = null
      audioCtxRef.current?.close().catch(() => {})
      audioCtxRef.current = null
      analyserStreamRef.current?.getTracks().forEach(t => t.stop())
      analyserStreamRef.current = null
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
    }
  }, [])

  async function startRecording() {
    try {
      setError('')
      uploadIdRef.current = null
      // A new take replaces the old one wholesale, saved or not, so Try again can never
      // send the previous recording a second time.
      blobRef.current = null
      savedRef.current = false
      const ua = navigator.userAgent
      const isAndroid = /android/i.test(ua)
      const isIOS = /iphone|ipad|ipod/i.test(ua)
      console.log('[capture] ua=%s android=%s ios=%s', ua, isAndroid, isIOS)

      const stream = await navigator.mediaDevices.getUserMedia({ audio: true }).catch(() => null)
      if (!stream) { setError('Microphone access denied. Please allow microphone access and try again.'); setStage('error'); return }
      streamRef.current = stream

      const track = stream.getAudioTracks()[0]
      console.log('[capture] track label=%s settings=%o', track?.label, track?.getSettings())
      setMicLabel(track?.label ?? '')
      setSilentTake(false)

      const { mimeType, ext } = pickMimeType()
      extRef.current = ext
      console.log('[capture] start mime=%s ext=%s tracks=%d', mimeType, ext, stream.getAudioTracks().length)
      const mr = new MediaRecorder(stream, {
        ...(mimeType ? { mimeType } : {}),
        audioBitsPerSecond: 32000,
      })
      mrRef.current = mr
      chunksRef.current = []

      // AudioContext analyser causes clicking/empty audio on Android — skip it there.
      // The live waveform shows static bars instead; recording quality is unaffected.
      if (!isAndroid) startLevelMeter(stream)

      const recStart = Date.now()
      mr.ondataavailable = e => {
        const elapsed = ((Date.now() - recStart) / 1000).toFixed(1)
        console.log('[capture] chunk t=%ss size=%d cumulative=%d', elapsed, e.data.size,
          chunksRef.current.reduce((s, c) => s + c.size, 0) + e.data.size)
        if (e.data.size > 0) chunksRef.current.push(e.data)
      }
      mr.onerror = (e) => {
        console.error('[capture] MediaRecorder error', e)
      }
      mr.onstop = () => {
        const durationSec = (Date.now() - recStart) / 1000
        const totalBytes = chunksRef.current.reduce((s, c) => s + c.size, 0)
        const blob = new Blob(chunksRef.current, { type: mr.mimeType })
        const kbps = averageKbps(totalBytes, durationSec).toFixed(1)
        console.log(`[capture] stop duration=${durationSec.toFixed(1)}s chunks=${chunksRef.current.length} totalBytes=${totalBytes} blobSize=${blob.size} blobType=${blob.type} kbps=${kbps}`)
        setSilentTake(looksSilent(totalBytes, durationSec))
        if (blob.size < 1000) {
          console.warn('[capture] blob suspiciously small, likely empty audio (android AudioContext interference?)')
        }
        stream.getTracks().forEach(t => t.stop())
        streamRef.current = null
        stopLevelMeter()
        blobRef.current = blob
        const url = URL.createObjectURL(blob)
        if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
        previewUrlRef.current = url
        setPreviewUrl(url)
        setStage('preview')
      }
      mr.start()
      console.log('[capture] MediaRecorder started state=%s', mr.state)
      setStage('recording')
      setDuration(0)
      timerRef.current = setInterval(() => setDuration(d => d + 1), 1000)
    } catch (e: unknown) {
      console.error('[capture] startRecording failed', e)
      setError((e as Error).message || 'Could not start recording. Please try again.')
      setStage('error')
    }
  }

  function stopRecording() {
    if (timerRef.current) clearInterval(timerRef.current)
    mrRef.current?.stop()
    // stage transitions to 'preview' inside mr.onstop once the blob is ready
  }

  // The save a recording is waiting for: "Their voice" saves a memory directly,
  // "Their recipe" runs the AI pipeline (background capture when it is switched on).
  function sendForSave(blob: Blob) {
    if (mode === 'direct') saveAudioDirect(blob)
    else processAudio(blob)
  }

  function confirmRecording() {
    const blob = blobRef.current
    if (!blob) return
    if (previewUrlRef.current) { URL.revokeObjectURL(previewUrlRef.current); previewUrlRef.current = null }
    setPreviewUrl(null)
    setStage('processing')
    sendForSave(blob)
  }

  function discardRecording() {
    if (audioPreviewRef.current) { audioPreviewRef.current.pause(); audioPreviewRef.current.src = '' }
    setPreviewPlaying(false)
    if (previewUrlRef.current) { URL.revokeObjectURL(previewUrlRef.current); previewUrlRef.current = null }
    setPreviewUrl(null)
    blobRef.current = null
    uploadIdRef.current = null
    savedRef.current = false
    setDuration(0)
    setStage('idle')
  }

  // Background capture, for users it is switched on for: upload once, then let the server work while
  // the user does something else. Returns false (and touches nothing) when it is not switched on,
  // so the original flow below runs exactly as before.
  async function tryBackgroundCapture(blob: Blob): Promise<boolean> {
    if (!(await captureJobsEnabled())) return false
    uploadIdRef.current ??= newClientRequestId()
    const form = new FormData()
    form.append('audio', blob, `recording${extRef.current}`)
    form.append('language', language)
    form.append('client_request_id', uploadIdRef.current)
    if (narrator) form.append('narrator', narrator)
    try {
      const job = await api.captureJobs.create(form)
      uploadIdRef.current = null
      savedRef.current = true
      setBgJobId(job.id)
      setStage('background')
    } catch (e: unknown) {
      setError((e as Error).message)
      setStage('error')        // blobRef and uploadIdRef are kept, so "Try again" resends the same recording
    }
    return true
  }

  async function processAudio(blob: Blob) {
    if (await tryBackgroundCapture(blob)) return
    const ext = blob.type.includes('mp4') ? 'mp4' : 'webm'
    const form = new FormData()
    const filename = `recording${extRef.current}`
    form.append('audio', blob, filename)
    form.append('language', language)
    if (narrator) form.append('narrator', narrator)
    try {
      const result = await api.capture.process(form)
      savedRef.current = true
      setAudioFile(new File([blob], filename, { type: blob.type }))
      setDraft(result)
      setStage('review')
    } catch (e: unknown) { setError((e as Error).message); setStage('error') }
  }

  async function saveAudioDirect(blob: Blob) {
    const form = new FormData()
    form.append('audio', blob, `recording${extRef.current}`)
    form.append('title', title.trim())
    form.append('memory_type', memoryType)
    form.append('language', language)
    if (narrator) form.append('narrator', narrator)
    if (description.trim()) form.append('description', description.trim())
    try {
      const result = await api.audio.save(form) as { token: string; transcript_raw?: string; transcript_english?: string }
      savedRef.current = true
      setDirectReview({
        token: result.token,
        transcriptRaw: result.transcript_raw ?? '',
        transcriptEnglish: result.transcript_english ?? '',
      })
      setStage('direct-review')
    } catch (e: unknown) { setError((e as Error).message); setStage('error') }
  }

  if (stage === 'direct-review' && directReview) {
    return (
      <SingleScreenReview
        token={directReview.token}
        initialTitle={title}
        transcriptRaw={directReview.transcriptRaw}
        transcriptEnglish={directReview.transcriptEnglish}
        memoryType={memoryType}
        onReRecord={() => { setStage('idle'); setDirectReview(null) }}
      />
    )
  }

  if (stage === 'review' && draft && audioFile) {
    return <ReviewWizard draft={draft} audioFile={audioFile} narrator={narrator} onCancel={() => { setStage('idle'); setDraft(null); setAudioFile(null) }} />
  }

  const narratorLabel = narrator || 'your loved one'

  return (
    <div style={{ padding: '1.5rem 1.75rem 2.5rem', maxWidth: 1100, margin: '0 auto' }}>
      <style>{`
        .rk-capture-cols { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.5rem; }
        @media (min-width: 860px) { .rk-capture-cols { grid-template-columns: minmax(0, 1fr) 272px; align-items: start; } }
      `}</style>

      {/* Back */}
      <button onClick={() => router.back()} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', color: 'var(--text2)', background: 'none', border: 'none', cursor: 'pointer', fontSize: '0.85rem', marginBottom: '1.5rem', fontWeight: 500, padding: 0 }}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden><polyline points="15 18 9 12 15 6"/></svg>
        Back
      </button>

      <div className="rk-capture-cols">
        {/* ── Main ── */}
        <div>
          {/* Hero header */}
          <div style={{ textAlign: 'center', marginBottom: '1.5rem' }}>
            <p style={{ fontSize: '0.72rem', fontWeight: 700, letterSpacing: '0.12em', textTransform: 'uppercase', color: 'var(--accent)', marginBottom: '0.65rem' }}>
              Capture a Memory
            </p>
            <h1 style={{ fontFamily: 'var(--serif)', fontSize: 'clamp(1.5rem, 3.5vw, 2rem)', fontWeight: 700, color: 'var(--text)', marginBottom: '0.5rem', lineHeight: 1.2 }}>
              {mode === 'direct'
                ? <>What will {narratorLabel} share today? <span style={{ color: 'var(--accent)' }}>♪</span></>
                : <>What is {narratorLabel} making today? <span style={{ color: 'var(--muted)' }}>♡</span></>}
            </h1>
            <p style={{ fontSize: '0.88rem', color: 'var(--muted)', marginBottom: '1rem' }}>
              {mode === 'direct' ? "Just press record. We'll keep it safe forever." : "Just let them talk. We'll take care of the rest."}
            </p>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '0.65rem' }}>
              <div style={{ height: 1, width: 80, background: 'var(--border)' }} />
              <span style={{ color: 'var(--muted)', fontSize: '0.85rem', opacity: 0.6 }}>♥</span>
              <div style={{ height: 1, width: 80, background: 'var(--border)' }} />
            </div>
          </div>

          {/* Mode tabs */}
          {stage === 'idle' && (
            <div style={{ display: 'flex', gap: '0.5rem', marginBottom: '1.35rem', background: 'var(--cream2)', borderRadius: 12, padding: '0.3rem' }}>
              {(['ai', 'direct'] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => { setMode(m); setError('') }}
                  style={{
                    flex: 1,
                    padding: '0.6rem 1rem',
                    borderRadius: 10,
                    border: 'none',
                    cursor: 'pointer',
                    fontFamily: 'var(--sans)',
                    fontWeight: 600,
                    fontSize: '0.85rem',
                    background: mode === m ? 'var(--accent)' : 'transparent',
                    color: mode === m ? 'white' : 'var(--muted)',
                    boxShadow: mode === m ? '0 2px 8px rgba(45,27,14,0.15)' : 'none',
                    transition: 'all 0.15s',
                    display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '0.35rem',
                  }}
                >
                  {m === 'ai' ? (
                  <><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0, verticalAlign: 'middle' }}>
                    <path d="M12 2c-1 2-1 3 0 4s1 2 0 4"/><path d="M8 2c-1 2-1 3 0 4s1 2 0 4"/><path d="M16 2c-1 2-1 3 0 4s1 2 0 4"/><path d="M4 14h16"/><path d="M4 14c0 4 3.6 7 8 7s8-3 8-7"/>
                  </svg>{' '}Their recipe</>
                ) : (
                  <><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0, verticalAlign: 'middle' }}>
                    <path d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z"/><path d="M19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8"/>
                  </svg>{' '}Their voice</>
                )}
                </button>
              ))}
            </div>
          )}

          {/* Type picker — direct mode only, visible before/during recording */}
          {mode === 'direct' && (stage === 'idle' || stage === 'recording') && (
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
              {MEMORY_TYPES.map(t => (
                <button
                  key={t.value}
                  onClick={() => setMemoryType(t.value)}
                  disabled={stage === 'recording'}
                  style={{
                    padding: '5px 14px',
                    borderRadius: 20,
                    border: `1px solid ${memoryType === t.value ? 'var(--accent)' : 'var(--border)'}`,
                    background: memoryType === t.value ? 'var(--accent-light)' : 'transparent',
                    color: memoryType === t.value ? 'var(--accent)' : 'var(--muted)',
                    fontSize: 13,
                    cursor: stage === 'recording' ? 'default' : 'pointer',
                    fontFamily: 'var(--sans)',
                    fontWeight: memoryType === t.value ? 600 : 400,
                  }}
                >
                  {t.emoji} {t.label}
                </button>
              ))}
            </div>
          )}


          {/* Title + description for direct mode */}
          {mode === 'direct' && stage === 'idle' && (
            <>
              <div style={{ marginBottom: '1rem' }}>
                <div style={{ fontSize: '0.7rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--muted)', letterSpacing: '0.08em', marginBottom: '0.5rem' }}>
                  Title *
                </div>
                <input
                  type="text"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder={exampleFor(memoryType).title}
                  style={{
                    width: '100%',
                    border: '1px solid var(--border2)',
                    borderRadius: 10,
                    padding: '0.65rem 0.85rem',
                    fontSize: '0.9rem',
                    fontFamily: 'var(--sans)',
                    background: 'var(--surface)',
                    color: 'var(--text)',
                    boxSizing: 'border-box',
                  }}
                />
              </div>
              <div style={{ marginBottom: '1rem' }}>
                <div style={{ fontSize: '0.7rem', fontWeight: 700, textTransform: 'uppercase', color: 'var(--muted)', letterSpacing: '0.08em', marginBottom: '0.5rem' }}>
                  Description
                </div>
                <textarea
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder={exampleFor(memoryType).description}
                  rows={2}
                  style={{
                    width: '100%',
                    border: '1px solid var(--border2)',
                    borderRadius: 10,
                    padding: '0.65rem 0.85rem',
                    fontSize: '0.9rem',
                    fontFamily: 'var(--sans)',
                    background: 'var(--surface)',
                    color: 'var(--text)',
                    resize: 'vertical',
                    boxSizing: 'border-box',
                  }}
                />
              </div>
            </>
          )}

          {/* Narrator / Author chips */}
          {stage !== 'review' && (
            <div style={{ marginBottom: '1.35rem' }}>
              <p style={{ fontSize: '0.65rem', fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase', color: 'var(--muted)', marginBottom: '0.6rem' }}>
                {mode === 'direct' ? 'Who is performing?' : 'Who is narrating?'}
              </p>
              <NarratorChip selected={narrator} onSelect={setNarrator} />
            </div>
          )}

          {/* Recording card */}
          <div style={{
            background: 'var(--surface)',
            border: '1px solid var(--border)',
            borderRadius: 20,
            padding: '2.5rem 1.5rem 1.5rem',
            textAlign: 'center',
            marginBottom: '1rem',
            boxShadow: '0 4px 16px rgba(45,27,14,0.05)',
          }}>
            {stage === 'idle' && (
              <>
                {/* Dashed circle + mic button */}
                <div style={{ position: 'relative', width: 110, height: 110, margin: '0 auto 1.25rem', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  {/* position:absolute siblings paint/hit-test above static
                      siblings regardless of DOM order - this decorative ring
                      was silently intercepting every click meant for the
                      button beneath it. pointer-events:none lets clicks pass
                      through to the actual button. */}
                  <div style={{ position: 'absolute', inset: 0, borderRadius: '50%', border: '2px dashed var(--border)', opacity: 0.8, pointerEvents: 'none' }} />
                  <button
                    onClick={startRecording}
                    style={{
                      width: 80,
                      height: 80,
                      borderRadius: '50%',
                      background: 'var(--accent-light)',
                      border: 'none',
                      cursor: 'pointer',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: 'var(--accent)',
                      transition: 'transform 0.15s',
                    }}
                    aria-label="Start recording"
                  >
                    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M12 1a3 3 0 00-3 3v8a3 3 0 006 0V4a3 3 0 00-3-3z"/><path d="M19 10v2a7 7 0 01-14 0v-2M12 19v4M8 23h8"/>
                    </svg>
                  </button>
                </div>
                <p style={{ fontFamily: 'monospace', fontSize: '1.75rem', fontWeight: 600, color: 'var(--text)', marginBottom: '0.5rem', letterSpacing: '0.05em' }}>00:00</p>
                <p style={{ fontSize: '0.82rem', color: 'var(--muted)', marginBottom: '1.25rem' }}>Tap the microphone to start recording</p>
                <WaveformDecoration />
              </>
            )}

            {stage === 'recording' && (
              <>
                {/* This dashed ring previously referenced a "pulse" keyframe
                    that was never defined anywhere — it silently never
                    animated. Now uses .rk-rec-pulse (globals.css). */}
                <div style={{ position: 'relative', width: 110, height: 110, margin: '0 auto 1.25rem', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  {/* Same fix as the idle-stage ring: pointer-events:none so
                      this decorative pulse doesn't intercept clicks meant
                      for the stop button beneath it. */}
                  <div className="rk-rec-pulse" style={{ position: 'absolute', inset: 0, borderRadius: '50%', border: '2px solid #DC2626', opacity: 0.5, pointerEvents: 'none' }} />
                  <button
                    onClick={stopRecording}
                    style={{ width: 80, height: 80, borderRadius: '50%', background: '#FEE2E2', border: 'none', cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#DC2626' }}
                    aria-label="Stop recording"
                  >
                    <svg width="28" height="28" viewBox="0 0 24 24" fill="#DC2626" stroke="none"><rect x="3" y="3" width="18" height="18" rx="2"/></svg>
                  </button>
                </div>
                <p style={{ fontFamily: 'monospace', fontSize: '1.75rem', fontWeight: 600, color: 'var(--text)', marginBottom: '0.5rem', letterSpacing: '0.05em' }}>{fmt(duration)}</p>
                <p style={{ fontSize: '0.82rem', color: '#DC2626', marginBottom: micLabel ? '0.2rem' : '1.25rem' }}>Recording… tap to stop</p>
                {micLabel && (
                  <p style={{ fontSize: '0.74rem', color: 'var(--muted)', marginBottom: '1.25rem' }}>Mic: {micLabel}</p>
                )}
                <LiveWaveform levels={levels} />
              </>
            )}

            {stage === 'preview' && previewUrl && (
              <>
                <audio
                  ref={audioPreviewRef}
                  src={previewUrl}
                  onEnded={() => setPreviewPlaying(false)}
                />
                <div style={{ position: 'relative', width: 110, height: 110, margin: '0 auto 1.25rem', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <div style={{ position: 'absolute', inset: 0, borderRadius: '50%', border: '2px solid var(--accent)', opacity: 0.35, pointerEvents: 'none' }} />
                  <button
                    onClick={() => {
                      const a = audioPreviewRef.current
                      if (!a) return
                      if (previewPlaying) { a.pause(); setPreviewPlaying(false) }
                      else { a.play(); setPreviewPlaying(true) }
                    }}
                    style={{ width: 80, height: 80, borderRadius: '50%', background: 'var(--accent-light)', border: 'none', cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--accent)' }}
                    aria-label={previewPlaying ? 'Pause' : 'Play recording'}
                  >
                    {previewPlaying
                      ? <svg width="26" height="26" viewBox="0 0 24 24" fill="var(--accent)" stroke="none"><rect x="5" y="4" width="4" height="16" rx="1"/><rect x="15" y="4" width="4" height="16" rx="1"/></svg>
                      : <svg width="26" height="26" viewBox="0 0 24 24" fill="var(--accent)" stroke="none"><polygon points="6,3 20,12 6,21"/></svg>
                    }
                  </button>
                </div>
                <p style={{ fontFamily: 'monospace', fontSize: '1.75rem', fontWeight: 600, color: 'var(--text)', marginBottom: '0.5rem', letterSpacing: '0.05em' }}>{fmt(duration)}</p>
                <p style={{ fontSize: '0.82rem', color: 'var(--muted)', marginBottom: '1.25rem' }}>
                  {previewPlaying ? 'Playing…' : 'Tap to listen back'}
                </p>
                {silentTake && (
                  <div role="alert" style={{ margin: '0 auto 1rem', maxWidth: 380, padding: '0.7rem 0.9rem', borderRadius: 10, background: '#FEF3C7', border: '1px solid #F59E0B', color: '#78350F', fontSize: '0.82rem', lineHeight: 1.5, textAlign: 'left' }}>
                    This recording looks silent. {micLabel ? `Your mic (${micLabel}) may have dropped out.` : 'Your mic may have dropped out.'} Check your microphone and tap Re-record.
                  </div>
                )}
                <WaveformDecoration />
                <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'center', marginTop: '1.25rem' }}>
                  <button
                    onClick={discardRecording}
                    style={{ padding: '0.6rem 1.25rem', borderRadius: 10, border: '1px solid var(--border)', background: 'none', color: 'var(--text2)', fontWeight: 600, fontSize: '0.85rem', cursor: 'pointer', fontFamily: 'var(--sans)' }}
                  >
                    Re-record
                  </button>
                  <button
                    onClick={confirmRecording}
                    style={{ padding: '0.6rem 1.25rem', borderRadius: 10, border: 'none', background: 'var(--accent)', color: 'white', fontWeight: 600, fontSize: '0.85rem', cursor: 'pointer', fontFamily: 'var(--sans)' }}
                  >
                    Sounds good →
                  </button>
                </div>
              </>
            )}

            {stage === 'processing' && (
              <div style={{ padding: '1rem 0' }}>
                <p style={{ fontSize: '1.1rem', color: 'var(--text2)', marginBottom: '0.5rem' }}>
                  {mode === 'direct' ? '♪ Saving your keepsake…' : '✨ Listening carefully…'}
                </p>
                <p style={{ fontSize: '0.82rem', color: 'var(--muted)' }}>
                  {mode === 'direct' ? 'Your recording is being preserved, just a moment' : 'Transcribing, translating, and structuring, about 30–60 seconds'}
                </p>
              </div>
            )}

            {stage === 'background' && bgJobId && (
              <BackgroundCaptureStatus jobId={bgJobId} onRecordAnother={() => { discardRecording(); setBgJobId(null) }} />
            )}

            {stage === 'error' && error?.includes('memory_cap_reached') && (
              <div style={{ padding: '1.25rem', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 14, textAlign: 'center' }}>
                <p style={{ fontSize: '1.5rem', marginBottom: '0.5rem' }}>🔒</p>
                <p style={{ fontWeight: 600, color: 'var(--text)', marginBottom: '0.35rem' }}>You've saved 10 memories</p>
                <p style={{ fontSize: 13, color: 'var(--muted)', marginBottom: '1rem', lineHeight: 1.5 }}>
                  Unlimited storage is coming soon. Email us and we'll let you know when it's ready.
                </p>
                <a
                  href="mailto:pavanimbr@gmail.com?subject=Unlimited memories waitlist"
                  style={{ display: 'inline-block', padding: '0.6rem 1.4rem', background: 'var(--accent)', color: 'white', borderRadius: 10, fontSize: 14, fontWeight: 600, textDecoration: 'none', marginBottom: '0.6rem' }}
                >
                  support@theechoesofhome.com
                </a>
                <br />
                <Link href="/recipes" style={{ fontSize: 13, color: 'var(--muted)', textDecoration: 'underline' }}>
                  Manage your memories
                </Link>
              </div>
            )}

            {stage === 'error' && !error?.includes('memory_cap_reached') && (
              <div style={{ padding: '1rem 0' }}>
                <p style={{ color: 'var(--accent)', marginBottom: '1rem', fontSize: '0.9rem' }}>{error}</p>
                <button onClick={() => {
                  // Try again resends the recording while the server does not have it yet, and
                  // starts over once it is saved — a saved recording must never be sent twice.
                  const blob = blobRef.current
                  const action = retryAction({ hasRecording: blob !== null, saved: savedRef.current })
                  setError('')
                  if (action === 'resend' && blob) {
                    setStage('processing')
                    sendForSave(blob)
                  } else {
                    setStage('idle')
                  }
                }} style={{ background: 'var(--accent)', color: 'white', border: 'none', borderRadius: 10, padding: '0.6rem 1.5rem', cursor: 'pointer', fontWeight: 600 }}>Try again</button>
              </div>
            )}
          </div>

          {/* OR divider */}
          {(stage === 'idle' || stage === 'error') && (
            <>
              <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', margin: '0.85rem 0' }}>
                <div style={{ flex: 1, height: 1, background: 'var(--border)' }} />
                <span style={{ fontSize: '0.78rem', color: 'var(--muted)', fontWeight: 600, letterSpacing: '0.05em' }}>OR</span>
                <div style={{ flex: 1, height: 1, background: 'var(--border)' }} />
              </div>

              {/* Upload an audio file */}
              <Link
                href={mode === 'direct' ? '/upload?mode=direct' : '/upload'}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '1rem',
                  background: 'var(--surface)',
                  border: '1px solid var(--border)',
                  borderRadius: 14,
                  padding: '1rem 1.15rem',
                  textDecoration: 'none',
                  marginBottom: '0.65rem',
                }}
              >
                <div style={{ width: 40, height: 40, borderRadius: '50%', background: 'var(--accent-light)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--accent)', flexShrink: 0 }}>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="16 16 12 12 8 16"/><line x1="12" y1="12" x2="12" y2="21"/><path d="M20.39 18.39A5 5 0 0018 9h-1.26A8 8 0 103 16.3"/>
                  </svg>
                </div>
                <div style={{ flex: 1 }}>
                  <p style={{ fontWeight: 600, fontSize: '0.9rem', color: 'var(--text)', marginBottom: 2 }}>Upload an audio file</p>
                  <p style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>Upload an existing recording</p>
                </div>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ color: 'var(--muted)', flexShrink: 0 }}><polyline points="9 18 15 12 9 6"/></svg>
              </Link>

              {/* Privacy badge — informational, not a link, so no circle (matches Tips) */}
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: '0.85rem', padding: '1rem 1.15rem', background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 14 }}>
                <div style={{ width: 36, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--text2)', flexShrink: 0 }}>
                  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
                  </svg>
                </div>
                <div>
                  <p style={{ fontWeight: 700, fontSize: '0.85rem', color: 'var(--text)', marginBottom: 3 }}>Your memories are private and secure.</p>
                  <p style={{ fontSize: '0.78rem', color: 'var(--muted)', lineHeight: 1.5 }}>Only you and your family can access these memories.</p>
                </div>
              </div>
            </>
          )}
        </div>

        {/* ── Tips sidebar ── */}
        <TipsPanel mode={mode} />
      </div>
    </div>
  )
}

export default function CapturePage() {
  return (
    <Suspense fallback={<div style={{ padding: '2rem', color: 'var(--muted)' }}>Loading…</div>}>
      <CapturePageInner />
    </Suspense>
  )
}
