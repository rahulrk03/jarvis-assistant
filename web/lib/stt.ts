// Local speech-to-text client — records one utterance from the mic, encodes it as 16kHz
// mono WAV, and POSTs it to the bridge's whisper.cpp endpoint. Nothing leaves the machine
// (unlike Web Speech, which streams the mic to Google and needs Chrome + network).
//
// No interim transcripts (whisper is utterance-scoped): callers get real-time mic LEVEL
// for the waveform, then the final text once the operator stops talking (silence-detected,
// stopped explicitly, or the max-length cap).

let _enabled: boolean | null = null; // null = config not fetched yet

export async function sttInit(): Promise<void> {
  if (_enabled !== null) return;
  try {
    const r = await fetch("/api/stt/config");
    const d = (await r.json()) as { enabled?: boolean };
    _enabled = !!d?.enabled;
  } catch {
    _enabled = false;
  }
}

export function sttEnabled(): boolean {
  return _enabled === true;
}

export type Utterance = {
  stop: () => void; // finish now: transcribe whatever was captured
  cancel: () => void; // tear down silently — no transcription, no callbacks
};

const TARGET_RATE = 16000;
const SPEECH_RMS = 0.015; // level that counts as "the operator is talking"
const SILENCE_RMS = 0.008;

function resampleTo16k(samples: Float32Array, fromRate: number): Float32Array {
  if (fromRate === TARGET_RATE) return samples;
  const ratio = fromRate / TARGET_RATE;
  const out = new Float32Array(Math.floor(samples.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const frac = pos - i0;
    out[i] = samples[i0] * (1 - frac) + (samples[Math.min(i0 + 1, samples.length - 1)] || 0) * frac;
  }
  return out;
}

function encodeWav(samples: Float32Array, rate: number): ArrayBuffer {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const str = (off: number, s: string) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); str(8, "WAVE");
  str(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  str(36, "data"); v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buf;
}

// Record one utterance. `onDone(text)` fires exactly once: the transcript, or null when
// nothing was said / transcription failed. `onError` only for setup failures (mic denied)
// so the caller can fall back to Web Speech. Returns null if recording could not start.
export function recordUtterance({
  onDone,
  onLevel,
  onError,
  maxMs = 15000,
  silenceMs = 1300,
}: {
  onDone: (text: string | null) => void;
  onLevel?: (rms: number) => void;
  onError?: (reason: string) => void;
  maxMs?: number;
  silenceMs?: number;
}): Utterance | null {
  if (typeof window === "undefined" || !navigator.mediaDevices?.getUserMedia) return null;
  let ctx: AudioContext | null = null;
  let stream: MediaStream | null = null;
  let proc: ScriptProcessorNode | null = null;
  const chunks: Float32Array[] = [];
  let spoke = false;
  let silentSince = 0;
  let finished = false;
  let maxTimer: ReturnType<typeof setTimeout> | null = null;

  const teardown = () => {
    if (maxTimer) clearTimeout(maxTimer);
    try { proc?.disconnect(); } catch { /* gone */ }
    stream?.getTracks().forEach((t) => t.stop());
    void ctx?.close().catch(() => {});
    ctx = null; stream = null; proc = null;
  };

  const finish = (transcribe: boolean) => {
    if (finished) return;
    finished = true;
    const rate = ctx?.sampleRate || TARGET_RATE;
    teardown();
    if (!transcribe) return;
    if (!spoke || chunks.length === 0) { onDone(null); return; } // pure silence — no POST
    const total = chunks.reduce((n, c) => n + c.length, 0);
    const all = new Float32Array(total);
    let off = 0;
    for (const c of chunks) { all.set(c, off); off += c.length; }
    const wav = encodeWav(resampleTo16k(all, rate), TARGET_RATE);
    fetch("/api/stt", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: wav })
      .then((r) => (r.ok ? r.json() : null))
      .then((d: { text?: string } | null) => onDone(d?.text?.trim() || null))
      .catch(() => onDone(null));
  };

  navigator.mediaDevices.getUserMedia({ audio: true }).then(
    (s) => {
      if (finished) { s.getTracks().forEach((t) => t.stop()); return; }
      stream = s;
      ctx = new AudioContext();
      const src = ctx.createMediaStreamSource(s);
      proc = ctx.createScriptProcessor(4096, 1, 1);
      proc.onaudioprocess = (e) => {
        if (finished) return;
        const data = e.inputBuffer.getChannelData(0);
        chunks.push(new Float32Array(data));
        let sum = 0;
        for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
        const rms = Math.sqrt(sum / data.length);
        onLevel?.(Math.min(1, rms * 8));
        const now = performance.now();
        if (rms > SPEECH_RMS) { spoke = true; silentSince = 0; }
        else if (spoke && rms < SILENCE_RMS) {
          if (!silentSince) silentSince = now;
          else if (now - silentSince > silenceMs) finish(true); // the operator finished talking
        }
      };
      src.connect(proc);
      proc.connect(ctx.destination); // required for onaudioprocess to fire in some browsers
    },
    (err) => {
      if (finished) return; // stop()/timeout already settled this session — one callback only
      finished = true;
      onError?.(err?.name === "NotAllowedError"
        ? "Microphone access is blocked. Allow it for this site, then try again."
        : "Couldn't open the microphone.");
    },
  );
  // Armed BEFORE the permission grant: a prompt the user ignores leaves getUserMedia
  // pending forever — without this the reply window / dictation hung open with no VAD,
  // no timer, and no error.
  maxTimer = setTimeout(() => finish(true), maxMs);

  return { stop: () => finish(true), cancel: () => finish(false) };
}
