"use client";

import { useEffect, useRef, useState } from "react";
import { speak } from "@/lib/voice";
import { Reactor } from "./Reactor";

// A short terminal-style boot the first time the app opens: each diagnostic line reveals with a
// small delay, then JARVIS greets you (and speaks the greeting if voice is on). Pure presentation
// — data comes from /api/health, which the Chat already fetches. Click anywhere to skip.

export type BootData = {
  model?: string;
  skills?: number;
  memoryFiles?: number;
  memoryUpdatedEpoch?: number | null;
  reachable?: boolean;
  voiceOn?: boolean;
  lastCost?: number; // session cost from a prior session, if any (0 → omit)
};

type Line = { label: string; value: string; ok?: boolean };

function ago(epoch?: number | null): string {
  if (!epoch) return "—";
  const secs = Math.max(0, Date.now() / 1000 - epoch);
  if (secs < 90) return "just now";
  const mins = secs / 60;
  if (mins < 90) return `${Math.round(mins)}m ago`;
  const hrs = mins / 60;
  if (hrs < 36) return `${Math.round(hrs)}h ago`;
  return `${Math.round(hrs / 24)}d ago`;
}

function greeting(): string {
  const h = new Date().getHours();
  const part = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  return `${part}, sir. How can I assist you?`;
}

function buildLines(d: BootData): Line[] {
  const lines: Line[] = [
    { label: "Voice module", value: d.voiceOn ? "online" : "standby", ok: true },
    { label: "Skills loaded", value: `${d.skills ?? 0} / ${d.skills ?? 0}`, ok: (d.skills ?? 0) > 0 },
    {
      label: "Memory",
      value: d.memoryFiles ? `${d.memoryFiles} files, ${ago(d.memoryUpdatedEpoch)}` : "empty",
      ok: true,
    },
    { label: "Model", value: d.model ?? "—", ok: !!d.model },
    { label: "Bridge", value: d.reachable ? "reachable" : "unreachable", ok: !!d.reachable },
  ];
  if (d.lastCost && d.lastCost > 0) {
    lines.push({ label: "Last session cost", value: `$${d.lastCost.toFixed(2)}`, ok: true });
  }
  return lines;
}

const DOTS = 26; // leader-dot column width

export function BootSequence({ data, onDone }: { data: BootData; onDone: () => void }) {
  // Lines are computed EVERY render so late-arriving data (the skills count lands after
  // health) fills in live instead of freezing "0 / 0" in red for the whole boot. The
  // reveal TIMING keys off the initial line count only (the effect below runs once).
  const lines = buildLines(data);
  const lineCount = useRef(lines.length).current;
  const [revealed, setRevealed] = useState(0); // how many diagnostic lines are visible
  const [greetingShown, setGreetingShown] = useState(false);
  const spoke = useRef(false);
  // One greeting for the whole boot — computed once so the SPOKEN text and the TYPED text
  // can't diverge if the hour ticks over mid-boot.
  const greetingText = useRef(greeting()).current;

  const finish = useRef(onDone);
  finish.current = onDone;

  useEffect(() => {
    const reduce =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      setRevealed(lineCount);
      setGreetingShown(true);
      if (!spoke.current) {
        spoke.current = true;
        speak(greetingText);
      }
      const t = setTimeout(() => finish.current(), 600);
      return () => clearTimeout(t);
    }

    const timers: ReturnType<typeof setTimeout>[] = [];
    for (let i = 0; i < lineCount; i++) {
      timers.push(setTimeout(() => setRevealed(i + 1), 220 * (i + 1)));
    }
    const greetAt = 220 * (lineCount + 1) + 250;
    timers.push(
      setTimeout(() => {
        setGreetingShown(true);
        if (!spoke.current) {
          spoke.current = true;
          speak(greetingText);
        }
      }, greetAt),
    );
    timers.push(setTimeout(() => finish.current(), greetAt + 1400));
    return () => timers.forEach(clearTimeout);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- timing keys off the initial count
  }, []);

  return (
    <button
      type="button"
      onClick={() => finish.current()}
      aria-label="Skip boot sequence"
      className="flex flex-1 cursor-default flex-col items-center justify-center px-4 text-left"
    >
      <div className="w-full max-w-md font-mono text-[13px] leading-relaxed text-text-muted">
        {/* the reactor assembles as the diagnostics come up — a system coming alive */}
        <div
          className="mb-4 flex justify-center transition-all duration-700"
          style={{ opacity: 0.25 + 0.75 * (revealed / Math.max(1, lines.length)),
                   transform: `scale(${0.85 + 0.15 * (revealed / Math.max(1, lines.length))})` }}
          aria-hidden
        >
          <Reactor size={72} streaming={!greetingShown} active />
        </div>
        <div className="mb-3 text-accent">JARVIS initialising…</div>
        {lines.slice(0, revealed).map((l) => (
          <div key={l.label} className="boot-line flex whitespace-pre">
            <span className="text-text-faint">{`  ${l.label}`}</span>
            <span className="text-text-faint">
              {".".repeat(Math.max(2, DOTS - l.label.length))}
            </span>
            <span className={l.ok === false ? "text-red-500" : "text-text"}> {l.value}</span>
          </div>
        ))}
        {greetingShown && (
          <div className="mt-4 text-[15px] text-text">
            <span className="boot-type">{greetingText}</span>
          </div>
        )}
      </div>
    </button>
  );
}
