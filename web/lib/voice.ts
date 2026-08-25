// JARVIS's voice. Two engines behind one speak():
//
//   * NEURAL — when the bridge has a TTS provider configured (GET /api/tts/config →
//     ElevenLabs or local Piper), phrases are fetched from POST /api/tts and played through
//     the shared Web Audio graph. This is the real voice: an AnalyserNode taps playback so
//     the reactor pulses with ACTUAL speech amplitude (getVoiceLevel), and the ambient bed
//     ducks under the voice. Any fetch/decode failure falls back per-phrase; three straight
//     failures retire the neural path for the session.
//   * WEB SPEECH — the free, key-less fallback (macOS "Daniel", the closest native match).
//
// Queue/interrupt semantics are identical on both paths. Toggle persisted in localStorage.

import { duckAmbient } from "./ambient";
import { audioCtx } from "./sfx";

const KEY = "jarvis-voice";
let _enabled = false;
let _voice: SpeechSynthesisVoice | null = null;
let _initialized = false;

// --- tone modulation: skill personality × emotional state --------------------------------------
// `speak()` multiplies the base rate/pitch by the current skill profile and the current outcome
// state, so a debugging skill sounds faster/clipped and an error sounds slower/measured.
const BASE_RATE = 1.02;
const BASE_PITCH = 0.9;

type Mod = { rate: number; pitch: number };

// Per-skill voice character (multipliers on base). Debugging is quick and clipped; the assistant
// is measured and conversational; write/PR skills are deliberate.
const SKILL_VOICE: Record<string, Mod> = {
  "map-data-source": { rate: 1.05, pitch: 0.9 },
  "add-data-source": { rate: 0.98, pitch: 0.88 },
  assistant: { rate: 1.0, pitch: 0.9 },
};

// Emotional state from the last run outcome (set by the UI on `done`).
export type VoiceState = "neutral" | "success" | "error" | "expensive" | "working";
const STATE_VOICE: Record<VoiceState, Mod> = {
  neutral: { rate: 1.0, pitch: 1.0 },
  working: { rate: 1.03, pitch: 1.0 },
  success: { rate: 1.06, pitch: 1.02 }, // slightly warmer, faster
  error: { rate: 0.92, pitch: 0.96 }, // measured, careful
  expensive: { rate: 0.96, pitch: 0.98 },
};

let _skillMod: Mod = { rate: 1, pitch: 1 };
let _stateMod: Mod = STATE_VOICE.neutral;

export function setVoiceSkill(skillId: string | undefined): void {
  _skillMod = (skillId && SKILL_VOICE[skillId]) || { rate: 1, pitch: 1 };
}

export function setVoiceState(state: VoiceState): void {
  _stateMod = STATE_VOICE[state] ?? STATE_VOICE.neutral;
}

function supported(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

// --- speaking-state subscription (drives the on-screen orb / waveform while JARVIS talks) -------
let _speaking = false;
const _speakingListeners = new Set<(speaking: boolean) => void>();

function _setSpeaking(v: boolean): void {
  if (v === _speaking) return;
  _speaking = v;
  try {
    duckAmbient(v); // the workshop hum sits under the voice on BOTH speech paths
  } catch {
    /* ambient not running */
  }
  _speakingListeners.forEach((cb) => cb(v));
}

export function isSpeaking(): boolean {
  return _speaking;
}

// Subscribe to speaking on/off transitions; returns an unsubscribe fn.
export function onSpeakingChange(cb: (speaking: boolean) => void): () => void {
  _speakingListeners.add(cb);
  return () => _speakingListeners.delete(cb);
}

// --- neural engine: bridge-synthesized audio through the Web Audio graph ----------------------
let _neural = false; // a provider is configured AND healthy this session
let _neuralFails = 0;
const NEURAL_MAX_FAILS = 3;
let _nQueue: { text: string; rate: number }[] = [];
let _nPlaying = false;
let _nSource: AudioBufferSourceNode | null = null;
let _nAnalyser: AnalyserNode | null = null;
let _nLevel = 0; // real speech amplitude 0..1 while the neural voice plays
let _nGen = 0; // bumped on interrupt/cancel — a stale fetch must not start playing
let _nMeterToken = 0; // one live meter loop at a time (gen alone survives across queued phrases)
// Phrase → decode PROMISE (not the decoded buffer): caching the in-flight fetch means the
// prefetch and the pump can never double-synthesize the same phrase (double provider spend).
const _nCache = new Map<string, Promise<AudioBuffer | null>>();
const N_CACHE_MAX = 40;

// Real voice amplitude (0 when silent or on the Web Speech path — callers keep their
// synthetic pulse as the fallback).
export function getVoiceLevel(): number {
  return _nLevel;
}

function _nStop(): void {
  _nGen++;
  _nQueue = [];
  if (_nSource) {
    try {
      _nSource.stop();
    } catch {
      /* already stopped */
    }
    _nSource = null;
  }
  _nPlaying = false;
  _nLevel = 0;
}

function _nBuffer(text: string): Promise<AudioBuffer | null> {
  const hit = _nCache.get(text);
  if (hit) return hit;
  const ac = audioCtx();
  if (!ac) return Promise.resolve(null);
  const p = (async () => {
    const res = await fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) return null; // 503 = provider off/failed → caller falls back
    return await ac.decodeAudioData(await res.arrayBuffer());
  })();
  if (_nCache.size >= N_CACHE_MAX) {
    const oldest = _nCache.keys().next().value;
    if (oldest !== undefined) _nCache.delete(oldest);
  }
  _nCache.set(text, p);
  // A failed synthesis must not poison the cache — evict so a later retry can succeed.
  p.then((buf) => {
    if (buf === null) _nCache.delete(text);
  }).catch(() => _nCache.delete(text));
  return p;
}

function _nMeter(analyser: AnalyserNode, token: number): void {
  const data = new Uint8Array(analyser.fftSize);
  const step = () => {
    if (token !== _nMeterToken || !_nPlaying) return; // superseded by the next phrase's loop
    analyser.getByteTimeDomainData(data);
    let sum = 0;
    for (let i = 0; i < data.length; i++) {
      const v = (data[i] - 128) / 128;
      sum += v * v;
    }
    // RMS scaled into a lively 0..1 — speech RMS rarely exceeds ~0.35.
    _nLevel = Math.min(1, Math.sqrt(sum / data.length) * 3);
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// Wait for the Web Speech fallback utterance to drain before pumping the next neural phrase —
// without this, one failed synthesis had two engines speaking different sentences at once.
function _pumpAfterWebSpeech(): void {
  const synth = typeof window !== "undefined" ? window.speechSynthesis : null;
  if (!synth || (!synth.speaking && !synth.pending)) {
    if (!_nQueue.length) _setSpeaking(false);
    _nPump();
    return;
  }
  setTimeout(_pumpAfterWebSpeech, 200);
}

function _nPump(): void {
  if (_nPlaying || !_nQueue.length) return;
  const item = _nQueue.shift()!;
  const gen = _nGen;
  _nPlaying = true;
  _setSpeaking(true);
  // Prefetch the next queued sentence while this one plays — no gap between sentences.
  if (_nQueue[0]) void _nBuffer(_nQueue[0].text).catch(() => {});
  void _nBuffer(item.text)
    .then(async (buf) => {
      if (gen !== _nGen) return; // interrupted while fetching — drop silently
      const ac = audioCtx();
      if (!buf || !ac) throw new Error("no buffer");
      // Autoplay policy: a suspended context lets start() succeed but never progress —
      // onended never fires and the whole voice pipeline wedges (speaking stuck true,
      // ambient stuck ducked, reply window blocked). Resume or fall back, never wedge.
      if (ac.state === "suspended") {
        await ac.resume().catch(() => {});
        if (gen !== _nGen) return;
        if ((ac.state as string) === "suspended") throw new Error("audio blocked");
      }
      _neuralFails = 0;
      if (!_nAnalyser) {
        _nAnalyser = ac.createAnalyser();
        _nAnalyser.fftSize = 512;
        _nAnalyser.connect(ac.destination);
      }
      const src = ac.createBufferSource();
      src.buffer = buf;
      src.playbackRate.value = item.rate; // emotional/skill tone → slight tempo shift
      src.connect(_nAnalyser);
      src.onended = () => {
        if (gen !== _nGen) return;
        _nSource = null;
        _nPlaying = false;
        _nLevel = 0;
        if (!_nQueue.length) _setSpeaking(false);
        _nPump();
      };
      _nSource = src;
      src.start();
      _nMeter(_nAnalyser, ++_nMeterToken);
    })
    .catch(() => {
      if (gen !== _nGen) return;
      _nPlaying = false;
      _nLevel = 0;
      // Per-phrase fallback to the browser voice; repeated failures retire neural for good.
      // An autoplay block is not the provider's fault — don't count it against neural.
      const ac = audioCtx();
      if (!ac || ac.state !== "suspended") {
        if (++_neuralFails >= NEURAL_MAX_FAILS) _neural = false;
      }
      if (supported()) {
        _webSpeak(item.text, false);
        _pumpAfterWebSpeech();
      } else {
        if (!_nQueue.length) _setSpeaking(false);
        _nPump();
      }
    });
}

function _neuralSpeak(text: string, interrupt: boolean, rate: number): void {
  if (interrupt) _nStop();
  _nQueue.push({ text, rate });
  _nPump();
}

function pickVoice(): SpeechSynthesisVoice | null {
  const vs = window.speechSynthesis.getVoices();
  const by = (re: RegExp) => vs.find((v) => re.test(v.name));
  return (
    by(/daniel/i) || // macOS en-GB male — most JARVIS-like
    by(/arthur/i) ||
    by(/uk english male/i) ||
    vs.find((v) => v.lang === "en-GB" && /male/i.test(v.name)) ||
    vs.find((v) => v.lang === "en-GB") ||
    vs.find((v) => v.lang?.startsWith("en")) ||
    null
  );
}

// Either engine can carry the voice — neural works even where speechSynthesis is absent.
function voiceAvailable(): boolean {
  return supported() || _neural;
}

export function initVoice(): void {
  if (typeof window === "undefined" || _initialized) return;
  _initialized = true;
  _enabled = localStorage.getItem(KEY) === "on";
  if (supported()) {
    const load = () => {
      _voice = pickVoice();
    };
    load();
    window.speechSynthesis.onvoiceschanged = load; // voices populate async
  }
  // One config fetch decides the speech path for the session — degrades silently to Web
  // Speech when the bridge has no TTS provider (or is unreachable).
  void fetch("/api/tts/config")
    .then((r) => r.json())
    .then((d: { enabled?: boolean }) => {
      _neural = !!d?.enabled;
      if (_neural) {
        // Pre-synthesize the constantly-repeated phrases — acknowledgements become
        // instant (the bridge caches server-side too, so this costs one synthesis ever).
        for (const t of ["Working on it, sir.", "Yes, sir?", "Request complete, sir.",
                         "Welcome back, sir.", ...THINKING]) {
          void _nBuffer(t).catch(() => {});
        }
      }
    })
    .catch(() => {});
}

export function isVoiceEnabled(): boolean {
  return _enabled;
}

export function setVoiceEnabled(on: boolean): void {
  _enabled = on && typeof window !== "undefined";
  if (typeof window !== "undefined") {
    localStorage.setItem(KEY, _enabled ? "on" : "off");
    if (!_enabled) {
      _nStop();
      if (supported()) window.speechSynthesis.cancel();
      _setSpeaking(false);
    }
  }
}

// Cancel any in-flight + queued speech immediately and clear the speaking state. Used for
// barge-in (the wake listener cancels JARVIS mid-sentence when you talk over it) and on mute.
export function cancelSpeech(): void {
  _nStop();
  if (supported()) window.speechSynthesis.cancel();
  _setSpeaking(false);
}

// The Web Speech path — the free fallback engine (also the per-phrase rescue when a neural
// fetch fails mid-conversation).
function _webSpeak(text: string, interrupt: boolean): void {
  if (!supported()) return;
  const synth = window.speechSynthesis;
  if (!_voice) _voice = pickVoice(); // voices may have loaded since init

  const utter = () => {
    const u = new SpeechSynthesisUtterance(text);
    if (_voice) u.voice = _voice;
    u.lang = _voice?.lang || "en-GB";
    // base × skill personality × emotional state, clamped to the API's sane range
    u.rate = Math.min(2, Math.max(0.5, BASE_RATE * _skillMod.rate * _stateMod.rate));
    u.pitch = Math.min(2, Math.max(0, BASE_PITCH * _skillMod.pitch * _stateMod.pitch));
    u.onstart = () => _setSpeaking(true);
    u.onend = () => {
      // Only clear when the whole queue has drained, so the orb stays on across chained sentences.
      setTimeout(() => _setSpeaking(synth.speaking || synth.pending), 30);
    };
    synth.speak(u);
    if (synth.paused) synth.resume(); // Chrome occasionally parks the queue
  };

  // Chrome drops a speak() that fires in the same tick as cancel() — defer slightly.
  if (interrupt && (synth.speaking || synth.pending)) {
    synth.cancel();
    setTimeout(utter, 60);
  } else {
    utter();
  }
}

// Speak a phrase. `interrupt` (default) cancels any in-flight speech so narration stays current.
export function speak(text: string, interrupt = true): void {
  if (!_enabled || !text || !voiceAvailable()) return;
  if (_neural) {
    // Neural pitch isn't per-request; the emotional/skill tone maps to a gentle tempo shift.
    const rate = Math.min(1.3, Math.max(0.75, BASE_RATE * _skillMod.rate * _stateMod.rate));
    _neuralSpeak(text, interrupt, rate);
    return;
  }
  _webSpeak(text, interrupt);
}

// Strip markdown/code/tables so the spoken answer is plain prose, not symbols and SQL.
function cleanForSpeech(md: string): string {
  return md
    .replace(/\[confidence:\s*(?:low|medium|high)\]/gi, " ") // UI-only marker, never spoken
    .replace(/```[\s\S]*?```/g, " ") // code / apply-sql / apply-python blocks
    .replace(/^\s*\|.*\|\s*$/gm, " ") // table rows
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ") // images
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1") // links → text
    .replace(/`([^`]*)`/g, "$1") // inline code
    .replace(/[#>*_~]/g, "") // md punctuation
    .replace(/\s+/g, " ")
    .trim();
}

// Read out the agent's final answer (cleaned + capped so it doesn't drone on).
export function speakAnswer(markdown: string): void {
  const text = cleanForSpeech(markdown).slice(0, 2200);
  if (text) speak(text);
}

// --- streaming narration: speak the agent's reasoning prose as it streams ---------------------
// Caller feeds the full accumulated assistant text each delta; we speak newly-completed
// sentences (skipping code fences / tables), so JARVIS "thinks out loud" in step with the run.
// `_narratedLen` indexes the RAW streamed text — the raw string is append-only, while the
// cleaned string is not (a half-streamed table row survives cleaning until its closing `|`
// arrives, then vanishes), so indexing the cleaned text made speech repeat/skip mid-answer.
let _narratedLen = 0;
const NARRATION_CAP = 3000; // don't narrate more than this many chars per turn

export function resetNarration(): void {
  _narratedLen = 0;
}

export function narrate(fullRaw: string): void {
  if (!_enabled || !voiceAvailable() || _narratedLen >= NARRATION_CAP) return;
  // Hold while inside an open ``` fence — wait until it closes (then cleanForSpeech drops it).
  if (((fullRaw.match(/```/g)?.length ?? 0) & 1) === 1) return;
  const pending = fullRaw.slice(_narratedLen);
  const cut = Math.max(pending.lastIndexOf(". "), pending.lastIndexOf("! "), pending.lastIndexOf("? "));
  if (cut < 0) return; // no complete sentence yet
  const chunk = cleanForSpeech(pending.slice(0, cut + 1));
  _narratedLen += cut + 1;
  if (chunk) speak(chunk, false); // queue, in order
}

// On completion, speak whatever sentence remained unspoken.
export function flushNarration(fullRaw: string): void {
  if (!_enabled || !voiceAvailable()) return;
  const chunk = cleanForSpeech(fullRaw.slice(_narratedLen, NARRATION_CAP));
  _narratedLen = Math.min(fullRaw.length, NARRATION_CAP);
  if (chunk) speak(chunk, false);
}

// --- running commentary: speak tool activity in Tony-style natural language --------------------
// Translates raw tool names into spoken updates ("Searching the code…") so a long run feels
// narrated rather than silent. Throttled so it never talks over itself or drones on every call.
const TOOL_PHRASE: Record<string, string> = {
  Read: "Reading the file.",
  Write: "Writing the file.",
  Edit: "Editing the file.",
  Grep: "Searching the code.",
  Glob: "Looking for files.",
  Bash: "Running a command.",
  WebSearch: "Searching the web.",
  WebFetch: "Fetching a page.",
  Task: "Delegating to a sub-agent.",
};

// Heuristics for domain tools whose names aren't literal (e.g. DB queries via Bash/psql).
function toolPhrase(name: string, summary?: string): string | null {
  if (TOOL_PHRASE[name]) return TOOL_PHRASE[name];
  const s = `${name} ${summary ?? ""}`.toLowerCase();
  if (/select |psql|query|\.sql|postgres/.test(s)) return "Running a database query.";
  if (/cloudwatch|logs/.test(s)) return "Checking the logs.";
  if (/git |commit|branch|\bpr\b/.test(s)) return "Working with version control.";
  return null;
}

let _lastToolSpoke = 0;
const TOOL_NARRATE_GAP_MS = 6000; // at most one tool update per this interval

// Call on each tool_use event while voice is on. `nowMs` is injected (Date.now()) so this stays
// pure/testable and doesn't reach for a clock itself.
export function narrateTool(name: string, summary: string | undefined, nowMs: number): void {
  if (!_enabled || !voiceAvailable()) return;
  if (nowMs - _lastToolSpoke < TOOL_NARRATE_GAP_MS) return;
  const phrase = toolPhrase(name, summary);
  if (!phrase) return;
  _lastToolSpoke = nowMs;
  speak(phrase, false); // queue after current narration, don't interrupt
}

// --- thinking filler: kill the dead air between request and first token -----------------------
// When the model takes a while before any prose streams, a slow run sits in silence after the
// opening "Working on it, sir." Spoken filler (queued behind it) keeps JARVIS present until tokens
// arrive. Phrases rotate so it never repeats back-to-back and never collide with answer content.
const THINKING = [
  "Still working on it, sir.",
  "Gathering the details.",
  "One moment — almost there.",
  "Bear with me, sir.",
  "Looking into it now.",
];
let _thinkIdx = 0;

export function speakThinking(): void {
  if (!_enabled || !voiceAvailable()) return;
  speak(THINKING[_thinkIdx++ % THINKING.length], false); // queue, don't cut off the acknowledgement
}

// Speak a fixed test phrase regardless of the enabled flag — for the "is TTS working?" check.
export function speakTest(): void {
  if (!supported()) return;
  if (!_voice) _voice = pickVoice();
  const u = new SpeechSynthesisUtterance("Voice diagnostic. If you hear this, JARVIS is online.");
  if (_voice) u.voice = _voice;
  u.lang = _voice?.lang || "en-GB";
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(u);
}
