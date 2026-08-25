// Short synthesized audio cues for key events — a soft chime on success, a low tone on error, a
// subtle click when an approval card appears. Generated with the Web Audio API (no audio files,
// no network). Gated on the same toggle as voice so one switch controls all of JARVIS's sound.

import { isSpeaking, isVoiceEnabled } from "./voice";

let _ctx: AudioContext | null = null;

function ctx(): AudioContext | null {
  if (typeof window === "undefined") return null;
  const AC = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AC) return null;
  if (!_ctx) _ctx = new AC();
  if (_ctx.state === "suspended") _ctx.resume().catch(() => {});
  return _ctx;
}

// Shared so ambient.ts runs through the SAME AudioContext — one context, one mute switch for all
// of JARVIS's sound (sfx, earcons, ambient bed).
export function audioCtx(): AudioContext | null {
  return ctx();
}

// Play a single enveloped tone. `type` shapes the timbre; gain ramps prevent clicks/pops.
function tone(freq: number, durMs: number, type: OscillatorType = "sine", peak = 0.06): void {
  const ac = ctx();
  if (!ac) return;
  const t0 = ac.currentTime;
  const osc = ac.createOscillator();
  const gain = ac.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t0);
  gain.gain.setValueAtTime(0, t0);
  gain.gain.linearRampToValueAtTime(peak, t0 + 0.012);
  gain.gain.exponentialRampToValueAtTime(0.0001, t0 + durMs / 1000);
  osc.connect(gain).connect(ac.destination);
  osc.start(t0);
  osc.stop(t0 + durMs / 1000 + 0.02);
}

// Two-note rising chime — success.
export function sfxSuccess(): void {
  if (!isVoiceEnabled()) return;
  tone(660, 120, "sine");
  setTimeout(() => tone(880, 160, "sine"), 90);
}

// Low falling tone — error.
export function sfxError(): void {
  if (!isVoiceEnabled()) return;
  tone(320, 180, "triangle", 0.07);
  setTimeout(() => tone(220, 240, "triangle", 0.07), 110);
}

// Brief soft click — an approval card / confirmation appearing.
export function sfxClick(): void {
  if (!isVoiceEnabled()) return;
  tone(520, 60, "square", 0.03);
}

// Polite mid-high "your attention, sir" chime — a write/approval awaiting your call. Gentle fall,
// deliberately distinct from success (rising) and error (low) so the ear knows what it means.
export function sfxApproval(): void {
  if (!isVoiceEnabled()) return;
  tone(784, 130, "sine", 0.045);
  setTimeout(() => tone(587, 200, "sine", 0.04), 120);
}

// Bright rising chirp — JARVIS heard the wake word and is listening.
export function sfxWake(): void {
  if (!isVoiceEnabled()) return;
  tone(880, 70, "sine", 0.05);
  setTimeout(() => tone(1175, 90, "sine", 0.045), 70);
}

// Subtle mechanical key-click as assistant text types itself in. Throttled so it's texture, not a
// machine-gun, and suppressed while JARVIS is speaking so clicks never clash with the voice.
let _lastType = 0;
export function sfxType(nowMs: number): void {
  if (!isVoiceEnabled() || isSpeaking()) return;
  if (nowMs - _lastType < 70) return;
  _lastType = nowMs;
  tone(1150 + (nowMs % 220), 16, "square", 0.012); // very quiet, slightly varied pitch
}
