// What "Try again" may do after a failed save, decided in one place so every capture
// mode behaves the same. Kept as a plain function with no imports so it can be tested
// without a browser.

export type RetryAction = 'resend' | 'start-over'

// Try again sends the same recording again while the server does not have it yet —
// whatever the mode, and however many times the save fails. A recording the server
// already has (a saved memory, an uploaded job, a draft in review) is never sent a
// second time: it would come back as a second copy of the same memory. With nothing
// recorded there is nothing to send, so the user starts over.
export function retryAction({ hasRecording, saved }: { hasRecording: boolean; saved: boolean }): RetryAction {
  return hasRecording && !saved ? 'resend' : 'start-over'
}
