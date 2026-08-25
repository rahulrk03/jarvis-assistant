"use client";

import { useState } from "react";

// Collapsible "thought process" — collapsed by default, faint and quiet like claude.ai.
export function ThinkingBlock({ text, streaming }: { text: string; streaming?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="my-2">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex items-center gap-1.5 text-[13px] text-text-faint hover:text-text-muted transition-colors"
      >
        <svg
          width="12"
          height="12"
          viewBox="0 0 24 24"
          fill="none"
          className={`transition-transform ${open ? "rotate-90" : ""}`}
        >
          <path d="M9 6l6 6-6 6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        <span className="italic">{streaming ? "Thinking…" : "Thought process"}</span>
      </button>
      {open && (
        <div className="mt-1.5 ml-[5px] border-l border-border pl-3 text-[13px] leading-relaxed text-text-muted whitespace-pre-wrap">
          {text}
        </div>
      )}
    </div>
  );
}
