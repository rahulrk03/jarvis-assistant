"use client";

// The arc reactor — JARVIS's on-screen heartbeat. A canvas orb of concentric rings + a glowing
// core + a radial waveform that reacts to what JARVIS is doing:
//   • speaking  → a lively pulse (synthetic amplitude — speechSynthesis exposes no analysable
//                 stream, same honest compromise as WaveBars' TTS path)
//   • running   → faster spin, brighter, steadier glow
//   • idle      → a slow ~1.6Hz heartbeat so it's alive even at rest
//   • voice off → dim and dormant, but still present
// Pure canvas, no deps, no network. Colour is read from the live --accent (via the text-accent
// class) so it tracks the theme (incl. HUD mode). Honours prefers-reduced-motion (static draw).

import { useEffect, useRef } from "react";
import { getVoiceLevel, onSpeakingChange } from "@/lib/voice";

function rgb(canvas: HTMLElement): [number, number, number] {
  const m = getComputedStyle(canvas).color.match(/(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/);
  return m ? [+m[1], +m[2], +m[3]] : [57, 189, 248]; // fall back to a JARVIS cyan
}

export function Reactor({
  size = 128,
  streaming = false,
  active = true,
  listening = false,
}: {
  size?: number;
  streaming?: boolean;
  active?: boolean;
  listening?: boolean; // the mic is open for the operator (reply window / dictation)
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const speakingRef = useRef(false);
  const streamingRef = useRef(streaming);
  const activeRef = useRef(active);
  const listeningRef = useRef(listening);
  streamingRef.current = streaming;
  activeRef.current = active;
  listeningRef.current = listening;

  useEffect(() => onSpeakingChange((s) => (speakingRef.current = s)), []);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    const dpr = Math.min(2, (typeof window !== "undefined" && window.devicePixelRatio) || 1);
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    ctx.scale(dpr, dpr);

    const cx = size / 2;
    const cy = size / 2;
    const R = size / 2 - 4; // outer radius with a little breathing room
    const TICKS = 56;
    const [r, g, b] = rgb(canvas);
    const col = (a: number) => `rgba(${r},${g},${b},${a})`;

    let raf = 0;
    let amp = 0.12; // smoothed amplitude
    let angle = 0;
    let start = 0;

    // Speaking amplitude: the REAL neural-voice level when it's playing (voice.ts analyser),
    // else a speech-shaped synthetic — layered sines at speech-like rates read as "talking"
    // (Web Speech exposes no analysable stream, so synthetic stays the honest fallback there).
    const synthAmp = (t: number) =>
      Math.min(1, 0.45 + 0.32 * Math.abs(Math.sin(t * 7.3)) + 0.22 * Math.abs(Math.sin(t * 13.7 + 1.3)));
    const speakAmp = (t: number) => {
      const real = getVoiceLevel();
      return real > 0.02 ? Math.min(1, 0.25 + real * 0.85) : synthAmp(t);
    };

    const draw = (now: number) => {
      if (!start) start = now;
      const t = (now - start) / 1000;
      const speaking = speakingRef.current;
      const running = streamingRef.current;
      const listening = listeningRef.current;
      const on = activeRef.current;

      // Target amplitude by state; ease toward it so transitions are smooth, not steppy.
      // Listening = a slow, attentive breath — clearly distinct from the busy working spin.
      const target = !on
        ? 0.06
        : speaking
          ? speakAmp(t)
          : listening
            ? 0.28 + 0.14 * Math.sin(t * 2.4)
            : running
              ? 0.3 + 0.05 * Math.sin(t * 4)
              : 0.12 + 0.07 * Math.sin(t * 1.6); // idle heartbeat
      amp += (target - amp) * 0.18;

      // Listening reverses the spin, slowly — "turned toward you" rather than churning.
      const speed = !on ? 0.08 : running ? 1.4 : speaking ? 0.9 : listening ? -0.35 : 0.25;
      angle += speed * 0.016;

      ctx.clearRect(0, 0, size, size);

      // Outer glow — grows and brightens with amplitude.
      const glow = ctx.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * (1 + amp * 0.25));
      glow.addColorStop(0, col(0.12 + amp * 0.22));
      glow.addColorStop(1, col(0));
      ctx.fillStyle = glow;
      ctx.fillRect(0, 0, size, size);

      // Static concentric rings.
      for (const [rr, a] of [[0.92, 0.18], [0.78, 0.12], [0.5, 0.16]] as const) {
        ctx.beginPath();
        ctx.arc(cx, cy, R * rr, 0, Math.PI * 2);
        ctx.strokeStyle = col(a);
        ctx.lineWidth = 1;
        ctx.stroke();
      }

      // Radial waveform ticks around the rim — length tracks amplitude with a per-tick variation
      // so it reads like a spectrum rather than a uniform pulse.
      for (let i = 0; i < TICKS; i++) {
        const aRad = (i / TICKS) * Math.PI * 2;
        const vary = 0.55 + 0.45 * Math.sin(i * 1.7 + t * 6 + angle * 2);
        const len = R * 0.1 * (0.4 + amp * vary * 2.2);
        const r0 = R * 0.8;
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(aRad) * r0, cy + Math.sin(aRad) * r0);
        ctx.lineTo(cx + Math.cos(aRad) * (r0 + len), cy + Math.sin(aRad) * (r0 + len));
        ctx.strokeStyle = col(0.25 + amp * 0.5);
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }

      // Two counter-rotating arc segments — the iconic spinning reactor ring.
      for (const [dir, rr, span] of [[1, 0.64, 1.7], [-1, 0.5, 1.2]] as const) {
        ctx.beginPath();
        ctx.arc(cx, cy, R * rr, angle * dir, angle * dir + span);
        ctx.strokeStyle = col(0.5 + amp * 0.4);
        ctx.lineWidth = 2;
        ctx.lineCap = "round";
        ctx.stroke();
      }

      // Glowing core — pulses with amplitude.
      const coreR = R * (0.16 + amp * 0.14);
      const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      core.addColorStop(0, col(0.9));
      core.addColorStop(0.6, col(0.5 + amp * 0.3));
      core.addColorStop(1, col(0));
      ctx.fillStyle = core;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();

      if (!reduce) raf = requestAnimationFrame(draw);
    };

    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [size]);

  return (
    <canvas
      ref={canvasRef}
      className="text-accent"
      style={{ width: size, height: size }}
      aria-hidden
    />
  );
}
