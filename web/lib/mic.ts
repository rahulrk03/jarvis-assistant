// The microphone arbiter — ONE owner for the browser's single SpeechRecognition session.
//
// Chrome allows exactly one active recognition at a time, but three features want the mic:
// the always-on "Jarvis" wake word, tap-to-dictate in the composer, and the lock screen's
// spoken resume (plus the hands-free reply window). When each ran its own recognizer they
// killed each other's sessions and the auto-restart loops raced. This module is the single
// choke point:
//
//   * WAKE — the background session: a continuous recognizer listening for "Jarvis" /
//     barge-in stop words. Runs whenever wake is wanted AND nothing exclusive holds the mic.
//   * EXCLUSIVE — dictation / lock-screen resume / reply window: a one-shot, interim-results
//     capture. Acquiring it preempts wake; when it ends, wake resumes on its own.
//
// All of this is the browser's built-in Web Speech API — no keys, no accounts, no cost.
// Degrades to a no-op where unsupported.

import { recordUtterance, sttEnabled, sttInit, type Utterance } from "./stt";
import { cancelSpeech, isSpeaking } from "./voice";

// Fetch the local-STT config once at app start (Chat calls this next to initVoice) so the
// first dictation already knows which engine to use.
export const initMic = sttInit;

type SR = {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  start: () => void;
  stop: () => void;
  abort: () => void;
  onresult: ((e: SREventLike) => void) | null;
  onerror: ((e: { error?: string; message?: string }) => void) | null;
  onend: (() => void) | null;
};
type SREventLike = {
  resultIndex: number;
  results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;
};

function Ctor(): (new () => SR) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => SR; webkitSpeechRecognition?: new () => SR };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export function micSupported(): boolean {
  // Dictation works with EITHER engine; local whisper covers browsers without SpeechRecognition.
  return Ctor() !== null || sttEnabled();
}
// Back-compat aliases (previous modules exposed these names).
export const speechSupported = micSupported;
// The wake word needs a CONTINUOUS recognizer — that stays a Web Speech capability.
export function wakeSupported(): boolean {
  return Ctor() !== null;
}

// ---------------------------------------------------------------- shared session state
let _rec: SR | null = null;
let _owner: "wake" | "exclusive" | null = null;
let _local: Utterance | null = null; // a whisper.cpp capture holding the mic (exclusive)

function _drop(rec: SR): void {
  // Only the current recognizer may clear the slot — a superseded one's late events must
  // not steal the live handle (the root of the old orphaned-mic races).
  if (_rec === rec) {
    _rec = null;
    _owner = null;
  }
}

function _abortCurrent(): void {
  const rec = _rec;
  _rec = null;
  _owner = null;
  if (rec) {
    try {
      rec.abort();
    } catch {
      /* already stopped */
    }
  }
  if (_local) {
    _local.cancel();
    _local = null;
  }
}

// ---------------------------------------------------------------- wake (background session)
// Wake variants and barge-in stop words. The wake regex captures the remainder (the command).
const WAKE_RE = /\b(?:hey |ok(?:ay)? )?jarvis\b[,:.\s]*(.*)$/i;
const STOP_RE = /\b(stop|wait|cancel|enough|quiet|shut up|never mind)\b/i;

export type WakeOpts = {
  onWake: (command: string) => void; // wake word heard; `command` = text after it (may be "")
  onBargeIn?: () => void; // user talked over JARVIS → TTS was cancelled
  onError?: (reason: string) => void; // fatal (e.g. mic blocked) → listening stopped
};

let _wakeWanted = false;
let _wakeOpts: WakeOpts | null = null;

function _handleWake(transcript: string): void {
  const t = transcript.trim();
  if (!t || !_wakeOpts) return;
  // Barge-in: while JARVIS is speaking, a wake/stop word cancels the speech — and any
  // trailing text is DROPPED, never dispatched as a command. What the mic hears during
  // TTS may be JARVIS's own echoed voice (AEC doesn't reliably cancel local playout), so
  // a heard command mid-speech can't be trusted; a bare activation ("Yes, sir?" → reply
  // window) captures the real command cleanly instead.
  if (isSpeaking() && (WAKE_RE.test(t) || STOP_RE.test(t))) {
    cancelSpeech();
    _wakeOpts.onBargeIn?.();
    if (WAKE_RE.test(t) && !STOP_RE.test(t)) _wakeOpts.onWake("");
    return;
  }
  const m = t.match(WAKE_RE);
  if (!m) return;
  const command = (m[1] || "").trim();
  // "Jarvis, stop" / "Jarvis never mind" is a silencing, not a prompt — a stop-word
  // command must not launch a paid agent run with the word "stop".
  if (command && command.split(/\s+/).length <= 3 && STOP_RE.test(command)) return;
  _wakeOpts.onWake(command);
}

function _spinWake(): void {
  const C = Ctor();
  // Never contend: an exclusive session (SR or local capture) or a live wake session owns the mic.
  if (!C || !_wakeWanted || _rec || _local) return;
  const rec = new C();
  rec.lang = "en-GB";
  rec.continuous = true;
  rec.interimResults = false; // only act on settled phrases — fewer false wakes
  rec.onresult = (e) => {
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      if (r.isFinal) _handleWake(r[0]?.transcript ?? "");
    }
  };
  rec.onerror = (e) => {
    const code = e?.error;
    if (code === "not-allowed" || code === "service-not-allowed" || code === "audio-capture") {
      _wakeWanted = false;
      _wakeOpts?.onError?.(
        code === "audio-capture"
          ? "No microphone found for wake word."
          : "Microphone access is blocked — allow it to use the wake word.",
      );
    } else if (code && code !== "aborted" && code !== "no-speech") {
      console.warn("[mic] wake recognition error:", code, e?.message ?? "");
    }
  };
  rec.onend = () => {
    if (_rec !== rec) return; // superseded (e.g. exclusive preempted us) — not ours to restart
    _drop(rec);
    if (_wakeWanted) setTimeout(_spinWake, 300); // keep the always-on loop alive
  };
  _rec = rec;
  _owner = "wake";
  try {
    rec.start();
  } catch (e) {
    console.warn("[mic] wake start() failed, retrying:", e);
    _drop(rec);
    if (_wakeWanted) setTimeout(_spinWake, 500);
  }
}

// Begin always-on listening. Returns true if it could start (supported). Idempotent.
export function startWake(opts: WakeOpts): boolean {
  if (!wakeSupported()) return false; // wake specifically needs the continuous SR engine
  _wakeOpts = opts;
  if (_wakeWanted) return true; // already running — just swap the handlers
  _wakeWanted = true;
  _spinWake();
  return true;
}

export function stopWake(): void {
  _wakeWanted = false;
  _wakeOpts = null;
  if (_owner === "wake") _abortCurrent();
}

export function isWaking(): boolean {
  return _wakeWanted;
}

// ---------------------------------------------------------------- exclusive capture
// Map the raw SpeechRecognition error codes to a short, human-readable reason the UI can show.
function errorReason(code?: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone access is blocked. Allow it for this site in Chrome (mic icon in the address bar), then try again.";
    case "audio-capture":
      return "No microphone was found. Check that one is connected and not in use by another app.";
    case "network":
      return "Speech recognition needs an internet connection (Chrome streams audio to Google).";
    case "no-speech":
      return "Didn't catch anything — try speaking right after tapping the mic.";
    case "aborted":
      return ""; // user/programmatic stop — not an error worth surfacing
    default:
      return code ? `Voice input failed (${code}).` : "";
  }
}

// Start an exclusive one-shot capture (dictation / lock-screen resume / reply window).
// Preempts the wake session; wake resumes automatically when this ends. `onText(text,
// isFinal)` fires with the running transcript; `onEnd(error?)` exactly once when the
// recognizer stops. Returns true if it started.
export function startListening(
  onText: (text: string, isFinal: boolean) => void,
  onEnd: (error?: string) => void,
  onLevel?: (rms: number) => void, // live mic level (local-STT path only) — drives waveforms
): boolean {
  // Local whisper.cpp path when the bridge has it — audio never leaves the machine, and it
  // works in any browser. Utterance-scoped: no interim text, one final transcript on the
  // operator going quiet / an explicit stop. Falls through to Web Speech if the recorder
  // can't start (and per-session if the config fetch said disabled).
  if (sttEnabled()) {
    _abortCurrent(); // preempt wake or a prior capture — last request wins
    let ended = false;
    const finish = (err?: string) => {
      if (ended) return;
      ended = true;
      if (_local === u) _local = null;
      onEnd(err);
      if (_wakeWanted) setTimeout(_spinWake, 250);
    };
    const u = recordUtterance({
      onDone: (text) => {
        if (text) onText(text, true);
        finish();
      },
      onLevel,
      onError: (reason) => finish(reason),
    });
    if (u) {
      _local = u;
      return true;
    }
    // recorder unavailable (no getUserMedia) → try the Web Speech engine below
  }
  const C = Ctor();
  if (!C) return false;
  _abortCurrent(); // preempt wake or a prior capture — last request wins
  const rec = new C();
  rec.lang = "en-GB";
  rec.continuous = false;
  rec.interimResults = true;
  let lastError: string | undefined;
  let ended = false;
  const finish = () => {
    if (ended) return;
    ended = true;
    _drop(rec);
    onEnd(lastError);
    // Hand the mic back to the wake loop once this capture is fully torn down.
    if (_wakeWanted) setTimeout(_spinWake, 250);
  };
  rec.onresult = (e) => {
    let interim = "";
    let final = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      const txt = r[0]?.transcript ?? "";
      if (r.isFinal) final += txt;
      else interim += txt;
    }
    if (final) onText(final.trim(), true);
    else if (interim) onText(interim.trim(), false);
  };
  rec.onerror = (e) => {
    if (e?.error && e.error !== "aborted") console.warn("[mic] recognition error:", e.error, e.message ?? "");
    lastError = errorReason(e?.error) || undefined;
    // onend always follows an error — finish() runs once there.
  };
  rec.onend = finish;
  _rec = rec;
  _owner = "exclusive";
  try {
    rec.start();
    return true;
  } catch (e) {
    console.warn("[mic] start() failed:", e);
    _drop(rec);
    if (_wakeWanted) setTimeout(_spinWake, 250);
    return false;
  }
}

// Abort the exclusive capture with NOTHING delivered — no transcription, no upload. The
// dismissal paths (keypress over the reply window, lock, a new run) must not ship audio
// the operator explicitly abandoned to the bridge just to discard the result.
export function cancelListening(): void {
  if (_local) {
    _local.cancel();
    _local = null;
    if (_wakeWanted) setTimeout(_spinWake, 250);
    return;
  }
  if (_owner === "exclusive") _abortCurrent();
  if (_wakeWanted) setTimeout(_spinWake, 250);
}

// Gracefully stop the exclusive capture (lets a final result flush; onEnd still fires).
export function stopListening(): void {
  if (_local) {
    _local.stop(); // finalize + transcribe what was captured
    return;
  }
  if (_owner !== "exclusive" || !_rec) return;
  try {
    _rec.stop();
  } catch {
    /* already stopped */
  }
}
