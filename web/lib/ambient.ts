// Ambient "workshop" sound bed — a near-inaudible low drone that lives whenever voice is on and
// swells gently during a run, so JARVIS feels present even in silence rather than dead until it
// speaks. Pure Web Audio (detuned low oscillators → lowpass → slow tremolo → tiny gain): no audio
// files, no network, no spend. Shares the AudioContext with sfx.ts so the single voice toggle
// governs the whole soundscape.

import { audioCtx } from "./sfx";

let _osc: OscillatorNode[] = [];
let _master: GainNode | null = null;
let _filter: BiquadFilterNode | null = null;
let _lfo: OscillatorNode | null = null;
let _lfoGain: GainNode | null = null;
let _on = false;
let _gen = 0; // bumped on every start — guards stop's deferred cleanup against a quick restart

const IDLE_GAIN = 0.01; // barely-there presence at rest
const ACTIVE_BONUS = 0.02; // additional gain at full intensity (during a run)
const BASE_CUTOFF = 220; // warm hum only — no high end at rest

// The drone's voices: two detuned ~55Hz partials beat slowly against each other for an organic,
// living quality, plus a quiet octave for body. [freq, type, level].
const VOICES = [
  [55, "sine", 1],
  [55.4, "triangle", 0.5],
  [110, "sine", 0.25],
] as const;

export function startAmbient(): void {
  const ac = audioCtx();
  if (!ac || _on) return;
  _on = true;
  _gen++;
  const t0 = ac.currentTime;

  _master = ac.createGain();
  _master.gain.setValueAtTime(0, t0);
  _master.gain.linearRampToValueAtTime(IDLE_GAIN, t0 + 1.2); // fade in, no click

  _filter = ac.createBiquadFilter();
  _filter.type = "lowpass";
  _filter.frequency.setValueAtTime(BASE_CUTOFF, t0);
  _filter.Q.value = 0.7;
  _filter.connect(_master).connect(ac.destination);

  for (const [freq, type, level] of VOICES) {
    const o = ac.createOscillator();
    o.type = type;
    o.frequency.value = freq;
    const g = ac.createGain();
    g.gain.value = level;
    o.connect(g).connect(_filter);
    o.start(t0);
    _osc.push(o);
  }

  // Slow tremolo (~0.15Hz) added onto the master gain → the drone "breathes" instead of sitting flat.
  _lfo = ac.createOscillator();
  _lfo.frequency.value = 0.15;
  _lfoGain = ac.createGain();
  _lfoGain.gain.value = IDLE_GAIN * 0.35;
  _lfo.connect(_lfoGain).connect(_master.gain);
  _lfo.start(t0);
}

// Swell the bed with activity: 0 = idle presence, 1 = full (during a run). Also opens the filter a
// touch as it swells so a run feels brighter and more alive, not just louder.
let _level = 0; // last requested intensity — re-applied when the duck lifts
let _duck = 1; // sidechain: 1 = normal, <1 while JARVIS speaks so the drone sits under the voice

function _applyGain(): void {
  const ac = audioCtx();
  if (!ac || !_master || !_filter) return;
  const t = ac.currentTime;
  _master.gain.cancelScheduledValues(t);
  _master.gain.linearRampToValueAtTime((IDLE_GAIN + ACTIVE_BONUS * _level) * _duck, t + 0.3);
  _filter.frequency.cancelScheduledValues(t);
  _filter.frequency.linearRampToValueAtTime(BASE_CUTOFF + 320 * _level, t + 0.8);
}

export function setAmbientIntensity(level: number): void {
  _level = Math.min(1, Math.max(0, level));
  _applyGain();
}

// Duck the bed while JARVIS speaks (voice.ts drives this from the speaking state) — the
// workshop hum makes way for the voice, then swells back.
export function duckAmbient(on: boolean): void {
  _duck = on ? 0.35 : 1;
  _applyGain();
}

export function stopAmbient(): void {
  const ac = audioCtx();
  if (!ac || !_on) return;
  _on = false;
  const t = ac.currentTime;
  if (_master) {
    _master.gain.cancelScheduledValues(t);
    _master.gain.linearRampToValueAtTime(0, t + 0.6); // fade out, no click
  }
  const stopAt = t + 0.7;
  const stop = (o: OscillatorNode | null) => {
    if (!o) return;
    try {
      o.stop(stopAt);
    } catch {
      /* already stopped */
    }
  };
  _osc.forEach(stop);
  stop(_lfo);
  _osc = [];
  _lfo = null;
  _lfoGain = null;
  // Release the gain/filter nodes after the fade completes — unless a new bed has started in
  // the meantime (voice toggled off→on quickly), whose nodes must not be nulled from under it.
  const gen = _gen;
  setTimeout(() => {
    if (_gen !== gen) return;
    _master = null;
    _filter = null;
  }, 800);
}
