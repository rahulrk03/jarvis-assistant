"use client";

import { useEffect, useRef, useState } from "react";
import type { ToolPart } from "@/lib/types";

// A compact tool-call card: the tool name + a one-line argument summary, expandable to reveal
// the full input and result. Mirrors how the terminal REPL surfaces each step.
export function ToolCall({ part }: { part: ToolPart }) {
  const [open, setOpen] = useState(false);
  const running = part.result === undefined;
  const failed = part.result && !part.result.ok;

  // "Data incoming" — sweep a scan line across the card the moment the result arrives.
  const [scan, setScan] = useState(false);
  const wasRunning = useRef(running);
  useEffect(() => {
    const justArrived = wasRunning.current && !running;
    wasRunning.current = running;
    if (!justArrived) return;
    setScan(true);
    const t = setTimeout(() => setScan(false), 480);
    return () => clearTimeout(t);
  }, [running]);

  return (
    <div className="relative my-2 overflow-hidden rounded-xl border border-border bg-tool-bg text-[13px]">
      {scan && <span className="data-scan" aria-hidden />}
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-black/[0.03] dark:hover:bg-white/[0.03]"
      >
        <svg
          width="11"
          height="11"
          viewBox="0 0 24 24"
          fill="none"
          className={`shrink-0 text-text-faint transition-transform ${open ? "rotate-90" : ""}`}
        >
          <path d="M9 6l6 6-6 6" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        <span className={`font-medium ${failed ? "text-accent" : "text-text"}`}>{part.name}</span>
        <span className="truncate font-mono text-[12px] text-text-muted">{part.summary}</span>
        <span className="ml-auto shrink-0 pl-2 text-[11px] text-text-faint">
          {running ? (
            <span className="inline-flex gap-0.5">
              <span className="dot">·</span>
              <span className="dot">·</span>
              <span className="dot">·</span>
            </span>
          ) : failed ? (
            "failed"
          ) : (
            "done"
          )}
        </span>
      </button>

      {open && (
        <div className="border-t border-border px-3 py-2.5 space-y-2.5">
          <div>
            <div className="mb-1 text-[11px] uppercase tracking-wide text-text-faint">input</div>
            <pre className="overflow-x-auto rounded-lg bg-code-bg p-2.5 font-mono text-[12px] leading-relaxed text-text">
              {JSON.stringify(part.input, null, 2)}
            </pre>
          </div>
          {part.result && (
            <div>
              <div className="mb-1 text-[11px] uppercase tracking-wide text-text-faint">
                {part.result.ok ? "result" : "error"}
              </div>
              <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-code-bg p-2.5 font-mono text-[12px] leading-relaxed text-text">
                {part.result.text}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
