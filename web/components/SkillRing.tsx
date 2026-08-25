"use client";

import { useEffect, useState } from "react";
import type { Skill } from "@/lib/types";

// A 3D rotating skill selector — skills as a circular ring of cards you spin through, like Tony
// browsing suit models. Arrow keys / buttons rotate; click the front card (or any card) to select.
// Pure CSS 3D (perspective + rotateY + translateZ); no library.
export function SkillRing({
  skills,
  selectedId,
  onSelect,
  onClose,
}: {
  skills: Skill[];
  selectedId?: string;
  onSelect: (id: string) => void;
  onClose: () => void;
}) {
  const n = Math.max(skills.length, 1);
  const step = 360 / n;
  const radius = Math.round(120 + n * 26); // widen the ring as skills grow
  const [idx, setIdx] = useState(() => Math.max(0, skills.findIndex((s) => s.id === selectedId)));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight") setIdx((i) => (i + 1) % n);
      else if (e.key === "ArrowLeft") setIdx((i) => (i - 1 + n) % n);
      else if (e.key === "Enter") {
        onSelect(skills[idx].id);
        onClose();
      } else if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [n, idx, skills, onSelect, onClose]);

  const pick = (i: number) => {
    if (i === idx) {
      onSelect(skills[i].id);
      onClose();
    } else {
      setIdx(i);
    }
  };

  return (
    <div className="fixed inset-0 z-[55] flex flex-col items-center justify-center gap-8 bg-bg/90 backdrop-blur-sm" role="dialog" aria-label="Skill selector">
      <button onClick={onClose} aria-label="Close" className="absolute right-4 top-4 rounded-lg px-2 py-1 text-text-faint hover:text-text">
        ×
      </button>
      <div style={{ perspective: "1100px" }} className="relative h-56 w-full max-w-3xl">
        <div
          className="absolute left-1/2 top-1/2 h-0 w-0"
          style={{ transformStyle: "preserve-3d", transform: `translate(-50%,-50%) rotateY(${-idx * step}deg)`, transition: "transform 0.45s cubic-bezier(0.22,1,0.36,1)" }}
        >
          {skills.map((s, i) => {
            const front = i === idx;
            return (
              <button
                key={s.id}
                onClick={() => pick(i)}
                style={{ transform: `rotateY(${i * step}deg) translateZ(${radius}px)` }}
                className={`absolute -left-28 -top-16 h-32 w-56 rounded-2xl border p-3 text-left transition-colors ${
                  front
                    ? "border-accent bg-bg-elevated shadow-lg"
                    : "border-border bg-bg-elevated/70"
                } ${s.id === selectedId ? "ring-1 ring-accent" : ""}`}
              >
                <div className="text-[13.5px] font-medium text-text">{s.name}</div>
                <div className="mt-1 line-clamp-4 text-[11.5px] leading-snug text-text-muted">{s.desc}</div>
              </button>
            );
          })}
        </div>
      </div>
      <div className="flex items-center gap-4">
        <button onClick={() => setIdx((i) => (i - 1 + n) % n)} aria-label="Previous" className="rounded-full border border-border px-3 py-1.5 text-text-muted hover:text-text">←</button>
        <button
          onClick={() => {
            onSelect(skills[idx].id);
            onClose();
          }}
          className="rounded-full bg-accent px-5 py-2 text-[13px] text-accent-ink"
        >
          Select {skills[idx]?.name}
        </button>
        <button onClick={() => setIdx((i) => (i + 1) % n)} aria-label="Next" className="rounded-full border border-border px-3 py-1.5 text-text-muted hover:text-text">→</button>
      </div>
    </div>
  );
}
